#!/usr/bin/env python3
"""couchmix-supervisor: the game process and the cart library.

Owns the game process and the cart library. Talks to the launcher (and test
harness) over a Unix socket using one JSON object per line.

Commands (client -> supervisor):
  {"cmd": "list"}                      dev carts in --carts -> carts, failures,
                                       covers ({cart: path}: the cover images
                                       of those that have one, see dev_covers)
  {"cmd": "carts_changed"}             someone put a cart in --carts (couchmix-dev
                                       push): tells every client, so the launcher
                                       lists them again
  {"cmd": "prepare_dev_cart", "cart": "x.cmx", "staged"?: ".push-...tmp",
      "staged_manifest"?: ".push-...tmp",
      "expected_sha256"?: ..., "expected_size"?: ...}
                                       validate and durably install a dev cart off
                                       the control loop without launching it; with
                                       staged, atomically promotes the staged file
                                       only after durable publication so a failed
                                       update leaves any prior version playable.
  A prepare_dev_cart probe with want_delta can return need_upload and
  delta_v1. Upload files.json (path -> {sha256, size, mode}) and manifest.json
  (the exact .cmx.json bytes) to a unique .push-<16 hex>.delta.tmp directory.
  Pass its basename as delta_plan for the missing SHA-256s, put each blob there
  under its SHA-256, then pass the basename as staged_delta. Both prepares
  require the expected combined archive and manifest SHA-256.
  {"cmd": "launch", "game": id}        start a game from the library (never an
                                       add-on: bad_addon; refused "downloading"
                                       while it or one of its add-ons downloads).
                                       Its installed add-ons are at /addons
                                       (game_addons)
  {"cmd": "launch", "cart": "x.cmx"}   start a dev archive from --carts.
                                       Returns {preparing: true, pid: null,
                                       prepare_within_s: 120}. State and
                                       rejected events report its outcome.
  {"cmd": "pads_ready", "pads": [{"slot": n, "node": path}, ...]}
                                       couchmix-input has made the launching
                                       game's pads, in slot order: its jail
                                       finds them at these paths
  {"cmd": "pad_lost", "key": ..., "why": "silent|removed", "slot": n}
                                       a pad in a slot dropped mid-game; the
                                       game is paused. slot is the game's
                                       (couchmix-input's): a pad that came
                                       mid-game took one the slots here
                                       never had
  {"cmd": "set_pads", "pads": {"0": key, ...}}  the launcher's player slots;
                                       handed to the next game, and back to
                                       a restarted launcher in "status";
                                       refused while there's a game, and
                                       clears an order kept for later
  {"cmd": "set_pads", "pads": {...}, "later": true}
                                       with a game launching, running or
                                       paused: the order for after it. When
                                       it ends and the state goes idle, these
                                       become the slots, and until then
                                       "status" says them as later_slots
                                       (null without one). With no game it's
                                       a plain set_pads.
  {"cmd": "home", "t": <monotonic>}    pause the game and raise the launcher
  {"cmd": "resume", "t": <monotonic>}  raise the game and continue it
  {"cmd": "quit"}                      SIGTERM the game (it saves), then SIGKILL
                                       after --quit-grace, or later for a load
                                       under way (see Hangs) -> {within_s: the
                                       longest that can take, to terminated,
                                       with the wait for its last save's
                                       sync (--save-sync-wait)}. A game that
                                       doesn't handle SIGTERM has its window
                                       closed instead (see Quit without
                                       SIGTERM). While it's launching
                                       and has had no first frame, it's a cancel
                                       (B on the starting screen): the same, with
                                       reason "cancelled", -> {cancelled: true}.
                                       A cancelled launch is neither a failure
                                       nor a play: its count, last_played and
                                       play_count stay as they were, and it's
                                       never raised, even if its first frame
                                       comes after
  {"cmd": "hold_raise"}                while a game launches: when it has its
                                       first frame, leave the launcher on top
                                       until it says "cleared" (or
                                       --raise-hold seconds pass); the game's
                                       window maps below it (the labwc rule)
  {"cmd": "cleared"}                   the launcher's window is clear: raise
                                       the game now
  {"cmd": "refocus"}                   a launcher (re)started under a running
                                       game took the focus as its window
                                       mapped: give the game the focus back,
                                       if it's still in front -> {focused}
  {"cmd": "status"}                    -> state, cart, game, pid,
                                       slots, later_slots, profile (the active
                                       one's id), drawn ([w, h] of the game's
                                       buffers, or null). "makes_pads": true
                                       says this client is couchmix-input,
                                       which makes a game's pads and says
                                       pads_ready
  {"cmd": "reset_failures", "cart": "x.cmx"} or {"game": id}
  {"cmd": "add", "url": ..., "parent"?: id}
                                       -> {id, duplicate}; starts the game download.
                                       An add-on attaches to the installed game
                                       its manifest names (store.py, "Add-ons");
                                       parent pins it to that game, for a client
                                       that picks one (the launcher doesn't yet).
                                       Pinning an add-on already here that isn't
                                       attached starts its download again
                                       or follows a catalog.json URL / org/repo
  {"cmd": "follow_catalog", "url": ...} -> {id, catalog, duplicate}; asynchronous
  {"cmd": "catalogs"}                  subscription summaries, including counts
  {"cmd": "catalog", "id": ..., "offset"?: ..., "limit"?: 1-24}
                                       -> {id, offset, catalog, games}; visible
                                       entries with manifest, note, id and metadata
  {"cmd": "refresh_catalog", "id": ...} recheck while retaining cached entries
  {"cmd": "unfollow_catalog", "id": ...} remove the subscription and its snapshot
  {"cmd": "library"}                   every game: id, name, state, size,
                                       has_save, last_played, playtime_s,
                                       play_count (the active profile's), kind
                                       ("game", or "addon" for an add-on that
                                       couldn't attach), the active profile's
                                       last played first. Attached add-ons
                                       aren't listed: they're on their game's page
  {"cmd": "game", "id": ...}           the full record, for the game page; the
                                       save and history at the top are the
                                       active profile's, played has everyone's.
                                       kind, manifest_id, parent, parent_name,
                                       addon_for, parent_running, and a game's
                                       addons: [{id, manifest_id, name, version,
                                       release, state, size, update, download,
                                       error, partial, cover_file, ...}]
  {"cmd": "download", "id": ...}       download, retry or resume
  {"cmd": "check_update", "id": ...}   check an installed game for updates
  {"cmd": "update", "id": ...}         download and apply an update in place (keeps saves)
  {"cmd": "cancel_download", "id": ...}   stops it; what it got is kept, to resume
  {"cmd": "discard_download", "id": ...}  deletes what a stopped download kept
                                       -> {freed}; refused while it downloads
  {"cmd": "remove", "id": ...}         removes the record too; keeps the saves
                                       (save_kept: any profile has one). A
                                       game's add-ons go with it (addons_removed);
                                       an add-on, update or discard of one, is
                                       refused ("running") while its game runs
  {"cmd": "clear_save", "id": ...}     moves the active profile's save aside,
                                       never deletes it
  {"cmd": "clear_data", "id": ...}     clears downloaded data for all profiles
  {"cmd": "set_internet", "id": ..., "enabled": true|false}
                                       sets public internet access for the next launch
  {"cmd": "sync"}                      replies once every library write and
                                       every event logged before it are on
                                       disk (tests, tools)
  {"cmd": "sync_log"}                  replies once every event logged before
                                       it is in events.jsonl (tests, tools)

Profile commands (see library/store.py). Errors are
{"ok": false, "error": code, "detail": words}:
  {"cmd": "profiles"}                  -> profiles [{id, name, avatar}], active,
                                       max (8)
  {"cmd": "add_profile", "name": ..., "avatar"?: 0-31}
                                       -> {id}; doesn't switch. Errors bad_name
                                       (1-16 printable characters), name_taken
                                       (case aside), bad_avatar (0-31), too_many
  {"cmd": "edit_profile", "id": ..., "name"?: ..., "avatar"?: 0-31}
                                       errors no_such_profile, bad_name,
                                       name_taken, bad_avatar
  {"cmd": "set_profile", "id": ...}    -> {active, changed}; launches, saves and
                                       the library's history are its from now.
                                       Refused ("game") while there's a game,
                                       launching, running or paused: a game's
                                       save is the profile's that launched it
  {"cmd": "delete_profile", "id": ...} -> {active, saves_removed}: the profile,
                                       its saves and its history. Refused
                                       for the last one ("last_profile"), and
                                       ("game") for the one whose game there
                                       is. Deleting the active one makes the
                                       first left active

Library records reach the disk on the store's writer thread, not the loop
(see store.Writer): replies come from memory and the files follow.

Events (supervisor -> every client):
  {"event": "state", "state": "idle|launching|running|paused", "cart": ..., "game": ...}
  {"event": "terminated", "cart": ..., "game": ..., "reason": ..., "detail": ...,
   "launch_id": ..., "memory_peak": ...}  scope high-water bytes, or null without a scope
  {"event": "rejected", "cart": ..., "game": ..., "reason": ..., "detail": ...}
  {"event": "loaded", "cart": ..., "game": ...}   the runner has loaded the cart
      (its I line); its window maps with its first frame, which can be
      moments or seconds later (a big engine loading its data)
  {"event": "pad_lost", "key": ..., "slot": ..., "why": ...}
  {"event": "download", "id", "state", "got", "total", "rate", "error", "updating", "parent"}
      parent: an add-on's game, once it has one;
      state: connecting, downloading, verifying, installed, up_to_date, failed,
      cancelled or interrupted; error: {kind, retryable, detail}; ~4/s at most
  {"event": "update_check", "id", "state", "update"}
      state: checking, available, up_to_date, unknown or failed
  {"event": "library_changed", "id": ...}
      id null: every game may be different (another active profile)
  {"event": "catalogs_changed", "id": ...}   read the subscription or shelf again
  {"event": "catalog_metadata_changed", "manifest": ...}   preview metadata changed
  {"event": "profiles", "profiles": [...], "active": ...}
      after add_profile, edit_profile, set_profile and delete_profile
  {"event": "carts_changed"}           the dev carts may be different: "list" again
  {"event": "dev_install", "cart": ..., "launch_id": ..., ...}
                                       dev-cart validation/unpacking progress
  {"event": "display_loss_pause", "cart": ..., "game": ..., "disconnected_s": ...}
                                       running game auto-paused on DRM display loss
  {"event": "saved", "game": ..., "cart": ...}   a change in the
      game's save directory has settled
  {"event": "game_pid", "cart": ..., "pid": ..., "unit": ..., ...}
                                       the game's pids, once it has started
  {"event": "kill", "cart": ..., "reason": ..., "detail": ..., "sig": ...}
                                       a game was sent a signal to end it
  {"event": "scope_cleanup_failed", "cart": ..., "unit": ..., "detail": ...}

"cart" in game events is the dev cart's file name, or the game's id.
terminated's reason is "cancelled" for a launch cancelled by quit.

Playtime: a library game's record keeps playtime_s, its
time in front all told, for each profile: while the state
is running for it, from its first frame or a resume to a pause or its
end. Not while it launches, nor paused or suspended; dev carts get
none. It's added to the record at each of those, and while the game runs
each time the total passes a whole minute (--playtime-step), so a
supervisor that dies loses less than a minute: the record's whole minutes
are right.

Profiles: a game is launched for the active profile and
stays that profile's (Game.profile) until it ends: its
save, playtime, last played and play count are that profile's.
A game's saves are a directory, <saves>/<profile>/<id>/ (a dev cart's
dev-<name>/), bound into its jail as /save, so they live outside the
library. Downloaded content is shared across profiles in the game's /data.
Games run in a private network namespace with filtered public internet by default.

Durable saves: games don't fsync their saves (SDL leaves
it to the game; Defold's sys.save renames a file it never synced). Each save the save
watcher sees settle is synced, file by file and then its directories, by
a thread beside it (sync_loop; save_synced in events.jsonl), so the game
never waits for the card, and the watcher (the save and cache caps) never
waits for a sync; what a game saves as it quits is synced before
terminated goes out, or --save-sync-wait seconds after it exits if the
card is slower (save_sync_late), and the sync goes on. A game that has
exited is left alone while it waits (game.exited): no watchdog, no
quit timer, no kill, so a Close game it obeyed isn't a quit_timeout.

Pads before the game: a game's pads are couchmix-input's
clones, which it makes when the state goes to launching, and a game that
looks for pads only as it starts (Neverball opens one right after
SDL_Init and no later) found none when bwrap started at once: in the sim
its SDL looked 16 ms after the launch, and the first clone came at 23 ms.
So while couchmix-input is connected (it says makes_pads in its status)
and has pads in the slots, a launch says launching first and starts bwrap
once couchmix-input says pads_ready and the nodes it names are there, or
--pads-wait seconds after the launch, whichever is first: a slow or stuck
couchmix-input costs that much and no more. The wait is on a thread of
its own, not under the lock. A quit meanwhile cancels the launch with
nothing started.

Quit without SIGTERM: a quit and a cancel
tell a game to save and go with SIGTERM, which SDL turns into SDL_QUIT. A
game with no handler of its own dies of it on the spot and saves nothing:
GLFW has none, so Defold's engine and many a port die so. For a game
whose /proc status says it doesn't catch SIGTERM, the compositor is asked
to close its window, as a player closing it would (wlrctl toplevel close,
by the app id the shim gives every window the game makes), then a Q goes
so a paused one lets go, its sound still silent; it ends as it would on
any close, in order, and saves. The kill event's sig is then "close". It
has --quit-grace to go, as a SIGTERMed game has (a load's moving bytes
put that off alike); still there, it gets SIGKILL, and that's still a
quit, "did not close within ...": a game may take no notice of a close.
A game with no window yet (one that hasn't drawn), or under --focus
none, or whose close wlrctl couldn't send, gets SIGTERM as before.

TasksMax: each game's scope has --tasks-max, and the
watchdog reads the scope's pids.events. Once the kernel has refused the
game a thread, it ends the game (SIGTERM, then SIGKILL after --quit-grace)
with reason tasks_max: the runner hangs when it's refused most of its
threads, and plays on without others. A runner that died of a refusal
before the watchdog looked is still counted, in the scope's parent cgroup
(where the count takes in its scopes', on kernels with pids.events.local),
and its crash, hang or exit becomes tasks_max with what happened in the
detail. terminated carries tasks_peak (the scope's pids.peak) and
tasks_refused; a game's record keeps tasks_peak_max.

Hangs and pause fallback: once a game has drawn its first frame, the
supervisor never kills it merely for going quiet or loading for a long time;
the player owns recovery via Home -> Close game. On Home,
the shim is asked to pause cooperatively (fading audio and
replying S); if S has not arrived within --coop-pause-fallback seconds (a
shader compile, blocking load, or main-thread hang), the watchdog escalates
the pause to SIGSTOP, mutes pad rumble, and logs pause_fallback so Home stays
trustworthy while responsive games keep smooth audio fade. During launch (and
during a quit, cancel, or tasks_max), a game that loads without
presenting may send
"A <load> <us> <done> <total>" about four times a second instead of
frames, and a line counts only when its bytes have moved on from the last
(more of the same load, or a new load with some in). The
progress goes to events.jsonl as "loading" (load, done, total, runner_us),
at most once a second, and the end of a load whose start was logged. A
quit (or cancel, tasks_max) waits for a load as the runner does:
--quit-grace runs from the SIGTERM or the load's last progress, whichever
is later. The shim's "D <w> <h> <us>", the size the game's buffers are
(1920x1080 on a 4K TV: couchmix-system's scale, the shim's
COUCHMIX_HIDE_SCALE), isn't life: it goes into status, and to
events.jsonl as "drawn" (width, height, runner_us) when it changes, once
a second at most; a change inside the second is written at the
heartbeat's first line after it, or its end.

Moving loads extend launches and quits only so far: --load-deadline (30 s) is
the longest a launch or quit waits without a frame while loads move, counted
from its last frame (or other line from between frames, or its start). Past it
a launch is a launch_timeout and a quit is a quit_timeout. 30 s is about
1.9 GiB at the Pi's cold rate, twice a game's memory. Time stopped under a
SIGSTOP fallback doesn't count. A launch whose loads move (including startup
asset loads before the first frame) may go past --launch-deadline up to
--load-deadline from its start. The run's log is cut (--run-log-max) during loads as during frames.

Display loss: when --drm has non-Writeback card*-*/status files and none read
"connected" (a TV turned off, an HDMI input switch, or an AVR ALLM resync),
launch timeouts are held off, with a full deadline's grace once a connector
comes back; a running game with no display for --display-loss-pause seconds is
paused (display_loss_pause in events.jsonl), escalating via
--coop-pause-fallback if blocked waiting on a Wayland output.

Repeated failures: --max-failures abnormal exits in a row (a crash, OOM
kill, tasks_max, save_too_large, cache_too_large or launch timeout;
not the runner's refusals, which make a game unplayable, nor jail_failed,
bwrap unable to build the jail, which is the console's trouble and not the
game's) and the game or dev cart is
refused until reset_failures, the launcher's Play anyway. A launch that
works clears the count: one that has run --launched-after seconds past its
first frame, or that quit or exited cleanly after one; a cancel leaves it
as it was, and isn't pending any more. The count is on
disk, through the store's writer: a game's in its record,
a dev cart's in <results>/dev-failures.json. So is a launch under way,
until it works or ends, and a supervisor that finds one at start counts it
as a failure: the last supervisor, or the whole console, went down while
that game started. A dev cart's count is its build's: a new file under its
name (another size or mtime) starts from 0, and the count of one that's
gone is dropped.

Every command and event is also appended to <results>/events.jsonl with a
CLOCK_MONOTONIC timestamp, which is the same clock the runner's heartbeat
uses, so latencies can be computed across processes. The appends are a
thread's of their own (see JsonLog): a line is in the file a moment after
the reply or event it goes with, and a reader that needs it there asks
sync_log first.

Logs stay bounded on the console's card:
  - events.jsonl becomes events.jsonl.1 past --log-max, and a new one
    starts (every service's log does the same);
  - each launch writes <results>/runs/<n>-<id or cart>.log (the runner's
    output) and .frames (a line per frame). n carries on from the highest
    in runs/, so a restart or reboot doesn't overwrite the last session's
    logs. A .frames past --frames-max becomes .frames.1; a .log past
    --run-log-max is cut back to its first 64 KiB, which hold the load;
  - only the newest --runs-keep runs are kept, and no more than
    --runs-max-bytes of them; never the running game's.
With the defaults that's at most about 80 MB for the five services' logs,
100 MB of old runs and 48 MB for the running game's: inside the 256 MiB
a download must leave free (--download-reserve).
"""

import argparse
import contextlib
import errno
import json
import math
import os
import re
import selectors
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
import zipfile
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import dev_archive, dev_delta, dev_install, store, validate  # noqa: E402
from runner import hardware, jail as cartjail, manifest as cartmanifest  # noqa: E402
from runner.saves import SaveWatch, cache_over, chmod_dirs_nofollow, data_over, data_usage  # noqa: E402
from runner.diagnostics import ThreadSampler, launcher_identity, process_stat, symbolize_crash  # noqa: E402

CATALOG_COMMANDS = ("follow_catalog", "catalogs", "catalog", "refresh_catalog", "unfollow_catalog")
LIBRARY_COMMANDS = ("add", "library", "game", "download", "check_update", "update",
                    "cancel_download", "discard_download", "remove", "clear_save", "clear_data",
                    "set_internet", "storage", "profiles", "add_profile", "edit_profile", "set_profile", "delete_profile",
                    "link_drop_start", "link_drop_stop", "link_drop_status") + CATALOG_COMMANDS

RAISE_RETRY_S = 0.1  # a raise that failed is tried once more after this
DEV_PREPARE_SECONDS = 120.0  # unpacking a new dev cart, before the game's launch clock
SCOPE_QUERY_SECONDS = 1.0
AUDIO_FADE_GRACE = 0.15  # time after shim S heartbeat so audio_pause(1, 0) finishes fading before freeze


class PreparationStopped(Exception):
    """A cancelled dev preparation; only its private staging tree remains."""


# Client output backlogs: past LAGGING, download progress is skipped for
# that client; past BACKLOG, it isn't reading and is dropped. A game page
# reply can carry a manifest of up to 1 MiB.
CLIENT_LAGGING = 64 * 1024
CLIENT_BACKLOG = 8 * 1024 * 1024
CLIENT_MAX_LINE = 1024 * 1024  # a command longer than this is junk

RUN_FILE = re.compile(r"^(\d+)-.*\.(log|frames|frames\.1)$")
RUN_LOG_HEAD = 64 * 1024  # what's kept of a run's .log when it's cut back
HEARTBEAT_LINE_MAX = 4096  # longer is junk: skipped as it's read (heartbeat_lines)


# ─── Small helpers ────────────────────────────────────────────────────────

# A dev cart's refusals that say what kind of program it is, kept as the
# validator gives them; any other is "malformed".
DEV_REASONS = ("format_unsupported", "runtime_unsupported",
               "save_too_large", "bad_addon", "hardware_memory", "hardware_graphics")

# Lines in a run's log that say why a game never started: the dynamic
# loader's, and bwrap's own (the jail couldn't be built).
MISSING_LIBRARY = re.compile(r"error while loading shared libraries: ([^:\n]+)")
JAIL_FAILED = re.compile(r"^bwrap: (.*)$", re.M)
DRM_CONNECTOR = re.compile(r"^card\d+-(.+)$")

def tree_manifest(tree):
    """A cart tree's manifest.json as a dict, read without following a symlink
    to the tree or the file, or cartmanifest.Refused.

    Installed games keep their manifest beside the root directory.
    """
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    dir_flags = flags | getattr(os, "O_DIRECTORY", 0)
    parent, name = os.path.split(os.path.abspath(tree))
    pfd = os.open(parent, dir_flags)
    try:
        tfd = os.open(name, dir_flags, dir_fd=pfd)
        os.close(tfd)
        mfd = os.open("manifest.json", flags, dir_fd=pfd)
    finally:
        os.close(pfd)
    try:
        st = os.fstat(mfd)
        if not stat.S_ISREG(st.st_mode):
            raise cartmanifest.Refused("bad_tree", "manifest.json isn't a regular file")
        raw = os.pread(mfd, cartmanifest.MANIFEST_MAX + 1, 0)
    finally:
        os.close(mfd)
    return cartmanifest.loads(raw)


# Anything wrong with a dev cart's cover is no cover.
COVER_TROUBLE = (OSError, KeyError, ValueError, EOFError, RuntimeError, NotImplementedError,
                 zipfile.BadZipFile, zlib.error, cartmanifest.Refused)


