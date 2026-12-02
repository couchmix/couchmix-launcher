"""Whole-file content packs. Only verified revisions enter the jail's packs/ mount.

The supervisor owns the catalog, queue, leases and file names under its lock.
One worker reads HTTP, hashes and syncs file data outside that lock. Revisions
stage beside packs/ so publishing one verified file is an atomic rename.
"""

import errno
import hashlib
import http.client
import os
import socket
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from library import dev_publisher, fetch, urls
from runner.manifest import PACK_ID_RE

PRESSURE_GRACE = 5.0
POLL_INTERVAL = 1.0
SPACE_INTERVAL = 15.0
RETRY_INITIAL = 5.0
RETRY_MAX = 300.0
NETWORK_RETRY_ERRORS = {"offline", "host_not_found", "publisher_unavailable", "interrupted"}
EMPTY_CATALOG = {"items": [], "soft_max_bytes": None}


def _items(rec):
    return (rec.get("packs") or EMPTY_CATALOG)["items"]


def _cache(rec):
    return rec.setdefault("pack_cache", {})


def _eligible(rec, item):
    return not item.get("pending_base") and (item.get("min_release") or 0) <= (rec.get("release") or 0)


def _current(entry, item):
    saved = entry.get("installed") or {}
    return saved.get("sha256") == item["sha256"] and saved.get("size") == item["size"]


def _wanted(entry, item):
    return entry.get("requested") or (
        item["delivery"] in ("essential", "prefetch") and not entry.get("suppressed"))


def _priority(entry):
    return max((entry.get("priority") or {}).values(), default=0.5)


def _signature(st):
    return [st.st_ino, st.st_size, st.st_mtime_ns]


def _capacity(path):
    fs = os.statvfs(path)
    # f_bfree includes blocks reserved for root, unlike f_bavail.
    return (fs.f_blocks - (fs.f_bfree - fs.f_bavail)) * fs.f_frsize


def _reclaimable_bytes(path, device):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return 0
    if st.st_dev != device or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        return 0
    return st.st_blocks * 512


@dataclass
class EvictionCandidate:
    path: str
    allocated: int
    gid: str
    pid: str
    entry: dict | None  # None for a resumable partial


def _error(kind):
    return {"ok": False, "error": kind}


def _clear_failure(entry):
    failed = "error" in entry
    for key in ("error", "error_kind", "retry_at", "retry_delay"):
        entry.pop(key, None)
    return failed


class Transfer:
    def __init__(self, rec, item, path, file):
        self.rec, self.item = rec, item
        self.gid, self.pid = rec["id"], item["id"]
        self.path, self.file = path, file
        self.cancel = threading.Event()
        self.socket_lock = threading.Lock()
        self.transport = None
        self.connecting = False
        self.got = os.fstat(file.fileno()).st_size
        self.reported = 0.0
        self.background = item["delivery"] == "prefetch" and not _cache(rec)[self.pid].get("requested")

    def connection_socket(self, sock):
        # urllib may close its original socket object while the response's
        # file still reads from it. A duplicate lets cancel wake that read
        # as well as TLS handshakes and waits for response headers.
        with self.socket_lock:
            if self.cancel.is_set():
                raise fetch.Fail("interrupted", "pack download cancelled")
            if self.transport is not None:
                self.transport.close()  # a redirect opened another connection
            self.connecting = sock is None
            self.transport = None if self.connecting else sock.dup()

    def stop(self):
        self.cancel.set()
        with self.socket_lock:
            if self.transport is not None:
                try:
                    self.transport.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already disconnected
            return self.connecting

    def close_transport(self):
        with self.socket_lock:
            self.connecting = False
            if self.transport is not None:
                self.transport.close()
                self.transport = None


