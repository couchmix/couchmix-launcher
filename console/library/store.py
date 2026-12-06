"""The library as the supervisor keeps it: records on disk, concurrent
downloads and local uploads, and putting things right after a crash.

On-disk layout under one filesystem:

  library/<id>/game.json       the record; exists from the moment a game is added
  library/<id>/root/           the installed cart, unpacked: the game's /app
  library/<id>/installed.json  what root/ was unpacked from (the archive's
                               size and SHA-256, its validation); root/ with
                               it is an install, root/ without it half of one
  library/<id>/data/           the game's writable downloads, shared by profiles
  data/dev-<name>/             the corresponding downloads for a dev cart
  downloads/<id>.part          a download in progress, and .json to resume it
  saves/<profile>/<id>/        the game's saves, its /save in the jail;
                               remove never touches it
  caches/<id>/                 the game's shader cache, its /var/cache/mesa in the jail:
                               Mesa's compiled shaders, kept between launches; not
                               saves, so cleared by remove, and by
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

States: downloading, installed, failed, not_installed (added while offline,
a stopped download, or its tree gone), unplayable (refused at validation or by the runner).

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

Add-ons: a record is a game's or an add-on's ("kind", from its manifest
once the worker has read it; None before, and a record from before
add-ons is a game's). "manifest_id" is the manifest's "id"; the library
still keys everything by the link's gid, and two games may share an id.
An add-on's "parent" is the gid of the installed game it attached to,
picked by the fetch worker before the download (--context) and never
changed after; a record added from a game's page is pinned to it from the
start, and stays pinned through a refusal (on that game's page, to Retry).
One that couldn't attach on its own, added again with a parent, is pinned
then. "addon_for" is the game id its manifest names. An attached add-on isn't in the library's list but in its game's
("addons" in cmd_game); one that couldn't attach (no parent) is a failed
tile of its own, to Retry or Delete. Removing a game removes its add-ons
(reconcile finishes the job after a crash), and an add-on has no saves,
shader cache or playtime of its own: its game reads it at /addons.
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

from library import commit_install_metadata, fetch, link_drop, urls, validate
from library.catalog_store import CatalogStore
from runner import hardware, manifest as mf
from runner.saves import DataUsage, chmod_dirs_nofollow, data_usage

GAME_STATES = ("downloading", "installed", "failed", "not_installed", "unplayable")
FETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch.py")
FETCH_SCOPE_LIMITS = ("-p", "CPUWeight=20", "-p", "MemoryMax=512M", "-p", "MemorySwapMax=0")
PROGRESS_EVERY = 0.25  # at most ~4 download events a second
KILL_GRACE = 3.0
PROFILE_MAX = 8
PROFILE_FIRST = "default"  # the profile a console starts with: Player 1
PROFILE_AVATARS = 32  # stable catalogue indices shared with the launcher
PROFILE_NAME_MAX = 16
EMPTY_DATA = DataUsage(bytes=0, entries=0, allocated=0, unreadable=False)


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
GID = re.compile(r"[0-9a-f]{16}")  # urls.game_id
PLAYED = ("last_played", "playtime_s", "play_count")


def record_kind(rec):
    """"game" or "addon": a record from before add-ons, or one whose
    manifest hasn't been read yet, is a game's."""
    return "addon" if rec.get("kind") == "addon" else "game"


def has_update_offer(update):
    """A checked standalone update may have only the cart URL, with no digest, version or release."""
    return bool(update.get("cart_url") or update.get("sha256") or update.get("version") or update.get("release"))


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
        remove_trashed(path)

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


def remove_trashed(path):
    """After rename or on startup: remove even a locked tree or a symlink root."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        chmod_dirs_nofollow(path)
        shutil.rmtree(path)
    else:
        os.unlink(path)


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
    def __init__(self, gid, updating=False, *, local_cart=None, local_sha256=None,
                 upload_entry_id=None, allow_catalog=False):
        self.gid = gid
        self.updating = updating
        self.local_cart = local_cart
        self.local_sha256 = local_sha256
        self.upload_entry_id = upload_entry_id
        self.allow_catalog = bool(allow_catalog)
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
        self.dropped = False     # remove killed it; ignore its outcome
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
        self.dev_data_root = os.path.join(os.path.dirname(os.path.abspath(a.saves)), "data")
        self.data_sizes = {}  # path -> usage at reconciliation or the latest game poll
        self._data_jobs = collections.OrderedDict()  # path -> unique queued scan
        self._data_indexer = None
        self.profiles_path = getattr(a, "profiles", None) or os.path.join(
            os.path.dirname(os.path.abspath(a.saves)), "profiles.json")
        self._link_drop_server = None
        self._link_drop_lock = threading.Lock()

        self.profiles = []  # [{"id", "name", "avatar", "created"}], in the order they were made
        self.active = PROFILE_FIRST
        self.games = {}
        self.dls = {}
        self._uploading = set()
        self._update_checks = {}
        self.seq = 0
        self.writer = Writer(self.write_failed)
        self.closing = False  # shutting down: start no more workers
        self.game_front = False  # a game is launching or in front: verifying goes slow (set_front)
        unlink(self.front_flag())  # a supervisor before us may have left it
        self.load_profiles()
        self.catalogs = CatalogStore(self)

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

    def manifest_path(self, gid):
        return os.path.join(self.root, gid, "manifest.json")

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

    def data_dir(self, gid):
        return os.path.join(self.dir(gid), "data")

    def dev_data_dir(self, label):
        return os.path.join(self.dev_data_root, f"dev-{label}")

    def publish_data(self, path, usage):
        """Under the supervisor lock. A launch or poll supersedes any pending scan."""
        self._data_jobs.pop(path, None)
        self.data_sizes[path] = usage

    def forget_data_size(self, path):
        self._data_jobs.pop(path, None)
        self.data_sizes.pop(path, None)

    def data_for_view(self, path, *, priority=False):
        """Return known usage, or schedule a count on the one index worker."""
        with self.sup.lock:
            if path in self.data_sizes:
                return self.data_sizes[path]
            if not os.path.lexists(path):
                return EMPTY_DATA
            if self.closing:
                return None
            self._data_jobs.setdefault(path, object())
            if priority:
                self._data_jobs.move_to_end(path, last=False)
            if self._data_indexer is None:
                self._data_indexer = threading.Thread(target=self.index_data, name="data usage", daemon=True)
                self._data_indexer.start()
        return None

    def index_data(self):
        notified = 0.0
        while True:
            with self.sup.lock:
                if not self._data_jobs or self.closing:
                    self._data_indexer = None
                    return
                path, ticket = next(iter(self._data_jobs.items()))
            usage = data_usage(path)
            with self.sup.lock:
                if self._data_jobs.get(path) is not ticket or self.closing:
                    continue  # cleared, removed, or superseded by the game's own watcher
                self.publish_data(path, usage)
                now = time.monotonic()
                if not self._data_jobs or now - notified >= 1:
                    self.changed()
                    notified = now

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
        """Its game's tree is gone: its cache too. One that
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

    def catalog_staging(self, gid):
        return os.path.join(self.downloads, gid + ".catalog.json")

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
        if record_kind(rec) == "game":
            rec.setdefault("internet", True)
        else:
            rec.pop("internet", None)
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

    def notify_parent(self, parent):
        if parent and parent in self.games:
            self.changed(parent)

    def new_record(self, entered, url, gid):
        stem = urls.file_stem(url)
        return {"id": gid, "url": entered, "normalized_url": url, "state": "not_installed",
                "added": time.time(), "name": stem or "Untitled game",
                "name_source": "url" if stem else "default", "version": None, "players": None,
                "notes": [],
                "creator": None, "description": None, "cover": None,
                "size": None, "sha256": None, "manifest_sha256": None, "release": None, "cart_url": None,
                "etag": None, "weak_etag": None, "last_modified": None,
                "final_url": None, "redirects": [], "insecure": url.startswith("http:"),
                "installed_at": None, "validation": None, "error": None,
                "unplayable": None, "partial": None, "update": None,
                "played": {},
                "last_run": None, "memory_peak_max": None, "tasks_peak_max": None,
                "failures": 0, "launch_pending": False,
                "kind": None, "manifest_id": None, "parent": None}

    def apply_meta(self, rec, meta):
        """Copy display metadata fields onto a library record."""
        if not isinstance(meta, dict):
            return
        for k in ("name", "name_source", "version", "players", "notes",
                  "creator", "description"):
            if k in meta:
                rec[k] = meta[k]
        if "cover" in meta:
            cov = meta["cover"]
            if cov in ("cover.png", "cover.jpg", None):
                rec["cover"] = cov

    def hardware_compat(self, rec):
        profile = getattr(self.sup, "hardware_profile", None)
        if profile is None or record_kind(rec) == "addon":
            return None
        if "hardware" in rec:
            return hardware.evaluate(rec["hardware"], profile)
        # Installs made by earlier consoles still have the original manifest.
        obj = (rec.get("validation") or {}).get("manifest")
        if isinstance(obj, dict):
            try:
                man = mf.Manifest(obj, require_id=False)
            except mf.Refused:
                return None
            if not man.is_addon:
                return hardware.evaluate(man.hardware, profile)
        return None

    def apply_validation(self, rec, res):
        """Copy what the game page shows from a validation result, and what
        the cart is (its kind and id), once its manifest has been read."""
        self.apply_meta(rec, res.get("meta") or {})
        rec.pop("hardware", None)  # the completed manifest supersedes download metadata
        rec["validation"] = res
        if res.get("kind") in ("game", "addon"):
            rec["kind"] = res["kind"]
            if res.get("id"):
                rec["manifest_id"] = res["id"]
            rec["addon_for"] = res.get("addon_for") if res["kind"] == "addon" else None
            if res["kind"] == "game":
                rec["parent"] = None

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
        upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
        out = {"id": gid, "name": rec.get("name"), "state": rec["state"], "size": rec.get("size"),
               "players": rec.get("players"),
               "has_save": save["state"] == "saved", "last_saved": save["last_saved"],
               "last_played": played.get("last_played"), "playtime_s": self.playtime(gid),
               "play_count": played.get("play_count") or 0, "added": rec.get("added"),
               "error": rec.get("error"), "unplayable": rec.get("unplayable"),
               "cover_file": self.cover_file(rec),
               "update": upd,
               # What a stopped download kept: its tile's Options offer
               # Resume and Discard download, with the size.
               "partial": rec.get("partial"),
               "kind": record_kind(rec)}
        dl = self.dls.get(gid)
        if dl is not None:
            out["download"] = self.download_view(dl)
        return out

    def addon_summary(self, rec):
        """An add-on as its game's page lists it."""
        gid = rec["id"]
        upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
        out = {"id": gid, "manifest_id": rec.get("manifest_id"), "name": rec.get("name"),
               "version": rec.get("version"), "release": rec.get("release"), "creator": rec.get("creator"),
               "description": rec.get("description"), "state": rec["state"], "size": rec.get("size"),
               "added": rec.get("added"), "installed_at": rec.get("installed_at"),
               "error": rec.get("error"), "unplayable": rec.get("unplayable"), "update": upd,
               "partial": rec.get("partial"), "cover_file": self.cover_file(rec), "download": None}
        dl = self.dls.get(gid)
        if dl is not None:
            out["download"] = self.download_view(dl)
        return out

    # ── add-ons ──
    def addons_of(self, gid):
        """The add-ons attached (or pinned) to the game gid, by name."""
        found = [r for r in self.games.values() if r.get("parent") == gid and r.get("kind") != "game"]
        return sorted(found, key=lambda r: (str(r.get("name") or "").casefold(), r["id"]))

    def attached(self, rec):
        """An add-on its game lists: not a tile of its own."""
        return bool(rec.get("parent")) and rec.get("kind") != "game"

    def parent_running(self, rec):
        """An add-on whose game is launching, running or paused: its tree
        is bound into that game's jail."""
        parent = rec.get("parent")
        return bool(parent) and rec.get("kind") != "game" and self.sup.running_game_id() == parent

    def busy_addon(self, gid):
        """An add-on of the game gid that's downloading or updating, or None:
        one attached to it, or one not attached yet that an earlier try
        found is for its id. A first download's kind isn't known until its
        manifest is in (the metadata line, a moment), and nothing is held
        up on a guess."""
        game = self.games.get(gid) or {}
        for dl in self.dls.values():
            rec = self.games.get(dl.gid)
            if rec is None:
                continue
            if self.attached(rec):  # or pinned there, before its manifest is in
                if rec["parent"] == gid:
                    return rec
                continue
            if rec.get("kind") != "addon":
                continue
            want = rec.get("addon_for") or (rec.get("validation") or {}).get("addon_for")
            if want and game.get("manifest_id") == want:
                return rec
        return None

    def fetch_context(self, rec):
        """What the worker picks an add-on's game from (fetch.py --context):
        the installed games, the add-ons each has, and rec's pin."""
        games, attached = [], {}
        for r in self.games.values():
            if r["id"] == rec["id"]:
                continue
            entry = {"gid": r["id"], "manifest_id": r.get("manifest_id"), "name": r.get("name")}
            if r.get("kind") == "addon":
                if r.get("parent"):
                    attached.setdefault(r["parent"], []).append(entry)
            elif not r.get("parent") and r["state"] == "installed":
                games.append(entry)  # one from before ids too: a pin to it says so
        return {"games": games, "attached": attached, "parent": rec.get("parent")}

    def repin(self, rec, parent):
        """Pin rec to the game parent if it's an add-on that isn't on any
        game's page yet and isn't downloading: True if it was."""
        if rec.get("parent") or rec.get("kind") == "game" or rec["state"] not in ("failed", "not_installed"):
            return False
        if rec["id"] == parent or rec["id"] in self.dls:
            return False
        rec["parent"] = parent
        self.write(rec)
        self.sup.events.write("addon_pinned", id=rec["id"], parent=parent)
        return True

    def context_path(self, gid):
        """The worker's --context: in the runtime directory, a tmpfs, so
        nothing is written to the card for it."""
        return os.path.join(self.sup.args.runtime_dir, f"couchmix-fetch-{gid}.context.json")

    def attach_problem(self, rec):
        """Why an installed add-on isn't attached to a game that's there
        and is its game, or None (a game's record: always None)."""
        if record_kind(rec) != "addon":
            return None
        for_id = (rec.get("validation") or {}).get("addon_for")
        parent = self.games.get(rec.get("parent") or "")
        if parent is None or record_kind(parent) != "game" or parent.get("parent"):
            return f"this add-on is for {for_id or 'a game'}, which isn't installed"
        if for_id and parent.get("manifest_id") != for_id:
            return f"this add-on is for {for_id}, not for {parent.get('name') or parent['id']}"
        return None

    def detach(self, rec, detail):
        """An installed add-on whose game is gone: its tree goes, and it's a
        failed tile of its own until a Retry finds the game again."""
        self.remove_tree(rec["id"])
        rec.update(state="failed", parent=None, installed_at=None, update=None, partial=None,
                   error={"kind": "addon_needs_game", "retryable": True, "detail": detail})

    @staticmethod
    def download_view(dl):
        return {"state": dl.state, "got": dl.got, "total": dl.total, "rate": dl.rate,
                "checked": dl.checked, "to_check": dl.to_check, "updating": dl.updating}

    # ── commands ──
    def cmd_add(self, msg):
        entered = msg.get("url")
        catalog_url = urls.catalog_source(entered) if msg.get("kind") != "game" else None
        if catalog_url or msg.get("kind") == "catalog":
            return self.catalogs.cmd_follow_catalog({"url": catalog_url or entered})
        try:
            url = urls.normalize(entered)
        except urls.BadURL as e:
            return {"ok": False, "error": "bad_url", "reason": e.reason, "detail": e.detail}
        if msg.get("kind") != "game" and urls.game_id(url) in self.catalogs.sources:
            return self.catalogs.cmd_follow_catalog({"url": url})
        gid = urls.game_id(urls.manifest_url(url))
        parent = msg.get("parent")
        if parent is not None:
            # From a game's page: the add-on attaches to that game.
            p = self.games.get(parent) if isinstance(parent, str) else None
            if p is None or record_kind(p) != "game" or p.get("parent"):
                return {"ok": False, "error": "no_such_game", "detail": "there's no such game to add it to"}
        if gid in self.games:
            rec = self.games[gid]
            if parent is not None and self.repin(rec, parent):
                # An add-on that couldn't attach on its own (two copies of
                # its game, say), added again from the game it's for.
                started = self.start_download(gid)
                self.changed(gid)
                self.changed(parent)
                out = {"ok": True, "id": gid, "duplicate": False, "name": rec.get("name"),
                       "started": started.get("ok", False)}
                if not started.get("ok"):
                    out["not_started"] = started.get("error")
                    if "busy" in started:
                        out["busy"] = started["busy"]
                return out
            return {"ok": True, "id": gid, "duplicate": True, "state": rec["state"], "name": rec.get("name")}
        os.makedirs(self.dir(gid), exist_ok=True)
        self.writer.dirty(self.root)
        rec = self.new_record(entered.strip(), url, gid)
        rec["parent"] = parent
        if msg.get("kind") == "game":
            rec["game_only"] = True
        self.games[gid] = rec
        self.write(rec)
        self.sup.events.write("game_added", id=gid, url=url)
        started = self.start_download(gid)
        self.changed(gid)
        self.notify_parent(parent)
        out = {"ok": True, "id": gid, "duplicate": False, "name": rec["name"],
               "started": started.get("ok", False)}
        if not started.get("ok"):
            out["not_started"] = started.get("error")
            if "busy" in started:
                out["busy"] = started["busy"]
        return out

    def cmd_library(self, msg):
        # An attached add-on is on its game's page, not a tile of its own.
        games = sorted((r for r in self.games.values() if not self.attached(r)),
                       key=lambda r: (-(self.played_by(r).get("last_played") or 0), -(r.get("added") or 0)))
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
        game["cover_file"] = self.cover_file(rec)
        game["download"] = None
        dl = self.dls.get(gid)
        if dl is not None:
            game["download"] = self.download_view(dl)
        game["hardware_compat"] = self.hardware_compat(rec)
        game["kind"] = record_kind(rec)
        game["manifest_id"] = rec.get("manifest_id")
        game["parent"] = rec.get("parent")
        game["addon_for"] = (rec.get("validation") or {}).get("addon_for")
        game["parent_running"] = self.parent_running(rec)
        if self.attached(rec) or game["kind"] == "addon":
            parent = self.games.get(rec.get("parent") or "")
            game["parent_name"] = parent.get("name") if parent else None
            game["addons"] = []
        else:
            usage = self.data_for_view(self.data_dir(gid), priority=True)
            game.update(internet=rec.get("internet", True), data_bytes=usage.bytes if usage else None,
                        has_data=usage.has_data if usage else None)
            game["parent_name"] = None
            game["addons"] = [self.addon_summary(r) for r in self.addons_of(gid)]
        return {"ok": True, "game": game}

    def cmd_download(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        r = self.start_download(gid)
        if r.get("ok"):
            self.changed(gid)
            self.notify_parent(rec.get("parent"))
        return r

    def cmd_cancel_download(self, msg):
        gid = msg.get("id")
        dl = self.dls.get(gid)
        if dl is None:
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
            if self.dls.get(dl.gid) is dl:
                self.signal_worker(dl, signal.SIGKILL)

    def cmd_check_update(self, msg):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be checked for updates."}
        if rec["state"] != "installed" or self.installed_info(gid) is None:
            return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
        if gid in self.dls:
            return {"ok": False, "error": "downloading", "detail": "This game is currently downloading."}
        if gid in self._update_checks:
            return {"ok": True, "already": True}

        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        rec["update"] = {**prev, "state": "checking", "phase": "check", "error": None}
        self.write(rec)
        self.sup.broadcast({"event": "update_check", "id": gid, "state": "checking", "update": rec["update"]})
        self.changed(gid)
        self.notify_parent(rec.get("parent"))

        a = self.sup.args
        cmd = [
            a.fetch_python, FETCH, "--check-update",
            "--url", norm_url, "--id", gid,
            "--library", self.root, "--downloads", self.downloads,
            "--stall", str(a.download_stall),
            "--caps", json.dumps(self.sup.caps, sort_keys=True),
            "--hardware-profile", json.dumps(getattr(self.sup, "hardware_profile", None)),
        ]
        if rec.get("sha256"):
            cmd += ["--current-sha256", rec["sha256"]]
        if rec.get("manifest_sha256"):
            cmd += ["--current-manifest-sha256", rec["manifest_sha256"]]
        cur_etag = rec.get("etag") or rec.get("weak_etag")
        cur_lm = rec.get("last_modified")
        cur_final_url = rec.get("final_url")
        if cur_etag:
            cmd += ["--current-etag", cur_etag]
        if cur_lm:
            cmd += ["--current-last-modified", cur_lm]
        if cur_final_url:
            cmd += ["--current-final-url", cur_final_url]
        if rec.get("release") is not None:
            cmd += ["--current-release", str(rec["release"])]
        if getattr(a, "allow_private", False):
            cmd.append("--allow-private")
        self.seq += 1
        unit = None
        if a.scope:
            unit = f"couchmix-check-{os.getpid()}-{self.seq}"
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                   *FETCH_SCOPE_LIMITS, "--"] + cmd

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
        if gid in self.dls:
            return {"ok": False, "error": "downloading", "detail": "cancel the download first"}
        if self.parent_running(rec):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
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
                    if has_update_offer(new_upd):
                        new_upd["state"] = "available"
                        new_upd["error"] = None
                    else:
                        new_upd = None
                rec["update"] = new_upd
            self.write(rec)
            self.sup.events.write("download_discarded", id=gid, freed=freed)
            self.changed(gid)
            self.notify_parent(rec.get("parent"))
            return {"ok": True, "freed": freed}
        freed = (self.partial(gid) or {}).get("got") or 0
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        unlink(self.catalog_staging(gid))
        self.writer.dirty(self.downloads)
        # The part was what Resume would have picked up: without it, it's a
        # game to download, not a download that was cut off.
        interrupted = (rec.get("error") or {}).get("kind") == "interrupted"
        rec.update(partial=None, **({"state": "not_installed", "error": None} if interrupted else {}))
        self.write(rec)
        self.sup.events.write("download_discarded", id=gid, freed=freed)
        self.changed(gid)
        self.notify_parent(rec.get("parent"))
        return {"ok": True, "freed": freed}

    def cmd_remove(self, msg):
        gid = msg.get("id")
        if gid not in self.games:
            return {"ok": False, "error": "no_such_game"}
        if self.sup.running_game_id() == gid or self.parent_running(self.games[gid]):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        # A game's add-ons go with it, first: a crash part way leaves the
        # game and fewer add-ons, or add-ons without their game, which
        # reconcile removes.
        parent = self.games[gid].get("parent")
        addons = [r["id"] for r in self.addons_of(gid)]
        for aid in addons:
            self.forget(aid)
        self.forget(gid)
        for aid in addons:
            self.changed(aid)
        self.changed(gid)
        self.notify_parent(parent)
        return {"ok": True, "save_kept": any(save_files(self.save_dir(gid, p["id"]))[0] for p in self.profiles),
                "addons_removed": addons}

    def forget(self, gid):
        """A record and everything of its in the library (its saves aside):
        its download or update check stopped, its download, its directory
        renamed aside in one go, its shader cache."""
        parent = self.games[gid].get("parent")
        self.cancel_update_check(gid)
        self.drop_download(gid)
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        unlink(self.catalog_staging(gid))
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
        self.forget_data_size(self.data_dir(gid))
        del self.games[gid]
        self.sup.failures.pop(gid, None)
        self.sup.events.write("removed", id=gid, parent=parent)

    def game_setting_error(self, gid):
        if not isinstance(gid, str) or gid not in self.games:
            return {"ok": False, "error": "no_such_game"}
        if record_kind(self.games[gid]) == "addon":
            return {"ok": False, "error": "not_a_game"}
        if self.sup.running_game_id() == gid:
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        return None

    def cmd_set_internet(self, msg):
        gid, enabled = msg.get("id"), msg.get("enabled")
        error = self.game_setting_error(gid)
        if error:
            return error
        if type(enabled) is not bool:
            return {"ok": False, "error": "bad_request", "detail": "enabled must be true or false"}
        rec = self.games[gid]
        rec["internet"] = enabled
        self.write(rec)
        self.changed(gid)
        return {"ok": True, "internet": enabled}

    def cmd_clear_data(self, msg):
        gid = msg.get("id")
        error = self.game_setting_error(gid)
        if error:
            return error
        path = self.data_dir(gid)
        # A game may have made /data itself read-only. A rename within
        # the same directory needs no write access to /data's ".." entry.
        trash = os.path.join(self.dir(gid), f".trash-data-{time.time_ns()}")
        try:
            os.rename(path, trash)
        except FileNotFoundError:
            removed = False
        except OSError as e:
            return {"ok": False, "error": "disk_error", "detail": str(e)}
        else:
            removed = True
            self.writer.dirty(self.dir(gid))
            self.writer.rmtree(trash)
        self.forget_data_size(path)
        self.changed(gid)
        return {"ok": True, "had_data": removed}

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
        data = [self.data_for_view(self.data_dir(g)) for g, rec in self.games.items()
                if record_kind(rec) == "game"]
        if os.path.isdir(self.dev_data_root):
            data.extend(self.data_for_view(os.path.join(self.dev_data_root, name))
                        for name in os.listdir(self.dev_data_root) if name.startswith("dev-"))
        data_bytes = sum(u.bytes for u in data) if None not in data else None
        # The total is what's used plus what's free to use: not the blocks
        # ext4 keeps for root (5%, about 6 GB of the Pi's card), which no
        # game can ever have.
        used = st.f_blocks - st.f_bfree
        # The games' shader caches too: each up to 128 MiB, kept until its
        # game goes, which no other line counts.
        return {"ok": True, "free": st.f_bavail * st.f_frsize, "total": (used + st.f_bavail) * st.f_frsize,
                "reserve": self.sup.args.download_reserve, "carts_bytes": carts,
                "saves_bytes": du(self.saves_root), "downloads_bytes": du(self.downloads),
                "caches_bytes": du(self.caches_root), "data_bytes": data_bytes,
                # Games only: an add-on's bytes are in carts_bytes, with its game's.
                "games": sum(1 for r in self.games.values() if record_kind(r) == "game")}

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

    def _on_link_drop_change(self, st):
        self.sup.events.write(
            "link_drop",
            active=st.get("active"),
            port=st.get("port"),
            links_count=len(st.get("links") or ()),
        )
        self.sup.broadcast({"event": "link_drop", **st})

    def _on_link_drop_submit(self, raw_url, *, kind=None):
        with self.sup.lock:
            return self.cmd_add({"url": raw_url, "kind": kind})

    def _check_upload_addon_parent(self, gid, man, rec):
        ctx = self.fetch_context(rec or {"id": gid, "parent": None})
        games = ctx["games"]
        attached = ctx["attached"]
        want = man.addon_for
        pinned = ctx.get("parent")
        if pinned:
            matches = [g for g in games if g["gid"] == pinned]
            if not matches:
                return {"ok": False, "status": 400, "error": "addon_needs_game",
                        "detail": f"This add-on is for {want}, which isn't installed."}
            mid = matches[0].get("manifest_id")
            if mid != want:
                label = matches[0].get("name") or want
                return {"ok": False, "status": 400, "error": "addon_wrong_game",
                        "detail": f"This add-on is for {want}, not for {label}."}
        else:
            matches = [g for g in games if g.get("manifest_id") == want]
            if not matches:
                return {"ok": False, "status": 400, "error": "addon_needs_game",
                        "detail": f"This add-on is for {want}: install that game first."}
            if len(matches) > 1:
                label = matches[0].get("name") or want
                return {"ok": False, "status": 400, "error": "addon_ambiguous",
                        "detail": f"More than one copy of {label} is installed: delete the extra copy first."}
        parent = matches[0]
        for other in attached.get(parent["gid"]) or ():
            if other.get("manifest_id") == man.id and other.get("gid") != gid:
                label = parent.get("name") or want
                return {"ok": False, "status": 409, "error": "addon_id_taken",
                        "detail": f"{label} already has an add-on with id {man.id}."}
        if self.sup.running_game_id() == parent["gid"]:
            return {"ok": False, "status": 409, "error": "running",
                    "detail": "Quit the game first before adding an add-on."}
        return None

    def _check_upload_target(self, gid, man, manifest_obj):
        rec = self.games.get(gid)
        if not man.is_addon:
            compat = hardware.evaluate(man.hardware, getattr(self.sup, "hardware_profile", None))
            if compat["status"] == "refuse":
                return None, {"ok": False, "status": 400, "error": compat["reason"], "detail": compat["detail"]}
        # A game blocked on this board still owns its installed release.
        updating = bool(rec and (rec["state"] == "installed"
                                 or (rec.get("unplayable") or {}).get("reason") in validate.HARDWARE_REASONS)
                        and self.installed_info(gid) is not None)
        if rec and (self.sup.running_game_id() == gid or self.parent_running(rec)):
            return None, {"ok": False, "status": 409, "error": "running",
                          "detail": "Quit the game first before replacing it."}
        if updating:
            if self.busy_addon(gid) is not None:
                return None, {"ok": False, "status": 409, "error": "busy",
                              "detail": "Wait for this game's add-on to finish installing first."}
            mpath = self.manifest_path(gid)
            if os.path.lexists(mpath):
                try:
                    installed_obj = mf.read_file(mpath, label="installed manifest.json")
                except mf.Refused as r:
                    return None, {"ok": False, "status": 400, "error": "identity_changed", "detail": r.detail}
                why = mf.identity_change(installed_obj, manifest_obj)
                if why:
                    return None, {"ok": False, "status": 400, "error": "identity_changed", "detail": why}
            cur_rel = rec.get("release")
            if cur_rel is not None and man.release is not None and man.release < cur_rel:
                return None, {"ok": False, "status": 409, "error": "rollback",
                              "detail": f"Release {man.release} is older than installed release {cur_rel}."}
        elif man.is_addon:
            err = self._check_upload_addon_parent(gid, man, rec)
            if err is not None:
                return None, err
        return updating, None

    def _on_link_drop_upload_preflight(self, manifest_obj, size):
        try:
            man = mf.Manifest(manifest_obj)
            source_url = urls.local_url(man.id)
        except (mf.Refused, urls.BadURL) as e:
            return {"ok": False, "status": 400, "error": "invalid_cart", "detail": e.detail}
        gid = urls.game_id(source_url)
        name = validate.page_meta(manifest_obj, source_url)["name"]
        with self.sup.lock:
            if self.closing:
                return {"ok": False, "status": 503, "error": "server_stopping",
                        "detail": "Console is shutting down."}
            if gid in self._uploading or gid in self.dls:
                return {"ok": False, "status": 409, "error": "busy",
                        "detail": f"{name} is already installing."}
            updating, err = self._check_upload_target(gid, man, manifest_obj)
            if err is not None:
                return err
            self._uploading.add(gid)
        return {"ok": True, "id": gid, "url": source_url, "name": name,
                "updating": updating, "kind": man.kind}

    def _on_link_drop_upload_abort(self, gid):
        with self.sup.lock:
            self._uploading.discard(gid)

    def _on_link_drop_upload_complete(self, gid, staged_path, manifest_obj, sha256, size, entry_id):
        try:
            man = mf.Manifest(manifest_obj)
            source_url = urls.local_url(man.id)
        except (mf.Refused, urls.BadURL) as e:
            unlink(staged_path)
            with self.sup.lock:
                self._uploading.discard(gid)
            return {"ok": False, "status": 400, "error": "invalid_cart", "detail": e.detail}
        with self.sup.lock:
            self._uploading.discard(gid)
            if self.closing:
                unlink(staged_path)
                return {"ok": False, "status": 503, "error": "server_stopping",
                        "detail": "Console is shutting down."}
            if gid in self.dls:
                unlink(staged_path)
                return {"ok": False, "status": 409, "error": "busy",
                        "detail": "This game is already installing."}
            updating, err = self._check_upload_target(gid, man, manifest_obj)
            if err is not None:
                unlink(staged_path)
                return err
            rec = self.games.get(gid)
            meta = validate.page_meta(manifest_obj, source_url)
            if updating:
                if (rec.get("sha256") == sha256.lower()
                        and rec.get("manifest_sha256") == mf.manifest_sha256(manifest_obj)):
                    unlink(staged_path)
                    return {"ok": True, "id": gid, "name": rec.get("name") or meta["name"],
                            "duplicate": True, "updating": False, "status": "Already installed"}
                dl = Download(gid, updating=True, local_cart=staged_path, local_sha256=sha256,
                              upload_entry_id=entry_id)
                dl.got = dl.total = size
                dl.state = "verifying"
                self.dls[gid] = dl
                rec["update"] = {"state": "downloading", "phase": "download", "error": None}
                self.write(rec)
                self.event(dl, "verifying")
                self.changed(gid)
                self.notify_parent(rec.get("parent"))
                self.writer.after(lambda: self.spawn(dl))
                return {"ok": True, "id": gid, "name": rec.get("name") or meta["name"],
                        "duplicate": False, "updating": True, "status": "Installing update..."}
            os.makedirs(self.dir(gid), exist_ok=True)
            self.writer.dirty(self.root)
            if rec is None:
                rec = self.new_record(source_url, source_url, gid)
                self.games[gid] = rec
            self.apply_meta(rec, meta)
            rec.update(state="downloading", size=size, error=None, unplayable=None, partial=None,
                       kind=man.kind, manifest_id=man.id,
                       addon_for=man.addon_for if man.is_addon else None)
            dl = Download(gid, updating=False, local_cart=staged_path, local_sha256=sha256,
                          upload_entry_id=entry_id)
            dl.got = dl.total = size
            dl.state = "verifying"
            self.dls[gid] = dl
            self.write(rec)
            self.sup.events.write("game_added", id=gid, url=source_url)
            self.event(dl, "verifying")
            self.changed(gid)
            self.notify_parent(rec.get("parent"))
            self.writer.after(lambda: self.spawn(dl))
            return {"ok": True, "id": gid, "name": rec.get("name") or meta["name"],
                    "duplicate": False, "updating": False, "status": "Installing..."}

    def _notify_upload_entry(self, entry_id, *, title=None, status=None, tone=None):
        if entry_id is None:
            return
        with self._link_drop_lock:
            srv = self._link_drop_server
        if srv is not None and srv.active:
            srv.update_link(entry_id, title=title, status=status, tone=tone, final=True)

    def _notify_link_drop_gid(self, gid, *, new_gid=None, title=None, status=None, tone=None):
        with self._link_drop_lock:
            srv = self._link_drop_server
        if srv is not None and srv.active:
            srv.update_link_by_gid(gid, new_gid=new_gid, title=title, status=status, tone=tone, final=True)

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

    def cmd_link_drop_start(self, msg=None):
        self.stop_link_drop()
        scene = msg.get("scene") if isinstance(msg, dict) else None
        srv = link_drop.LinkDropServer(
            bind_host="0.0.0.0",
            on_link=self._on_link_drop_submit,
            on_change=self._on_link_drop_change,
            staging_dir=self.downloads,
            max_upload_bytes=self.sup.caps.get("cart_bytes", validate.CAPS["cart_bytes"]),
            reserve_bytes=self.sup.args.download_reserve,
            on_upload_preflight=self._on_link_drop_upload_preflight,
            on_upload_complete=self._on_link_drop_upload_complete,
            on_upload_abort=self._on_link_drop_upload_abort,
            scene=scene,
        )
        try:
            st = srv.start()
        except (ValueError, OSError, RuntimeError) as e:
            return {"ok": False, "error": "link_drop_start_failed", "detail": str(e)}
        with self._link_drop_lock:
            self._link_drop_server = srv
        return {"ok": True, **st}

    def stop_link_drop(self):
        with self._link_drop_lock:
            srv = self._link_drop_server
            self._link_drop_server = None
        if srv is None:
            return False
        released = self._release_sup_lock_all()
        try:
            srv.stop()
        finally:
            self._reacquire_sup_lock(released)
        return True

    def cmd_link_drop_stop(self, msg=None):
        was_active = self.stop_link_drop()
        if not was_active:
            self.sup.broadcast({
                "event": "link_drop",
                "active": False,
                "url": "",
                "port": None,
                "links": [],
            })
        return {"ok": True, "active": False}

    def cmd_link_drop_status(self, msg=None):
        with self._link_drop_lock:
            srv = self._link_drop_server
        if srv is not None and srv.active:
            st = srv.status()
            return {"ok": True, **st}
        return {
            "ok": True,
            "active": False,
            "url": "",
            "port": None,
            "links": [],
        }

    def close(self):
        with self.sup.lock:
            self.closing = True
            self.catalogs.metadata.close()
        for gid in list(self._update_checks):
            self.cancel_update_check(gid)
        self.stop_link_drop()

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
        if gid in self.dls:
            return

        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        existing_partial = prev.get("partial") or (self.partial(gid) if self._sidecar_updating(gid) else None)
        now = time.time()
        if isinstance(msg, dict) and msg.get("state") == "checked":
            status = msg.get("status")
            profile = getattr(self.sup, "hardware_profile", None)
            if status == "update_available" and profile and msg.get("hardware"):
                if hardware.evaluate(msg["hardware"], profile)["status"] == "refuse":
                    status = "up_to_date"
                    msg = {}  # Keep the installed release's HTTP validators.
            if status == "update_available":
                rec["update"] = {
                    "state": "available",
                    "version": msg.get("version"),
                    "release": msg.get("release"),
                    "size": msg.get("size"),
                    "sha256": msg.get("sha256"),
                    "cart_url": msg.get("cart_url"),
                    "hardware": msg.get("hardware"),
                    "etag": msg.get("etag"),
                    "last_modified": msg.get("last_modified"),
                    "checked_at": now,
                    "error": None,
                    "partial": existing_partial,
                }
            elif status == "up_to_date":
                if "manifest_sha256" in msg:
                    # HTTP 200. A validator omitted by the publisher has expired.
                    for k in ("etag", "weak_etag", "last_modified", "final_url"):
                        rec[k] = msg.get(k)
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
            rec["update"] = {**prev, "state": "failed", "phase": "check", "error": err,
                             "checked_at": now, "partial": existing_partial}
        self.write(rec)
        self.sup.broadcast({
            "event": "update_check",
            "id": gid,
            "state": rec["update"]["state"],
            "update": rec["update"],
        })
        self.changed(gid)
        self.notify_parent(rec.get("parent"))
    # ── downloads ──
    def start_download(self, gid):
        rec = self.games[gid]
        if self.sup.running_game_id() == gid or self.parent_running(rec):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be downloaded directly."}
        if gid in self.dls:
            return {"ok": True, "already": True}
        if gid in self._uploading:
            return {"ok": False, "error": "busy", "busy": gid}
        if rec["state"] == "installed" or self.installed_info(gid) is not None:
            return {"ok": False, "error": "already_installed"}
        allow_catalog = (
            not rec.get("game_only")
            and rec.get("parent") is None
            and rec.get("installed_at") is None
            and rec.get("kind") is None
        )
        dl = Download(gid, allow_catalog=allow_catalog)
        self.dls[gid] = dl
        rec.update(state="downloading", error=None, unplayable=None)
        self.write(rec)
        self.event(dl, "connecting")
        self.writer.after(lambda: self.spawn(dl))
        return {"ok": True}

    def start_update(self, gid):
        rec = self.games[gid]
        if self.sup.running_game_id() == gid or self.parent_running(rec):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        norm_url = str(rec.get("normalized_url") or "")
        if not norm_url.startswith(("http://", "https://")):
            return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be updated directly."}
        if rec["state"] != "installed" or self.installed_info(gid) is None:
            return {"ok": False, "error": "not_installed", "detail": "Download the game first."}
        if gid in self.dls:
            return {"ok": True, "already": True}
        if gid in self._uploading:
            return {"ok": False, "error": "busy", "busy": gid}
        self.cancel_update_check(gid)
        dl = Download(gid, updating=True)
        self.dls[gid] = dl
        prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
        rec["update"] = {**prev, "state": "downloading", "phase": "download", "error": None}
        self.write(rec)
        self.event(dl, "connecting")
        self.changed(gid)
        self.notify_parent(rec.get("parent"))
        self.writer.after(lambda: self.spawn(dl))
        return {"ok": True}

    def spawn(self, dl):
        """On the writer's thread, everything queued before the download
        now durable."""
        with self.sup.lock:
            if self.dls.get(dl.gid) is not dl or self.closing:
                if dl.local_cart:
                    unlink(dl.local_cart)
                return  # cancelled or removed meanwhile, or shutting down
            gid = dl.gid
            a = self.sup.args
            rec = self.games[gid]
            cmd = [a.fetch_python, FETCH, "--url", rec["normalized_url"], "--id", gid,
                   "--library", self.root, "--downloads", self.downloads,
                   "--stall", str(a.download_stall), "--reserve", str(a.download_reserve),
                   "--caps", json.dumps(self.sup.caps, sort_keys=True),
                   "--hardware-profile", json.dumps(getattr(self.sup, "hardware_profile", None))]
            cmd += ["--front-flag", self.front_flag()]
            if dl.local_cart:
                cmd += ["--local-cart", dl.local_cart]
                if dl.local_sha256:
                    cmd += ["--local-sha256", dl.local_sha256]
            ctx = self.context_path(gid)
            cmd += ["--context", ctx]
            try:
                with open(ctx, "w") as f:
                    json.dump(self.fetch_context(rec), f)
            except OSError as e:
                # Without it an add-on finds no game (addon_needs_game, to retry).
                self.sup.events.write("fetch_context_failed", id=gid, error=str(e))
            if dl.updating:
                cmd.append("--replace")
                if rec.get("sha256"):
                    cmd += ["--current-sha256", rec["sha256"]]
                if rec.get("manifest_sha256"):
                    cmd += ["--current-manifest-sha256", rec["manifest_sha256"]]
                if rec.get("release") is not None:
                    cmd += ["--current-release", str(rec["release"])]
            if dl.allow_catalog and not dl.updating and not dl.local_cart:
                cmd.append("--allow-catalog")
            if getattr(a, "allow_private", False):
                cmd.append("--allow-private")
            unit = None
            self.seq += 1
            if a.scope:
                # Like a game: a scope of its own, so it doesn't inherit the
                # supervisor's CPUWeight=200, and a memory cap for validation.
                unit = f"couchmix-fetch-{os.getpid()}-{self.seq}"
                cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                       *FETCH_SCOPE_LIMITS, "--"] + cmd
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
                    "kind": "interrupted", "retryable": not bool(dl.local_cart),
                    "detail": f"the {'upload' if dl.local_cart else 'download'} couldn't start: {e}"}}
                self.on_exit(dl, None)
                return
            dl.unit = unit
            self.write_pidfile()
            self.sup.events.write("download_start", id=gid, pid=dl.proc.pid, unit=unit, cmd=cmd)
            threading.Thread(target=self.read_worker, args=(dl,), daemon=True).start()

    def write_pidfile(self):
        try:
            lines = [
                f"{dl.proc.pid} {dl.unit or ''}\n"
                for dl in self.dls.values()
                if dl.proc is not None
            ]
            if lines:
                with open(self.pidfile(), "w") as f:
                    f.writelines(lines)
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
        no longer matters, the game is being removed."""
        dl = self.dls.get(gid)
        if not dl:
            return
        dl.dropped = True
        if dl.proc:
            self.signal_worker(dl, signal.SIGKILL)
            try:
                dl.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if self.dls.get(gid) is dl:
            del self.dls[gid]
        if dl.local_cart:
            unlink(dl.local_cart)
        self.write_pidfile()
        unlink(self.context_path(gid))
        unlink(self.catalog_staging(gid))
        self.sup.events.write("download_dropped", id=gid)
        self.event(dl, "cancelled")
        self._notify_upload_entry(dl.upload_entry_id, status="Cancelled", tone="bad")

    def event(self, dl, state, error=None, progress=False):
        """progress: the same state as the last event, further on."""
        dl.last_event = time.monotonic()
        rec = self.games.get(dl.gid) or {}
        msg = {"event": "download", "id": dl.gid, "state": state, "got": dl.got, "total": dl.total,
               "rate": dl.rate, "checked": dl.checked, "to_check": dl.to_check, "error": error,
               "updating": dl.updating, "parent": rec.get("parent")}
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
        if state == "metadata":
            rec = self.games.get(dl.gid)
            if rec is not None and not dl.updating:
                self.apply_meta(rec, msg.get("meta"))
                if "hardware" in msg:
                    rec["hardware"] = msg["hardware"]
                if msg.get("size") is not None:
                    rec["size"] = msg["size"]
                if msg.get("release") is not None:
                    rec["release"] = msg["release"]
                if msg.get("cover") is not None:
                    rec["cover"] = msg["cover"]
                if msg.get("kind") in ("game", "addon"):
                    # What it is, and an add-on's game, as the worker picked
                    # it (None if it couldn't: it fails next). A pin stays
                    # put: a refusal leaves it on its game's page, for a
                    # Retry there once that game is ready.
                    before = rec.get("parent")
                    parent = None
                    if msg["kind"] == "addon":
                        parent = before or msg.get("parent")
                    addon_for = msg.get("addon_for") if msg["kind"] == "addon" else None
                    rec.update(kind=msg["kind"], manifest_id=msg.get("manifest_id"),
                               addon_for=addon_for if isinstance(addon_for, str) else None,
                               parent=parent if parent in self.games else None)
                    for p in {before, rec["parent"]} - {None}:
                        self.changed(p)
                self.write(rec)
                self.changed(dl.gid)
            return
        dl.got = msg.get("got", dl.got)
        dl.total = msg.get("total", dl.total)
        dl.rate = msg.get("rate", dl.rate)
        dl.checked = msg.get("checked", dl.checked)
        dl.to_check = msg.get("to_check", dl.to_check)
        if state in ("installed", "up_to_date", "catalog", "failed", "interrupted", "cancelled"):
            dl.final = msg
            return
        changed = state != dl.state
        dl.state = state
        if changed or time.monotonic() - dl.last_event >= PROGRESS_EVERY:
            self.event(dl, state, progress=not changed)

    def on_exit(self, dl, rc):
        if self.dls.get(dl.gid) is dl:
            del self.dls[dl.gid]
            self.write_pidfile()
        unlink(self.context_path(dl.gid))
        if dl.local_cart:
            unlink(dl.local_cart)
        rec = self.games.get(dl.gid)
        snap_path = self.catalog_staging(dl.gid)
        if dl.dropped or rec is None:
            unlink(snap_path)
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
                    "kind": "interrupted", "retryable": not bool(dl.local_cart),
                    "detail": (f"the upload stopped unexpectedly (exit {rc})"
                               if dl.local_cart else f"the download stopped unexpectedly (exit {rc})")}}
        state = msg["state"]
        err = msg.get("error")
        dl.state = state
        self.sup.events.write("download_end", id=dl.gid, rc=rc, state=state, error=err,
                              took=time.monotonic() - dl.started, updating=dl.updating)
        if state == "catalog" and dl.allow_catalog and not dl.updating and not dl.local_cart:
            raw = None
            try:
                with open(snap_path, "rb") as f:
                    raw = f.read()
            except OSError:
                raw = None
            unlink(snap_path)
            source_url = rec["normalized_url"]
            before_parent = rec.get("parent")
            self.forget(dl.gid)
            cat_res = self.catalogs.follow_detected(source_url, raw=raw)
            if cat_res.get("ok"):
                cat = cat_res.get("catalog") or {}
                self.sup.broadcast({
                    "event": "catalog_promoted",
                    "from_id": dl.gid,
                    "id": cat_res["id"],
                    "catalog": cat,
                    "duplicate": bool(cat_res.get("duplicate")),
                })
                self._notify_link_drop_gid(
                    dl.gid,
                    new_gid=cat_res["id"],
                    title=cat.get("name"),
                    status="Already following" if cat_res.get("duplicate") else "Following catalog",
                    tone="ok",
                )
            self.event(dl, "cancelled")
            self.changed(dl.gid)
            if before_parent:
                self.notify_parent(before_parent)
            return
        unlink(snap_path)
        # A worker killed while it unpacked, or between its rename and its
        # installed.json, leaves half a tree: it goes (or restores .root-old-*).
        self.clear_half_install(dl.gid)
        inst = self.installed_info(dl.gid)
        if dl.updating:
            if state == "installed" and inst is not None:
                self.apply_validation(rec, msg.get("validation") or {})
                rec.update(state="installed", size=msg.get("size"), sha256=msg.get("sha256"),
                           manifest_sha256=msg.get("manifest_sha256", inst.get("manifest_sha256")),
                           release=msg.get("release", inst.get("release")),
                           cart_url=msg.get("cart_url", inst.get("cart_url")),
                           cover=msg.get("cover") if "cover" in msg else inst.get("cover"),
                           etag=msg.get("etag"), weak_etag=msg.get("weak_etag"),
                           last_modified=msg.get("last_modified"),
                           final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                           insecure=bool(msg.get("insecure")), installed_at=time.time(),
                           update=None, error=None, unplayable=None, partial=None,
                           failures=0, launch_pending=False)
                self.sup.failures.pop(dl.gid, None)
                self.drop_cache(dl.gid)
            elif inst is not None and (
                inst.get("sha256") != rec.get("sha256")
                or (inst.get("manifest_sha256") and inst.get("manifest_sha256") != rec.get("manifest_sha256"))
            ):
                self.reconcile_one(rec, [])
                if rec["state"] == "installed":
                    state, err = "installed", None
                    dl.state = state
                    rec.update(failures=0, launch_pending=False)
                    self.sup.failures.pop(dl.gid, None)
                    self.drop_cache(dl.gid)
            elif state == "up_to_date":
                if dl.local_cart:
                    rec.update(state="installed", update=None)
                else:
                    if "manifest_sha256" in msg:
                        for key in ("etag", "weak_etag", "last_modified", "final_url"):
                            rec[key] = msg.get(key)
                    new_rel = msg.get("release")
                    old_rel = rec.get("release")
                    if new_rel is not None and (old_rel is None or new_rel >= old_rel):
                        rec["release"] = new_rel
                    rec.update(
                        state="installed",
                        update={"state": "up_to_date", "checked_at": time.time(), "error": None, "partial": None},
                    )
            elif state == "cancelled":
                if dl.local_cart:
                    rec["update"] = None
                else:
                    p = self.partial(dl.gid)
                    prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
                    if p:
                        rec["update"] = {**prev, "state": "paused", "phase": "download", "error": None, "partial": p}
                    elif has_update_offer(prev):
                        rec["update"] = {**prev, "state": "available", "phase": "download", "error": None, "partial": None}
                    else:
                        rec["update"] = None
                rec["state"] = "installed"
            else:
                rec["state"] = "installed"
                if dl.local_cart:
                    rec["update"] = None
                else:
                    p = self.partial(dl.gid)
                    prev = rec.get("update") if isinstance(rec.get("update"), dict) else {}
                    rec["update"] = {
                        **prev,
                        "state": "failed",
                        "phase": "download",
                        "error": err,
                        "partial": p,
                        "checked_at": time.time(),
                    }
        elif state == "installed" and inst is not None:
            self.apply_validation(rec, msg.get("validation") or {})
            if record_kind(rec) == "addon" and not rec.get("parent"):
                parent = msg.get("parent") or inst.get("parent")
                if isinstance(parent, str) and parent in self.games:
                    rec["parent"] = parent
            rec.update(state="installed", size=msg.get("size"), sha256=msg.get("sha256"),
                       manifest_sha256=msg.get("manifest_sha256", inst.get("manifest_sha256")),
                       release=msg.get("release", inst.get("release")),
                       cart_url=msg.get("cart_url", inst.get("cart_url")),
                       cover=msg.get("cover") if "cover" in msg else inst.get("cover"),
                       etag=msg.get("etag"), weak_etag=msg.get("weak_etag"),
                       last_modified=msg.get("last_modified"),
                       final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                       insecure=bool(msg.get("insecure")), installed_at=time.time(),
                       update=None, error=None, unplayable=None, partial=None)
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
            rec.update(state="not_installed", error=None,
                       partial=None if dl.local_cart else self.partial(dl.gid))
        elif err and err.get("kind") == "invalid_cart":
            if msg.get("validation"):
                self.apply_validation(rec, msg["validation"])
            self.set_unplayable(rec, err.get("reason"), err.get("detail"), "validation")
            rec.update(error=err, partial=None)
        elif err and err.get("kind") == "offline":
            rec.update(state="not_installed", error=err, partial=self.partial(dl.gid))
        else:
            rec.update(state="failed", error=err,
                       partial=None if dl.local_cart else self.partial(dl.gid))
        # The worker used the profile it was given when it started. A probe
        # retry can finish while a download is in flight.
        self._recheck_hardware(rec)
        before_parent = rec.get("parent")
        if not dl.updating and rec["state"] == "installed":
            # Its game may have gone while it downloaded, or another add-on with
            # the same manifest id may have finished attaching concurrently.
            problem = self.attach_problem(rec)
            err_kind = "addon_needs_game"
            if not problem and record_kind(rec) == "addon" and rec.get("parent") and rec.get("manifest_id"):
                for other in self.addons_of(rec["parent"]):
                    if (other["id"] != rec["id"] and other["state"] == "installed"
                            and other.get("manifest_id") == rec["manifest_id"]):
                        parent_rec = self.games.get(rec["parent"]) or {}
                        label = parent_rec.get("name") or rec["parent"]
                        problem = f"{label} already has an add-on with id {rec['manifest_id']}"
                        err_kind = "addon_id_taken"
                        break
            if problem:
                self.detach(rec, problem)
                rec["error"]["kind"] = err_kind
                if err_kind == "addon_id_taken" or dl.local_cart:
                    rec["error"]["retryable"] = False
                state, err = "failed", rec["error"]
                dl.state = state
        if state == "installed" and rec["state"] == "unplayable":
            issue = rec["unplayable"]
            state = dl.state = "failed"
            err = {"kind": "invalid_cart", "reason": issue["reason"], "detail": issue["detail"], "retryable": False}
        self.write(rec)
        self.event(dl, state, err)
        self.changed(dl.gid)
        for p in {before_parent, rec.get("parent")} - {None}:
            self.notify_parent(p)
        if dl.upload_entry_id is not None:
            title = rec.get("name") or dl.gid
            if state == "installed":
                status = "Updated" if dl.updating else "Installed"
                tone = "ok"
            elif state == "up_to_date":
                status = "Already installed"
                tone = "ok"
            elif state == "cancelled":
                status = "Cancelled"
                tone = "bad"
            else:
                detail = (err or {}).get("detail") if isinstance(err, dict) else None
                status = detail or "Install failed"
                tone = "bad"
            self._notify_upload_entry(dl.upload_entry_id, title=title, status=status, tone=tone)

    def _sidecar_updating(self, gid):
        return bool(self._update_sidecar(gid))

    def _update_sidecar(self, gid):
        try:
            with open(self.sidecar(gid)) as f:
                sc = json.load(f)
            if isinstance(sc, dict) and sc.get("updating"):
                return sc
        except (OSError, ValueError, RecursionError):
            pass
        return {}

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
        if reason == "missing_library":
            self.set_unplayable(rec, reason, detail, "runner")
        self.write(rec)
        self.changed(gid)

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

    def cover_file(self, rec):
        """The game's downloaded cover image, as an absolute path in
        library/<id>/ (cover.png or cover.jpg). None for no cover."""
        name = rec.get("cover")
        if name not in ("cover.png", "cover.jpg"):
            return None
        gdir = self.dir(rec["id"])
        if os.path.islink(gdir):
            return None
        path = os.path.join(gdir, name)
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        if not os.path.realpath(path).startswith(os.path.realpath(gdir) + os.sep):
            return None
        return path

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
        """An install taken out: installed.json and manifest.json first, so a
        crash part way leaves half an install, which reconcile clears; then
        the tree, its cover, and its shader cache, which no other tree can use."""
        had = unlink(self.installed_path(gid))
        had = unlink(self.manifest_path(gid)) or had
        for cname in ("cover.png", "cover.jpg"):
            unlink(os.path.join(self.dir(gid), cname))
        self.writer.dirty(self.dir(gid))
        had = self.trash(self.cart(gid)) or had
        self.trash(self.root_part(gid))
        self.drop_cache(gid)
        return had

    def clear_half_install(self, gid):
        """A root.part / root.part-*, installed.json.new, manifest.json.new,
        stale .root-old-*, or a root without its installed.json: a worker that
        died part way."""
        cleared = False
        gdir = self.dir(gid)
        inst_new = self.installed_path(gid) + ".new"
        man_new = self.manifest_path(gid) + ".new"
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
            try:
                commit_install_metadata(gdir)
                self.writer.dirty(gdir)
                cleared = True
            except OSError:
                return cleared
        if unlink(inst_new):
            cleared = True
        if unlink(man_new):
            cleared = True
        for cname in ("cover.new.png", "cover.new.jpg"):
            if unlink(os.path.join(gdir, cname)):
                cleared = True
        for rp in root_parts:
            cleared = self.trash(rp) or cleared
        if backups and not os.path.lexists(self.cart(gid)) and os.path.isfile(self.installed_path(gid)):
            newest = backups[-1]
            try:
                os.rename(newest, self.cart(gid))
                backups.pop()
                self.writer.dirty(gdir)
                cleared = True
            except OSError:
                return cleared
        for b in backups:
            cleared = self.trash(b) or cleared
        if os.path.lexists(self.cart(gid)) and self.installed_info(gid) is None:
            unlink(self.installed_path(gid))
            unlink(self.manifest_path(gid))
            cleared = self.trash(self.cart(gid)) or cleared
        return cleared

    def _manifest_exists(self, gid):
        try:
            return stat.S_ISREG(os.lstat(self.manifest_path(gid)).st_mode)
        except OSError:
            return False

    def check_installed(self, gid):
        """Launch-time check, under the lock, and cheap: the tree is there,
        with its manifest beside it and its program inside it, and
        installed.json says it's the install the record knows."""
        rec = self.games[gid]
        root = self.cart(gid)
        if os.path.islink(root) or not os.path.isdir(root):
            rec.update(state="not_installed", installed_at=None)
            self.write(rec)
            self.changed(gid)
            self.notify_parent(rec.get("parent"))
            return "not_installed", "the game's files are missing; download it again"
        inst = self.installed_info(gid)
        program = ((rec.get("validation") or {}).get("program") or {}).get("path")
        has_program = record_kind(rec) == "addon" or self.tree_file(gid, program)  # an add-on has none
        if (inst is None or (rec.get("sha256") and inst["sha256"] != rec["sha256"])
                or not self._manifest_exists(gid) or not has_program):
            self.discard_changed_cart(rec)
            self.write(rec)
            self.changed(gid)
            self.notify_parent(rec.get("parent"))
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
        for runtime or hardware requirements are judged again, and a
        deleted profile's saves go."""
        for d in (self.root, self.downloads, self.saves_root, self.caches_root, self.dev_data_root):
            os.makedirs(d, exist_ok=True)
        self.data_sizes.clear()
        self._data_jobs.clear()
        notes = []
        for name in sorted(os.listdir(self.root)):
            path = os.path.join(self.root, name)
            if name.startswith(".trash-"):
                try:
                    remove_trashed(path)
                except OSError as e:
                    notes.append(("trash_cleanup_failed", f"{name}: {e}"))
                else:
                    notes.append(("trash_emptied", name))
                continue
            if os.path.islink(path) or not os.path.isdir(path):
                continue
            for f in os.listdir(path):
                if f.startswith(".trash-data-"):
                    self.writer.dirty(path)
                    self.writer.rmtree(os.path.join(path, f))
                    notes.append(("data_cleanup_queued", f"{name}/{f}"))
                elif f.startswith(("game.json.tmp", "installed.json.tmp", "manifest.json.tmp")) or (
                    f.startswith("cover.") and ".tmp-" in f
                ):
                    unlink(os.path.join(path, f))
                    notes.append(("temp_removed", f"{name}/{f}"))
            try:
                with open(os.path.join(path, "game.json")) as f:
                    rec = json.load(f)
                if not isinstance(rec, dict) or rec.get("id") != name or rec.get("state") not in GAME_STATES:
                    raise ValueError("not a record for this directory")
                url = rec.get("normalized_url")
                if not isinstance(url, str):
                    raise ValueError("its URL isn't this game's")
                expected_id = (urls.game_id(url) if urls.is_local_url(url)
                               else urls.game_id(urls.manifest_url(urls.normalize(url))))
                if expected_id != name:
                    raise ValueError("its URL isn't this game's")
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
            self.games[name] = rec
            before = json.dumps(rec, sort_keys=True)
            self.reconcile_one(rec, notes)
            if json.dumps(rec, sort_keys=True) != before:
                self.write(rec)
        self.reconcile_addons(notes)
        for f in sorted(os.listdir(self.downloads)):
            gid = f.split(".", 1)[0]
            if gid not in self.games or ".tmp" in f or f.endswith(".catalog.json"):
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
        self.reconcile_data(notes)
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

    def reconcile_addons(self, notes):
        """Once every record is read: an add-on whose game's record is gone
        (a removal the console went down in the middle of) goes too, and
        an installed one that isn't attached to its game is detached. One
        whose game's directory is still there, its record unreadable (an
        "orphan", left for a person), is left as it is with it."""
        kept = set()
        for rec in list(self.games.values()):
            parent = rec.get("parent")
            if parent and parent not in self.games and rec.get("kind") != "game":
                if isinstance(parent, str) and GID.fullmatch(parent) and os.path.isdir(self.dir(parent)):
                    kept.add(rec["id"])
                    notes.append(("addon_parent_orphan", f"{rec['id']}: {parent}"))
                    continue
                self.forget(rec["id"])
                notes.append(("addon_orphan_removed", rec["id"]))
        for rec in self.games.values():
            if rec["id"] in kept:
                continue
            problem = self.attach_problem(rec) if rec["state"] == "installed" else None
            if problem:
                self.detach(rec, problem)
                self.write(rec)
                notes.append(("addon_detached", rec["id"]))

    def reconcile_caches(self, notes):
        """Shader caches with nothing to run them: a removed game's or one
        whose tree went (a crash between its tree's going and its cache's), a dev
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

    def reconcile_data(self, notes):
        """Queue current games for background accounting. Discard retired dev carts' downloads."""
        for gid, rec in self.games.items():
            if record_kind(rec) == "game":
                self.data_for_view(self.data_dir(gid))
        carts = getattr(self.sup.args, "carts", None)
        for name in os.listdir(self.dev_data_root):
            if not name.startswith("dev-"):
                continue
            path = os.path.join(self.dev_data_root, name)
            try:
                cart = os.path.join(carts, name[4:] + ".cmx") if carts else None
                belongs = cart and stat.S_ISREG(os.lstat(cart).st_mode)
            except FileNotFoundError:
                belongs = False
            except OSError:
                belongs = True  # keep downloads if the cart directory can't be read
            if belongs:
                self.data_for_view(path)
            else:
                try:
                    remove_trashed(path)
                except OSError as e:
                    notes.append(("dev_data_cleanup_failed", f"{name}: {e}"))
                else:
                    self.writer.dirty(self.dev_data_root)
                    notes.append(("dev_data_removed", name))

    def _refuse_hardware(self, rec, reason, detail):
        issue = rec.get("unplayable") or {}
        changed = rec["state"] != "unplayable" or (issue.get("reason"), issue.get("detail")) != (reason, detail)
        if changed:
            self.set_unplayable(rec, reason, detail, "validation")
            rec["error"] = None
        if rec.get("partial") is not None or rec.get("update") is not None:
            rec.update(partial=None, update=None)
            changed = True
        # A live worker still owns its part. on_exit rechecks the game
        # once the worker has committed or stopped using it.
        gid = rec["id"]
        if gid not in self.dls:
            if unlink(self.part(gid)) | unlink(self.sidecar(gid)):
                self.writer.dirty(self.downloads)
        return changed

    def _recheck_hardware(self, rec):
        """Change only hardware-dependent playability, preserving the installed tree."""
        issue = rec.get("unplayable") or {}
        blocked = issue.get("reason") in validate.HARDWARE_REASONS
        if rec["state"] not in ("installed", "not_installed") and not blocked:
            return False
        compat = self.hardware_compat(rec)
        if compat is None:
            return False
        changed = False
        if compat["status"] == "refuse":
            return self._refuse_hardware(rec, compat["reason"], compat["detail"])
        if blocked:
            installed = self.installed_info(rec["id"]) is not None
            rec.update(state="installed" if installed else "not_installed", error=None, unplayable=None)
            changed = True
        return self._suppress_unplayable_update(rec) or changed

    def _suppress_unplayable_update(self, rec):
        upd = rec.get("update")
        profile = getattr(self.sup, "hardware_profile", None)
        if (not isinstance(upd, dict) or profile is None or record_kind(rec) == "addon"
                or upd.get("state") not in ("available", "paused", "failed")):
            return False
        if "hardware" not in upd:
            # Old available offers predate compatibility checks. Ask the
            # publisher on the next check. A partial still has its manifest.
            if upd.get("partial"):
                manifest = self._update_sidecar(rec["id"]).get("manifest")
                if not isinstance(manifest, dict):
                    return False
                try:
                    requirements = mf.Manifest(manifest, require_id=False).hardware
                except mf.Refused:
                    return False
            elif upd["state"] == "available":
                rec["update"] = None
                return True
            else:
                return False
        else:
            requirements = upd["hardware"]
        if hardware.evaluate(requirements, profile)["status"] != "refuse":
            return False
        if upd.get("partial"):
            unlink(self.part(rec["id"]))
            unlink(self.sidecar(rec["id"]))
            self.writer.dirty(self.downloads)
        rec["update"] = None
        return True

    def recheck_hardware(self):
        """Called under the supervisor lock when a new probe result is available."""
        for gid, dl in self.dls.items():
            if not dl.updating or dl.proc is None:
                continue
            # An update that started before the probe recovered must check
            # today's profile before swapping out the playable release.
            try:
                fetch.write_json_atomic(self.context_path(gid), {
                    **self.fetch_context(self.games[gid]), "hardware_profile": self.sup.hardware_profile,
                })
            except OSError as e:
                self.sup.events.write("fetch_context_failed", id=gid, error=str(e))
                self.cmd_cancel_download({"id": gid})
        for rec in self.games.values():
            if self._recheck_hardware(rec):
                self.write(rec)

    def reconcile_one(self, rec, notes):
        gid = rec["id"]
        is_local = urls.is_local_url(rec.get("normalized_url"))
        if rec["state"] == "downloading":
            if is_local:
                rec.update(state="failed", partial=None, error={
                    "kind": "interrupted", "retryable": False,
                    "detail": "the upload stopped when the console restarted"})
            else:
                rec.update(state="failed", partial=self.partial(gid), error={
                    "kind": "interrupted", "retryable": True,
                    "detail": "the download stopped when the console restarted"})
            notes.append(("download_interrupted", gid))
        if self.clear_half_install(gid):
            notes.append(("half_install_removed", gid))
        u = rec.get("unplayable") or {}
        inst = self.installed_info(gid)
        profile = getattr(self.sup, "hardware_profile", None)
        if inst is not None:
            same = (
                inst["sha256"] == rec.get("sha256")
                and (not inst.get("manifest_sha256") or inst.get("manifest_sha256") == rec.get("manifest_sha256"))
            )
            hardware_blocked = u.get("reason") in validate.HARDWARE_REASONS
            if same and (rec["state"] == "installed" or hardware_blocked):
                # A hardware-only mismatch is reversible when the card
                # moves between consoles. Keep the install and its add-ons.
                refusal = validate.runtime_refusal((rec.get("validation") or {}).get("manifest"), profile)
                if refusal and refusal[0] in validate.HARDWARE_REASONS:
                    self._refuse_hardware(rec, *refusal)
                    return
                if refusal is None:
                    if hardware_blocked:
                        rec.update(state="installed", error=None, unplayable=None)
                    upd = rec.get("update") if isinstance(rec.get("update"), dict) else None
                    if upd and upd.get("state") == "downloading":
                        if is_local:
                            rec["update"] = None
                        else:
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
                        if has_update_offer(upd):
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
                    self._suppress_unplayable_update(rec)
                    return
                self.remove_tree(gid)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None, update=None)
                notes.append(("runtime_now_refused", gid))
                return
            if rec["state"] == "unplayable" and u.get("source") == "runner" and same:
                return
            # An install the record doesn't know: the worker installed it
            # and the supervisor died before writing the record, or the
            # record is out of date. Only the worker writes installed.json,
            # after its full check. Recheck the requirements against this console.
            res = inst["validation"]
            refusal = validate.runtime_refusal(res.get("manifest"), profile)
            if refusal and refusal[0] not in validate.HARDWARE_REASONS:
                self.remove_tree(gid)
                self.apply_validation(rec, res)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None)
                notes.append(("invalid_cart_removed", f"{gid}: {refusal[0]}"))
                return
            self.apply_validation(rec, res)
            if record_kind(rec) == "addon" and not rec.get("parent"):
                parent = inst.get("parent")
                if isinstance(parent, str) and GID.fullmatch(parent):
                    rec["parent"] = parent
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
            old_sha = rec.get("sha256")
            rec.update(state="installed", size=inst["size"], sha256=inst["sha256"],
                       manifest_sha256=inst.get("manifest_sha256", rec.get("manifest_sha256")),
                       release=inst.get("release", rec.get("release")),
                       cart_url=inst.get("cart_url", rec.get("cart_url")),
                       cover=inst.get("cover", rec.get("cover")),
                       etag=inst.get("etag", rec.get("etag")),
                       weak_etag=inst.get("weak_etag", rec.get("weak_etag")),
                       last_modified=inst.get("last_modified", rec.get("last_modified")),
                       final_url=inst.get("final_url") or rec.get("final_url"),
                       redirects=redirects,
                       insecure=insecure,
                       installed_at=installed_at if type(installed_at) in (int, float) else time.time(),
                       update=None,
                       error=None, unplayable=None, partial=None)
            if not same and old_sha:
                rec.update(failures=0, launch_pending=False)
                self.sup.failures.pop(gid, None)
                self.drop_cache(gid)
            # The worker deletes its download once installed.json is down;
            # killed in between, it's here still.
            if unlink(self.part(gid)) | unlink(self.sidecar(gid)):
                self.writer.dirty(self.downloads)
            if refusal:
                self.set_unplayable(rec, *refusal, "validation")
            notes.append(("cart_adopted", gid))
            return
        if rec["state"] == "unplayable" and u.get("source") == "validation" and u.get("reason") in validate.RUNTIME_REASONS:
            # This cart was refused before installation. A changed console
            # may now qualify to download it.
            manifest = (rec.get("validation") or {}).get("manifest")
            if not isinstance(manifest, dict):
                self._recheck_hardware(rec)
                return
            refusal = validate.runtime_refusal(manifest, profile)
            if refusal is None:
                rec.update(state="not_installed", error=None, unplayable=None, partial=None)
                notes.append(("runtime_now_playable", gid))
            elif refusal[0] in validate.HARDWARE_REASONS:
                self._refuse_hardware(rec, *refusal)
            elif (u["reason"], u.get("detail")) != refusal:
                self.set_unplayable(rec, *refusal, "validation")
                if isinstance(rec.get("error"), dict):
                    rec["error"] = {**rec["error"], "reason": refusal[0], "detail": refusal[1]}
            return
        if rec["state"] == "installed" or (rec["state"] == "unplayable" and u.get("source") == "runner"):
            rec.update(state="not_installed", installed_at=None, unplayable=None)
            notes.append(("cart_missing", gid))
        self._recheck_hardware(rec)


CART_CHANGED = "the installed cartridge changed on disk; download it again"
