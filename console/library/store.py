"""The library as the supervisor keeps it: records on disk, the one download
at a time, and putting things right after a crash.

On-disk layout under one filesystem:

  library/<id>/game.json       the record; exists from the moment a game is added
  library/<id>/root/           the installed cart, unpacked: the game's /app
  library/<id>/installed.json  what root/ was unpacked from (the archive's
                               size and SHA-256, its validation); root/ with
                               it is an install, root/ without it half of one
  downloads/<id>.part          a download in progress, and .json to resume it
  saves/<profile>/<id>/        the game's saves, its /save in the jail;
                               uninstall and remove never touch it
  caches/<id>/                 the game's shader cache, its /var/cache/mesa in the jail:
                               Mesa's compiled shaders, kept between launches; not
                               saves, so cleared by uninstall and remove, and by
                               reconcile once its game has no tree (caches/dev-<name>/
                               for a dev cart, while the cart is in --carts)
  profiles.json                the profiles, beside saves/ (--profiles)

The supervisor is the only writer of game.json, always through a temp file,
fsync and rename, on the store's writer thread (Writer, below). The fetch
worker is the only thing that puts a tree and its installed.json in place.
Trees are taken out by renaming them aside (library/.trash-*), and deleted
on the writer's thread once the rename is durable. Library's methods run
with the supervisor's lock held (write_failed, which only logs, aside); the
writer never holds it while it waits for the disk.

States: downloading, installed, failed, not_installed (uninstalled, or added
while offline), unplayable (refused at validation or by the runner).

failures and launch_pending are the supervisor's repeated-failure count for
the game and whether a launch of it is under way (Supervisor.failures), kept
here so a restart or a reboot doesn't clear them.

played is each profile's history with the game:
{profile id: {"last_played", "playtime_s", "play_count"}}, and the
profile's save_cleared_at once it's set.
playtime_s is the profile's time in front, all told, in seconds: the
supervisor adds to it as the game runs (Supervisor.front).

Profiles: up to PROFILE_MAX, each with a name and avatar.
profiles.json keeps the profiles and the active ID. A profile's saves are
saves/<id>/; the first one's id is "default" (PROFILE_FIRST). Launches,
and the saves and history in replies, are the active profile's.
"""

import collections
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import threading
import time
import traceback

from library import fetch, lan_drop, urls, validate
from runner import manifest as mf

GAME_STATES = ("downloading", "installed", "failed", "not_installed", "unplayable")
NON_URL_SOURCE_KINDS = frozenset(("lan_drop",))
FETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch.py")
PROGRESS_EVERY = 0.25  # at most ~4 download events a second
KILL_GRACE = 3.0
PROFILE_MAX = 8
PROFILE_FIRST = "default"  # the profile a console starts with: Player 1
PROFILE_AVATARS = 32  # stable catalogue indices shared with the launcher
PROFILE_NAME_MAX = 16


def game_tags(*records):
    """Bound the publisher-supplied genres and tags sent in library listings."""
    tags = []
    for metadata in records:
        if not isinstance(metadata, dict):
            continue
        for field in ("tags", "genres"):
            values = metadata.get(field)
            if not isinstance(values, list):
                continue
            for value in values:
                name = value.get("name") if isinstance(value, dict) else value
                if not isinstance(name, str):
                    continue
                tag = urls.display_text(name.casefold(), 32)
                if tag and tag not in tags:
                    tags.append(tag)
                    if len(tags) == 12:
                        return tags
    return tags


def save_files(path):
    """(files, bytes, newest mtime) under a save directory; (0, 0, None)
    for none."""
    files, size, newest = 0, 0, None
    for dirpath, _, names in os.walk(path):
        for n in names:
            try:
                st = os.lstat(os.path.join(dirpath, n))
            except OSError:
                continue
            files += 1
            size += st.st_size
            newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
    return files, size, newest


# A profile's id names a directory under saves/: never ".", ".." or a path.
PROFILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
PLAYED = ("last_played", "playtime_s", "play_count")


def valid_profile_id(pid):
    return isinstance(pid, str) and PROFILE_ID.fullmatch(pid) is not None


def valid_avatar(value):
    return type(value) is int and 0 <= value < PROFILE_AVATARS


def assign_avatars(profiles):
    """Give profiles without an avatar an unused one where possible."""
    used = {p["avatar"] for p in profiles if valid_avatar(p.get("avatar"))}
    for p in profiles:
        if not valid_avatar(p.get("avatar")):
            choices = [i for i in range(PROFILE_AVATARS) if i not in used]
            p["avatar"] = secrets.choice(choices or range(PROFILE_AVATARS))
            used.add(p["avatar"])


