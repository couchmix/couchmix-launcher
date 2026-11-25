"""The library as the supervisor keeps it: records on disk, the one download
at a time, and putting things right after a crash.

Layout (docs/MILESTONE_003.md and MILESTONE_021.md), all under one
filesystem:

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

network is the committed player answer: "allow", "deny", or None. Its
network_grant_hash must match the canonical network_policy_hash before a
launch may connect. A changed endpoint set asks again; pending answers
stay outside records until a successful file-and-directory sync receipt.
The old domains field stays empty for record compatibility.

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

import base64
import collections
import hashlib
import http.client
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
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from library import (
    curation,
    fetch,
    gog,
    homebrew_hub,
    identify,
    itch,
    lan_drop,
    moonlight,
    portmaster,
    retroachievements,
    streaming,
    tic80_surf,
    urls,
    validate,
)
from runner import manifest as mf
from runner import network_policy

GAME_STATES = ("downloading", "installed", "needs_data", "failed", "not_installed", "unplayable")
CATALOG_KINDS = ("portmaster", "homebrew_hub", "tic80_surf")
NON_URL_SOURCE_KINDS = frozenset((
    "itch", "homebrew_hub", "tic80_surf", "portmaster", "lan_drop",
    "gog", "chiaki", "cloud",
))
_SAFE_CACHE_KEY_RE = re.compile(r"[^A-Za-z0-9._-]+")
FETCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fetch.py")
PROGRESS_EVERY = 0.25  # at most ~4 download events a second
KILL_GRACE = 3.0
PROFILE_MAX = 8
PROFILE_AVATARS = 32  # stable catalogue indices shared with the launcher
PROFILE_NAME_MAX = 16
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


def fsync_dir_strict(path):
    """Permission receipts must report a missing/unwritable directory too."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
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

    def write_receipt(self, path, data, callback):
        """A non-coalesced write; callback(error) follows file + directory sync.

        Unlike after(), this receipt does not turn a failed write into a
        success merely because the queue advanced. It is a barrier to both
        earlier and later coalescing, and never waits on the caller's thread.
        """
        with self.cond:
            self.writes.clear()
            self.queue.append(["receipt", path, (data, callback)])
            self.cond.notify()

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
            elif op[0] == "receipt":
                data, callback = op[2]
                error = None
                try:
                    self.replace_durable(op[1], data)
                except Exception as e:  # a failed fsync must fail this receipt
                    error = e
                    self.guard(op[1], self.on_error, op[1], e)
                self.guard(op[1], callback, error)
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

    def replace_durable(self, path, data):
        tmp = f"{path}.tmp-{os.getpid()}"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            directory = os.path.dirname(path)
            fsync_dir_strict(directory)
            # A newly added game's directory entry must be durable too.
            fsync_dir_strict(os.path.dirname(directory))
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass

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