def _local_cover_under(base_dir, cover_rel):
    """Verify cover_rel is a regular PNG/JPEG file inside base_dir (no symlinks)."""
    if not cartmanifest.path_inside(cover_rel):
        return None
    path = os.path.abspath(os.path.join(base_dir, *cover_rel.split("/")))
    if not os.path.realpath(path).startswith(os.path.realpath(base_dir) + os.sep):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > validate.COVER_MAX:
            return None
        head = os.pread(fd, 8, 0)
    finally:
        os.close(fd)
    return path if head.startswith(validate.IMAGE_MAGIC) else None


def cmx_cover(path):
    """A dev .cmx's cover: read from its sibling .cmx.json manifest.
    Checks the per-cart cover in .covers/<cart>.{png,jpg} first (so two dev
    carts that both name cover.png don't overwrite each other), then falls back
    to the relative cover path beside the .cmx."""
    abs_path = os.path.abspath(path)
    base_dir = os.path.dirname(abs_path)
    mpath = cartmanifest.sidecar_path(abs_path)
    obj = cartmanifest.read_file(mpath, label=os.path.basename(mpath))
    cover_rel = obj.get("cover")
    if not isinstance(cover_rel, str) or not cover_rel.strip():
        return None
    name = os.path.basename(abs_path)
    for ext in (".png", ".jpg"):
        try:
            per_cart = _local_cover_under(base_dir, f".covers/{name}{ext}")
        except OSError:
            per_cart = None
        if per_cart is not None:
            return per_cart
    return _local_cover_under(base_dir, cover_rel)


def has_connected_display(drm_root="/sys/class/drm"):
    """Whether at least one real DRM connector in drm_root is connected, or True
    when drm_root is disabled, absent, or has no non-Writeback connector status
    files (headless / Docker / unit tests)."""
    if not drm_root:
        return True
    try:
        entries = sorted(os.listdir(drm_root))
    except OSError:
        return True
    saw_connector = False
    for name in entries:
        m = DRM_CONNECTOR.match(name)
        if not m or m.group(1).lower().startswith("writeback"):
            continue
        try:
            with open(os.path.join(drm_root, name, "status")) as f:
                status = f.read().strip()
        except OSError:
            continue
        saw_connector = True
        if status == "connected":
            return True
    return not saw_connector


def oom_kills_in(cgroup):
    """The cgroup's count of OOM kills (memory.events), 0 when it can't be read."""
    try:
        with open(os.path.join(cgroup, "memory.events")) as f:
            for line in f:
                k, v = line.split()
                if k == "oom_kill":
                    return int(v)
    except (OSError, ValueError, TypeError):
        pass
    return 0


def tasks_refused_in(cgroup):
    """How many times a new task (a thread or a process) was refused for a
    pids.max: pids.events' max, 0 when it can't be read. On kernels with
    pids.events.local (the Pi's 6.18, the Docker VM's 6.12) it takes in the
    cgroup's children: see pids_hierarchical."""
    try:
        with open(os.path.join(cgroup, "pids.events")) as f:
            for line in f:
                k, v = line.split()
                if k == "max":
                    return int(v)
    except (OSError, ValueError, TypeError):
        pass
    return 0


_LOCAL_EVENTS = []


def pids_hierarchical(cgroup):
    """Whether cgroup's pids.events counts its children's refusals too: a
    kernel with pids.events.local, unless cgroup2 is mounted with
    pids_localevents for the old, local counts."""
    if not os.path.exists(os.path.join(cgroup, "pids.events.local")):
        return False
    if not _LOCAL_EVENTS:
        try:
            with open("/proc/self/mounts") as f:
                _LOCAL_EVENTS.append(any(len(line.split()) > 3 and line.split()[2] == "cgroup2"
                                         and "pids_localevents" in line.split()[3].split(",") for line in f))
        except OSError:
            _LOCAL_EVENTS.append(True)
    return not _LOCAL_EVENTS[0]


def read_number(path):
    try:
        with open(path) as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def thread_count(pid):
    """/proc/<pid>/status Threads, or None once it's gone."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def catches_sigterm(pid):
    """Whether pid has a handler for SIGTERM (/proc/<pid>/status SigCgt):
    SDL's turns it into SDL_QUIT; GLFW has none, and dies of it. None if
    it can't be read (gone)."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("SigCgt:"):
                    return bool(int(line.split()[1], 16) & (1 << (signal.SIGTERM - 1)))
    except (OSError, ValueError, IndexError):
        pass
    return None


def parse_bytes(s):
    s = str(s).strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def resolve_memory_max(spec, meminfo="/proc/meminfo"):
    if str(spec).strip().lower() != "auto":
        return max(0, parse_bytes(spec))
    return hardware.auto_memory_max(hardware.memtotal_bytes(meminfo))