def clean_profile_name(name):
    """A name as it's kept (stripped), or None if it can't be one."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not 1 <= len(name) <= PROFILE_NAME_MAX or not name.isprintable():
        return None
    return name


def trashed_profile(name):
    """The profile whose saves a saves/ entry called name holds, renamed
    aside by a delete (.trash-<id>-<ns>), or None."""
    if not name.startswith(".trash-"):
        return None
    pid = name[len(".trash-"):].rsplit("-", 1)[0]
    return pid if valid_profile_id(pid) else None


def parse_profiles(data):
    """profiles.json's contents -> (profiles, active). Raises ValueError
    for anything but a whole, valid list."""
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("not a version 1 profiles file")
    listed = data.get("profiles")
    if not isinstance(listed, list) or not listed:
        raise ValueError("no profiles")
    out, names = [], set()
    for p in listed:
        if not isinstance(p, dict) or not valid_profile_id(p.get("id")):
            raise ValueError(f"a profile without a valid id: {p!r:.80}")
        if any(q["id"] == p["id"] for q in out):
            raise ValueError(f"two profiles {p['id']}")
        name = clean_profile_name(p.get("name"))
        if name is None or name.casefold() in names:
            raise ValueError(f"profile {p['id']} has a bad or taken name")
        names.add(name.casefold())
        if not valid_avatar(p.get("avatar")):
            raise ValueError(f"profile {p['id']} has no valid avatar")
        created = p.get("created")
        out.append({"id": p["id"], "name": name, "avatar": p["avatar"],
                    "created": created if type(created) in (int, float) else None})
    active = data.get("active")
    if not any(p["id"] == active for p in out):
        active = out[0]["id"]
    return out, active


def fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Writer:
    """The store's disk syncs, on a thread of their own.

    On the Pi's SD card (ext4, data=ordered) an fsync can wait tens of
    seconds behind other processes' unflushed writes. On the supervisor's
    loop that held up Home and launches, and once outlasted the systemd
    watchdog. So the loop changes memory and the names on disk (mkdir,
    rename, unlink, which don't wait for data), and this thread makes it
    durable. One queue, applied in order:

    - write(): temp file, fsync, rename, so a file on disk is always the old
      version or the new one. A newer write of a file replaces one still
      queued, unless a barrier is queued between them.
    - dirty(): a directory the loop changed. Directory syncs are coalesced:
      each dirty directory is synced once, before the next rename into it
      (so a cart's unlink is durable before the record that says it's
      gone), before a barrier, and when the queue runs dry.
    - after(fn): fn runs here once everything queued before it is durable.
      What another process relies on (a fetch worker renaming a cart into
      library/<id>/) waits for it this way, without the loop waiting.
      flush() is the same, waited for.

    No lock is held across an fsync: the loop only ever waits for the
    queue's own lock, which this thread holds for list operations.
    """

    def __init__(self, on_error):
        self.on_error = on_error  # (path or None, exception), called on this thread
        self.cond = threading.Condition()
        self.queue = collections.deque()  # [kind, path, data or fn]
        self.writes = {}  # path -> its queued write, while a newer one may replace it
        self.dirty_dirs = set()
        threading.Thread(target=self.run, name="store-writer", daemon=True).start()

    def write(self, path, data):
        with self.cond:
            op = self.writes.get(path)
            if op is not None:
                op[2] = data
                return
            op = ["write", path, data]
            self.writes[path] = op
            self.queue.append(op)
            self.cond.notify()

    def discard(self, path):
        """Drop queued writes of path: its directory is going away."""
        with self.cond:
            self.writes.pop(path, None)
            for op in self.queue:
                if op[0] == "write" and op[1] == path:
                    op[2] = None


    def dirty(self, d):
        with self.cond:
            self.dirty_dirs.add(d)
            self.cond.notify()

    def rmtree(self, path):
        """Delete a directory the loop renamed aside, once the rename is
        durable: otherwise a power cut could bring the old name back with
        half its files."""
        with self.cond:
            self.queue.append(["rmtree", path, None])
            self.cond.notify()

    def after(self, fn):
        with self.cond:
            self.queue.append(["call", None, fn])
            self.writes.clear()  # a later write mustn't move ahead of fn
            self.cond.notify()

    def flush(self, timeout=None):
        """Wait until everything queued so far is durable. Never with the
        supervisor's lock held: that's what keeps the watchdog pinging."""
        done = threading.Event()
        self.after(done.set)
        return done.wait(timeout)

    def run(self):
        while True:
            with self.cond:
                while not self.queue and not self.dirty_dirs:
                    self.cond.wait()
                op = self.queue.popleft() if self.queue else None
                if op and self.writes.get(op[1]) is op:
                    del self.writes[op[1]]  # started: a newer write queues behind it
            if op is None:
                self.sync_dirs()  # the queue ran dry
            elif op[0] == "call":
                self.sync_dirs()
                self.guard(None, op[2])
            elif op[0] == "rmtree":
                self.guard(op[1], self.remove_tree, op[1])
            elif op[2] is not None:
                self.guard(op[1], self.replace, op[1], op[2])

    def guard(self, path, fn, *args):
        # The thread outlives any one failure: a full disk, a bug in a callback.
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001
            try:
                self.on_error(path, e)
            except Exception:  # noqa: BLE001
                traceback.print_exc()

    def replace(self, path, data):
        tmp = f"{path}.tmp-{os.getpid()}"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            self.sync_dir(os.path.dirname(path))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self.dirty(os.path.dirname(path))

    def remove_tree(self, path):
        self.sync_dir(os.path.dirname(path))
        shutil.rmtree(path, ignore_errors=True)


    def sync_dir(self, d):
        """Sync d if it changed since its last sync."""
        with self.cond:
            if d not in self.dirty_dirs:
                return
            self.dirty_dirs.discard(d)
        fsync_dir(d)

    def sync_dirs(self):
        with self.cond:
            dirs, self.dirty_dirs = self.dirty_dirs, set()
        for d in sorted(dirs):
            self.guard(d, fsync_dir, d)


def unlink(path):
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False


def pid_alive(pid):
    """Running, not just not reaped: a killed process whose parent died is
    a zombie until init gets to it, and it can't touch files any more."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def du(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


class Download:
    def __init__(self, gid, updating=False):
        self.gid = gid
        self.updating = updating
        self.proc = None  # the worker, once the writer has the record on disk
        self.unit = None
        self.state = "connecting"
        self.got = 0
        self.total = None
        self.rate = 0
        self.checked = None   # while verifying: bytes read of to_check
        self.to_check = None
        self.final = None        # the worker's outcome line
        self.cancelled = False   # cancel_download asked for it
        self.dropped = False     # uninstall/remove killed it; ignore its outcome
        self.last_event = 0.0
        self.started = time.monotonic()


class Library:
    def __init__(self, sup):
        self.sup = sup
        a = sup.args
        self.root = a.library
        self.downloads = a.downloads
        self.saves_root = a.saves
        self.caches_root = os.path.join(os.path.dirname(os.path.abspath(a.saves)), "caches")
        self.profiles_path = getattr(a, "profiles", None) or os.path.join(
            os.path.dirname(os.path.abspath(a.saves)), "profiles.json")
        self._lan_drop_server = None
        self._lan_drop_lock = threading.Lock()
        self._install_lock = threading.Lock()

        self.profiles = []  # [{"id", "name", "avatar", "created"}], in the order they were made
        self.active = PROFILE_FIRST
        self.games = {}
        self.dl = None
        self._update_checks = {}
        self.seq = 0
        self.writer = Writer(self.write_failed)
        self.closing = False  # shutting down: start no more workers
        self.game_front = False  # a game is launching or in front: verifying goes slow (set_front)
        unlink(self.front_flag())  # a supervisor before us may have left it
        self.load_profiles()

    # ── paths ──
    def dir(self, gid):
        return os.path.join(self.root, gid)

    def cart(self, gid):
        """The installed cart's tree: the game's /app."""
        return os.path.join(self.root, gid, "root")

    def root_part(self, gid):
        """A tree the fetch worker is unpacking."""
        return os.path.join(self.root, gid, "root.part")

    def installed_path(self, gid):
        return os.path.join(self.root, gid, "installed.json")

    def record_path(self, gid):
        return os.path.join(self.root, gid, "game.json")

    @property
    def saves(self):
        """The active profile's saves."""
        return self.profile_dir(self.active)

    def profile_dir(self, pid):
        return os.path.join(self.saves_root, pid)

    def save_dir(self, gid, profile=None):
        """The game's saves for a profile: a directory, the jail's /save."""
        return os.path.join(self.profile_dir(profile or self.active), gid)

    def cache_dir(self, gid):
        """The game's shader cache: a directory, the jail's /var/cache/mesa."""
        return os.path.join(self.caches_root, gid)

    def dev_cache_dir(self, label):
        return os.path.join(self.caches_root, f"dev-{label}")

    def clear_cache(self, name):
        """caches/<name>/ renamed aside (caches/.trash-*), and deleted by the
        writer once that's durable. True if there was one."""
        path = os.path.join(self.caches_root, name)
        if not os.path.lexists(path):
            return False
        trash = os.path.join(self.caches_root, f".trash-{name}-{time.time_ns()}")
        os.rename(path, trash)
        self.writer.dirty(self.caches_root)
        self.writer.rmtree(trash)
        return True

    def drop_cache(self, gid):
        """Its game's gone (uninstall, remove): its cache too. One that
        won't go is said (cache_clear_failed) and left to reconcile, which
        clears a cache whose game has no tree: the game's files are gone
        by now, and the command goes on."""
        try:
            self.clear_cache(gid)
        except OSError as e:
            self.sup.events.write("cache_clear_failed", game=gid, error=str(e))

    def part(self, gid):
        return os.path.join(self.downloads, gid + ".part")

    def sidecar(self, gid):
        return os.path.join(self.downloads, gid + ".json")

    def front_flag(self):
        """There while a game is launching or in front: the fetch worker
        paces its verifying while it is (set_front). In the runtime
        directory, a tmpfs: no write to the card."""
        return os.path.join(self.sup.args.runtime_dir, "couchmix-game-front")

    def pidfile(self):
        return os.path.join(self.sup.args.runtime_dir, "couchmix-fetch.pid")

    # ── records ──
    def write(self, rec):
        """Queue a record for the writer. The record in memory is what every
        reply says; the file follows. Serialized now, so the writer never
        reads a record the loop is changing."""
        rec["updated"] = time.time()
        data = (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode()
        self.writer.write(self.record_path(rec["id"]), data)

    def write_failed(self, path, e):
        """On the writer's thread. If the disk refuses (full, read-only),
        the record in memory stays right and reconcile repairs the file
        after a restart; a failed write mustn't take the supervisor down."""
        if not isinstance(e, OSError):
            self.sup.events.write("writer_error", path=path, error=repr(e), trace=traceback.format_exc())
        elif path == self.profiles_path:
            self.sup.events.write("profiles_write_failed", error=str(e))
        elif path and os.path.basename(path) == "game.json":
            gid = os.path.basename(os.path.dirname(path))
            if gid in self.games:  # else removed while its write was under way
                self.sup.events.write("record_write_failed", id=gid, error=str(e))
        else:
            self.sup.events.write("sync_failed", path=path, error=str(e))

    def changed(self, gid=None):
        self.sup.events.write("library_changed", id=gid)
        self.sup.broadcast({"event": "library_changed", "id": gid})

    def new_record(self, entered, url, gid):
        stem = "" if fetch.is_canonical_uri(url) else urls.file_stem(url)
        return {"id": gid, "url": entered, "normalized_url": url, "state": "not_installed",
                "added": time.time(), "name": stem or "Untitled game",
                "name_source": "url" if stem else "default", "version": None, "players": None,
                "notes": [],
                "creator": None, "description": None, "cover": None, "cover_file": None,
                "source": {"kind": "url"},
                "size": None, "sha256": None, "etag": None, "weak_etag": None, "last_modified": None,
                "final_url": None, "redirects": [], "insecure": url.startswith("http:"),
                "installed_at": None, "validation": None, "error": None,
                "unplayable": None, "partial": None, "bundle": None, "update": None,
                "played": {},
                "last_run": None, "memory_peak_max": None, "tasks_peak_max": None,
                "save_size": None,
                "failures": 0, "launch_pending": False}

    def apply_validation(self, rec, res, bundle_info=None):
        """Copy what the game page shows from a validation result."""
        meta = res.get("meta") or {}
        for k in ("name", "name_source", "version", "players", "notes",
                  "creator", "description", "cover"):
            if k in meta and (
                k != "name"
                or rec.get("name_source") not in NON_URL_SOURCE_KINDS
                or meta.get("name_source") == "manifest"
            ):
                rec[k] = meta[k]
        if isinstance(bundle_info, dict):
            if bundle_info.get("name") and rec.get("name_source") != "manifest":
                rec["name"] = bundle_info["name"]
                rec["name_source"] = "bundle"
            for k in ("version", "creator", "description"):
                if rec.get(k) is None and bundle_info.get(k):
                    rec[k] = bundle_info[k]
        rec["validation"] = res

    def set_unplayable(self, rec, reason, detail, source):
        rec["state"] = "unplayable"
        rec["unplayable"] = {"reason": reason, "detail": detail, "source": source, "at": time.time()}

    def save_status(self, gid, profile=None):
        """saved, cleared or none, for a profile (the active one by
        default): saved is a save directory with a file in it; cleared, one
        moved aside here (Clear save) and not saved again since."""
        rec = self.games.get(gid) or {}
        played = self.played_by(rec, profile)
        files, size, newest = save_files(self.save_dir(gid, profile))
        if files:
            return {"state": "saved", "last_saved": newest, "bytes": size}
        if played.get("save_cleared_at"):
            return {"state": "cleared", "last_saved": None, "cleared_at": played["save_cleared_at"]}
        return {"state": "none", "last_saved": None}

    def summary(self, rec):
        """What the library's lists show: the save and the history are the
        active profile's."""
        gid = rec["id"]
        save = self.save_status(gid)
        played = self.played_by(rec)
        source = rec.get("source") or {"kind": "url"}
        manifest = (rec.get("validation") or {}).get("manifest")
        upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
        out = {"id": gid, "name": rec["name"], "state": rec["state"], "size": rec["size"],
               "players": rec.get("players"), "tags": game_tags(source, manifest),
               "has_save": save["state"] == "saved", "last_saved": save["last_saved"],
               "last_played": played.get("last_played"), "playtime_s": self.playtime(gid),
               "play_count": played.get("play_count") or 0, "added": rec["added"],
               "error": rec["error"], "unplayable": rec["unplayable"],
               "source": source,
               "cover_file": rec.get("cover_file"),
               "update": upd,
               "update_available": bool(upd and upd.get("state") == "available"),
               "update_version": upd.get("version") if upd and upd.get("state") == "available" else None,
               # What a stopped download kept: its tile's Options offer
               # Resume and Discard download, with the size.
               "partial": rec["partial"]}
        if self.dl and self.dl.gid == gid:
            out["download"] = self.download_view(self.dl)
        return out

    @staticmethod
    def download_view(dl):
        return {"state": dl.state, "got": dl.got, "total": dl.total, "rate": dl.rate,
                "checked": dl.checked, "to_check": dl.to_check, "updating": dl.updating}

    # ── commands ──
    def cmd_add(self, msg):
        entered = msg.get("url")
        try:
            url = urls.normalize(entered)
        except urls.BadURL as e:
            return {"ok": False, "error": "bad_url", "reason": e.reason, "detail": e.detail}
        gid = urls.game_id(url)
        if gid in self.games:
            return {"ok": True, "id": gid, "duplicate": True, "state": self.games[gid]["state"]}
        os.makedirs(self.dir(gid), exist_ok=True)
        self.writer.dirty(self.root)
        rec = self.new_record(entered.strip(), url, gid)
        self.games[gid] = rec
        self.write(rec)
        self.sup.events.write("game_added", id=gid, url=url)
        started = self.start_download(gid)
        self.changed(gid)
        out = {"ok": True, "id": gid, "duplicate": False, "started": started.get("ok", False)}
        if not started.get("ok"):
            out["not_started"] = started.get("error")
            if "busy" in started:
                out["busy"] = started["busy"]
        return out

    def cmd_library(self, msg):
        games = sorted(self.games.values(),
                       key=lambda r: (-(self.played_by(r).get("last_played") or 0), -(r["added"] or 0)))
        return {"ok": True, "games": [self.summary(r) for r in games]}

    def cmd_game(self, msg):
        rec = self.games.get(msg.get("id"))
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        gid = rec["id"]
        game = dict(rec)
        # The active profile's history at the top; the record's played has
        # every profile's.
        played = self.played_by(rec)
        game.update(last_played=played.get("last_played"), play_count=played.get("play_count") or 0,
                    save_cleared_at=played.get("save_cleared_at"), profile=self.active)
        game["save"] = self.save_status(gid)
        game["has_save"] = game["save"]["state"] == "saved"
        game["save_path"] = self.save_dir(gid)
        game["running"] = self.sup.running_game_id() == gid
        game["failures"] = self.sup.failures.get(gid, 0)
        game["playtime_s"] = self.playtime(gid)
        upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
        game["update_available"] = bool(upd and upd.get("state") == "available")
        game["update_version"] = upd.get("version") if upd and upd.get("state") == "available" else None
        game["download"] = None
        if self.dl and self.dl.gid == gid:
            game["download"] = self.download_view(self.dl)
        return {"ok": True, "game": game}

    def cmd_download(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        r = self.start_download(gid)
        if r.get("ok"):
            self.changed(gid)
        return r

    def cmd_cancel_download(self, msg):
        gid = msg.get("id")
        dl = self.dl
        if not dl or dl.gid != gid:
            return {"ok": False, "error": "not_downloading"}
        dl.cancelled = True
        if dl.proc is None:
            # Still waiting for its record to reach the disk: there's no
            # worker to stop, and spawn() won't start one now.
            self.on_exit(dl, None)
            return {"ok": True}
        self.signal_worker(dl, signal.SIGTERM)
        threading.Timer(KILL_GRACE, self._kill_late, args=(dl,)).start()
        return {"ok": True}

    def _kill_late(self, dl):
        with self.sup.lock:
            if self.dl is dl:
                self.signal_worker(dl, signal.SIGKILL)

    def cmd_check_update(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") == "lan_drop":
            return {"ok": False, "error": "local_only", "detail": "Re-drop this game via QR LAN Drop to update."}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be checked for updates."}
        if rec["state"] != "installed" or self.installed_info(gid) is None:
            return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
        if self.dl and self.dl.gid == gid:
            return {"ok": False, "error": "downloading", "detail": "This game is currently downloading."}
        if gid in self._update_checks:
            return {"ok": True, "already": True}

        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        rec["update"] = {**prev, "state": "checking", "phase": "check", "error": None}
        self.write(rec)
        self.sup.broadcast({"event": "update_check", "id": gid, "state": "checking", "update": rec["update"]})
        self.changed(gid)

        a = self.sup.args
        b = rec.get("bundle") if isinstance(rec.get("bundle"), dict) else None
        is_bundle = b is not None or src.get("kind") == "bundle"
        cmd = [
            a.fetch_python, FETCH, "--check-update",
            "--url", norm_url, "--id", gid,
            "--library", self.root, "--downloads", self.downloads,
            "--stall", str(a.download_stall),
            "--caps", json.dumps(self.sup.caps, sort_keys=True),
            "--source-kind", "bundle" if is_bundle else "url",
        ]
        if rec.get("sha256"):
            cmd += ["--current-sha256", rec["sha256"]]
        cur_etag = (
            (b.get("etag") or b.get("weak_etag")) if b else None
        ) if is_bundle else (rec.get("etag") or rec.get("weak_etag"))
        cur_lm = (b.get("last_modified") if b else None) if is_bundle else rec.get("last_modified")
        cur_final_url = (b.get("final_url") if b else None) if is_bundle else rec.get("final_url")
        if cur_etag:
            cmd += ["--current-etag", cur_etag]
        if cur_lm:
            cmd += ["--current-last-modified", cur_lm]
        if cur_final_url:
            cmd += ["--current-final-url", cur_final_url]
        if rec.get("size") is not None:
            cmd += ["--current-size", str(rec["size"])]
        if b and b.get("release") is not None:
            cmd += ["--current-release", str(b["release"])]
        if getattr(a, "allow_private", False):
            cmd.append("--allow-private")
        self.seq += 1
        unit = None
        if a.scope:
            unit = f"couchmix-check-{os.getpid()}-{self.seq}"
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                   "-p", f"CPUWeight={a.fetch_cpu_weight}", "-p", f"MemoryMax={a.fetch_memory_max}",
                   "-p", "MemorySwapMax=0", "--"] + cmd

        chk = {"proc": None, "unit": unit, "cancelled": False}
        self._update_checks[gid] = chk
        threading.Thread(target=self._run_update_check, args=(gid, chk, cmd), daemon=True).start()
        return {"ok": True}

    def cmd_update(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        r = self.start_update(gid)
        if r.get("ok"):
            self.changed(gid)
        return r

    def cmd_discard_download(self, msg):
        """Discard download: what a download that stopped part way kept to
        resume from (a cancel's, an interrupted one's), gigabytes for a big
        game, goes. The game stays in the library, not installed."""
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        if self.dl and self.dl.gid == gid:
            return {"ok": False, "error": "downloading", "detail": "cancel the download first"}
        upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
        has_upd_partial = bool(
            rec["state"] == "installed"
            and ((upd and upd.get("partial")) or (self._sidecar_updating(gid) and os.path.exists(self.part(gid))))
        )
        if rec["state"] in ("installed", "unplayable") and not has_upd_partial:
            return {"ok": False, "error": "installed"}
        if has_upd_partial:
            freed = ((upd or {}).get("partial") or self.partial(gid) or {}).get("got") or 0
            unlink(self.part(gid))
            unlink(self.sidecar(gid))
            self.writer.dirty(self.downloads)
            if upd:
                new_upd = {**upd, "partial": None}
                if new_upd.get("state") in ("paused", "failed"):
                    if new_upd.get("sha256") or new_upd.get("version") or new_upd.get("release") is not None:
                        new_upd["state"] = "available"
                        new_upd["error"] = None
                    else:
                        new_upd = None
                rec["update"] = new_upd
            self.write(rec)
            self.sup.events.write("download_discarded", id=gid, freed=freed)
            self.changed(gid)
            return {"ok": True, "freed": freed}
        freed = (self.partial(gid) or {}).get("got") or 0
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        self.writer.dirty(self.downloads)
        # The part was what Resume would have picked up: without it, it's a
        # game to download, not a download that was cut off.
        interrupted = (rec.get("error") or {}).get("kind") == "interrupted"
        rec.update(partial=None, **({"state": "not_installed", "error": None} if interrupted else {}))
        self.write(rec)
        self.sup.events.write("download_discarded", id=gid, freed=freed)
        self.changed(gid)
        return {"ok": True, "freed": freed}

    def cmd_uninstall(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        if self.sup.running_game_id() == gid:
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        self.cancel_update_check(gid)
        self.drop_download(gid)
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        # The tree first, then the record: a crash in between leaves an
        # "installed" record with no tree, which reconcile turns into
        # not_installed. The other order would bring the tree back. The
        # writer syncs the directory before it renames the record in.
        removed = self.remove_tree(gid)
        rec.update(state="not_installed", error=None, partial=None, unplayable=None,
                   installed_at=None, bundle=None, update=None)
        self.write(rec)
        self.sup.events.write("uninstalled", id=gid, removed_cart=removed)
        self.changed(gid)
        return {"ok": True}

    def cmd_remove(self, msg):
        gid = msg.get("id")
        if gid not in self.games:
            return {"ok": False, "error": "no_such_game"}
        if self.sup.running_game_id() == gid:
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        self.cancel_update_check(gid)
        self.drop_download(gid)
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        # One rename takes the record and the cart away together. The writer
        # empties the trash once the rename is durable, or reconcile does
        # after a crash. A write of the record still queued would fail, or
        # land in the directory of the same game added again: drop it.
        self.writer.discard(self.record_path(gid))
        trash = os.path.join(self.root, f".trash-{gid}-{time.time_ns()}")
        try:
            os.rename(self.dir(gid), trash)
            self.writer.dirty(self.root)
            self.writer.rmtree(trash)
        except FileNotFoundError:
            pass  # already gone from the disk; forgetting it is all that's left
        self.drop_cache(gid)
        del self.games[gid]
        self.sup.failures.pop(gid, None)
        self.sup.events.write("removed", id=gid)
        self.changed(gid)
        return {"ok": True, "save_kept": any(save_files(self.save_dir(gid, p["id"]))[0] for p in self.profiles)}

    def cmd_clear_save(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        if self.sup.running_game_id() == gid:
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        moved = self.move_save_aside(self.save_dir(gid))
        if moved:  # nothing to clear isn't "cleared"
            self.played_entry(rec, self.active)["save_cleared_at"] = time.time()
        self.write(rec)
        self.sup.events.write("save_cleared", id=gid, moved_to=moved)
        self.changed(gid)
        return {"ok": True, "had_save": moved is not None, "moved_to": moved}

    def move_save_aside(self, path):
        """Never delete a save: rename its directory to <save>.cleared-<n>."""
        if not save_files(path)[0]:
            return None
        n = 1
        while os.path.exists(f"{path}.cleared-{n}"):
            n += 1
        dest = f"{path}.cleared-{n}"
        os.rename(path, dest)
        self.writer.dirty(os.path.dirname(path))
        return dest

    def cmd_storage(self, msg):
        st = os.statvfs(self.root)
        # What the trees unpacked to, as their install recorded it: not a
        # walk of every file, under the lock.
        carts = sum(self.tree_bytes(r) for g, r in self.games.items() if os.path.isdir(self.cart(g)))
        # The total is what's used plus what's free to use: not the blocks
        # ext4 keeps for root (5%, about 6 GB of the Pi's card), which no
        # game can ever have.
        used = st.f_blocks - st.f_bfree
        # The games' shader caches too: each up to 128 MiB, kept until its
        # game goes (uninstall, remove), which no other line counts.
        return {"ok": True, "free": st.f_bavail * st.f_frsize, "total": (used + st.f_bavail) * st.f_frsize,
                "reserve": self.sup.args.download_reserve, "carts_bytes": carts,
                "saves_bytes": du(self.saves_root), "downloads_bytes": du(self.downloads),
                "caches_bytes": du(self.caches_root), "games": len(self.games)}

    # ── profiles ──
    def load_profiles(self):
        """At start: profiles.json, or, when it's missing or can't be read,
        profiles made from the directories under saves/, so no save is ever
        without its profile: PROFILE_FIRST first, as Player 1, then the
        others, then any a delete had renamed aside. One that can't be read
        is kept, as profiles.json.bad-<n>."""
        d, base = os.path.split(self.profiles_path)
        try:
            names = os.listdir(d)
        except OSError:
            names = []
        for name in names:
            if name.startswith(base + ".tmp-"):
                unlink(os.path.join(d, name))  # a write cut off; the file is whole
        bad = error = None
        try:
            with open(self.profiles_path, "rb") as f:
                data = json.loads(f.read())
            self.profiles, self.active = parse_profiles(data)
            if data.get("active") != self.active:
                self.write_profiles()
            return
        except FileNotFoundError:
            kind = "profiles_created"
        except (OSError, ValueError, RecursionError) as e:
            kind, error = "profiles_rebuilt", str(e)
            n = 1
            while os.path.exists(f"{self.profiles_path}.bad-{n}"):
                n += 1
            bad = f"{self.profiles_path}.bad-{n}"
            try:
                os.rename(self.profiles_path, bad)
                self.writer.dirty(d)
            except OSError as e2:
                bad = f"not moved: {e2}"
        first = PROFILE_FIRST
        try:
            names = sorted(os.listdir(self.saves_root))
        except OSError:
            names = []
        others = [n for n in names if n != first and not n.startswith(".") and os.path.isdir(self.profile_dir(n))]
        skipped = [n for n in others if not valid_profile_id(n)]  # not a name a profile could have
        ids = [first] + [n for n in others if n not in skipped]
        # A profile part way through being deleted (cmd_delete_profile's
        # rename aside): with no list to say whether the delete got that far,
        # it stays a profile, and reconcile puts its saves back.
        for n in names:
            pid = trashed_profile(n)
            if pid and pid not in ids and os.path.isdir(os.path.join(self.saves_root, n)):
                ids.append(pid)
        now = time.time()
        self.profiles = [{"id": pid, "name": f"Player {i + 1}", "created": now}
                         for i, pid in enumerate(ids)]
        assign_avatars(self.profiles)
        self.active = first
        self.write_profiles()
        self.sup.events.write(kind, profiles=[p["id"] for p in self.profiles], active=self.active,
                              bad=bad, error=error, skipped=skipped)

    def write_profiles(self):
        data = {"version": 1, "active": self.active, "profiles": self.profiles}
        self.writer.write(self.profiles_path, (json.dumps(data, indent=1) + "\n").encode())

    def profile(self, pid):
        return next((p for p in self.profiles if p["id"] == pid), None)

    def profile_list(self):
        return [{k: p[k] for k in ("id", "name", "avatar")} for p in self.profiles]

    def no_saves_dir(self, pid):
        """True if the profile has no saves directory (an empty one is
        removed)."""
        path = self.profile_dir(pid)
        try:
            if os.listdir(path):
                return False
            os.rmdir(path)
        except FileNotFoundError:
            pass
        return True

    def profiles_changed(self, library=False):
        """profiles.json is queued; every client hears. library: every
        summary changed too (another active profile)."""
        self.sup.broadcast({"event": "profiles", "profiles": self.profile_list(), "active": self.active})
        if library:
            self.changed(None)

    def check_name(self, name, skip=None):
        """-> (the name to keep, None) or (None, the error reply)."""
        clean = clean_profile_name(name)
        if clean is None:
            return None, {"ok": False, "error": "bad_name",
                          "detail": f"a name is 1 to {PROFILE_NAME_MAX} letters, numbers or symbols"}
        if any(p["name"].casefold() == clean.casefold() and p["id"] != skip for p in self.profiles):
            return None, {"ok": False, "error": "name_taken", "detail": f"there's a {clean} already"}
        return clean, None

    @staticmethod
    def no_such_profile():
        return {"ok": False, "error": "no_such_profile", "detail": "there's no such profile"}

    def cmd_profiles(self, msg):
        return {"ok": True, "profiles": self.profile_list(), "active": self.active, "max": PROFILE_MAX}

    def cmd_add_profile(self, msg):
        """Only profiles.json: saves/<id>/ is made by its first launch."""
        name, err = self.check_name(msg.get("name"))
        if err:
            return err
        if len(self.profiles) >= PROFILE_MAX:
            return {"ok": False, "error": "too_many", "detail": f"{PROFILE_MAX} profiles at most"}
        if "avatar" in msg and not valid_avatar(msg["avatar"]):
            return {"ok": False, "error": "bad_avatar", "detail": f"an avatar is 0 to {PROFILE_AVATARS - 1}"}
        pid = None
        while pid is None or self.profile(pid) or os.path.lexists(self.profile_dir(pid)):
            pid = "p" + secrets.token_hex(4)  # never someone's saves left behind
        self.profiles.append({"id": pid, "name": name, "avatar": msg.get("avatar"),
                              "created": time.time()})
        assign_avatars(self.profiles)
        self.write_profiles()
        self.sup.events.write("profile_added", id=pid, name=name, avatar=self.profiles[-1]["avatar"])
        self.profiles_changed()
        return {"ok": True, "id": pid}

    def cmd_edit_profile(self, msg):
        p = self.profile(msg.get("id"))
        if not p:
            return self.no_such_profile()
        name = p["name"]
        if msg.get("name") is not None:
            name, err = self.check_name(msg["name"], skip=p["id"])
            if err:
                return err
        avatar = msg.get("avatar", p["avatar"])
        if not valid_avatar(avatar):
            return {"ok": False, "error": "bad_avatar", "detail": f"an avatar is 0 to {PROFILE_AVATARS - 1}"}
        if (name, avatar) != (p["name"], p["avatar"]):
            p.update(name=name, avatar=avatar)
            self.write_profiles()
            self.sup.events.write("profile_edited", id=p["id"], name=name, avatar=avatar)
            self.profiles_changed()
        return {"ok": True}

    def cmd_set_profile(self, msg):
        """A game belongs to the profile that launched it: no switching
        while there's one (launching, running or paused)."""
        pid = msg.get("id")
        if not self.profile(pid):
            return self.no_such_profile()
        if pid == self.active:
            return {"ok": True, "active": pid, "changed": False}
        if self.sup.game is not None:
            return {"ok": False, "error": "game", "detail": "close the game first"}
        before, self.active = self.active, pid
        self.write_profiles()
        self.sup.events.write("profile_set", id=pid, before=before)
        self.profiles_changed(library=True)
        return {"ok": True, "active": pid, "changed": True}

    def cmd_delete_profile(self, msg):
        """The profile, its saves (saves/<id>/, renamed aside and then
        deleted, as cmd_remove does a game's directory) and its history in
        every record. profiles.json is durable before the saves go: if the
        console goes down in between, reconcile puts them back."""
        pid = msg.get("id")
        if not valid_profile_id(pid) or not self.profile(pid):
            return self.no_such_profile()
        if len(self.profiles) == 1:
            return {"ok": False, "error": "last_profile", "detail": "there must be one profile"}
        game = self.sup.game
        if game is not None and game.profile == pid:
            return {"ok": False, "error": "game", "detail": "close the game first"}
        trash = os.path.join(self.saves_root, f".trash-{pid}-{time.time_ns()}")
        try:
            os.rename(self.profile_dir(pid), trash)
            removed = True
        except FileNotFoundError:
            removed = False  # never launched anything
        self.profiles.remove(self.profile(pid))
        if self.active == pid:
            self.active = self.profiles[0]["id"]
        self.write_profiles()
        if removed:
            self.writer.dirty(self.saves_root)
            self.writer.after(lambda: None)  # profiles.json and the rename durable first
            self.writer.rmtree(trash)
        for rec in self.games.values():
            played = rec.get("played")
            if isinstance(played, dict) and pid in played:
                del played[pid]
                self.write(rec)
        self.sup.events.write("profile_deleted", id=pid, saves_removed=removed, active=self.active)
        self.profiles_changed(library=True)
        return {"ok": True, "active": self.active, "saves_removed": removed}

    def _on_lan_drop_change(self, st):
        self.sup.events.write(
            "lan_drop",
            active=st.get("active"),
            port=st.get("port"),
            drops_count=len(st.get("drops") or ()),
        )
        self.sup.broadcast({"event": "lan_drop", **st})

    def _make_local_pacer(self):
        """Return a progress(done, total) callback that paces local extraction/copying
        to fetch.SLOW_RATE while a game is in front (self.game_front)."""
        pace_mark = [None]

        def _pace(done, _total):
            if not self.game_front:
                pace_mark[0] = None
                return
            now = time.monotonic()
            mark = pace_mark[0]
            if mark is None or done < mark[1]:
                pace_mark[0] = (now, done)
                return
            t0, d0 = mark
            ahead = (done - d0) / fetch.SLOW_RATE - (now - t0)
            if ahead > 0:
                time.sleep(min(ahead, 1.0))

        return _pace

    def _on_lan_drop_file(self, staged_path, ident):
        try:
            with self._install_lock:
                return self._install_lan_cart(staged_path, ident)
        finally:
            unlink(staged_path)

    def _install_lan_cart(self, staged_path, ident):
        sha = ident.get("sha256") or ""
        if len(sha) < 16:
            return {"ok": False, "error": "bad_hash", "detail": "Missing file hash"}
        ident_uri = f"landrop://{sha[:16]}"
        gid = urls.game_id(ident_uri)
        fname = os.path.basename(staged_path)
        staged_size = int(ident.get("size") or os.path.getsize(staged_path))

        created_new_record = False
        new_record = None
        with self.sup.lock:
            existing = self.games.get(gid)
            if existing is not None and existing.get("state") == "installed" and self.installed_info(gid) is not None:
                return {"ok": True, "id": gid, "game_id": gid, "duplicate": True, "status": "installed"}
            if self.dl and self.dl.gid == gid:
                return {"ok": False, "error": "downloading", "detail": "Game is currently downloading"}
            os.makedirs(self.dir(gid), exist_ok=True)
            self.writer.dirty(self.root)
            # Record-before-tree (#38): persist game.json BEFORE committing root/ so a crash
            # never leaves an orphaned cart tree without a library record.
            if existing is None:
                rec = self.new_record(ident_uri, ident_uri, gid)
                rec["name"] = urls.display_text(str(ident.get("title") or fname), 100)
                rec["name_source"] = "lan_drop"
                rec["source"] = {"kind": "lan_drop", "sha256": sha, "filename": fname}
                self.games[gid] = new_record = rec
                self.write(rec)
                created_new_record = True
        if created_new_record:
            self.writer.flush(timeout=5.0)

        pacer = self._make_local_pacer()
        root_part = os.path.join(self.dir(gid), f"root.part-{secrets.token_hex(4)}")
        try:
            res = validate.validate(staged_path, url=ident_uri, caps=self.sup.caps, progress=pacer)
            if not res["ok"]:
                raise validate.Refused(res["reason"], res["detail"])
            needed = res["unpacked_total"] + res["files"] * fetch.BLOCK + self.sup.args.download_reserve
            if fetch.free_bytes(self.dir(gid)) < needed:
                raise validate.Refused("no_space", "Not enough free space to install the cartridge")
            validate.extract(staged_path, root_part, progress=pacer)

            now = time.time()
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            source_rec = {
                "kind": "lan_drop",
                "sha256": sha,
                "filename": fname,
                "dropped_at": now_iso,
            }
            installed_payload = {
                "version": 1,
                "url": ident_uri,
                "size": staged_size,
                "sha256": sha,
                "etag": None,
                "last_modified": None,
                "final_url": None,
                "redirects": [],
                "insecure": False,
                "installed_at": now,
                "source": source_rec,
                "validation": res,
            }
            inst_new = self.installed_path(gid) + ".new"
            old_backup = None
            with self.sup.lock:
                rec = self.games.get(gid)
                if rec is not (existing if existing is not None else new_record):
                    # The upload must not resurrect a removed tile.
                    shutil.rmtree(root_part, ignore_errors=True)
                    return {"ok": False, "error": "no_such_game", "detail": "Game was removed before commit"}
                fetch.write_json_atomic(inst_new, installed_payload, sync=True)
                root_dest = self.cart(gid)
                if os.path.lexists(root_dest):
                    old_backup = os.path.join(self.dir(gid), f".root-old-{time.time_ns()}")
                    os.rename(root_dest, old_backup)
                os.rename(root_part, root_dest)
                os.replace(inst_new, self.installed_path(gid))
                self.apply_validation(rec, res)
                if ident.get("title") and rec.get("name_source") != "manifest":
                    rec["name"] = ident["title"]
                    rec["name_source"] = "lan_drop"
                rec.update(
                    state="installed",
                    source=source_rec,
                    size=installed_payload["size"],
                    sha256=sha,
                    installed_at=now,
                    error=None,
                    unplayable=None,
                )
                self.write(rec)
                self.sup.events.write("lan_drop_installed", id=gid, title=rec.get("name"))
                self.changed(gid)
            fsync_dir(self.dir(gid))
            if old_backup and os.path.lexists(old_backup):
                shutil.rmtree(old_backup, ignore_errors=True)
        except validate.Refused as e:
            if os.path.lexists(root_part):
                shutil.rmtree(root_part, ignore_errors=True)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid) is new_record:
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            return {"ok": False, "error": getattr(e, "kind", None) or getattr(e, "reason", "invalid_cart"), "detail": e.detail}
        except OSError as e:
            if os.path.lexists(root_part):
                shutil.rmtree(root_part, ignore_errors=True)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid) is new_record:
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            return {"ok": False, "error": "io_error", "detail": str(e)}
        return {"ok": True, "id": gid, "game_id": gid, "status": "installed", "duplicate": False}

    def _release_sup_lock_all(self):
        """Release self.sup.lock if owned by the current thread (RLock), returning count."""
        lock = getattr(self.sup, "lock", None)
        rlock_types = tuple(
            t for t in (type(threading.RLock()), getattr(threading, "_PyRLock", None)) if t is not None
        )
        if lock is None or not isinstance(lock, rlock_types):
            return 0
        released = 0
        while True:
            try:
                lock.release()
                released += 1
            except RuntimeError:
                break
        return released

    def _reacquire_sup_lock(self, count):
        lock = getattr(self.sup, "lock", None)
        if lock is not None:
            for _ in range(count):
                lock.acquire()

    def cmd_lan_drop_start(self, msg):
        self.stop_lan_drop()
        staging_dir = os.path.join(self.caches_root, "lan-drop-staging", secrets.token_hex(6))
        srv = lan_drop.LanDropServer(
            staging_dir=staging_dir, bind_host="0.0.0.0",
            on_drop=self._on_lan_drop_file, on_change=self._on_lan_drop_change,
        )
        try:
            st = srv.start()
        except (ValueError, OSError, RuntimeError) as e:
            shutil.rmtree(staging_dir, ignore_errors=True)
            return {"ok": False, "error": "lan_drop_start_failed", "detail": str(e)}
        with self._lan_drop_lock:
            self._lan_drop_server = srv
        token_hint = (srv.token or "")[:6]
        return {"ok": True, **st, "token_hint": token_hint}

    def stop_lan_drop(self):
        with self._lan_drop_lock:
            srv = self._lan_drop_server
            self._lan_drop_server = None
        if srv is None:
            return False
        staging_dir = srv.staging_dir
        released = self._release_sup_lock_all()
        try:
            srv.stop()
        finally:
            if staging_dir:
                shutil.rmtree(staging_dir, ignore_errors=True)
            self._reacquire_sup_lock(released)
        return True

    def cmd_lan_drop_stop(self, msg=None):
        was_active = self.stop_lan_drop()
        if not was_active:
            self.sup.broadcast({
                "event": "lan_drop",
                "active": False,
                "url": "",
                "port": None,
                "drops": [],
            })
        return {"ok": True, "active": False}

    def cmd_lan_drop_status(self, msg=None):
        with self._lan_drop_lock:
            srv = self._lan_drop_server
        if srv is not None and srv.active:
            st = srv.status()
            return {"ok": True, **st, "token_hint": (srv.token or "")[:6]}
        return {
            "ok": True,
            "active": False,
            "url": "",
            "port": None,
            "drops": [],
        }

    def close(self):
        self.closing = True
        for gid in list(self._update_checks):
            self.cancel_update_check(gid)
        self.stop_lan_drop()

    def cancel_update_check(self, gid):
        chk = self._update_checks.pop(gid, None)
        if not chk:
            return
        chk["cancelled"] = True
        proc = chk.get("proc")
        if proc is not None:
            try:
                os.kill(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.kill(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        unit = chk.get("unit")
        if unit:
            subprocess.run(["systemctl", "--user", "reset-failed", unit + ".scope"], capture_output=True)

    def _run_update_check(self, gid, chk, cmd):
        proc = None
        last_line = None
        rc = None
        err_msg = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                start_new_session=True,
            )
            chk["proc"] = proc
            if chk["cancelled"] or self.closing:
                try:
                    os.kill(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            for line in proc.stdout:
                try:
                    last_line = json.loads(line)
                except (ValueError, RecursionError):
                    continue
            proc.stdout.close()
            rc = proc.wait()
        except OSError as e:
            err_msg = str(e)
        with self.sup.lock:
            self._on_update_check_done(gid, chk, last_line, rc, err_msg)

    def _on_update_check_done(self, gid, chk, msg, rc, err_msg):
        if self._update_checks.get(gid) is chk:
            del self._update_checks[gid]
        if chk.get("unit"):
            subprocess.run(["systemctl", "--user", "reset-failed", chk["unit"] + ".scope"], capture_output=True)
        if chk["cancelled"] or self.closing:
            return
        rec = self.games.get(gid)
        if rec is None or rec["state"] != "installed":
            return
        if self.dl and self.dl.gid == gid:
            return

        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        existing_partial = prev.get("partial") or (self.partial(gid) if self._sidecar_updating(gid) else None)
        now = time.time()
        if isinstance(msg, dict) and msg.get("state") == "checked":
            status = msg.get("status")
            if status == "update_available":
                rec["update"] = {
                    "state": "available",
                    "version": msg.get("version"),
                    "release": msg.get("release"),
                    "size": msg.get("size"),
                    "sha256": msg.get("sha256"),
                    "cart_url": msg.get("cart_url"),
                    "etag": msg.get("etag"),
                    "last_modified": msg.get("last_modified"),
                    "bundle_etag": msg.get("bundle_etag"),
                    "bundle_last_modified": msg.get("bundle_last_modified"),
                    "checked_at": now,
                    "error": None,
                    "partial": existing_partial,
                }
            elif status == "up_to_date":
                if isinstance(rec.get("bundle"), dict):
                    if msg.get("bundle_etag"):
                        rec["bundle"]["etag"] = msg["bundle_etag"]
                    if msg.get("bundle_weak_etag"):
                        rec["bundle"]["weak_etag"] = msg["bundle_weak_etag"]
                    if msg.get("bundle_last_modified"):
                        rec["bundle"]["last_modified"] = msg["bundle_last_modified"]
                if existing_partial or self._sidecar_updating(gid):
                    unlink(self.part(gid))
                    unlink(self.sidecar(gid))
                    self.writer.dirty(self.downloads)
                rec["update"] = {
                    "state": "up_to_date",
                    "checked_at": now,
                    "error": None,
                    "partial": None,
                }
            else:
                rec["update"] = {
                    "state": "unknown",
                    "checked_at": now,
                    "error": None,
                    "partial": existing_partial,
                }
        else:
            err = (msg.get("error") if isinstance(msg, dict) else None) or {
                "kind": "interrupted",
                "retryable": True,
                "detail": err_msg or f"update check failed (exit {rc})",
            }
            rec["update"] = {
                **prev,
                "state": "failed",
                "phase": "check",
                "error": err,
                "checked_at": now,
                "partial": existing_partial,
            }
        self.write(rec)
        self.sup.broadcast({
            "event": "update_check",
            "id": gid,
            "state": rec["update"]["state"],
            "update": rec["update"],
        })
        self.changed(gid)
    # ── downloads ──
    def start_download(self, gid):
        rec = self.games[gid]
        if self.sup.running_game_id() == gid:
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") == "lan_drop":
            return {"ok": False, "error": "local_only", "detail": "Re-drop this game via QR LAN Drop to reinstall."}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be downloaded directly."}
        if self.dl:
            if self.dl.gid == gid:
                return {"ok": True, "already": True}
            return {"ok": False, "error": "busy", "busy": self.dl.gid}
        if rec["state"] == "installed" or self.installed_info(gid) is not None:
            return {"ok": False, "error": "already_installed"}
        dl = Download(gid)
        self.dl = dl
        rec.update(state="downloading", error=None, unplayable=None)
        self.write(rec)
        self.event(dl, "connecting")
        # The worker puts its tree into library/<id>/. Before it can, the
        # record and the directory must be on disk, or a crash could leave
        # a tree with no record (or an old record that says "installed").
        # The writer starts it once they are; the loop doesn't wait.
        self.writer.after(lambda: self.spawn(dl))
        return {"ok": True}

    def start_update(self, gid):
        rec = self.games[gid]
        sup_game = getattr(self.sup, "game", None)
        if self.sup.running_game_id() == gid or (sup_game is not None and getattr(sup_game, "game_id", None) == gid):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") == "lan_drop":
            return {"ok": False, "error": "local_only", "detail": "Re-drop this game via QR LAN Drop to update."}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be updated directly."}
        if rec["state"] != "installed" or self.installed_info(gid) is None:
            return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
        if self.dl:
            if self.dl.gid == gid:
                return {"ok": True, "already": True}
            return {"ok": False, "error": "busy", "busy": self.dl.gid}
        self.cancel_update_check(gid)
        dl = Download(gid, updating=True)
        self.dl = dl
        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        rec["update"] = {**prev, "state": "downloading", "phase": "download", "error": None}
        self.write(rec)
        self.event(dl, "connecting")
        self.changed(gid)
        self.writer.after(lambda: self.spawn(dl))
        return {"ok": True}

    def spawn(self, dl):
        """On the writer's thread, everything queued before the download
        now durable."""
        with self.sup.lock:
            if self.dl is not dl or self.closing:
                return  # cancelled, uninstalled or removed meanwhile, or shutting down
            gid = dl.gid
            a = self.sup.args
            rec = self.games[gid]
            cmd = [a.fetch_python, FETCH, "--url", rec["normalized_url"], "--id", gid,
                   "--library", self.root, "--downloads", self.downloads,
                   "--stall", str(a.download_stall), "--reserve", str(a.download_reserve),
                   "--caps", json.dumps(self.sup.caps, sort_keys=True)]
            cmd += ["--front-flag", self.front_flag()]
            if dl.updating:
                cmd.append("--replace")
                if rec.get("sha256"):
                    cmd += ["--current-sha256", rec["sha256"]]
                b = rec.get("bundle")
                if isinstance(b, dict) and b.get("release") is not None:
                    cmd += ["--current-release", str(b["release"])]
            if getattr(a, "allow_private", False):
                cmd.append("--allow-private")
            unit = None
            self.seq += 1
            if a.scope:
                # Like a game: a scope of its own, so it doesn't inherit the
                # supervisor's CPUWeight=200, and a memory cap for validation.
                unit = f"couchmix-fetch-{os.getpid()}-{self.seq}"
                cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                       "-p", f"CPUWeight={a.fetch_cpu_weight}", "-p", f"MemoryMax={a.fetch_memory_max}",
                       "-p", "MemorySwapMax=0", "--"] + cmd
            try:
                os.makedirs(self.downloads, exist_ok=True)
                log_dir = os.path.join(a.results, "downloads")
                os.makedirs(log_dir, exist_ok=True)
                with open(os.path.join(log_dir, f"{gid}.log"), "a") as log:
                    dl.proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=log,
                        text=True,
                        start_new_session=True,
                    )
            except OSError as e:
                dl.final = {"state": "interrupted", "error": {
                    "kind": "interrupted", "retryable": True, "detail": f"the download couldn't start: {e}"}}
                self.on_exit(dl, None)
                return
            dl.unit = unit
            self.write_pidfile()
            self.sup.events.write("download_start", id=gid, pid=dl.proc.pid, unit=unit, cmd=cmd)
            threading.Thread(target=self.read_worker, args=(dl,), daemon=True).start()

    def write_pidfile(self):
        try:
            if self.dl and self.dl.proc:
                with open(self.pidfile(), "w") as f:
                    f.write(f"{self.dl.proc.pid} {self.dl.unit or ''}\n")
            else:
                unlink(self.pidfile())
        except OSError:
            pass

    def signal_worker(self, dl, sig):
        if dl.proc is None:
            return
        try:
            os.kill(dl.proc.pid, sig)
        except ProcessLookupError:
            pass

    def set_front(self, front):
        """A game is launching or in front (the supervisor's state), or
        not: a download's verifying goes at fetch's --slow-rate meanwhile,
        so a big cart's pass over the card doesn't starve the game's own
        reads. Said with front_flag, which the
        worker looks at as it reads: signals for this could arrive in the
        wrong order, or before the worker had a handler."""
        if front == self.game_front:
            return
        self.game_front = front
        try:
            if front:
                open(self.front_flag(), "w").close()
            else:
                unlink(self.front_flag())
        except OSError as e:
            self.sup.events.write("front_flag_failed", error=str(e))

    def drop_download(self, gid):
        """Kill this game's download outright, and forget it: its outcome
        no longer matters, the game is being uninstalled or removed."""
        dl = self.dl
        if not dl or dl.gid != gid:
            return
        dl.dropped = True
        if dl.proc:
            self.signal_worker(dl, signal.SIGKILL)
            try:
                dl.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self.dl = None
        self.write_pidfile()
        self.sup.events.write("download_dropped", id=gid)
        self.event(dl, "cancelled")

    def event(self, dl, state, error=None, progress=False):
        """progress: the same state as the last event, further on."""
        dl.last_event = time.monotonic()
        msg = {"event": "download", "id": dl.gid, "state": state, "got": dl.got, "total": dl.total,
               "rate": dl.rate, "checked": dl.checked, "to_check": dl.to_check, "error": error,
               "updating": dl.updating}
        # Progress can be skipped for a client that's behind; the next one
        # says the same and more. State changes can't.
        self.sup.broadcast(msg, droppable=state == "downloading" or progress)
        if state != "downloading" and not progress:
            self.sup.events.write("download", **{k: v for k, v in msg.items() if k != "event"})

    def read_worker(self, dl):
        for line in dl.proc.stdout:
            try:
                msg = json.loads(line)
            except (ValueError, RecursionError):
                continue
            with self.sup.lock:
                self.on_line(dl, msg)
        dl.proc.stdout.close()
        rc = dl.proc.wait()
        with self.sup.lock:
            self.on_exit(dl, rc)

    def on_line(self, dl, msg):
        if dl.dropped:
            return
        state = msg.get("state")
        dl.got = msg.get("got", dl.got)
        dl.total = msg.get("total", dl.total)
        dl.rate = msg.get("rate", dl.rate)
        dl.checked = msg.get("checked", dl.checked)
        dl.to_check = msg.get("to_check", dl.to_check)
        if state in ("installed", "up_to_date", "failed", "interrupted", "cancelled"):
            dl.final = msg
            return
        changed = state != dl.state
        dl.state = state
        if changed or time.monotonic() - dl.last_event >= PROGRESS_EVERY:
            self.event(dl, state, progress=not changed)

    def on_exit(self, dl, rc):
        if self.dl is dl:
            self.dl = None
            self.write_pidfile()
        rec = self.games.get(dl.gid)
        if dl.dropped or rec is None:
            return
        if dl.unit:
            subprocess.run(["systemctl", "--user", "reset-failed", dl.unit + ".scope"], capture_output=True)
        msg = dl.final
        if msg is None:
            # Killed before it could say: SIGKILL after a cancel, the OOM
            # killer, a crash. The part is still there to resume from.
            if dl.cancelled:
                msg = {"state": "cancelled"}
            else:
                msg = {"state": "interrupted", "error": {
                    "kind": "interrupted", "retryable": True,
                    "detail": f"the download stopped unexpectedly (exit {rc})"}}
        state = msg["state"]
        err = msg.get("error")
        dl.state = state
        self.sup.events.write("download_end", id=dl.gid, rc=rc, state=state, error=err,
                              took=time.monotonic() - dl.started, updating=dl.updating)
        # A worker killed while it unpacked, or between its rename and its
        # installed.json, leaves half a tree: it goes (or restores .root-old-*).
        self.clear_half_install(dl.gid)
        inst = self.installed_info(dl.gid)
        if dl.updating:
            if state == "installed" and inst is not None:
                b = msg.get("bundle") if isinstance(msg.get("bundle"), dict) else inst.get("bundle")
                src = {"kind": "bundle" if b else "url"}
                self.apply_validation(rec, msg.get("validation") or {}, bundle_info=b)
                rec.update(state="installed", size=msg.get("size"), sha256=msg.get("sha256"),
                           etag=msg.get("etag"), weak_etag=msg.get("weak_etag"),
                           last_modified=msg.get("last_modified"),
                           final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                           insecure=bool(msg.get("insecure")), installed_at=time.time(),
                           source=src, bundle=b, update=None, error=None, unplayable=None, partial=None,
                           failures=0, launch_pending=False)
                self.sup.failures.pop(dl.gid, None)
                self.drop_cache(dl.gid)
            elif inst is not None and inst.get("sha256") != rec.get("sha256"):
                self.reconcile_one(rec, [])
                if rec["state"] == "installed":
                    state, err = "installed", None
                    dl.state = state
                    rec.update(failures=0, launch_pending=False)
                    self.sup.failures.pop(dl.gid, None)
                    self.drop_cache(dl.gid)
            elif state == "up_to_date":
                if isinstance(msg.get("bundle"), dict):
                    new_b = dict(msg["bundle"])
                    old_b = rec.get("bundle") if isinstance(rec.get("bundle"), dict) else None
                    if old_b and old_b.get("release") is not None:
                        new_rel = new_b.get("release")
                        if new_rel is None or new_rel < old_b["release"]:
                            new_b["release"] = old_b["release"]
                    rec["bundle"] = new_b
                if not rec.get("bundle"):
                    if msg.get("etag"):
                        rec["etag"] = msg["etag"]
                    if msg.get("weak_etag"):
                        rec["weak_etag"] = msg["weak_etag"]
                    if msg.get("last_modified"):
                        rec["last_modified"] = msg["last_modified"]
                rec.update(
                    state="installed",
                    update={"state": "up_to_date", "checked_at": time.time(), "error": None, "partial": None},
                )
            elif state == "cancelled":
                p = self.partial(dl.gid)
                prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
                if p:
                    rec["update"] = {**prev, "state": "paused", "phase": "download", "error": None, "partial": p}
                elif prev.get("sha256") or prev.get("version") or prev.get("release") is not None:
                    rec["update"] = {**prev, "state": "available", "phase": "download", "error": None, "partial": None}
                else:
                    rec["update"] = None
                rec["state"] = "installed"
            else:
                p = self.partial(dl.gid)
                prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
                rec["state"] = "installed"
                rec["update"] = {
                    **prev,
                    "state": "failed",
                    "phase": "download",
                    "error": err,
                    "partial": p,
                    "checked_at": time.time(),
                }
        elif state == "installed" and inst is not None:
            b = msg.get("bundle") if isinstance(msg.get("bundle"), dict) else inst.get("bundle")
            src = {"kind": "bundle" if b else "url"}
            self.apply_validation(rec, msg.get("validation") or {}, bundle_info=b)
            rec.update(state="installed", size=msg.get("size"), sha256=msg.get("sha256"),
                       etag=msg.get("etag"), weak_etag=msg.get("weak_etag"),
                       last_modified=msg.get("last_modified"),
                       final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                       insecure=bool(msg.get("insecure")), installed_at=time.time(),
                       source=src, bundle=b, update=None, error=None, unplayable=None, partial=None)
        elif inst is not None:
            # An install in place, but no "installed" from the worker: it was
            # killed between its installed.json and its last line (the
            # SIGKILL after a cancel's grace, the OOM killer). Left as it
            # was, the game couldn't be played (not installed) or downloaded
            # (a tree is there) until a restart. The disk decides, as after
            # a restart.
            self.reconcile_one(rec, [])
            if rec["state"] == "installed":
                state, err = rec["state"], None
                dl.state = state
        elif state == "installed":
            # Says installed, but there's no tree: removed underneath it.
            rec.update(state="not_installed", error=None)
        elif state == "cancelled":
            # The player's Cancel, or anything else that stopped the worker
            # (a shutdown stops its scope too): what it got stays, and
            # Resume picks it up. Discard download (cmd_discard_download)
            # is what gives the space back, after a question.
            rec.update(state="not_installed", error=None, partial=self.partial(dl.gid))
        elif err and err.get("kind") == "invalid_cart":
            if msg.get("validation"):
                self.apply_validation(rec, msg["validation"])
            self.set_unplayable(rec, err.get("reason"), err.get("detail"), "validation")
            rec.update(error=err, partial=None)
        elif err and err.get("kind") == "offline":
            rec.update(state="not_installed", error=err, partial=self.partial(dl.gid))
        else:
            rec.update(state="failed", error=err, partial=self.partial(dl.gid))
        self.write(rec)
        self.event(dl, state, err)
        self.changed(dl.gid)

    def _sidecar_updating(self, gid):
        try:
            with open(self.sidecar(gid)) as f:
                sc = json.load(f)
            return isinstance(sc, dict) and bool(sc.get("updating"))
        except (OSError, ValueError, RecursionError):
            return False

    def partial(self, gid):
        try:
            got = os.path.getsize(self.part(gid))
        except OSError:
            return None
        total = None
        try:
            with open(self.sidecar(gid)) as f:
                total = json.load(f).get("total")
        except (OSError, ValueError, RecursionError, AttributeError):
            pass
        return {"got": got, "total": total}

    # ── after a game runs ──
    def record_run(self, gid, started_wall, ran_s, reason, detail, rc, memory_peak, tasks_peak=None):
        rec = self.games.get(gid)
        if not rec:
            return
        rec["last_run"] = {"started": started_wall, "ran_s": round(ran_s, 2), "reason": reason,
                           "detail": detail, "rc": rc, "memory_peak": memory_peak, "tasks_peak": tasks_peak}
        if memory_peak:
            rec["memory_peak_max"] = max(rec.get("memory_peak_max") or 0, memory_peak)
        if tasks_peak:  # the most tasks it has had at once, for TasksMax
            rec["tasks_peak_max"] = max(rec.get("tasks_peak_max") or 0, tasks_peak)
        if reason in UNPLAYABLE_REASONS:
            self.set_unplayable(rec, reason, detail, "runner")
        self.write(rec)
        self.changed(gid)

    def record_info(self, gid, save_size):
        """The shim's I line: the save cap the game ran with."""
        rec = self.games.get(gid)
        if rec and rec.get("save_size") != save_size:
            rec["save_size"] = save_size
            self.write(rec)

    def set_failures(self, gid, count, pending):
        """The supervisor's failure count for the game, and whether a launch
        of it is under way. Written only when they change."""
        rec = self.games.get(gid)
        if rec is not None and (rec.get("failures"), rec.get("launch_pending")) != (count, pending):
            rec["failures"], rec["launch_pending"] = count, pending
            self.write(rec)

    def played_by(self, rec, profile=None):
        """rec's history for a profile (the active one by default), to
        read: {} for none."""
        played = rec.get("played")
        v = played.get(profile or self.active) if isinstance(played, dict) else None
        return v if isinstance(v, dict) else {}

    def played_entry(self, rec, profile):
        """The same, to change: made if there's none."""
        if not isinstance(rec.get("played"), dict):
            rec["played"] = {}
        v = rec["played"].get(profile)
        if not isinstance(v, dict):
            v = rec["played"][profile] = {"last_played": None, "playtime_s": 0, "play_count": 0}
        return v

    def mark_played(self, gid, profile):
        """At launch, for the profile it's for. Returns last_played and
        play_count as they were, for a launch that's cancelled
        (unmark_played)."""
        rec = self.games[gid]
        old = self.played_by(rec, profile)
        before = (old.get("last_played"), old.get("play_count") or 0, bool(old))
        played = self.played_entry(rec, profile)
        played["last_played"] = time.time()
        played["play_count"] = before[1] + 1
        self.write(rec)
        self.changed(gid)
        return before

    def unmark_played(self, gid, before, profile):
        """A launch cancelled before its first frame wasn't a play: last_played
        and play_count go back to mark_played's before, and a profile that
        had never played it hasn't."""
        rec = self.games.get(gid)
        if rec is None or before is None:
            return
        last, count, existed = before
        played = self.played_entry(rec, profile)
        if not existed and not played.get("playtime_s") and set(played) <= set(PLAYED):
            del rec["played"][profile]
        else:
            played["last_played"], played["play_count"] = last, count
        self.write(rec)

    def playtime(self, gid, profile=None):
        """The profile's playtime_s for the game (the active profile's by
        default); 0 for none, or one that isn't a number."""
        v = self.played_by(self.games.get(gid) or {}, profile).get("playtime_s")
        return v if type(v) in (int, float) and v >= 0 else 0

    def add_playtime(self, gid, seconds, profile):
        """Seconds more in front, for the profile playing. Not a change the
        launcher's lists need to hear about: the game page reads it when it
        opens."""
        rec = self.games.get(gid)
        if rec is not None and seconds > 0:
            total = round(self.playtime(gid, profile) + seconds, 2)
            self.played_entry(rec, profile)["playtime_s"] = total
            self.write(rec)

    # ── the tree ──
    def installed_info(self, gid):
        """installed.json, when there's a tree beside it: {size, sha256,
        validation, ...}. None when there's no install, or only half of one."""
        root = self.cart(gid)
        if os.path.islink(root) or not os.path.isdir(root):
            return None
        try:
            with open(self.installed_path(gid)) as f:
                inst = json.load(f)
        except (OSError, ValueError, RecursionError):
            return None
        if (not isinstance(inst, dict) or type(inst.get("size")) is not int or not isinstance(inst.get("sha256"), str)
                or not isinstance(inst.get("validation"), dict) or not inst["validation"].get("ok")):
            return None
        return inst

    def tree_file(self, gid, rel):
        """True if rel (a path from the record) is a regular file in the tree."""
        if not mf.path_inside(rel):
            return False
        try:
            return stat.S_ISREG(os.lstat(os.path.join(self.cart(gid), *rel.split("/"))).st_mode)
        except OSError:
            return False

    @staticmethod
    def tree_bytes(rec):
        """What the installed tree unpacked to, from its validation."""
        n = (rec.get("validation") or {}).get("unpacked_total")
        return n if type(n) is int else 0

    def trash(self, path):
        """Rename path aside (into library/.trash-*) and have the writer
        delete it once the rename is durable. True if it was there."""
        if not os.path.lexists(path):
            return False
        gid = os.path.basename(os.path.dirname(path))
        trash = os.path.join(self.root, f".trash-{gid}-{os.path.basename(path)}-{time.time_ns()}")
        os.rename(path, trash)
        self.writer.dirty(os.path.dirname(path))
        self.writer.dirty(self.root)
        self.writer.rmtree(trash)
        return True

    def remove_tree(self, gid):
        """Uninstall's: installed.json first, so a crash part way leaves
        half an install, which reconcile clears; then the tree, and its
        shader cache, which no other tree can use."""
        had = unlink(self.installed_path(gid))
        self.writer.dirty(self.dir(gid))
        had = self.trash(self.cart(gid)) or had
        self.trash(self.root_part(gid))
        self.drop_cache(gid)
        return had

    def clear_half_install(self, gid):
        """A root.part / root.part-*, installed.json.new, stale .root-old-*,
        or a root without its installed.json: a worker that died part way. Restores .root-old-*
        if an interrupted swap moved live data aside before renaming the new one
        in, or completes installed.json.new if the new root had already been swapped."""
        cleared = False
        gdir = self.dir(gid)
        inst_new = self.installed_path(gid) + ".new"
        backups = []
        root_parts = []
        try:
            for name in sorted(os.listdir(gdir)):
                if name.startswith(".root-old-"):
                    backups.append(os.path.join(gdir, name))
                elif name == "root.part" or name.startswith("root.part-"):
                    root_parts.append(os.path.join(gdir, name))
        except OSError:
            pass
        if (backups and os.path.isfile(inst_new) and os.path.lexists(self.cart(gid))
                and not root_parts):
            # Crash or failed commit right between renaming root_part->root and
            # replacing installed.json: complete the receipt swap, and if that
            # fails preserve BOTH inst_new and backups for the next retry.
            try:
                os.replace(inst_new, self.installed_path(gid))
                self.writer.dirty(gdir)
                cleared = True
            except OSError:
                return cleared
        if unlink(inst_new):
            cleared = True
        for rp in root_parts:
            cleared = self.trash(rp) or cleared
        if backups and not os.path.lexists(self.cart(gid)) and os.path.isfile(self.installed_path(gid)):
            # Crash happened after moving old root to .root-old-* and before renaming root.part in.
            newest = backups[-1]
            try:
                os.rename(newest, self.cart(gid))
                backups.pop()
                self.writer.dirty(gdir)
                cleared = True
            except OSError:
                # Preserve backups on failure so a subsequent recovery can retry.
                return cleared
        for b in backups:
            cleared = self.trash(b) or cleared
        if os.path.lexists(self.cart(gid)) and self.installed_info(gid) is None:
            unlink(self.installed_path(gid))
            cleared = self.trash(self.cart(gid)) or cleared
        return cleared

    def check_installed(self, gid):
        """Launch-time check, under the lock, and cheap: the tree is there,
        with its manifest and its program, and installed.json says it's the
        install the record knows. Nothing is read whole: a tree can be tens
        of thousands of files and gigabytes. Returns None, or (reason,
        detail) to refuse with."""
        rec = self.games[gid]
        root = self.cart(gid)
        if os.path.islink(root) or not os.path.isdir(root):
            rec.update(state="not_installed", installed_at=None)
            self.write(rec)
            self.changed(gid)
            return "not_installed", "the game's files are missing; download it again"
        inst = self.installed_info(gid)
        program = ((rec.get("validation") or {}).get("program") or {}).get("path")
        if (inst is None or (rec.get("sha256") and inst["sha256"] != rec["sha256"])
                or not self.tree_file(gid, "manifest.json") or not self.tree_file(gid, program)):
            self.discard_changed_cart(rec)
            self.write(rec)
            self.changed(gid)
            return "cart_changed", CART_CHANGED
        return None

    def discard_changed_cart(self, rec):
        """Not the tree that was installed: take it out of the library.
        Downloading it again is the fix."""
        self.remove_tree(rec["id"])
        rec.update(state="failed", installed_at=None, error={
            "kind": "invalid_cart", "retryable": False, "reason": "cart_changed", "detail": CART_CHANGED})

    # ── startup ──
    def reap_stale_worker(self):
        """A worker left by a crashed supervisor would race reconcile for
        the cart. Kill it first."""
        if self.sup.args.scope:
            r = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                "couchmix-fetch-*.scope"], capture_output=True, text=True)
            for line in r.stdout.splitlines():
                unit = line.split()[0]
                self.sup.events.write("reap_stale_fetch", unit=unit)
                subprocess.run(["systemctl", "--user", "kill", "-s", "SIGKILL", unit], capture_output=True)
                subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        killed = []
        for pid in self.stale_workers():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                continue
            killed.append(pid)
            self.sup.events.write("reap_stale_fetch", pid=pid)
        for _ in range(50):
            if not any(pid_alive(p) for p in killed):
                break
            time.sleep(0.05)
        unlink(self.pidfile())

    def stale_workers(self):
        """Fetch workers for this library, found by their command line. The
        pidfile isn't enough: it's written just after the worker starts, and
        a supervisor killed in between leaves a worker it doesn't name."""
        mark = b"\0--library\0" + os.fsencode(self.root) + b"\0"
        pids = []
        try:
            names = os.listdir("/proc")
        except OSError:
            return pids
        for name in names:
            if not name.isdigit() or int(name) == os.getpid():
                continue
            try:
                with open(f"/proc/{name}/cmdline", "rb") as f:
                    cmd = f.read()
            except OSError:
                continue
            if b"fetch.py\0" in cmd and mark in cmd:
                pids.append(int(name))
        return pids

    def reconcile(self):
        """Make the disk and the records agree after whatever happened:
        a downloading record whose worker is gone becomes interrupted,
        stale temp files and half-done installs go, an install the record
        doesn't know is adopted from its installed.json, a record whose
        tree is missing is no longer installed, a shader cache whose game
        has no tree (or dev cart is gone) goes, carts installed or refused
        for their format or runtime are judged by today's rule, and a
        deleted profile's saves go."""
        for d in (self.root, self.downloads, self.saves_root, self.caches_root):
            os.makedirs(d, exist_ok=True)
        notes = []
        for name in sorted(os.listdir(self.root)):
            path = os.path.join(self.root, name)
            if name.startswith(".trash-"):
                shutil.rmtree(path, ignore_errors=True)
                notes.append(("trash_emptied", name))
                continue
            if not os.path.isdir(path):
                continue
            for f in os.listdir(path):
                if f.startswith(("game.json.tmp", "installed.json.tmp")):
                    unlink(os.path.join(path, f))
                    notes.append(("temp_removed", f"{name}/{f}"))
            try:
                with open(os.path.join(path, "game.json")) as f:
                    rec = json.load(f)
                if not isinstance(rec, dict) or rec.get("id") != name or rec.get("state") not in GAME_STATES:
                    raise ValueError("not a record for this directory")
                url = rec.get("normalized_url")
                if not isinstance(url, str) or urls.game_id(url) != name:
                    raise ValueError("its URL isn't this game's")
                if not fetch.is_canonical_uri(url):
                    urls.normalize(url)
            except (OSError, ValueError, RecursionError) as e:
                # No record: the add was cut off before game.json landed
                # (the directory comes first). Without the URL there's no
                # game; an empty or cart-only directory is left for a person.
                if not os.listdir(path):
                    os.rmdir(path)
                    notes.append(("empty_dir_removed", name))
                else:
                    notes.append(("orphan", f"{name}: {e}"))
                continue
            # A field added since the record was written gets its default,
            # so nothing later trips over a key an older record lacks.
            rec = {**self.new_record(rec.get("url") or url, url, name), **rec}
            self.games[name] = rec
            before = json.dumps(rec, sort_keys=True)
            self.reconcile_one(rec, notes)
            if json.dumps(rec, sort_keys=True) != before:
                self.write(rec)
        for f in sorted(os.listdir(self.downloads)):
            gid = f.split(".", 1)[0]
            if gid not in self.games or ".tmp" in f:
                unlink(os.path.join(self.downloads, f))
                notes.append(("download_removed", f))
            elif self.games[gid]["state"] == "installed" and f in (gid + ".json", gid + ".part"):
                upd = self.games[gid].get("update")
                keep_update_part = isinstance(upd, dict) and bool(upd.get("partial"))
                if not keep_update_part:
                    # An install's download, which its worker deletes once its
                    # installed.json is down: a worker killed in between, or a
                    # power cut that brought them back.
                    unlink(os.path.join(self.downloads, f))
                    self.writer.dirty(self.downloads)
                    notes.append(("sidecar_removed" if f.endswith(".json") else "download_removed", f))
        self.reconcile_caches(notes)
        for name in sorted(os.listdir(self.saves_root)):
            path = os.path.join(self.saves_root, name)
            if name.startswith(".trash-"):
                pid = trashed_profile(name)
                if pid and self.profile(pid) and self.no_saves_dir(pid):
                    # cmd_delete_profile's rename, and a crash before
                    # profiles.json said the profile was gone: it's still a
                    # profile, and these are still its saves.
                    os.rename(path, self.profile_dir(pid))
                    self.writer.dirty(self.saves_root)
                    notes.append(("profile_saves_restored", name))
                else:
                    shutil.rmtree(path, ignore_errors=True)
                    notes.append(("trash_emptied", "saves/" + name))
                continue
        os.makedirs(self.saves, exist_ok=True)  # after: a trash put back can't find one in its way
        for what, detail in notes:
            self.sup.events.write("reconcile", what=what, detail=detail)
        return notes

    def reconcile_caches(self, notes):
        """Shader caches with nothing to run them: a removed or uninstalled
        game's (a crash between its tree's going and its cache's), a dev
        cart's that isn't in --carts any more, and the trash."""
        try:
            carts = getattr(self.sup.args, "carts", None)
            dev = {os.path.splitext(n)[0] for n in os.listdir(carts)} if carts else set()
        except OSError:
            dev = set()
        for name in sorted(os.listdir(self.caches_root)):
            path = os.path.join(self.caches_root, name)
            if name.startswith(".trash-"):
                shutil.rmtree(path, ignore_errors=True)
                notes.append(("trash_emptied", "caches/" + name))
                continue
            if name == "lan-drop-staging":
                with self._lan_drop_lock:
                    srv = self._lan_drop_server
                    active_staging = (
                        os.path.realpath(srv.staging_dir)
                        if srv is not None and srv.active and srv.staging_dir
                        else None
                    )
                if os.path.isdir(path) and not os.path.islink(path):
                    removed_any = False
                    for child in sorted(os.listdir(path)):
                        cpath = os.path.join(path, child)
                        if active_staging and os.path.realpath(cpath) == active_staging:
                            continue
                        if os.path.isdir(cpath) and not os.path.islink(cpath):
                            shutil.rmtree(cpath, ignore_errors=True)
                        else:
                            unlink(cpath)
                        removed_any = True
                        notes.append(("lan_drop_staging_removed", child))
                    if removed_any:
                        self.writer.dirty(path)
                elif os.path.lexists(path):
                    unlink(path)
                    self.writer.dirty(self.caches_root)
                    notes.append(("cache_removed", name))
                continue
            if name.startswith("dev-") and name[4:] in dev:
                continue
            if name in self.games and os.path.isdir(self.cart(name)):
                continue
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                unlink(path)
            self.writer.dirty(self.caches_root)
            notes.append(("cache_removed", name))

    def reconcile_one(self, rec, notes):
        gid = rec["id"]
        if rec["state"] == "downloading":
            rec.update(state="failed", partial=self.partial(gid), error={
                "kind": "interrupted", "retryable": True,
                "detail": "the download stopped when the console restarted"})
            notes.append(("download_interrupted", gid))
        if self.clear_half_install(gid):
            notes.append(("half_install_removed", gid))
        u = rec.get("unplayable") or {}
        inst = self.installed_info(gid)
        if inst is not None:
            same = inst["sha256"] == rec.get("sha256")
            if rec["state"] == "installed" and same:
                # Installed for a format or runtime this console no longer
                # has: refused now, so its page says why before anyone
                # presses Play.
                refusal = validate.runtime_refusal((rec.get("validation") or {}).get("manifest"))
                if refusal is None:
                    upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
                    if upd and upd.get("state") == "downloading":
                        rec["update"] = {
                            **upd,
                            "state": "failed",
                            "phase": "download",
                            "partial": self.partial(gid),
                            "error": {
                                "kind": "interrupted",
                                "retryable": True,
                                "detail": "the update stopped when the console restarted",
                            },
                        }
                        notes.append(("update_interrupted", gid))
                    elif upd and upd.get("state") == "checking":
                        if upd.get("sha256") or upd.get("version") or upd.get("release") is not None:
                            rec["update"] = {**upd, "state": "available", "error": None}
                        elif upd.get("partial"):
                            rec["update"] = {**upd, "state": "paused", "error": None}
                        else:
                            rec["update"] = None
                    elif (
                        (not upd or not upd.get("partial"))
                        and self._sidecar_updating(gid)
                        and os.path.exists(self.part(gid))
                    ):
                        rec["update"] = {
                            **(upd or {}),
                            "state": "failed",
                            "phase": "download",
                            "partial": self.partial(gid),
                            "error": {
                                "kind": "interrupted",
                                "retryable": True,
                                "detail": "the update stopped when the console restarted",
                            },
                        }
                        notes.append(("update_interrupted", gid))
                    return
                self.remove_tree(gid)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None, bundle=None, update=None)
                notes.append(("runtime_now_refused", gid))
                return
            if rec["state"] == "unplayable" and u.get("source") == "runner" and same:
                # The runner refused this very tree, so the record knows it:
                # it stays refused, its page saying why. Except a refusal for
                # its format or runtime when this console has them now:
                # adopted below, and the runner judges it on Play.
                if u.get("reason") not in RUNTIME_REASONS:
                    return
                refusal = validate.runtime_refusal(
                    inst["validation"].get("manifest"),
                )
                if refusal:
                    if (u["reason"], u.get("detail")) != refusal:
                        self.set_unplayable(rec, *refusal, "runner")
                    return
            # An install the record doesn't know: the worker installed it
            # and the supervisor died before writing the record, or the
            # record is out of date. Only the worker writes installed.json,
            # after its full check, so what it says is taken, judged again
            # only for the format and runtime.
            res = inst["validation"]
            refusal = validate.runtime_refusal(
                res.get("manifest"),
            )
            if refusal:
                self.remove_tree(gid)
                self.apply_validation(rec, res)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None)
                notes.append(("invalid_cart_removed", f"{gid}: {refusal[0]}"))
                return
            b = inst.get("bundle") if isinstance(inst.get("bundle"), dict) else None
            self.apply_validation(rec, res, bundle_info=b)
            installed_at = inst.get("installed_at")
            redirects = inst.get("redirects")
            if not isinstance(redirects, list) or not all(isinstance(u, str) for u in redirects):
                redirects = rec.get("redirects") or []
            if "insecure" in inst and isinstance(inst["insecure"], bool):
                insecure = inst["insecure"]
            elif "insecure" in inst:
                insecure = bool(inst["insecure"])
            else:
                insecure = bool(rec.get("insecure"))
            inst_src = inst.get("source") if isinstance(inst.get("source"), dict) else None
            if not same and inst_src and inst_src.get("kind") in NON_URL_SOURCE_KINDS:
                rec["source"] = inst_src
            elif inst_src and inst_src.get("kind") in ("url", "bundle"):
                rec["source"] = inst_src
            old_sha = rec.get("sha256")
            rec.update(state="installed", size=inst["size"], sha256=inst["sha256"],
                       etag=inst.get("etag", rec.get("etag")),
                       weak_etag=inst.get("weak_etag", rec.get("weak_etag")),
                       last_modified=inst.get("last_modified", rec.get("last_modified")),
                       final_url=inst.get("final_url") or rec.get("final_url"),
                       redirects=redirects,
                       insecure=insecure,
                       installed_at=installed_at if type(installed_at) in (int, float) else time.time(),
                       bundle=b, update=None,
                       error=None, unplayable=None, partial=None)
            if not same and old_sha:
                rec.update(failures=0, launch_pending=False)
                self.sup.failures.pop(gid, None)
                self.drop_cache(gid)
            # The worker deletes its download once installed.json is down;
            # killed in between, it's here still.
            if unlink(self.part(gid)) | unlink(self.sidecar(gid)):
                self.writer.dirty(self.downloads)
            notes.append(("cart_adopted", gid))
            return
        if rec["state"] == "unplayable" and u.get("source") == "validation" and u.get("reason") in RUNTIME_REASONS:
            # Refused for its format or runtime: judged again by today's,
            # so a console that gains a runtime takes its carts. Only re-judge
            # cartridge manifests here; bundle format refusals have no manifest.
            manifest = (rec.get("validation") or {}).get("manifest")
            if not isinstance(manifest, dict):
                return
            refusal = validate.runtime_refusal(manifest)
            if refusal is None:
                rec.update(state="not_installed", error=None, unplayable=None, partial=None)
                notes.append(("runtime_now_playable", gid))
            elif (u["reason"], u.get("detail")) != refusal:
                self.set_unplayable(rec, *refusal, "validation")
                if isinstance(rec.get("error"), dict):
                    rec["error"] = {**rec["error"], "reason": refusal[0], "detail": refusal[1]}
            return
        if rec["state"] == "installed" or (rec["state"] == "unplayable" and u.get("source") == "runner"):
            rec.update(state="not_installed", installed_at=None, unplayable=None)
            notes.append(("cart_missing", gid))


# The refusals for what this console has, the cart format and the runtime
# (validate.runtime_refusal): judged again at every start.
RUNTIME_REASONS = validate.RUNTIME_REASONS
# What the runner refuses a cart for: it can never run here, as it is. The
# manifest's and the program's rules (the supervisor checks a tree again at
# launch), and a library the program needs that the console doesn't have.
UNPLAYABLE_REASONS = RUNTIME_REASONS + ("bad_exec", "bad_env", "bad_tree", "bad_elf", "static_binary",
                                        "missing_library")
CART_CHANGED = "the installed cartridge changed on disk; download it again"