class Library:
    def __init__(self, sup):
        self.sup = sup
        a = sup.args
        self.root = a.library
        self.downloads = a.downloads
        self.saves_root = a.saves
        self.caches_root = getattr(a, "caches", None) or os.path.join(
            os.path.dirname(os.path.abspath(a.saves)), "caches")
        self.profiles_path = getattr(a, "profiles", None) or os.path.join(
            os.path.dirname(os.path.abspath(a.saves)), "profiles.json")
        self.accounts_root = getattr(a, "accounts", None) or itch.default_accounts_dir()
        self.itch_covers_dir = os.path.join(self.caches_root, "itch-covers")
        self.itch_allow_web = bool(getattr(a, "itch_allow_web", False))
        self.itch_curation = self._load_curation(
            getattr(a, "itch_curation_index", None),
            getattr(a, "itch_curation_pubkey", None),
        )
        self.published_index = None
        if (getattr(a, "itch_curation_index", None) == curation.BUNDLED_INDEX
                and getattr(a, "itch_curation_pubkey", None) == curation.PUBLIC_KEY):
            self.published_index = curation.PublishedIndex(self.caches_root, curation.PUBLIC_KEY)
            cached = self.published_index.cached()
            if cached is not None:
                self.itch_curation = cached
        allow_private = bool(getattr(a, "allow_private", False))
        self.itch_accounts = itch.AccountStore(self.accounts_root)
        self.itch_client = itch.ItchClient(
            client_id=getattr(a, "itch_client_id", None),
            allow_private=allow_private,
            cache_path=os.path.join(self.caches_root, "itch-meta.json"),
        )
        self.itch_auth = itch.AuthManager(
            self.itch_client,
            self.itch_accounts,
            on_event=self._on_itch_auth_event,
        )
        self.catalog_covers_dir = os.path.join(self.caches_root, "catalog-covers")
        self.homebrew_hub_client = homebrew_hub.HomebrewHubClient(
            allow_private=allow_private,
            cache_path=os.path.join(self.caches_root, "homebrew-hub-meta.json"),
        )
        self.tic80_surf_client = tic80_surf.Tic80SurfClient(
            allow_private=allow_private,
            cache_path=os.path.join(self.caches_root, "tic80-surf-meta.json"),
        )
        self.portmaster_client = portmaster.PortMasterClient(
            allow_private=allow_private,
            cache_path=os.path.join(self.caches_root, "portmaster-meta.json"),
        )
        self._catalog_clients = {
            "homebrew_hub": self.homebrew_hub_client,
            "tic80_surf": self.tic80_surf_client,
            "portmaster": self.portmaster_client,
        }
        self.ra_accounts = retroachievements.RetroAchievementsAccountStore(self.accounts_root)
        self.ra_client = retroachievements.RetroAchievementsClient(
            base_url=None,
            cache_dir=os.path.join(self.caches_root, "ra"),
            account_store=self.ra_accounts,
            allow_private=True if allow_private else None,
        )
        self.gog_accounts = gog.GogAccountStore(self.accounts_root)
        self.gog_client = gog.GogClient(
            auth_base=None,
            api_base=None,
            cache_dir=os.path.join(self.caches_root, "gog"),
            account_store=self.gog_accounts,
            allow_private=True if allow_private else None,
        )
        self.chiaki = streaming.ChiakiManager(
            accounts_root=self.accounts_root,
        )
        self.cloud = streaming.CloudGamingManager(
            accounts_root=self.accounts_root,
            cache_dir=os.path.join(self.caches_root, "streaming"),
            allow_private=allow_private,
        )
        self._lan_drop_server = None
        self._lan_drop_lock = threading.Lock()

        self.moonlight_covers_dir = os.path.join(self.caches_root, "moonlight-covers")
        self.moonlight_store = moonlight.HostStore(self.accounts_root)
        allow_loopback = bool(getattr(a, "allow_private", False))
        self.moonlight_client = moonlight.SunshineClient(
            self.moonlight_store,
            allow_loopback=allow_loopback,
        )
        self.moonlight_pair = moonlight.MoonlightPairManager(
            self.moonlight_client,
            self.moonlight_store,
            on_event=self._on_moonlight_pair_event,
            allow_loopback=allow_loopback,
        )
        self._pending_jobs = {}  # gid -> stdin job payload (kept in RAM only, never in game.json)
        self._bridge_jobs = {}  # pm_gid -> {"prev_state", "product_id", "recipe"} for managed GOG bridges
        self.profiles = []  # [{"id", "name", "avatar", "created"}], in the order they were made
        self.active = a.profile
        self.games = {}
        self.network_pending = {}  # gid -> uncommitted choice; never in records
        self.network_revisions = {}  # policy/choice sequence, checked at receipt
        self.dl = None
        self.seq = 0
        self.writer = Writer(self.write_failed)
        self.closing = False  # shutting down: start no more workers
        self.game_front = False  # a game is launching or in front: verifying goes slow (set_front)
        unlink(self.front_flag())  # a supervisor before us may have left it
        self.load_profiles()

    def _load_curation(self, index_path, pubkey_b64):
        if not index_path or not pubkey_b64:
            return {}
        try:
            pk = base64.b64decode(pubkey_b64, validate=True)
            with open(index_path, "rb") as f:
                raw = f.read(curation.INDEX_MAX_BYTES + 1)
            return curation.verify_and_parse_index(raw, [pk])
        except (OSError, ValueError, curation.CurationError) as e:
            self.sup.events.write("curation_rejected", path=index_path, error=str(e))
            return {}

    def _apply_curation(self, summary):
        if not self.itch_curation or not isinstance(summary, dict):
            return summary
        igid = summary.get("itch_id")
        entry = self.itch_curation.get(int(igid)) if igid else None
        return curation.apply_curation(summary, entry) if entry else summary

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
        if rec["id"] in self.network_pending:
            # A stale committed-grant snapshot queued behind the receipt
            # would overwrite it. The completion queues the latest record.
            return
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
        stem = "" if (fetch.is_canonical_uri(url) or urls.is_moonlight_url(url)) else urls.file_stem(url)
        return {"id": gid, "url": entered, "normalized_url": url, "state": "not_installed",
                "added": time.time(), "name": stem or "Untitled game",
                "name_source": "url" if stem else "default", "version": None, "players": None,
                "domains": [], "endpoints": [], "notes": [], "runtime": None, "adapter": None,
                "runtime_label": None, "online_only": False, "no_local_saves": False,
                "stream_preset": None,
                "creator": None, "description": None, "cover": None, "cover_file": None,
                "source": {"kind": "url"}, "update_available": None,
                "byod_missing": [], "byod_instructions": "",
                "size": None, "sha256": None, "etag": None, "last_modified": None,
                "final_url": None, "redirects": [], "insecure": url.startswith("http:"),
                "installed_at": None, "validation": None, "error": None,
                "unplayable": None, "partial": None, "played": {},
                "last_run": None, "memory_peak_max": None, "tasks_peak_max": None,
                "save_size": None, "save_locked": None,
                "network": None, "network_grant_hash": None,
                "network_policy_hash": network_policy.policy_hash([]),
                "failures": 0, "launch_pending": False}

    def apply_validation(self, rec, res):
        """Copy what the game page shows from a validation result."""
        meta = res.get("meta") or {}
        for k in ("name", "name_source", "version", "players", "domains", "endpoints", "notes", "runtime",
                  "adapter", "creator", "description", "cover"):
            if k in meta and (
                k != "name"
                or rec.get("name_source") not in NON_URL_SOURCE_KINDS
                or meta.get("name_source") == "manifest"
            ):
                rec[k] = meta[k]
        rec["validation"] = res
        self.normalize_network(rec)

    def normalize_network(self, rec):
        """Canonicalize historical metadata and distrust unbound approvals."""
        before = rec.get("network_policy_hash")
        try:
            endpoints = network_policy.canonical_endpoints({"net": {"endpoints": rec.get("endpoints") or []}})
        except network_policy.PolicyError:
            endpoints = []  # launch independently rejects invalid manifests
        digest = network_policy.policy_hash(endpoints)
        rec["endpoints"], rec["network_policy_hash"] = endpoints, digest
        if (before != digest or rec.get("network") not in ("allow", "deny") or
                rec.get("network_grant_hash") != digest):
            rec["network"] = rec["network_grant_hash"] = None
        if before != digest:
            gid = rec["id"]
            self.network_revisions[gid] = self.network_revisions.get(gid, 0) + 1

    def set_unplayable(self, rec, reason, detail, source):
        rec["state"] = "unplayable"
        rec["unplayable"] = {"reason": reason, "detail": detail, "source": source, "at": time.time()}

    def save_status(self, gid, profile=None):
        """saved, cleared or none, for a profile (the active one by
        default): saved is a save directory with a file in it; cleared, one
        moved aside here (Clear save) and not saved again since."""
        rec = self.games.get(gid) or {}
        if rec.get("no_local_saves"):
            return {"state": "none", "last_saved": None, "no_local_saves": True}
        played = self.played_by(rec, profile)
        files, size, newest = save_files(self.save_dir(gid, profile))
        if files:
            return {"state": "saved", "last_saved": newest, "bytes": size}
        if played.get("save_cleared_at"):
            return {"state": "cleared", "last_saved": None, "cleared_at": played["save_cleared_at"]}
        return {"state": "none", "last_saved": None}

    @staticmethod
    def _runtime_label(rec):
        if rec.get("runtime_label"):
            return rec["runtime_label"]
        rt = rec.get("runtime")
        if rt == "couchmix-moonlight":
            return "Stream"
        if rt:
            return mf.adapter_label(rt, rec.get("adapter"))
        return None

    def summary(self, rec):
        """What the library's lists show: the save and the history are the
        active profile's."""
        gid = rec["id"]
        save = self.save_status(gid)
        played = self.played_by(rec)
        out = {"id": gid, "name": rec["name"], "state": rec["state"], "size": rec["size"],
               "has_save": save["state"] == "saved", "last_saved": save["last_saved"],
               "last_played": played.get("last_played"), "playtime_s": self.playtime(gid),
               "play_count": played.get("play_count") or 0, "added": rec["added"],
               "error": rec["error"], "unplayable": rec["unplayable"],
               "domains": rec["domains"], "network": rec["network"],
               "endpoints": rec["endpoints"], "network_policy_hash": rec["network_policy_hash"],
               "network_grant_hash": rec.get("network_grant_hash"),
               "runtime": rec.get("runtime"), "adapter": rec.get("adapter"),
               "runtime_label": self._runtime_label(rec),
               "online_only": bool(rec.get("online_only")),
               "no_local_saves": bool(rec.get("no_local_saves")),
               "stream_preset": rec.get("stream_preset"),
               "source": rec.get("source") or {"kind": "url"},
               "cover_file": rec.get("cover_file"),
               "update_available": rec.get("update_available"),
               "byod_missing": list(rec.get("byod_missing") or []),
               "byod_instructions": rec.get("byod_instructions") or "",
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
        if isinstance(entered, str) and urls.parse_itch_page_url(entered) is not None:
            return self.cmd_itch_add({"url": entered.strip(), "version": msg.get("version")}, reply=reply)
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
        game["save_path"] = None if rec.get("no_local_saves") else self.save_path(gid)
        game["runtime_label"] = self._runtime_label(rec)
        game["running"] = self.sup.running_game_id() == gid
        game["failures"] = self.sup.failures.get(gid, 0)
        game["playtime_s"] = self.playtime(gid)
        game["download"] = None
        if self.dl and self.dl.gid == gid:
            game["download"] = self.download_view(self.dl)
        return {"ok": True, "game": game}

    def cmd_download(self, msg, reply=None):
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") == "itch" and src.get("game_id"):
            return self.cmd_itch_add(
                {"game_id": src["game_id"], "upload_id": src.get("upload_id"),
                 "version": msg.get("version") or src.get("version"),
                 "page_url": src.get("page_url"), "allow_web": self.itch_allow_web},
                reply=reply,
            )
        if src.get("kind") in CATALOG_KINDS:
            item_id = src.get("item_id") or src.get("slug") or src.get("cart_id")
            if item_id:
                return self.cmd_catalog_add({"catalog": src["kind"], "item_id": item_id}, reply=reply)
        if src.get("kind") == "gog" and src.get("product_id"):
            return self.cmd_gog_add({"product_id": src["product_id"]}, reply=reply)
        if src.get("kind") in ("chiaki", "cloud", "moonlight") or src.get("stream_only"):
            return {"ok": False, "error": "stream_only", "detail": "Streamed tiles do not require downloading."}
        if src.get("kind") == "lan_drop":
            return {"ok": False, "error": "local_only", "detail": "Re-drop this game via QR LAN Drop to reinstall."}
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
        self._pending_jobs.pop(gid, None)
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
        if rec["state"] in ("installed", "needs_data", "unplayable"):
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
        if gid in self.network_pending:
            return {"ok": False, "error": "busy", "detail": "a network choice is being saved"}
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
        rec.update(state="not_installed", error=None, partial=None, unplayable=None, installed_at=None, byod_missing=[])
        self.write(rec)
        self.sup.events.write("uninstalled", id=gid, removed_cart=removed)
        self.changed(gid)
        return {"ok": True}

    def cmd_remove(self, msg):
        gid = msg.get("id")
        if gid in self.network_pending:
            return {"ok": False, "error": "busy", "detail": "a network choice is being saved"}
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
        if rec.get("no_local_saves"):
            return {"ok": True, "had_save": False, "moved_to": None}
        moved = self.move_save_aside(self.save_dir(gid))
        if moved:  # nothing to clear isn't "cleared"
            self.played_entry(rec, self.active)["save_cleared_at"] = time.time()
        self.write(rec)
        self.sup.events.write("save_cleared", id=gid, moved_to=moved)
        self.changed(gid)
        return {"ok": True, "had_save": moved is not None, "moved_to": moved}

    def cmd_set_network(self, msg, reply=None):
        """Answer only after revocation (for deny) and a durable receipt.

        Caller holds the supervisor lock. reply(result) runs under that
        same lock on completion; no pending choice appears in a game record.
        """
        gid = msg.get("id")
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "id": gid, "error": "no_such_game"}
        digest = rec.get("network_policy_hash")
        base = {"id": gid, "network_policy_hash": digest}
        allow = msg.get("allow")
        if not isinstance(allow, bool):
            return {**base, "ok": False, "error": "bad_request", "detail": "allow must be true or false"}
        if msg.get("expected_policy_hash") != digest:
            return {**base, "ok": False, "error": "policy_changed"}
        if gid in self.network_pending:
            return {**base, "ok": False, "error": "busy", "detail": "a network choice is being saved"}
        if allow and self.sup.running_game_id() == gid:
            return {**base, "ok": False, "error": "running", "detail": "quit the game first"}
        if not callable(reply):
            return {**base, "ok": False, "error": "bad_request", "detail": "a durable reply callback is required"}
        revision = self.network_revisions.get(gid, 0) + 1
        self.network_revisions[gid] = revision
        pending = {"record": rec, "revision": revision, "hash": digest, "allow": allow, "reply": reply}
        self.network_pending[gid] = pending

        def finish(error=None):
            with self.sup.lock:
                if pending.get("finished"):
                    return
                pending["finished"] = True
                current = self.games.get(gid)
                valid = (self.network_pending.get(gid) is pending and current is rec and
                         self.network_revisions.get(gid) == revision and
                         rec.get("network_policy_hash") == digest)
                if self.network_pending.get(gid) is pending:
                    del self.network_pending[gid]
                if not valid:
                    result = {"ok": False, "error": "policy_changed" if current else "no_such_game"}
                elif error is not None:
                    result = {"ok": False, "error": "storage_error", "detail": "the network choice was not saved"}
                else:
                    rec["network"] = "allow" if allow else "deny"
                    rec["network_grant_hash"] = digest
                    result = {"ok": True, "network": rec["network"], "network_grant_hash": digest}
                    self.sup.events.write("network_set", id=gid, network=rec["network"],
                                          endpoints=rec["endpoints"], network_policy_hash=digest)
                if current is not None:
                    # Includes unrelated edits that happened during the fsync,
                    # and repairs an uncertain failed/stale receipt on disk.
                    self.write(current)
                    self.changed(gid)
                reply({**result, "id": gid,
                       "network_policy_hash": current.get("network_policy_hash") if current else None})

        def persist(error=None):
            with self.sup.lock:
                if self.network_pending.get(gid) is not pending or pending.get("writing"):
                    return
                if error is not None:
                    self.network_pending.pop(gid, None)
                    self.write(rec)
                    reply({**base, "ok": False, "error": "network_revoke_failed", "detail": str(error)})
                    return
                if (self.games.get(gid) is not rec or self.network_revisions.get(gid) != revision or
                        rec.get("network_policy_hash") != digest):
                    finish()
                    return
                candidate = {**rec, "network": "allow" if allow else "deny",
                             "network_grant_hash": digest, "updated": time.time()}
                data = (json.dumps(candidate, indent=1, sort_keys=True) + "\n").encode()
                pending["writing"] = True
                self.writer.write_receipt(self.record_path(gid), data, finish)

        if not allow and self.sup.running_game_id() == gid:
            revoke = getattr(self.sup, "revoke_game_network", None)
            if not callable(revoke):
                self.network_pending.pop(gid, None)
                return {**base, "ok": False, "error": "network_revoke_failed"}
            try:
                revoke(gid, persist)
            except Exception as error:
                persist(error)
        else:
            persist()
        return None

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
        self.itch_auth.invalidate_profile(pid)
        self.itch_accounts.delete(pid)
        self.ra_accounts.delete(pid)
        self.gog_client.sign_out(pid)
        for prov in ("xcloud", "gfn"):
            self.cloud.sign_out(pid, prov)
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

    # ── itch.io integration (milestone 022) ──
    def _on_itch_auth_event(self, ev):
        self.sup.events.write("itch_auth", **{k: v for k, v in itch.redact(ev).items() if k != "event"})
        self.sup.broadcast(itch.redact(ev))

    def _itch_token(self, profile_id=None):
        return self.itch_accounts.token(profile_id or self.active)

    def _itch_cover_stem(self, itch_game_id):
        return os.path.join(self.itch_covers_dir, f"itch-{int(itch_game_id)}")

    def _existing_itch_cover(self, itch_game_id):
        stem = self._itch_cover_stem(itch_game_id)
        for ext in itch.COVER_FORMATS:
            p = stem + ext
            if os.path.isfile(p):
                return p
        return None

    def _installed_itch_ids(self):
        out = {}
        for gid, rec in self.games.items():
            if rec.get("state") != "installed":
                continue
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src.get("kind") == "itch" and src.get("game_id"):
                out[int(src["game_id"])] = gid
        return out

    def cmd_itch_status(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        st = self.itch_accounts.public_status(pid)
        st["auth"] = self.itch_auth.state(pid)
        st["client_configured"] = bool(self.itch_client.client_id)
        return {"ok": True, **st}

    def cmd_itch_auth_cancel(self, msg):
        return self.itch_auth.cancel()

    def cmd_itch_sign_out(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        self.itch_auth.invalidate_profile(pid)
        removed = self.itch_accounts.delete(pid)
        self.sup.events.write("itch_sign_out", profile=pid, was_linked=removed)
        self.sup.broadcast({"event": "itch_auth", "state": "signed_out", "profile": pid})
        return {"ok": True, "profile": pid, "was_linked": removed}

    def cmd_itch_auth_start(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        method = str(msg.get("method") or "device").lower()
        client_id = msg.get("client_id") or None
        redirect_uri = msg.get("redirect_uri") or None
        api_key = msg.get("api_key")

        def work():
            try:
                if method == "api_key":
                    st = self.itch_auth.link_api_key(pid, api_key)
                    res = {"ok": True, **st}
                elif method == "pkce":
                    auth = self.itch_auth.start_pkce(pid, client_id=client_id, redirect_uri=redirect_uri)
                    res = {"ok": True, "auth": auth}
                elif method == "device":
                    auth = self.itch_auth.start_device(pid, client_id=client_id)
                    res = {"ok": True, "auth": auth}
                else:
                    res = {"ok": False, "error": "bad_request", "detail": f"unknown auth method {method!r}"}
            except itch.ItchError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_auth_start", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-auth-start").start()
        return None

    def cmd_itch_picks(self, msg, reply=None):
        force = bool(msg.get("force"))
        pid = self.active
        tok = self._itch_token(pid)
        picks = itch.configured_picks()

        def work():
            try:
                if self.published_index:
                    try:
                        refreshed = self.published_index.refresh()
                        if refreshed is not None:
                            self.itch_curation = refreshed
                    except (OSError, ValueError, http.client.HTTPException) as exc:
                        self.sup.events.write("curation_refresh_failed", error=str(exc))
                owned_map = {}
                if tok:
                    try:
                        for k in self.itch_client.list_all_owned_keys(tok, force=force):
                            if isinstance(k, dict) and k.get("game_id"):
                                owned_map[int(k["game_id"])] = k.get("id")
                    except itch.ItchError:
                        pass
                with self.sup.lock:
                    installed = self._installed_itch_ids()
                collections_out = []
                for col in picks:
                    bundled = itch.seed_games_for_collection(col["id"])
                    try:
                        games = self.itch_client.list_collection_games(col["id"], token=tok, force=force)
                    except itch.ItchError as e:
                        denied = e.status in (401, 403) or e.code in ("access_denied", "forbidden", "unauthorized", "auth_required")
                        if not (denied and bundled):
                            raise
                        games = []
                    # Keep itch.io's order and current metadata, then show any additional Couchmix picks.
                    live_ids = {int(g["id"]) for g in games}
                    games = games + [g for g in bundled if int(g["id"]) not in live_ids]
                    items = []
                    for g in games:
                        igid = int(g["id"])
                        cpath = self._existing_itch_cover(igid)
                        if not cpath and g.get("cover_url"):
                            cpath = self.itch_client.fetch_cover(g["cover_url"], self._itch_cover_stem(igid))
                        items.append(self._apply_curation(itch.summarize_game(
                            g,
                            owned_key_id=owned_map.get(igid),
                            installed_id=installed.get(igid),
                            cover_path=cpath,
                        )))
                    collections_out.append({**col, "games": items})
                res = {"ok": True, "collections": collections_out}
            except itch.ItchError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_picks", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-picks").start()
        return None

    def cmd_itch_library(self, msg, reply=None):
        force = bool(msg.get("force"))
        pid = self.active
        tok = self._itch_token(pid)
        if not tok:
            return {"ok": False, "error": "not_linked", "detail": "Link your itch.io account first."}
        raw_page = msg.get("page")
        page = max(1, int(raw_page)) if raw_page is not None else None
        per_page = max(1, min(100, int(msg.get("per_page") or 50)))

        def work():
            try:
                if page is None:
                    keys = self.itch_client.list_all_owned_keys(tok, force=force)
                else:
                    keys = self.itch_client.list_owned_keys(tok, page=page, per_page=per_page, force=force)
                colls = self.itch_client.list_collections(tok, force=force)
                with self.sup.lock:
                    installed = self._installed_itch_ids()
                games_out = []
                for k in keys:
                    if not isinstance(k, dict):
                        continue
                    g = k.get("game") if isinstance(k.get("game"), dict) else {"id": k.get("game_id")}
                    if not g.get("id"):
                        continue
                    igid = int(g["id"])
                    cpath = self._existing_itch_cover(igid)
                    if not cpath and g.get("cover_url"):
                        cpath = self.itch_client.fetch_cover(g["cover_url"], self._itch_cover_stem(igid))
                    games_out.append(self._apply_curation(itch.summarize_game(
                        g,
                        owned_key_id=k.get("id"),
                        installed_id=installed.get(igid),
                        cover_path=cpath,
                    )))
                colls_out = [
                    {"id": int(c["id"]), "title": str(c.get("title") or ""), "games_count": int(c.get("games_count") or 0)}
                    for c in colls if isinstance(c, dict) and c.get("id")
                ]
                res = {"ok": True, "profile": pid, "games": games_out, "collections": colls_out, "page": page}
            except itch.ItchError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_library", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-library").start()
        return None

    def cmd_itch_game_info(self, msg, reply=None):
        """Lazily inspect one itch.io game's uploads and ownership."""
        raw_gid = msg.get("game_id")
        try:
            igid = int(raw_gid)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_request", "detail": "game_id must be a number"}
        force = bool(msg.get("force"))
        allow_web = bool(self.itch_allow_web and msg.get("allow_web", self.itch_allow_web))
        pid = self.active
        tok = self._itch_token(pid)
        game_hint = msg.get("game") if isinstance(msg.get("game"), dict) else None

        def work():
            try:
                game = dict(game_hint) if game_hint else {}
                fetched = {}
                try:
                    fetched = self.itch_client.get_game(igid, token=tok)
                    game = {**game, **fetched}
                except itch.ItchError:
                    game.setdefault("id", igid)
                game["id"] = igid
                dkey = self.itch_client.find_download_key(tok, igid) if tok else None
                purchase = itch.game_purchase_info(game, download_key_id=dkey)
                uploads = []
                best = None
                classified = []
                curated = self.itch_curation.get(igid)
                if tok and purchase["can_download"]:
                    uploads = self.itch_client.list_game_uploads(igid, token=tok, download_key_id=dkey, force=force)
                    # Only the API's price or an ownership key authorizes reading upload bytes.
                    inspect = None
                    if dkey is not None or fetched.get("min_price") == 0:
                        inspect = self.itch_client.archive_inspector(tok, dkey)
                    best, classified = itch.select_best_upload(
                        uploads, game=game, allow_web=allow_web, curated=curated,
                        inspect_archive=inspect)
                elif tok and not purchase["can_download"]:
                    # Paid & unowned: inspect metadata if visible, but never expose download permission
                    try:
                        uploads = self.itch_client.list_game_uploads(igid, token=tok, force=force)
                        best, classified = itch.select_best_upload(
                            uploads, game=game, allow_web=allow_web, curated=curated)
                    except itch.ItchError:
                        pass
                cpath = self._existing_itch_cover(igid)
                if not cpath and game.get("cover_url"):
                    cpath = self.itch_client.fetch_cover(game["cover_url"], self._itch_cover_stem(igid))
                with self.sup.lock:
                    installed = self._installed_itch_ids()
                summary = self._apply_curation(itch.summarize_game(
                    game,
                    owned_key_id=dkey,
                    best_upload=best,
                    uploads=classified if tok else None,
                    installed_id=installed.get(igid),
                    cover_path=cpath,
                    curated=curated,
                ))
                res = {"ok": True, "game": summary, "uploads": classified, "linked": bool(tok)}
            except itch.ItchError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_game_info", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-game-info").start()
        return None

    def cmd_itch_check_ownership(self, msg, reply=None):
        """Poll whether the active profile now owns a paid itch.io game."""
        try:
            igid = int(msg.get("game_id"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_request", "detail": "game_id must be a number"}
        pid = self.active
        tok = self._itch_token(pid)
        if not tok:
            return {"ok": False, "error": "not_linked", "detail": "Link your itch.io account first."}

        def work():
            try:
                dkey = self.itch_client.find_download_key(tok, igid)
                res = {"ok": True, "game_id": igid, "owned": dkey is not None}
            except itch.ItchError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_check_ownership", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-ownership").start()
        return None

    def _prepare_itch_download_job(self, igid, *, pid=None, tok=None, upload_id=None, page_url=None,
                                   game_hint=None, allow_web=False, update=False, version=None):
        """Off-lock helper: verify ownership/entitlement, pick upload, fetch cover,
        and build the secret-bearing fetch.py stdin job + public source record."""
        if tok is None:
            pid = pid or self.active
            tok = self._itch_token(pid)
        if not tok:
            raise itch.ItchError("not_linked", "Link your itch.io account before downloading.")
        hint = dict(game_hint) if isinstance(game_hint, dict) else {}
        # Never trust client-supplied min_price for entitlement checks; track
        # authoritative server responses separately.
        hint.pop("min_price", None)
        authoritative = {}
        if page_url and not igid:
            resolved = self.itch_client.resolve_page_url(page_url)
            igid = resolved["id"]
            authoritative.update(resolved)
        try:
            fetched = self.itch_client.get_game(igid, token=tok)
            authoritative.update(fetched)
        except itch.ItchError as e:
            if e.code in ("not_found", "auth_revoked"):
                raise
            if not authoritative:
                raise
        game = {**hint, **authoritative, "id": int(igid)}
        if page_url and not game.get("url"):
            game["url"] = page_url

        dkey = self.itch_client.find_download_key(tok, igid)
        auth_price = authoritative.get("min_price")
        price_known = isinstance(auth_price, (int, float)) and not isinstance(auth_price, bool)
        if dkey is None and not price_known:
            raise itch.ItchError("price_unknown", "Couldn't verify the price of this game on itch.io; try again.")
        purchase = itch.game_purchase_info(game, download_key_id=dkey)
        if purchase["purchase_required"]:
            raise itch.ItchError("purchase_required",
                                 f"Buy or claim this game on itch.io ({purchase['price_text']}) before downloading.")

        uploads = self.itch_client.list_game_uploads(igid, token=tok, download_key_id=dkey, force=True)
        curated = self.itch_curation.get(igid) or {}
        best, classified = itch.select_best_upload(
            uploads, game=game, allow_web=allow_web, curated=curated,
            inspect_archive=self.itch_client.archive_inspector(tok, dkey))
        chosen = best
        if upload_id is not None:
            chosen = next((c for c in classified if c["upload_id"] == int(upload_id) and c["playable"]), best)
        if version is not None or (chosen and chosen.get("requires_choice")):
            match = itch.resolve_version(game, classified, version, update=update, curated=curated)
            chosen = next(c for c in classified if c["upload_id"] == match["upload_id"])
            chosen = {**chosen, "adapter": match["adapter"]}
            version = {k: match[k] for k in ("upload_id", "adapter", "member") if k in match}
        elif chosen and chosen.get("inspection_pending"):
            raise itch.ItchError("network_error", "Couldn't inspect this archive on itch.io. Try again.")
        if chosen is None:
            reason = next((c.get("reason") for c in classified if c.get("reason")), "Not supported on Couchmix.")
            raise itch.ItchError("unsupported_upload", reason)

        cpath = self._existing_itch_cover(igid)
        if not cpath and game.get("cover_url"):
            cpath = self.itch_client.fetch_cover(game["cover_url"], self._itch_cover_stem(igid))

        ident = urls.itch_uri(igid)
        gid = urls.game_id(ident)
        dl_url = self.itch_client.upload_download_url(chosen["upload_id"], download_key_id=dkey)
        user = game.get("user") if isinstance(game.get("user"), dict) else {}
        creator = user.get("display_name") or user.get("username") or game.get("author") or None
        source = {
            "kind": "itch",
            "game_id": int(igid),
            "page_url": str(game.get("url") or page_url or ""),
            "upload_id": chosen["upload_id"],
            "build_id": chosen.get("build_id"),
            "adapter": chosen.get("adapter"),
            "filename": chosen.get("filename"),
            "godot_extract": bool(chosen.get("godot_extract")),
            "updated_at": chosen.get("updated_at"),
            "md5_hash": chosen.get("md5_hash"),
        }
        if version:
            source["version"] = version
        curated_ok = curation.entry_matches_upload(curated, adapter=chosen.get("adapter"), filename=chosen.get("filename"))
        job = {
            "identity_url": ident,
            "download_url": dl_url,
            "headers": {"Authorization": f"Bearer {tok}"},
            "source": source,
            "game_meta": {
                "name": str(game.get("title") or chosen.get("display_name") or f"Game {igid}"),
                "creator": creator,
                "description": game.get("short_text"),
                "players": (curated.get("players") if curated_ok else None) or 1,
                "keymap": (curated.get("keymap") if curated_ok else None) or msg_keymap(game),
            },
            "allow_web": bool(allow_web),
            "update": bool(update),
        }
        return gid, ident, game, source, cpath, job

    def cmd_itch_add(self, msg, reply=None):
        """Add (or start downloading) an itch.io game by game_id or itch.io page URL."""
        raw_gid = msg.get("game_id")
        page_url = msg.get("url") or msg.get("page_url")
        upload_id = msg.get("upload_id")
        game_hint = msg.get("game") if isinstance(msg.get("game"), dict) else None
        allow_web = bool(self.itch_allow_web and msg.get("allow_web", self.itch_allow_web))
        update = bool(msg.get("update", False))
        # Capture the requesting profile and token at command admission so a
        # profile switch while fetching metadata cannot cross accounts.
        pid = msg.get("profile") or self.active
        tok = self._itch_token(pid)

        def work():
            try:
                try:
                    igid = int(raw_gid) if raw_gid is not None else None
                except (TypeError, ValueError):
                    res = {"ok": False, "error": "bad_request", "detail": "game_id must be a number"}
                    if reply:
                        reply(res)
                    return res
                try:
                    gid, ident, game, source, cpath, job = self._prepare_itch_download_job(
                        igid, pid=pid, tok=tok, upload_id=upload_id, page_url=page_url,
                        game_hint=game_hint, allow_web=allow_web, update=update, version=msg.get("version"),
                    )
                except itch.ItchError as e:
                    res = {"ok": False, "error": e.code, "detail": e.detail}
                    if isinstance(e, itch.VersionChoiceRequired):
                        res.update(game_id=e.game_id, id=urls.game_id(urls.itch_uri(e.game_id)), title=e.title,
                                   versions=e.options, profile=pid)
                    if reply:
                        reply(res)
                    return res

                pending_meta = {
                    "url": source["page_url"] or None,
                    "name": urls.display_text(str(game["title"]), 100) if game.get("title") else None,
                    "creator": urls.display_text(str(job["game_meta"]["creator"]), 100) if job["game_meta"].get("creator") else None,
                    "description": urls.display_text(str(game["short_text"]), 1000) if game.get("short_text") else None,
                    "cover_file": cpath or None,
                }

                with self.sup.lock:
                    duplicate = gid in self.games
                    if update and not duplicate:
                        # The user removed the game while update metadata was in flight:
                        # never recreate a deleted game record.
                        res = {"ok": False, "error": "no_such_game",
                               "detail": "That game was removed from the library."}
                    elif not duplicate:
                        os.makedirs(self.dir(gid), exist_ok=True)
                        self.writer.dirty(self.root)
                        rec = self.new_record(source["page_url"] or ident, ident, gid)
                        self.games[gid] = rec
                        rec["source"] = source
                        self._apply_itch_meta(rec, pending_meta, ident)
                        self.write(rec)
                        self.sup.events.write("game_added", id=gid, url=ident, source="itch", itch_id=source["game_id"])
                        started = self.start_download(gid, job=job, allow_update=False,
                                                      pending_source=source, pending_meta=pending_meta)
                        self.changed(gid)
                        res = {"ok": True, "id": gid, "itch_id": source["game_id"],
                               "duplicate": duplicate, "started": started.get("ok", False)}
                        if not started.get("ok"):
                            res["not_started"] = started.get("error")
                            if "busy" in started:
                                res["busy"] = started["busy"]
                    else:
                        rec = self.games[gid]
                        installed_now = rec["state"] == "installed" or self.installed_info(gid) is not None
                        if self.dl and self.dl.gid == gid:
                            # A second selection while downloading must keep the worker's source.
                            started = {"ok": True, "already": True}
                        elif installed_now and not update:
                            # Do not mutate an installed record's source or update_available on duplicate add.
                            started = {"ok": False, "error": "already_installed"}
                        elif installed_now and update:
                            # Defer source/update_available changes until the new tree commits in on_exit.
                            started = self.start_download(gid, job=job, allow_update=True,
                                                          pending_source=source, pending_meta=pending_meta)
                            if started.get("ok"):
                                self.changed(gid)
                        else:
                            rec["source"] = source
                            self._apply_itch_meta(rec, pending_meta, ident)
                            self.write(rec)
                            started = self.start_download(gid, job=job, allow_update=update,
                                                          pending_source=source, pending_meta=pending_meta)
                            self.changed(gid)
                        res = {"ok": True, "id": gid, "itch_id": source["game_id"],
                               "duplicate": duplicate, "started": started.get("ok", False)}
                        if not started.get("ok"):
                            res["not_started"] = started.get("error")
                            if "busy" in started:
                                res["busy"] = started["busy"]
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_add", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-add").start()
        return None

    @staticmethod
    def _apply_itch_meta(rec, meta, ident=None):
        if not isinstance(meta, dict):
            return
        if meta.get("url"):
            rec["url"] = meta["url"]
        elif ident and not rec.get("url"):
            rec["url"] = ident
        if meta.get("name"):
            rec["name"] = meta["name"]
            rec["name_source"] = "itch"
        if meta.get("creator"):
            rec["creator"] = meta["creator"]
        if meta.get("description"):
            rec["description"] = meta["description"]
        if meta.get("cover_file"):
            rec["cover_file"] = meta["cover_file"]

    def cmd_itch_check_updates(self, msg, reply=None):
        """Check one or all installed itch.io games for newer uploads/builds."""
        target_gid = msg.get("id")
        pid = self.active
        tok = self._itch_token(pid)
        if not tok:
            return {"ok": False, "error": "not_linked", "detail": "Link your itch.io account to check for updates."}
        allow_web = bool(self.itch_allow_web and msg.get("allow_web", self.itch_allow_web))

        with self.sup.lock:
            candidates = []
            for gid, rec in self.games.items():
                if target_gid and gid != target_gid:
                    continue
                src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                if rec.get("state") == "installed" and src.get("kind") == "itch" and src.get("game_id"):
                    candidates.append((gid, dict(src)))

        def work():
            try:
                updates = []
                checked = 0
                failed = 0
                for gid, src in candidates:
                    igid = int(src["game_id"])
                    try:
                        dkey = self.itch_client.find_download_key(tok, igid)
                        uploads = self.itch_client.list_game_uploads(igid, token=tok, download_key_id=dkey, force=True)
                        best, classified = itch.select_best_upload(
                            uploads, allow_web=allow_web, curated=self.itch_curation.get(igid))
                        # Track the installed upload while it exists. When it disappears,
                        # apply the same archive selection as a fresh install.
                        installed_uid = src.get("upload_id")
                        cand = next((c for c in classified if c["playable"] and c["upload_id"] == installed_uid), None)
                        if cand is None:
                            if any(c["playable"] and c["wrapped_zip"] and c["adapter"] != "web-html5" for c in classified):
                                game = self.itch_client.get_game(igid, token=tok)
                                if dkey is not None or game.get("min_price") == 0:
                                    best, _ = itch.select_best_upload(
                                        uploads, game=game, allow_web=allow_web, curated=self.itch_curation.get(igid),
                                        inspect_archive=self.itch_client.archive_inspector(tok, dkey))
                            cand = best
                    except itch.ItchError:
                        failed += 1
                        continue
                    checked += 1
                    if not cand:
                        continue
                    changed = (
                        (cand.get("build_id") and cand.get("build_id") != src.get("build_id"))
                        or (cand.get("upload_id") != installed_uid)
                        or (cand.get("updated_at") and src.get("updated_at") and cand.get("updated_at") != src.get("updated_at"))
                        or (cand.get("md5_hash") and src.get("md5_hash") and cand.get("md5_hash") != src.get("md5_hash"))
                    )
                    with self.sup.lock:
                        rec = self.games.get(gid)
                        if rec is not None:
                            rec["update_available"] = {
                                "upload_id": cand["upload_id"],
                                "build_id": cand.get("build_id"),
                                "updated_at": cand.get("updated_at"),
                                "size": cand.get("size"),
                            } if changed else None
                            self.write(rec)
                            if changed:
                                self.changed(gid)
                    if changed:
                        updates.append({"id": gid, "game_id": igid, "upload_id": cand["upload_id"],
                                        "build_id": cand.get("build_id")})
                if candidates and checked == 0 and failed > 0:
                    res = {"ok": False, "error": "network_error",
                           "detail": "Couldn't reach itch.io to check for updates."}
                else:
                    res = {"ok": True, "checked": checked, "failed": failed,
                           "total": len(candidates), "updates": updates}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("itch_cmd_failed", cmd="itch_check_updates", error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="itch-updates").start()
        return None

    def cmd_update_game(self, msg, reply=None):
        """Download and atomically swap in the latest itch.io upload while keeping saves."""
        gid = msg.get("id")
        with self.sup.lock:
            rec = self.games.get(gid)
            if not rec:
                return {"ok": False, "error": "no_such_game"}
            sup_game = getattr(self.sup, "game", None)
            if self.sup.running_game_id() == gid or (sup_game is not None and getattr(sup_game, "game_id", None) == gid):
                return {"ok": False, "error": "running", "detail": "quit the game first"}
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src.get("kind") != "itch" or not src.get("game_id"):
                return {"ok": False, "error": "not_itch_game", "detail": "this game isn't from itch.io"}
            igid = int(src["game_id"])
            page_url = src.get("page_url")
            upd = rec.get("update_available") if isinstance(rec.get("update_available"), dict) else {}
            upload_id = upd.get("upload_id") or src.get("upload_id")
        return self.cmd_itch_add(
            {"game_id": igid, "upload_id": upload_id, "page_url": page_url,
             "version": msg.get("version") or src.get("version"), "update": True, "allow_web": self.itch_allow_web},
            reply=reply,
        )

    # ── Wave 1 & Wave 2 catalogs, QR LAN Drop, & PortMaster BYOD (milestone 023) ──
    def _catalog_client(self, catalog):
        key = str(catalog or "").strip().lower()
        client = self._catalog_clients.get(key)
        return (key, client) if client is not None else (None, None)

    def _catalog_cover_stem(self, catalog, item_id):
        safe = _SAFE_CACHE_KEY_RE.sub("_", str(item_id or "")).strip("._") or "item"
        return os.path.join(self.catalog_covers_dir, f"{catalog}-{safe[:96]}")

    def _existing_catalog_cover(self, catalog, item_id):
        stem = self._catalog_cover_stem(catalog, item_id)
        for ext in (".png", ".jpg"):
            p = stem + ext
            if os.path.isfile(p):
                return p
        return None

    # ── Moonlight PC streaming integration (milestone 023) ──
    def _on_moonlight_pair_event(self, ev):
        safe = moonlight.redact(ev)
        self.sup.events.write("moonlight_pair", **{k: v for k, v in safe.items() if k != "event"})
        # Broadcast full event (including 4-digit PIN for TV display) to local UI clients only.
        self.sup.broadcast(ev)

    def _moonlight_cover_stem(self, host_uuid, app_id):
        safe_uid = re.sub(r"[^a-z0-9._-]", "_", str(host_uuid).strip().lower())
        return os.path.join(self.moonlight_covers_dir, f"{safe_uid}-{int(app_id)}")

    def _existing_moonlight_cover(self, host_uuid, app_id):
        stem = self._moonlight_cover_stem(host_uuid, app_id)
        for ext in (".png", ".jpg"):
            p = stem + ext
            if os.path.isfile(p):
                return p
        return None

    def _fetch_catalog_cover(self, catalog, item_id, cover_url):
        existing = self._existing_catalog_cover(catalog, item_id)
        if existing:
            return existing
        if not isinstance(cover_url, str) or not cover_url.startswith(("http://", "https://")):
            return None
        return self.itch_client.fetch_cover(cover_url, self._catalog_cover_stem(catalog, item_id))

    def _annotate_catalog_game(self, game, games_snap=None):
        out = dict(game)
        gid = out.get("id") or (urls.game_id(out["canonical_id"]) if out.get("canonical_id") else None)
        rec = (games_snap if games_snap is not None else self.games).get(gid) if gid else None
        if rec is not None:
            out["installed"] = rec.get("state") == "installed"
            out["state"] = rec.get("state")
            out["game_id"] = rec["id"]
            if rec.get("state") == "needs_data":
                out["needs_data"] = True
                out["byod_missing"] = list(rec.get("byod_missing") or [])
            if rec.get("cover_file"):
                out["cover_path"] = rec["cover_file"]
        else:
            out["installed"] = False
            out["state"] = None
            out["game_id"] = None
            cpath = self._existing_catalog_cover(out.get("catalog"), out.get("item_id"))
            out["cover_path"] = cpath or ""
        return out

    @staticmethod
    def _apply_catalog_meta(rec, meta, ident=None):
        if not isinstance(meta, dict):
            return
        if meta.get("url"):
            rec["url"] = meta["url"]
        elif ident and not rec.get("url"):
            rec["url"] = ident
        if meta.get("name"):
            rec["name"] = meta["name"]
            rec["name_source"] = meta.get("name_source") or "itch"
        if meta.get("creator"):
            rec["creator"] = meta["creator"]
        if meta.get("description"):
            rec["description"] = meta["description"]
        if meta.get("cover_file"):
            rec["cover_file"] = meta["cover_file"]
        if meta.get("byod_instructions") is not None:
            rec["byod_instructions"] = str(meta["byod_instructions"] or "")

    def cmd_catalog_list(self, msg, reply=None):
        catalog, client = self._catalog_client(msg.get("catalog"))
        if client is None:
            return {"ok": False, "error": "bad_catalog", "detail": f"unknown catalog {msg.get('catalog')!r}"}
        force = bool(msg.get("force"))
        category = msg.get("category")

        def work():
            try:
                raw_games = client.list_games(force=force, category=category)
                with self.sup.lock:
                    snap = {gid: dict(r) for gid, r in self.games.items()}
                games_out = [self._annotate_catalog_game(g, snap) for g in raw_games]
                res = {"ok": True, "catalog": catalog, "games": games_out}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("catalog_cmd_failed", cmd="catalog_list", catalog=catalog, error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name=f"catalog-list-{catalog}").start()
        return None

    def cmd_catalog_game_info(self, msg, reply=None):
        catalog, client = self._catalog_client(msg.get("catalog"))
        if client is None:
            return {"ok": False, "error": "bad_catalog", "detail": f"unknown catalog {msg.get('catalog')!r}"}
        item_id = msg.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            return {"ok": False, "error": "bad_request", "detail": "item_id is required"}
        force = bool(msg.get("force"))

        def work():
            try:
                try:
                    game = client.get_game(item_id.strip(), force=force)
                except KeyError as e:
                    res = {"ok": False, "error": "not_found", "detail": str(e)}
                    if reply:
                        reply(res)
                    return res
                cpath = self._fetch_catalog_cover(catalog, game["item_id"], game.get("cover_url"))
                with self.sup.lock:
                    snap = {gid: dict(r) for gid, r in self.games.items()}
                annotated = self._annotate_catalog_game(game, snap)
                if cpath and not annotated.get("cover_path"):
                    annotated["cover_path"] = cpath
                res = {"ok": True, "catalog": catalog, "game": annotated}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("catalog_cmd_failed", cmd="catalog_game_info", catalog=catalog, error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name=f"catalog-info-{catalog}").start()
        return None

    def cmd_catalog_add(self, msg, reply=None):
        catalog, client = self._catalog_client(msg.get("catalog"))
        if client is None:
            return {"ok": False, "error": "bad_catalog", "detail": f"unknown catalog {msg.get('catalog')!r}"}
        game_hint = msg.get("game") if isinstance(msg.get("game"), dict) else None
        item_id = msg.get("item_id") or (game_hint.get("item_id") if game_hint else None)
        if not isinstance(item_id, str) or not item_id.strip():
            return {"ok": False, "error": "bad_request", "detail": "item_id is required"}
        item_id = item_id.strip()

        def work():
            try:
                try:
                    game = client.get_game(item_id)
                except KeyError as e:
                    res = {"ok": False, "error": "not_found", "detail": str(e)}
                    if reply:
                        reply(res)
                    return res

                dl_url = game.get("download_url")
                try:
                    dl_url = urls.normalize(dl_url)
                except urls.BadURL as e:
                    res = {"ok": False, "error": "bad_url", "detail": e.detail}
                    if reply:
                        reply(res)
                    return res

                cpath = self._fetch_catalog_cover(catalog, game["item_id"], game.get("cover_url"))
                ident = game["canonical_id"]
                gid = urls.game_id(ident)

                if catalog == "homebrew_hub":
                    source = {
                        "kind": "homebrew_hub",
                        "slug": game["item_id"],
                        "item_id": game["item_id"],
                        "platform": game.get("platform"),
                        "page_url": str(game.get("page_url") or ""),
                        "download_url": dl_url,
                        "adapter": game.get("adapter"),
                        "filename": str(game.get("filename") or ""),
                        "updated_at": game.get("updated_at"),
                    }
                elif catalog == "tic80_surf":
                    source = {
                        "kind": "tic80_surf",
                        "cart_id": game["item_id"],
                        "item_id": game["item_id"],
                        "page_url": str(game.get("page_url") or ""),
                        "download_url": dl_url,
                        "adapter": "tic80",
                        "filename": str(game.get("filename") or ""),
                        "updated_at": game.get("updated_at"),
                    }
                else:
                    source = {
                        "kind": "portmaster",
                        "slug": game["item_id"],
                        "item_id": game["item_id"],
                        "page_url": str(game.get("page_url") or ""),
                        "download_url": dl_url,
                        "adapter": "portmaster",
                        "filename": str(game.get("filename") or ""),
                        "ready_to_run": bool(game.get("ready_to_run", False)),
                        "byod_instructions": str(game.get("byod_instructions") or ""),
                        "required_files": list(game.get("required_files") or []),
                        "updated_at": game.get("updated_at"),
                    }

                job = {
                    "identity_url": ident,
                    "download_url": dl_url,
                    "headers": {},
                    "source": {**source, "runtime": game.get("runtime")},
                    "game_meta": {
                        "name": str(game.get("title") or game["item_id"]),
                        "creator": game.get("creator"),
                        "description": game.get("description"),
                        "players": game.get("players") or 1,
                        "required_files": list(game.get("required_files") or []),
                    },
                    "allow_web": False,
                    "update": False,
                }
                pending_meta = {
                    "url": source.get("page_url") or ident,
                    "name": urls.display_text(str(game.get("title") or game["item_id"]), 100),
                    "name_source": catalog,
                    "creator": urls.display_text(str(game["creator"]), 100) if game.get("creator") else None,
                    "description": urls.display_text(str(game["description"]), 1000) if game.get("description") else None,
                    "cover_file": cpath or None,
                    "byod_instructions": str(game.get("byod_instructions") or ""),
                }

                with self.sup.lock:
                    duplicate = gid in self.games
                    if not duplicate:
                        os.makedirs(self.dir(gid), exist_ok=True)
                        self.writer.dirty(self.root)
                        rec = self.new_record(source.get("page_url") or ident, ident, gid)
                        self.games[gid] = rec
                        rec["source"] = source
                        self._apply_catalog_meta(rec, pending_meta, ident)
                        if game.get("needs_data"):
                            rec["byod_missing"] = list(game.get("required_files") or [])
                        self.write(rec)
                        self.sup.events.write("game_added", id=gid, url=ident, source=catalog, item_id=game["item_id"])
                        started = self.start_download(gid, job=job, allow_update=False,
                                                      pending_source=source, pending_meta=pending_meta)
                        self.changed(gid)
                    else:
                        rec = self.games[gid]
                        installed_now = rec["state"] in ("installed", "needs_data") or self.installed_info(gid) is not None
                        if installed_now:
                            started = {"ok": False, "error": "already_installed"}
                        else:
                            rec["source"] = source
                            self._apply_catalog_meta(rec, pending_meta, ident)
                            if game.get("needs_data"):
                                rec["byod_missing"] = list(game.get("required_files") or [])
                            self.write(rec)
                            started = self.start_download(gid, job=job, allow_update=False,
                                                          pending_source=source, pending_meta=pending_meta)
                            self.changed(gid)
                    res = {
                        "ok": True,
                        "id": gid,
                        "catalog": catalog,
                        "item_id": game["item_id"],
                        "duplicate": duplicate,
                        "started": started.get("ok", False),
                        "needs_data": bool(game.get("needs_data", False)),
                    }
                    if not started.get("ok"):
                        res["not_started"] = started.get("error")
                        if "busy" in started:
                            res["busy"] = started["busy"]
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("catalog_cmd_failed", cmd="catalog_add", catalog=catalog, error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name=f"catalog-add-{catalog}").start()
        return None

    def _check_portmaster_byod(self, gid, rec):
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") != "portmaster":
            return {"ready": True, "present": [], "missing": []}
        req_files = list(src.get("required_files") or [])
        if not req_files:
            if src.get("ready_to_run") is False and not src.get("byod_supplied"):
                return {"ready": False, "present": [], "missing": ["(game data files)"]}
            return {"ready": True, "present": [], "missing": []}
        payload_dir = os.path.join(self.cart(gid), "payload")
        return portmaster.check_byod_assets(payload_dir, req_files)

    @staticmethod
    def _resolve_byod_rel(rel, required_files):
        rel_norm = str(rel or "").replace("\\", "/").lstrip("/")
        if not mf.path_inside(rel_norm):
            return None
        rel_fold = rel_norm.casefold()
        for req in required_files:
            if req.casefold() == rel_fold:
                return req
        if "/" in rel_norm:
            tail = rel_norm.split("/", 1)[1]
            tail_fold = tail.casefold()
            for req in required_files:
                if req.casefold() == tail_fold:
                    return req
        else:
            matches = [req for req in required_files if os.path.basename(req).casefold() == rel_fold]
            if len(matches) == 1:
                return matches[0]
        return rel_norm

    @staticmethod
    def _safe_byod_dest(payload_dir, payload_real, rel):
        if not mf.path_inside(rel):
            raise ValueError(f"disallowed relative path: {rel!r}")
        parts = rel.split("/")
        cur = payload_dir
        for part in parts[:-1]:
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                raise ValueError(f"symlink directory component refused: {part!r}")
            if not os.path.exists(cur):
                os.mkdir(cur, 0o755)
            elif not os.path.isdir(cur):
                raise ValueError(f"non-directory component in path: {part!r}")
        if os.path.commonpath([payload_real, os.path.realpath(cur)]) != payload_real:
            raise ValueError("destination escapes payload directory")
        dest = os.path.join(cur, parts[-1])
        if os.path.islink(dest):
            raise ValueError(f"symlink destination refused: {rel!r}")
        if os.path.isdir(dest):
            raise ValueError(f"destination is a directory: {rel!r}")
        return dest, cur

    @staticmethod
    def _copy_payload_tree_nofollow(src_dir, dst_dir):
        """Copy regular files and directories from src_dir -> dst_dir without following symlinks."""
        os.makedirs(dst_dir, mode=0o755, exist_ok=True)
        src_real = os.path.realpath(src_dir)
        rflags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        wflags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        for dirpath, dirnames, filenames in os.walk(src_real, followlinks=False):
            rel_dir = os.path.relpath(dirpath, src_real)
            target_dir = dst_dir if rel_dir == "." else os.path.join(dst_dir, rel_dir)
            os.makedirs(target_dir, mode=0o755, exist_ok=True)
            for d in list(dirnames):
                full_d = os.path.join(dirpath, d)
                if os.path.islink(full_d):
                    raise ValueError(f"symlink directory refused in existing payload: {d!r}")
            for fn in filenames:
                src_f = os.path.join(dirpath, fn)
                st = os.lstat(src_f)
                if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"non-regular file refused in existing payload: {fn!r}")
                dst_f = os.path.join(target_dir, fn)
                mode = 0o755 if (st.st_mode & 0o111) else 0o644
                rfd = os.open(src_f, rflags)
                try:
                    wfd = os.open(dst_f, wflags, 0o600)
                    try:
                        with os.fdopen(rfd, "rb") as rf, os.fdopen(wfd, "wb") as wf:
                            rfd = None
                            wfd = None
                            shutil.copyfileobj(rf, wf, fetch.MiB)
                            wf.flush()
                            os.fchmod(wf.fileno(), mode)
                    except BaseException:
                        if wfd is not None:
                            os.close(wfd)
                        raise
                finally:
                    if rfd is not None:
                        os.close(rfd)

    @staticmethod
    def _fsync_tree(root_dir):
        dirs = [root_dir]
        for dirpath, dirnames, filenames in os.walk(root_dir, followlinks=False):
            for d in dirnames:
                dirs.append(os.path.join(dirpath, d))
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                if not os.path.islink(fp):
                    validate._fsync_path(fp)
        for d in sorted(dirs, reverse=True):
            fsync_dir(d)

    def _commit_staged_payload(self, gid, stage_dir, required_files, *, on_commit=None):
        """Fsync stage_dir, re-verify record & live tree under self.sup.lock, and
        atomically swap stage_dir -> root/payload so uninstalled games never
        resurrect and failed drops never corrupt an existing payload."""
        self._fsync_tree(stage_dir)
        check = portmaster.check_byod_assets(stage_dir, required_files)
        backup_dir = None
        swapped = False
        with self.sup.lock:
            rec = self.games.get(gid)
            if rec is None:
                shutil.rmtree(stage_dir, ignore_errors=True)
                return None, {"ok": False, "error": "no_such_game", "detail": "Game was removed before commit"}
            if self.sup.running_game_id() == gid:
                shutil.rmtree(stage_dir, ignore_errors=True)
                return None, {"ok": False, "error": "running", "detail": "quit the game first"}
            cart_dir = self.cart(gid)
            payload_dir = os.path.join(cart_dir, "payload")
            if os.path.islink(cart_dir) or os.path.islink(payload_dir) or not os.path.isdir(payload_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
                return None, {"ok": False, "error": "not_installed", "detail": "PortMaster wrapper was uninstalled"}
            backup_dir = os.path.join(cart_dir, f"payload.old-{time.time_ns()}")
            try:
                os.rename(payload_dir, backup_dir)
                try:
                    os.rename(stage_dir, payload_dir)
                    swapped = True
                except OSError:
                    try:
                        os.rename(backup_dir, payload_dir)
                    except OSError:
                        pass
                    raise
                self.writer.dirty(cart_dir)
            except OSError as e:
                if not swapped and os.path.lexists(stage_dir):
                    shutil.rmtree(stage_dir, ignore_errors=True)
                return None, {"ok": False, "error": "io_error", "detail": str(e)}
            if on_commit is not None:
                on_commit(rec, check)
            state_now = rec["state"]
            self.write(rec)
            self.changed(gid)

        # fsync parent cart dir & delete old payload backup off self.sup.lock
        try:
            fsync_dir(self.cart(gid))
        except OSError:
            pass
        if backup_dir and os.path.lexists(backup_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)
        return (state_now, check), None

    def _install_portmaster_data(self, gid, paths):
        with self.sup.lock:
            rec = self.games.get(gid)
            if not rec:
                return {"ok": False, "error": "no_such_game", "detail": "No such game"}
            if self.sup.running_game_id() == gid:
                return {"ok": False, "error": "running", "detail": "quit the game first"}
            if rec.get("runtime") != "couchmix-portmaster":
                return {"ok": False, "error": "not_portmaster", "detail": "Target game is not a PortMaster port."}
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            cart_dir = self.cart(gid)
            payload_dir = os.path.join(cart_dir, "payload")
            if os.path.islink(cart_dir) or os.path.islink(payload_dir) or not os.path.isdir(payload_dir):
                return {"ok": False, "error": "not_installed", "detail": "Install the PortMaster wrapper first."}
            required_files = list(src.get("required_files") or rec.get("byod_missing") or [])
            prog_path = str(((rec.get("validation") or {}).get("program") or {}).get("path") or "")

        if not isinstance(paths, (list, tuple)) or not paths:
            return {"ok": False, "error": "bad_request", "detail": "paths must be a non-empty list"}

        if prog_path.startswith("payload/"):
            entry_rel_fold = prog_path[len("payload/"):].replace("\\", "/").lstrip("/").casefold()
        else:
            entry_rel_fold = prog_path.replace("\\", "/").lstrip("/").casefold()
        req_fold = {
            str(r).replace("\\", "/").lstrip("/").casefold()
            for r in required_files
            if isinstance(r, str) and r.strip()
        }

        def is_protected_rel(dest_rel):
            norm_fold = str(dest_rel or "").replace("\\", "/").lstrip("/").casefold()
            if norm_fold in req_fold:
                return False
            if entry_rel_fold and norm_fold == entry_rel_fold:
                return True
            base_fold = os.path.basename(norm_fold)
            return base_fold.endswith(".sh") or base_fold == "port.json"

        max_bytes = mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"]
        zip_caps = {**self.sup.caps, "entry_bytes": max(self.sup.caps.get("entry_bytes", 0), max_bytes)}
        stage_dir = os.path.join(cart_dir, f"payload.part-{secrets.token_hex(4)}")

        def fail_stage(err_obj):
            if os.path.lexists(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            return err_obj

        try:
            self._copy_payload_tree_nofollow(payload_dir, stage_dir)
        except (ValueError, OSError) as e:
            return fail_stage({"ok": False, "error": "install_data_failed", "detail": str(e)})

        stage_real = os.path.realpath(stage_dir)
        written_total = du(stage_dir)

        def write_stream(rf, dest, mode=0o644):
            nonlocal written_total
            prev_size = 0
            try:
                st_prev = os.lstat(dest)
                if stat.S_ISREG(st_prev.st_mode):
                    prev_size = st_prev.st_size
            except OSError:
                prev_size = 0
            written_total = max(0, written_total - prev_size)
            if written_total > max_bytes:
                raise ValueError("supplied game data exceeds PortMaster size cap")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(dest, flags, 0o600)
            try:
                with os.fdopen(fd, "wb") as wf:
                    while True:
                        chunk = rf.read(fetch.MiB)
                        if not chunk:
                            break
                        written_total += len(chunk)
                        if written_total > max_bytes:
                            raise ValueError("supplied game data exceeds PortMaster size cap")
                        wf.write(chunk)
                    wf.flush()
                    os.fchmod(wf.fileno(), mode)
                    os.fsync(wf.fileno())
            except BaseException:
                unlink(dest)
                raise

        try:
            for raw_path in paths:
                if not isinstance(raw_path, str) or not raw_path:
                    return fail_stage({"ok": False, "error": "bad_path", "detail": "invalid file path"})
                if os.path.islink(raw_path) or not os.path.isfile(raw_path):
                    return fail_stage({"ok": False, "error": "bad_path", "detail": f"refused missing or symlink file: {os.path.basename(raw_path)}"})
                if raw_path.lower().endswith(".zip"):
                    zsrc = validate._File(raw_path)
                    try:
                        z, _, unpacked_total = validate._check_zip(zsrc, zip_caps)
                    except validate.Refused as r:
                        return fail_stage({"ok": False, "error": r.reason, "detail": r.detail})
                    try:
                        zfiles, _ = validate._check_tree(z.infolist())
                        planned = []
                        overwrite_bytes = 0
                        seen_overwrite = set()
                        for p in sorted(zfiles):
                            if p.lower().startswith("__macosx/") or os.path.basename(p) == ".DS_Store":
                                continue
                            dest_rel = self._resolve_byod_rel(p, required_files)
                            if not dest_rel:
                                return fail_stage({"ok": False, "error": "bad_tree", "detail": f"disallowed path {p!r}"})
                            if is_protected_rel(dest_rel):
                                return fail_stage({"ok": False, "error": "protected_file", "detail": f"refused overwriting protected port file: {dest_rel!r}"})
                            dest_preview, _ = self._safe_byod_dest(stage_dir, stage_real, dest_rel)
                            if dest_preview not in seen_overwrite:
                                seen_overwrite.add(dest_preview)
                                try:
                                    st_cur = os.lstat(dest_preview)
                                    if stat.S_ISREG(st_cur.st_mode):
                                        overwrite_bytes += st_cur.st_size
                                except OSError:
                                    pass
                            planned.append((p, dest_rel))
                        if max(0, written_total - overwrite_bytes) + unpacked_total > max_bytes:
                            return fail_stage({"ok": False, "error": "too_large", "detail": "archive exceeds PortMaster size cap"})
                        validate._inflate_all(z)
                        for p, dest_rel in planned:
                            dest, _parent = self._safe_byod_dest(stage_dir, stage_real, dest_rel)
                            info = zfiles[p]
                            mode = 0o755 if ((info.external_attr >> 16) & 0o111) else 0o644
                            with z.open(info) as rf:
                                write_stream(rf, dest, mode=mode)
                    except validate.Refused as r:
                        return fail_stage({"ok": False, "error": r.reason, "detail": r.detail})
                    finally:
                        z.close()
                else:
                    base = os.path.basename(raw_path)
                    if not base or base in (".", "..") or base.startswith(".") or "\0" in base:
                        return fail_stage({"ok": False, "error": "bad_filename", "detail": f"disallowed filename {base!r}"})
                    dest_rel = self._resolve_byod_rel(base, required_files)
                    if not dest_rel:
                        return fail_stage({"ok": False, "error": "bad_filename", "detail": f"disallowed path {base!r}"})
                    if is_protected_rel(dest_rel):
                        return fail_stage({"ok": False, "error": "protected_file", "detail": f"refused overwriting protected port file: {dest_rel!r}"})
                    dest, _parent = self._safe_byod_dest(stage_dir, stage_real, dest_rel)
                    with open(raw_path, "rb") as rf:
                        write_stream(rf, dest, mode=0o644)
        except (ValueError, OSError) as e:
            return fail_stage({"ok": False, "error": "install_data_failed", "detail": str(e)})

        def _apply_byod_record(rec_inner, check_inner):
            src_inner = rec_inner.get("source")
            if isinstance(src_inner, dict):
                src_inner["byod_supplied"] = True
            if check_inner["ready"]:
                rec_inner["state"] = "installed"
                rec_inner["byod_missing"] = []
            else:
                rec_inner["state"] = "needs_data"
                rec_inner["byod_missing"] = list(check_inner["missing"])
            self.sup.events.write(
                "portmaster_byod_updated",
                id=gid,
                state=rec_inner["state"],
                missing=check_inner["missing"],
            )

        committed, err = self._commit_staged_payload(gid, stage_dir, required_files, on_commit=_apply_byod_record)
        if err is not None:
            return err
        state_now, check = committed
        return {
            "ok": True,
            "id": gid,
            "state": state_now,
            "ready": check["ready"],
            "present": check["present"],
            "missing": check["missing"],
            "missing_files": check["missing"],
        }

    def cmd_portmaster_install_data(self, msg, reply=None):
        gid = msg.get("id")
        paths = msg.get("paths")
        if not isinstance(gid, str) or not gid:
            return {"ok": False, "error": "bad_request", "detail": "id is required"}
        if not isinstance(paths, list) or not paths:
            return {"ok": False, "error": "bad_request", "detail": "paths must be a non-empty list"}

        def work():
            try:
                res = self._install_portmaster_data(gid, paths)
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("portmaster_install_data_failed", id=gid, error=str(e))
                res = {"ok": False, "error": "internal_error", "detail": str(e)}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="portmaster-byod").start()
        return None

    def _on_lan_drop_change(self, st):
        self.sup.events.write(
            "lan_drop",
            active=st.get("active"),
            port=st.get("port"),
            target_game_id=st.get("target_game_id"),
            drops_count=len(st.get("drops") or ()),
        )
        self.sup.broadcast({"event": "lan_drop", **st})

    def _fetch_lan_drop_cover_async(self, gid, cover_url):
        def _bg():
            if self.closing:
                return
            try:
                cpath = self._fetch_catalog_cover("landrop", gid, cover_url)
                if not cpath or self.closing:
                    return
                with self.sup.lock:
                    rec = self.games.get(gid)
                    if rec is not None and not rec.get("cover_file"):
                        rec["cover_file"] = cpath
                        self.write(rec)
                        self.changed(gid)
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=_bg, daemon=True, name=f"landrop-cover-{gid[:8]}").start()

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
        sha = ident.get("sha256") or ""
        if len(sha) < 16:
            return {"ok": False, "error": "bad_hash", "detail": "Missing file hash"}
        ident_uri = f"landrop://{sha[:16]}"
        gid = urls.game_id(ident_uri)
        fname = os.path.basename(staged_path)
        staged_size = int(ident.get("size") or os.path.getsize(staged_path))

        created_new_record = False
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
                self.games[gid] = rec
                self.write(rec)
                created_new_record = True
        if created_new_record:
            self.writer.flush(timeout=5.0)

        pacer = self._make_local_pacer()
        root_part = os.path.join(self.dir(gid), f"root.part-{secrets.token_hex(4)}")
        try:
            if ident.get("runtime") == "couchmix-1" and not ident.get("wrapped_zip"):
                res = validate.validate(staged_path, url=ident_uri, caps=self.sup.caps, progress=pacer)
                if not res["ok"]:
                    if created_new_record:
                        with self.sup.lock:
                            if self.games.get(gid, {}).get("state") == "not_installed":
                                self.games.pop(gid, None)
                                unlink(self.record_path(gid))
                    return {"ok": False, "error": res["reason"] or "invalid_cart", "detail": res["detail"]}
                validate.extract(staged_path, root_part, progress=pacer)
            else:
                res = fetch.wrap_local_payload(
                    staged_path,
                    root_part,
                    identity_url=ident_uri,
                    filename=fname,
                    source={
                        "kind": "lan_drop",
                        "runtime": ident.get("runtime"),
                        "adapter": ident.get("adapter"),
                        "filename": fname,
                        "godot_extract": ident.get("runtime") == "couchmix-godot" and bool(ident.get("wrapped_zip")),
                    },
                    game_meta={
                        "name": ident.get("title") or fname,
                        "creator": ident.get("creator"),
                        "players": ident.get("players") or 1,
                        "keymap": ident.get("keymap"),
                    },
                    caps=self.sup.caps,
                    reserve_bytes=self.sup.args.download_reserve,
                    allow_web=True,
                    scratch_dir=self.downloads,
                    scratch_id=gid,
                    progress=pacer,
                    move_src=True,
                )

            now = time.time()
            now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
            source_rec = {
                "kind": "lan_drop",
                "sha256": sha,
                "filename": fname,
                "runtime": res.get("runtime") or ident.get("runtime"),
                "adapter": (res.get("meta") or {}).get("adapter") or ident.get("adapter"),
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
            fetch.write_json_atomic(inst_new, installed_payload, sync=True)
            old_backup = None
            with self.sup.lock:
                rec = self.games.get(gid)
                if rec is None:
                    # Game was removed while wrapping: never resurrect a deleted tile.
                    unlink(inst_new)
                    shutil.rmtree(root_part, ignore_errors=True)
                    return {"ok": False, "error": "no_such_game", "detail": "Game was removed before commit"}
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
                    partial=None,
                    byod_missing=[],
                )
                self.write(rec)
                self.sup.events.write("lan_drop_installed", id=gid, runtime=rec.get("runtime"),
                                      adapter=rec.get("adapter"), title=rec.get("name"))
                self.changed(gid)
            fsync_dir(self.dir(gid))
            if old_backup and os.path.lexists(old_backup):
                shutil.rmtree(old_backup, ignore_errors=True)
        except (fetch.Fail, validate.Refused) as e:
            if os.path.lexists(root_part):
                shutil.rmtree(root_part, ignore_errors=True)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid, {}).get("state") == "not_installed":
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            return {"ok": False, "error": getattr(e, "kind", None) or getattr(e, "reason", "invalid_cart"), "detail": e.detail}
        except OSError as e:
            if os.path.lexists(root_part):
                shutil.rmtree(root_part, ignore_errors=True)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid, {}).get("state") == "not_installed":
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            return {"ok": False, "error": "io_error", "detail": str(e)}
        finally:
            unlink(staged_path)

        if ident.get("cover_url"):
            self._fetch_lan_drop_cover_async(gid, ident["cover_url"])

        return {"ok": True, "id": gid, "game_id": gid, "status": "installed", "duplicate": False}

    def _on_lan_drop_byod(self, target_gid, staged_paths):
        res = self._install_portmaster_data(target_gid, staged_paths)
        for p in staged_paths:
            unlink(p)
        if not res.get("ok"):
            raise RuntimeError(res.get("detail") or res.get("error") or "Failed to install PortMaster data")
        return res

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

    def _stop_lan_drop_if(self, srv):
        with self._lan_drop_lock:
            if self._lan_drop_server is not srv:
                return
            self._lan_drop_server = None
        staging_dir = srv.staging_dir
        try:
            srv.stop()
        finally:
            if staging_dir:
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _stop_gog_companion(self):
        with self._lan_drop_lock:
            srv = self._lan_drop_server
            if srv is None or getattr(srv, "auth_mode", None) != "gog":
                return False
        return self.stop_lan_drop()

    def _start_auth_companion(self, auth_mode, pid, *, auth_url=None, bind_host=None, port=0,
                              idle_timeout_s=lan_drop.DEFAULT_IDLE_TIMEOUT_S):
        """Start a token-gated LanDropServer in companion auth mode ('retroachievements' or 'gog')."""
        if auth_mode not in ("retroachievements", "gog"):
            raise ValueError(f"unsupported auth_mode: {auth_mode!r}")
        bind = bind_host or getattr(self.sup.args, "lan_drop_bind_host", None) or "0.0.0.0"
        self.stop_lan_drop()
        staging_dir = os.path.join(self.caches_root, "lan-drop-staging", secrets.token_hex(6))
        srv_holder = [None]

        def on_auth_submit(mode, payload):
            if mode == "retroachievements":
                username = str(payload.get("username") or "").strip()
                token = str(payload.get("token") or payload.get("api_key") or "").strip()
                try:
                    st_ra = self.ra_client.login(pid, username, token=token)
                except retroachievements.RetroAchievementsError as e:
                    return {"ok": False, "error": e.code, "detail": retroachievements.redact(e.detail)}
                self.sup.events.write("ra_login", profile=pid, username=st_ra["username"])
                self.sup.broadcast({
                    "event": "ra_auth",
                    "state": "linked",
                    "linked": True,
                    "profile": pid,
                    "username": st_ra["username"],
                })
                self.sup.broadcast({
                    "event": "lan_drop_auth",
                    "auth_mode": "retroachievements",
                    "ok": True,
                    "profile": pid,
                    "username": st_ra["username"],
                })
                if srv_holder[0] is not None:
                    threading.Timer(0.15, self._stop_lan_drop_if, args=(srv_holder[0],)).start()
                return {"ok": True, "username": st_ra["username"]}

            if mode == "gog":
                code_or_url = payload.get("redirect_url") or payload.get("code") or ""
                state = payload.get("state")
                try:
                    st_gog = self.gog_client.complete_auth(pid, str(code_or_url), state=state)
                except gog.GogError as e:
                    return {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
                uname = st_gog.get("username")
                self.sup.events.write("gog_auth_linked", profile=pid, username=uname)
                self.sup.broadcast({
                    "event": "gog_auth",
                    "state": "authorized",
                    "linked": True,
                    "profile": pid,
                    "username": uname,
                })
                self.sup.broadcast({
                    "event": "lan_drop_auth",
                    "auth_mode": "gog",
                    "ok": True,
                    "profile": pid,
                    "username": uname,
                })
                if srv_holder[0] is not None:
                    threading.Timer(0.15, self._stop_lan_drop_if, args=(srv_holder[0],)).start()
                return {"ok": True, "username": uname}

            return {"ok": False, "error": "bad_auth_mode", "detail": f"Unsupported auth mode: {mode!r}"}

        srv = lan_drop.LanDropServer(
            staging_dir=staging_dir,
            bind_host=bind,
            port=port,
            idle_timeout_s=idle_timeout_s,
            on_change=self._on_lan_drop_change,
            auth_mode=auth_mode,
            auth_url=auth_url,
            on_auth_submit=on_auth_submit,
        )
        srv_holder[0] = srv
        try:
            st = srv.start()
        except BaseException:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise
        with self._lan_drop_lock:
            self._lan_drop_server = srv
        return st, srv

    def cmd_lan_drop_start(self, msg, reply=None):
        auth_mode = msg.get("auth_mode")
        bind_host = msg.get("bind_host") or getattr(self.sup.args, "lan_drop_bind_host", None) or "0.0.0.0"
        port = msg.get("port", 0)
        idle_timeout_s = msg.get("idle_timeout_s", lan_drop.DEFAULT_IDLE_TIMEOUT_S)
        max_upload_bytes = msg.get("max_upload_bytes", lan_drop.DEFAULT_MAX_UPLOAD_BYTES)

        if auth_mode is not None:
            auth_mode = str(auth_mode).strip().lower()
            if auth_mode not in ("retroachievements", "gog"):
                return {"ok": False, "error": "bad_auth_mode", "detail": f"Unsupported auth_mode: {auth_mode!r}"}
            pid = msg.get("profile") or self.active
            if not self.profile(pid):
                return self.no_such_profile()
            auth_url = msg.get("auth_url")
            gog_auth = None
            if auth_mode == "gog":
                try:
                    gog_auth = self.gog_client.start_auth(pid, redirect_uri=msg.get("redirect_uri"))
                    auth_url = gog_auth["auth_url"]
                except gog.GogError as e:
                    return {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
            try:
                st, srv = self._start_auth_companion(
                    auth_mode,
                    pid,
                    auth_url=auth_url,
                    bind_host=bind_host,
                    port=port,
                    idle_timeout_s=idle_timeout_s,
                )
            except (ValueError, OSError, RuntimeError) as e:
                return {"ok": False, "error": "lan_drop_start_failed", "detail": str(e)}
            out = {
                "ok": True,
                **st,
                "companion_url": st["url"],
                "lan_url": st["url"],
                "token_hint": (srv.token or "")[:6],
            }
            if gog_auth is not None:
                out["auth_url"] = gog_auth["auth_url"]
                out["verification_uri"] = gog_auth["auth_url"]
            return out

        target_game_id = msg.get("target_game_id") or None
        target_name = None
        required_files = []
        present_files = []
        missing_files = []
        byod_instructions = ""
        if target_game_id is not None:
            rec = self.games.get(target_game_id)
            if not rec:
                return {"ok": False, "error": "no_such_game", "detail": "Target game not found"}
            if rec.get("runtime") != "couchmix-portmaster":
                return {"ok": False, "error": "not_portmaster", "detail": "Target game is not a PortMaster port."}
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            target_name = rec.get("name") or target_game_id
            required_files = list(src.get("required_files") or rec.get("byod_missing") or [])
            if src.get("required_files"):
                byod = self._check_portmaster_byod(target_game_id, rec)
                present_files = list(byod["present"])
                missing_files = list(byod["missing"])
            else:
                missing_files = list(required_files)
            byod_instructions = str(rec.get("byod_instructions") or src.get("byod_instructions") or "")

        self.stop_lan_drop()
        if target_game_id is not None and target_game_id not in self.games:
            return {"ok": False, "error": "no_such_game", "detail": "Target game not found"}
        staging_dir = os.path.join(self.caches_root, "lan-drop-staging", secrets.token_hex(6))
        srv = lan_drop.LanDropServer(
            staging_dir=staging_dir,
            bind_host=bind_host,
            port=port,
            max_upload_bytes=max_upload_bytes,
            idle_timeout_s=idle_timeout_s,
            on_drop=self._on_lan_drop_file,
            on_byod_drop=self._on_lan_drop_byod,
            on_change=self._on_lan_drop_change,
            target_game_id=target_game_id,
            target_name=target_name,
            required_files=required_files,
            present_files=present_files,
            missing_files=missing_files,
            byod_instructions=byod_instructions,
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
                "target_game_id": None,
                "target_name": None,
                "required_files": [],
                "present_files": [],
                "missing_files": [],
                "byod_instructions": "",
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
            "target_game_id": None,
            "target_name": None,
            "required_files": [],
            "present_files": [],
            "missing_files": [],
            "byod_instructions": "",
            "drops": [],
        }

    # ── Wave 3 & Wave 4: RetroAchievements, GOG & Streaming (milestone 024) ──

    # ── RetroAchievements ──
    def cmd_ra_status(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        st = self.ra_client.status(pid)
        return {"ok": True, **st}

    def cmd_ra_login(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        username = msg.get("username")
        token = msg.get("token")
        password = msg.get("password")

        def work():
            try:
                if token is not None and str(token).strip():
                    st = self.ra_client.login(pid, username, token=str(token).strip())
                elif password is not None and str(password):
                    st = self.ra_client.login(pid, username, str(password))
                else:
                    res = {
                        "ok": False,
                        "error": "bad_credentials",
                        "detail": "RetroAchievements password or token is required",
                    }
                    if reply:
                        reply(res)
                    return res
                self.sup.events.write("ra_login", profile=pid, username=st["username"])
                self.sup.broadcast({
                    "event": "ra_auth",
                    "state": "linked",
                    "linked": True,
                    "profile": pid,
                    "username": st["username"],
                })
                res = {
                    "ok": True,
                    "linked": True,
                    "username": st["username"],
                    "profile": pid,
                }
            except retroachievements.RetroAchievementsError as e:
                res = {"ok": False, "error": e.code, "detail": retroachievements.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = retroachievements.redact(str(e))
                self.sup.events.write("ra_cmd_failed", cmd="ra_login", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="ra-login").start()
        return None

    def cmd_ra_sign_out(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()

        def work():
            try:
                self.ra_client.sign_out(pid)
                with self.sup.lock:
                    self.sup.events.write("ra_sign_out", profile=pid)
                    self.sup.broadcast({
                        "event": "ra_auth",
                        "state": "signed_out",
                        "linked": False,
                        "profile": pid,
                    })
                res = {"ok": True, "linked": False, "profile": pid, "username": None}
            except Exception as e:  # noqa: BLE001
                err_txt = retroachievements.redact(str(e))
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="ra-sign-out").start()
        return None

    def _resolve_ra_game_id(self, gid, pid, *, force=False):
        with self.sup.lock:
            rec = self.games.get(gid)
            if not rec:
                return None, None
            runtime = rec.get("runtime")
            adapter = rec.get("adapter")
            state = rec.get("state")
            prog_path = ((rec.get("validation") or {}).get("program") or {}).get("path")
            root_dir = self.cart(gid)

        if runtime != "couchmix-libretro" or state != "installed":
            return None, None

        if not force:
            bound = self.ra_client._lookup_bound_game(pid, gid)
            if bound is not None:
                return bound, None

        if not prog_path:
            try:
                with open(os.path.join(root_dir, "manifest.json"), "r", encoding="utf-8") as f:
                    man_raw = json.load(f)
                prog_path = man_raw.get("payload")
                if not adapter:
                    adapter = man_raw.get("adapter")
            except (OSError, ValueError):
                return None, None

        if not isinstance(prog_path, str) or not mf.path_inside(prog_path) or not adapter:
            return None, None

        full_path = os.path.join(root_dir, *prog_path.split("/"))
        if os.path.islink(full_path) or not os.path.isfile(full_path):
            return None, None

        rom_hash = retroachievements.hash_rom_for_ra(full_path, adapter)
        if not rom_hash:
            return None, None

        ra_gid = self.ra_client.identify_game(rom_hash, force=force)
        if ra_gid is not None:
            self.ra_client.bind_game(pid, gid, ra_gid)
        return ra_gid, rom_hash

    def cmd_ra_game_progress(self, msg, reply=None):
        gid = msg.get("id")
        pid = msg.get("profile") or self.active
        force = bool(msg.get("force"))
        explicit_ra_id = msg.get("ra_game_id")
        if not self.profile(pid):
            return self.no_such_profile()
        if not isinstance(gid, str) or gid not in self.games:
            return {"ok": False, "error": "no_such_game", "detail": "No such game"}

        def work():
            try:
                ra_gid = None
                if explicit_ra_id is not None:
                    try:
                        cand = int(explicit_ra_id)
                        if cand > 0:
                            ra_gid = cand
                            self.ra_client.bind_game(pid, gid, ra_gid)
                    except (TypeError, ValueError):
                        pass
                if ra_gid is None:
                    ra_gid, _ = self._resolve_ra_game_id(gid, pid, force=force)
                if ra_gid is None:
                    res = {
                        "ok": True,
                        "id": gid,
                        "ra_game_id": None,
                        "unlocked_count": 0,
                        "total_count": 0,
                        "unlocked_points": 0,
                        "total_points": 0,
                        "achievements": [],
                    }
                elif self.ra_accounts.load(pid) is None:
                    res = {
                        "ok": True,
                        "id": gid,
                        "linked": False,
                        "ra_game_id": ra_gid,
                        "unlocked_count": 0,
                        "total_count": 0,
                        "unlocked_points": 0,
                        "total_points": 0,
                        "achievements": [],
                    }
                else:
                    if force:
                        try:
                            self.ra_client.fetch_game_data(pid, ra_gid, force=True)
                        except retroachievements.RetroAchievementsError as e:
                            if e.code != "network_error":
                                raise
                    prog = self.ra_client.get_profile_progress(pid, gid, ra_game_id=ra_gid)
                    res = {"ok": True, "id": gid, **prog}
            except retroachievements.RetroAchievementsError as e:
                res = {"ok": False, "error": e.code, "detail": retroachievements.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = retroachievements.redact(str(e))
                self.sup.events.write("ra_cmd_failed", cmd="ra_game_progress", id=gid, error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="ra-progress").start()
        return None

    def evaluate_ra_snapshot(self, gid, mem_bytes, profile_id=None, *, hardcore=False, ra_game_id=None):
        """Evaluate RAM bytes against locked RetroAchievements for gid and broadcast
        `achievement_unlocked` events to launcher clients for each newly unlocked achievement."""
        pid = profile_id or self.active
        if not self.profile(pid):
            return []
        if self.ra_accounts.load(pid) is None:
            return []
        ragid = int(ra_game_id) if ra_game_id is not None else self.ra_client._lookup_bound_game(pid, gid)
        if ragid is None:
            ragid, _ = self._resolve_ra_game_id(gid, pid)
        if ragid is None:
            return []
        events = self.ra_client.evaluate_ram_snapshot(pid, gid, ragid, mem_bytes, hardcore=hardcore)
        out = []
        for ev in events:
            ach = ev.get("achievement") or {}
            bcast = {
                "event": "achievement_unlocked",
                "profile": pid,
                "game_id": str(gid),
                "achievement": {
                    "id": ach.get("id"),
                    "title": ach.get("title"),
                    "description": ach.get("description"),
                    "points": ach.get("points"),
                    "badge_url": ach.get("badge_url"),
                    "hardcore": bool(ach.get("hardcore", hardcore)),
                },
            }
            self.sup.events.write(
                "achievement_unlocked",
                profile=pid,
                game_id=str(gid),
                ra_game_id=ragid,
                achievement_id=bcast["achievement"]["id"],
                title=bcast["achievement"]["title"],
                points=bcast["achievement"]["points"],
                queued=bool(ev.get("queued")),
            )
            self.sup.broadcast(bcast)
            out.append(bcast)
        return out

    # ── GOG Curated Native Recipes ──
    def cmd_gog_status(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        st = self.gog_client.status(pid)
        return {"ok": True, **st}

    def cmd_gog_auth_start(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        code = msg.get("code")
        state = msg.get("state")
        redirect_uri = msg.get("redirect_uri")
        bind_host = msg.get("bind_host")
        port = msg.get("port", 0)

        def work():
            try:
                if code is not None and str(code).strip():
                    st = self.gog_client.complete_auth(pid, str(code).strip(), state=state)
                    self._stop_gog_companion()
                    self.sup.events.write("gog_auth_linked", profile=pid, username=st.get("username"))
                    self.sup.broadcast({
                        "event": "gog_auth",
                        "state": "authorized",
                        "linked": True,
                        "profile": pid,
                        "username": st.get("username"),
                    })
                    res = {"ok": True, **st}
                else:
                    auth = self.gog_client.start_auth(pid, redirect_uri=redirect_uri)
                    companion_url = ""
                    try:
                        comp_st, _srv = self._start_auth_companion(
                            "gog",
                            pid,
                            auth_url=auth["auth_url"],
                            bind_host=bind_host,
                            port=port,
                        )
                        companion_url = comp_st.get("url") or ""
                    except (ValueError, OSError, RuntimeError):
                        companion_url = ""
                    auth_out = dict(auth)
                    if companion_url:
                        auth_out["companion_url"] = companion_url
                        auth_out["lan_url"] = companion_url
                    self.sup.events.write("gog_auth_started", profile=pid)
                    bcast = {
                        "event": "gog_auth",
                        "state": "pending",
                        "profile": pid,
                        "auth_url": auth["auth_url"],
                        "verification_uri": auth["auth_url"],
                        "verification_uri_complete": auth["auth_url"],
                    }
                    if companion_url:
                        bcast["companion_url"] = companion_url
                        bcast["lan_url"] = companion_url
                    self.sup.broadcast(bcast)
                    res = {"ok": True, "auth": auth_out, **auth_out}
            except gog.GogError as e:
                res = {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = gog.redact(str(e))
                self.sup.events.write("gog_cmd_failed", cmd="gog_auth_start", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="gog-auth").start()
        return None

    def cmd_gog_auth_cancel(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        self._stop_gog_companion()
        res = self.gog_client.cancel_auth(pid)
        self.sup.broadcast({"event": "gog_auth", "state": "cancelled", "profile": pid})
        return {"ok": True, "profile": pid, "cancelled": bool(res.get("cancelled", False))}

    def cmd_gog_sign_out(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()

        def work():
            try:
                self._stop_gog_companion()
                self.gog_client.sign_out(pid)
                with self.sup.lock:
                    self.sup.events.write("gog_sign_out", profile=pid)
                    self.sup.broadcast({"event": "gog_auth", "state": "signed_out", "profile": pid})
                res = {"ok": True, "linked": False, "profile": pid, "username": None}
            except Exception as e:  # noqa: BLE001
                err_txt = gog.redact(str(e))
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="gog-sign-out").start()
        return None

    def cmd_gog_library(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        force = bool(msg.get("force"))

        def work():
            try:
                linked = self.gog_accounts.load(pid) is not None
                raw_games = self.gog_client.list_ready_games(pid, force=force)
                with self.sup.lock:
                    snap = {gid: dict(r) for gid, r in self.games.items()}
                games_out = []
                for g in raw_games:
                    out = dict(g)
                    rec = snap.get(out["id"])
                    if rec is not None:
                        out["installed"] = rec.get("state") == "installed"
                        out["state"] = rec.get("state")
                        out["game_id"] = rec["id"]
                    else:
                        out["installed"] = False
                        out["state"] = None
                        out["game_id"] = None
                    if out.get("recipe_kind") == "portmaster_bridge" and out.get("target_port_slug"):
                        pm_gid = urls.game_id(f"portmaster://{out['target_port_slug']}")
                        pm_rec = snap.get(pm_gid)
                        if pm_rec is not None:
                            out["bridge_target_id"] = pm_gid
                            out["bridge_target_state"] = pm_rec.get("state")
                            if not out["game_id"]:
                                out["game_id"] = pm_gid
                                out["state"] = pm_rec.get("state")
                                out["installed"] = pm_rec.get("state") == "installed"
                    games_out.append(out)
                res = {"ok": True, "profile": pid, "linked": linked, "games": games_out}
            except gog.GogError as e:
                res = {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = gog.redact(str(e))
                self.sup.events.write("gog_cmd_failed", cmd="gog_library", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="gog-library").start()
        return None

    def _download_gog_bridge_archive(self, dl_url, dest_path, *, token=None, max_bytes=None):
        norm_url = urls.normalize(dl_url)
        headers = {"User-Agent": gog.USER_AGENT, "Accept": "*/*"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(norm_url, headers=headers, method="GET")
        opener = fetch.build_opener([], allow_private=self.gog_client.allow_private)
        cap = max_bytes or mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"]
        written = 0
        try:
            with opener.open(req, timeout=self.gog_client.timeout) as resp, open(dest_path, "wb") as out:
                while True:
                    chunk = resp.read(fetch.CHUNK)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > cap:
                        raise gog.GogError("archive_too_large", "GOG bridge download exceeds size cap")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
        except gog.GogError:
            unlink(dest_path)
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException, fetch.Fail) as e:
            unlink(dest_path)
            raise gog.GogError("download_failed", gog.redact(f"GOG download failed ({e})")) from None

    def _bridge_gog_to_portmaster(self, pm_gid, prod_id, recipe, archive_path):
        with self.sup.lock:
            pm_rec = self.games.get(pm_gid)
            if not pm_rec:
                return {"ok": False, "error": "no_such_game", "detail": "PortMaster target game not found"}
            if self.sup.running_game_id() == pm_gid:
                return {"ok": False, "error": "running", "detail": "quit the game first"}
            if pm_rec.get("runtime") != "couchmix-portmaster":
                return {"ok": False, "error": "not_portmaster", "detail": "Target game is not a PortMaster port."}
            src = pm_rec.get("source") if isinstance(pm_rec.get("source"), dict) else {}
            cart_dir = self.cart(pm_gid)
            payload_dir = os.path.join(cart_dir, "payload")
            if os.path.islink(cart_dir) or os.path.islink(payload_dir) or not os.path.isdir(payload_dir):
                return {"ok": False, "error": "not_installed", "detail": "Install the PortMaster wrapper first."}
            pm_req = list(src.get("required_files") or pm_rec.get("byod_missing") or [])
            rec_req = list(recipe.get("required_files") or [])
            required_files = list(dict.fromkeys([*pm_req, *rec_req]))

        if os.path.islink(archive_path) or not os.path.isfile(archive_path):
            return {"ok": False, "error": "bad_path", "detail": "refused missing or symlink GOG archive"}

        max_cap = mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"]
        existing_bytes = du(payload_dir)
        remaining_cap = max(0, max_cap - existing_bytes)

        # Refuse overwriting protected PortMaster launcher scripts (.sh / port.json).
        # Inspect through gog._inspect_zip_safe() first so entry counts & sizes are bounded.
        req_fold = {str(r).replace("\\", "/").lstrip("/").casefold() for r in required_files if isinstance(r, str)}
        if zipfile.is_zipfile(archive_path):
            try:
                z, validated = gog._inspect_zip_safe(archive_path, max_bytes=remaining_cap)
            except gog.GogError as e:
                return {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
            try:
                for info, rel, is_dir in validated:
                    if is_dir or not rel:
                        continue
                    base = os.path.basename(rel).casefold()
                    norm = rel.casefold()
                    if (base.endswith(".sh") or base == "port.json") and norm not in req_fold:
                        return {
                            "ok": False,
                            "error": "protected_file",
                            "detail": f"refused overwriting protected port file: {info.filename!r}",
                        }
            finally:
                z.close()
        else:
            base = os.path.basename(str(archive_path)).casefold()
            if (base.endswith(".sh") or base == "port.json") and base not in req_fold:
                return {
                    "ok": False,
                    "error": "protected_file",
                    "detail": f"refused overwriting protected port file: {base!r}",
                }

        # Atomic staging (#39/#40): copy existing payload into payload.part-<hex>, extract into it,
        # fsync, re-verify record under self.sup.lock, and atomically swap.
        stage_dir = os.path.join(cart_dir, f"payload.part-{secrets.token_hex(4)}")
        try:
            self._copy_payload_tree_nofollow(payload_dir, stage_dir)
            ext = gog.extract_gog_recipe_payload(archive_path, recipe, stage_dir, max_bytes=remaining_cap)
        except gog.GogError as e:
            if os.path.lexists(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            return {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
        except (ValueError, OSError) as e:
            if os.path.lexists(stage_dir):
                shutil.rmtree(stage_dir, ignore_errors=True)
            return {"ok": False, "error": "io_error", "detail": gog.redact(str(e))}

        # Verify no protected launcher files were introduced by Inno/Makeself extraction either
        for dirpath, _dirnames, filenames in os.walk(stage_dir, followlinks=False):
            rel_dir = os.path.relpath(dirpath, stage_dir)
            for fn in filenames:
                rel = fn if rel_dir == "." else f"{rel_dir}/{fn}"
                orig_path = os.path.join(payload_dir, *rel.split("/"))
                if os.path.exists(orig_path):
                    continue
                base = fn.casefold()
                if (base.endswith(".sh") or base == "port.json") and rel.casefold() not in req_fold:
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    return {
                        "ok": False,
                        "error": "protected_file",
                        "detail": f"refused overwriting protected port file: {rel!r}",
                    }

        def _apply_bridge_record(pm_rec_inner, check_inner):
            if check_inner["ready"]:
                pm_rec_inner["state"] = "installed"
                pm_rec_inner["byod_missing"] = []
            else:
                pm_rec_inner["state"] = "needs_data"
                pm_rec_inner["byod_missing"] = list(check_inner["missing"])
            if isinstance(pm_rec_inner.get("source"), dict):
                pm_rec_inner["source"]["gog_product_id"] = int(prod_id)
            pm_rec_inner["error"] = None
            self.sup.events.write(
                "gog_portmaster_bridged",
                id=pm_gid,
                product_id=int(prod_id),
                state=pm_rec_inner["state"],
                missing=check_inner["missing"],
            )

        committed, err = self._commit_staged_payload(
            pm_gid, stage_dir, required_files, on_commit=_apply_bridge_record
        )
        if err is not None:
            return err
        state_now, check = committed

        return {
            "ok": True,
            "id": pm_gid,
            "product_id": int(prod_id),
            "started": False,
            "bridged_portmaster": True,
            "state": state_now,
            "ready": check["ready"],
            "bridged_files": ext.get("bridged_files") or [],
            "present_files": check["present"],
            "missing_files": check["missing"],
        }

    def cmd_gog_add(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        game_hint = msg.get("game") if isinstance(msg.get("game"), dict) else {}
        raw_pid = msg.get("product_id") if msg.get("product_id") is not None else game_hint.get("product_id")
        try:
            prod_id = int(raw_pid)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_request", "detail": "product_id must be a number"}
        target_game_id = msg.get("target_game_id")
        archive_path = msg.get("archive_path")

        def work():
            try:
                info = self.gog_client.get_download_info(pid, prod_id)
                recipe = info["recipe"]
                recipe_kind = recipe["recipe_kind"]
                acct = self.gog_accounts.load(pid)
                dl_url = info.get("download_url") or game_hint.get("download_url")

                if recipe_kind == "portmaster_bridge":
                    target_slug = recipe.get("target_port_slug")
                    pm_gid = target_game_id or (urls.game_id(f"portmaster://{target_slug}") if target_slug else None)
                    with self.sup.lock:
                        pm_rec = self.games.get(pm_gid) if pm_gid else None
                    if pm_rec is None:
                        res = {
                            "ok": False,
                            "error": "portmaster_required",
                            "detail": (
                                f"Install the PortMaster wrapper for {recipe['title']} "
                                f"({target_slug}) first before bridging GOG assets."
                            ),
                            "target_port_slug": target_slug,
                            "bridged_portmaster": True,
                        }
                    elif isinstance(archive_path, str) and archive_path:
                        res = self._bridge_gog_to_portmaster(pm_gid, prod_id, recipe, archive_path)
                    else:
                        if not dl_url:
                            raise gog.GogError(
                                "no_download_url",
                                "No download URL available for this GOG game; link your GOG account first.",
                            )
                        try:
                            norm_dl = urls.normalize(dl_url)
                        except urls.BadURL as e:
                            raise gog.GogError("bad_url", e.detail) from None
                        headers = {"Authorization": f"Bearer {acct['access_token']}"} if acct else {}
                        bridge_job = {
                            "identity_url": pm_rec["normalized_url"],
                            "download_url": norm_dl,
                            "headers": headers,
                            "wrap": False,
                            "gog_bridge": True,
                            "bridge_product_id": prod_id,
                            "source": {
                                "kind": "gog",
                                "product_id": prod_id,
                                "slug": recipe["slug"],
                                "recipe_kind": "portmaster_bridge",
                                "target_port_slug": target_slug,
                                "filename": str(info.get("filename") or f"{recipe['slug']}.zip"),
                            },
                            "allow_web": False,
                            "update": False,
                        }
                        with self.sup.lock:
                            pm_now = self.games.get(pm_gid)
                            if pm_now is None:
                                res = {"ok": False, "error": "no_such_game", "detail": "PortMaster target game not found"}
                            elif pm_now.get("runtime") != "couchmix-portmaster":
                                res = {"ok": False, "error": "not_portmaster", "detail": "Target game is not a PortMaster port."}
                            else:
                                prev_state = pm_now.get("state") or "needs_data"
                                self._bridge_jobs[pm_gid] = {
                                    "prev_state": prev_state,
                                    "product_id": prod_id,
                                    "recipe": dict(recipe),
                                }
                                started = self.start_download(pm_gid, job=bridge_job, allow_update=True)
                                if not started.get("ok"):
                                    self._bridge_jobs.pop(pm_gid, None)
                                    res = {
                                        "ok": False,
                                        "error": started.get("error") or "busy",
                                        "detail": started.get("detail") or "Could not start GOG bridge download",
                                        "id": pm_gid,
                                        "product_id": prod_id,
                                        "bridged_portmaster": True,
                                        **({"busy": started["busy"]} if "busy" in started else {}),
                                    }
                                else:
                                    self.changed(pm_gid)
                                    res = {
                                        "ok": True,
                                        "id": pm_gid,
                                        "product_id": prod_id,
                                        "started": True,
                                        "bridged_portmaster": True,
                                        "state": pm_now["state"],
                                    }
                else:
                    if not dl_url:
                        raise gog.GogError(
                            "no_download_url",
                            "No download URL available for this GOG game; link your GOG account first.",
                        )
                    try:
                        norm_dl = urls.normalize(dl_url)
                    except urls.BadURL as e:
                        raise gog.GogError("bad_url", e.detail) from None

                    ident = f"gog://{prod_id}"
                    gid = urls.game_id(ident)
                    cpath = self._existing_catalog_cover("gog", str(prod_id))
                    cover_url = recipe.get("cover_url")
                    if not cpath and isinstance(cover_url, str) and cover_url.startswith(("http://", "https://")):
                        host = (urllib.parse.urlsplit(cover_url).hostname or "").lower()
                        if not self.gog_client.allow_private or host in ("127.0.0.1", "::1"):
                            try:
                                cpath = self._fetch_catalog_cover("gog", str(prod_id), cover_url)
                            except Exception:  # noqa: BLE001
                                cpath = None

                    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    source = {
                        "kind": "gog",
                        "product_id": prod_id,
                        "slug": recipe["slug"],
                        "recipe_kind": recipe_kind,
                        "target_port_slug": recipe.get("target_port_slug"),
                        "page_url": str(recipe.get("page_url") or ""),
                        "adapter": recipe["adapter"],
                        "runtime": recipe["runtime"],
                        "filename": str(info.get("filename") or f"{recipe['slug']}.zip"),
                        "updated_at": now_iso,
                    }
                    headers = {"Authorization": f"Bearer {acct['access_token']}"} if acct else {}
                    job = {
                        "identity_url": ident,
                        "download_url": norm_dl,
                        "headers": headers,
                        "wrap": True,
                        "source": source,
                        "game_meta": {
                            "name": recipe["title"],
                            "creator": recipe.get("creator"),
                            "description": recipe.get("description"),
                            "players": int(recipe.get("players") or 1),
                        },
                        "allow_web": False,
                        "update": False,
                    }
                    pending_meta = {
                        "url": source["page_url"] or ident,
                        "name": urls.display_text(str(recipe["title"]), 100),
                        "name_source": "gog",
                        "creator": urls.display_text(str(recipe["creator"]), 100) if recipe.get("creator") else None,
                        "description": urls.display_text(str(recipe["description"]), 1000) if recipe.get("description") else None,
                        "cover_file": cpath or None,
                    }
                    with self.sup.lock:
                        duplicate = gid in self.games
                        if not duplicate:
                            os.makedirs(self.dir(gid), exist_ok=True)
                            self.writer.dirty(self.root)
                            rec = self.new_record(source["page_url"] or ident, ident, gid)
                            self.games[gid] = rec
                            rec["source"] = source
                            self._apply_catalog_meta(rec, pending_meta, ident)
                            self.write(rec)
                            self.sup.events.write("game_added", id=gid, url=ident, source="gog", product_id=prod_id)
                            started = self.start_download(
                                gid, job=job, allow_update=False, pending_source=source, pending_meta=pending_meta,
                            )
                            self.changed(gid)
                        else:
                            rec = self.games[gid]
                            installed_now = rec["state"] == "installed" or self.installed_info(gid) is not None
                            if installed_now:
                                started = {"ok": False, "error": "already_installed"}
                            else:
                                rec["source"] = source
                                self._apply_catalog_meta(rec, pending_meta, ident)
                                self.write(rec)
                                started = self.start_download(
                                    gid, job=job, allow_update=False, pending_source=source, pending_meta=pending_meta,
                                )
                                self.changed(gid)
                        res = {
                            "ok": True,
                            "id": gid,
                            "product_id": prod_id,
                            "duplicate": duplicate,
                            "started": started.get("ok", False),
                            "bridged_portmaster": False,
                        }
                        if not started.get("ok"):
                            res["not_started"] = started.get("error")
                            if "busy" in started:
                                res["busy"] = started["busy"]
            except gog.GogError as e:
                res = {"ok": False, "error": e.code, "detail": gog.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = gog.redact(str(e))
                self.sup.events.write("gog_cmd_failed", cmd="gog_add", product_id=prod_id, error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="gog-add").start()
        return None

    def _pinned_moonlight_apps(self, host_uuid):
        target = str(host_uuid or "").strip().lower()
        out = {}
        for gid, rec in self.games.items():
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src.get("kind") == "moonlight" and str(src.get("host_uuid") or "").lower() == target:
                aid = src.get("app_id")
                if isinstance(aid, int) and aid > 0:
                    out[aid] = gid
        return out

    def _moonlight_env_params(self):
        fn = getattr(self.sup, "moonlight_env", None)
        if callable(fn):
            try:
                return dict(fn())
            except Exception:  # noqa: BLE001
                pass
        return {}

    def _write_moonlight_tree(self, gid, host, app_id, app_name, cover_bytes=None, cover_ext=None):
        """Atomically write library/<gid>/root.part -> root/ + installed.json."""
        gdir = self.dir(gid)
        os.makedirs(gdir, exist_ok=True)
        self.writer.dirty(self.root)
        part_dir = self.root_part(gid)
        if os.path.lexists(part_dir):
            shutil.rmtree(part_dir, ignore_errors=True)
        payload_dir = os.path.join(part_dir, "payload")
        os.makedirs(payload_dir, mode=0o755, exist_ok=True)

        cover_rel = None
        if cover_bytes:
            cover_rel = "cover.png" if cover_ext == ".png" else "cover.jpg"

        manifest_obj = {
            "couchmix": 1,
            "name": app_name,
            "runtime": "couchmix-moonlight",
            "adapter": "moonlight",
            "payload": "payload/stream.json",
            "save": {"max_bytes": 0},
        }
        if cover_rel:
            manifest_obj["cover"] = cover_rel

        stream_obj = {
            "host_uuid": host["uuid"],
            "app_id": int(app_id),
        }

        manifest_bytes = (json.dumps(manifest_obj, indent=1, sort_keys=True) + "\n").encode("utf-8")
        stream_bytes = (json.dumps(stream_obj, indent=1, sort_keys=True) + "\n").encode("utf-8")

        files_to_write = [
            (os.path.join(part_dir, "manifest.json"), manifest_bytes),
            (os.path.join(payload_dir, "stream.json"), stream_bytes),
        ]
        if cover_rel and cover_bytes:
            files_to_write.append((os.path.join(part_dir, cover_rel), cover_bytes))

        total_bytes = 0
        h = hashlib.sha256()
        for fpath, data in files_to_write:
            with open(fpath, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(fpath, 0o644)
            total_bytes += len(data)
            h.update(data)
        fsync_dir(payload_dir)
        fsync_dir(part_dir)

        digest = h.hexdigest()
        source_rec = {
            "kind": "moonlight",
            "host_uuid": host["uuid"],
            "host_name": host["name"],
            "app_id": int(app_id),
            "app_name": app_name,
            "mac": host.get("mac") or "",
        }
        validation = {
            "ok": True,
            "reason": None,
            "detail": None,
            "size": total_bytes,
            "full": True,
            "took_s": 0.0,
            "manifest": manifest_obj,
            "meta": {
                "name": app_name,
                "name_source": "manifest",
                "version": None,
                "players": 4,
                "creator": host["name"],
                "description": f"Streamed from {host['name']}",
                "cover": cover_rel,
                "notes": [],
                "runtime": "couchmix-moonlight",
                "adapter": "moonlight",
                "save_max": 0,
                "endpoints": [],
                "domains": [],
                "network_policy_hash": network_policy.policy_hash([]),
            },
            "program": {
                "exec": ["payload/stream.json"],
                "path": "payload/stream.json",
                "bytes": len(stream_bytes),
                "compressed_bytes": len(stream_bytes),
                "runtime": "couchmix-moonlight",
                "adapter": "moonlight",
            },
            "save_max": 0,
            "runtime": "couchmix-moonlight",
            "files": len(files_to_write),
            "unpacked_total": total_bytes,
        }
        installed_obj = {
            "size": total_bytes,
            "sha256": digest,
            "validation": validation,
            "source": source_rec,
            "installed_at": time.time(),
            "insecure": False,
            "redirects": [],
        }
        inst_new = self.installed_path(gid) + ".new"
        with open(inst_new, "wb") as f:
            f.write((json.dumps(installed_obj, indent=1, sort_keys=True) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

        root_dir = self.cart(gid)
        backup = None
        if os.path.lexists(root_dir):
            backup = os.path.join(gdir, f".root-old-{time.time_ns()}")
            os.rename(root_dir, backup)
        try:
            os.rename(part_dir, root_dir)
            os.replace(inst_new, self.installed_path(gid))
            fsync_dir(gdir)
        except BaseException:
            if backup and not os.path.lexists(root_dir):
                try:
                    os.rename(backup, root_dir)
                except OSError:
                    pass
            raise
        if backup:
            self.trash(backup)

        cover_abs = os.path.join(root_dir, cover_rel) if cover_rel else None
        return total_bytes, digest, validation, source_rec, cover_rel, cover_abs

    def cmd_moonlight_hosts(self, msg, reply=None):
        def work():
            try:
                hosts = self.moonlight_store.list_hosts()
                probed = self.moonlight_client.probe_hosts(hosts)
                out = []
                for h in hosts:
                    uid = h["uuid"]
                    info = probed.get(uid)
                    if info is not None and (info.get("uuid") or "").strip().lower() != uid.lower():
                        info = None
                    if info is not None:
                        new_mac = info.get("mac") or ""
                        new_name = info.get("hostname") or ""
                        mac_changed = bool(new_mac and new_mac != h.get("mac"))
                        name_changed = bool(new_name and new_name != h.get("name"))
                        if mac_changed or name_changed:
                            # Never overwrite a paired host's MAC or name from unauthenticated
                            # plain-HTTP /serverinfo unless pinned TLS verification succeeds.
                            try:
                                self.moonlight_client.verify_pinned_tls(
                                    h["address"],
                                    int(h.get("port") or moonlight.DEFAULT_HTTPS_PORT),
                                    h["cert_sha256"],
                                    pinned_pem=h.get("cert_pem") or None,
                                    timeout=moonlight.PROBE_TIMEOUT_S,
                                )
                                updated = self.moonlight_store.update_host_address(
                                    uid,
                                    address=None,
                                    mac=new_mac if mac_changed else None,
                                    name=new_name if name_changed else None,
                                )
                                if updated:
                                    h = updated
                            except moonlight.MoonlightError:
                                pass
                        pub = self.moonlight_store.public_host(
                            h, online=True, status="online", current_game=info.get("current_game", 0)
                        )
                        if info.get("codecs"):
                            pub["codecs"] = info["codecs"]
                    else:
                        st = "asleep" if h.get("mac") else "unreachable"
                        pub = self.moonlight_store.public_host(h, online=False, status=st, current_game=0)
                    out.append(pub)
                res = {"ok": True, "hosts": out}
            except moonlight.MoonlightError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_hosts", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-hosts").start()
        return None

    def cmd_moonlight_discover(self, msg, reply=None):
        def work():
            try:
                paired_uuids = {h["uuid"].lower() for h in self.moonlight_store.list_hosts()}
                found = moonlight.discover_lan_hosts(
                    probe=True,
                    client=self.moonlight_client,
                    avahi_bin=self.moonlight_client.avahi_bin,
                )
                out = []
                for item in found:
                    uid = (item.get("uuid") or "").lower()
                    out.append({
                        "uuid": uid,
                        "name": item.get("name") or item.get("address") or "",
                        "address": item.get("address") or "",
                        "port": int(item.get("port") or moonlight.DEFAULT_HTTPS_PORT),
                        "http_port": int(item.get("http_port") or moonlight.DEFAULT_HTTP_PORT),
                        "mac": item.get("mac") or "",
                        "paired": bool(uid and uid in paired_uuids),
                        "online": bool(item.get("online")),
                    })
                res = {"ok": True, "hosts": out}
            except moonlight.MoonlightError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_discover", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-discover").start()
        return None

    def cmd_moonlight_pair_start(self, msg, reply=None):
        address = msg.get("address") or msg.get("host")
        http_port = msg.get("http_port")
        port = msg.get("port")
        name = msg.get("name")
        timeout = msg.get("timeout")

        def work():
            try:
                kw = {"http_port": http_port, "port": port, "name": name}
                if timeout is not None:
                    kw["timeout"] = float(timeout)
                started = self.moonlight_pair.start(address, **kw)
                res = {"ok": True, **started}
            except moonlight.MoonlightError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_pair_start", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-pair-start").start()
        return None

    def cmd_moonlight_pair_cancel(self, msg):
        return self.moonlight_pair.cancel()

    def cmd_moonlight_unpair(self, msg):
        host_uuid = str(msg.get("host_uuid") or "").strip().lower()
        if not host_uuid:
            return {"ok": False, "error": "bad_request", "detail": "host_uuid is required"}
        remove_pinned = bool(msg.get("remove_pinned"))
        running_gid = self.sup.running_game_id()
        pinned = self._pinned_moonlight_apps(host_uuid)
        if remove_pinned and running_gid in pinned.values():
            return {"ok": False, "error": "running", "detail": "quit the stream first"}
        removed = self.moonlight_store.delete_host(host_uuid)
        self.moonlight_client.invalidate_applist(host_uuid)
        unpinned = []
        if remove_pinned:
            for gid in list(pinned.values()):
                r = self.cmd_remove({"id": gid})
                if r.get("ok"):
                    unpinned.append(gid)
        elif pinned:
            self.changed(None)
        self.sup.events.write("moonlight_unpair", host_uuid=host_uuid, removed=removed, unpinned=unpinned)
        return {"ok": True, "removed": removed, "unpinned": unpinned}

    def cmd_moonlight_apps(self, msg, reply=None):
        host_uuid = str(msg.get("host_uuid") or "").strip().lower()
        force = bool(msg.get("force"))
        if not host_uuid:
            return {"ok": False, "error": "bad_request", "detail": "host_uuid is required"}

        def work():
            try:
                host = self.moonlight_store.get_host(host_uuid)
                if not host:
                    res = {"ok": False, "error": "no_such_host", "detail": "Paired PC not found."}
                else:
                    info = self.moonlight_client.probe_server_info(
                        host["address"], host["http_port"], expected_uuid=host_uuid
                    )
                    if info is None:
                        updated = self.moonlight_client.rediscover_host_ip(host_uuid)
                        if updated:
                            host = updated
                            info = self.moonlight_client.probe_server_info(
                                host["address"], host["http_port"], expected_uuid=host_uuid
                            )
                    current_game = info.get("current_game", 0) if info else 0
                    apps = self.moonlight_client.app_list(host, force=force)
                    with self.sup.lock:
                        pinned_map = self._pinned_moonlight_apps(host_uuid)
                    os.makedirs(self.moonlight_covers_dir, exist_ok=True)
                    out_apps = []
                    for app in apps:
                        aid = app["app_id"]
                        cpath = self._existing_moonlight_cover(host_uuid, aid)
                        if not cpath:
                            try:
                                cpath = self.moonlight_client.app_asset(
                                    host, aid, dest_stem=self._moonlight_cover_stem(host_uuid, aid), timeout=3.0
                                )
                            except moonlight.MoonlightError:
                                cpath = None
                        gid = pinned_map.get(aid)
                        out_apps.append({
                            "app_id": aid,
                            "name": app["name"],
                            "is_hdr_supported": bool(app.get("is_hdr_supported")),
                            "pinned": gid is not None,
                            "game_id": gid,
                            "cover": cpath,
                            "running": bool(current_game and aid == current_game),
                        })
                    pub_host = self.moonlight_store.public_host(
                        host,
                        online=True,
                        status="online",
                        current_game=current_game,
                    )
                    res = {"ok": True, "host": pub_host, "current_game": current_game, "apps": out_apps}
            except moonlight.MoonlightError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_apps", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-apps").start()
        return None

    def cmd_moonlight_pin_app(self, msg, reply=None):
        host_uuid = str(msg.get("host_uuid") or "").strip().lower()
        raw_app_id = msg.get("app_id")
        app_name_hint = msg.get("app_name")
        if not host_uuid:
            return {"ok": False, "error": "bad_request", "detail": "host_uuid is required"}
        if isinstance(raw_app_id, bool):
            return {"ok": False, "error": "bad_request", "detail": "app_id must be a positive integer"}
        try:
            app_id = int(raw_app_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad_request", "detail": "app_id must be a positive integer"}
        if app_id <= 0:
            return {"ok": False, "error": "bad_request", "detail": "app_id must be a positive integer"}

        def work():
            try:
                host = self.moonlight_store.get_host(host_uuid)
                if not host:
                    res = {"ok": False, "error": "no_such_host", "detail": "Paired PC not found."}
                else:
                    app_name = urls.display_text(str(app_name_hint), 100) if isinstance(app_name_hint, str) and app_name_hint.strip() else ""
                    if not app_name:
                        try:
                            apps = self.moonlight_client.app_list(host, force=False)
                            match = next((a for a in apps if a["app_id"] == app_id), None)
                            if match:
                                app_name = urls.display_text(match["name"], 100)
                        except moonlight.MoonlightError:
                            pass
                    if not app_name:
                        app_name = f"PC App {app_id}"

                    cover_bytes = None
                    cover_ext = None
                    existing_cover = self._existing_moonlight_cover(host_uuid, app_id)
                    if existing_cover:
                        try:
                            with open(existing_cover, "rb") as cf:
                                data = cf.read(moonlight.COVER_MAX_BYTES + 1)
                            if len(data) <= moonlight.COVER_MAX_BYTES:
                                for magic, suffix in moonlight.IMAGE_MAGIC:
                                    if data.startswith(magic):
                                        cover_bytes, cover_ext = data, suffix
                                        break
                        except OSError:
                            pass
                    if cover_bytes is None:
                        try:
                            cover_bytes, cover_ext = self.moonlight_client.app_asset(host, app_id, timeout=4.0)
                        except moonlight.MoonlightError:
                            cover_bytes, cover_ext = None, None

                    ident = urls.moonlight_url(host["uuid"], app_id)
                    gid = urls.game_id(ident)

                    with self.sup.lock:
                        if self.sup.running_game_id() == gid:
                            res = {"ok": False, "error": "running", "detail": "quit the stream first"}
                        else:
                            total_bytes, digest, validation, source_rec, cover_rel, cover_abs = self._write_moonlight_tree(
                                gid, host, app_id, app_name, cover_bytes=cover_bytes, cover_ext=cover_ext
                            )
                            existing = self.games.get(gid)
                            rec = existing if existing is not None else self.new_record(ident, ident, gid)
                            rec.update(
                                url=ident,
                                normalized_url=ident,
                                state="installed",
                                name=app_name,
                                name_source="manifest",
                                players=4,
                                creator=host["name"],
                                description=f"Streamed from {host['name']}",
                                runtime="couchmix-moonlight",
                                adapter="moonlight",
                                runtime_label="Stream",
                                online_only=True,
                                no_local_saves=True,
                                cover=cover_rel,
                                cover_file=cover_abs,
                                source=source_rec,
                                size=total_bytes,
                                sha256=digest,
                                installed_at=time.time(),
                                validation=validation,
                                error=None,
                                unplayable=None,
                                partial=None,
                                insecure=False,
                            )
                            self.games[gid] = rec
                            self.write(rec)
                            self.sup.events.write(
                                "moonlight_pinned",
                                id=gid,
                                host_uuid=host["uuid"],
                                app_id=app_id,
                                name=app_name,
                            )
                            self.changed(gid)
                            res = {"ok": True, "id": gid, "game": self.summary(rec)}
            except (moonlight.MoonlightError, urls.BadURL) as e:
                code = getattr(e, "code", None) or getattr(e, "reason", "bad_request")
                res = {"ok": False, "error": code, "detail": getattr(e, "detail", str(e))}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_pin_app", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-pin-app").start()
        return None

    def cmd_moonlight_unpin_app(self, msg):
        gid = msg.get("game_id") or msg.get("id")
        if not gid:
            host_uuid = msg.get("host_uuid")
            app_id = msg.get("app_id")
            if not host_uuid or app_id is None:
                return {"ok": False, "error": "bad_request", "detail": "Provide game_id or host_uuid + app_id."}
            try:
                gid = urls.game_id(urls.moonlight_url(host_uuid, app_id))
            except urls.BadURL as e:
                return {"ok": False, "error": e.reason, "detail": e.detail}
        rec = self.games.get(gid)
        if not rec:
            return {"ok": False, "error": "no_such_game"}
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if src.get("kind") != "moonlight":
            return {"ok": False, "error": "not_moonlight_game", "detail": "That game is not a pinned PC stream."}
        unpin_host_uuid = str(src.get("host_uuid") or msg.get("host_uuid") or "").strip().lower()
        unpin_app_id = src.get("app_id") if src.get("app_id") is not None else msg.get("app_id")
        res = self.cmd_remove({"id": gid})
        if res.get("ok"):
            return {
                **res,
                "id": gid,
                "game_id": gid,
                "host_uuid": unpin_host_uuid,
                "app_id": unpin_app_id,
            }
        return res

    def cmd_moonlight_quit_remote(self, msg, reply=None):
        host_uuid = str(msg.get("host_uuid") or "").strip().lower()
        close_stream = bool(msg.get("close_stream"))
        if not host_uuid:
            return {"ok": False, "error": "bad_request", "detail": "host_uuid is required"}

        def work():
            try:
                host = self.moonlight_store.get_host(host_uuid)
                if not host:
                    res = {"ok": False, "error": "no_such_host", "detail": "Paired PC not found."}
                else:
                    cancelled = self.moonlight_client.cancel_session(host)
                    closed_local = False
                    if close_stream:
                        with self.sup.lock:
                            g = getattr(self.sup, "game", None)
                            if g is not None and getattr(g, "game_id", None):
                                rec = self.games.get(g.game_id) or {}
                                src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                                if src.get("kind") == "moonlight" and str(src.get("host_uuid") or "").lower() == host_uuid:
                                    q_res = self.sup.quit(force=False)
                                    closed_local = bool(q_res.get("ok"))
                    self.sup.events.write(
                        "moonlight_quit_remote",
                        host_uuid=host_uuid,
                        cancelled=cancelled,
                        closed_local=closed_local,
                    )
                    res = {"ok": True, "cancelled": cancelled, "closed_stream": closed_local}
            except moonlight.MoonlightError as e:
                res = {"ok": False, "error": e.code, "detail": e.detail}
            except Exception as e:  # noqa: BLE001
                self.sup.events.write("moonlight_cmd_failed", cmd="moonlight_quit_remote", error=moonlight.redact(str(e)))
                res = {"ok": False, "error": "internal_error", "detail": moonlight.redact(str(e))}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="moonlight-quit-remote").start()
        return None

    def cmd_moonlight_settings_get(self, msg):
        gid = msg.get("game_id") or msg.get("id")
        settings = self.moonlight_store.load_settings()
        override = None
        host_codecs = None
        if gid:
            rec = self.games.get(gid)
            if not rec:
                return {"ok": False, "error": "no_such_game"}
            override = rec.get("stream_preset") if isinstance(rec.get("stream_preset"), dict) else None
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src.get("kind") == "moonlight" and src.get("host_uuid"):
                host = self.moonlight_store.get_host(src["host_uuid"])
                if host:
                    host_codecs = host.get("codecs")
        effective = moonlight.resolve_stream_settings(
            settings,
            game_override=override,
            host_codecs=host_codecs,
            **self._moonlight_env_params(),
        )
        return {"ok": True, "settings": settings, "effective": effective, "game_override": override}

    def cmd_moonlight_settings_set(self, msg):
        gid = msg.get("game_id") or msg.get("id")
        raw = msg.get("settings")
        try:
            if gid:
                rec = self.games.get(gid)
                if not rec:
                    return {"ok": False, "error": "no_such_game"}
                src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                if src.get("kind") != "moonlight":
                    return {"ok": False, "error": "not_moonlight_game", "detail": "Stream presets apply only to PC stream games."}
                if raw is None or (isinstance(raw, dict) and (not raw or raw.get("reset"))):
                    rec["stream_preset"] = None
                else:
                    rec["stream_preset"] = moonlight.normalize_settings(raw, partial=True)
                self.write(rec)
                self.changed(gid)
                settings = self.moonlight_store.load_settings()
                host = self.moonlight_store.get_host(src.get("host_uuid"))
                effective = moonlight.resolve_stream_settings(
                    settings,
                    game_override=rec["stream_preset"],
                    host_codecs=host.get("codecs") if host else None,
                    **self._moonlight_env_params(),
                )
                return {
                    "ok": True,
                    "game_id": gid,
                    "settings": settings,
                    "effective": effective,
                    "game_override": rec["stream_preset"],
                }
            if not isinstance(raw, dict):
                return {"ok": False, "error": "bad_settings", "detail": "settings must be an object"}
            saved = self.moonlight_store.save_settings(raw)
            effective = moonlight.resolve_stream_settings(saved, **self._moonlight_env_params())
            return {"ok": True, "settings": saved, "effective": effective, "game_override": None}
        except moonlight.MoonlightError as e:
            return {"ok": False, "error": e.code, "detail": e.detail}


    # ── Streaming Unification: PlayStation Remote Play (Chiaki) & Cloud Gaming ──
    def _write_stream_cart_tree(
        self,
        gid,
        ident,
        manifest_obj,
        payload_rel,
        payload_bytes,
        source_rec,
        *,
        payload_mode=0o644,
        name_source="chiaki",
        cover_file=None,
    ):
        """Atomically stage and commit a console-owned streaming cart tree (`couchmix-chiaki`
        or `couchmix-cloud`) + `installed.json` and register it in `self.games` without creating
        any local gameplay save directory. Persists `game.json` BEFORE committing the tree (#38)."""
        man = mf.Manifest(manifest_obj, allow_internal_runtime=True)
        created_new_record = False
        with self.sup.lock:
            if self.sup.running_game_id() == gid:
                raise streaming.StreamingError("running", "quit the active streaming session first")
            os.makedirs(self.dir(gid), exist_ok=True)
            self.writer.dirty(self.root)
            rec = self.games.get(gid)
            if rec is None:
                rec = self.new_record(ident, ident, gid)
                rec["name"] = manifest_obj["name"]
                rec["name_source"] = name_source
                rec["source"] = source_rec
                rec["no_local_saves"] = True
                rec["online_only"] = True
                self.games[gid] = rec
                self.write(rec)
                created_new_record = True
        if created_new_record:
            self.writer.flush(timeout=5.0)

        root_part = os.path.join(self.dir(gid), f"root.part-{secrets.token_hex(4)}")
        try:
            payload_dir = os.path.join(root_part, "payload")
            os.makedirs(payload_dir, mode=0o755, exist_ok=True)
            rel_parts = payload_rel.split("/")
            if len(rel_parts) < 2 or rel_parts[0] != "payload" or not mf.path_inside(payload_rel):
                raise streaming.StreamingError("bad_payload", f"invalid stream payload path: {payload_rel!r}")
            payload_path = os.path.join(root_part, *rel_parts)
            os.makedirs(os.path.dirname(payload_path), mode=0o755, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            pfd = os.open(payload_path, flags, payload_mode)
            with os.fdopen(pfd, "wb") as pf:
                pf.write(payload_bytes)
                pf.flush()
                os.fsync(pf.fileno())
            os.chmod(payload_path, payload_mode)

            mpath = os.path.join(root_part, "manifest.json")
            with open(mpath, "w", encoding="utf-8") as mf_f:
                json.dump(manifest_obj, mf_f, indent=1, sort_keys=True)
                mf_f.write("\n")
                mf_f.flush()
                os.fsync(mf_f.fileno())
            os.chmod(mpath, 0o644)
            validate._fsync_path(payload_dir)
            validate._fsync_path(root_part)

            now = time.time()
            sha = hashlib.sha256(payload_bytes).hexdigest()
            page = validate.page_meta(manifest_obj, ident)
            page["runtime"] = man.runtime
            page["adapter"] = man.adapter
            page["save_max"] = man.save_max
            page["endpoints"] = []
            page["network_policy_hash"] = man.network_policy_hash
            val_res = {
                "ok": True,
                "reason": None,
                "detail": None,
                "size": len(payload_bytes),
                "full": True,
                "took_s": 0.0,
                "manifest": manifest_obj,
                "meta": page,
                "program": {
                    "exec": man.exec,
                    "path": man.payload,
                    "bytes": len(payload_bytes),
                    "compressed_bytes": len(payload_bytes),
                    "runtime": man.runtime,
                    "adapter": man.adapter,
                },
                "save_max": man.save_max,
                "runtime": man.runtime,
                "files": 2,
                "unpacked_total": len(payload_bytes),
            }
            installed_payload = {
                "version": 1,
                "url": ident,
                "size": len(payload_bytes),
                "sha256": sha,
                "etag": None,
                "last_modified": None,
                "final_url": None,
                "redirects": [],
                "insecure": False,
                "installed_at": now,
                "source": source_rec,
                "validation": val_res,
            }
            inst_new = self.installed_path(gid) + ".new"
            fetch.write_json_atomic(inst_new, installed_payload, sync=True)
            old_backup = None
            with self.sup.lock:
                rec = self.games.get(gid)
                if rec is None:
                    unlink(inst_new)
                    shutil.rmtree(root_part, ignore_errors=True)
                    raise streaming.StreamingError("no_such_game", "Streaming tile was removed before commit")
                root_dest = self.cart(gid)
                if os.path.lexists(root_dest):
                    old_backup = os.path.join(self.dir(gid), f".root-old-{time.time_ns()}")
                    os.rename(root_dest, old_backup)
                os.rename(root_part, root_dest)
                os.replace(inst_new, self.installed_path(gid))
                self.apply_validation(rec, val_res)
                rec["name"] = manifest_obj["name"]
                rec["name_source"] = name_source
                if cover_file:
                    rec["cover_file"] = cover_file
                rec.update(
                    state="installed",
                    source=source_rec,
                    no_local_saves=True,
                    online_only=True,
                    size=len(payload_bytes),
                    sha256=sha,
                    installed_at=now,
                    error=None,
                    unplayable=None,
                    partial=None,
                    byod_missing=[],
                )
                self.write(rec)
                self.changed(gid)
            fsync_dir(self.dir(gid))
            if old_backup and os.path.lexists(old_backup):
                shutil.rmtree(old_backup, ignore_errors=True)
        except BaseException:
            if os.path.lexists(root_part):
                shutil.rmtree(root_part, ignore_errors=True)
            if created_new_record:
                with self.sup.lock:
                    if self.games.get(gid, {}).get("state") == "not_installed":
                        self.games.pop(gid, None)
                        unlink(self.record_path(gid))
            raise

        return rec

    def cmd_streaming_status(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        consoles = self.chiaki.list_hosts()
        cloud_accounts = self.cloud.status(pid)
        return {
            "ok": True,
            "profile": pid,
            "consoles": consoles,
            "cloud_accounts": cloud_accounts,
        }

    def cmd_chiaki_discover(self, msg, reply=None):
        timeout_s = msg.get("timeout_s", 1.5)

        def work():
            try:
                discovered = self.chiaki.discover(timeout_s=timeout_s)
                res = {"ok": True, "discovered": discovered}
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="chiaki_discover", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="chiaki-discover").start()
        return None

    def cmd_chiaki_pair(self, msg, reply=None):
        host_ip = msg.get("host_ip")
        host_type = msg.get("host_type")
        pin = msg.get("pin")
        psn_account_id = msg.get("psn_account_id")
        host_name = msg.get("host_name")
        mac = msg.get("mac")
        host_id = msg.get("host_id")

        def work():
            try:
                host = self.chiaki.pair_host(
                    host_ip,
                    host_type,
                    pin,
                    psn_account_id,
                    host_name=host_name,
                    mac=mac,
                    host_id=host_id,
                )
                self.sup.events.write(
                    "chiaki_paired",
                    host_id=host["host_id"],
                    host_type=host["host_type"],
                    host_name=host["host_name"],
                )
                self.sup.broadcast({
                    "event": "streaming_changed",
                    "kind": "chiaki",
                    "host_id": host["host_id"],
                })
                res = {"ok": True, "host": host}
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="chiaki_pair", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="chiaki-pair").start()
        return None

    def cmd_chiaki_unpair(self, msg, reply=None):
        host_id = msg.get("host_id")
        norm_hid = str(host_id).strip().lower() if isinstance(host_id, str) else ""

        def work():
            with self.sup.lock:
                running_gid = self.sup.running_game_id()
                if running_gid is not None and norm_hid:
                    for gid, rec in list(self.games.items()):
                        if gid != running_gid:
                            continue
                        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                        if src.get("kind") == "chiaki" and str(src.get("host_id") or "").strip().lower() == norm_hid:
                            res = {
                                "ok": False,
                                "error": "running",
                                "detail": "Disconnect the active PlayStation stream before unpairing.",
                            }
                            if reply:
                                reply(res)
                            return res
            try:
                # Disk write/fsync off self.sup.lock (#94)
                removed = self.chiaki.remove_host(host_id)
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
                if reply:
                    reply(res)
                return res
            if not removed:
                res = {"ok": False, "error": "host_not_found", "detail": f"unknown PlayStation host: {host_id!r}"}
                if reply:
                    reply(res)
                return res

            with self.sup.lock:
                for gid, rec in list(self.games.items()):
                    src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                    if src.get("kind") == "chiaki" and str(src.get("host_id") or "").strip().lower() == norm_hid:
                        self.remove_tree(gid)
                        rec.update(
                            state="not_installed",
                            installed_at=None,
                            error={
                                "kind": "host_unpaired",
                                "retryable": False,
                                "detail": "PlayStation console was unpaired",
                            },
                        )
                        self.write(rec)
                        self.changed(gid)
                self.sup.events.write("chiaki_unpaired", host_id=host_id)
                self.sup.broadcast({"event": "streaming_changed", "kind": "chiaki", "host_id": host_id})
            res = {"ok": True, "host_id": host_id, "removed": True}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="chiaki-unpair").start()
        return None

    def cmd_chiaki_wake(self, msg, reply=None):
        host_id = msg.get("host_id")

        def work():
            try:
                sent = self.chiaki.wake_host(host_id)
                self.sup.events.write("chiaki_wake", host_id=host_id, sent=bool(sent))
                res = {"ok": True, "host_id": host_id, "sent": bool(sent)}
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="chiaki_wake", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="chiaki-wake").start()
        return None

    def cmd_chiaki_pin(self, msg, reply=None):
        host_id = msg.get("host_id")
        preset = msg.get("preset") or "1080p60"

        def work():
            try:
                desc = self.chiaki.build_stream_descriptor(host_id, preset=preset)
                tile = self.chiaki.make_home_tile_metadata(host_id, preset=preset)
                manifest_obj = {
                    "couchmix": mf.FORMAT,
                    "name": tile["title"],
                    "creator": tile["creator"],
                    "description": tile["description"],
                    "runtime": "couchmix-chiaki",
                    "adapter": "chiaki-ps",
                    "payload": "payload/stream.json",
                    "save": {"max_bytes": 0},
                    "players": 1,
                    "net": {"endpoints": []},
                }
                payload_bytes = (json.dumps(desc, indent=1, sort_keys=True) + "\n").encode("utf-8")
                self._write_stream_cart_tree(
                    tile["id"],
                    tile["canonical_id"],
                    manifest_obj,
                    "payload/stream.json",
                    payload_bytes,
                    tile["source"],
                    payload_mode=0o644,
                    name_source="chiaki",
                )
                self.sup.events.write(
                    "chiaki_pinned",
                    id=tile["id"],
                    host_id=tile["source"]["host_id"],
                    preset=preset,
                )
                res = {
                    "ok": True,
                    "id": tile["id"],
                    "host_id": tile["source"]["host_id"],
                    "canonical_id": tile["canonical_id"],
                }
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="chiaki_pin", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="chiaki-pin").start()
        return None

    def cmd_cloud_auth_start(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        provider = msg.get("provider")
        token = msg.get("token")
        username = msg.get("username")
        refresh_token = msg.get("refresh_token")
        session_token = msg.get("session_token")

        def work():
            try:
                if token is not None and str(token).strip():
                    st = self.cloud.complete_auth(
                        pid,
                        provider,
                        username or "Cloud Player",
                        str(token).strip(),
                        refresh_token=refresh_token,
                        session_token=session_token,
                    )
                    self.sup.events.write(
                        "cloud_auth_linked",
                        profile=pid,
                        provider=st["provider"],
                        username=st["username"],
                    )
                    self.sup.broadcast({
                        "event": "cloud_auth",
                        "state": "authorized",
                        "profile": pid,
                        "provider": st["provider"],
                        "username": st["username"],
                    })
                    res = {"ok": True, **st}
                else:
                    prov = streaming._validate_provider(provider)
                    pdir = self.cloud.profile_dir(pid, prov, create=True)
                    st_all = self.cloud.status(pid)
                    prov_st = st_all.get(prov) if isinstance(st_all, dict) else {}
                    signed_in = bool(
                        self.cloud.has_browser_session(pid, prov)
                        or (isinstance(prov_st, dict) and prov_st.get("linked"))
                    )
                    pub = {
                        "provider": prov,
                        "profile": pid,
                        "mode": "on_console_browser",
                        "signed_in": signed_in,
                        "linked": signed_in,
                        "profile_dir": pdir,
                        "message": "Sign in inside the browser on first launch.",
                    }
                    self.sup.events.write("cloud_auth_started", profile=pid, provider=prov, mode="on_console_browser")
                    res = {"ok": True, **pub}
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="cloud_auth_start", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="cloud-auth").start()
        return None

    def cmd_cloud_auth_cancel(self, msg):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        try:
            res = self.cloud.cancel_auth(pid, msg.get("provider"))
        except streaming.StreamingError as e:
            return {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
        self.sup.broadcast({
            "event": "cloud_auth",
            "state": "cancelled",
            "profile": pid,
            "provider": res["provider"],
        })
        return {"ok": True, **res}

    def cmd_cloud_sign_out(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        provider = msg.get("provider")

        def work():
            try:
                # Disk removal/fsync of browser profile dir & account file off self.sup.lock (#94)
                res_out = self.cloud.sign_out(pid, provider)
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
                if reply:
                    reply(res)
                return res
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
                if reply:
                    reply(res)
                return res
            with self.sup.lock:
                self.sup.events.write("cloud_sign_out", profile=pid, provider=res_out["provider"])
                self.sup.broadcast({
                    "event": "cloud_auth",
                    "state": "signed_out",
                    "profile": pid,
                    "provider": res_out["provider"],
                })
            res = {"ok": True, **res_out}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="cloud-sign-out").start()
        return None

    def cmd_cloud_catalog(self, msg, reply=None):
        pid = msg.get("profile") or self.active
        if not self.profile(pid):
            return self.no_such_profile()
        provider = msg.get("provider")
        force = bool(msg.get("force"))

        def work():
            try:
                prov = streaming._validate_provider(provider)
                raw_games = self.cloud.list_games(prov, force=force)
                cloud_st = self.cloud.status(pid)
                prov_st = cloud_st.get(prov) or {}
                linked = bool(prov_st.get("linked"))
                has_browser_session = bool(prov_st.get("has_browser_session"))
                signed_in = bool(linked or has_browser_session or prov_st.get("signed_in"))
                with self.sup.lock:
                    snap = {gid: dict(r) for gid, r in self.games.items()}
                games_out = []
                for g in raw_games:
                    out = dict(g)
                    rec = snap.get(out["id"])
                    if rec is not None:
                        out["pinned"] = rec.get("state") == "installed"
                        out["installed"] = rec.get("state") == "installed"
                        out["state"] = rec.get("state")
                        out["library_id"] = rec["id"]
                    else:
                        out["pinned"] = False
                        out["installed"] = False
                        out["state"] = None
                        out["library_id"] = None
                    games_out.append(out)
                res = {
                    "ok": True,
                    "provider": prov,
                    "linked": linked,
                    "signed_in": signed_in,
                    "has_browser_session": has_browser_session,
                    "games": games_out,
                }
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="cloud_catalog", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="cloud-catalog").start()
        return None

    def cmd_cloud_pin(self, msg, reply=None):
        provider = msg.get("provider")
        game_hint = msg.get("game") if isinstance(msg.get("game"), dict) else None
        game_id = msg.get("game_id") or (game_hint.get("game_id") if game_hint else None)
        preset = msg.get("preset") or "1080p60"

        def work():
            try:
                tile = self.cloud.make_home_tile_metadata(provider, game_id, game_hint=game_hint, preset=preset)
                desc = self.cloud.build_stream_descriptor(
                    provider,
                    game_id,
                    preset=preset,
                    launch_url=tile["source"]["launch_url"],
                )
                players = (game_hint or {}).get("players")
                if not isinstance(players, int) or isinstance(players, bool) or not (1 <= players <= 8):
                    cat_game = self.cloud.get_game(tile["source"]["provider"], tile["source"]["game_id"])
                    players = int(cat_game.get("players") or 1) if cat_game else 1
                manifest_obj = {
                    "couchmix": mf.FORMAT,
                    "name": tile["title"],
                    "creator": tile["creator"],
                    "description": tile["description"],
                    "runtime": "couchmix-cloud",
                    "adapter": tile["adapter"],
                    "payload": "payload/cloud.json",
                    "save": {"max_bytes": 0},
                    "players": players,
                    "net": {"endpoints": []},
                }
                cpath = self._existing_catalog_cover(
                    f"cloud-{tile['source']['provider']}",
                    tile["source"]["game_id"],
                )
                cover_url = tile.get("cover_url")
                if not cpath and isinstance(cover_url, str) and cover_url.startswith(("http://", "https://")):
                    host = (urllib.parse.urlsplit(cover_url).hostname or "").lower()
                    if not self.cloud.allow_private or host in ("127.0.0.1", "::1"):
                        try:
                            cpath = self._fetch_catalog_cover(
                                f"cloud-{tile['source']['provider']}",
                                tile["source"]["game_id"],
                                cover_url,
                            )
                        except Exception:  # noqa: BLE001
                            cpath = None
                payload_bytes = (json.dumps(desc, indent=1, sort_keys=True) + "\n").encode("utf-8")
                self._write_stream_cart_tree(
                    tile["id"],
                    tile["canonical_id"],
                    manifest_obj,
                    "payload/cloud.json",
                    payload_bytes,
                    tile["source"],
                    payload_mode=0o644,
                    name_source="cloud",
                    cover_file=cpath,
                )
                self.sup.events.write(
                    "cloud_pinned",
                    id=tile["id"],
                    provider=tile["source"]["provider"],
                    game_id=tile["source"]["game_id"],
                    preset=preset,
                )
                res = {
                    "ok": True,
                    "id": tile["id"],
                    "provider": tile["source"]["provider"],
                    "game_id": tile["source"]["game_id"],
                    "canonical_id": tile["canonical_id"],
                }
            except streaming.StreamingError as e:
                res = {"ok": False, "error": e.code, "detail": streaming.redact(e.detail)}
            except Exception as e:  # noqa: BLE001
                err_txt = streaming.redact(str(e))
                self.sup.events.write("streaming_cmd_failed", cmd="cloud_pin", error=err_txt)
                res = {"ok": False, "error": "internal_error", "detail": err_txt}
            if reply:
                reply(res)
            return res

        if reply is None:
            return work()
        threading.Thread(target=work, daemon=True, name="cloud-pin").start()
        return None

    def close(self):
        self.closing = True
        self.stop_lan_drop()

    shutdown = close

    # ── downloads ──
    def start_download(self, gid, job=None, allow_update=False, pending_source=None, pending_meta=None):
        rec = self.games[gid]
        sup_game = getattr(self.sup, "game", None)
        if self.sup.running_game_id() == gid or (sup_game is not None and getattr(sup_game, "game_id", None) == gid):
            return {"ok": False, "error": "running", "detail": "quit the game first"}
        if job is None:
            src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src.get("kind") in ("chiaki", "cloud", "moonlight") or src.get("stream_only"):
                return {"ok": False, "error": "stream_only", "detail": "Streamed tiles do not require downloading."}
            if src.get("kind") == "lan_drop":
                return {"ok": False, "error": "local_only", "detail": "Re-drop this game via QR LAN Drop to reinstall."}
            norm_url = str(rec.get("normalized_url") or "")
            if not norm_url.startswith(("http://", "https://")):
                return {"ok": False, "error": "not_downloadable", "detail": "This game cannot be downloaded directly."}
        if self.dl:
            if self.dl.gid == gid:
                return {"ok": True, "already": True}
            return {"ok": False, "error": "busy", "busy": self.dl.gid}
        is_bridge = bool(isinstance(job, dict) and job.get("gog_bridge"))
        if (
            not allow_update
            and not is_bridge
            and (rec["state"] in ("installed", "needs_data") or self.installed_info(gid) is not None)
        ):
            return {"ok": False, "error": "already_installed"}
        dl = Download(gid)
        dl.is_update = bool(allow_update and not is_bridge)
        dl.is_bridge = is_bridge
        dl.pending_source = pending_source
        dl.pending_meta = pending_meta
        self.dl = dl
        if job is not None:
            self._pending_jobs[gid] = job
        else:
            self._pending_jobs.pop(gid, None)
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
            job = self._pending_jobs.pop(gid, None)
            if job is not None:
                cmd = [a.fetch_python, FETCH, "--job-stdin", "--id", gid,
                       "--library", self.root, "--downloads", self.downloads,
                       "--stall", str(a.download_stall), "--reserve", str(a.download_reserve),
                       "--caps", json.dumps(self.sup.caps, sort_keys=True)]
            else:
                cmd = [a.fetch_python, FETCH, "--url", self.games[gid]["normalized_url"], "--id", gid,
                       "--library", self.root, "--downloads", self.downloads,
                       "--stall", str(a.download_stall), "--reserve", str(a.download_reserve),
                       "--caps", json.dumps(self.sup.caps, sort_keys=True)]
            cmd += ["--front-flag", self.front_flag()]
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
                        stdin=subprocess.PIPE if job is not None else subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=log,
                        text=True,
                        start_new_session=True,
                    )
                if job is not None and dl.proc.stdin is not None:
                    dl.proc.stdin.write(json.dumps(job))
                    dl.proc.stdin.close()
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
        reads (docs/MILESTONE_003.md). Said with front_flag, which the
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
        self._pending_jobs.pop(gid, None)
        self._bridge_jobs.pop(gid, None)
        self.dl = None
        self.write_pidfile()
        self.sup.events.write("download_dropped", id=gid)
        self.event(dl, "cancelled")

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

    def _finish_gog_bridge(self, dl, bctx, archive_path):
        """Extract & atomically swap a managed GOG->PortMaster bridge archive off self.sup.lock."""
        gid = dl.gid
        try:
            res = self._bridge_gog_to_portmaster(gid, bctx["product_id"], bctx["recipe"], archive_path)
        except Exception as e:  # noqa: BLE001
            res = {"ok": False, "error": "internal_error", "detail": gog.redact(str(e))}
        finally:
            unlink(archive_path)
            unlink(self.sidecar(gid))
            self.writer.dirty(self.downloads)

        with self.sup.lock:
            if self.dl is dl:
                self.dl = None
                self.write_pidfile()
            rec = self.games.get(gid)
            if rec is None:
                return
            if res.get("ok"):
                final_state = res.get("state") or rec.get("state") or "installed"
                dl.state = final_state
                self.event(dl, final_state, None)
            else:
                err_obj = {
                    "kind": res.get("error") or "bridge_failed",
                    "retryable": False,
                    "detail": res.get("detail") or "GOG bridge extraction failed",
                }
                rec.update(state=bctx["prev_state"], error=err_obj)
                self.write(rec)
                dl.state = "failed"
                self.event(dl, "failed", err_obj)
                self.changed(gid)

    def on_exit(self, dl, rc):
        bctx = self._bridge_jobs.pop(dl.gid, None)
        if bctx is not None:
            self._pending_jobs.pop(dl.gid, None)
            rec = self.games.get(dl.gid)
            if dl.unit:
                subprocess.run(["systemctl", "--user", "reset-failed", dl.unit + ".scope"], capture_output=True)
            msg = dl.final
            if msg is None:
                if dl.cancelled:
                    msg = {"state": "cancelled"}
                else:
                    msg = {"state": "interrupted", "error": {
                        "kind": "interrupted", "retryable": True,
                        "detail": f"the download stopped unexpectedly (exit {rc})"}}
            state = msg["state"]
            err = msg.get("error")
            self.sup.events.write("download_end", id=dl.gid, rc=rc, state=state, error=err,
                                  took=time.monotonic() - dl.started)
            if dl.dropped or rec is None:
                if self.dl is dl:
                    self.dl = None
                    self.write_pidfile()
                unlink(self.part(dl.gid))
                unlink(self.sidecar(dl.gid))
                return
            if state == "bridged_ready":
                archive_path = msg.get("archive_path") or self.part(dl.gid)
                # Keep self.dl active while extracting/swapping off-lock so callers waiting on dl finish cleanly.
                threading.Thread(
                    target=self._finish_gog_bridge,
                    args=(dl, bctx, archive_path),
                    daemon=True,
                    name=f"gog-bridge-{dl.gid[:8]}",
                ).start()
                return
            if self.dl is dl:
                self.dl = None
                self.write_pidfile()
            dl.state = state
            rec.update(
                state=bctx["prev_state"],
                error=err if state != "cancelled" else None,
                partial=self.partial(dl.gid),
            )
            self.write(rec)
            self.event(dl, state, err)
            self.changed(dl.gid)
            return

        if self.dl is dl:
            self.dl = None
            self.write_pidfile()
        self._pending_jobs.pop(dl.gid, None)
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
            if getattr(dl, "is_update", False):
                self.drop_cache(dl.gid)
            self.apply_validation(rec, msg.get("validation") or {})
            inst_src = inst.get("source") if isinstance(inst.get("source"), dict) else None
            new_src = inst_src if inst_src and inst_src.get("kind") in NON_URL_SOURCE_KINDS else None
            if new_src:
                rec["source"] = new_src
            elif getattr(dl, "pending_source", None):
                rec["source"] = dl.pending_source
            if getattr(dl, "pending_meta", None):
                self._apply_catalog_meta(rec, dl.pending_meta)
            src_now = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src_now.get("kind") == "portmaster" and (
                src_now.get("required_files") or src_now.get("ready_to_run") is False
            ):
                byod_check = self._check_portmaster_byod(dl.gid, rec)
                byod_missing = list(byod_check["missing"])
            else:
                byod_missing = list(msg.get("byod_missing") or [])
            final_state = "needs_data" if byod_missing else "installed"
            state = dl.state = final_state
            rec.update(state=final_state, size=msg.get("size"), sha256=msg.get("sha256"),
                       etag=msg.get("etag"), last_modified=msg.get("last_modified"),
                       final_url=msg.get("final_url"), redirects=msg.get("redirects") or [],
                       insecure=bool(msg.get("insecure")), installed_at=time.time(), error=None,
                       unplayable=None, partial=None, update_available=None,
                       byod_missing=byod_missing,
                       byod_instructions=str(src_now.get("byod_instructions") or rec.get("byod_instructions") or ""))
        elif inst is not None:
            if getattr(dl, "is_update", False) and inst.get("sha256") == rec.get("sha256"):
                # The update failed or was cancelled before committing: keep the
                # previous build installed & playable, but report the actual
                # update failure/cancellation instead of pretending it succeeded.
                rec.update(state="installed", error=err if state != "cancelled" else None,
                           partial=self.partial(dl.gid))
            else:
                # An install in place, but no "installed" from the worker: it was
                # killed between its installed.json and its last line (the
                # SIGKILL after a cancel's grace, the OOM killer). Left as it
                # was, the game couldn't be played (not installed) or downloaded
                # (a tree is there) until a restart. The disk decides, as after
                # a restart.
                self.reconcile_one(rec, [])
                if rec["state"] in ("installed", "needs_data"):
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
    def record_run(self, gid, started_wall, ran_s, reason, detail, rc, memory_peak, save_locked=None,
                   tasks_peak=None):
        rec = self.games.get(gid)
        if not rec:
            return
        rec["last_run"] = {"started": started_wall, "ran_s": round(ran_s, 2), "reason": reason,
                           "detail": detail, "rc": rc, "memory_peak": memory_peak, "tasks_peak": tasks_peak}
        # The runner played the last session without saving (see
        # Supervisor.save_locked): the game page can say progress isn't kept.
        rec["save_locked"] = {"detail": save_locked, "at": time.time()} if save_locked else None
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
        if rec.get("state") == "needs_data":
            missing = rec.get("byod_missing") or []
            detail = rec.get("byod_instructions") or (
                f"Missing required game files: {', '.join(missing)}" if missing else "Required game data files are missing"
            )
            return "needs_data", detail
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
                if f.startswith(("game.json.tmp", "installed.json.tmp", "cart.wasc.tmp")):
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
                if not fetch.is_canonical_uri(url) and not urls.is_moonlight_url(url):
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
            self.normalize_network(rec)
            self.reconcile_one(rec, notes)
            if migrated or json.dumps(rec, sort_keys=True) != before:
                self.write(rec)
        for f in sorted(os.listdir(self.downloads)):
            gid = f.split(".", 1)[0]
            if gid not in self.games or ".tmp" in f:
                unlink(os.path.join(self.downloads, f))
                notes.append(("download_removed", f))
            elif self.games[gid]["state"] in ("installed", "needs_data") and f in (gid + ".json", gid + ".part"):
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
            if name in (
                "itch-covers", "itch-meta.json", "moonlight-covers",
                "catalog-covers", "homebrew-hub-meta.json",
                "tic80-surf-meta.json", "portmaster-meta.json",
                "ra", "gog", "streaming",
            ):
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
        src_kind = (rec.get("source") or {}).get("kind") if isinstance(rec.get("source"), dict) else None
        is_moonlight = src_kind == "moonlight"
        inst = self.installed_info(gid)
        if inst is not None:
            same = inst["sha256"] == rec.get("sha256")
            rec_src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if rec["state"] in ("installed", "needs_data") and same:
                # Installed for a format or runtime this console no longer
                # has: refused now, so its page says why before anyone
                # presses Play. Console-owned internal runtimes (Moonlight,
                # PortMaster, Chiaki, Cloud) require matching source.kind.
                refusal = validate.runtime_refusal(
                    (rec.get("validation") or {}).get("manifest"),
                    source_kind=rec_src.get("kind") or "url",
                )
                if refusal is None:
                    byod = self._check_portmaster_byod(gid, rec)
                    if not byod["ready"]:
                        rec["state"] = "needs_data"
                        rec["byod_missing"] = list(byod["missing"])
                    elif rec["state"] == "needs_data":
                        rec["state"] = "installed"
                        rec["byod_missing"] = []
                    return
                self.remove_tree(gid)
                self.set_unplayable(rec, *refusal, "validation")
                rec.update(installed_at=None, byod_missing=[])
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
                    source_kind=rec_src.get("kind") or "url",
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
            eff_src = inst_src if (not same and inst_src and inst_src.get("kind") in NON_URL_SOURCE_KINDS) else rec_src
            refusal = validate.runtime_refusal(
                res.get("manifest"),
                source_kind=eff_src.get("kind") or "url",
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
                rec["update_available"] = None
            src_now = rec.get("source") if isinstance(rec.get("source"), dict) else {}
            if src_now.get("kind") == "portmaster" and (
                src_now.get("required_files") or src_now.get("ready_to_run") is False
            ):
                byod = self._check_portmaster_byod(gid, rec)
                byod_missing = list(byod["missing"])
            else:
                byod_missing = list(res.get("byod_missing") or [])
            adopted_state = "needs_data" if byod_missing else "installed"
            rec.update(state=adopted_state, size=inst["size"], sha256=inst["sha256"],
                       etag=inst.get("etag", rec.get("etag")),
                       last_modified=inst.get("last_modified", rec.get("last_modified")),
                       final_url=inst.get("final_url") or rec.get("final_url"),
                       redirects=redirects,
                       insecure=insecure,
                       installed_at=installed_at if type(installed_at) in (int, float) else time.time(),
                       error=None, unplayable=None, partial=None,
                       byod_missing=byod_missing,
                       byod_instructions=str(src_now.get("byod_instructions") or rec.get("byod_instructions") or ""))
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
        if rec["state"] in ("installed", "needs_data") or (rec["state"] == "unplayable" and u.get("source") == "runner"):
            rec.update(state="not_installed", installed_at=None, unplayable=None, byod_missing=[])
            notes.append(("cart_missing", gid))


def msg_keymap(game):
    km = game.get("keymap") if isinstance(game, dict) else None
    return km if isinstance(km, str) and km in mf.WEB_KEYMAP_PRESETS else None


# The refusals for what this console has, the cart format and the runtime
# (validate.runtime_refusal): judged again at every start.
RUNTIME_REASONS = validate.RUNTIME_REASONS
# What the runner refuses a cart for: it can never run here, as it is. The
# manifest's and the program's rules (the supervisor checks a tree again at
# launch), and a library the program needs that the console doesn't have.
UNPLAYABLE_REASONS = RUNTIME_REASONS + ("bad_exec", "bad_env", "bad_tree", "bad_elf", "static_binary",
                                        "no_present", "missing_library")
CART_CHANGED = "the installed cartridge changed on disk; download it again"
