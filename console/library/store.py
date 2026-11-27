"""The library as the supervisor keeps it: records on disk, the one download
at a time, and putting things right after a crash.

On-disk layout under one filesystem:

  library/<id>/game.json       the record; exists from the moment a game is added
  library/<id>/root/           the installed cart, unpacked: the game's /app
  library/<id>/installed.json  what root/ was unpacked from (the archive's
                               size and SHA-256, its validation); root/ with
                               it is an install, root/ without it half of one
  downloads/<id>.part          a download in progress, and .json to resume it
  saves/<profile>/<id>/        the game's saves, its /save in the jail (milestone 021);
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
here so a restart or a reboot doesn't clear them (milestone 011).

played is each profile's history with the game (milestone 017):
{profile id: {"last_played", "playtime_s", "play_count"}}, and the
profile's save_cleared_at and save_set_aside_at once they're set.
playtime_s is the profile's time in front, all told, in seconds (milestone
016): the supervisor adds to it as the game runs (Supervisor.front). A
record from milestone 016 kept these at the top; reconcile moves them,
unchanged, to the --profile one, whose saves they were played with.

Profiles (milestone 017): up to PROFILE_MAX, each with a name and avatar.
profiles.json keeps the profiles and the active ID. A profile's saves are saves/<id>/; the first one, from before there were profiles, is
"default", so nothing on disk moves. Launches, and the saves and history
in replies, are the active profile's.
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
import urllib.parse

from library import catalog_client, companion, device_key, fetch, lan_drop, urls, validate
from runner import manifest as mf, pack as cart_pack
from studio import service as studio_service

GAME_STATES = ("downloading", "installed", "failed", "not_installed", "unplayable")
NON_URL_SOURCE_KINDS = frozenset(("lan_drop", "studio"))
_SAFE_CACHE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
FETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch.py")
PROGRESS_EVERY = 0.25  # at most ~4 download events a second
KILL_GRACE = 3.0
PROFILE_MAX = 8
PROFILE_AVATARS = 32  # stable catalogue indices shared with the launcher
PROFILE_NAME_MAX = 16
# The catalog's takedown list: fetched at most this often, and again on a
# Popular refresh (but never more than once a TAKEDOWNS_MIN_S).
TAKEDOWNS_EVERY_S = 3 * 3600
TAKEDOWNS_MIN_S = 60
REMOVED_BY_CATALOG = "Removed by the catalog"
# How long a command that needs a game installed (a remix of a Popular game)
# waits for its download before it gives up.
INSTALL_WAIT_S = 6 * 3600


def url_origin(url):
    """(scheme, host, port) of an http(s) URL, the port filled in; or None."""
    try:
        u = urllib.parse.urlsplit(url or "")
        scheme = u.scheme.lower()
        if scheme not in ("http", "https") or not u.hostname:
            return None
        return scheme, u.hostname.lower(), u.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None


class _LazyDeviceKey:
    """The console's device key, made (openssl) only when a request is signed:
    not on the supervisor's loop the first time anything asks whether a
    catalog is configured."""

    def __init__(self, get):
        self._get = get

    def sign_request(self, *args, **kwargs):
        return self._get().sign_request(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._get(), name)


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
    """Give old or recovered profiles an unused avatar where possible."""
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
        created = p.get("created")
        out.append({"id": p["id"], "name": name, "avatar": p.get("avatar"),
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
    def __init__(self, gid):
        self.gid = gid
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


def _catalog_pin(game):
    """{sha256, size} from a catalog listing, when it has well-formed ones."""
    sha = game.get("sha256")
    size = game.get("size_bytes")
    sha = sha.strip().lower() if isinstance(sha, str) else None
    if not (sha and len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)):
        sha = None
    if type(size) is not int or size <= 0:
        size = None
    if sha is None and size is None:
        return None
    return {"sha256": sha, "size": size}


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
        self._state_root = os.path.dirname(os.path.abspath(a.saves))
        self._device_key = None
        self._catalog = None
        self._studio = None
        self._studio_lock = threading.RLock()
        # catalog.json beside profiles.json: the catalog URL set on the
        # console, and its takedown list as last fetched.
        self.catalog_state_path = os.path.join(self._state_root, "catalog.json")
        self._catalog_saved_url = ""
        self._takedowns = set()
        self._takedowns_at = 0.0
        self._takedowns_url = ""
        self._takedowns_lock = threading.Lock()  # one fetch at a time
        self._takedowns_tried = 0.0  # monotonic, the last fetch begun
        self._catalog_sync = None  # the periodic takedown thread (start_catalog_sync)
        self._catalog_stop = threading.Event()
        # A command waiting on a download (a remix of a Popular game): gid ->
        # [Event], set when that download ends, however it ends.
        self._install_waiters = {}
        self._launch_after_install = set()  # catalog_install launch=True, until installed
        # A build of the game that is running (a tweak): its tree waits in
        # root.pending until the game is over (apply_pending_install).
        self._pending_installs = {}
        self._archive_lock = threading.Lock()  # one cart.cmx pack at a time
        # Parking the studio while a game runs (low-RAM boards), on a thread
        # of its own: stopping T3 and its agents can take seconds, never
        # under the supervisor's lock.
        self._park_cond = threading.Condition()
        self._park_want = False  # a game is launching or running
        self._park_have = False  # what the studio was last told
        self._park_thread = None

        self.profiles = []  # [{"id", "name", "avatar", "created"}], in the order they were made
        self.active = a.profile
        self.games = {}
        self.dl = None
        self.seq = 0
        self.writer = Writer(self.write_failed)
        self.closing = False  # shutting down: start no more workers
        self.game_front = False  # a game is launching or in front: verifying goes slow (set_front)
        unlink(self.front_flag())  # a supervisor before us may have left it
        self.load_profiles()
        self.load_catalog_state()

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

    def cart_archive(self, gid):
        """A .cmx of the installed cart, for Publish and Remix: the file a
        LAN drop or a build installed, or packed from the tree. Its sidecar
        (cart_archive_for) names the install it is of."""
        return os.path.join(self.root, gid, "cart.cmx")

    def cart_archive_for(self, gid):
        return os.path.join(self.root, gid, "cart.cmx.sha256")

    def pending_root(self, gid):
        """A build of a game that was running, waiting for it to end."""
        return os.path.join(self.root, gid, "root.pending")

    def pending_installed_path(self, gid):
        return os.path.join(self.root, gid, "installed.json.pending")

    @property
    def device_key(self):
        with self._studio_lock:
            if self._device_key is None:
                self._device_key = device_key.DeviceKey(os.path.join(self._state_root, "device"))
            return self._device_key

    def catalog_url_setting(self):
        """(the catalog URL, where it's from): --catalog-url, then
        COUCHMIX_CATALOG_URL, then the one set on the console
        (set_catalog_url, kept in catalog.json); ("", "none") for none."""
        flag = (getattr(self.sup.args, "catalog_url", None) or "").strip()
        if flag:
            return flag, "flag"
        env = os.environ.get("COUCHMIX_CATALOG_URL", "").strip()
        if env:
            return env, "env"
        if self._catalog_saved_url:
            return self._catalog_saved_url, "setting"
        return "", "none"

    @property
    def catalog(self):
        with self._studio_lock:
            if self._catalog is None:
                url, _ = self.catalog_url_setting()
                self._catalog = catalog_client.CatalogClient(
                    url, device_key=_LazyDeviceKey(lambda: self.device_key))
            return self._catalog

    @property
    def studio(self):
        with self._studio_lock:
            if self._studio is None:
                studio_dir = getattr(self.sup.args, "studio_dir", None) or os.path.join(self._state_root, "studio")
                self._studio = studio_service.StudioService(
                    studio_dir,
                    on_event=self._on_studio_job_event,
                    on_built=self._on_studio_built,
                )
                with self._park_cond:
                    # A new studio isn't parked: if a game is running, the
                    # park thread parks it too.
                    self._park_have = False
                    self._park_cond.notify_all()
                if self._park_want:
                    self._start_park_thread()
            return self._studio

    def active_profile_name(self):
        p = next((x for x in self.profiles if x.get("id") == self.active), None)
        return (p.get("name") if p else None) or "Player"

    @property
    def saves(self):
        """The active profile's saves."""
        return self.profile_dir(self.active)

    def profile_dir(self, pid):
        return os.path.join(self.saves_root, pid)

    def save_dir(self, gid, profile=None):
        """The game's saves for a profile: a directory, the jail's /save."""
        return os.path.join(self.profile_dir(profile or self.active), gid)

    save_path = save_dir  # the name the game page and the bench know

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
                "notes": [], "runtime": None, "adapter": None,

                "creator": None, "description": None, "cover": None, "cover_file": None,
                "source": {"kind": "url"},
                "size": None, "sha256": None, "etag": None, "last_modified": None,
                "final_url": None, "redirects": [], "insecure": url.startswith("http:"),
                "installed_at": None, "validation": None, "error": None,
                "unplayable": None, "partial": None, "played": {},
                "last_run": None, "memory_peak_max": None, "tasks_peak_max": None,
                "save_size": None,
                "failures": 0, "launch_pending": False}

    def apply_validation(self, rec, res):
        """Copy what the game page shows from a validation result."""
        meta = res.get("meta") or {}
        for k in ("name", "name_source", "version", "players", "notes", "runtime",
                  "adapter", "creator", "description", "cover"):
            if k in meta and (
                k != "name"
                or rec.get("name_source") not in NON_URL_SOURCE_KINDS
                or meta.get("name_source") == "manifest"
            ):
                rec[k] = meta[k]
        rec["validation"] = res
        # The cart's own cover, as a path the launcher can open: only while
        # it's a file in the installed tree.
        cover = rec.get("cover")
        gid = rec.get("id")
        rec["cover_file"] = (os.path.join(self.cart(gid), *cover.split("/"))
                             if gid and isinstance(cover, str) and self.tree_file(gid, cover) else None)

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

    @staticmethod
    def _runtime_label(rec):
        return "Godot 4" if rec.get("runtime") == "couchmix-godot" else None

    def summary(self, rec):
        """What the library's lists show: the save and the history are the
        active profile's."""
        gid = rec["id"]
        save = self.save_status(gid)
        played = self.played_by(rec)
        source = rec.get("source") or {"kind": "url"}
        manifest = (rec.get("validation") or {}).get("manifest")
        out = {"id": gid, "name": rec["name"], "state": rec["state"], "size": rec["size"],
               "players": rec.get("players"), "tags": game_tags(source, manifest),
               "has_save": save["state"] == "saved", "last_saved": save["last_saved"],
               "last_played": played.get("last_played"), "playtime_s": self.playtime(gid),
               "play_count": played.get("play_count") or 0, "added": rec["added"],
               "error": rec["error"], "unplayable": rec["unplayable"],
               "runtime": rec.get("runtime"), "adapter": rec.get("adapter"),
               "runtime_label": self._runtime_label(rec),
               "source": source,
               "cover_file": rec.get("cover_file") if rec["state"] == "installed" else None,
               "catalog_id": rec.get("catalog_id"),
               "catalog_removed": self.catalog_removed(gid),
               "parent_id": rec.get("parent_id"),
               "studio_project": rec.get("studio_project"),
               # What a stopped download kept: its tile's Options offer
               # Resume and Discard download, with the size.
               "partial": rec["partial"]}
        if self.dl and self.dl.gid == gid:
            out["download"] = self.download_view(self.dl)
        return out

    @staticmethod
    def download_view(dl):
        return {"state": dl.state, "got": dl.got, "total": dl.total, "rate": dl.rate,
                "checked": dl.checked, "to_check": dl.to_check}

    # ── commands ──
    def cmd_add(self, msg, reply=None):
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
        # The active profile's history, where it was before profiles; the
        # record's played has every profile's.
        played = self.played_by(rec)
        game.update(last_played=played.get("last_played"), play_count=played.get("play_count") or 0,
                    save_cleared_at=played.get("save_cleared_at"),
                    save_set_aside_at=played.get("save_set_aside_at"), profile=self.active)
        game["save"] = self.save_status(gid)
        game["has_save"] = game["save"]["state"] == "saved"
        game["save_path"] = self.save_dir(gid)
        game["runtime_label"] = self._runtime_label(rec)
        game["running"] = self.sup.running_game_id() == gid
        game["failures"] = self.sup.failures.get(gid, 0)
        game["playtime_s"] = self.playtime(gid)
        if rec["state"] != "installed":
            game["cover_file"] = None
        game["catalog_removed"] = self.catalog_removed(gid)
        game["download"] = None
        if self.dl and self.dl.gid == gid:
            game["download"] = self.download_view(self.dl)
        return {"ok": True, "game": game}

    def cmd_download(self, msg, reply=None):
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
        if rec["state"] in ("installed", "unplayable"):
            return {"ok": False, "error": "installed"}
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
        self.drop_download(gid)
        unlink(self.part(gid))
        unlink(self.sidecar(gid))
        # The tree first, then the record: a crash in between leaves an
        # "installed" record with no tree, which reconcile turns into
        # not_installed. The other order would bring the tree back. The
        # writer syncs the directory before it renames the record in.
        removed = self.remove_tree(gid)
        rec.update(state="not_installed", error=None, partial=None, unplayable=None, installed_at=None,
                   cover_file=None)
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
        # And the .cmx kept beside a tree for Publish and Remix: one stat each.
        for g in self.games:
            try:
                carts += os.stat(self.cart_archive(g)).st_size
            except OSError:
                pass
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

    # ── profiles (milestone 017) ──
    def load_profiles(self):
        """At start: profiles.json, or, when it's missing or can't be read,
        profiles made from the directories under saves/, so no save is ever
        without its profile: the --profile one first, as Player 1, then the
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
            needs_migration = any("color" in p or not valid_avatar(p.get("avatar")) for p in data["profiles"])
            if data.get("active") != self.active or needs_migration:
                assign_avatars(self.profiles)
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
        first = self.sup.args.profile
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

    def migrate(self, rec):
        """A record from before profiles (milestone 016) keeps its history
        at the top: it moves, values unchanged, to the --profile one, whose
        saves it was played with. Its saves stay where they are. True if
        the record changed."""
        if "played" in rec:
            return False
        moved = {k: rec.pop(k) for k in PLAYED if k in rec}
        for k in ("save_cleared_at", "save_set_aside_at"):
            v = rec.pop(k, None)
            if v:
                moved[k] = v
        rec["played"] = {}
        if any(moved.values()):
            rec["played"][self.sup.args.profile] = {"last_played": None, "playtime_s": 0, "play_count": 0,
                                                    **moved}
        return True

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
        return self._install_local_cart(staged_path, ident, source_kind="lan_drop")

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

    def _on_companion_api(self, method, api_path, body_bytes):
        return companion.handle_companion_api(method, api_path, body_bytes, self)

    def _on_studio_job_event(self, job):
        self.sup.broadcast({"event": "studio_job", "job": job})

    def _on_studio_built(self, proj, cmx_path, auto_launch=True):
        sha = validate.sha256_file(cmx_path)
        ident = {
            "sha256": sha,
            "size": os.path.getsize(cmx_path),
            "title": proj.get("title") or "AI Game",
            "filename": os.path.basename(cmx_path),
            "kind": "studio",
            "studio_project": proj.get("project_id"),
            "parent_id": proj.get("parent_id"),
            "prompt": proj.get("prompt"),
        }
        with self._install_lock:
            res = self._install_local_cart(cmx_path, ident, source_kind="studio",
                                           fixed_uri=f"studio://{proj['project_id']}")
        gid = res.get("game_id") or res.get("id")
        if res.get("ok") and auto_launch and gid:
            if res.get("pending"):
                self._reload_running(gid)
            else:
                self._request_launch(gid)
        return res

    def _request_launch(self, gid):
        """Ask for gid to be played (the launcher starts it, if it's on its
        screens): a build's auto-launch, a catalog Download & Play."""
        if hasattr(self.sup, "request_studio_launch"):
            self.sup.request_studio_launch(gid)

    def _reload_running(self, gid):
        """A new build of the game that's running: Reload TV. The game is
        quit with a save and launched again (the supervisor's restart),
        and the build goes in between (apply_pending_install). A game that
        can't restart now (still starting) gets the new build when it's
        over, and is played again then."""
        restart = getattr(self.sup, "restart", None)
        with self.sup.lock:
            r = restart() if callable(restart) and self.game_in_use(gid) else None
            if isinstance(r, dict) and r.get("ok"):
                return
            pending = self._pending_installs.get(gid)
            if pending is not None:
                pending["launch"] = True
            elif not self.game_in_use(gid):
                # It ended meanwhile, and the build went in with it.
                self._request_launch(gid)

    def _install_local_cart(self, staged_path, ident, *, source_kind="lan_drop", fixed_uri=None):
        sha = ident.get("sha256") or ""
        if len(sha) < 16:
            return {"ok": False, "error": "bad_hash", "detail": "Missing file hash"}
        ident_uri = fixed_uri or f"landrop://{sha[:16]}"
        gid = urls.game_id(ident_uri)
        fname = os.path.basename(staged_path)
        staged_size = int(ident.get("size") or os.path.getsize(staged_path))

        created_new_record = False
        new_record = None
        with self.sup.lock:
            existing = self.games.get(gid)
            if (source_kind == "lan_drop" and existing is not None
                    and existing.get("state") == "installed" and self.installed_info(gid) is not None):
                return {"ok": True, "id": gid, "game_id": gid, "duplicate": True, "status": "installed"}
            if self.dl and self.dl.gid == gid:
                return {"ok": False, "error": "downloading", "detail": "Game is currently downloading"}
            os.makedirs(self.dir(gid), exist_ok=True)
            self.writer.dirty(self.root)
            if existing is None:
                rec = self.new_record(ident_uri, ident_uri, gid)
                rec["name"] = urls.display_text(str(ident.get("title") or fname), 100)
                rec["name_source"] = source_kind
                rec["source"] = {"kind": source_kind, "sha256": sha, "filename": fname}
                self.games[gid] = new_record = rec
                self.write(rec)
                created_new_record = True
        if created_new_record:
            self.writer.flush(timeout=5.0)

        pacer = self._make_local_pacer()
        root_part = os.path.join(self.dir(gid), f"root.part-{secrets.token_hex(4)}")
        inst_new = self.installed_path(gid) + ".new"
        try:
            res = validate.validate(staged_path, url=ident_uri, caps=self.sup.caps, progress=pacer)
            if not res["ok"]:
                raise validate.Refused(res["reason"], res["detail"])
            needed = res["unpacked_total"] + res["files"] * fetch.BLOCK + self.sup.args.download_reserve
            if fetch.free_bytes(self.dir(gid)) < needed:
                raise validate.Refused("no_space", "Not enough free space to install the cartridge")
            validate.extract(staged_path, root_part, progress=pacer)
            # Keep an archive copy for one-tap Publish and Remix without re-downloading.
            self._keep_archive(gid, staged_path, sha)

            now = time.time()
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            source_rec = {
                "kind": source_kind,
                "sha256": sha,
                "filename": fname,
                "runtime": res.get("runtime") or ident.get("runtime"),
                "adapter": (res.get("meta") or {}).get("adapter") or ident.get("adapter"),
                "dropped_at": now_iso,
            }
            if ident.get("studio_project"):
                source_rec["studio_project"] = ident["studio_project"]
            installed_payload = {
                "version": 1, "url": ident_uri, "size": staged_size, "sha256": sha,
                "etag": None, "last_modified": None, "final_url": None, "redirects": [],
                "insecure": False, "installed_at": now, "source": source_rec, "validation": res,
            }
            # Synced here, off the lock: an fsync on the card can take
            # seconds. A crash before the rename below leaves root.part-*
            # beside it, and clear_half_install takes both away.
            fetch.write_json_atomic(inst_new, installed_payload, sync=True)
            old_backup = None
            with self.sup.lock:
                rec = self.games.get(gid)
                if rec is not (existing if existing is not None else new_record):
                    shutil.rmtree(root_part, ignore_errors=True)
                    unlink(inst_new)
                    return {"ok": False, "error": "no_such_game", "detail": "Game was removed before commit"}
                if self.game_in_use(gid):
                    # The game is running (a tweak while it plays): its
                    # tree is its /app, read by path as it loads. Never
                    # changed under it: the build waits beside it, and goes
                    # in once the game is over (apply_pending_install).
                    self._discard_pending(gid)
                    os.rename(root_part, self.pending_root(gid))
                    os.replace(inst_new, self.pending_installed_path(gid))
                    self.writer.dirty(self.dir(gid))
                    self._pending_installs[gid] = {"res": res, "ident": dict(ident), "source_kind": source_kind,
                                                   "source": source_rec, "size": staged_size, "sha256": sha,
                                                   "installed_at": now, "launch": False}
                    self.sup.events.write(f"{source_kind}_pending", id=gid, title=ident.get("title"))
                    return {"ok": True, "id": gid, "game_id": gid, "status": "pending", "pending": True,
                            "duplicate": False}
                root_dest = self.cart(gid)
                if os.path.lexists(root_dest):
                    old_backup = os.path.join(self.dir(gid), f".root-old-{time.time_ns()}")
                    os.rename(root_dest, old_backup)
                os.rename(root_part, root_dest)
                os.replace(inst_new, self.installed_path(gid))
                self._discard_pending(gid)  # an older build that waited: this one's newer
                self._installed_local(rec, res, ident, source_kind, source_rec, staged_size, sha, now)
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
            unlink(inst_new)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid) is new_record:
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            return {"ok": False, "error": "io_error", "detail": str(e)}
        return {"ok": True, "id": gid, "game_id": gid, "status": "installed", "duplicate": False}

    def _installed_local(self, rec, res, ident, source_kind, source_rec, size, sha, now):
        """The record of a LAN-drop or studio install whose tree is now in
        place. Under the lock."""
        gid = rec["id"]
        self.apply_validation(rec, res)
        if ident.get("title") and rec.get("name_source") != "manifest":
            rec["name"] = ident["title"]
            rec["name_source"] = source_kind
        if ident.get("studio_project"):
            rec["studio_project"] = ident["studio_project"]
        if ident.get("parent_id"):
            rec["parent_id"] = ident["parent_id"]
        if ident.get("prompt"):
            rec["prompt"] = ident["prompt"]
        rec.update(
            state="installed", source=source_rec, size=size,
            sha256=sha, installed_at=now, error=None, unplayable=None,
        )
        self.write(rec)
        self.sup.events.write(f"{source_kind}_installed", id=gid, runtime=rec.get("runtime"),
                              adapter=rec.get("adapter"), title=rec.get("name"))
        self.changed(gid)

    def game_in_use(self, gid):
        """The supervisor's game is gid: launching, running, paused, or
        over but not yet ended (its jail may still have /app)."""
        g = getattr(self.sup, "game", None)
        return g is not None and getattr(g, "game_id", None) == gid

    def _discard_pending(self, gid):
        """A build that was waiting for its game to end, gone (a newer one,
        an uninstall). Under the lock."""
        self._pending_installs.pop(gid, None)
        unlink(self.pending_installed_path(gid))
        self.trash(self.pending_root(gid))

    def apply_pending_install(self, gid):
        """The game is over (the supervisor, as it ends it, with its jail
        gone), or about to launch: a build that waited for it goes in now,
        as _install_local_cart would have put it. Under the lock; renames
        only, the old tree deleted by the writer. Returns None, or
        {"applied": True, "launch": bool} (launch: a Reload that couldn't
        restart the game asked to play the new build once it's in)."""
        pending = self._pending_installs.get(gid)
        proot, pinst = self.pending_root(gid), self.pending_installed_path(gid)
        if pending is None and not os.path.lexists(proot) and not os.path.lexists(pinst):
            return None
        rec = self.games.get(gid)
        if rec is None or not os.path.isdir(proot) or not os.path.isfile(pinst):
            self._discard_pending(gid)
            return None
        self._pending_installs.pop(gid, None)
        try:
            old_backup = None
            if os.path.lexists(self.cart(gid)):
                old_backup = os.path.join(self.dir(gid), f".root-old-{time.time_ns()}")
                os.rename(self.cart(gid), old_backup)
            os.rename(proot, self.cart(gid))
            os.replace(pinst, self.installed_path(gid))
        except OSError as e:
            self.sup.events.write("pending_install_failed", id=gid, error=str(e))
            # The disk decides, as after a restart: reconcile_one puts back
            # the old tree or adopts the new one.
            self.reconcile_one(rec, [])
            self.write(rec)
            self.changed(gid)
            return None
        self.writer.dirty(self.dir(gid))
        if old_backup:
            self.trash(old_backup)
        if pending is not None:
            self._installed_local(rec, pending["res"], pending["ident"], pending["source_kind"],
                                  pending["source"], pending["size"], pending["sha256"], pending["installed_at"])
        else:
            # From before a restart: its installed.json says what it is.
            self.reconcile_one(rec, [])
            self.write(rec)
            self.changed(gid)
        self.sup.events.write("pending_install_applied", id=gid)
        return {"applied": True, "launch": bool(pending and pending.get("launch"))}

    def _keep_archive(self, gid, src, sha):
        """src (the cart a drop or a build installed) kept as cart.cmx, for
        the install of sha."""
        with self._archive_lock:
            tmp = f"{self.cart_archive(gid)}.tmp-{secrets.token_hex(4)}"
            try:
                shutil.copyfile(src, tmp)
                os.replace(tmp, self.cart_archive(gid))
            except BaseException:
                unlink(tmp)
                raise
            with open(self.cart_archive_for(gid), "w") as f:
                f.write(sha + "\n")

    def _drop_archive(self, gid):
        unlink(self.cart_archive_for(gid))
        if unlink(self.cart_archive(gid)):
            self.writer.dirty(self.dir(gid))

    def _fresh_archive(self, gid):
        """cart.cmx, if it is of the install that's there now; else None."""
        inst = self.installed_info(gid)
        arch = self.cart_archive(gid)
        if inst is None or not os.path.isfile(arch):
            return None
        try:
            with open(self.cart_archive_for(gid)) as f:
                made_for = f.read().strip()
        except OSError:
            return None
        return arch if made_for == inst["sha256"] else None

    def _ensure_game_cmx(self, gid):
        """A .cmx of the installed cart: the one kept, if it's of this
        install, or packed from the tree (and kept). Off the lock: packing
        reads the whole tree."""
        arch = self._fresh_archive(gid)
        if arch:
            return arch
        inst = self.installed_info(gid)
        root = self.cart(gid)
        if inst is None or not os.path.isdir(root):
            return None
        with self._archive_lock:
            arch = self.cart_archive(gid)
            tmp = f"{arch}.tmp-{secrets.token_hex(4)}"
            try:
                cart_pack.pack(root, tmp)
                os.replace(tmp, arch)
            except BaseException:
                unlink(tmp)
                raise
            with open(self.cart_archive_for(gid), "w") as f:
                f.write(inst["sha256"] + "\n")
        return arch

    # ── Studio & Catalog commands ──
    #
    # Whatever goes to the network (the catalog, an AI sign-in) or reads or
    # writes whole carts (packing, a workspace) runs on a thread of its own
    # when the supervisor gives a reply to send (ASYNC_LIBRARY_COMMANDS): on
    # its loop, under its lock, it would hold up Home, quit and every other
    # command, and stop the watchdog's pings. Those threads take the lock
    # only to read and change the library, never across the work.

    def _run_async(self, reply, name, work, error, **err_extra):
        """work() -> its reply, or (reply, after): after runs once the reply
        is sent. With no reply to send (the companion, tests), inline."""
        def run():
            out = work()
            return out if isinstance(out, tuple) else (out, None)

        if reply is None:
            res, after = run()
            if after is not None:
                after()
            return res

        def bg():
            after = None
            try:
                res, after = run()
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("command_crashed", cmd=name, error=repr(e), trace=traceback.format_exc())
                res = {"ok": False, "error": error, "detail": str(e), **err_extra}
            reply(res)
            if after is not None:
                after()

        threading.Thread(target=bg, daemon=True, name=f"couchmix-{name}").start()
        return None

    def cmd_studio_status(self, msg=None):
        st = self.studio.status()
        with self._lan_drop_lock:
            srv = self._lan_drop_server
            comp = srv.status() if srv is not None and srv.active else None
        return {
            "ok": True,
            **st,
            "companion_url": comp.get("url") if comp else "",
            "catalog_configured": self.catalog.is_configured(),
            "catalog_url": self.catalog.base_url,
        }

    def _studio_changed(self):
        self.sup.broadcast({"event": "studio", **self.cmd_studio_status()})

    def cmd_studio_link_key(self, msg, reply=None):
        provider, key = msg.get("provider"), msg.get("api_key")

        def work():
            res = self.studio.auth.set_api_key(provider, key)
            if res.get("ok"):
                self._studio_changed()
            return res

        return self._run_async(reply, "studio_link_key", work, "link_failed")

    def cmd_studio_link_start(self, msg, reply=None):
        provider = msg.get("provider")
        auth = self.studio.auth
        if getattr(auth, "on_login_update", "missing") is None:
            # A sign-in that runs on in the background (Google Antigravity:
            # the agy download, then Google) announces its progress and its
            # end as "studio" events, whose status carries it.
            auth.on_login_update = self._studio_changed
        return self._run_async(reply, "studio_link_start",
                               lambda: auth.start_cli_login(provider), "link_failed")

    def cmd_studio_link_complete(self, msg, reply=None):
        sid, code = msg.get("session_id"), msg.get("code") or ""

        def work():
            res = self.studio.auth.complete_cli_login(sid, code)
            if res.get("ok"):
                self._studio_changed()
            return res

        return self._run_async(reply, "studio_link_complete", work, "link_failed")

    def cmd_studio_set_active_provider(self, msg, reply=None):
        """The TV's "Use <account> for builds" (Google Antigravity's may
        start agy's download, so it's answered from a thread)."""
        provider = msg.get("provider")

        def work():
            res = self.studio.auth.set_active_provider(provider)
            if res.get("ok"):
                self._studio_changed()
            return res

        return self._run_async(reply, "studio_set_active_provider", work, "link_failed")

    def cmd_studio_link_cancel(self, msg, reply=None):
        """B on the TV's sign-in screen (the phone page's Cancel)."""
        sid = msg.get("session_id")

        def work():
            res = self.studio.auth.cancel_login(sid)
            if res.get("ok"):
                self._studio_changed()
            return res

        return self._run_async(reply, "studio_link_cancel", work, "link_failed")

    def cmd_studio_unlink(self, msg, reply=None):
        provider = msg.get("provider")

        def work():
            res = self.studio.auth.unlink(provider)
            if res.get("ok"):
                self._studio_changed()
            return res

        return self._run_async(reply, "studio_unlink", work, "unlink_failed")

    def cmd_studio_create(self, msg, reply=None):
        m = dict(msg or {})
        creator = m.get("creator_name") or self.active_profile_name()
        return self._run_async(reply, "studio_create", lambda: self.studio.create_game(
            m.get("prompt"),
            template=m.get("template") or "arena_3d",
            players=m.get("players") or 2,
            title=m.get("title"),
            creator_name=creator,
            provider=m.get("provider"),
            auto_launch=bool(m.get("auto_launch", True)),
        ), "create_failed")

    def _local_for_catalog(self, cid):
        """The library's game for a catalog id: an installed one first.
        Under the lock."""
        found = [r for r in self.games.values() if cid and r.get("catalog_id") == cid]
        found.sort(key=lambda r: r.get("state") != "installed")
        return found[0]["id"] if found else None

    def _wait_installed(self, gid, timeout=INSTALL_WAIT_S):
        """Off the lock: wait for gid's download, if it has one, to end.
        True if gid is installed then."""
        with self.sup.lock:
            rec = self.games.get(gid)
            if rec is None:
                return False
            if rec["state"] == "installed" or not (self.dl and self.dl.gid == gid):
                return rec["state"] == "installed"
            ev = threading.Event()
            self._install_waiters.setdefault(gid, []).append(ev)
        ev.wait(timeout)
        with self.sup.lock:
            rec = self.games.get(gid)
            return bool(rec and rec["state"] == "installed")

    def _download_ended(self, gid):
        """gid's download is over (installed, failed, cancelled, dropped):
        whatever waited for it goes on. Under the lock."""
        for ev in self._install_waiters.pop(gid, ()):
            ev.set()
        rec = self.games.get(gid)
        if gid in self._launch_after_install:
            self._launch_after_install.discard(gid)
            if rec is not None and rec["state"] == "installed" and not self.catalog_removed(gid):
                self._request_launch(gid)

    def _not_installed(self, gid):
        with self.sup.lock:
            rec = self.games.get(gid) if gid else None
            if rec is not None and self.dl and self.dl.gid == gid:
                return {"ok": False, "error": "downloading", "game_id": gid,
                        "detail": "The game is still downloading; try again once it's in."}
        return {"ok": False, "error": "not_installed", "detail": "Install the game before remixing it."}

    def cmd_studio_remix(self, msg, reply=None):
        """A remix of a library game ({game_id}), or of a Popular one
        ({catalog_id}): installed from the catalog first, if it isn't, and
        remixed once its download is in."""
        m = dict(msg or {})
        creator = m.get("creator_name") or self.active_profile_name()
        can_wait = reply is not None

        def work():
            gid = m.get("game_id")
            cid = m.get("catalog_id")
            if not gid and cid:
                with self.sup.lock:
                    gid = self._local_for_catalog(cid)
                    have = gid is not None and self.games[gid]["state"] in ("installed", "downloading")
                if not have:  # not in the library, or not installed: Download it
                    added = self._catalog_install(cid)
                    if not added.get("ok"):
                        return added
                    gid = added.get("game_id")
            if gid and can_wait:
                self._wait_installed(gid)
            with self.sup.lock:
                rec = self.games.get(gid) if gid else None
                if not rec or rec.get("state") != "installed":
                    rec = None
                elif self.catalog_removed(gid):
                    return {"ok": False, "error": "removed_by_catalog", "detail": REMOVED_BY_CATALOG}
                else:
                    parent = rec.get("catalog_id") or rec.get("parent_id")
            if rec is None:
                return self._not_installed(gid)
            cmx_path = self._ensure_game_cmx(gid)
            if not cmx_path:
                return {"ok": False, "error": "missing_cart", "detail": "Cartridge files are missing."}
            return self.studio.remix_game(
                cmx_path,
                m.get("prompt"),
                parent_id=parent,
                title=m.get("title"),
                creator_name=creator,
                players=m.get("players"),
                provider=m.get("provider"),
                auto_launch=bool(m.get("auto_launch", True)),
            )

        return self._run_async(reply, "studio_remix", work, "remix_failed")

    def cmd_studio_tweak(self, msg, reply=None):
        m = dict(msg or {})

        def work():
            pid = m.get("project_id")
            if not pid and m.get("game_id"):
                found = self.studio.find_project_by_game_id(m.get("game_id"))
                pid = found["project_id"] if found else None
            return self.studio.tweak_game(
                pid,
                m.get("prompt"),
                provider=m.get("provider"),
                auto_launch=bool(m.get("auto_launch", True)),
            )

        return self._run_async(reply, "studio_tweak", work, "tweak_failed")

    def cmd_studio_cancel(self, msg=None):
        return self.studio.cancel_job((msg or {}).get("job_id"))

    def cmd_studio_options(self, msg, reply=None):
        step = (msg or {}).get("step") or "genre"
        selections = (msg or {}).get("selections") or {}
        shuffle = int((msg or {}).get("shuffle") or 0)
        provider = (msg or {}).get("provider")
        req_id = (msg or {}).get("req_id")

        def _work():
            res = self.studio.get_create_options(
                step=step, selections=selections, shuffle=shuffle, provider=provider,
            )
            if req_id is not None:
                res["req_id"] = req_id
            return res

        if reply is None:
            return _work()

        def _bg():
            try:
                reply(_work())
            except Exception as e:  # noqa: BLE001
                reply({"ok": False, "error": "options_failed", "detail": str(e), "req_id": req_id})

        threading.Thread(target=_bg, daemon=True, name="couchmix-studio-opts").start()
        return None

    def cmd_studio_remix_options(self, msg, reply=None):
        """The remix wizard's cards, from the game's own scripts: for a game
        still downloading (a Popular game's Mix it up), once it's in."""
        m = msg or {}
        step = m.get("step") or "areas"
        selections = m.get("selections") or {}
        shuffle = int(m.get("shuffle") or 0)
        provider = m.get("provider")
        req_id = m.get("req_id")
        can_wait = reply is not None

        def _work():
            gid = m.get("game_id")
            with self.sup.lock:
                if not gid and m.get("catalog_id"):
                    gid = self._local_for_catalog(m["catalog_id"])
                known = bool(gid and gid in self.games)
            if known and can_wait:
                self._wait_installed(gid)
            game_title = m.get("game_name") or ""
            source_path = None
            with self.sup.lock:
                rec = self.games.get(gid) if gid else None
                if rec is not None:
                    if self.catalog_removed(gid):
                        out = {"ok": False, "error": "removed_by_catalog", "detail": REMOVED_BY_CATALOG}
                        if req_id is not None:
                            out["req_id"] = req_id
                        return out
                    game_title = game_title or rec.get("name") or ""
                    installed = rec.get("state") == "installed"
            if rec is not None and installed:
                source_path = self._fresh_archive(gid)
                if source_path is None and os.path.isdir(self.cart(gid)):
                    source_path = self.cart(gid)
            res = self.studio.get_remix_options(
                source_path, step=step, selections=selections, shuffle=shuffle,
                provider=provider, game_title=game_title,
            )
            if req_id is not None:
                res["req_id"] = req_id
            return res

        return self._run_async(reply, "studio_remix_options", _work, "remix_options_failed", req_id=req_id)

    # ── the catalog ──
    def cmd_catalog_config(self, msg=None):
        url, source = self.catalog_url_setting()
        client = self.catalog
        return {"ok": True, "catalog_url": url, "source": source, "saved_url": self._catalog_saved_url,
                "configured": client.is_configured(),
                "secure": bool(getattr(client, "is_secure", lambda: client.is_configured())())}

    def cmd_set_catalog_url(self, msg):
        """The catalog this console uses, kept in catalog.json (empty: none).
        --catalog-url or COUCHMIX_CATALOG_URL, when given, still win."""
        url = str((msg or {}).get("url") or "").strip().rstrip("/")
        if url and (url_origin(url) is None or len(url) > 2048 or not url.isprintable()
                    or any(c.isspace() for c in url)):
            return {"ok": False, "error": "bad_url", "detail": "The catalog's address must be an http:// or https:// URL."}
        if url != self._catalog_saved_url:
            self._catalog_saved_url = url
            with self._studio_lock:
                self._catalog = None
            self.write_catalog_state()
            self.sup.events.write("catalog_url_set", url=url)
            self._poke_takedowns(force=True)
        self._studio_changed()  # its catalog_configured and catalog_url
        return self.cmd_catalog_config()

    def load_catalog_state(self):
        try:
            with open(self.catalog_state_path, "rb") as f:
                data = json.loads(f.read())
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError) as e:
            self.sup.events.write("catalog_state_unreadable", error=str(e))
            return
        if not isinstance(data, dict):
            return
        url = data.get("catalog_url")
        if isinstance(url, str) and (not url or url_origin(url)):
            self._catalog_saved_url = url.strip().rstrip("/")
        ids = data.get("takedowns")
        if isinstance(ids, list):
            self._takedowns = {x for x in ids if isinstance(x, str)}
        at = data.get("takedowns_at")
        self._takedowns_at = float(at) if type(at) in (int, float) else 0.0
        turl = data.get("takedowns_url")
        self._takedowns_url = turl if isinstance(turl, str) else ""

    def write_catalog_state(self):
        data = {"version": 1, "catalog_url": self._catalog_saved_url,
                "takedowns": sorted(self._takedowns), "takedowns_at": self._takedowns_at,
                "takedowns_url": self._takedowns_url}
        self.writer.write(self.catalog_state_path, (json.dumps(data, indent=1) + "\n").encode())

    def _takedown_ids(self):
        """The catalog ids the configured catalog took down, as last
        fetched from it (a list from another catalog doesn't count)."""
        url, _ = self.catalog_url_setting()
        return self._takedowns if url and self._takedowns_url == url.rstrip("/") else frozenset()

    def catalog_removed(self, gid):
        """gid came from the catalog, which has taken it down since: it
        stays in the library (and its saves with it), but isn't launched
        or remixed again. A game made here and published keeps playing."""
        rec = self.games.get(gid)
        if not rec or not rec.get("catalog_id"):
            return False
        if ((rec.get("source") or {}).get("kind") or "url") in NON_URL_SOURCE_KINDS:
            return False
        return rec["catalog_id"] in self._takedown_ids()

    def start_catalog_sync(self):
        """The supervisor, once it's serving: the takedown list fetched every
        TAKEDOWNS_EVERY_S (it was kept in catalog.json, so a restart doesn't
        fetch it again early)."""
        if self._catalog_sync is not None:
            return

        def loop():
            while not self._catalog_stop.wait(min(600.0, TAKEDOWNS_EVERY_S)):
                if self.closing:
                    return
                self._poke_takedowns(force=False)

        self._catalog_sync = threading.Thread(target=loop, daemon=True, name="couchmix-takedowns")
        self._catalog_sync.start()
        self._poke_takedowns(force=False)

    def _poke_takedowns(self, force=False):
        """Fetch the takedown list on a thread of its own if it's due (or,
        forced, if the last try was over TAKEDOWNS_MIN_S ago)."""
        now = time.monotonic()
        if self._takedowns_tried and now - self._takedowns_tried < TAKEDOWNS_MIN_S:
            return False
        url, _ = self.catalog_url_setting()
        if not url:
            return False
        if not force and self._takedowns_url == url.rstrip("/") and 0 <= time.time() - self._takedowns_at < TAKEDOWNS_EVERY_S:
            return False
        self._takedowns_tried = now
        threading.Thread(target=self.refresh_takedowns, daemon=True, name="couchmix-takedowns-fetch").start()
        return True

    def refresh_takedowns(self):
        """Off the lock: the catalog's takedown list, now. A catalog that
        can't say (offline, a bad reply) leaves the list as it was. True if
        any game in the library changed."""
        with self._takedowns_lock:
            client = self.catalog
            if not client.is_configured():
                return False
            fetch_ids = getattr(client, "fetch_takedowns", None)
            ids = fetch_ids() if callable(fetch_ids) else client.takedowns()
            if not isinstance(ids, list):
                return False
            with self.sup.lock:
                old = self._takedown_ids()
                new = {x for x in ids if isinstance(x, str)}
                self._takedowns, self._takedowns_url = new, client.base_url
                self._takedowns_at = time.time()
                self.write_catalog_state()
                touched = [g for g, r in self.games.items() if r.get("catalog_id") in (old ^ new)]
                if old != new:
                    self.sup.events.write("takedowns", count=len(new), changed=touched)
                for g in touched:
                    self.changed(g)
                return bool(touched)

    def cmd_catalog_list(self, msg=None, reply=None):
        m = dict(msg or {})
        if not self.catalog.is_configured():
            return {"ok": True, "configured": False, "games": [], "total": 0}

        def work():
            res = self.catalog.list_games(
                sort=m.get("sort") or "popular",
                query=m.get("query") or "",
                limit=int(m.get("limit") or 24),
                offset=int(m.get("offset") or 0),
            )
            # A Popular refresh is when the takedown list is looked at again.
            self._poke_takedowns(force=True)
            with self.sup.lock:
                hidden = self._takedown_ids()
            if hidden and isinstance(res.get("games"), list):
                res["games"] = [g for g in res["games"] if not (isinstance(g, dict) and g.get("id") in hidden)]
            res.setdefault("configured", True)
            return res

        return self._run_async(reply, "catalog_list", work, "catalog_failed")

    def _catalog_install(self, cid, *, launch=False):
        """A catalog game into the library (its download started), off the
        lock: -> {ok, game_id (the library's id), catalog_id, ...}."""
        with self.sup.lock:
            if cid in self._takedown_ids():
                return {"ok": False, "error": "removed_by_catalog", "detail": REMOVED_BY_CATALOG}
            gid = self._local_for_catalog(cid)
            if gid is not None and self.games[gid]["state"] in ("installed", "downloading"):
                return {"ok": True, "id": gid, "game_id": gid, "catalog_id": cid, "duplicate": True,
                        "state": self.games[gid]["state"]}
        info = self.catalog.get_game(cid)
        if not info.get("ok") or not isinstance(info.get("game"), dict):
            return info if not info.get("ok") else {"ok": False, "error": "not_found"}
        g = info["game"]
        cmx_url = g.get("cmx_url")
        if not cmx_url:
            return {"ok": False, "error": "missing_url"}
        cat_id = str(g.get("id") or cid)
        with self.sup.lock:
            added = self.cmd_add({"url": cmx_url})
            gid = added.get("id")
            if gid and gid in self.games:
                rec = self.games[gid]
                # Before its worker starts (it waits for the writer, and the
                # lock): it's a catalog game, from the catalog's own address.
                rec["catalog_id"] = cat_id
                # What the catalog says the cart is: the worker refuses any
                # other file at its address (spawn passes it on).
                pin = _catalog_pin(g)
                if pin is not None:
                    rec["catalog_pin"] = pin
                else:
                    rec.pop("catalog_pin", None)
                if g.get("parent_id"):
                    rec["parent_id"] = g["parent_id"]
                if g.get("title") and rec.get("name_source") != "manifest":
                    rec["name"] = urls.display_text(str(g["title"]), 100)
                self.write(rec)
                if added.get("duplicate") and rec["state"] not in ("installed", "downloading"):
                    # In the library, but not installed (uninstalled, or
                    # a download that failed): Download it again.
                    started = self.start_download(gid)
                    added = {**added, "started": started.get("ok", False), "state": rec["state"]}
                    if not started.get("ok"):
                        added["not_started"] = started.get("error")
                self.changed(gid)
            return {**added, "game_id": gid, "catalog_id": cat_id}

    def cmd_catalog_install(self, msg, reply=None):
        """-> {ok, game_id: the library's id, ...} once its download has
        started. launch: the game is played once it's installed (now, if it
        was already), as a studio build's auto-launch is."""
        cid = msg.get("catalog_id")
        if not cid:
            return {"ok": False, "error": "missing_catalog_id"}
        launch = bool(msg.get("launch"))

        def work():
            res = self._catalog_install(str(cid), launch=launch)
            gid = res.get("game_id")
            if not (launch and res.get("ok") and gid):
                return res
            with self.sup.lock:
                rec = self.games.get(gid)
                if rec is not None and rec["state"] == "installed":
                    return res, lambda: self._request_launch(gid)
                if self.dl and self.dl.gid == gid:
                    self._launch_after_install.add(gid)
            return res

        return self._run_async(reply, "catalog_install", work, "install_failed")

    def cmd_catalog_publish(self, msg, reply=None):
        m = dict(msg or {})
        creator = m.get("creator_name") or self.active_profile_name()

        def work():
            gid = m.get("game_id")
            with self.sup.lock:
                rec = self.games.get(gid) if gid else None
                if not rec or rec.get("state") != "installed":
                    return {"ok": False, "error": "not_installed", "detail": "Only installed games can be published."}
                if not self.catalog.is_configured():
                    return {"ok": False, "error": "catalog_unconfigured",
                            "detail": "No catalog server is configured on this console."}
                hidden = self._takedown_ids()
                if rec.get("catalog_id") in hidden or rec.get("parent_id") in hidden:
                    return {"ok": False, "error": "removed_by_catalog", "detail": REMOVED_BY_CATALOG}
                fields = dict(
                    title=m.get("title") or rec.get("name"),
                    description=m.get("description") or rec.get("description") or "",
                    creator_name=creator,
                    players=rec.get("players") or 1,
                    parent_id=rec.get("parent_id"),
                    prompt_summary=m.get("prompt_summary") or rec.get("prompt") or "",
                )
                cover = rec.get("cover")
                cover_path = (os.path.join(self.cart(gid), *cover.split("/"))
                              if isinstance(cover, str) and self.tree_file(gid, cover) else None)
            cmx_path = self._ensure_game_cmx(gid)
            if not cmx_path:
                return {"ok": False, "error": "missing_cart", "detail": "Cartridge archive is missing."}
            res = self.catalog.publish_game(cmx_path, cover_path=cover_path, **fields)
            if not res.get("ok") and res.get("error") in ("parent_removed", "removed"):
                # The catalog took this game (or the game it remixes) down.
                return {**res, "error": "removed_by_catalog", "catalog_error": res.get("error"),
                        "detail": REMOVED_BY_CATALOG}
            if res.get("ok") and isinstance(res.get("game"), dict):
                with self.sup.lock:
                    rec = self.games.get(gid)
                    if rec is not None:
                        rec["catalog_id"] = res["game"]["id"]
                        self.write(rec)
                        self.changed(gid)
            return res

        return self._run_async(reply, "catalog_publish", work, "publish_failed")

    def cmd_catalog_report(self, msg, reply=None):
        cid = msg.get("catalog_id")
        if not cid:
            return {"ok": False, "error": "missing_catalog_id"}
        reason, detail = msg.get("reason") or "inappropriate", msg.get("detail") or ""
        return self._run_async(reply, "catalog_report",
                               lambda: self.catalog.report_game(cid, reason, detail), "report_failed")

    # ── parking the studio while a game runs ──
    def park_studio_for_gameplay(self):
        """A game is launching: on a low-RAM board the studio's T3 server
        and its agents stop until it's over (StudioService decides). Asked
        of the park thread, so the launch never waits for it."""
        self._set_park(True)
        return True

    def resume_studio_after_gameplay(self):
        """The game is over, however it ended."""
        self._set_park(False)
        return True

    def _set_park(self, want):
        with self._park_cond:
            if self._park_want == want:
                return
            self._park_want = want
            self._park_cond.notify_all()
        self._start_park_thread()

    def _start_park_thread(self):
        with self._park_cond:
            if self._park_thread is None:
                self._park_thread = threading.Thread(target=self._park_loop, daemon=True,
                                                     name="couchmix-studio-park")
                self._park_thread.start()

    def _park_loop(self):
        while True:
            with self._park_cond:
                while self._park_want == self._park_have and not self.closing:
                    self._park_cond.wait()
                if self.closing:
                    return
                want = self._park_want
            with self._studio_lock:
                st = self._studio
            try:
                if st is not None:
                    self._tell_studio(st, want)
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("studio_park_failed", park=want, error=repr(e),
                                      trace=traceback.format_exc())
            with self._park_cond:
                self._park_have = want
                self._park_cond.notify_all()

    @staticmethod
    def _tell_studio(st, park):
        if park:
            should = getattr(st, "should_park_for_gameplay", None)
            if callable(should) and not should():
                return
            fn = getattr(st, "park", None) if callable(should) else None
            (fn if callable(fn) else st.park_for_gameplay)()
        else:
            fn = getattr(st, "resume", None)
            (fn if callable(fn) else st.resume_after_gameplay)()

    def wait_studio_parked(self, timeout=10.0):
        """Until the studio has been told what the games ask (tests)."""
        deadline = time.monotonic() + timeout
        with self._park_cond:
            while self._park_want != self._park_have:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._park_cond.wait(left)
        return True

    def record_play_session(self, gid, duration_s, players_connected=1):
        rec = self.games.get(gid) if gid else None
        cid = rec.get("catalog_id") if rec else None
        if not cid or duration_s < 5.0 or cid in self._takedown_ids() or not self.catalog.is_configured():
            return
        client = self.catalog
        threading.Thread(
            target=lambda: client.send_session(cid, duration_s, players_connected=players_connected),
            daemon=True,
        ).start()

    def cmd_lan_drop_start(self, msg, reply=None):
        bind_host = getattr(self.sup.args, "lan_drop_bind_host", None) or "0.0.0.0"
        # The LAN QR is for one-time AI account setup (Settings, ai_auth) and
        # for sending a .cmx (drop): nothing else. Creating, remixing,
        # tweaking, publishing and launching are the TV's, with a controller.
        mode = "ai_auth" if msg.get("mode") == "ai_auth" else "drop"
        ctx = {
            "game_id": msg.get("game_id") or "",
            "game_name": msg.get("game_name") or "",
            "project_id": msg.get("project_id") or "",
        }
        self.stop_lan_drop()
        staging_dir = os.path.join(self.caches_root, "lan-drop-staging", secrets.token_hex(6))
        srv = lan_drop.LanDropServer(
            staging_dir=staging_dir, bind_host=bind_host,
            on_drop=self._on_lan_drop_file, on_change=self._on_lan_drop_change,
            companion_handler=self._on_companion_api if mode == "ai_auth" else None,
            mode=mode, context=ctx,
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
            # A sign-in the phone page started and never finished: its CLI
            # goes with the page.
            studio = getattr(self, "_studio", None)
            cancel = getattr(getattr(studio, "auth", None), "cancel_cli_logins", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception as e:  # noqa: BLE001
                    self.sup.events.write("cli_login_cancel_failed", error=str(e))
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
        self._catalog_stop.set()
        with self._park_cond:
            self._park_cond.notify_all()
        with self.sup.lock:
            for gid in list(self._install_waiters):
                for ev in self._install_waiters.pop(gid, ()):
                    ev.set()
        self.stop_lan_drop()
        with self._studio_lock:
            st = self._studio
        if st is not None:
            st.close()

    shutdown = close

    # ── downloads ──
    def start_download(self, gid):
        rec = self.games[gid]
        sup_game = getattr(self.sup, "game", None)
        if self.sup.running_game_id() == gid or (sup_game is not None and getattr(sup_game, "game_id", None) == gid):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") in NON_URL_SOURCE_KINDS:
            return {"ok": False, "error": "local_only", "detail": "This game was installed locally on the console."}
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

    def spawn(self, dl):
        """On the writer's thread, everything queued before the download
        now durable."""
        with self.sup.lock:
            if self.dl is not dl or self.closing:
                return  # cancelled, uninstalled or removed meanwhile, or shutting down
            gid = dl.gid
            a = self.sup.args
            cmd = [a.fetch_python, FETCH, "--url", self.games[gid]["normalized_url"], "--id", gid,
                   "--library", self.root, "--downloads", self.downloads,
                   "--stall", str(a.download_stall), "--reserve", str(a.download_reserve),
                   "--caps", json.dumps(self.sup.caps, sort_keys=True)]
            cmd += ["--front-flag", self.front_flag()]
            if getattr(a, "allow_private", False):
                cmd.append("--allow-private")
            pin = self.games[gid].get("catalog_pin")
            if isinstance(pin, dict) and self.games[gid].get("catalog_id"):
                if pin.get("sha256"):
                    cmd += ["--expect-sha256", pin["sha256"]]
                if pin.get("size") is not None:
                    cmd += ["--expect-size", str(pin["size"])]
            origin = self.catalog_origin_for(self.games[gid])
            if origin:
                # A self-hosted catalog on the LAN or this machine: its own
                # address (host and port) is allowed, nothing else private.
                cmd += ["--allow-private-origin", origin]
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
            # Never log job/tokens: cmd contains only --job-stdin, never secrets or signed URLs.
            self.sup.events.write("download_start", id=gid, pid=dl.proc.pid, unit=unit, cmd=cmd)
            threading.Thread(target=self.read_worker, args=(dl,), daemon=True).start()

    def catalog_origin_for(self, rec):
        """scheme://host:port of the configured catalog, if rec is a catalog
        game served from there; else None."""
        if not rec.get("catalog_id"):
            return None
        base, _ = self.catalog_url_setting()
        mine = url_origin(base)
        if mine is None or url_origin(rec.get("normalized_url")) != mine:
            return None
        scheme, host, port = mine
        return f"{scheme}://{'[' + host + ']' if ':' in host else host}:{port}"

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
        self._download_ended(gid)

    def event(self, dl, state, error=None, progress=False):
        """progress: the same state as the last event, further on."""
        dl.last_event = time.monotonic()
        msg = {"event": "download", "id": dl.gid, "state": state, "got": dl.got, "total": dl.total,
               "rate": dl.rate, "checked": dl.checked, "to_check": dl.to_check, "error": error}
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
        if state in ("installed", "bridged_ready", "failed", "interrupted", "cancelled"):
            dl.final = msg
            return
        changed = state != dl.state
        dl.state = state
        if changed or time.monotonic() - dl.last_event >= PROGRESS_EVERY:
            self.event(dl, state, progress=not changed)

    def on_exit(self, dl, rc):
        try:
            self._on_exit(dl, rc)
        finally:
            if not dl.dropped:  # drop_download said so already
                self._download_ended(dl.gid)

    def _on_exit(self, dl, rc):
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
                              took=time.monotonic() - dl.started)
        # A worker killed while it unpacked, or between its rename and its
        # installed.json, leaves half a tree: it goes.
        self.clear_half_install(dl.gid)
        inst = self.installed_info(dl.gid)
        if state == "installed" and inst is not None:
            if self._fresh_archive(dl.gid) is None:
                self._drop_archive(dl.gid)  # of an install before this one
            self.apply_validation(rec, msg.get("validation") or {})
            rec.update(state="installed", size=msg.get("size"), sha256=msg.get("sha256"),
                       etag=msg.get("etag"), last_modified=msg.get("last_modified"),
                       final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                       insecure=bool(msg.get("insecure")), installed_at=time.time(), error=None,
                       unplayable=None, partial=None)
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
        if tasks_peak:  # the most tasks it has had at once, for TasksMax (milestone 011)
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
        # The .cmx kept for Publish and Remix (a whole cart's worth), and a
        # build that waited for the game to end, go with the tree.
        self._drop_archive(gid)
        self._discard_pending(gid)
        self.drop_cache(gid)
        return had

    def clear_half_install(self, gid):
        """A root.part / root.part-*, payload.part-*, installed.json.new, stale .root-old-*,
        or a root without its installed.json: a worker that died part way. Restores .root-old-*
        or payload.old-* if an interrupted swap moved live data aside before renaming the new one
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
        # Clean orphaned atomic payload swap staging dirs (payload.part-*, payload.old-*) inside root/
        cart_dir = self.cart(gid)
        if os.path.isdir(cart_dir) and not os.path.islink(cart_dir):
            payload_dir = os.path.join(cart_dir, "payload")
            payload_olds = []
            payload_parts = []
            try:
                for pname in sorted(os.listdir(cart_dir)):
                    if pname.startswith("payload.old-"):
                        payload_olds.append(os.path.join(cart_dir, pname))
                    elif pname.startswith("payload.part-"):
                        payload_parts.append(os.path.join(cart_dir, pname))
            except OSError:
                pass
            if payload_olds and not os.path.lexists(payload_dir):
                try:
                    os.rename(payload_olds[-1], payload_dir)
                    payload_olds.pop()
                    self.writer.dirty(cart_dir)
                    cleared = True
                except OSError:
                    pass
            for pp in payload_parts + payload_olds:
                shutil.rmtree(pp, ignore_errors=True)
                self.writer.dirty(cart_dir)
                cleared = True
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
        has no tree (or dev cart is gone) goes, and a wasm cart from before
        milestone 021 is deleted. Carts installed or refused for their
        format or runtime are judged by today's rule, and a cart refused by
        a rule since dropped or a cap since raised can be downloaded again
        (validate.refusal_lifted). Records from before profiles are moved
        over (migrate), and a deleted profile's saves go."""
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
                if f.startswith(("game.json.tmp", "installed.json.tmp", "cart.wasc.tmp", "cart.cmx.tmp")):
                    unlink(os.path.join(path, f))
                    notes.append(("temp_removed", f"{name}/{f}"))
                elif f == "root.part" or f.startswith("root.part-"):
                    shutil.rmtree(os.path.join(path, f), ignore_errors=True)
                    self.writer.dirty(path)
                    notes.append(("half_install_removed", f"{name}/{f}"))
                elif f == "cart.wasc":
                    # A wasm cart, which this console no longer plays: its
                    # record becomes not installed (reconcile_one), and
                    # Download judges what its URL serves today.
                    unlink(os.path.join(path, f))
                    self.writer.dirty(path)
                    notes.append(("wasm_cart_removed", name))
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
            migrated = self.migrate(rec)
            if migrated:
                notes.append(("history_moved", name))
            # A field added since the record was written gets its default,
            # so nothing later trips over a key an older record lacks.
            rec = {**self.new_record(rec.get("url") or url, url, name), **rec}
            self.games[name] = rec
            before = json.dumps(rec, sort_keys=True)
            # A build that waited for its game to end, and the supervisor
            # went first: no game runs now, so it goes in.
            if self.apply_pending_install(name):
                notes.append(("pending_install_applied", name))
            self.reconcile_one(rec, notes)
            if migrated or json.dumps(rec, sort_keys=True) != before:
                self.write(rec)
        for f in sorted(os.listdir(self.downloads)):
            gid = f.split(".", 1)[0]
            if gid not in self.games or ".tmp" in f:
                unlink(os.path.join(self.downloads, f))
                notes.append(("download_removed", f))
            elif self.games[gid]["state"] == "installed" and f in (gid + ".json", gid + ".part"):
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
                    return
                self.remove_tree(gid)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None)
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
            inst_src = inst.get("source") if isinstance(inst.get("source"), dict) else None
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
            self.apply_validation(rec, res)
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
            rec.update(state="installed", size=inst["size"], sha256=inst["sha256"],
                       etag=inst.get("etag", rec.get("etag")),
                       last_modified=inst.get("last_modified", rec.get("last_modified")),
                       final_url=inst.get("final_url") or rec.get("final_url"),
                       redirects=redirects,
                       insecure=insecure,
                       installed_at=installed_at if type(installed_at) in (int, float) else time.time(),
                       error=None, unplayable=None, partial=None)
            # The worker deletes its download once installed.json is down;
            # killed in between, it's here still.
            if unlink(self.part(gid)) | unlink(self.sidecar(gid)):
                self.writer.dirty(self.downloads)
            notes.append(("cart_adopted", gid))
            return
        if rec["state"] == "unplayable" and u.get("source") == "validation" and u.get("reason") in RUNTIME_REASONS:
            # Refused for its format or runtime: judged again by today's,
            # so a console that gains a runtime takes its carts.
            refusal = validate.runtime_refusal((rec.get("validation") or {}).get("manifest"))
            if refusal is None:
                rec.update(state="not_installed", error=None, unplayable=None, partial=None)
                notes.append(("runtime_now_playable", gid))
            elif (u["reason"], u.get("detail")) != refusal:
                self.set_unplayable(rec, *refusal, "validation")
                if isinstance(rec.get("error"), dict):
                    rec["error"] = {**rec["error"], "reason": refusal[0], "detail": refusal[1]}
            return
        if (rec["state"] == "unplayable" and u.get("source") == "validation"
                and validate.refusal_lifted(u.get("reason"), u.get("detail"), self.sup.caps)):
            # Refused by a rule that's gone (a wasm cart's) or a cap that's
            # higher now, and not by today's: Download judges it again, in
            # full.
            rec.update(state="not_installed", error=None, unplayable=None, partial=None)
            notes.append(("refusal_lifted", f"{gid}: {u.get('reason')}"))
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
                                        "no_present", "missing_library")
CART_CHANGED = "the installed cartridge changed on disk; download it again"