def hardware_override(spec):
    """Read an operator-supplied profile at argument parsing time."""
    try:
        if spec.lstrip().startswith("{"):
            profile = json.loads(spec)
        else:
            with open(spec) as f:
                profile = json.load(f)
        if not isinstance(profile, dict):
            raise ValueError("expected a profile object")
        if profile.get("tier", "standard") not in ("light", "standard", "high"):
            raise ValueError("invalid tier")
        if profile.get("preferred_graphics", "gles") not in ("gles", "vulkan"):
            raise ValueError("invalid preferred_graphics")
        graphics = profile.get("graphics")
        if not isinstance(graphics, dict) or not all(
                isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+", v) for v in graphics.values()):
            raise ValueError("graphics must map API names to major.minor versions")
        for key in ("memory_total_mb", "memory_max_mb"):
            if key in profile and (type(profile[key]) is not int or profile[key] < 0):
                raise ValueError(f"{key} must be a nonnegative integer")
        return profile
    except (ValueError, OSError) as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def resolve_vram_budget(spec, mem_max):
    """Advertised Vulkan heap budget in bytes (COUCHMIX_VRAM_BUDGET): 'auto'
    sets the heap budget to half of MemoryMax; '0' or <= 0 disables clamping."""
    if isinstance(spec, (int, float)):
        val = int(spec)
        return val if val > 0 else 0
    s = str(spec).strip()
    if s.lower() == "auto":
        return max(0, int(mem_max) // 2)
    val = parse_bytes(s)
    return val if val > 0 else 0


def set_oom_score_adj(pid, score=300, proc_root="/proc"):
    """Write score to /proc/<pid>/oom_score_adj so any host-wide OOM prefers the
    game over labwc, PipeWire, and the launcher. Silently ignores OSError."""
    if not pid:
        return False
    try:
        with open(f"{proc_root}/{int(pid)}/oom_score_adj", "w") as f:
            f.write(f"{int(score)}\n")
        return True
    except OSError:
        return False


FDINFO_UNITS = {"": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30}


def panthor_kernel_bytes(pid, proc_root="/proc"):
    """The panthor driver's own buffers for pid's GPU contexts (tiler heaps,
    ring buffers), from fdinfo's panthor-resident-memory; 0 on other GPUs.
    Panthor grows tiler heaps from a kernel thread, so the kernel charges
    those pages to no game's scope and MemoryMax doesn't hold them. The
    game's other GPU buffers are in its scope's memory.current already."""
    try:
        fds = os.listdir(f"{proc_root}/{int(pid)}/fdinfo")
    except OSError:
        return 0
    total, seen = 0, set()
    for fd in fds:
        try:
            with open(f"{proc_root}/{int(pid)}/fdinfo/{fd}") as f:
                info = dict(line.rstrip("\n").split(":", 1) for line in f if ":" in line)
        except (OSError, ValueError):
            continue
        size, client = info.get("panthor-resident-memory"), info.get("drm-client-id")
        if size is None or client in seen:
            continue  # not a GPU context, or a dup() of one already counted
        seen.add(client)
        num, _, unit = size.strip().partition(" ")
        try:
            total += int(num) * FDINFO_UNITS[unit]
        except (ValueError, KeyError):
            pass
    return total


def heartbeat_deadline(s):
    seconds = float(s)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("heartbeat deadline must be positive and finite")
    return seconds


def later(seconds, fn, *args):
    """fn(*args) after a while, on a thread that doesn't hold up the exit.
    threading.Timer's own is joined at exit: stopped within 3 s of a Quit,
    the supervisor waited out the quit grace, and so did every shutdown
    with a game running."""
    t = threading.Timer(seconds, fn, args=args)
    t.daemon = True
    t.start()
    return t


def sd_notify(msg):
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(msg.encode(), addr)
    except OSError:
        pass


class JsonLog:
    """JSON lines appended to path, kept bounded: once it passes max_bytes
    it becomes path.1 (replacing the last one) and a new file starts, so it
    never takes more than twice that, and the newest lines are always in
    path. Every service's log follows the same rule (couchmix-input's
    JsonLog); each has its own copy, as each is deployed on its own.

    Written by a thread of its own: on the Pi, under a big
    synced write elsewhere (dd conv=fsync), one append waited 3.08 s. The
    heartbeat's reader logs every frame, and stuck there it read a
    cooperatively paused game's S line 3.4 s late: the watchdog killed a
    healthy game as hung. The serve loop logs every command, under the
    lock. Nothing that logs waits for the card now. Lines are in the file
    a moment after write_line returns; flush() waits for them, and after()
    runs something once they're there."""

    gate = None  # tests only: see main()

    def __init__(self, path, max_bytes):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.path, self.max_bytes = path, max_bytes
        self.f = open(path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name=f"log {os.path.basename(path)}")
        self.thread.start()

    def write_line(self, line):
        """One line, newline included. json.dumps writes ASCII, so its
        length is its size."""
        with self.cv:
            if not self.closed:
                self.queue.append(line)
                self.cv.notify_all()

    def after(self, fn):
        """fn() on the writer's thread, once every line written before it is
        in the file: an answer that says so (sync_log) without the loop
        waiting. At once if the log is closed."""
        with self.cv:
            if not self.closed:
                self.queue.append(fn)
                self.cv.notify_all()
                return
        fn()

    def writer(self):
        while True:
            with self.cv:
                while not self.queue and not self.closed:
                    self.cv.wait()
                if not self.queue:
                    break
                items, self.queue, self.busy = self.queue, [], True
            for item in items:
                if callable(item):
                    try:
                        item()
                    except Exception:  # noqa: BLE001
                        traceback.print_exc()  # its own trouble, not the log's
                else:
                    self.append(item)
            with self.cv:
                self.busy = False
                self.cv.notify_all()
        try:
            self.f.close()
        except OSError:
            pass

    def append(self, line):
        while self.gate and os.path.exists(self.gate):
            time.sleep(0.02)
        try:
            if self.size and self.size + len(line) > self.max_bytes:
                self.f.close()
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
                self.f = open(self.path, "a", buffering=1)
                self.size = os.fstat(self.f.fileno()).st_size
            self.f.write(line)
            self.size += len(line)
        except (OSError, ValueError):
            pass  # a full or failing card loses the line, not the game

    def flush(self, timeout=10.0):
        """Wait until every line written so far is in the file. Never with
        the supervisor's lock held: what after() runs may take it."""
        end = time.monotonic() + timeout
        with self.cv:
            while (self.queue or self.busy) and time.monotonic() < end:
                self.cv.wait(max(0.0, end - time.monotonic()))

    def close(self, timeout=10.0):
        """What's queued goes to the file first, then the file closes."""
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        if threading.current_thread() is not self.thread:
            self.thread.join(timeout)


class EventLog(JsonLog):
    def write(self, kind, /, **fields):
        # Positional-only: a client's command can carry a field named "kind".
        rec = {"t": time.monotonic(), **fields, "kind": kind}
        self.write_line(json.dumps(rec) + "\n")
        return rec


# ─── Game process ─────────────────────────────────────────────────────────

class Game:
    """One launch, from the moment it's asked for. Its process comes with
    start(): until then (a launch waiting for its pads) proc is None, and
    nothing but a kill's reason is sent its way."""

    def __init__(self, cart, log_path, frames_path, game_id=None, save_path=None,
                 frames_max=16 << 20, profile=None, man=None, tree=None, stem=None, cache_path=None):
        self.cart = cart            # dev cart file name, or the library id
        self.game_id = game_id      # library id, or None for a dev cart
        self.profile = profile      # the profile it was launched for: its save, playtime and plays
        self.save_path = save_path
        self.cache_path = cache_path  # its shader cache, the jail's /var/cache/mesa
        self.data_path = None
        self.initial_data = None
        self.data_thread = None
        self.internet = True
        self.man, self.tree = man, tree  # its manifest and its tree, for the jail
        self.addons = []  # what's at its /addons (Supervisor.game_addons)
        self.stem = stem  # its run's files in runs/, <stem>.log and .frames
        self.started_wall = time.time()
        self.launch_id = f"{stem or 'launch'}-{time.monotonic_ns()}"
        self.mem_peak = None        # the scope's memory.peak, when there's a scope
        self.gpu_check_at = 0.0     # when the watchdog next reads its GPU driver memory
        self.proc = None
        self.preparing = False
        self.prepare_cancel = threading.Event()
        self.prepare_thread = None
        self.prepare_deadline = None
        self.pid = None             # bwrap's
        self.hb = None
        self.hb_thread = None       # read_heartbeat's
        self.waiter = None          # wait_game's, which ends it
        self.unit = None
        self.scope_result = None  # retained before stopping the scope
        self.scope_cleanup_error = None
        self.exit_rc = None
        self.reaped = False
        self.scope_retrying = False
        self.scope_retry_at = 0.0
        self.scope_retry_delay = 0.5
        self.log_path = log_path
        self.frames_path, self.frames_max = frames_path, frames_max
        self.frames = None  # a JsonLog from start(): the bench reads it live
        self.log_checked = 0.0  # when the run's .log size was last looked at
        self.started = time.monotonic()  # from start(), once there's a process
        # A launch waiting for its pads (Supervisor.start_when_ready): set by
        # pads_ready or a kill; the nodes pads_ready named; when it goes
        # ahead without them.
        self.go = threading.Event()
        self.pads = None
        self.pad_devs = {}  # node -> the device number pads_ready said it has
        self.pads_due = None
        self.first_frame = None
        self.last_beat = None
        # A long asset load's progress (load_progress): the last A line
        # whose bytes moved, as (load, done, total); whether the last sign
        # of life was one; and what was last written to events.jsonl.
        self.load = None
        self.in_load = False
        self.load_at = None  # when its bytes last moved
        self.load_logged = (None, 0.0)  # (load, when)
        # The size its buffers are, as the shim's D line says, and its
        # runner_us; the size last written to events.jsonl, and when
        # (drawn_line, log_drawn).
        self.drawn = None
        self.drawn_us = None
        self.drawn_written = None
        self.drawn_logged = 0.0
        # The last sign of life from between frames (F, H, S or R), from
        # which --load-deadline counts; when a pause's SIGSTOP fallback began; when the
        # game was sent SIGTERM.
        self.frame_beat = None
        self.stopped_at = None
        self.term_at = None
        self.closed = False  # asked to close its window for a quit (close_window), not SIGTERMed
        self.paused = False
        self.paused_at = None
        self.sigstop_fallback = False
        self.cgroup_frozen = False
        self.cgroup_freeze_failed = False
        self.rumble_muted = False
        self.log_lock = threading.Lock()
        self.suspended = False  # this coop pause's S has come: the game has stopped (read_heartbeat)
        self.suspended_at = None
        self.raise_pending = False  # first frame out, held below the launcher
        self.kill_reason = None  # set when the supervisor decides to kill
        self.kill_detail = None
        self.kill_by = None  # SIGTERMed for tasks_max: SIGKILL after this
        self.cgroup = None
        self.oom_kills = 0
        self.oom_base = 0  # its cgroup's OOM kills before it started
        # Tasks refused at TasksMax (read_tasks): counted in its scope while
        # it runs, and in tasks_where (a cgroup that outlives the scope)
        # from tasks_base, for a runner that died before the scope was read.
        self.tasks_refused = 0
        self.tasks_where = None
        self.tasks_base = 0
        self.tasks_rebased = False  # tasks_where moved to its scope's parent
        self.tasks_peak = None  # the scope's pids.peak, or the most threads seen
        # The jail: bwrap is proc; the game itself is
        # game_pid, found from bwrap's info fd, and jail_pid is the jail's
        # first process (bwrap's reaper), whose death takes all of it.
        self.jail = None
        self.ctl_w = None  # the control pipe's write end: S, R, Q to the shim
        self.pid_start_ticks = None
        self.game_pid = None
        self.game_start_ticks = None
        self.jail_start_ticks = None
        self.saves = None  # SaveWatch
        self.save_thread = None  # watch_saves'; joined before terminated
        self.sync_thread = None  # sync_loop's, which syncs the saves; joined before terminated too
        self.sync_wanted = threading.Event()  # a save has settled, or the watcher is done
        self.watch_done = False  # watch_saves has looked for the last time
        # bwrap has exited: watch_saves looks once more, now, and nothing
        # more is done to it (kill_game, to_game) while its last save syncs.
        self.exited = threading.Event()
        # A launch under way, from bwrap's start until it has launched
        # (Supervisor.launched) or ended; on disk meanwhile, so a supervisor
        # that dies first counts it.
        self.pending = False
        self.played_before = None  # mark_played's: the profile's history before this launch, for a cancel
        self.front_since = None  # running in front since then, its playtime not yet added

    def start(self, proc, hb_read_fd, unit, oom_base=0, tasks_where=None, tasks_base=0):
        """bwrap has started: the game's process, its heartbeat and its
        clock from now."""
        self.proc, self.pid, self.unit = proc, proc.pid, unit
        # The game can write anything here: bytes that aren't UTF-8 are
        # replaced, not the end of read_heartbeat.
        self.hb = os.fdopen(hb_read_fd, "r", buffering=1, errors="replace")
        self.frames = JsonLog(self.frames_path, self.frames_max)
        self.started = time.monotonic()
        self.oom_base, self.tasks_where, self.tasks_base = oom_base, tasks_where, tasks_base
        self.pending = True


class Client:
    def __init__(self, sock):
        self.sock = sock
        self.out = bytearray()  # lines not yet taken by the socket
        self.inbuf = b""        # a command not yet ended by a newline
        self.makes_pads = False  # couchmix-input: a launch may wait for its pads_ready


class Supervisor:
    def __init__(self, args):
        self.args = args
        self.events = EventLog(os.path.join(args.results, "events.jsonl"), parse_bytes(args.log_max))
        self.run_dir = os.path.join(args.results, "runs")
        self.frames_max = parse_bytes(args.frames_max)
        self.run_log_max = parse_bytes(args.run_log_max)
        self.prune_lock = threading.Lock()
        self.thread_sampler = ThreadSampler(
            launcher_identity(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              cartjail.find_shim())
        )
        self.lock = threading.RLock()
        self.clients = []
        # Player slots: {"0": {"key": ..., "connected": bool}}, the library's
        # numbering, from couchmix-input (set_pads). They stay as they were
        # during a game, whose pads couchmix-input numbers from them; a
        # launch waits for the game's pads only when there are some here.
        self.slots = {}
        # An order set during a game, for after it (set_pads with later),
        # or None: the slots once the game ends.
        self.later_slots = None
        self.state = "idle"
        self.game = None
        self.display_lost_since = None
        self.display_resumed_at = None
        self.raise_hold = False  # the launcher asked: see hold_raise()
        # Cart or game id -> consecutive abnormal exits, never 0. On disk
        # (save_failures), and read back at start (load_failures).
        self.failures = {}
        self.dev_failures_path = os.path.join(args.results, "dev-failures.json")
        self.dev_failures_data = None  # what was last read or queued for it
        self.dev_builds = {}  # dev cart -> [size, mtime_ns] of the file last launched (dev_build)
        self.launch_seq = self.last_run()
        self.proc_root = "/proc"
        self.mem_max = resolve_memory_max(args.memory_max)
        total = hardware.memtotal_bytes()
        self.allow_software_gpu = args.allow_software_gpu or hardware.software_gpu_allowed()
        self.hardware_profile = {
            "arch": os.uname().machine, "graphics": None, "tier": "standard",
            "memory_total_mb": total >> 20 if total is not None else None,
            "memory_max_mb": self.mem_max >> 20, "preferred_graphics": "gles",
            "software_gpu": False, "details": {},
        }
        if args.hardware_profile is not None:
            # A simulated console can constrain the real game scope.
            self.hardware_profile.update(args.hardware_profile)
            if "memory_max_mb" in args.hardware_profile:
                self.mem_max = min(self.mem_max, args.hardware_profile["memory_max_mb"] << 20)
            elif "memory_total_mb" in args.hardware_profile:
                simulated_max = hardware.auto_memory_max(args.hardware_profile["memory_total_mb"] << 20)
                self.mem_max = min(self.mem_max, simulated_max)
            if total is not None and total < hardware.MEMORY_RESERVE:
                self.mem_max = 0
            self.hardware_profile["memory_max_mb"] = self.mem_max >> 20
        self.probe_stop = threading.Event()
        self.vram_budget = resolve_vram_budget(getattr(args, "vram_budget", "auto"), self.mem_max)
        if self.thread_sampler.identity.get("gpu_render_error"):
            self.events.write("gpu_render_error", detail=self.thread_sampler.identity["gpu_render_error"])
        max_entry = parse_bytes(args.max_entry_bytes) if args.max_entry_bytes else validate.CAPS["entry_bytes"]
        # One set of caps for every check of a cart: the download's, a cart
        # adopted after a crash, a dev cart.
        self.caps = {**validate.CAPS, "entry_bytes": max_entry}
        args.download_reserve = (parse_bytes(args.download_reserve)
                                 if isinstance(args.download_reserve, str) else args.download_reserve)
        self.dev_trees = os.path.join(os.path.dirname(os.path.abspath(args.carts)), "dev-trees")
        self.library = store.Library(self)
        self.dev_prepares = {}  # dev cart name -> active background prepare_dev_cart state
        dev_install.set_retirement(self.dev_trees, self.retire_dev_install,
                                   lambda **fields: self.events.write("dev_install_retirement", **fields))
        # Wakes the serve loop when a client has output waiting.
        self.stopping = False
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)

    def probe_hardware(self):
        cmd = [sys.executable, "-m", "runner.hardware", "--memory-max-mb", str(self.mem_max >> 20)]
        if self.allow_software_gpu:
            cmd.append("--allow-software")
        try:
            result = subprocess.run(cmd, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    capture_output=True, timeout=5, check=True)
            profile = json.loads(result.stdout)
            if not isinstance(profile, dict) or not isinstance(profile.get("graphics"), dict):
                raise ValueError("incomplete graphics probe")
            return profile
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            stderr = getattr(e, "stderr", None)
            detail = str(e)
            if stderr:
                detail += "\n" + stderr[-1024:].decode("utf-8", "replace").strip()
            self.events.write("hardware_probe_failed", detail=detail)
            return None

    def retry_hardware_probe(self):
        while not self.probe_stop.wait(30):
            profile = self.probe_hardware()
            if profile is not None:
                with self.lock:
                    if self.stopping:
                        return
                    self.hardware_profile = profile
                    self.library.recheck_hardware()
                    self.events.write("hardware_probe_recovered")
                    self.broadcast({"event": "hardware_changed"})
                return

    def running_game_id(self):
        return self.game.game_id if self.game else None

    # ── client I/O ──
    #
    # Nothing here ever waits on a client. Sends happen under the lock, and
    # a client that stopped reading (a stuck tool, a hung launcher) would
    # otherwise fill its socket buffer within minutes of download progress
    # and block the supervisor there until the systemd watchdog killed it,
    # game and all. So each client has an output buffer: a line goes out as
    # far as the socket takes it now, and the serve loop sends the rest when
    # the socket is writable. Progress is skipped for a client that's
    # behind, and one that's far behind is dropped (the launcher reconnects).
    # Every send is under the lock, so lines never interleave.

    def send_line(self, c, line, droppable=False):
        if c not in self.clients:
            return
        if droppable and len(c.out) > CLIENT_LAGGING:
            return
        c.out += line
        self.flush_client(c)
        if c.out:
            if len(c.out) > CLIENT_BACKLOG:
                self.events.write("client_dropped", why="not reading", backlog=len(c.out))
                self.drop_client(c)
            else:
                self.wake_serve()

    def flush_client(self, c):
        while c.out:
            try:
                n = c.sock.send(c.out)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                self.drop_client(c)
                return
            del c.out[:n]

    def broadcast(self, msg, droppable=False):
        line = (json.dumps(msg) + "\n").encode()
        with self.lock:
            for c in list(self.clients):
                self.send_line(c, line, droppable)

    def reply(self, conn, msg):
        with self.lock:
            self.send_line(conn, (json.dumps(msg) + "\n").encode())

    def drop_client(self, c):
        """Stop sending to a client. The serve loop owns the socket: shutting
        it down makes it read as closed there, and the loop unregisters and
        closes it, so no closed fd is left in the selector to be reused."""
        if c in self.clients:
            self.clients.remove(c)
        c.out.clear()
        for cart, prep in list(self.dev_prepares.items()):
            if prep["conn"] is c:
                prep["cancel"].set()
                del self.dev_prepares[cart]
        try:
            c.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def wake_serve(self):
        try:
            os.write(self.wake_w, b"x")
        except OSError:
            pass  # full: it's awake already

    def set_state(self, state):
        if state != "launching":
            self.raise_hold = False
        self.state = state
        # A download's verifying goes slow while a game loads or plays.
        self.library.set_front(state in ("launching", "running"))
        cart = self.game.cart if self.game else None
        gid = self.game.game_id if self.game else None
        self.events.write("state", state=state, cart=cart, game=gid)
        self.broadcast({"event": "state", "state": state, "cart": cart, "game": gid})

    # ── focus ──
    def hold_raise(self):
        """The game's window maps below the launcher's (console/pi/labwc/rc.xml),
        which may still show the starting screen. Raised with its first
        frame, the game would cover that screen before the launcher had
        cleared it: the launcher's last frame is what a later Home shows
        for a moment, and a covered window's frames stall Qt 100 ms each.
        So the launcher asks this as a launch begins, and says "cleared"
        once its window is clear; the game is raised then, or after
        --raise-hold."""
        with self.lock:
            if self.state != "launching":
                return {"ok": False, "error": f"no game launching (state {self.state})"}
            self.raise_hold = True
            return {"ok": True}

    def cleared(self):
        with self.lock:
            if self.game and self.game.raise_pending:
                self.raise_game(self.game, "cleared")
        return {"ok": True}

    def raise_game(self, game, via):
        with self.lock:
            if self.game is not game or not game.raise_pending or game.kill_reason:
                return  # nor one on its way out (a quit just after its first frame)
            game.raise_pending = False
            self.events.write("raise", cart=game.cart, game=game.game_id, via=via,
                              waited=time.monotonic() - game.first_frame)
            # Home may have come first: the launcher is up, and stays.
            if self.state == "running":
                self.raise_window(game)

    def refocus(self):
        """A launcher that started with a game in front: labwc focused its
        new window and raised it as it mapped. The game gets both back here
        rather than from the launcher's own wlrctl, which landed up to
        240 ms later in the soak, after a Home pressed meanwhile had raised
        the menu, and put the game over it. Under the lock, so Home and this
        can't cross. Not while the raise is held (the hold raises it), nor
        once the game isn't in front."""
        with self.lock:
            game = self.game
            if not game or self.state != "running" or game.raise_pending:
                return {"ok": True, "focused": False}
            return {"ok": True, "focused": self.focus("couchmix-game")}

    def raise_window(self, game):
        """Activate the game's window, which labwc also raises. Once more
        after RAISE_RETRY_S if wlrctl fails, and logged if that fails too:
        the window maps below the launcher's, so unraised it would stay
        there."""
        if not self.focus("couchmix-game"):
            later(RAISE_RETRY_S, self.raise_again, game)

    def raise_again(self, game):
        with self.lock:
            if self.game is not game or self.state != "running":
                return
            if not self.focus("couchmix-game"):
                self.events.write("raise_failed", cart=game.cart, game=game.game_id)

    def focus(self, app_id):
        t0 = time.monotonic()
        ok = True
        if self.args.focus == "wlrctl":
            r = subprocess.run(["wlrctl", "toplevel", "focus", f"app_id:{app_id}"],
                               capture_output=True, text=True)
            ok = r.returncode == 0
        self.events.write("focus", app_id=app_id, ok=ok, took=time.monotonic() - t0)
        return ok

    # ── launch ──
    @staticmethod
    def _valid_dev_cart_name(cart):
        return (
            isinstance(cart, str)
            and cart not in ("", ".", "..")
            and "/" not in cart
            and "\\" not in cart
            and "\0" not in cart
            and os.path.basename(cart) == cart
        )

    def dev_cart_path(self, cart):
        """Validated path under --carts for a dev cart, or None if invalid or a symlink."""
        if not self._valid_dev_cart_name(cart) or not cart.endswith(".cmx"):
            return None
        path = os.path.join(self.args.carts, cart)
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        return path

    @staticmethod
    def _read_manifest_nofollow(tree):
        # An installed tree may be older than "id": it plays without one.
        return cartmanifest.Manifest(tree_manifest(tree), require_id=False)

    def dev_covers(self, carts):
        """{cart: its cover image's absolute path} for the listed dev carts
        that have a local cover image beside their manifest."""
        covers = {}
        for c in carts:
            path = os.path.abspath(os.path.join(self.args.carts, c))
            try:
                cover = cmx_cover(path)
            except COVER_TROUBLE:
                cover = None
            if cover:
                covers[c] = cover
        return covers

    @staticmethod
    def dev_cart_key(path, manifest_path=None):
        return dev_install.source_key(path, manifest_path=manifest_path)

    def retire_dev_install(self, target, operation):
        with self.lock:
            game = self.game
            if (self.library.closing or (game and (game.preparing
                    or (game.tree and os.path.abspath(game.tree) == os.path.join(target, "root"))))):
                return False
            return operation()

    def _can_replace_dev_install(self, target):
        """Must be called with self.lock held (inside publish)."""
        game = self.game
        return not (game and game.tree
                    and os.path.abspath(game.tree) == os.path.join(os.path.abspath(target), "root"))

    def _rollback_dev_promote(self, operation):
        with self.lock:
            operation()

    def remove_dev_preparations(self, paths, recovery_paths):
        dev_install.remove_preparations(paths)
        dev_install.retire_pending(self.dev_trees, recover=True, recovery_paths=recovery_paths)

    def new_game(self, key, gid, profile, label, save_dir, cache_dir, man=None, tree=None):
        self.display_lost_since = None
        self.display_resumed_at = None
        self.launch_seq += 1
        os.makedirs(self.run_dir, exist_ok=True)
        stem = f"{self.launch_seq:06d}-{label}"
        return Game(key, os.path.join(self.run_dir, stem + ".log"),
                    os.path.join(self.run_dir, stem + ".frames"), game_id=gid, save_path=save_dir,
                    cache_path=cache_dir, frames_max=self.frames_max,
                    profile=profile, man=man, tree=tree, stem=stem)

    @staticmethod
    def _dev_refusal_reason(reason):
        # A size refusal is cart_too_large; DEV_REASONS says the rest.
        return {"too_large": "cart_too_large", "file_too_large": "cart_too_large"}.get(
            reason, reason if reason in DEV_REASONS else "malformed")

    @staticmethod
    def _valid_sha256(value):
        return (isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value))

    def prepare_dev_cart(self, cart, conn, staged=None, staged_manifest=None,
                         expected_sha256=None, expected_size=None, want_delta=False,
                         delta_plan=None, staged_delta=None):
        """Prepare (and optionally promote from a staged upload) a dev cart
        without launching it or interrupting a running game."""
        if not self._valid_dev_cart_name(cart) or not cart.endswith(".cmx"):
            return {"ok": False, "error": "bad_cart", "detail": f"invalid dev cart: {cart!r}"}
        target_path = os.path.join(self.args.carts, cart)
        if os.path.islink(target_path):
            return {"ok": False, "error": "bad_cart", "detail": f"{cart}: symlinked dev carts are refused"}
        if os.path.isdir(target_path):
            return {"ok": False, "error": "bad_cart", "detail": "dev carts must be archives"}
        delta_stage = delta_plan if delta_plan is not None else staged_delta
        if delta_stage is not None:
            if (not isinstance(delta_stage, str) or not dev_delta.STAGE.fullmatch(delta_stage)
                    or not self._valid_sha256(expected_sha256)
                    or delta_plan is not None and staged_delta is not None
                    or staged is not None or staged_manifest is not None):
                return {"ok": False, "error": "bad_staged", "detail": "invalid delta preparation"}
        if (staged is None) != (staged_manifest is None):
            return {"ok": False, "error": "bad_staged", "detail": "stage both the archive and its manifest"}
        staged_path = None
        staged_manifest_path = None
        if staged is not None:
            if (not self._valid_dev_cart_name(staged)
                    or not staged.startswith(dev_install.STAGED_PREFIX)
                    or not staged.endswith(dev_install.STAGED_SUFFIX)):
                return {"ok": False, "error": "bad_staged", "detail": f"invalid staged cart: {staged!r}"}
            staged_path = os.path.join(self.args.carts, staged)
            try:
                st = os.lstat(staged_path)
            except FileNotFoundError:
                return {"ok": False, "error": "no_such_staged", "detail": f"no such staged cart: {staged}"}
            except OSError as e:
                return {"ok": False, "error": "disk_error", "detail": str(e)}
            if not stat.S_ISREG(st.st_mode):
                return {"ok": False, "error": "bad_staged",
                        "detail": f"staged cart must be a regular file: {staged!r}"}
            if (not self._valid_dev_cart_name(staged_manifest)
                    or not staged_manifest.startswith(dev_install.STAGED_PREFIX)
                    or not staged_manifest.endswith(dev_install.STAGED_SUFFIX)):
                return {"ok": False, "error": "bad_staged",
                        "detail": f"invalid staged manifest: {staged_manifest!r}"}
            staged_manifest_path = os.path.join(self.args.carts, staged_manifest)
            try:
                mst = os.lstat(staged_manifest_path)
            except FileNotFoundError:
                return {"ok": False, "error": "no_such_staged",
                        "detail": f"no such staged manifest: {staged_manifest}"}
            except OSError as e:
                return {"ok": False, "error": "disk_error", "detail": str(e)}
            if not stat.S_ISREG(mst.st_mode):
                return {"ok": False, "error": "bad_staged",
                        "detail": "staged manifest must be a regular file"}
        if expected_sha256 is not None and not self._valid_sha256(expected_sha256):
            return {"ok": False, "error": "bad_sha256", "detail": "expected_sha256 must be 64 lowercase hex chars"}
        if expected_size is not None and (type(expected_size) is not int or expected_size < 0):
            return {"ok": False, "error": "bad_size", "detail": "expected_size must be a non-negative integer"}
        with self.lock:
            if self.library.closing:
                return {"ok": False, "error": "closing", "detail": "the supervisor is shutting down"}
            if cart in self.dev_prepares:
                return {"ok": False, "error": "busy", "detail": f"{cart} is already being prepared"}
            prep = {"cart": cart, "conn": conn, "cancel": threading.Event(),
                    "want_delta": want_delta is True, "delta": delta_stage, "plan_only": delta_plan is not None}
            self.dev_prepares[cart] = prep
            threading.Thread(
                target=self._run_prepare_dev_cart,
                args=(prep, target_path, staged_path, staged_manifest_path, expected_sha256, expected_size),
                daemon=True,
            ).start()
            return None

    def _run_prepare_dev_cart(self, prep, target_path, staged_path, staged_manifest_path,
                              expected_sha256, expected_size):
        cart, conn, cancel = prep["cart"], prep["conn"], prep["cancel"]
        started = time.monotonic()
        deadline = started + DEV_PREPARE_SECONDS
        borrower = dev_install.Borrower(self.dev_trees)
        promoted = False
        final_key = None
        last_report = {}
        stack = contextlib.ExitStack()
        delta_candidate = None
        result = None

        def progress(*_):
            if cancel.is_set() or self.library.closing:
                raise PreparationStopped()
            if time.monotonic() > deadline:
                raise TimeoutError(f"preparing the dev cart exceeded {DEV_PREPARE_SECONDS:g}s")

        def report(**fields):
            last_report.update(fields)
            self.events.write("dev_install", cart=cart, launch_id=None, **fields)
            self.broadcast({
                "event": "dev_install",
                "t": time.monotonic(),
                "cart": cart,
                "launch_id": None,
                **fields,
            })

        try:
            progress()
            target_manifest = cartmanifest.sidecar_path(target_path)
            if prep.get("delta"):
                stage = os.path.join(self.args.carts, prep["delta"])
                if not prep["plan_only"]:
                    stack.callback(dev_install.remove_preparations, [stage])
                delta = dev_delta.prepare(
                    stack, self.dev_trees, target_path, stage, expected_sha256, self.caps,
                    self.args.download_reserve, borrower, progress, prep["plan_only"])
                if prep["plan_only"]:
                    result = {"ok": True, "missing": delta}
                    return
                staged_path, staged_manifest_path, delta_candidate = delta
            if staged_path is None:
                if not os.path.exists(target_path) or not os.path.exists(target_manifest):
                    if expected_sha256 is not None:
                        result = {"ok": True, "ready": False, "need_upload": True}
                    elif not os.path.exists(target_path):
                        result = {"ok": False, "error": "no_such_cart", "detail": f"no such cart: {cart}"}
                    else:
                        result = {"ok": False, "reason": "manifest_damaged",
                                  "detail": f"{cart}: missing sibling {os.path.basename(target_manifest)}"}
                    return
                if os.path.islink(target_path) or os.path.islink(target_manifest):
                    result = {"ok": False, "error": "bad_cart",
                              "detail": f"{cart}: symlinked dev carts are refused"}
                    return
                source_key = self.dev_cart_key(target_path)
                if expected_sha256 is not None:
                    if expected_size is not None and source_key[2] != expected_size:
                        result = {"ok": True, "ready": False, "need_upload": True}
                        return
                    rec = dev_install.locator_record(self.dev_trees, target_path)
                    if rec is not None and rec["source"] == list(source_key):
                        if rec["sha256"] != expected_sha256:
                            result = {"ok": True, "ready": False, "need_upload": True}
                            return
                    else:
                        actual = dev_install.cart_digest(target_path, progress=progress)
                        progress()
                        if actual != expected_sha256:
                            result = {"ok": True, "ready": False, "need_upload": True}
                            return
                final_key = source_key

                def publish(operation):
                    with self.lock:
                        if cancel.is_set() or self.library.closing:
                            raise PreparationStopped()
                        progress()
                        if self.dev_cart_key(target_path) != source_key:
                            raise OSError("the cart changed while it was being prepared; push it again")
                        operation()

                res, tree = dev_install.prepare(
                    self.dev_trees, target_path, source_key, self.caps,
                    self.args.download_reserve, progress, publish, report,
                    borrower=borrower, can_replace=self._can_replace_dev_install,
                    expected_sha256=expected_sha256)
            else:
                staged_key = self.dev_cart_key(staged_path, manifest_path=staged_manifest_path)

                def publish(operation):
                    with self.lock:
                        if cancel.is_set() or self.library.closing:
                            raise PreparationStopped()
                        progress()
                        if promoted:
                            if self.dev_cart_key(target_path) != final_key:
                                raise OSError("the cart changed while it was being prepared; push it again")
                        elif self.dev_cart_key(staged_path, manifest_path=staged_manifest_path) != staged_key:
                            raise OSError("the staged cart changed while it was being prepared; push it again")
                        operation()

                def promote():
                    nonlocal promoted, final_key
                    if (os.path.islink(target_path) or os.path.isdir(target_path)
                            or os.path.islink(target_manifest) or os.path.isdir(target_manifest)):
                        raise OSError(f"{cart}: target path is not a regular file")
                    dev_archive.propagate_plan(
                        (staged_path, target_path),
                        lambda: os.replace(staged_path, target_path),
                    )
                    os.replace(staged_manifest_path, target_manifest)
                    promoted = True
                    final_key = self.dev_cart_key(target_path)
                    return final_key

                res, tree = dev_install.prepare(
                    self.dev_trees, staged_path, staged_key, self.caps,
                    self.args.download_reserve, progress, publish, report,
                    borrower=borrower, target_path=target_path, promote=promote,
                    rollback=self._rollback_dev_promote,
                    can_replace=self._can_replace_dev_install,
                    expected_sha256=expected_sha256,
                    manifest_path=staged_manifest_path, delta_candidate=delta_candidate)

            if not promoted:
                progress()
            if not res["ok"]:
                reason = self._dev_refusal_reason(res["reason"])
                result = {"ok": False, "reason": reason, "detail": res["detail"]}
                return
            if not promoted and tree and not dev_install.cache_valid(dev_install.cache_files(tree)):
                raise OSError("installed content changed during preparation; reinstall the developer cart")
            digest = last_report.get("sha256") or os.path.basename(os.path.dirname(tree))
            reused = bool(last_report.get("reused"))
            with self.lock:
                if cancel.is_set() or self.library.closing:
                    return
                if self.dev_cart_key(target_path) != final_key:
                    raise OSError("the cart changed while it was being prepared; push it again")
                self.dev_build(cart)
                if promoted:
                    self.broadcast({"event": "carts_changed"})
            result = {
                "ok": True,
                "ready": True,
                "reused": reused,
                "sha256": digest,
                "took_s": round(time.monotonic() - started, 4),
            }
        except PreparationStopped:
            pass
        except validate.Refused as e:
            self.events.write("dev_prepare_failed", cart=cart, error=repr(e))
            result = {"ok": False, "reason": self._dev_refusal_reason(e.reason), "detail": e.detail}
        except Exception as e:
            self.events.write("dev_prepare_failed", cart=cart, error=repr(e))
            reason = "prepare_timeout" if isinstance(e, TimeoutError) else "zip_damaged"
            result = {"ok": False, "reason": reason, "detail": f"preparing it failed: {e}"}
        finally:
            try:
                if not promoted:
                    for sp in (staged_path, staged_manifest_path):
                        if sp is not None:
                            try:
                                os.unlink(sp)
                            except OSError:
                                pass
                try:
                    stack.close()
                finally:
                    borrower.close()
            finally:
                with self.lock:
                    if self.dev_prepares.get(cart) is prep:
                        del self.dev_prepares[cart]
                    if result is not None and conn is not None and not cancel.is_set():
                        if result.get("need_upload") and prep.get("want_delta"):
                            result["delta_v1"] = True
                        self.reply(conn, {**result, "reply_to": "prepare_dev_cart"})

    def prepare_dev_launch(self, game, path, source_key):
        """Validate and unpack off the loop and lock; publish only this request.

        A cancel detaches the reservation promptly, even if the card is stuck
        in fsync. Late workers can only remove their own staging directory.
        """
        deadline = game.prepare_deadline
        borrower = dev_install.Borrower(self.dev_trees)

        def progress(*_):
            if game.prepare_cancel.is_set():
                raise PreparationStopped()
            if time.monotonic() > deadline:
                raise TimeoutError(f"preparing the dev cart exceeded {DEV_PREPARE_SECONDS:g}s")

        try:
            progress()
            if self.dev_cart_key(path) != source_key:
                raise OSError("the cart changed while it was being prepared; launch it again")
            def publish(operation):
                with self.lock:
                    if (self.game is not game or game.kill_reason or game.prepare_cancel.is_set()
                            or self.library.closing):
                        raise PreparationStopped()
                    progress()
                    if self.dev_cart_key(path) != source_key:
                        raise OSError("the cart changed while it was being prepared; launch it again")
                    operation()

            def report(**fields):
                self.events.write(
                    "dev_install", cart=game.cart, launch_id=game.launch_id, **fields
                )
                self.broadcast(
                    {
                        "event": "dev_install",
                        "t": time.monotonic(),
                        "cart": game.cart,
                        "launch_id": game.launch_id,
                        **fields,
                    }
                )

            res, tree = dev_install.prepare(
                self.dev_trees, path, source_key, self.caps,
                self.args.download_reserve, progress, publish, report,
                borrower=borrower, can_replace=self._can_replace_dev_install)
            progress()
            files = dev_install.cache_files(tree) if tree else {}
            if files and not dev_install.cache_valid(files):
                raise OSError("installed content changed during preparation; reinstall the developer cart")
            with self.lock:
                if (self.game is not game or game.kill_reason or game.prepare_cancel.is_set()
                        or self.library.closing):
                    return
                if self.dev_cart_key(path) != source_key:
                    raise OSError("the cart changed while it was being prepared; launch it again")
                r = self.launch(cart=game.cart, profile=game.profile, preparing=game, prepared=(res, tree))
                if r is not None and not r.get("ok"):
                    if not r.get("reason"):
                        self.reject(game.cart, None, r.get("error", "internal_error"),
                                    r.get("detail") or r.get("error", "launch failed"))
                    if self.game is game:
                        self.game = None
                    if self.state != "idle":
                        self.back_to_idle()
        except PreparationStopped:
            pass
        except Exception as e:
            with self.lock:
                if self.game is game and not game.kill_reason:
                    self.events.write("dev_prepare_failed", cart=game.cart, error=repr(e))
                    reason = "launch_timeout" if isinstance(e, TimeoutError) else "zip_damaged"
                    self.reject(game.cart, None, reason, f"preparing it failed: {e}")
                    self.game = None
                    self.back_to_idle()
        finally:
            borrower.close()

    def check_library_game(self, gid):
        """Returns (rec, info, None) or (rec, info, (reason, detail)), or
        (None, None, error) when there's nothing to launch."""
        rec = self.library.games.get(gid)
        if not rec:
            return None, None, "no such game"
        if store.record_kind(rec) == "addon":
            parent = self.library.games.get(rec.get("parent") or "") or {}
            return rec, None, ("bad_addon", f"this is an add-on for {parent.get('name') or 'a game'}, "
                                            "not a game: it's played from inside its game")
        if rec["state"] == "unplayable":
            u = rec.get("unplayable") or {}
            reason = u.get("reason")
            return rec, None, (reason if reason in validate.HARDWARE_REASONS else "unplayable",
                               u.get("detail") or reason or "this game can't run here")
        if rec["state"] != "installed":
            return None, None, f"not installed (state {rec['state']})"
        problem = self.library.check_installed(gid)
        if problem:
            return rec, None, problem
        return rec, {"bytes": rec.get("size")}, None

    def game_addons(self, gid, man):
        """What the game gid gets at /addons: each installed add-on attached
        to it whose tree is there and whose manifest is still an add-on for
        this game's id, as the jail takes them, by id, at most
        jail.ADDONS_MAX. One that isn't is skipped and said
        (addon_skipped), never in the game's way. Under the lock: a
        manifest read each, nothing more."""
        lib = self.library
        rec = lib.games.get(gid) or {}
        want = man.id or rec.get("manifest_id")
        out, seen = [], set()
        for a in lib.addons_of(gid):
            if a["state"] != "installed" or store.record_kind(a) != "addon":
                continue  # downloading, failed: not one to give it
            tree = lib.cart(a["id"])
            try:
                obj = tree_manifest(tree)
                am = cartmanifest.Manifest(obj)
                if not am.is_addon or am.addon_for != want:
                    raise cartmanifest.Refused("bad_addon", f"its manifest isn't an add-on for {want} any more")
                if a.get("manifest_id") and am.id != a["manifest_id"]:
                    raise cartmanifest.Refused("bad_addon", f"its manifest id changed from {a['manifest_id']} to {am.id}")
                inst = lib.installed_info(a["id"])
                if inst is None or (a.get("sha256") and inst["sha256"] != a["sha256"]):
                    raise cartmanifest.Refused("cart_changed", "its installed files don't match the library record")
                if am.id in seen:
                    raise cartmanifest.Refused("addon_id_taken", f"another add-on here has the id {am.id}")
            except cartmanifest.Refused as e:
                self.events.write("addon_skipped", game=gid, addon=a["id"], reason=e.reason, detail=e.detail)
                continue
            except OSError as e:
                self.events.write("addon_skipped", game=gid, addon=a["id"], reason="not_installed",
                                  detail=f"its files are gone: {e.strerror}")
                continue
            seen.add(am.id)
            out.append({"id": am.id, "root": os.path.abspath(tree), "gid": a["id"]})
        out.sort(key=lambda x: x["id"])
        if len(out) > cartjail.ADDONS_MAX:
            self.events.write("addons_dropped", game=gid, kept=cartjail.ADDONS_MAX,
                              dropped=[x["id"] for x in out[cartjail.ADDONS_MAX:]])
            out = out[:cartjail.ADDONS_MAX]
        return out

    def precheck_limits(self, key):
        """The checks that depend on this supervisor's history."""
        if self.failures.get(key, 0) >= self.args.max_failures:
            return ("repeated_failures",
                    f"failed {self.failures[key]} times in a row; reset to try again")
        return None

    def reject(self, key, gid, reason, detail, **extra):
        ev = {"event": "rejected", "cart": key, "game": gid, "reason": reason, "detail": detail}
        for k, v in extra.items():
            if v is not None:
                ev[k] = v
        self.broadcast(ev)
        return {"ok": False, "reason": reason, "detail": detail}

    def launch(self, cart=None, game=None, profile=None, conn=None,
               preparing=None, prepared=None):
        """profile: the active one's, but for a dev cart's launch after its
        preparation, which is the game's. A launch that waits for its pads (pads_wait) says
        launching and returns None: conn, the client that asked, is answered
        once bwrap has started (start_when_ready)."""
        with self.lock:
            if self.game and self.game is not preparing:
                return {"ok": False, "error": "a game is already running"}
            profile = profile or self.library.active
            if not self.library.profile(profile):
                return {"ok": False, "error": f"no such profile: {profile}"}
            if game:
                dls = getattr(self.library, "dls", None)
                if dls is not None:
                    is_downloading = game in dls
                else:
                    dl = getattr(self.library, "dl", None)
                    is_downloading = bool(dl and dl.gid == game)
                if is_downloading:
                    return {"ok": False, "error": "downloading", "detail": "wait for the download or update to finish"}
                busy = self.library.busy_addon(game) if hasattr(self.library, "busy_addon") else None
                if busy is not None:
                    return {"ok": False, "error": "downloading",
                            "detail": f"wait for {busy.get('name') or 'its add-on'} to finish downloading"}
                rec, info, problem = self.check_library_game(game)
                if rec is None:
                    return {"ok": False, "error": problem}
                key, gid, tree = game, game, self.library.cart(game)
                save_dir = self.game_save_dir(game, profile)
                cache_dir = self.library.cache_dir(game)
                label = game
            else:
                path = self.dev_cart_path(cart)
                if path is None:
                    return {"ok": False, "error": f"no such cart: {cart}"}
                key, gid = cart, None
                label = os.path.splitext(cart)[0]
                save_dir = os.path.join(self.library.profile_dir(profile), f"dev-{label}")
                cache_dir = self.library.dev_cache_dir(label)
                self.dev_build(cart)
                if preparing is None:
                    try:
                        source_key = self.dev_cart_key(path)
                    except OSError as e:
                        return self.reject(key, None, "manifest_damaged", f"{cart}: {e}")
                    g = self.game = self.new_game(key, None, profile, label, save_dir, cache_dir)
                    g.preparing = True
                    g.prepare_deadline = time.monotonic() + DEV_PREPARE_SECONDS
                    self.set_state("launching")
                    g.prepare_thread = threading.Thread(target=self.prepare_dev_launch,
                        args=(g, path, source_key), daemon=True)
                    g.prepare_thread.start()
                    return {"ok": True, "pid": None, "unit": None, "preparing": True,
                            "prepare_within_s": DEV_PREPARE_SECONDS}
                res, tree = prepared
                info = {"bytes": res["size"], "validation": {"reason": res["reason"], "took_s": res["took_s"]}}
                problem = None if res["ok"] else (self._dev_refusal_reason(res["reason"]), res["detail"])
            problem = problem or self.precheck_limits(key)
            man = None
            if not problem:
                try:
                    man = self._read_manifest_nofollow(tree)
                    if man.is_addon:
                        raise man.not_a_game() if gid else cartmanifest.Refused("bad_addon", dev_install.ADDON_NOT_YET)
                    compatibility = hardware.evaluate(man.hardware, self.hardware_profile)
                    if compatibility["status"] == "refuse":
                        problem = (compatibility["reason"], compatibility["detail"])
                except cartmanifest.Refused as e:
                    problem = (e.reason, e.detail)
                except OSError as e:
                    problem = ("not_installed", f"the cart files are gone: {e.strerror}")
            self.events.write("precheck", cart=key, game=gid, info=info, problem=problem)
            if problem:
                return self.reject(key, gid, *problem)

            os.makedirs(cache_dir, exist_ok=True)
            if save_dir is not None:
                os.makedirs(save_dir, exist_ok=True)

            g = self.game = preparing or self.new_game(key, gid, profile, label, save_dir, cache_dir, man, tree)
            g.man, g.tree, g.preparing = man, tree, False
            g.data_path = self.library.data_dir(gid) if gid else self.library.dev_data_dir(label)
            g.internet = rec.get("internet", True) if gid else True
            g.addons = self.game_addons(gid, man) if gid else []
            wait = self.pads_wait()
            g.initial_data = self.library.data_sizes.get(g.data_path)
            measure = g.initial_data is None and os.path.lexists(g.data_path)
            if not wait and not measure:
                r = self.start_game(g)
                if r.get("ok") and self.state != "launching":
                    self.set_state("launching")
                return r
            # couchmix-input makes the game's pads on this, and says so.
            g.pads_due = time.monotonic() + wait
            self.set_state("launching")
            threading.Thread(target=self.start_when_ready, args=(g, conn), daemon=True).start()
            return None

    def pads_wait(self):
        """How long a launch may wait for its pads before bwrap starts:
        --pads-wait while couchmix-input is here to make them and there are
        pads in the slots for it to make; else nothing."""
        if not any(c.makes_pads for c in self.clients):
            return 0.0
        if not any(isinstance(v, dict) and v.get("key") and v.get("connected", True) for v in self.slots.values()):
            return 0.0
        return max(0.0, self.args.pads_wait)

    def pads_ready(self, pads):
        """couchmix-input made the launching game's pads: the game may start
        once their nodes are where its jail looks, each the device it names
        (a node named for its slot may still be the slot's last clone's,
        until udev's remove for it has run). Anything else (a launch that
        went ahead without them, no launch at all) is too late, and
        nothing."""
        g = self.game
        nodes, devs = [], {}
        for p in pads if isinstance(pads, list) else []:
            if not (isinstance(p, dict) and isinstance(p.get("node"), str) and os.path.isabs(p["node"])):
                continue
            nodes.append(p["node"])
            dev = p.get("dev")
            if isinstance(dev, list) and len(dev) == 2 and all(type(x) is int and x >= 0 for x in dev):
                devs[p["node"]] = os.makedev(*dev)
        if not g or g.proc is not None or g.go.is_set():
            return {"ok": True, "waited": False}
        g.pads, g.pad_devs = nodes, devs
        g.go.set()
        return {"ok": True, "waited": True}

    @staticmethod
    def pad_there(game, node):
        """node is in place: there, and the device pads_ready said, if it
        said one."""
        want = game.pad_devs.get(node)
        try:
            st = os.stat(node)
        except OSError:
            return False
        return want is None or st.st_rdev == want

    def start_when_ready(self, game, conn):
        """A launch waiting for its pads, on a thread of its own: bwrap
        starts once pads_ready has come and the nodes it named are there, or
        at game.pads_due without them, whichever is first. Not under the
        lock, which pads_ready and a cancel need. Killed meanwhile (a quit
        cancels it), the launch ends here with nothing started."""
        # A prior run may have ended before its final /data scan. Establish
        # the reserve baseline before bwrap starts, off the command loop.
        initial = game.initial_data
        if game.data_path and initial is None:
            initial = data_usage(game.data_path)
        game.go.wait(max(0.0, game.pads_due - time.monotonic()))
        nodes = game.pads or []
        # On the console udev makes the nodes (couchmix-pad-node), a moment
        # after couchmix-input has made the clones.
        while (nodes and not game.kill_reason and time.monotonic() < game.pads_due
               and not all(self.pad_there(game, n) for n in nodes)):
            time.sleep(0.005)
        with self.lock:
            if self.game is not game:
                return  # nothing but this ends a launch that hasn't started
            if game.kill_reason:
                self.game_ended(game, None)
                r = {"ok": True, "pid": None, "unit": None, "ended": game.kill_reason}
            else:
                game.initial_data = initial
                self.events.write("pads", cart=game.cart, game=game.game_id, ready=game.pads is not None,
                                  nodes=nodes, missing=[n for n in nodes if not self.pad_there(game, n)],
                                  waited=time.monotonic() - game.started)
                r = self.start_game(game)
                if not r.get("ok"):
                    if conn is None and not r.get("reason"):
                        self.reject(game.cart, game.game_id, r.get("error", "internal_error"),
                                    r.get("detail") or r.get("error", "launch failed"))
                    self.back_to_idle()
            if conn is not None:
                self.reply(conn, {**r, "reply_to": "launch"})

    def start_game(self, g):
        """spawn_game, whose own failures are refusals. Anything else it
        raises before wait_game follows the game ends the launch here as an
        internal_error (command_crashed in the log), and kills bwrap if it
        had started. The Game has been in self.game since the launch: left
        there with nothing to end it, it would refuse every launch after
        it, and a launch that waited for its pads would be launching for
        ever."""
        try:
            return self.spawn_game(g)
        except Exception as e:  # noqa: BLE001
            if g.waiter is not None:
                raise  # wait_game ends it, as it ends any game
            self.events.write("command_crashed", cmd="launch", cart=g.cart, game=g.game_id, error=repr(e),
                              trace=traceback.format_exc())
            if g.proc is not None:
                try:
                    os.killpg(g.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    g.proc.wait(5)
                except subprocess.TimeoutExpired:
                    pass
            if g.jail is not None:
                g.jail.release()
            if g.frames is not None:
                g.frames.close()
            if self.game is g:
                self.game = None
            self.write_pidfile()
            return {"ok": False, "error": "internal_error", "detail": repr(e)}

    def spawn_game(self, g):
        """bwrap, the game in its jail, and the threads that follow it.
        Under the lock. -> launch's reply. A jail that can't be built or a
        bwrap that won't start is a refusal, and the launch is gone again
        (abandon)."""
        key, gid, profile, save_dir, man = g.cart, g.game_id, g.profile, g.save_path, g.man
        if g.data_path:
            if g.initial_data is None:
                g.initial_data = data_usage(g.data_path)  # fresh installation with no /data yet
            self.library.publish_data(g.data_path, g.initial_data)
            detail = data_over(g.data_path, g.initial_data, g.initial_data)
            if detail:
                return self.abandon(g, "data_too_large", detail)
        r, w = os.pipe()
        ctl_r, ctl_w = os.pipe()
        env = dict(os.environ)
        # Explicit, so SDL2 goes to Wayland without trying X11 first: the
        # jail has no X server to reach.
        if self.args.video_driver:
            env["SDL_VIDEODRIVER"] = self.args.video_driver
        extra_env = {}
        for kv in self.args.game_env:
            k, _, v = kv.partition("=")
            extra_env[k] = v
        if not gid and getattr(self.args, "dev_backtraces", False):
            extra_env["COUCHMIX_DEV_TRACE"] = "1"
        if getattr(self, "vram_budget", 0) > 0:
            extra_env.setdefault("COUCHMIX_VRAM_BUDGET", str(self.vram_budget))
        extra_env.setdefault("COUCHMIX_HARDWARE_TIER", self.hardware_profile["tier"])
        extra_env.setdefault("COUCHMIX_PREFERRED_GRAPHICS", self.hardware_profile["preferred_graphics"])
        extra_env.setdefault("COUCHMIX_MEMORY_MAX", str(self.mem_max))
        jail_kwargs = {
            "allow_software_gpu": self.allow_software_gpu,
            "heartbeat_fd": w,
            "control_fd": ctl_r,
            "fullscreen": self.args.fullscreen,
            "environ": env,
            "extra_env": extra_env,
            "bwrap": self.args.bwrap,
            "die_with_parent": False,
            "cache_dir": g.cache_path,
            "data_dir": g.data_path,
            "network": g.internet,
            "addons": g.addons,
        }
        j = None
        try:
            j = cartjail.Jail(g.tree, save_dir, man, **jail_kwargs)
            jail_cmd, fds = j.build()
        except (OSError, RuntimeError, ValueError, cartmanifest.Refused) as e:
            for fd in (r, w, ctl_r, ctl_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            if j is not None:
                j.release()
            reason = e.reason if isinstance(e, cartmanifest.Refused) else "jail_failed"
            detail = e.detail if isinstance(e, cartmanifest.Refused) else f"the jail couldn't be set up: {e}"
            return self.abandon(g, reason, detail)
        g.jail = j  # from here, for start_game to release if it must
        cmd = jail_cmd
        unit = None
        if self.args.scope:
            unit = f"couchmix-game-{os.getpid()}-{self.launch_seq}"
            cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                   "-p", f"MemoryMax={self.mem_max}",
                   "-p", "MemorySwapMax=0",
                   "-p", f"TasksMax={self.args.tasks_max}",
                   "-p", "CPUWeight=50",
                   # A stale scope's stop (reap_stale): SIGTERM, then
                   # SIGKILL this long after, not systemd's 90 s.
                   "-p", f"TimeoutStopSec={max(1, round(self.args.quit_grace))}s",
                   "--"] + cmd
        # Without a scope the game shares our cgroup, whose OOM count
        # has every earlier game's kills in it: count from here.
        ours = self.cgroup_of(os.getpid())
        oom_base = 0 if unit else oom_kills_in(ours)
        tasks_where = self.tasks_fallback(unit, ours)
        tasks_base = tasks_refused_in(tasks_where) if tasks_where else 0
        # Appending, so cut_run_log can truncate it under the game.
        logf = open(g.log_path, "a")
        try:
            proc = subprocess.Popen(cmd, env=env, pass_fds=fds, stdin=subprocess.DEVNULL,
                                    stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
        except BaseException as e:
            logf.close()
            for fd in (r, w, ctl_r, ctl_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            j.close()
            j.release()
            g.jail = None
            if isinstance(e, OSError):
                return self.abandon(g, "jail_failed", f"bwrap didn't start: {e}")
            raise
        os.close(w)
        os.close(ctl_r)
        j.close()
        logf.close()
        oom_adj = getattr(self.args, "oom_score_adj", 0)
        if oom_adj != 0:
            set_oom_score_adj(proc.pid, oom_adj, getattr(self, "proc_root", "/proc"))
        g.start(proc, r, unit, oom_base=oom_base, tasks_where=tasks_where, tasks_base=tasks_base)
        g.jail, g.ctl_w = j, ctl_w
        self.thread_sampler.watch(g)
        g.saves = None if save_dir is None else SaveWatch(save_dir, man.save_max)
        self.write_pidfile()
        self.save_failures(key)  # the launch is pending
        self.events.write(
            "launch",
            cart=key,
            game=gid,
            pid=proc.pid,
            unit=unit,
            cmd=cmd,
            video_driver=env.get("SDL_VIDEODRIVER"),
            log=g.log_path,
            frames=g.frames_path,
            save=save_dir,
            cache=g.cache_path,
            addons=[a["id"] for a in g.addons],
            profile=profile,
            launch_id=g.launch_id,
            **self.thread_sampler.identity,
        )
        if gid:
            g.played_before = self.library.mark_played(gid, profile)
        g.hb_thread = threading.Thread(target=self.read_heartbeat, args=(g,), daemon=True)
        g.hb_thread.start()
        if g.data_path:
            g.data_thread = threading.Thread(target=self.watch_data, args=(g,), daemon=True)
            g.data_thread.start()
        g.waiter = threading.Thread(target=self.wait_game, args=(g,), daemon=True)
        g.waiter.start()
        threading.Thread(target=self.connect_and_find_game, args=(g,), daemon=True).start()
        if g.saves is not None:
            g.save_thread = threading.Thread(target=self.watch_saves, args=(g,), daemon=True)
            g.save_thread.start()
            g.sync_thread = threading.Thread(target=self.sync_loop, args=(g,), daemon=True)
            g.sync_thread.start()
        # Off the loop: deleting files on the card can take a while.
        threading.Thread(target=self.prune_runs, args=(g.stem,), daemon=True).start()
        return {
            "ok": True,
            "pid": proc.pid,
            "unit": unit,
            "launch_id": g.launch_id,
            **self.thread_sampler.identity,
        }

    def abandon(self, game, reason, detail):
        """A launch whose game never started: as if it hadn't been asked
        for, but for the refusal, which every client hears. The caller puts
        the state back, if it had gone to launching."""
        if self.game is game:
            self.game = None
        return self.reject(game.cart, game.game_id, reason, detail)

    def game_save_dir(self, gid, profile):
        """A library game's save directory: the store's, <saves>/<profile>/<id>/."""
        return self.library.save_dir(gid, profile)

    def connect_and_find_game(self, game):
        """Configure the held namespace off the command loop, then watch its transport."""
        try:
            game.jail.start_network()
        except Exception as exc:
            with self.lock:
                if self.game is game and not game.kill_reason and game.proc.poll() is None:
                    self.kill_game("jail_failed", f"couldn't set up the game's internet access: {exc}")
            return
        try:
            self.find_game(game)
        finally:
            game.jail.wait_network()

    def find_game(self, game):
        """The game's pid outside the jail, from bwrap's info fd: the pid
        signals go to. Then the pidfile says it too."""
        pid = game.jail.game_pid(timeout=10.0)
        oom_adj = getattr(getattr(self, "args", None), "oom_score_adj", 0)
        proc_root = getattr(self, "proc_root", "/proc")
        if oom_adj != 0:
            child_pid = getattr(game.jail, "child_pid", None)
            if child_pid:
                set_oom_score_adj(child_pid, oom_adj, proc_root)
            if pid and pid != child_pid:
                set_oom_score_adj(pid, oom_adj, proc_root)
        identity = process_stat(pid, proc_root)
        verified = identity and identity["parent"] == game.jail.child_pid
        jail_child_pid = getattr(game.jail, "child_pid", None)
        jail_identity = process_stat(jail_child_pid, proc_root) if jail_child_pid else None
        with self.lock:
            game.game_start_ticks = identity["start_ticks"] if verified else None
            if jail_identity:
                game.jail_start_ticks = jail_identity["start_ticks"]
            game.game_pid = pid
            sampler = getattr(self, "thread_sampler", None)
            source = sampler.identity.get("launcher_source_sha256") if sampler else None
            fields = {
                "cart": game.cart,
                "pid": pid,
                "game_pid": pid,
                "wrapper_pid": game.pid,
                "jail_pid": game.jail.child_pid,
                "process_start_ticks": game.game_start_ticks,
                "unit": game.unit,
                "launch_id": game.launch_id,
                "launcher_source_sha256": source,
            }
            self.events.write("game_pid", **fields)
            self.broadcast({"event": "game_pid", "t": time.monotonic(), **fields})
            if self.game is game:
                self.write_pidfile()

    def watch_saves(self, game):
        """The game's save directory, four times a second, until it ends: a
        save that has settled is a saved event; one over the manifest's
        space ends the game (save_too_large). A game on its way out is
        ended for nothing more, but its saves are said, and once it has
        gone what it wrote as it quit (most games save then) has settled.

        Each save that settles is synced by sync_loop, on a thread of its
        own: not the game's, which never waits for the card, nor the loop's,
        nor this one, which goes on looking (the save cap among it) while a
        sync waits. The last one, written as the game quit, is synced
        before the game is said to have ended: wait_game joins both.

        Its shader cache is looked at too: Mesa keeps its own under
        jail.CACHE_MESA_MAX, and a cache past jail.CACHE_CAP is the game
        filling the console's card where nothing counts it, which ends it
        (cache_too_large). Over the cap when the game has gone, it's
        cleared for the next launch."""
        try:
            self._watch_saves(game)
        finally:
            game.watch_done = True
            game.sync_wanted.set()

    def watch_data(self, game):
        """Count downloads off the save worker, spacing out expensive tree walks."""
        delay = 1.0
        last_frozen_at = None
        while True:
            gone = game.exited.wait(delay)
            with self.lock:
                if self.game is not game:
                    return
                # A cooperative pause can leave download threads running.
                # Once the whole scope is frozen, count its last writes once.
                # A resume and another freeze between polls have a new paused_at.
                frozen_at = game.paused_at if game.cgroup_frozen else None
            if not gone and frozen_at is not None and frozen_at == last_frozen_at:
                continue
            last_frozen_at = frozen_at
            started = time.monotonic()
            usage = data_usage(game.data_path)
            # Allow roughly four times the scan duration for play, with a
            # bounded interval for quota and disk-reserve enforcement.
            delay = max(1.0, min(4.0, 4 * (time.monotonic() - started)))
            detail = data_over(game.data_path, usage, game.initial_data)
            with self.lock:
                if self.game is not game:
                    return
                self.library.publish_data(game.data_path, usage)
                self.enforce_quota(game, "data_too_large", detail, gone)
            if gone:
                return

    def enforce_quota(self, game, reason, detail, gone):
        if detail and self.game is game and not game.kill_reason:
            if not gone:
                self.kill_game(reason, detail)
            if not game.kill_reason:
                # May have exited while its files were being counted.
                game.kill_reason, game.kill_detail = reason, detail

    def _watch_saves(self, game):
        while True:
            gone = game.proc.poll() is not None or game.exited.is_set()
            if not gone:
                game.exited.wait(0.25)
                gone = game.proc.poll() is not None or game.exited.is_set()
            try:
                saved, over = game.saves.poll()
                if gone and not saved and not over:
                    saved, over = game.saves.poll()  # nothing more to come
            except OSError:
                saved, over = False, None
            cache_full = cache_over(game.cache_path, cartjail.CACHE_CAP) if game.cache_path else None
            with self.lock:
                if saved:
                    self.events.write("saved", cart=game.cart, game=game.game_id, bytes=game.saves.total)
                    self.broadcast({"event": "saved", "cart": game.cart, "game": game.game_id})
                self.enforce_quota(game, "save_too_large", over, gone)
                self.enforce_quota(game, "cache_too_large", cache_full, gone)
                if cache_full and gone:
                    self.events.write("cache_cleared", cart=game.cart, game=game.game_id, detail=cache_full)
                    try:
                        self.library.clear_cache(os.path.basename(game.cache_path))
                    except OSError as e:
                        self.events.write("cache_clear_failed", cart=game.cart, game=game.game_id, error=str(e))
            if saved:
                game.sync_wanted.set()
            if gone:
                if over or game.kill_reason == "save_too_large":
                    try:
                        os.killpg(game.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    self.clean_over_quota_saves(game)
                return

    def clean_over_quota_saves(self, game):
        """Remove uncommitted over-quota save bursts while keeping settled
        within-quota saves intact. Never follows symlinks."""
        if not game.save_path or not game.saves:
            return
        settled = {}
        keep_dirs = set()
        for entry in game.saves.reported or ():
            rel = os.path.relpath(entry[0], game.save_path)
            if rel == "." or rel.startswith(".."):
                continue
            settled[rel] = entry[1:]
            d = os.path.dirname(rel)
            while d and d != ".":
                keep_dirs.add(d)
                d = os.path.dirname(d)
        dir_flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0))
        removed = 0
        modified = []
        remaining_bytes = 0

        def walk_clean(dfd, prefix):
            nonlocal removed, remaining_bytes
            try:
                for name in os.listdir(dfd):
                    rel = f"{prefix}/{name}" if prefix else name
                    try:
                        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                        try:
                            sub_fd = os.open(name, dir_flags, dir_fd=dfd)
                        except OSError:
                            continue
                        walk_clean(sub_fd, rel)
                        if rel not in keep_dirs:
                            try:
                                os.rmdir(name, dir_fd=dfd)
                                removed += 1
                            except OSError:
                                pass
                    elif rel not in settled:
                        try:
                            os.unlink(name, dir_fd=dfd)
                            removed += 1
                        except OSError:
                            pass
                    else:
                        remaining_bytes += st.st_size
                        cur = (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino)
                        if cur != settled[rel]:
                            modified.append((st.st_size, rel))
            finally:
                os.close(dfd)

        chmod_dirs_nofollow(game.save_path)
        try:
            root_fd = os.open(game.save_path, dir_flags)
        except OSError:
            return
        walk_clean(root_fd, "")

        if remaining_bytes > game.saves.max_bytes and modified:
            modified.sort(reverse=True)
            for sz, rel in modified:
                if remaining_bytes <= game.saves.max_bytes:
                    break
                if self._unlink_save_rel_nofollow(game.save_path, rel, dir_flags):
                    remaining_bytes -= sz
                    removed += 1
        if removed:
            self.events.write("save_quota_cleaned", cart=game.cart, game=game.game_id, removed=removed)

    @staticmethod
    def _unlink_save_rel_nofollow(root, rel, dir_flags):
        parts = [p for p in rel.split(os.sep) if p and p not in (".", "..")]
        if not parts:
            return False
        try:
            dfd = os.open(root, dir_flags)
        except OSError:
            return False
        try:
            for part in parts[:-1]:
                nfd = os.open(part, dir_flags, dir_fd=dfd)
                os.close(dfd)
                dfd = nfd
            os.unlink(parts[-1], dir_fd=dfd)
            return True
        except OSError:
            return False
        finally:
            os.close(dfd)

    def sync_loop(self, game):
        """The saves watch_saves says have settled, synced one sync after
        another (sync_saves), until the watcher is done and its last is.
        Saves that settle while a sync waits for the card go in the next."""
        while True:
            game.sync_wanted.wait()
            game.sync_wanted.clear()
            done = game.watch_done
            self.sync_saves(game)
            if done:
                return

    def sync_saves(self, game):
        """The save that just settled, on the card for good: what changed
        since the last sync, fsynced file by file, then their directories
        (SaveWatch.sync). Games don't: SDL leaves it to the game, and
        Defold's sys.save renames a file it never synced. Not under the
        lock: on the Pi's card an fsync can wait seconds behind someone
        else's writes."""
        if game.saves is None:
            return
        t0 = time.monotonic()

        def progress(record):
            self.events.write("save_sync_phase", cart=game.cart, game=game.game_id,
                              pid=game.game_pid, unit=game.unit, run=game.stem, **record)

        try:
            files, dirs = game.saves.sync(observer=progress)
        except OSError as e:
            self.events.write("save_sync_failed", cart=game.cart, game=game.game_id, error=str(e),
                              errno=e.errno, progress=game.saves.sync_progress())
            return
        if files or dirs:
            self.events.write("save_synced", cart=game.cart, game=game.game_id, files=files, dirs=dirs,
                              s=round(time.monotonic() - t0, 4), progress=game.saves.sync_progress())

    # ── signals to the game in its jail ──
    def to_game(self, game, sig):
        """sig to the game in its jail:
        SIGUSR1/SIGUSR2 are the shim's pause and resume (the control pipe);
        SIGTERM is the game's, with a Q so a paused one lets go; SIGKILL
        is the jail's first process, which takes every process in it;
        SIGSTOP and SIGCONT go to bwrap's process group, which the game is
        in. Nothing before bwrap has started, nor once it has exited: its
        pids are reaped, and may be anyone's by now."""
        if game.proc is None or game.exited.is_set():
            return
        if sig in (signal.SIGUSR1, signal.SIGUSR2, signal.SIGTERM) and game.ctl_w is not None:
            try:
                os.write(game.ctl_w, {signal.SIGUSR1: b"S", signal.SIGUSR2: b"R", signal.SIGTERM: b"Q"}[sig])
            except OSError:
                pass
            if sig != signal.SIGTERM:
                return
        if sig in (signal.SIGSTOP, signal.SIGCONT):
            try:
                os.killpg(game.pid, sig)
            except OSError:
                pass
            return
        if sig == signal.SIGTERM:
            # Not jail.game_pid() here: find_game is reading bwrap's info
            # fd, and two readers of it crash each other.
            if game.game_pid:
                os.kill(game.game_pid, sig)
                return
            sig = signal.SIGKILL  # moments old: take the jail down
        if not game.jail.child_pid:
            # bwrap hasn't said its jail's pid yet: its process group,
            # which the jail is in, or the jail would outlive bwrap.
            try:
                os.killpg(game.pid, sig)
            except ProcessLookupError:
                pass
            return
        for pid in (game.jail.child_pid, game.pid):
            if pid:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass

    # ── run logs ──
    def last_run(self):
        """The highest run number in runs/: numbering carries on from it,
        so the first launch after a restart or a reboot doesn't overwrite
        runs/001-*, the log most likely to say why the last session
        ended."""
        try:
            names = os.listdir(self.run_dir)
        except OSError:
            return 0
        return max((int(m.group(1)) for m in map(RUN_FILE.match, names) if m), default=0)

    def prune_runs(self, current):
        """Delete the oldest runs, by number, beyond --runs-keep or
        --runs-max-bytes. Never the current run's files, whatever their
        size."""
        with self.prune_lock:
            runs = {}  # number -> [(path, size)]
            try:
                names = os.listdir(self.run_dir)
            except OSError:
                return
            for name in names:
                m = RUN_FILE.match(name)
                if not m or name.startswith(current + "."):
                    continue
                path = os.path.join(self.run_dir, name)
                try:
                    runs.setdefault(int(m.group(1)), []).append((path, os.path.getsize(path)))
                except OSError:
                    pass
            kept, total, gone = 1, 0, []  # the current run counts as one kept
            for n in sorted(runs, reverse=True):
                size = sum(sz for _, sz in runs[n])
                if kept < self.args.runs_keep and total + size <= parse_bytes(self.args.runs_max_bytes):
                    kept, total = kept + 1, total + size
                    continue
                for path, _ in runs[n]:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                gone.append(n)
            if gone:
                self.events.write("runs_pruned", runs=len(gone), oldest=min(gone), newest=max(gone),
                                  kept=kept, kept_bytes=total)

    def _cut_run_log_locked(self, game):
        exited = getattr(game, "exited", None)
        if exited is not None and exited.is_set():
            return
        max_bytes = getattr(self, "run_log_max", None)
        log_path = getattr(game, "log_path", None)
        if max_bytes is None or not log_path:
            return
        try:
            size = os.path.getsize(log_path)
            if size <= max_bytes:
                return
            head = min(size, RUN_LOG_HEAD)
            with open(log_path, "ab") as f:
                f.truncate(head)
                f.write(f"\ncouchmix-supervisor: log cut back to its first {head} bytes "
                        f"at {max_bytes} bytes\n".encode())
            self.events.write("run_log_cut", cart=getattr(game, "cart", None),
                              game=getattr(game, "game_id", None), log=log_path)
        except OSError:
            pass

    def cut_run_log(self, game):
        """A cart that logs every frame would fill the card. Past
        --run-log-max the run's log is cut back to its first RUN_LOG_HEAD
        bytes, which hold the load (the loader's and bwrap's lines
        classify_exit reads), and a note; the game's later lines go after
        it, since its stdout appends. Its last lines, which
        classify_exit reads, are the newest ones either way. Cut where it
        is, not emptied and written again: a line the game appended in
        between went to the empty file's start, before the head (a chatty
        cart's log began "chatty 111" in the library tests)."""
        with (getattr(game, "log_lock", None) or contextlib.nullcontext()):
            self._cut_run_log_locked(game)

    def check_log(self, game, now):
        if not getattr(game, "log_path", None):
            return
        with (getattr(game, "log_lock", None) or contextlib.nullcontext()):
            if now - getattr(game, "log_checked", 0.0) > 1.0:  # a stat a second, off the loop
                game.log_checked = now
                self._cut_run_log_locked(game)

    def heartbeat_lines(self, game):
        """The heartbeat's lines as they come. The game holds this fd too
        and can write anything to it: bytes that aren't UTF-8 come as
        U+FFFD (Game.start), and a line longer than any the shim writes
        (its A line is under 512 bytes) is skipped as it comes, never held
        whole: one with no end would take the supervisor's memory, which
        the game's MemoryMax doesn't cover."""
        long = False
        while True:
            try:
                line = game.hb.readline(HEARTBEAT_LINE_MAX)
            except (OSError, ValueError):
                return
            if not line:
                return
            ended = line.endswith("\n")
            if long:
                long = not ended  # its end is the end of the skipping
                continue
            if not ended and len(line) >= HEARTBEAT_LINE_MAX:
                long = True
                continue
            yield line

    def read_heartbeat(self, game):
        for line in self.heartbeat_lines(game):
            if game.drawn != game.drawn_written:
                self.log_drawn(game)
            parts = line.split()
            if len(parts) == 5 and parts[0] == "A":
                try:
                    load, us, done, total = (int(x) for x in parts[1:])
                except ValueError:
                    continue
                self.load_progress(game, load, us, done, total)
                self.check_log(game, time.monotonic())
                continue
            # The shim's D: the size the game draws at, when it changes.
            # Not a heartbeat either.
            if len(parts) == 4 and parts[0] == "D":
                try:
                    self.drawn_line(game, *(int(x) for x in parts[1:]))
                except ValueError:
                    pass
                continue
            # The shim's I, the save space it was given, before the first
            # frame. Not a heartbeat. The game holds this fd and could write
            # anything, and a line that isn't a kind, a frame and a
            # time is skipped, not the end of this thread.
            if parts and parts[0] == "I":
                try:
                    self.info_line(game, parts)
                except (ValueError, IndexError):
                    pass
                continue
            if len(parts) != 3:
                continue
            try:
                kind, frame, us = parts[0], int(parts[1]), int(parts[2])
            except ValueError:
                continue
            now = time.monotonic()
            game.last_beat = now
            game.frame_beat = game.stopped_at or now
            game.in_load = False
            if kind == "F":
                game.frames.write_line(f"{frame} {us}\n")
                if game.first_frame is None:
                    game.first_frame = now
                    self.events.write("first_frame", cart=game.cart,
                                      launch_s=now - game.started, runner_us=us)
                    with self.lock:
                        # Not a game on its way out: one cancelled while it
                        # started stays behind the launcher until it's gone.
                        if self.game is game and self.state == "launching" and not game.kill_reason:
                            # Pending before "running" goes out: the
                            # launcher's "cleared" can come straight back.
                            hold = game.raise_pending = self.raise_hold
                            self.set_state("running")
                            self.front(game)
                            if hold:
                                later(self.args.raise_hold, self.raise_game, game, "timeout")
                            else:
                                self.raise_window(game)
                self.check_log(game, now)
            elif kind in ("S", "R"):  # not `in "SR"`, which an "SR" line would pass
                with self.lock:
                    if kind == "S" and game.paused:
                        game.suspended = True
                        if getattr(game, "suspended_at", None) is None:
                            game.suspended_at = now
                        if game.stopped_at is not None:
                            game.frame_beat = game.stopped_at
                self.events.write("runner_" + {"S": "suspended", "R": "resumed"}[kind],
                                  frame=frame, runner_us=us)
        self.log_drawn(game, last=True)
        game.frames.close()

    def info_line(self, game, parts):
        """The shim's I line: the cart's format, the save space it was
        given, and when."""
        if len(parts) < 4:
            return
        fmt, save_size, us = int(parts[1]), int(parts[2]), int(parts[3])
        self.events.write("runner_info", cart=game.cart, game=game.game_id, format=fmt,
                          save_size=save_size, runner_us=us)
        # The launcher clears its window on this, while it's still in
        # front: the game's window is about to cover it.
        self.broadcast({"event": "loaded", "cart": game.cart, "game": game.game_id})

    def drawn_line(self, game, width, height, us):
        """The shim's D line: the size of the game's buffers, which a 4K TV
        at scale 2 makes 1920x1080 (couchmix-system, the shim's
        COUCHMIX_HIDE_SCALE). In status at once, and in events.jsonl as
        log_drawn says."""
        if game.drawn == [width, height]:
            return
        game.drawn, game.drawn_us = [width, height], us
        self.log_drawn(game)

    def log_drawn(self, game, last=False):
        """The size the game draws at to events.jsonl, if it isn't the one
        last written there: once a second at most, since the game holds
        the heartbeat's fd and could send nothing else. A change inside
        the second waits for the heartbeat's first line after it, or its
        end (last): hello_sdl3 drew 1280x720 and then, 58 ms later, at
        the fullscreen size, which the log never had."""
        if game.drawn is None or game.drawn == game.drawn_written:
            return
        now = time.monotonic()
        if not last and now - game.drawn_logged < 1.0:
            return
        game.drawn_logged, game.drawn_written = now, game.drawn
        width, height = game.drawn
        self.events.write("drawn", cart=game.cart, game=game.game_id, width=width, height=height,
                          runner_us=game.drawn_us)

    def load_progress(self, game, load, us, done, total):
        """An A line: the game is loading without presenting, and says how
        far it has got instead of sending frames. Life only if the bytes moved: more of
        the same load, or a new load with some in. One that doesn't move
        leaves last_beat alone, so a load that stalls (or a runner that
        sends the same line forever) is a launch_timeout at the usual
        --launch-deadline."""
        last = game.load
        if last is None or load != last[0]:
            moved = done > 0
        else:
            moved = done > last[1]
        if not moved:
            return
        now = time.monotonic()
        game.last_beat = game.load_at = now
        game.in_load = True
        game.load = (load, done, total)
        logged, when = game.load_logged
        if now - when >= 1.0 or (done >= total and logged == load):
            game.load_logged = (load, now)
            self.events.write("loading", cart=game.cart, game=game.game_id, load=load, done=done,
                              total=total, runner_us=us)

    @staticmethod
    def frameless_since(game):
        """When the game last showed life from between frames: the start of
        the stretch a load is in."""
        return game.frame_beat or game.started

    def load_overrun(self, game, now):
        """A game whose loads have kept it alive past --load-deadline without
        a frame: the detail, or None."""
        long = now - self.frameless_since(game)
        if game.in_load and long > self.args.load_deadline:
            return f"loading for {long:.1f}s without a frame (--load-deadline {self.args.load_deadline}s)"
        return None

    def quit_by(self, game):
        """When a game sent SIGTERM (a quit, cancel or tasks_max)
        gets SIGKILL: --quit-grace after the SIGTERM; or, in a load whose
        bytes move (the runner quits, and saves, once the frame it's in
        ends), --quit-grace after their last move, but no later than
        --load-deadline into the stretch without a frame."""
        a = self.args
        by = (game.term_at or time.monotonic()) + a.quit_grace
        if game.in_load and game.load_at is not None:
            by = max(by, min(game.load_at + a.quit_grace, self.frameless_since(game) + a.load_deadline))
        return by

    def quit_within(self, game):
        """The longest a quit sent now can take, to terminated: the runner
        may yet start a load in the frame it's in, and what the game saves
        as it goes is synced, for up to --save-sync-wait after it exits."""
        a = self.args
        kill = max(a.quit_grace, self.frameless_since(game) + a.load_deadline - time.monotonic())
        scope = self.scope_cleanup_within() if game.unit else 0
        return round(kill + a.save_sync_wait + scope, 1)

    def scope_cleanup_within(self):
        """The client wait budget for scope stop and its bounded metadata calls."""
        return max(1, round(self.args.quit_grace)) + 5 * SCOPE_QUERY_SECONDS

    def late_detail(self, game, detail, now):
        """detail, and why a load didn't let it end in time."""
        over = self.load_overrun(game, now)
        return f"{detail}; {over}" if over else self.load_stopped(game, detail)

    def continued(self, game):
        """A game SIGSTOPped for a pause goes on: the time it was stopped
        isn't time without a frame."""
        if game.stopped_at is not None:
            if game.frame_beat is not None:
                game.frame_beat += time.monotonic() - game.stopped_at
            game.stopped_at = None

    @staticmethod
    def load_stopped(game, detail):
        """detail, and where the load stopped if the game was in one."""
        if game.in_load and game.load and game.load[1] < game.load[2]:
            _, done, total = game.load
            detail += f"; loading stopped at {done >> 20} of {total >> 20} MiB"
        return detail

    def pad_lost(self, key, why, t_seen=None, game_slot=None):
        """A pad playing this game dropped: pause, as a console does.

        Pausing also stops the game acting on the input the pad was holding
        when it went, which it would otherwise keep until the kernel gave up
        on the link.

        Its slot is couchmix-input's (game_slot), the game's numbering: a
        pad that came mid-game took the next free one, which self.slots,
        the library's, never had. Without one, self.slots'.
        """
        valid_slot = type(game_slot) is int and 0 <= game_slot < 64
        valid_key = isinstance(key, str) and bool(key) and "\0" not in key and len(key) <= 256
        if not valid_slot and not valid_key:
            return {"ok": False, "error": "bad_pad", "detail": "pad_lost requires a valid key or slot"}
        if key is not None and not valid_key:
            return {"ok": False, "error": "bad_pad", "detail": "invalid pad key"}
        if game_slot is not None and not valid_slot:
            return {"ok": False, "error": "bad_pad", "detail": "invalid pad slot"}
        clean_why = why if isinstance(why, str) and len(why) <= 64 else None
        clean_t = t_seen if isinstance(t_seen, (int, float)) and not isinstance(t_seen, bool) else None
        with self.lock:
            slot = game_slot if valid_slot else next(
                (int(s) for s, v in self.slots.items()
                 if isinstance(s, str) and s.isascii() and s.isdigit()
                 and isinstance(v, dict) and v.get("key") == key),
                None,
            )
            self.events.write("pad_lost", key=key, slot=slot, why=clean_why, t_seen=clean_t)
            if slot is None or self.state != "running":
                return {"ok": True, "paused": False}
            r = self.home(clean_t)
            self.broadcast({"event": "pad_lost", "key": key, "slot": slot, "why": clean_why})
            return {"ok": True, "paused": r.get("ok", False)}

    def mute_rumble(self, mute):
        """Silence every pad's force feedback, or bring it back.

        A runner stopped with SIGSTOP can't stop a rumble it started. FF_GAIN
        scales every effect on the device, from every process, and any
        process allowed to open the node can set it.
        """
        try:
            from evdev import InputDevice, ecodes, list_devices
        except ImportError:
            return 0
        n = 0
        for path in list_devices():
            try:
                dev = InputDevice(path)
                if ecodes.FF_GAIN in dev.capabilities().get(ecodes.EV_FF, []):
                    dev.write(ecodes.EV_FF, ecodes.FF_GAIN, 0 if mute else 0xFFFF)
                    n += 1
                dev.close()
            except OSError:
                pass
        return n

    def cgroup_of(self, pid):
        try:
            with open(f"/proc/{pid}/cgroup") as f:
                for line in f:
                    if line.startswith("0::"):
                        return "/sys/fs/cgroup" + line[3:].strip()
        except OSError:
            pass
        return None

    def game_cgroup(self, game):
        """The game's cgroup, once it's in it. systemd-run starts in our
        cgroup and moves itself into the scope before it execs bwrap,
        so a look too early finds ours: then the game's memory peak was the
        supervisor's (19-20 MB on the Pi), and its OOM count
        ours. With a scope, only the scope will do; None means look again."""
        path = self.cgroup_of(game.pid)
        if game.unit and (not path or os.path.basename(path) not in (game.unit, game.unit + ".scope")):
            return None
        return path

    def _safe_cgroup_path(self, cg, unit):
        """Canonical cgroup path when cg belongs to unit's dedicated scope and is
        neither the supervisor's own cgroup nor any ancestor of it."""
        if not cg or not unit:
            return None
        ours = self.cgroup_of(os.getpid())
        if not ours:
            return None
        cg_real = os.path.realpath(cg)
        ours_real = os.path.realpath(ours)
        base_unit = unit[:-6] if unit.endswith(".scope") else unit
        if os.path.basename(cg_real) not in (base_unit, base_unit + ".scope"):
            return None
        cg_prefix = cg_real.rstrip(os.sep) + os.sep
        if ours_real == cg_real or ours_real.startswith(cg_prefix):
            return None
        return cg_real

    def _eligible_game_cgroup(self, game):
        """True only when game has a dedicated scope cgroup distinct from and
        not an ancestor of the supervisor's."""
        return self._safe_cgroup_path(getattr(game, "cgroup", None), getattr(game, "unit", None)) is not None

    def _thaw_cgroup_path(self, cg, unit) -> bool:
        """Best-effort thaw of a dedicated scope cgroup path."""
        safe = self._safe_cgroup_path(cg, unit)
        if not safe:
            return False
        try:
            with open(os.path.join(safe, "cgroup.freeze"), "w") as f:
                f.write("0")
            return True
        except OSError:
            return False

    def _freeze_game_cgroup(self, game) -> bool:
        """Freeze the game's dedicated cgroup v2 scope, never the supervisor's own cgroup."""
        if not getattr(game, "unit", None):
            return False
        if game.cgroup is None:
            game.cgroup = self.game_cgroup(game)
        safe = self._safe_cgroup_path(game.cgroup, game.unit)
        if not safe:
            return False
        try:
            with open(os.path.join(safe, "cgroup.freeze"), "w") as f:
                f.write("1")
            return True
        except OSError:
            return False

    def _thaw_game_cgroup(self, game) -> bool:
        """Best-effort thaw of a frozen game scope; always clears game.cgroup_frozen."""
        thawed = self._thaw_cgroup_path(getattr(game, "cgroup", None), getattr(game, "unit", None))
        game.cgroup_frozen = False
        return thawed

    def read_mem_peak(self, game):
        """The game scope's memory high-water mark, to calibrate the memory
        caps. Only with a scope: without one the cgroup is the supervisor's."""
        if not (game.unit and game.cgroup):
            return
        try:
            with open(os.path.join(game.cgroup, "memory.peak")) as f:
                game.mem_peak = max(game.mem_peak or 0, int(f.read().split()[0]))
        except (OSError, ValueError, IndexError):
            pass

    def read_oom_kills(self, game):
        """OOM kills in the game's cgroup since it was launched. A scope's
        count starts at 0. Without one (--no-scope: the container
        harness) it's our cgroup, and a game that failed after an earlier
        game's OOM kill was said to have run out of memory itself."""
        if game.cgroup:
            game.oom_kills = max(game.oom_kills, oom_kills_in(game.cgroup) - game.oom_base)

    # ── TasksMax ──
    def tasks_fallback(self, unit, ours):
        """Where to count a game's refused tasks if it dies before the
        watchdog has read its scope (a runner that aborts the moment a
        thread is refused can be gone within milliseconds, scope and all):
        a cgroup that outlives the game and whose count takes in the
        scope's. With a scope, our parent until the scope is found (on the
        Pi it's the scope's too, app.slice), then the scope's parent; only
        where the count takes in the children's (pids_hierarchical).
        Without one, our own cgroup, which the game shares."""
        if not ours:
            return None
        if not unit:
            return ours
        parent = os.path.dirname(ours)
        return parent if pids_hierarchical(parent) else None

    def read_tasks(self, game, ended=False):
        """Tasks the game was refused at TasksMax since it started, and the
        most it had: its scope's pids.peak, or without a scope (or a kernel
        without pids.peak) the most threads seen. Once it has ended, its
        scope is gone and the count comes from tasks_where."""
        if game.cgroup and not ended:
            n = tasks_refused_in(game.cgroup)
            if not game.unit:
                n -= game.tasks_base  # our cgroup: count from the launch
            elif not game.tasks_rebased:
                # The scope's parent counts its refusals from here on:
                # whatever it counted before, less the scope's own so far,
                # was someone else's.
                game.tasks_rebased = True
                parent = os.path.dirname(game.cgroup)
                game.tasks_where = parent if pids_hierarchical(parent) else None
                if game.tasks_where:
                    game.tasks_base = tasks_refused_in(parent) - n
            game.tasks_refused = max(game.tasks_refused, n)
            peak = read_number(os.path.join(game.cgroup, "pids.peak")) if game.unit else None
            peak = peak or thread_count(game.game_pid or game.pid)
            if peak:
                game.tasks_peak = max(game.tasks_peak or 0, peak)
        if ended and game.tasks_where:
            game.tasks_refused = max(game.tasks_refused,
                                     tasks_refused_in(game.tasks_where) - game.tasks_base)

    def tasks_reason(self, game, reason, detail):
        """A thread refused, then whatever the runner made of it (an abort,
        a hang, an exit) before the watchdog could end it: the refusal is
        why, and what came after is in the detail. Not over an OOM kill,
        the player's quit or cancel, or the runner's refusal of the cart.
        -> (reason, detail, what it would have been)."""
        if not game.tasks_refused or reason in ("tasks_max", "oom", "quit", "cancelled", "missing_library"):
            return reason, detail, None
        return ("tasks_max", f"{self.tasks_detail(game)}; then {reason}" + (f" ({detail})" if detail else ""),
                reason)

    def tasks_detail(self, game):
        limit = self.args.tasks_max if game.unit else read_number(os.path.join(game.cgroup or "", "pids.max"))
        return f"a new thread was refused at TasksMax={limit or 'max'}"

    def wait_game(self, game):
        def log_err(phase, exc):
            try:
                events = getattr(self, "events", None)
                if events is not None:
                    events.write("wait_game_error", cart=getattr(game, "cart", None),
                                 game=getattr(game, "game_id", None), phase=phase, error=str(exc)[:300])
            except Exception:
                pass

        def step(phase, fn):
            try:
                fn()
            except Exception as exc:
                log_err(phase, exc)

        def close_ctl():
            with self.lock:
                ctl_w, game.ctl_w = getattr(game, "ctl_w", None), None
            if ctl_w is not None:
                try:
                    os.close(ctl_w)
                except OSError:
                    pass

        rc = None
        jail_released = False
        try:
            try:
                rc = game.proc.wait()
            except Exception as exc:
                log_err("proc_wait", exc)
            game.exited.set()
            # bwrap killed by itself leaves its jail running: the rest of its
            # process group, which the jail is in. Empty when the game ended.
            try:
                os.killpg(game.pid, signal.SIGKILL)
            except OSError:
                pass
            except Exception as exc:
                log_err("killpg", exc)
            if getattr(game, "jail", None) is not None:
                jail_released = True
                try:
                    game.jail.release()  # its Wayland socket goes with it
                except Exception as exc:
                    log_err("jail_release", exc)
            # The control pipe: to_game and close_window write it under the
            # lock, so it's taken from them under the lock, and closed after.
            # Closed while one of them had it, the S, R or Q would go to a
            # closed fd, or to whatever reused its number.
            step("close_ctl", close_ctl)
            # Its last lines read, and its frames in .frames, before terminated
            # goes out: the jail has gone, so the heartbeat's end is moments away.
            if getattr(game, "hb_thread", None) is not None:
                step("hb_join", lambda: game.hb_thread.join(1.0))
            # Its playtime ends with it, not after the sync below.
            def _add_pt():
                with self.lock:
                    self.add_playtime(game, self.behind(game))
            step("add_playtime", _add_pt)
            # What it saved as it quit, synced before terminated says it's over. A card
            # that takes longer than --save-sync-wait doesn't hold the console:
            # the sync goes on, and the game is over. Meanwhile it's still
            # self.game, but gone (game.exited): the watchdog, a quit's timer
            # and kill_game leave it be, so a Close game it obeyed isn't a
            # quit_timeout.
            def _join_saves():
                t0 = time.monotonic()
                for t in (getattr(game, "save_thread", None), getattr(game, "sync_thread", None)):
                    if t is not None:
                        t.join(max(0.0, self.args.save_sync_wait - (time.monotonic() - t0)))
                pending = [t for t in (getattr(game, "save_thread", None), getattr(game, "sync_thread", None))
                           if t is not None and t.is_alive()]
                if pending:
                    self.events.write("save_sync_late", cart=game.cart, game=game.game_id,
                                      waited=round(time.monotonic() - t0, 3),
                                      progress=game.saves.sync_progress() if game.saves else None)
                if getattr(game, "data_thread", None):
                    remaining = self.args.save_sync_wait - (time.monotonic() - t0)
                    game.data_thread.join(max(0.0, min(0.5, remaining)))
            step("save_sync_join", _join_saves)
            step("read_oom_kills", lambda: self.read_oom_kills(game))
            step("read_mem_peak", lambda: self.read_mem_peak(game))
            step("read_tasks", lambda: self.read_tasks(game, ended=True))
            def _symbolize():
                if (getattr(self.args, "dev_backtraces", False) and not game.game_id
                        and not game.kill_reason and cartjail.exit_reason(rc)[0]):
                    game.crash_frames = symbolize_crash(game, self.args.bwrap)
            step("symbolize_crash", _symbolize)
        finally:
            game.exited.set()
            if getattr(game, "jail", None) is not None and not jail_released:
                jail_released = True
                try:
                    game.jail.release()
                except Exception as exc:
                    log_err("jail_release", exc)
            step("close_ctl", close_ctl)
            try:
                self.finish_game_scope(game, rc)
            except Exception as exc:
                log_err("finish_game_scope", exc)
                if not getattr(game, "reaped", False):
                    try:
                        self.game_ended(game, rc)
                    except Exception as exc2:
                        log_err("game_ended_fallback", exc2)
                if self.game is game:
                    with self.lock:
                        if self.game is game:
                            try:
                                if getattr(game, "cgroup_frozen", False):
                                    self._thaw_game_cgroup(game)
                            except Exception:
                                pass
                            try:
                                if (getattr(game, "rumble_muted", False)
                                        or (getattr(game, "paused", False) and getattr(game, "sigstop_fallback", False))):
                                    self.mute_rumble(False)
                                    game.rumble_muted = False
                            except Exception:
                                pass
                            self.game = None
                            try:
                                self.write_pidfile()
                            except Exception:
                                pass
                            try:
                                self.back_to_idle()
                            except Exception:
                                self.state = "idle"

    def finish_game_scope(self, game, rc):
        with self.lock:
            exit_rc = getattr(game, "exit_rc", None)
            if exit_rc is None and rc is not None:
                game.exit_rc = rc
                exit_rc = rc
            rc = exit_rc if rc is None else rc
            if getattr(game, "reaped", False) or getattr(game, "scope_retrying", False):
                return
            if not getattr(game, "unit", None):
                self.game_ended(game, rc)
                return
            game.scope_retrying = True
        try:
            stopped = self.stop_game_scope(game)
        finally:
            with self.lock:
                game.scope_retrying = False
        if not stopped:
            with self.lock:
                delay = getattr(game, "scope_retry_delay", 0.5)
                game.scope_retry_at = time.monotonic() + delay
                game.scope_retry_delay = min(delay * 2.0, 5.0)
            return
        self.game_ended(game, rc)

    def game_scope_state(self, unit):
        reply = subprocess.run(["systemctl", "--user", "show", unit,
                                "-p", "LoadState", "-p", "ActiveState", "-p", "TasksCurrent"],
                               capture_output=True, text=True, timeout=SCOPE_QUERY_SECONDS)
        if reply.returncode != 0:
            raise RuntimeError(f"cannot read {unit}: {reply.stderr.strip()}")
        return dict(line.split("=", 1) for line in reply.stdout.splitlines() if "=" in line)

    def stop_game_scope(self, game):
        """Confirm this launch's scope stopped before reporting its end. Off the lock."""
        unit = game.unit + ".scope"
        try:
            self._thaw_game_cgroup(game)
            # Cancellation can kill systemd-run before the scope gets a process.
            # Its exit does not prove that the named scope became inactive.
            if getattr(game, "scope_result", None) is None:
                game.scope_result = self.unit_result(game.unit)
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True,
                           timeout=max(1, round(self.args.quit_grace)) + SCOPE_QUERY_SECONDS)
            state = self.game_scope_state(unit)
            active = state.get("ActiveState")
            # A stop timeout can leave processes in a failed scope. Keep its failure visible.
            if active == "failed" and state.get("TasksCurrent") not in ("0", "", None, "[not set]"):
                raise RuntimeError(f"{unit} failed with unconfirmed remaining tasks: {state}")
            if state.get("LoadState") == "loaded" and active in ("inactive", "failed"):
                subprocess.run(["systemctl", "--user", "reset-failed", unit],
                               capture_output=True, timeout=SCOPE_QUERY_SECONDS)
                state = self.game_scope_state(unit)
            load = state.get("LoadState")
            active = state.get("ActiveState")
            if load == "not-found" and active in ("inactive", "", None):
                pass
            elif load != "loaded" or active != "inactive":
                raise RuntimeError(f"cannot confirm {unit} stopped: {state}")
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            with self.lock:
                game.scope_cleanup_error = str(error)[:500]
                self.events.write("scope_cleanup_failed", cart=game.cart, unit=unit,
                                  detail=game.scope_cleanup_error)
                self.write_pidfile()  # never keep reaped PIDs for the next supervisor
                self.broadcast({"event": "scope_cleanup_failed", "cart": game.cart, "unit": unit,
                                "detail": game.scope_cleanup_error})
            return False
        with self.lock:
            game.scope_cleanup_error = None
        return True

    def game_ended(self, game, rc):
        """The end of a launch: its count, its record, terminated, and then
        idle. rc is bwrap's, or None for a launch
        killed while it waited for its pads, which never started."""
        with self.lock:
            if getattr(game, "reaped", False):
                return
            game.reaped = True
            if game.data_thread and game.data_thread.is_alive():
                # A late final scan mustn't supply a stale baseline to the next launch.
                self.library.forget_data_size(game.data_path)
            game.scope_cleanup_error = None
            reason, detail = game.kill_reason, game.kill_detail
            if not reason:
                reason, detail = self.classify_exit(game, rc)
            reason, detail, after = self.tasks_reason(game, reason, detail)
            normal = reason in ("exited", "quit")
            # A cart the runner refuses outright will never run here, so it
            # isn't a failure to count: it's unplayable, with the reason.
            # Nor is a jail bwrap couldn't build: that's the console's
            # trouble, and the same game plays once it's put right.
            unplayable = reason == "missing_library"
            if normal and game.first_frame is not None:
                self.failures.pop(game.cart, None)  # a launch that worked
            elif (not normal and not unplayable
                  and reason not in ("cancelled", "jail_failed")
                  and game.proc is not None):
                self.failures[game.cart] = self.failures.get(game.cart, 0) + 1
            # A cancel is neither: the player gave up waiting, and the count
            # stays where it was. So is a launch killed before it started
            # (while it waited for its pads): the game never ran.
            game.pending = False
            self.save_failures(game.cart)
            if reason == "cancelled" and game.game_id:
                self.library.unmark_played(game.game_id, game.played_before, game.profile)  # nor was it a play
            self.add_playtime(game, self.behind(game))
            ran_s = time.monotonic() - game.started
            rec = self.events.write("terminated", cart=game.cart, game=game.game_id, rc=rc, reason=reason,
                                    detail=detail, ran_s=ran_s, memory_peak=game.mem_peak,
                                    tasks_peak=game.tasks_peak, tasks_refused=game.tasks_refused,
                                    **({"after": after} if after else {}),
                                    **({} if game.proc else {"started": False}),
                                    consecutive_failures=self.failures.get(game.cart, 0))
            if game.game_id:
                self.library.record_run(game.game_id, game.started_wall, ran_s, reason, detail, rc,
                                        game.mem_peak, tasks_peak=game.tasks_peak)
            if self.game is game:
                self.game = None
            if getattr(game, "cgroup_frozen", False):
                self._thaw_game_cgroup(game)
            if getattr(game, "rumble_muted", False) or (game.paused and game.sigstop_fallback):
                self.mute_rumble(False)
                game.rumble_muted = False
            self.write_pidfile()
            self.broadcast({"event": "terminated", "cart": rec["cart"], "game": game.game_id,
                            "reason": reason, "detail": detail, "launch_id": game.launch_id,
                            "memory_peak": game.mem_peak,
                            **({"run": game.stem} if game.game_id is None and game.stem else {}),
                            **({"backtrace": game.crash_frames} if reason == "crashed"
                               and getattr(game, "crash_frames", None) else {})})
            if game.game_id is None and not self.library.closing:
                threading.Thread(
                    target=dev_install.retire_pending,
                    args=(self.dev_trees,),
                    daemon=True,
                ).start()
            self.back_to_idle()

    def back_to_idle(self):
        """No game, and none coming: the library's again. Under the lock."""
        self.display_lost_since = None
        self.display_resumed_at = None
        if self.later_slots is not None:
            # The order set during the game, for the next one, even if
            # couchmix-input isn't there to say it again.
            self.slots, self.later_slots = self.later_slots, None
            self.events.write("later_slots_applied", slots=self.slots)
        self.focus("couchmix-launcher")
        self.set_state("idle")

    # ── playtime ──
    def front(self, game):
        """The state is running for game from now: its playtime counts.
        Library games only."""
        if game.game_id and game.front_since is None:
            game.front_since = time.monotonic()

    def behind(self, game):
        """It isn't running in front any more: the seconds since front()
        that aren't in its record yet. The caller adds them (add_playtime)
        when it suits, after Home's menu is up."""
        if game.front_since is None:
            return 0.0
        played, game.front_since = time.monotonic() - game.front_since, None
        return played

    def add_playtime(self, game, seconds):
        if game.game_id and seconds > 0:
            self.library.add_playtime(game.game_id, seconds, game.profile)

    def playtime_tick(self, game, now):
        """While it runs, from the watchdog: the time so far into its record
        whenever its total passes a whole --playtime-step, so a supervisor
        that dies takes less than that with it, and the record's whole
        minutes stay right."""
        stored, step = self.library.playtime(game.game_id, game.profile), self.args.playtime_step
        if (stored + now - game.front_since) // step > stored // step:
            self.add_playtime(game, now - game.front_since)
            game.front_since = now

    # ── the failure count ──
    def launched(self, game, now):
        """It has run --launched-after seconds past its first frame: the
        launch worked, and the count starts again. A later crash counts
        from 0."""
        game.pending = False
        before = self.failures.pop(game.cart, 0)
        self.events.write("launched", cart=game.cart, game=game.game_id, ran_s=now - game.started,
                          failures_before=before)
        self.save_failures(game.cart)

    def save_failures(self, key):
        """key's count, and whether its launch is under way, onto the disk
        through the store's writer, so nothing here waits for it: a library
        game's in its record, a dev cart's in dev-failures.json with every
        other dev cart's. Only what changed is written."""
        g = self.game
        if key in self.library.games:
            self.library.set_failures(key, self.failures.get(key, 0),
                                      bool(g and g.cart == key and g.pending))
            return
        carts = {k: {"failures": n, "launch_pending": False} for k, n in self.failures.items()
                 if k not in self.library.games}
        if g and g.pending and g.game_id is None:
            carts[g.cart] = {"failures": self.failures.get(g.cart, 0), "launch_pending": True}
        for k, v in carts.items():
            if self.dev_builds.get(k):
                v["build"] = self.dev_builds[k]
        data = (json.dumps(carts, indent=1, sort_keys=True) + "\n").encode()
        if data != self.dev_failures_data:
            self.dev_failures_data = data
            self.library.writer.write(self.dev_failures_path, data)

    def load_failures(self):
        """At start, after reconcile: every game's count from its record,
        and the dev carts'. A launch still pending is one the last
        supervisor didn't see the end of: it, or the console, went down
        while the game was starting. That counts as a failure, or a game
        that takes the console down with it could loop."""
        def count(v):
            return v if type(v) is int and v > 0 else 0

        found = {gid: (count(rec.get("failures")), rec.get("launch_pending") is True)
                 for gid, rec in self.library.games.items()}
        d, base = os.path.split(self.dev_failures_path)
        for name in os.listdir(d) if os.path.isdir(d) else ():
            if name.startswith(base + ".tmp-"):
                store.unlink(os.path.join(d, name))  # a write cut off; the file is whole
        dev = {}
        try:
            with open(self.dev_failures_path, "rb") as f:
                self.dev_failures_data = f.read()
            dev = json.loads(self.dev_failures_data)
        except FileNotFoundError:
            self.dev_failures_data = b"{}\n"
        except (OSError, ValueError, RecursionError) as e:
            self.events.write("failures_unreadable", path=self.dev_failures_path, error=str(e))
        for cart, v in (dev.items() if isinstance(dev, dict) else ()):
            if not isinstance(v, dict) or cart in found:
                continue
            # A count is the build's that failed (dev_build): one whose file
            # is gone, renamed or rebuilt since goes too.
            now = self.dev_build_of(cart)
            build = v.get("build")
            if now is None or (self.is_build(build) and build != now):
                continue
            found[cart] = (count(v.get("failures")), v.get("launch_pending") is True)
            self.dev_builds[cart] = now
        unfinished = []
        for key, (n, pending) in found.items():
            if pending:
                n += 1
                unfinished.append(key)
            if n:
                self.failures[key] = n
        for key in self.library.games:
            self.save_failures(key)
        self.save_failures(None)  # the dev carts'
        if self.failures or unfinished:
            self.events.write("failures_loaded", failures=self.failures, unfinished=unfinished)

    def dev_build_of(self, cart):
        """[size, mtime_ns] of the dev cart's file, or None without one."""
        path = self.dev_cart_path(cart)
        if not path:
            return None
        try:
            st = os.lstat(path)
        except OSError:
            return None
        if stat.S_ISLNK(st.st_mode):
            return None
        return [st.st_size, st.st_mtime_ns]

    @staticmethod
    def is_build(v):
        return isinstance(v, list) and len(v) == 2 and all(type(x) is int for x in v)

    def dev_build(self, cart):
        """A dev cart's count is for the build that failed. Another file
        under its name (a new build from couchmix-dev or by hand, another
        cart renamed to it) starts from 0, as Play anyway would, which the
        launcher has only for library games."""
        now = self.dev_build_of(cart)
        if now is None:
            return
        before, self.dev_builds[cart] = self.dev_builds.get(cart), now
        if before is not None and before != now and cart in self.failures:
            self.events.write("failures_reset", cart=cart, failures=self.failures.pop(cart), why="new_build")
            self.save_failures(cart)

    def classify_exit(self, game, rc):
        """Why the game ended, from its exit, its cgroup and its log: the
        loader's line for a library the cart needs and the console
        lacks, bwrap's for a jail that couldn't be built, or the signal or
        exit code (bwrap exits 128 + n for a game killed by signal n)."""
        log = ""
        try:
            with open(game.log_path, errors="replace") as logf:
                log = logf.read()[-20000:]
        except OSError:
            pass
        result = getattr(game, "scope_result", None)
        if game.unit and result is None:
            try:
                result = self.unit_result(game.unit)
            except (OSError, subprocess.SubprocessError):
                result = None
        if game.oom_kills or result == "oom-kill":
            if game.unit:
                return "oom", f"killed at MemoryMax={self.mem_max >> 20} MiB"
            return "oom", "killed by the kernel OOM killer"
        if game.first_frame is None:
            m = MISSING_LIBRARY.search(log)
            if m:
                return "missing_library", f"the console doesn't have {m.group(1).strip()}, which the game needs"
            m = JAIL_FAILED.search(log)
            if m:
                return "jail_failed", f"the jail couldn't be set up: {m.group(1).strip()}"
        if rc is None:
            return "crashed", "unknown exit status"
        sig, code = cartjail.exit_reason(rc)
        if code == 0:
            return "exited", None
        if sig:
            try:
                return "crashed", f"signal {signal.Signals(sig).name}"
            except ValueError:
                return "crashed", f"signal {sig}"
        return "crashed", f"exit code {code}"

    def unit_result(self, unit):
        r = subprocess.run(["systemctl", "--user", "show", "-p", "Result", "--value",
                            unit + ".scope"], capture_output=True, text=True, timeout=SCOPE_QUERY_SECONDS)
        return r.stdout.strip()

    # ── control ──
    def kill_game(self, reason, detail, sig=signal.SIGKILL):
        game = self.game
        if not game or game.exited.is_set():
            # One that has exited is still self.game while wait_game syncs
            # what it saved as it quit (--save-sync-wait): how it ended is
            # settled (its exit, or the kill already under way), and there's
            # nothing left to signal. Not a quit_timeout, which would count
            # against it.
            return
        game.kill_reason, game.kill_detail = reason, detail
        if game.proc is None:
            # Still waiting for its pads: it never starts, and the launch
            # ends with this reason (start_when_ready).
            self.events.write(
                "kill",
                cart=game.cart,
                reason=reason,
                detail=detail,
                sig=None,
                started=False,
            )
            game.go.set()
            if game.preparing:
                game.prepare_cancel.set()
                self.game_ended(game, None)
            return
        capture = reason in ("quit_timeout", "launch_timeout", "tasks_max") or (
            reason in ("cancelled", "quit") and sig == signal.SIGKILL
        )
        if getattr(game, "cgroup_frozen", False):
            self._thaw_game_cgroup(game)
            self.continued(game)
        if sig == signal.SIGTERM and game.term_at is None:
            game.term_at = time.monotonic()
            if game.suspended and not game.sigstop_fallback:
                # The shim leaves a cooperative pause for quit without sending R.
                # Give loads during shutdown their usual time after the pause.
                game.frame_beat = game.term_at
        # A game closed already is closing: a second quit (the power button
        # during Close game) lets it
        # finish. Its window may be down while it saves, and wlrctl, finding
        # none, would have it SIGTERMed mid-save.
        closed = (
            sig == signal.SIGTERM
            and reason in ("quit", "cancelled")
            and (game.closed or self.close_window(game))
        )
        trigger_ns = fresh = None
        if capture and sig == signal.SIGTERM:
            # A SIGTERM-first kill (tasks_max) has no deadline: sample once
            # after the trigger, so the evidence shows the game at the refusal.
            trigger_ns = time.monotonic_ns()
            fresh = self.fresh_evidence(game)
        signal_ns = time.monotonic_ns()
        try:
            if not closed:
                self.to_game(game, sig)
            if game.paused and sig != signal.SIGKILL and game.sigstop_fallback:
                self.to_game(game, signal.SIGCONT)
                self.continued(game)
        except ProcessLookupError:
            pass
        finally:
            # Diagnostic failures cannot prevent the signal request.
            extra = self.kill_evidence(game, signal_ns, trigger_ns, fresh) if capture else {}
            self.events.write(
                "kill",
                cart=game.cart,
                reason=reason,
                detail=detail,
                sig="close" if closed else sig.name,
                **extra,
            )
            self.broadcast(
                {
                    "event": "kill",
                    "t": time.monotonic(),
                    "cart": game.cart,
                    "reason": reason,
                    "detail": detail,
                    "sig": "close" if closed else sig.name,
                    **extra,
                }
            )

    def fresh_evidence(self, game):
        """One bounded sample on the kill path, never for a SIGKILL."""
        sampler = getattr(self, "thread_sampler", None)
        try:
            return sampler.capture(game) if sampler else None
        except Exception as error:
            sampler.failed(game, error)
            return None

    def kill_evidence(self, game, signal_ns, trigger_ns=None, fresh=None):
        """Read cached evidence after enforcing the deadline."""
        sampler = getattr(self, "thread_sampler", None)
        try:
            captured = sampler.snapshot(game, signal_ns, trigger_ns, fresh) if sampler else None
        except Exception as error:
            captured = {
                "version": 1,
                "launch_id": game.launch_id,
                "cart": game.cart,
                "wrapper_pid": game.pid,
                "game_pid": game.game_pid,
                "unit": game.unit,
                "signal_ns": signal_ns,
                "sample_status": "observer_failed",
                "sampler_error": str(error)[:160],
            }
        return {"diagnostics": captured}

    def close_window(self, game):
        """A quit (Close game, a cancel) for a game with no
        SIGTERM handler, which SIGTERM kills on the spot, saving nothing:
        GLFW has none, so Defold's engine and many a port's die so. It's
        asked to close its window instead, as a player closing it would,
        which such a game ends on in order (Defold's final()): the
        compositor sends its toplevel xdg_toplevel.close (wlrctl, the
        foreign-toplevel protocol; the shim gives every window the game's
        app id). A Q follows a close that went, so a paused one lets go
        and sees the close at once, its sound left silent (the shim's quit
        resume); a Q first would let it play its frames out loud behind
        the Home menu while wlrctl ran. It has --quit-grace to go, as a
        SIGTERMed game has; then SIGKILL, still a quit (_quit_timeout). A
        game that handles SIGTERM (SDL's: SDL_QUIT) gets SIGTERM as
        before, and so does one with no window to close (not yet drawn,
        say), or whose close didn't go (to_game writes the Q then). Under
        the lock. -> whether the close went."""
        if self.args.focus != "wlrctl" or not game.game_pid or catches_sigterm(game.game_pid) is not False:
            return False
        t0 = time.monotonic()
        try:
            r = subprocess.run(["wlrctl", "toplevel", "close", f"app_id:{cartjail.APP_ID}"],
                               capture_output=True, timeout=1.0)
            ok = r.returncode == 0  # 1: no such window
        except (OSError, subprocess.SubprocessError):
            ok = False
        self.events.write("close", cart=game.cart, game=game.game_id, ok=ok, took=time.monotonic() - t0)
        if ok:
            game.closed = True
            if game.ctl_w is not None:
                try:
                    os.write(game.ctl_w, b"Q")
                except OSError:
                    pass
        return ok

    def home(self, t_press=None):
        with self.lock:
            game = self.game
            if not game or self.state != "running":
                return {"ok": False, "error": f"no running game (state {self.state})"}
            if game.exited.is_set():
                return {"ok": False, "error": "the game has ended"}  # terminated is on its way
            t0 = time.monotonic()
            game.suspended = False
            game.suspended_at = None
            game.sigstop_fallback = False
            game.cgroup_frozen = False
            game.cgroup_freeze_failed = False
            game.rumble_muted = False
            self.to_game(game, signal.SIGUSR1)
            game.paused = True
            game.paused_at = time.monotonic()
            played = self.behind(game)
            self.events.write("pause", t_press=t_press)
            self.set_state("paused")
            self.focus("couchmix-launcher")
            self.events.write("home_done", t_press=t_press, took=time.monotonic() - t0)
            # The playtime after the menu is up too: it's a record to write.
            self.add_playtime(game, played)
            return {"ok": True}

    def resume(self, t_press=None):
        with self.lock:
            game = self.game
            if not game or self.state != "paused":
                return {"ok": False, "error": f"no paused game (state {self.state})"}
            if game.exited.is_set():
                return {"ok": False, "error": "the game has ended"}
            if game.kill_reason:
                # On its way out (a Quit saving, or a kill): in front again
                # it would show its last moments and drop back to the menu,
                # and a launcher waiting to start another game after it
                # would be told it's running.
                return {"ok": False, "error": f"the game is closing ({game.kill_reason})"}
            self.focus("couchmix-game")
            was_fallback = game.sigstop_fallback
            was_frozen = game.cgroup_frozen
            was_muted = game.rumble_muted
            if was_frozen:
                self._thaw_game_cgroup(game)
            self.to_game(game, signal.SIGUSR2)
            if was_fallback:
                self.to_game(game, signal.SIGCONT)
            self.continued(game)
            game.paused = False
            game.paused_at = None
            game.cgroup_frozen = False
            game.cgroup_freeze_failed = False
            game.rumble_muted = False
            game.sigstop_fallback = False
            game.suspended = False
            game.suspended_at = None
            self.display_lost_since = None
            self.events.write("resume", t_press=t_press)
            self.set_state("running")
            self.front(game)
            if was_muted or was_fallback:
                self.mute_rumble(False)
            return {"ok": True}

    def quit(self):
        with self.lock:
            if not self.game:
                return {"ok": False, "error": "no game"}
            game = self.game
            if game.exited.is_set() and game.scope_cleanup_error:
                # Retry only the unconfirmed scope. The process and saves already ended.
                if not game.scope_retrying and not game.reaped:
                    game.scope_cleanup_error = None
                    rc = game.exit_rc if game.exit_rc is not None else game.proc.returncode
                    game.waiter = threading.Thread(target=self.finish_game_scope,
                                                   args=(game, rc), daemon=True)
                    game.waiter.start()
                return {"ok": True, "within_s": self.scope_cleanup_within()}
            # Launching with no first frame yet: the player gave up waiting.
            if (self.state == "launching" and game.first_frame is None
                    and game.kill_reason in (None, "cancelled")):
                return self.cancel(game)
            if self.game.kill_reason in ("oom", "tasks_max"):
                # Already SIGKILLed over its GPU driver memory, or on its
                # way out over its threads: keep why.
                return {"ok": True, "within_s": self.quit_within(game)}
            self.kill_game("quit", None, signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
            return {"ok": True, "within_s": self.quit_within(game)}

    def cancel(self, game):
        """B on the starting screen: the launch stops as Close game would,
        SIGTERM then SIGKILL after --quit-grace, with reason cancelled
        either way. Not a failure, nor a play (wait_game), and the game
        never comes to the front (read_heartbeat, raise_game)."""
        if game.kill_reason != "cancelled":
            self.events.write("cancel", cart=game.cart, game=game.game_id,
                              waited=time.monotonic() - game.started)
            self.kill_game("cancelled", "cancelled while starting", signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
        return {"ok": True, "cancelled": True, "within_s": self.quit_within(game)}

    def _quit_timeout(self, game):
        with self.lock:
            if self.game is not game or game.proc is None or game.exited.is_set():
                return  # gone within the grace: a quit, whatever its sync takes
            # A long asset load when the SIGTERM came: the runner quits, and
            # saves, once the frame it's in ends, after the load. So Close
            # game mid-load isn't a quit_timeout while its bytes move, up to
            # --load-deadline (quit_by); one that stalls is ended
            # --quit-grace after its last progress.
            now = time.monotonic()
            left = self.quit_by(game) - now
            if left > 0:
                later(left, self._quit_timeout, game)
                return
            if game.closed:
                detail = self.late_detail(game, f"did not close within {self.args.quit_grace}s", now)
            else:
                detail = self.late_detail(game, f"did not exit within {self.args.quit_grace}s of SIGTERM", now)
            if game.kill_reason == "cancelled":
                # Still cancelled: a slow exit isn't the game's failure here.
                self.kill_game("cancelled", f"cancelled while starting; {detail}")
            elif game.closed:
                # Asked to close its window, which a game may take no
                # notice of (or ask the player first): a quit still, as
                # the SIGTERM such a game dies of would have made it.
                self.kill_game("quit", detail)
            else:
                self.kill_game("quit_timeout", detail)

    def tasks_max_hit(self, game, now):
        """The game was refused a thread (or a process). A game refused one
        may wait forever for it (Mesa's disk cache, a library's workers) or
        play on without SDL's audio thread; and the limit
        has room for several times what any game uses, so it's in trouble. End it now, with the reason, not at
        the launch deadline as a launch_timeout. SIGTERM first, so
        it saves if it can, as Quit does; the watchdog sends SIGKILL after
        --quit-grace, or as a quit waits for a load (quit_by), keeping the
        reason. No timer thread: without a scope
        the game's cgroup is ours, and it may have no room for one."""
        self.kill_game("tasks_max", self.tasks_detail(game), signal.SIGTERM)
        game.kill_by = now + self.args.quit_grace

    def update_display_loss(self, game, now):
        """Track DRM connector loss while a game is active, returning whether
        all non-Writeback connectors are currently disconnected."""
        if not game or self.state not in ("launching", "running", "paused"):
            self.display_lost_since = None
            self.display_resumed_at = None
            return False
        if not has_connected_display(getattr(self.args, "drm", "")):
            if getattr(self, "display_lost_since", None) is None:
                self.display_lost_since = now
            return True
        if getattr(self, "display_lost_since", None) is not None:
            self.display_lost_since = None
            self.display_resumed_at = now
        return False

    # ── watchdog ──
    def watchdog(self):
        last_ping = 0.0
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            if now - last_ping > 1.0:
                sd_notify("WATCHDOG=1")
                last_ping = now
            self.watchdog_tick()

    def watchdog_tick(self, now=None):
        a = self.args
        # Read the GPU driver's memory once a second, outside the lock: with
        # many open files /proc can be slow, and commands wait on the lock.
        g, kernel_gpu = self.game, 0
        t = time.monotonic() if now is None else now
        if g and g.proc is not None and not g.exited.is_set():
            self.check_log(g, t)
        if g and g.unit and g.game_pid and t >= g.gpu_check_at:
            g.gpu_check_at = t + 1.0
            kernel_gpu = panthor_kernel_bytes(g.game_pid, self.proc_root)
        with self.lock:
            t0 = time.monotonic() if now is None else now
            game = self.game
            if game and game.preparing and t0 > game.prepare_deadline:
                prep_msg = "preparing the dev cart took too long"
                self.reject(game.cart, game.game_id, "launch_timeout", prep_msg)
                self.kill_game("launch_timeout", prep_msg)
                return
            if game and (game.proc is None or game.exited.is_set()):
                # Waiting for its pads, nothing running yet; or exited,
                # its last save syncing before wait_game says so.
                if (game.exited.is_set() and getattr(game, "scope_cleanup_error", None)
                        and not getattr(game, "reaped", False) and not getattr(game, "scope_retrying", False)
                        and t0 >= getattr(game, "scope_retry_at", 0.0)):
                    game.scope_retry_at = t0 + getattr(game, "scope_retry_delay", 0.5)
                    threading.Thread(target=self.finish_game_scope,
                                     args=(game, getattr(game, "exit_rc", None)), daemon=True).start()
                return
            if game and game.kill_by and t0 > max(game.kill_by, self.quit_by(game)):
                game.kill_by = None
                still = f"{game.kill_detail}; still running {a.quit_grace}s after SIGTERM"
                self.kill_game("tasks_max", self.late_detail(game, still, t0))
            if game and game.front_since is not None:
                self.playtime_tick(game, t0)
            if not game or game.kill_reason:
                self.update_display_loss(None, t0)
                return
            if game.cgroup is None:
                game.cgroup = self.game_cgroup(game)
            self.read_oom_kills(game)
            self.read_mem_peak(game)
            self.read_tasks(game)
            if kernel_gpu and game is g and game.cgroup:
                used = (read_number(os.path.join(game.cgroup, "memory.current")) or 0) + kernel_gpu
                if used > self.mem_max:
                    self.kill_game("oom", f"{used >> 20} MiB with {kernel_gpu >> 20} MiB of GPU driver memory "
                                          f"outside the scope, over MemoryMax={self.mem_max >> 20} MiB")
                    return
            if now is None:
                now = time.monotonic()
            if game.tasks_refused:
                self.tasks_max_hit(game, now)
                return
            if game.pending and game.first_frame is not None and now - game.first_frame >= a.launched_after:
                self.launched(game, now)
            display_lost = self.update_display_loss(game, now)
            pause_after = getattr(a, "display_loss_pause", 0.0)
            if (display_lost and self.state == "running" and pause_after > 0
                    and now - self.display_lost_since >= pause_after):
                disconnected_s = round(now - self.display_lost_since, 3)
                self.events.write("display_loss_pause", cart=game.cart, game=game.game_id,
                                  disconnected_s=disconnected_s)
                if self.home().get("ok"):
                    self.broadcast({"event": "display_loss_pause", "cart": game.cart,
                                    "game": game.game_id, "disconnected_s": disconnected_s})
            resumed_at = getattr(self, "display_resumed_at", None)
            effective_started = max(game.started, resumed_at) if resumed_at is not None else game.started
            if self.state == "launching":
                # Loads whose bytes move before the first frame hold it off,
                # up to --load-deadline.
                moving_load = (game.in_load and game.last_beat is not None
                               and now - game.last_beat <= a.heartbeat_deadline)
                limit = max(a.launch_deadline, a.load_deadline) if moving_load else a.launch_deadline
                if moving_load and now - game.started > limit:
                    detail = f"no frame within {limit}s; still loading (--load-deadline {a.load_deadline}s)"
                    self.kill_game("launch_timeout", self.load_stopped(game, detail))
                elif not display_lost and now - effective_started > limit:
                    detail = f"no frame within {limit}s"
                    self.kill_game("launch_timeout", self.load_stopped(game, detail))
            elif (self.state == "paused" and not game.kill_reason
                  and game.paused_at is not None and now - game.paused_at >= a.coop_pause_fallback):
                if not game.suspended and not game.sigstop_fallback and not game.cgroup_frozen:
                    if self._freeze_game_cgroup(game):
                        game.cgroup_frozen = True
                        game.stopped_at = now
                        pads = self.mute_rumble(True)
                        game.rumble_muted = True
                        self.events.write("pause_fallback", cart=game.cart, game=game.game_id,
                                          mode="cgroup_freeze", waited=round(now - game.paused_at, 4), pads=pads)
                    else:
                        self.to_game(game, signal.SIGSTOP)
                        game.sigstop_fallback = True
                        game.stopped_at = now
                        pads = self.mute_rumble(True)
                        game.rumble_muted = True
                        self.events.write("pause_fallback", cart=game.cart, game=game.game_id,
                                          mode="sigstop", waited=round(now - game.paused_at, 4), pads=pads)
                elif (game.suspended and not game.cgroup_frozen and not game.sigstop_fallback
                      and not getattr(game, "cgroup_freeze_failed", False)):
                    suspended_at = getattr(game, "suspended_at", None)
                    fade_ready = (suspended_at if suspended_at is not None else game.paused_at) + AUDIO_FADE_GRACE
                    if now >= fade_ready:
                        if self._freeze_game_cgroup(game):
                            game.cgroup_frozen = True
                            game.stopped_at = game.stopped_at or now
                            self.events.write("pause_freeze", cart=game.cart, game=game.game_id,
                                              waited=round(now - game.paused_at, 4))
                        elif game.cgroup is not None:
                            game.cgroup_freeze_failed = True

    # ── stale games from a previous supervisor ──
    def pidfile(self):
        return os.path.join(self.args.runtime_dir, "couchmix-game.pid")

    def _start_ticks_of(self, pid):
        if not pid or pid <= 0:
            return 0
        st = process_stat(pid, getattr(self, "proc_root", "/proc"))
        return (st.get("start_ticks") or 0) if st else 0

    def _pgrp_reused(self, pid, expected_ticks):
        if not pid or pid <= 0:
            return True
        if expected_ticks and expected_ticks > 0:
            st = process_stat(pid, getattr(self, "proc_root", "/proc"))
            if st is not None and st.get("start_ticks") != expected_ticks:
                return True
        return False

    def _stale_pid_alive(self, pid, expected_ticks):
        if not pid or pid <= 0:
            return False
        if expected_ticks and expected_ticks > 0:
            proc_root = getattr(self, "proc_root", "/proc")
            st = process_stat(pid, proc_root)
            if st is not None:
                return st.get("start_ticks") == expected_ticks
            if os.path.isdir(proc_root):
                return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return not (expected_ticks and expected_ticks > 0)

    def write_pidfile(self):
        try:
            if self.game and self.game.proc and not self.game.exited.is_set():
                g = self.game
                jail_pid = (g.jail and g.jail.child_pid) or 0
                pid_ticks = g.pid_start_ticks
                if not pid_ticks:
                    pid_ticks = self._start_ticks_of(g.pid)
                    g.pid_start_ticks = pid_ticks
                game_ticks = g.game_start_ticks or self._start_ticks_of(g.game_pid)
                jail_ticks = g.jail_start_ticks
                if not jail_ticks and jail_pid:
                    jail_ticks = self._start_ticks_of(jail_pid)
                    g.jail_start_ticks = jail_ticks
                with open(self.pidfile(), "w") as f:
                    f.write(f"{g.pid} {g.unit or '-'} {g.game_pid or 0} {jail_pid} "
                            f"{pid_ticks or 0} {game_ticks or 0} {jail_ticks or 0}\n")
            elif os.path.exists(self.pidfile()):
                os.remove(self.pidfile())
        except OSError:
            pass

    def reap_stale(self):
        """A game left over from a crashed supervisor has no watchdog and no
        heartbeat reader. Stop it (SIGTERM, so it saves) and start clean."""
        if self.args.scope:
            r = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                "couchmix-game-*.scope"],
                               capture_output=True, text=True)
            units = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
            for unit in units:
                try:
                    cg_r = subprocess.run(
                        ["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit],
                        capture_output=True, text=True, timeout=2.0,
                    )
                    cg_rel = cg_r.stdout.strip() if cg_r.returncode == 0 else ""
                except (OSError, subprocess.SubprocessError):
                    cg_rel = ""
                if cg_rel:
                    self._thaw_cgroup_path("/sys/fs/cgroup/" + cg_rel.lstrip("/"), unit)
                self.events.write("reap_stale", unit=unit)
                subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        try:
            # bwrap's pid, its unit, the game's pid, the jail's first
            # process, and their start_ticks (see write_pidfile).
            with open(self.pidfile()) as pf:
                wrapper, unit_col, game, jail, wrapper_start, game_start, jail_start = pf.read().split()
            unit_name = unit_col if unit_col != "-" else None
            pid, game_pid, jail_pid = int(wrapper), int(game), int(jail)
            pid_ticks, game_ticks, jail_ticks = int(wrapper_start), int(game_start), int(jail_start)
            if pid <= 0 or min(game_pid, jail_pid, pid_ticks, game_ticks, jail_ticks) < 0:
                raise ValueError("invalid pidfile")

            pgrp_ok = not self._pgrp_reused(pid, pid_ticks)
            game_ok = self._stale_pid_alive(game_pid, game_ticks) if game_pid else False

            if unit_name and (game_ok or pgrp_ok):
                cg = self.cgroup_of(game_pid if game_ok else pid)
                if cg:
                    self._thaw_cgroup_path(cg, unit_name)

            if pgrp_ok:
                try:
                    os.killpg(pid, signal.SIGCONT)
                except OSError:
                    pass

            def to_game(sig):
                # Without the game's pid (the last supervisor went before
                # bwrap said it), bwrap's process group, which the game is in.
                if game_pid:
                    if not self._stale_pid_alive(game_pid, game_ticks):
                        raise ProcessLookupError
                    os.kill(game_pid, sig)
                elif pgrp_ok and not self._pgrp_reused(pid, pid_ticks):
                    os.killpg(pid, sig)
                else:
                    raise ProcessLookupError

            # The game saves on SIGTERM (a paused one too: the shim lets
            # it go on SDL's quit); bwrap alone would just die.
            if game_ok or (not game_pid and pgrp_ok):
                try:
                    to_game(signal.SIGTERM)
                    self.events.write("reap_stale", pid=pid, game_pid=game_pid)
                    for _ in range(30):
                        time.sleep(0.1)
                        try:
                            to_game(0)
                        except ProcessLookupError:
                            break
                except (ProcessLookupError, PermissionError):
                    pass
            for p, ticks in ((jail_pid, jail_ticks), (pid, pid_ticks)):
                if p and self._stale_pid_alive(p, ticks):
                    try:
                        os.kill(p, signal.SIGKILL)
                    except OSError:
                        pass
            if not jail_pid:
                try:
                    to_game(signal.SIGKILL)
                except OSError:
                    pass
        except (OSError, ValueError, IndexError):
            pass
        self.write_pidfile()

    @staticmethod
    def _validate_pads(raw_pads):
        if not isinstance(raw_pads, dict):
            return None, "pads must be an object"
        if len(raw_pads) > 64:
            return None, "too many pad slots"
        slots = {}
        for k, v in raw_pads.items():
            if type(k) is int:
                idx = k
            elif isinstance(k, str) and k.isascii() and k.isdigit():
                idx = int(k)
            else:
                return None, f"invalid slot key: {k!r}"
            if idx < 0 or idx >= 64:
                return None, f"slot out of range: {idx}"
            slot_key = str(idx)
            if slot_key in slots:
                return None, f"duplicate slot key: {k!r}"
            if not isinstance(v, str) or not v or "\0" in v or len(v) > 256:
                return None, "pad key must be a non-empty string"
            slots[slot_key] = {"key": v, "connected": True}
        return slots, None

    # ── main loop ──
    def handle(self, conn, msg):
        cmd = msg.get("cmd")
        self.events.write("cmd", cmd=cmd, t_client=msg.get("t"))
        if cmd == "list":
            try:
                entries = os.listdir(self.args.carts)
            except FileNotFoundError:
                return {"ok": True, "carts": [], "covers": {}, "failures": self.failures}
            carts = sorted(c for c in entries if not c.startswith(".") and self.dev_cart_path(c))
            return {"ok": True, "carts": carts, "covers": self.dev_covers(carts), "failures": self.failures}
        if cmd == "carts_changed":
            # The launcher lists dev carts when it connects and after each
            # game; a cart copied in meanwhile would wait for one of those.
            self.broadcast({"event": "carts_changed"})
            return {"ok": True}
        if cmd == "prepare_dev_cart":
            return self.prepare_dev_cart(
                msg.get("cart", ""),
                conn=conn,
                staged=msg.get("staged"),
                staged_manifest=msg.get("staged_manifest"),
                expected_sha256=msg.get("expected_sha256"),
                expected_size=msg.get("expected_size"),
                want_delta=msg.get("want_delta"),
                delta_plan=msg.get("delta_plan"),
                staged_delta=msg.get("staged_delta"),
            )
        if cmd == "launch":
            return self.launch(msg.get("cart", ""), game=msg.get("game"), conn=conn)
        if cmd == "pads_ready":
            return self.pads_ready(msg.get("pads"))
        if cmd in LIBRARY_COMMANDS:
            try:
                target = self.library.catalogs if cmd in CATALOG_COMMANDS else self.library
                return getattr(target, "cmd_" + cmd)(msg)
            except OSError as e:
                # A full or failing disk is an answer, not a supervisor crash.
                self.events.write("library_error", cmd=cmd, error=str(e))
                return {"ok": False, "error": "disk_error", "detail": str(e)}
        if cmd == "home":
            return self.home(msg.get("t"))
        if cmd == "resume":
            return self.resume(msg.get("t"))
        if cmd == "quit":
            return self.quit()
        if cmd == "hold_raise":
            return self.hold_raise()
        if cmd == "cleared":
            return self.cleared()
        if cmd == "refocus":
            return self.refocus()
        if cmd == "status":
            if msg.get("makes_pads") is True:
                conn.makes_pads = True
            g = self.game
            sampler = getattr(self, "thread_sampler", None)
            source = sampler.identity.get("launcher_source_sha256") if sampler else None
            return {
                "ok": True,
                "state": self.state,
                "dev_delta_max_bytes": self.caps["cart_bytes"],
                "hardware": self.hardware_profile,
                "cart": g.cart if g else None,
                "game": g.game_id if g else None,
                "pid": g.pid if g else None,
                "game_pid": g.game_pid if g else None,
                "unit": g.unit if g else None,
                "process_start_ticks": g.game_start_ticks if g else None,
                "launch_id": g.launch_id if g else None,
                "launcher_source_sha256": source,
                "slots": self.slots,
                "later_slots": self.later_slots,
                "profile": self.library.active,
                "drawn": g.drawn if g else None,
                "scope_cleanup_error": g.scope_cleanup_error if g else None,
            }
        if cmd == "pad_lost":
            return self.pad_lost(msg.get("key"), msg.get("why"), msg.get("t"), msg.get("slot"))
        if cmd == "set_pads":
            raw_pads = msg["pads"] if "pads" in msg and msg["pads"] is not None else (
                {} if "pads" not in msg else None
            )
            slots, pad_err = self._validate_pads(raw_pads)
            if pad_err is not None:
                return {"ok": False, "error": "bad_pads", "detail": pad_err}
            if msg.get("later") and self.game:
                # Change player order with a game suspended: the game keeps
                # its numbering, and the next one gets this (wait_game).
                self.later_slots = slots
                return {"ok": True, "later": True}
            self.later_slots = None  # a newer order than the one kept for later
            if self.game:
                return {"ok": False, "error": "the game owns the slots while it runs"}
            self.slots = slots
            return {"ok": True}
        if cmd == "reset_failures":
            key = msg.get("game") or msg.get("cart")
            if isinstance(key, str):
                self.failures.pop(key, None)
                self.save_failures(key)
            return {"ok": True}
        if cmd == "sync":
            # Answered from the writers' threads, so the loop doesn't wait:
            # the library's, then the event log's.
            self.library.writer.after(lambda: self.events.after(
                lambda: self.reply(conn, {"ok": True, "reply_to": "sync"})))
            return None
        if cmd == "sync_log":
            self.events.after(lambda: self.reply(conn, {"ok": True, "reply_to": "sync_log"}))
            return None
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    def serve(self):
        path = self.args.socket
        if os.path.lexists(path):
            os.remove(path)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            srv.bind(path)
        finally:
            os.umask(old_umask)
        os.chmod(path, 0o600)
        srv.listen(8)
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ, "listen")
        sel.register(self.wake_r, selectors.EVENT_READ, "wake")
        try:
            if self.args.hardware_profile is None:
                profile = self.probe_hardware()
                if profile is not None:
                    self.hardware_profile = profile
            self.reap_stale()
            # Restore all three source names before recovery tickets can retire
            # the prior install or a client can play a partially promoted cart.
            dev_install.recover_publications(self.dev_trees, self.args.carts)
            # Snapshot before accepting commands, so no current preparation can
            # enter this list. Cleaning a crashed worker's large tree stays off
            # the loop just like cleaning a retired tree after a successful swap.
            stale = dev_install.stale_preparations(self.dev_trees, carts_dir=self.args.carts)
            recoveries = dev_install.retirement_snapshot(self.dev_trees)
            if stale or os.path.isdir(self.dev_trees):
                threading.Thread(target=self.remove_dev_preparations, args=(stale, recoveries), daemon=True).start()
            with self.lock:
                self.library.reap_stale_worker()
                self.library.reconcile()
                self.load_failures()
            # What reconcile repaired, and the launches load_failures counted,
            # are on disk before anyone is answered.
            self.library.writer.flush()
            if self.hardware_profile["graphics"] is None:
                threading.Thread(target=self.retry_hardware_probe, daemon=True).start()
            threading.Thread(target=self.watchdog, daemon=True).start()
            self.events.write("supervisor_start", pid=os.getpid(), args=vars(self.args))
            sd_notify("READY=1")
            print(f"couchmix-supervisor: listening on {path}", flush=True)
            while not self.stopping:
                # Ask for writability only where output is waiting.
                with self.lock:
                    for key in list(sel.get_map().values()):
                        c = key.data
                        if isinstance(c, Client):
                            want = selectors.EVENT_READ | (selectors.EVENT_WRITE if c.out else 0)
                            if key.events != want:
                                sel.modify(c.sock, want, c)
                for key, events in sel.select(timeout=1.0):
                    if key.data == "listen":
                        if self.stopping:
                            break
                        sock, _ = srv.accept()
                        sock.setblocking(False)
                        c = Client(sock)
                        sel.register(sock, selectors.EVENT_READ, c)
                        with self.lock:
                            self.clients.append(c)
                        continue
                    if key.data == "wake":
                        try:
                            while os.read(self.wake_r, 4096):
                                pass
                        except BlockingIOError:
                            pass
                        if self.stopping:
                            break
                        continue
                    c = key.data
                    if events & selectors.EVENT_WRITE:
                        with self.lock:
                            self.flush_client(c)
                    if not events & selectors.EVENT_READ:
                        continue
                    try:
                        data = c.sock.recv(65536)
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        data = b""
                    c.inbuf += data
                    if not data or len(c.inbuf) > CLIENT_MAX_LINE and b"\n" not in c.inbuf:
                        sel.unregister(c.sock)
                        with self.lock:
                            self.drop_client(c)
                        c.sock.close()
                        continue
                    while b"\n" in c.inbuf:
                        line, c.inbuf = c.inbuf.split(b"\n", 1)
                        try:
                            if len(line) > CLIENT_MAX_LINE:
                                raise ValueError("oversize command")
                            msg = json.loads(line)
                            if not isinstance(msg, dict):
                                raise ValueError("not an object")
                        except (ValueError, RecursionError):
                            self.reply(c, {"ok": False, "error": "bad json"})
                            continue
                        with self.lock:
                            try:
                                resp = self.handle(c, msg)
                            except Exception as e:  # noqa: BLE001
                                # A bug in one command is that command's error,
                                # not the end of every game and download.
                                self.events.write("command_crashed", cmd=msg.get("cmd"), error=repr(e),
                                                  trace=traceback.format_exc())
                                resp = {"ok": False, "error": "internal_error", "detail": repr(e)}
                            if resp is not None:  # None: answered later
                                resp["reply_to"] = msg.get("cmd")
                                self.reply(c, resp)
        finally:
            self.probe_stop.set()
            for key in list(sel.get_map().values()):
                c = key.data
                if isinstance(c, Client):
                    try:
                        sel.unregister(c.sock)
                    except Exception:  # noqa: BLE001
                        pass
                    c.sock.close()
            sel.close()
            srv.close()


def default_runtime_dir():
    env = os.environ.get("XDG_RUNTIME_DIR")
    if env:
        return env
    run_user = f"/run/user/{os.getuid()}"
    try:
        st = os.lstat(run_user)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
            return run_user
    except OSError:
        pass
    return "/tmp"


def arg_parser():
    rt = default_runtime_dir()
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--runtime-dir", default=rt)
    p.add_argument("--carts", default=os.path.expanduser("~/couchmix/carts"),
                   help="dev carts, launched by file name")
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--library", default=os.path.expanduser("~/couchmix/library"),
                   help="installed games: <id>/game.json and <id>/root/, the cart's tree")
    p.add_argument("--downloads", default=os.path.expanduser("~/couchmix/downloads"))
    p.add_argument("--saves", default=os.path.expanduser("~/couchmix/saves"),
                   help="saves, under <profile id>/; never touched by remove")
    p.add_argument("--profiles", default=None,
                   help="the profiles and the active one (default: profiles.json beside --saves)")
    p.add_argument("--fetch-python", default=sys.executable or "python3")
    p.add_argument("--download-stall", type=float, default=30.0,
                   help="seconds without progress (DNS included) before a download gives up")
    p.add_argument("--download-reserve", default="256M",
                   help="free space a download must leave for saves and logs")
    p.add_argument("--bwrap", default="bwrap", help="bubblewrap, which builds each game's jail")
    p.add_argument("--fullscreen", action="store_true", help="make SDL game windows fullscreen")
    p.add_argument("--dev-backtraces", action="store_true",
                   help="symbolize developer carts' crashes (no game id) for couchmix dev")
    p.add_argument("--game-env", action="append", default=[], help="KEY=VALUE for the game")
    p.add_argument("--video-driver", default="wayland" if os.environ.get("WAYLAND_DISPLAY") else "",
                   help="SDL video driver for games (default: wayland when WAYLAND_DISPLAY is set)")
    p.add_argument("--coop-pause-fallback", type=float, default=0.3,
                   help="seconds Home waits for cooperative pause before falling back to SIGSTOP")
    p.add_argument("--focus", choices=["wlrctl", "none"], default="wlrctl")
    p.add_argument("--pads-wait", type=float, default=1.0,
                   help="the longest a launch waits for couchmix-input's pads_ready before bwrap starts "
                        "(see Pads before the game)")
    p.add_argument("--raise-hold", type=float, default=0.5,
                   help="at most this long after a game's first frame, the launcher on top (hold_raise)")
    p.add_argument("--scope", action=argparse.BooleanOptionalAction, default=True,
                   help="run each game in a systemd user scope (default on)")
    p.add_argument("--allow-software-gpu", action="store_true",
                   help="include software graphics drivers in the profile and jail")
    p.add_argument("--hardware-profile", type=hardware_override, metavar="JSON-OR-PATH",
                   help="simulate a hardware profile for development")
    p.add_argument("--memory-max", default="auto",
                   help="each game scope's memory limit, or 'auto' to reserve 512 MiB of MemTotal "
                        "(ignored with --no-scope)")
    p.add_argument("--vram-budget", default="auto",
                   help="Vulkan heap budget advertised via COUCHMIX_VRAM_BUDGET: 'auto' clamps advertised "
                        "Vulkan heaps to MemoryMax/2; '0' disables clamping")
    p.add_argument("--oom-score-adj", type=int, default=300,
                   help="oom_score_adj written to /proc/<pid>/oom_score_adj for game processes (0 leaves "
                        "unchanged)")
    p.add_argument("--max-entry-bytes", default=None,
                   help="the largest file in a cart (default: the validator's, "
                        f"{validate.CAPS['entry_bytes'] >> 20}M)")
    p.add_argument("--tasks-max", type=int, default=64,
                   help="each game scope's TasksMax, bwrap and its jail included: room for several "
                        "times what a game uses")
    p.add_argument("--heartbeat-deadline", type=heartbeat_deadline, default=2.0)
    p.add_argument("--launch-deadline", type=float, default=15.0)
    p.add_argument("--quit-grace", type=float, default=3.0)
    p.add_argument("--save-sync-wait", type=float, default=5.0,
                   help="the longest a game's end waits for its last save to be synced before terminated")
    p.add_argument("--load-deadline", type=float, default=30.0,
                   help="the longest a game may go without a frame while its loads' bytes move: past it, "
                        "a launch_timeout; a quit waits for a load no longer")
    p.add_argument("--drm", default="/sys/class/drm",
                   help="sysfs DRM class directory to check connector status (empty disables checks)")
    p.add_argument("--display-loss-pause", type=float, default=5.0,
                   help="seconds with zero connected DRM display connectors before a running game is "
                        "paused (<= 0 disables auto-pause while still holding off launch timeouts)")
    p.add_argument("--max-failures", type=int, default=3,
                   help="abnormal exits in a row before a game is refused until reset_failures")
    p.add_argument("--launched-after", type=float, default=10.0,
                   help="seconds after its first frame at which a launch has worked: the count is cleared")
    # Tests only: playtime reaches the record each time it passes a whole one of these.
    p.add_argument("--playtime-step", type=float, default=60.0, help=argparse.SUPPRESS)
    p.add_argument("--allow-private", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--log-max", default="8M", help="events.jsonl rotates to events.jsonl.1 past this")
    p.add_argument("--runs-keep", type=int, default=40, help="the newest games' run logs kept in runs/")
    p.add_argument("--runs-max-bytes", default="100M", help="and no more than this of them")
    p.add_argument("--frames-max", default="16M", help="a run's .frames rotates to .frames.1 past this")
    p.add_argument("--run-log-max", default="16M", help="a run's .log is cut back past this")
    return p


def install_sigterm_handler(sup):
    def on_sigterm(*_):
        sup.stopping = True
        sup.wake_serve()

    signal.signal(signal.SIGTERM, on_sigterm)
    return on_sigterm


def main():
    args = arg_parser().parse_args()
    slow_fsync_for_tests()
    # Tests only: each log append waits while this file exists, like one on
    # the Pi's SD card behind a big synced write (JsonLog).
    JsonLog.gate = os.environ.get("COUCHMIX_TEST_LOG_GATE") or None
    sup = Supervisor(args)
    install_sigterm_handler(sup)
    try:
        try:
            sup.serve()
        except KeyboardInterrupt:
            pass
    finally:
        # Stopped (SIGTERM from systemd, or ^C): what the writer has queued
        # reaches the disk before we go, and no download starts meanwhile.
        with sup.lock:
            sup.library.closing = True
            if sup.game and sup.game.preparing:
                sup.game.prepare_cancel.set()
            for prep in list(sup.dev_prepares.values()):
                prep["cancel"].set()
            sup.dev_prepares.clear()
            if sup.game:  # the next supervisor stops it: its playtime ends here
                sup.add_playtime(sup.game, sup.behind(sup.game))
                if getattr(sup.game, "cgroup_frozen", False):
                    sup._thaw_game_cgroup(sup.game)
                if (getattr(sup.game, "rumble_muted", False)
                        or (getattr(sup.game, "paused", False) and getattr(sup.game, "sigstop_fallback", False))):
                    sup.mute_rumble(False)
                    sup.game.rumble_muted = False
        sup.library.close()
        sup.library.writer.flush()
        sup.events.close()  # what it had queued is in events.jsonl


def slow_fsync_for_tests():
    """Tests only: every fsync in this process made slow, like one on the
    Pi's SD card behind someone else's writeback, to show none of them is on
    the loop. COUCHMIX_TEST_FSYNC_DELAY is seconds added to each;
    COUCHMIX_TEST_FSYNC_GATE is a file each waits on while it exists;
    COUCHMIX_TEST_FSYNC_LOG is a file each done fsync appends its path to,
    as a JSON line with its CLOCK_MONOTONIC time; COUCHMIX_TEST_FSYNC_EIO is
    a file holding a path: while it's there, an fsync of anything under
    that path fails with EIO, as a failing card's does."""
    delay = float(os.environ.get("COUCHMIX_TEST_FSYNC_DELAY") or 0)
    gate = os.environ.get("COUCHMIX_TEST_FSYNC_GATE")
    log = os.environ.get("COUCHMIX_TEST_FSYNC_LOG")
    eio = os.environ.get("COUCHMIX_TEST_FSYNC_EIO")
    if not delay and not gate and not log and not eio:
        return
    real = os.fsync

    def path_of(fd):
        try:
            return os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            return None

    def fsync(fd):
        time.sleep(delay)
        while gate and os.path.exists(gate):
            time.sleep(0.02)
        if eio:
            try:
                under = open(eio).read().strip()
            except OSError:
                under = None
            path = path_of(fd)
            if under and path and (path == under or path.startswith(under.rstrip("/") + "/")):
                raise OSError(errno.EIO, os.strerror(errno.EIO))
        real(fd)
        if log:
            with open(log, "a") as f:
                f.write(json.dumps({"t": time.monotonic(), "path": path_of(fd)}) + "\n")
    os.fsync = fsync


if __name__ == "__main__":
    main()