class PackManager:
    def __init__(self, library):
        self.lib = library
        self.sup = library.sup
        self.transfer = None
        self.retiring = None  # one cancelled prefetch still inside DNS/connect
        self.pins = set()
        self.next_tick = 0.0
        self.next_space_check = 0.0
        self.pressure_deadline = None
        self.closed = False

    def directory(self, gid):
        path = os.path.join(self.lib.dir(gid), "packs")
        os.makedirs(path, exist_ok=True)
        return path

    def _stage(self, gid):
        return os.path.join(self.lib.dir(gid), ".pack-parts")

    def _partial(self, gid, item):
        return os.path.join(self._stage(gid), f"{item['id']}.{item['sha256']}.part")

    def _target(self, gid, pid):
        return os.path.join(self.lib.dir(gid), "packs", pid)

    def _save(self, rec):
        self.lib.write(rec)
        self.lib.changed(rec["id"])
        self.next_tick = 0.0

    def _emit(self, gid, event, **fields):
        message = {"event": event, **fields}
        if hasattr(self.sup, "pack_event"):
            self.sup.pack_event(gid, message)

    def _retire(self, rec, pid):
        if (rec["id"], pid) not in self.pins:
            self._unlink(self._target(rec["id"], pid))
            _cache(rec).pop(pid, None)

    def _unlink(self, path):
        try:
            os.unlink(path)
        except FileNotFoundError:
            return
        self.lib.writer.dirty(os.path.dirname(path))

    def preview_catalog(self, rec, packs):
        """Show new IDs from a pending base update while keeping every file
        and descriptor the installed base can still use offline."""
        current = rec.get("packs") or EMPTY_CATALOG
        items = [p for p in current["items"] if not p.get("pending_base")]
        ids = {p["id"] for p in items}
        items.extend({**p, "pending_base": True} for p in packs["items"] if p["id"] not in ids)
        self.reconcile_catalog(rec, {**current, "items": items})

    def reconcile_catalog(self, rec, packs, initial=False):
        """Apply the catalog to the same record the install/check will commit."""
        gid = rec["id"]
        if rec.get("packs") == packs and not initial:
            return
        old = {p["id"]: p for p in _items(rec)}
        entries = _cache(rec)
        new_ids = {p["id"] for p in packs["items"]}
        if initial:
            rec["pack_baseline"] = sorted(new_ids)
        for pid, item in old.items():
            if pid not in new_ids:
                self._stop(gid, pid)
                self._unlink(self._partial(gid, item))
                self._retire(rec, pid)
        for item in packs["items"]:
            pid = item["id"]
            prev = old.get(pid)
            entry = entries.setdefault(pid, {})
            if prev and prev != item:
                _clear_failure(entry)
                if (prev["sha256"], prev["size"]) != (item["sha256"], item["size"]):
                    self._stop(gid, pid)
                    self._unlink(self._partial(gid, prev))
                elif (prev["url"] != item["url"] or prev["delivery"] != item["delivery"]
                      or not _eligible(rec, item)):
                    self._stop(gid, pid)
            if item["delivery"] == "essential":
                entry.pop("suppressed", None)
        rec["packs"] = packs
        self.next_tick = 0

    def recover(self):
        """Match persisted revision identity to the actual published inode.

        A crash between rename and record persistence can leave a verified
        file without its matching record. Drop it and fetch it again rather
        than serving a new revision with an old recorded digest.
        """
        for gid, rec in self.lib.games.items():
            old_entries = rec.get("pack_cache") or {}
            items = {p["id"]: p for p in _items(rec)}
            target_dir = os.path.join(self.lib.dir(gid), "packs")
            found = set()
            changed = False
            if os.path.isdir(target_dir):
                for pid in os.listdir(target_dir):
                    path = os.path.join(target_dir, pid)
                    st = os.lstat(path)
                    saved = (old_entries.get(pid) or {}).get("installed")
                    if (pid in items and saved and stat.S_ISREG(st.st_mode)
                            and saved.get("file") == _signature(st)):
                        found.add(pid)
                    elif not stat.S_ISDIR(st.st_mode):
                        self._unlink(path)
            for pid in list(old_entries):
                if pid not in items:
                    del old_entries[pid]
                    changed = True
                else:
                    entry = old_entries[pid]
                    if pid not in found and entry.pop("installed", None):
                        changed = True
                    # Older records kept only a human-readable failure. Give
                    # automatic deliveries one fresh attempt to classify it.
                    if entry.get("error") and "error_kind" not in entry and items[pid]["delivery"] != "on_demand":
                        changed |= _clear_failure(entry)
            stage = self._stage(gid)
            if os.path.isdir(stage):
                partials = {os.path.basename(self._partial(gid, p)): p["size"] for p in items.values()}
                for name in os.listdir(stage):
                    path = os.path.join(stage, name)
                    st = os.lstat(path)
                    if (not stat.S_ISDIR(st.st_mode) and (name not in partials or
                            not stat.S_ISREG(st.st_mode) or st.st_size > partials[name])):
                        self._unlink(path)
            if changed:
                self.lib.write(rec)

    def cached_bytes(self, gid):
        rec = self.lib.games.get(gid) or {}
        return sum((e.get("installed") or {}).get("size", 0) for e in (rec.get("pack_cache") or {}).values())

    def can_launch(self, gid):
        rec = self.lib.games.get(gid) or {}
        entries = rec.get("pack_cache") or {}
        return all(_current(entries.get(item["id"], {}), item) for item in _items(rec)
                   if item["delivery"] == "essential" and _eligible(rec, item))

    def retry_essential(self, gid):
        rec = self.lib.games[gid]
        dirty = False
        for item in _items(rec):
            if item["delivery"] == "essential":
                dirty |= _clear_failure(_cache(rec).setdefault(item["id"], {}))
        if dirty:
            self._save(rec)
        self.next_tick = 0.0

    def _seen(self, rec, profile):
        return set((rec.get("pack_seen") or {}).get(profile, rec.get("pack_baseline", [])))

    def has_new(self, gid, profile):
        rec = self.lib.games.get(gid) or {}
        seen = self._seen(rec, profile)
        return any(item["id"] not in seen for item in _items(rec))

    def _record_seen(self, rec, profile, ids):
        seen = self._seen(rec, profile)
        if seen.issuperset(ids):
            return False
        rec.setdefault("pack_seen", {})[profile] = sorted(seen.union(ids))
        return True

    def mark_seen(self, gid, profile, ids=None):
        rec = self.lib.games[gid]
        catalog = {p["id"] for p in _items(rec)}
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
            return _error("bad_ids")
        newly = catalog if ids is None else catalog.intersection(ids)
        if self._record_seen(rec, profile, newly):
            self._save(rec)
        return {"ok": True}

    def delete_profile(self, profile):
        for rec in self.lib.games.values():
            changed = (rec.get("pack_seen") or {}).pop(profile, None) is not None
            for entry in (rec.get("pack_cache") or {}).values():
                changed |= (entry.get("priority") or {}).pop(profile, None) is not None
            if changed:
                self._save(rec)

    def list(self, gid, profile):
        rec = self.lib.games[gid]
        seen = self._seen(rec, profile)
        rows = []
        for item in _items(rec):
            pid = item["id"]
            entry = (rec.get("pack_cache") or {}).get(pid, {})
            installed = entry.get("installed")
            current = _current(entry, item)
            job = self._active(gid, pid)
            got = item["size"] if current else 0
            if not _eligible(rec, item):
                state = "requires_update"
            elif job and not job.cancel.is_set():
                state, got = "downloading", job.got
            elif current:
                state = "installed"
            elif entry.get("error"):
                state = "failed"
            elif _wanted(entry, item):
                state = "queued"
            elif installed:
                state = "update_available"
            else:
                state = "not_installed"
            rows.append({**{k: v for k, v in item.items() if k not in ("url", "pending_base")},
                         "state": state, "got": got, "progress": got / item["size"],
                         "path": f"/packs/{pid}" if installed else None,
                         "installed_sha256": installed["sha256"] if installed else None,
                         "pinned": (gid, pid) in self.pins, "new": pid not in seen,
                         "priority": (entry.get("priority") or {}).get(profile, 0.5),
                         "error": entry.get("error"), "error_kind": entry.get("error_kind"),
                         "retry_at": entry.get("retry_at")})
        return rows

    def command(self, gid, profile, cmd, msg):
        rec = self.lib.games.get(gid)
        if not rec:
            return _error("no_such_game")
        if cmd == "list":
            return {"ok": True, "packs": self.list(gid, profile)}
        if cmd == "mark_seen":
            ids = msg.get("ids")
            if ids is None:
                return _error("bad_ids")
            return self.mark_seen(gid, profile, ids)
        items = {item["id"]: item for item in _items(rec)}
        if cmd == "request":
            ids = msg.get("ids")
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i in items for i in ids):
                return _error("no_such_pack")
            if not all(_eligible(rec, items[i]) for i in ids):
                return _error("requires_update")
            urgent = msg.get("urgent", False)
            if type(urgent) is not bool:
                return _error("bad_urgent")
            missing = [pid for pid in ids if not _current(_cache(rec).get(pid, {}), items[pid])]
            for pid in missing:
                entry = _cache(rec).setdefault(pid, {})
                entry.update(requested=True, urgent=urgent or entry.get("urgent", False))
                _clear_failure(entry)
                entry.pop("suppressed", None)
            job = self.transfer
            if job and job.gid == gid and job.pid in missing:
                job.background = False
            elif urgent and missing and job and job.background:
                if job.stop() and self.retiring is None:
                    # DNS/connect has no established socket to shut down.
                    # Give the urgent request the active slot now. The old
                    # worker owns its partial until the system call returns.
                    self.retiring, self.transfer = job, None
            self._save(rec)
            return {"ok": True}
        pid = msg.get("id")
        if not isinstance(pid, str) or not PACK_ID_RE.fullmatch(pid):
            return _error("no_such_pack")
        if cmd == "unpin":
            if pid not in items and (gid, pid) not in self.pins:
                return _error("no_such_pack")
            self.pins.discard((gid, pid))
            if pid not in items:
                self._retire(rec, pid)
            self._save(rec)
            return {"ok": True}
        if pid not in items:
            return _error("no_such_pack")
        item = items[pid]
        entry = _cache(rec).setdefault(pid, {})
        if cmd == "pin":
            if not entry.get("installed"):
                return _error("not_installed")
            self.pins.add((gid, pid))
            entry["last_used"] = time.time()
            self._record_seen(rec, profile, (pid,))
        elif cmd == "set_priority":
            value = msg.get("priority")
            if type(value) not in (int, float) or not (0 <= value <= 1):
                return _error("bad_priority")
            entry.setdefault("priority", {})[profile] = value
        elif cmd in ("cancel", "remove"):
            if item["delivery"] == "essential":
                return _error("essential")
            if cmd == "remove" and (gid, pid) in self.pins:
                return _error("pinned")
            discard = msg.get("discard", False)
            if type(discard) is not bool:
                return _error("bad_discard")
            self._stop(gid, pid)
            self._suppress(entry)
            if cmd == "remove" or discard:
                self._unlink(self._partial(gid, item))
            if cmd == "remove":
                self._unlink(self._target(gid, pid))
                entry.pop("installed", None)
        else:
            return _error("unknown_command")
        self._save(rec)
        return {"ok": True}

    @staticmethod
    def _suppress(entry):
        entry["suppressed"] = True
        _clear_failure(entry)
        for key in ("requested", "urgent"):
            entry.pop(key, None)

    def _active(self, gid, pid):
        return next((job for job in (self.transfer, self.retiring)
                     if job and (job.gid, job.pid) == (gid, pid)), None)

    def _stop(self, gid, pid):
        job = self._active(gid, pid)
        if job:
            job.stop()

    def release_session(self, gid):
        self.pressure_deadline = None
        rec = self.lib.games.get(gid)
        held = {key for key in self.pins if key[0] == gid}
        self.pins -= held
        if rec and held:
            ids = {p["id"] for p in _items(rec)}
            for _, pid in held:
                if pid not in ids:
                    self._retire(rec, pid)
            self._save(rec)

    def remove_game(self, gid):
        if self.transfer and self.transfer.gid == gid:
            self.transfer.stop()
        self.pins = {key for key in self.pins if key[0] != gid}

    def shutdown(self):
        self.closed = True
        if self.transfer:
            self.transfer.stop()

    def _next(self):
        candidates = []
        now = time.time()
        for gid, rec in self.lib.games.items():
            if rec.get("state") != "installed":
                continue
            for item in _items(rec):
                pid = item["id"]
                entry = (rec.get("pack_cache") or {}).get(pid, {})
                if self.retiring is not None:
                    if (gid, pid) == (self.retiring.gid, self.retiring.pid):
                        continue
                    if item["delivery"] == "prefetch" and not entry.get("requested"):
                        continue  # never accumulate abandoned lookups
                if (_eligible(rec, item) and _wanted(entry, item) and not _current(entry, item)
                        and (not entry.get("error") or entry.get("retry_at", float("inf")) <= now)
                        and (gid, pid) not in self.pins):
                    rank = (0 if item["delivery"] == "essential" else 1 if entry.get("urgent") else
                            2 if entry.get("requested") else 3)
                    candidates.append(((rank, item.get("order", 0), gid, pid), rec, item))
        return min(candidates, key=lambda c: c[0])[1:] if candidates else None

    def partial_bytes(self, gid):
        total = 0
        try:
            with os.scandir(self._stage(gid)) as files:
                for file in files:
                    total += file.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
            pass
        return total

    def _eviction_plan(self, exclude, running, device):
        """Partials first, then over-budget games, then the shared cache."""
        partials, installed, usage = [], [], {}
        pinned_bytes = 0
        for gid, rec in self.lib.games.items():
            usage[gid] = self.cached_bytes(gid)
            items = {p["id"]: p for p in _items(rec)}
            stage = self._stage(gid)
            if os.path.isdir(stage):
                # A large catalog normally has few saved partials. Only stat
                # the files present, while accepting names from the catalog.
                ids = {os.path.basename(self._partial(gid, item)): pid for pid, item in items.items()}
                for name in os.listdir(stage):
                    pid = ids.get(name)
                    if pid is None or (gid, pid) == exclude or self._active(gid, pid):
                        continue
                    part = os.path.join(stage, name)
                    size = _reclaimable_bytes(part, device)
                    if size:
                        partials.append(EvictionCandidate(part, size, gid, pid, None))
            for pid, entry in (rec.get("pack_cache") or {}).items():
                if (not entry.get("installed") or (gid, pid) == exclude or self._active(gid, pid)
                        or items.get(pid, {}).get("delivery") == "essential"):
                    continue
                path = self._target(gid, pid)
                size = _reclaimable_bytes(path, device)
                if (gid, pid) in self.pins:
                    if gid == running:
                        pinned_bytes += size  # the game could release this in its grace period
                elif size:
                    installed.append(EvictionCandidate(path, size, gid, pid, entry))
        installed.sort(key=lambda c: (c.gid == running, _priority(c.entry), c.entry.get("last_used", 0),
                                      c.gid, c.pid))
        over_budget, rest = [], []
        for candidate in installed:
            gid = candidate.gid
            limit = (self.lib.games[gid].get("packs") or {}).get("soft_max_bytes")
            if limit is not None and usage[gid] > limit:
                over_budget.append(candidate)
                usage[gid] -= candidate.entry["installed"]["size"]
            else:
                rest.append(candidate)
        return partials + over_budget + rest, pinned_bytes

    def request_space(self, needed, *, directory=None, exclude=None, maintain_reserve=False):
        """True if the space is ready, None during the game's grace period,
        False if the request can't fit. A transfer must be feasible before
        discarding offline files. Idle maintenance can still replenish part
        of the reserve when other disk use keeps its full target out of reach.
        """
        root = self.lib.root if directory is None else directory
        target = self.sup.args.download_reserve + needed
        free = fetch.free_bytes(root)
        if free >= target:
            self.pressure_deadline = None
            return True
        if target > _capacity(root):
            return False
        game = self.sup.running_game_id()
        candidates, pinned = self._eviction_plan(exclude, game, os.stat(root).st_dev)
        available = sum(c.allocated for c in candidates)
        if not candidates and not pinned:
            return False
        if not maintain_reserve and free + available + pinned < target:
            return False
        now = time.monotonic()
        if game and self.pressure_deadline is None:
            self.pressure_deadline = now + PRESSURE_GRACE
            self._emit(game, "storage_pressure", reclaim_bytes=target - free, deadline_ms=int(PRESSURE_GRACE * 1000))
        if game and now < self.pressure_deadline:
            return None
        changed = set()
        try:
            for candidate in candidates:
                # Recheck the plan after every unlink: an open file may
                # retain its blocks, and other processes can consume space.
                if not maintain_reserve and free + available < target:
                    return False
                self._unlink(candidate.path)
                available -= candidate.allocated
                if candidate.entry is not None:
                    candidate.entry.pop("installed")
                    self._suppress(candidate.entry)
                    changed.add(candidate.gid)
                    self._emit(candidate.gid, "pack_removed", id=candidate.pid)
                free = fetch.free_bytes(root)
                if free >= target:
                    self.pressure_deadline = None
                    return True
            return False
        finally:
            for gid in changed:
                self._save(self.lib.games[gid])

    def tick(self):
        now = time.monotonic()
        if self.closed or now < self.next_tick:
            return
        self.next_tick = now + POLL_INTERVAL
        if self.transfer or self.lib.dl:
            return  # the active transfer's own space check handles pressure
        candidate = self._next()
        if not candidate:
            if now >= self.next_space_check:
                space = self.request_space(0, maintain_reserve=True)
                self.next_space_check = self.pressure_deadline if space is None else now + SPACE_INTERVAL
            return
        rec, item = candidate
        gid, pid = rec["id"], item["id"]
        path = self._partial(gid, item)
        dest = self.lib.dir(gid)
        try:
            if item["size"] + self.sup.args.download_reserve > _capacity(dest):
                self._failed(rec, item, "pack is too large for this filesystem and its free-space reserve",
                             kind="no_space")
                return
            have = os.path.getsize(path) if os.path.isfile(path) else 0
            space = self.request_space(max(0, item["size"] - have), directory=dest, exclude=(gid, pid))
            if space is False:
                self._failed(rec, item, "Not enough free space for this pack. Free some space and retry.",
                             kind="no_space")
                return
            if space is None:
                return
            self.directory(gid)
            os.makedirs(self._stage(gid), exist_ok=True)
            # Open before releasing the lock. Removing and re-adding this
            # game while the worker reads can never redirect its writes.
            file = open(path, "a+b", buffering=0)
        except OSError as e:
            self._failed(rec, item, fetch.describe(e))
            return
        job = self.transfer = Transfer(rec, item, path, file)
        self.lib.changed(gid)
        threading.Thread(target=self._work, args=(job,), name="pack-download", daemon=True).start()

    def _progress(self, job, got):
        now = time.monotonic()
        if now - job.reported < 0.25:
            return
        with self.sup.lock:
            if not job.cancel.is_set():
                job.reported, job.got = now, got
                self._emit(job.gid, "pack_progress", id=job.pid, got=got, total=job.item["size"])
                if job.item["delivery"] == "essential":
                    self.sup.broadcast({"event": "pack_progress", "id": job.gid, "pack_id": job.pid,
                                        "got": got, "total": job.item["size"]}, droppable=True)

    def _open(self, job, req):
        hops = []
        opener = fetch.build_opener(hops, allow_private=getattr(self.sup.args, "allow_private", False),
                                    on_socket=job.connection_socket,
                                    grant=dev_publisher.for_request(job.rec.get("normalized_url"), req.full_url))
        try:
            return opener.open(req, timeout=self.sup.args.download_stall)
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 416:
                raise fetch.Fail("invalid_pack", "server refused the requested pack range") from None
            raise fetch.classify_http(e.code, e.headers, urllib.parse.urlsplit(e.url).hostname, len(hops)) from None
        except (OSError, http.client.HTTPException) as e:
            host = urllib.parse.urlsplit(hops[-1] if hops else req.full_url).hostname
            if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
                e = e.reason
            raise fetch.classify_os(e, host, False) from None

    def _download(self, job):
        item, file = job.item, job.file
        size = item["size"]
        url = urls.normalize(item["url"])
        have = os.fstat(file.fileno()).st_size
        if have > size:
            file.truncate(0)
            have = 0
        digest = hashlib.sha256()
        if have:
            file.seek(0)
            while data := file.read(fetch.CHUNK):
                if job.cancel.is_set():
                    return
                digest.update(data)
        if have < size:
            headers = {"User-Agent": fetch.USER_AGENT, "Accept-Encoding": "identity"}
            if have:
                headers["Range"] = f"bytes={have}-"
            req = urllib.request.Request(url, headers=headers)
            with self._open(job, req) as resp:
                if resp.status == 200 and have:
                    file.truncate(0)
                    have, digest = 0, hashlib.sha256()
                elif resp.status == 206 and have:
                    if resp.headers.get("Content-Range") != f"bytes {have}-{size - 1}/{size}":
                        raise fetch.Fail("invalid_pack", "range does not match the pack")
                elif resp.status != 200:
                    raise fetch.Fail("invalid_pack", f"unexpected HTTP status {resp.status}")
                length = resp.headers.get("Content-Length")
                if length is not None and (not length.isascii() or not length.isdecimal() or
                                           (length.lstrip("0") or "0") != str(size - have)):
                    raise fetch.Fail("invalid_pack", "size does not match the pack catalog")
                next_check = 0
                next_sync = (have // fetch.SYNC_EVERY + 1) * fetch.SYNC_EVERY
                host = urllib.parse.urlsplit(resp.geturl()).hostname
                chunk_started = time.monotonic()
                while True:
                    if job.cancel.is_set():
                        return
                    try:
                        data = resp.read1(min(fetch.CHUNK, size - have + 1))
                    except (OSError, http.client.HTTPException) as e:
                        raise fetch.classify_os(e, host, True) from None
                    if not data:
                        break
                    if have + len(data) > size:
                        raise fetch.Fail("invalid_pack", "pack exceeds its catalog size")
                    if have >= next_check:
                        if fetch.free_bytes(os.path.dirname(job.path)) < self.sup.args.download_reserve + size - have:
                            raise fetch.Fail("no_space", "waiting for free space", recheck_space=True)
                        next_check = have + fetch.SPACE_CHECK_EVERY
                    written = file.write(data)
                    if written != len(data):
                        raise fetch.Fail("disk_error", "incomplete write to the pack cache", keep_part=True)
                    digest.update(data)
                    have += len(data)
                    if have >= next_sync:
                        fetch.fdatasync(file.fileno())
                        next_sync = (have // fetch.SYNC_EVERY + 1) * fetch.SYNC_EVERY
                    self._progress(job, have)
                    if job.background and self.lib.game_front:
                        due = chunk_started + len(data) / fetch.SLOW_RATE
                        if job.cancel.wait(max(0, due - time.monotonic())):
                            return
                    chunk_started = time.monotonic()
                if have < size:
                    raise fetch.Fail("interrupted", "incomplete pack download", keep_part=True)
        if digest.hexdigest() != item["sha256"]:
            raise fetch.Fail("invalid_pack", "SHA-256 does not match the pack catalog")
        os.fsync(file.fileno())

    def _failed(self, rec, item, reason, *, kind="disk_error", retry_after=0):
        entry = _cache(rec).setdefault(item["id"], {})
        last_delay = entry.get("retry_delay", 0)
        _clear_failure(entry)
        entry.update(error=reason, error_kind=kind)
        if item["delivery"] != "on_demand" and kind in NETWORK_RETRY_ERRORS:
            delay = min(RETRY_MAX, max(RETRY_INITIAL, 2 * last_delay))
            entry.update(retry_delay=delay, retry_at=time.time() + max(delay, retry_after))
        self._save(rec)
        self._emit(rec["id"], "pack_failed", id=item["id"], error=reason,
                   error_kind=kind, retry_at=entry.get("retry_at"))

    def _work(self, job):
        failure = None
        try:
            self._download(job)
        except fetch.Fail as e:
            failure = e
        except OSError as e:
            failure = fetch.Fail("no_space" if e.errno == errno.ENOSPC else "disk_error", fetch.describe(e))
        except ValueError as e:
            failure = fetch.Fail("invalid_pack", fetch.describe(e))
        finally:
            job.close_transport()
        try:
            with self.sup.lock:
                self.next_tick = 0
                if self.retiring is job:
                    self.retiring = None
                    return
                self.transfer = None
                if job.cancel.is_set() or self.lib.games.get(job.gid) is not job.rec:
                    return
                # A game may have pinned the old version during this transfer.
                # Keep the complete stage to publish after the lease ends.
                if (job.gid, job.pid) in self.pins:
                    return
                if failure:
                    if failure.extra.get("recheck_space"):
                        return  # tick reclaims disk and resumes this file
                    if failure.kind == "invalid_pack":
                        self._unlink(job.path)
                    self._failed(job.rec, job.item, failure.detail, kind=failure.kind,
                                 retry_after=failure.extra.get("retry_after", 0))
                    return
                target = self._target(job.gid, job.pid)
                signature = _signature(os.fstat(job.file.fileno()))
                os.replace(job.path, target)
                self.lib.writer.dirty(os.path.dirname(target))
                entry = _cache(job.rec)[job.pid]
                entry.update(installed={"file": signature, "size": job.item["size"], "sha256": job.item["sha256"]},
                             last_used=time.time())
                _clear_failure(entry)
                for key in ("requested", "urgent", "suppressed"):
                    entry.pop(key, None)
                self._save(job.rec)
                self._emit(job.gid, "pack_ready", id=job.pid, path=f"/packs/{job.pid}")
        except OSError as e:
            with self.sup.lock:
                if self.lib.games.get(job.gid) is job.rec and not job.cancel.is_set():
                    self._failed(job.rec, job.item, fetch.describe(e))
        finally:
            job.file.close()
