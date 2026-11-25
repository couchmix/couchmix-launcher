#!/usr/bin/env python3
"""couchmix-supervisor: the game process and the cart library.

Owns the game process and the cart library. Talks to the launcher (and test
harness) over a Unix socket using one JSON object per line.

Commands (client -> supervisor):
  {"cmd": "list"}                      dev carts in --carts, for the bench
  {"cmd": "carts_changed"}             someone put a cart in --carts (couchmix-dev
                                       push): tells every client, so the launcher
                                       lists them again
  {"cmd": "prepare_dev_cart", "cart": "x.cmx", "staged"?: ".push-...tmp",
      "expected_sha256"?: ..., "expected_size"?: ...}
                                       validate and durably install a dev cart off
                                       the control loop without launching it; with
                                       staged, atomically promotes the staged file
                                       only after durable publication so a failed
                                       update leaves any prior version playable
  {"cmd": "launch", "game": id}        start a game from the library
  {"cmd": "launch", "cart": "x.cmx"}   start a dev cart from --carts (a .cmx, or a
                                       directory with a cart's tree in it)
                                       -> {pid, unit}, once bwrap has started;
                                       {pid: null, ended: reason} for a launch
                                       cancelled while it waited for its pads
                                       (see Pads before the game). With
                                       async_prepare: true, an uncached dev
                                       archive returns {preparing: true,
                                       pid: null, prepare_within_s: 120} at once;
                                       later state/rejected events give its result.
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
  {"cmd": "force_quit"}                SIGKILL the game
  {"cmd": "restart"}                   quit the game as quit does, then launch it
                                       again (same game or dev cart, arguments
                                       and pads); the state goes to launching at
                                       once and stays there until the new game's
                                       first frame, never idle in between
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
  {"cmd": "status"}                    -> state, cart, game, pid, pause_mode,
                                       slots, later_slots, profile (the active
                                       one's id), drawn ([w, h] of the game's
                                       buffers, or null). "makes_pads": true
                                       says this client is couchmix-input,
                                       which makes a game's pads and says
                                       pads_ready
  {"cmd": "reset_failures", "cart": "x.cmx"} or {"game": id}
  {"cmd": "mark", "name": "...", ...}  write a marker into the event log
  {"cmd": "set_pause_mode", "mode": "sigstop|coop"}  for the bench

Library commands (milestone 003; see library/store.py):
  {"cmd": "add", "url": ...}           -> {id, duplicate}; starts the download
  {"cmd": "library"}                   every game: id, name, state, size,
                                       has_save, last_played, playtime_s,
                                       play_count (the active profile's), the
                                       active profile's last played first
  {"cmd": "game", "id": ...}           the full record, for the game page; the
                                       save and history at the top are the
                                       active profile's, played has everyone's
  {"cmd": "download", "id": ...}       download, retry or resume
  {"cmd": "cancel_download", "id": ...}   stops it; what it got is kept, to resume
  {"cmd": "discard_download", "id": ...}  deletes what a stopped download kept
                                       -> {freed}; refused while it downloads
  {"cmd": "uninstall", "id": ...}      removes the cart; keeps the record, saves
  {"cmd": "remove", "id": ...}         removes the record too; keeps the saves
                                       (save_kept: any profile has one)
  {"cmd": "clear_save", "id": ...}     moves the active profile's save aside,
                                       never deletes it
  {"cmd": "set_network", "id": ..., "allow": bool, "expected_policy_hash": ...}
                                       saves the answer for these exact endpoints;
                                       replies after durable storage, and after
                                       disconnecting an active game for a denial
  {"cmd": "storage"}                   free space, reserve, carts and saves
  {"cmd": "sync"}                      replies once every library write and
                                       every event logged before it are on
                                       disk (tests, tools)
  {"cmd": "sync_log"}                  replies once every event logged before
                                       it is in events.jsonl (tests, tools)

Profile commands (milestone 017; see library/store.py). Errors are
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
(see store.Writer). Network permission replies wait for a durable receipt;
ordinary record replies come from memory and the files follow.

Events (supervisor -> every client):
  {"event": "state", "state": "idle|launching|running|paused", "cart": ..., "game": ...}
  {"event": "terminated", "cart": ..., "game": ..., "reason": ..., "detail": ...,
      "restart": bool}                 restart: it's being launched again
  {"event": "rejected", "cart": ..., "game": ..., "reason": ..., "detail": ...}
  {"event": "loaded", "cart": ..., "game": ...}   the runner has loaded the cart
      (its I line); its window maps with its first frame, which can be
      moments or seconds later (a Godot cart)
  {"event": "pad_lost", "key": ..., "slot": ..., "why": ...}
  {"event": "download", "id", "state", "got", "total", "rate", "error"}
      state: connecting, downloading, verifying, installed, failed,
      cancelled or interrupted; error: {kind, retryable, detail}; ~4/s at most
  {"event": "library_changed", "id": ...}
      id null: every game may be different (another active profile)
  {"event": "profiles", "profiles": [...], "active": ...}
      after add_profile, edit_profile, set_profile and delete_profile
  {"event": "carts_changed"}           the dev carts may be different: "list" again
  {"event": "saved", "game": ..., "cart": ..., "frame": null}   a change in the
      game's save directory has settled

"cart" in game events is the dev cart's file name, or the game's id.
terminated's reason is "cancelled" for a launch cancelled by quit.

Playtime (milestone 016): a library game's record keeps playtime_s, its
time in front all told, for each profile (milestone 017): while the state
is running for it, from its first frame or a resume to a pause, its end or
a restart. Not while it launches, nor paused or suspended; dev carts get
none. It's added to the record at each of those, and while the game runs
each time the total passes a whole minute (--playtime-step), so a
supervisor that dies loses less than a minute: the record's whole minutes
are right.

Profiles (milestone 017): a game is launched for the active profile and
stays that profile's (Game.profile) until it ends, restart included: its
save, playtime, last played and play count are that profile's.
A game's saves are a directory, <saves>/<profile>/<id>/ (a dev cart's
dev-<name>/), bound into its jail as /save, so they live outside the
library. Games are offline unless their current manifest has a matching
committed network grant (or an explicit per-run grant for a dev cart).
Approved games retain the private network namespace, with managed DNS,
default-deny endpoint rules and a separate pasta transport. They use normal
sockets; see docs/NETWORK.md for the IPv4 policy and its limitations.

Durable saves (milestone 021): games don't fsync their saves (SDL leaves
it to the game; Defold's sys.save renames a file it never synced), and the
old runner did it for them on a thread of its own. Each save the save
watcher sees settle is synced, file by file and then its directories, by
a thread beside it (sync_loop; save_synced in events.jsonl), so the game
never waits for the card, and the watcher (the save and cache caps) never
waits for a sync; what a game saves as it quits is synced before
terminated goes out, or --save-sync-wait seconds after it exits if the
card is slower (save_sync_late), and the sync goes on. A game that has
exited is left alone while it waits (game.exited): no watchdog, no
quit timer, no kill, so its own Quit isn't a hang and a Close game it
obeyed isn't a quit_timeout.

Pads before the game (milestone 021): a game's pads are couchmix-input's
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
nothing started. A restart's second launch doesn't wait: the clones stay
from the first.

Quit without SIGTERM (milestone 021): a quit, a restart and a cancel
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

TasksMax (milestone 011): each game's scope has --tasks-max, and the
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
the player owns recovery via Home -> Close game / Force quit. On Home in
--pause coop mode, the shim is asked to pause cooperatively (fading audio and
replying S); if S has not arrived within --coop-pause-fallback seconds (a
shader compile, blocking load, or main-thread hang), the watchdog escalates
the pause to SIGSTOP, mutes pad rumble, and logs pause_fallback so Home stays
trustworthy while responsive games keep smooth audio fade. During launch (and
during a quit, restart, cancel, or tasks_max), a game that loads without
presenting may send
"A <load> <us> <done> <total>" about four times a second instead of
frames, and a line counts only when its bytes have moved on from the last
(more of the same load, or a new load with some in). The
progress goes to events.jsonl as "loading" (load, done, total, runner_us),
at most once a second, and the end of a load whose start was logged. A
quit (or restart, cancel, tasks_max) waits for a load as the runner does:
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
SIGSTOP pause doesn't count. A launch whose loads move (the runner reports
wc_init's too) may go past --launch-deadline up to --load-deadline from its
start. The run's log is cut (--run-log-max) during loads as during frames.

Display loss: when --drm has non-Writeback card*-*/status files and none read
"connected" (a TV turned off, an HDMI input switch, or an AVR ALLM resync),
launch timeouts are held off, with a full deadline's grace once a connector
comes back; a running game with no display for --display-loss-pause seconds is
paused (display_loss_pause in events.jsonl), escalating via
--coop-pause-fallback if blocked waiting on a Wayland output.

Repeated failures: --max-failures abnormal exits in a row (a crash, trap,
hang, OOM kill, tasks_max, save_too_large, cache_too_large, launch timeout
or force quit;
not the runner's refusals, which make a game unplayable, nor jail_failed,
bwrap unable to build the jail, which is the console's trouble and not the
game's) and the game or dev cart is
refused until reset_failures, the launcher's Play anyway. A launch that
works clears the count: one that has run --launched-after seconds past its
first frame, or that quit or exited cleanly after one; a cancel leaves it
as it was, and isn't pending any more. The count is on
disk (milestone 011), through the store's writer: a game's in its record,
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

Logs stay bounded on the console's card (milestone 007):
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
import copy
import errno
import inspect
import ipaddress
import json
import math
import os
import re
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import curation, dev_install, gog, itch, moonlight, retroachievements, store, streaming, validate  # noqa: E402
from runner import jail as cartjail, manifest as cartmanifest  # noqa: E402
from runner import network_policy  # noqa: E402
from runner.saves import SaveWatch, cache_over  # noqa: E402
from runner.diagnostics import ThreadSampler, launcher_identity, process_stat  # noqa: E402
from runner.diagnostics import threads_of as threads_of  # noqa: E402

LIBRARY_COMMANDS = ("add", "library", "game", "download", "cancel_download", "discard_download",
                    "uninstall", "remove",
                    "clear_save", "set_network", "storage", "profiles", "add_profile", "edit_profile",
                    "set_profile", "delete_profile",
                    "itch_status", "itch_auth_start", "itch_auth_cancel", "itch_sign_out",
                    "itch_picks", "itch_library", "itch_game_info", "itch_check_ownership",
                    "itch_add", "itch_check_updates", "update_game",
                    "catalog_list", "catalog_game_info", "catalog_add",
                    "lan_drop_start", "lan_drop_stop", "lan_drop_status",
                    "portmaster_install_data",
                    "ra_status", "ra_login", "ra_sign_out", "ra_game_progress",
                    "gog_status", "gog_auth_start", "gog_auth_cancel", "gog_sign_out",
                    "gog_library", "gog_add",
                    "streaming_status", "chiaki_discover", "chiaki_pair", "chiaki_unpair",
                    "chiaki_pin", "chiaki_wake",
                    "cloud_auth_start", "cloud_auth_cancel", "cloud_sign_out",
                    "cloud_catalog", "cloud_pin",
                    "moonlight_hosts", "moonlight_discover", "moonlight_pair_start",
                    "moonlight_pair_cancel", "moonlight_unpair", "moonlight_apps",
                    "moonlight_pin_app", "moonlight_unpin_app", "moonlight_quit_remote",
                    "moonlight_settings_get", "moonlight_settings_set")

# Library commands that perform network or disk-sync I/O off self.lock and answer asynchronously via reply().
ASYNC_LIBRARY_COMMANDS = ("add", "download", "itch_auth_start", "itch_picks", "itch_library",
                          "itch_game_info", "itch_check_ownership", "itch_add",
                          "itch_check_updates", "update_game",
                          "catalog_list", "catalog_game_info", "catalog_add",
                          "portmaster_install_data",
                          "ra_login", "ra_sign_out", "ra_game_progress",
                          "gog_auth_start", "gog_sign_out", "gog_library", "gog_add",
                          "chiaki_discover", "chiaki_pair", "chiaki_unpair", "chiaki_pin", "chiaki_wake",
                          "cloud_auth_start", "cloud_sign_out", "cloud_catalog", "cloud_pin",
                          "moonlight_hosts", "moonlight_discover", "moonlight_pair_start",
                          "moonlight_apps", "moonlight_pin_app", "moonlight_quit_remote")

RAISE_RETRY_S = 0.1  # a raise that failed is tried once more after this
DEV_PREPARE_SECONDS = 120.0  # unpacking a new dev cart, before the game's launch clock
SCOPE_QUERY_SECONDS = 1.0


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
# validator gives them; any other is "malformed", as the bench knows it.
DEV_REASONS = ("format_unsupported", "runtime_unsupported", "bad_elf", "static_binary", "no_present",
               "save_too_large")

# Lines in a run's log that say why a game never started: the dynamic
# loader's, and bwrap's own (the jail couldn't be built).
MISSING_LIBRARY = re.compile(r"error while loading shared libraries: ([^:\n]+)")
JAIL_FAILED = re.compile(r"^bwrap: (.*)$", re.M)
DRM_CONNECTOR = re.compile(r"^card\d+-(.+)$")

_INTERNAL_RUNTIME_SOURCE_KIND = {
    "couchmix-moonlight": "moonlight",
    "couchmix-portmaster": "portmaster",
    "couchmix-chiaki": "chiaki",
    "couchmix-cloud": "cloud",
}
RA_ELIGIBLE_ADAPTERS = frozenset((
    "libretro-gb", "libretro-gbc", "libretro-gba",
    "libretro-nes", "libretro-snes", "libretro-genesis",
    "libretro-ps1", "libretro-n64", "libretro-dreamcast",
    "libretro-arcade",
))
RA_RAM_MAX_BYTES = 16 * 1024 * 1024


def internal_runtime_allowed(man, rec=None):
    """Return True iff man.runtime is permitted for library record rec.
    Console-only internal runtimes (Moonlight, PortMaster, Chiaki, Cloud) require
    a matching console-owned source.kind and are never allowed for dev carts or
    untrusted URL/LAN Drop cartridges."""
    rt = getattr(man, "runtime", None)
    internal = getattr(cartmanifest, "INTERNAL_RUNTIMES", frozenset(_INTERNAL_RUNTIME_SOURCE_KIND))
    if rt not in internal:
        return True
    if not isinstance(rec, dict):
        return False
    src = rec.get("source")
    if not isinstance(src, dict):
        return False
    expected = _INTERNAL_RUNTIME_SOURCE_KIND.get(rt)
    return expected is not None and src.get("kind") == expected


def stream_network_allowed(man, rec=None):
    """Return True ONLY for console-owned streaming runtimes (couchmix-chiaki,
    couchmix-cloud) with a declared streaming network_mode AND verified library
    record provenance (source.kind == 'chiaki' or 'cloud'). Never True for dev
    carts (rec is None), untrusted couchmix-1 carts, or non-streaming sources."""
    if not (
        bool(getattr(man, "is_builtin_runtime", False))
        and getattr(man, "runtime", None) in cartjail.STREAMING_RUNTIMES
        and getattr(man, "network_mode", "offline") in cartjail.STREAMING_NET_MODES
    ):
        return False
    return internal_runtime_allowed(man, rec)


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


MEMORY_MAX_MIN = 512 << 20
MEMORY_MAX_CEILING = 3584 << 20  # 3.5 GiB: the couchmix-1 game ceiling on 8 GB+ consoles
MEMORY_RESERVE = 768 << 20       # OS, labwc, launcher, PipeWire and GPU driver headroom
VRAM_BUDGET_CEILING = 1536 << 20  # 1.5 GiB: advertised Vulkan heap budget ceiling


def parse_bytes(s):
    s = str(s).strip().upper()
    mult = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    if s and s[-1] in mult:
        return int(float(s[:-1]) * mult[s[-1]])
    return int(s)


def memtotal_bytes(meminfo="/proc/meminfo"):
    """Total system RAM in bytes from /proc/meminfo, or None when unreadable."""
    try:
        with open(meminfo) as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def resolve_memory_max(spec, meminfo="/proc/meminfo"):
    """Each game scope's MemoryMax in bytes: explicit --memory-max, or 'auto'
    scaled from MemTotal (reserving 768 MiB, clamped to [512 MiB, 3.5 GiB])."""
    if str(spec).strip().lower() != "auto":
        return parse_bytes(spec)
    total = memtotal_bytes(meminfo)
    if total is None:
        return MEMORY_MAX_CEILING
    usable = ((total - MEMORY_RESERVE) // (1 << 20)) << 20
    return max(MEMORY_MAX_MIN, min(MEMORY_MAX_CEILING, usable))


def resolve_vram_budget(spec, mem_max):
    """Advertised Vulkan heap budget in bytes (COUCHMIX_VRAM_BUDGET): 'auto'
    clamps heaps to min(MemoryMax // 2, 1.5 GiB); '0' or <= 0 disables clamping."""
    if isinstance(spec, (int, float)):
        val = int(spec)
        return val if val > 0 else 0
    s = str(spec).strip()
    if s.lower() == "auto":
        return max(0, min(int(mem_max) // 2, VRAM_BUDGET_CEILING))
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


def profile_id(s):
    """--profile: a directory under saves/, so an id like any profile's."""
    if not store.valid_profile_id(s):
        raise argparse.ArgumentTypeError(f"not a profile id: {s!r}")
    return s


def heartbeat_deadline(s):
    seconds = float(s)
    if not math.isfinite(seconds) or seconds < 2e-9 or seconds * 1e9 >= 1 << 64:
        raise argparse.ArgumentTypeError("heartbeat deadline must fit two or more uint64 nanoseconds")
    return seconds


def later(seconds, fn, *args):
    """fn(*args) after a while, on a thread that doesn't hold up the exit.
    threading.Timer's own is joined at exit: stopped within 3 s of a Quit,
    the supervisor waited out the quit grace, and so did every restart and
    shutdown with a game running (milestone 011)."""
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

    Written by a thread of its own (milestone 021): on the Pi, under a big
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
        safe = moonlight.redact(fields)
        rec = {"t": time.monotonic(), **safe, "kind": kind}
        self.write_line(json.dumps(rec) + "\n")
        return rec


# ─── Game process ─────────────────────────────────────────────────────────

class _CompatMoonlightManifest:
    """Fallback Manifest wrapper for couchmix-moonlight when runner.manifest does
    not yet declare allow_internal_runtime (pre-merge compatibility)."""

    def __init__(self, obj):
        if obj.get("couchmix") != cartmanifest.FORMAT:
            raise cartmanifest.Refused("format_unsupported", "unsupported cart format")
        if obj.get("runtime") != "couchmix-moonlight" or obj.get("adapter") != "moonlight":
            raise cartmanifest.Refused("runtime_unsupported", "invalid moonlight manifest")
        payload = obj.get("payload")
        if payload != "payload/stream.json":
            raise cartmanifest.Refused("bad_exec", "moonlight payload must be payload/stream.json")
        self.raw = obj
        self.name = obj.get("name") if isinstance(obj.get("name"), str) else None
        self.runtime = "couchmix-moonlight"
        self.adapter = "moonlight"
        self.payload = payload
        self.is_builtin_runtime = True
        self.exec = [payload]
        self.env = {}
        self.endpoints = []
        self.network_policy_hash = network_policy.policy_hash([])
        self.save_max = 0
        self.players = 4
        self.native_scale = bool(obj.get("native_scale", False))
        self.keymap = None

    def host_exec(self, runtimes_dir=cartmanifest.RUNTIMES_DIR):
        return [os.path.join(runtimes_dir, "couchmix-moonlight"), "/app/" + self.payload]


class Game:
    """One launch, from the moment it's asked for. Its process comes with
    start(): until then (a launch waiting for its pads) proc is None, and
    nothing but a kill's reason is sent its way."""

    def __init__(self, cart, log_path, frames_path, game_id=None, save_path=None, spec=None,
                 frames_max=16 << 20, profile=None, man=None, tree=None, stem=None, cache_path=None):
        self.cart = cart            # dev cart file name, or the library id
        self.game_id = game_id      # library id, or None for a dev cart
        self.profile = profile      # the profile it was launched for: its save, playtime and plays
        self.spec = spec or {}      # launch()'s arguments, to launch it again
        self.restart = False        # launch it again once it has exited
        self.save_path = save_path
        self.cache_path = cache_path  # its shader cache, the jail's /var/cache/mesa
        self.man, self.tree = man, tree  # its manifest and its tree, for the jail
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
        self.prepare_conn = None  # a legacy launch's deferred reply, until handed to the pad wait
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
        # The last sign of life from between frames (F, H, S, R or P), from
        # which --load-deadline counts; when a SIGSTOP pause began; when the
        # game was sent SIGTERM.
        self.frame_beat = None
        self.stopped_at = None
        self.term_at = None
        self.closed = False  # asked to close its window for a quit (close_window), not SIGTERMed
        self.paused = False
        self.paused_at = None
        self.sigstop_fallback = False
        self.suspended = False  # this coop pause's S has come: the game has stopped (read_heartbeat)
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
        # The jail (milestone 021): bwrap is proc; the game itself is
        # game_pid, found from bwrap's info fd, and jail_pid is the jail's
        # first process (bwrap's reaper), whose death takes all of it.
        self.jail = None
        self.network = None
        self.network_endpoints = []
        self.network_mode = None
        self.lan_stream_profile = None
        self.lan_stream_host = None
        self.lan_stream_https_port = moonlight.DEFAULT_HTTPS_PORT
        self.lan_stream_http_port = moonlight.DEFAULT_HTTP_PORT
        self.moonlight_launch_path = None
        self.moonlight_creds_dir = None
        self.moonlight_creds_temp = False
        self.moonlight_host = None
        self.moonlight_live_app = None
        self.chiaki_creds_dir = None
        self.chiaki_creds_temp = False
        self.cloud_profile_dir = None
        self.ra_ram_dir = None
        self.ra_ram_temp = False
        self.ra_thread = None
        self.native_scale = None
        self.stream_disconnect_reason = None
        self.network_lock = threading.Lock()
        self.network_cancel = threading.Event()
        self.network_starting = False
        self.ctl_w = None  # the control pipe's write end: S, R, Q to the shim
        self.pid_start_ticks = None
        self.game_pid = None
        self.game_start_ticks = None
        self.jail_start_ticks = None
        self.save_dir = None
        self.stream_only = False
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
        self.vram_budget = resolve_vram_budget(getattr(args, "vram_budget", "auto"), self.mem_max)
        if self.thread_sampler.identity.get("gpu_render_error"):
            self.events.write("gpu_render_error", detail=self.thread_sampler.identity["gpu_render_error"])
        self.max_cart = parse_bytes(args.max_cart_bytes) if args.max_cart_bytes else validate.CAPS["cart_bytes"]
        max_entry = parse_bytes(args.max_entry_bytes) if args.max_entry_bytes else validate.CAPS["entry_bytes"]
        # One set of caps for every check of a cart: the download's, a cart
        # adopted after a crash, a dev cart.
        self.caps = {**validate.CAPS, "cart_bytes": self.max_cart, "entry_bytes": max_entry}
        args.download_reserve = (parse_bytes(args.download_reserve)
                                 if isinstance(args.download_reserve, str) else args.download_reserve)
        if args.dev_trees is None:
            args.dev_trees = os.path.join(os.path.dirname(os.path.abspath(args.carts)), "dev-trees")
        self.library = store.Library(self)
        self.last_stream_disconnect = None
        self.dev_checks = {}  # dev cart path -> (source stat identity, validation, unpacked tree)
        self.dev_prepares = {}  # dev cart name -> active background prepare_dev_cart state
        dev_install.set_retirement(args.dev_trees, self.retire_dev_install,
                                   lambda **fields: self.events.write("dev_install_retirement", **fields))
        # Wakes the serve loop when a client has output waiting.
        self.stopping = False
        self.wake_r, self.wake_w = os.pipe()
        os.set_blocking(self.wake_r, False)
        os.set_blocking(self.wake_w, False)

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
        if not self._valid_dev_cart_name(cart):
            return None
        path = os.path.join(self.args.carts, cart)
        if os.path.islink(path):
            return None
        return path

    @staticmethod
    def _read_manifest_nofollow(tree, *, allow_internal_runtime=False):
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        tfd = os.open(tree, flags | getattr(os, "O_DIRECTORY", 0))
        try:
            mfd = os.open("manifest.json", flags, dir_fd=tfd)
        finally:
            os.close(tfd)
        try:
            st = os.fstat(mfd)
            if not stat.S_ISREG(st.st_mode):
                raise cartmanifest.Refused("bad_tree", "manifest.json isn't a regular file")
            raw = os.pread(mfd, cartmanifest.MANIFEST_MAX + 1, 0)
        finally:
            os.close(mfd)
        obj = cartmanifest.loads(raw)
        rt = obj.get("runtime")
        internal_rts = getattr(cartmanifest, "INTERNAL_RUNTIMES", frozenset(("couchmix-moonlight",)))
        if isinstance(rt, str) and (rt in internal_rts or rt == "couchmix-moonlight") and not allow_internal_runtime:
            raise cartmanifest.Refused(
                "runtime_unsupported",
                f"{rt} is a console-only streaming runtime and cannot be used by cartridges",
            )
        sig = inspect.signature(cartmanifest.Manifest.__init__)
        if "allow_internal_runtime" in sig.parameters:
            return cartmanifest.Manifest(obj, allow_internal_runtime=allow_internal_runtime)
        if allow_internal_runtime and rt == "couchmix-moonlight":
            return _CompatMoonlightManifest(obj)
        return cartmanifest.Manifest(obj)

    @staticmethod
    def _read_stream_payload_nofollow(tree):
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        dir_flags = flags | getattr(os, "O_DIRECTORY", 0)
        tfd = os.open(tree, dir_flags)
        try:
            pfd = os.open("payload", dir_flags, dir_fd=tfd)
        finally:
            os.close(tfd)
        try:
            sfd = os.open("stream.json", flags, dir_fd=pfd)
        finally:
            os.close(pfd)
        try:
            st = os.fstat(sfd)
            if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > 16 * 1024:
                raise cartmanifest.Refused("bad_exec", "stream.json is missing or invalid")
            raw = os.pread(sfd, 16 * 1024 + 1, 0)
        finally:
            os.close(sfd)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise cartmanifest.Refused("bad_exec", "stream.json isn't valid JSON") from None
        if not isinstance(data, dict):
            raise cartmanifest.Refused("bad_exec", "stream.json must be a JSON object")
        return data

    @staticmethod
    def _check_dev_tree_libs(tree, exe):
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        dir_flags = flags | getattr(os, "O_DIRECTORY", 0)
        tfd = os.open(tree, dir_flags)
        try:
            try:
                lst = os.stat("lib", dir_fd=tfd, follow_symlinks=False)
            except FileNotFoundError:
                return
            if stat.S_ISLNK(lst.st_mode):
                raise cartmanifest.Refused("bad_tree", "lib is a symlink")
            if not stat.S_ISDIR(lst.st_mode):
                return
            lib_fd = os.open("lib", dir_flags, dir_fd=tfd)
        finally:
            os.close(tfd)

        def walk_dir(dfd, prefix):
            try:
                names = sorted(os.listdir(dfd))
                for name in names:
                    rel = f"{prefix}/{name}"
                    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode):
                        raise cartmanifest.Refused("bad_tree", f"the library {rel} is a symlink")
                    if stat.S_ISDIR(st.st_mode):
                        sub_fd = os.open(name, dir_flags, dir_fd=dfd)
                        walk_dir(sub_fd, rel)
                    elif stat.S_ISREG(st.st_mode) and rel != exe and cartmanifest.is_bundled_lib(rel):
                        lfd = os.open(name, flags, dir_fd=dfd)
                        try:
                            fst = os.fstat(lfd)
                            if not stat.S_ISREG(fst.st_mode):
                                raise cartmanifest.Refused("bad_tree", f"the library {rel} isn't a regular file")
                            cartmanifest.check_shared_lib(
                                lambda off, n, _fd=lfd: os.pread(_fd, n, off),
                                fst.st_size,
                                f"the library {rel}",
                            )
                        finally:
                            os.close(lfd)
            finally:
                os.close(dfd)

        walk_dir(lib_fd, "lib")

    @staticmethod
    def _rmtree_nofollow(path):
        dir_flags = (os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0))

        def clear_dir(dfd):
            try:
                for name in os.listdir(dfd):
                    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode):
                        sub_fd = os.open(name, dir_flags, dir_fd=dfd)
                        clear_dir(sub_fd)
                        os.rmdir(name, dir_fd=dfd)
                    else:
                        os.unlink(name, dir_fd=dfd)
            finally:
                os.close(dfd)

        top_fd = os.open(path, dir_flags)
        clear_dir(top_fd)
        os.rmdir(path)

    def delete_dev_cart(self, cart):
        path = self.dev_cart_path(cart)
        if not path:
            return {"ok": False, "error": "bad_cart", "detail": f"invalid dev cart: {cart!r}"}
        with self.lock:
            if self.game and self.game.cart == cart:
                return {"ok": False, "error": "game_running", "detail": "close the game first"}
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                return {"ok": False, "error": f"no such cart: {cart}"}
            except OSError as e:
                return {"ok": False, "error": "disk_error", "detail": str(e)}
            if stat.S_ISLNK(st.st_mode):
                return {"ok": False, "error": "bad_cart", "detail": f"refusing symlinked dev cart: {cart!r}"}
            try:
                if stat.S_ISDIR(st.st_mode):
                    self._rmtree_nofollow(path)
                else:
                    os.unlink(path)
            except OSError as e:
                return {"ok": False, "error": "disk_error", "detail": str(e)}
            self.dev_checks.pop(path, None)
            self.dev_builds.pop(cart, None)
            if self.failures.pop(cart, None) is not None:
                self.save_failures(cart)
            self.broadcast({"event": "carts_changed"})
            return {"ok": True}

    def check_dev_cart(self, cart, path=None):
        """A dev cart: a .cmx in --carts, installed below --dev-trees
        with durable content identity; or a tree there (a
        directory with its manifest.json), used as it is.
        Returns (info, tree, None) or (info, None, (reason, detail))."""
        info = {"bytes": None}
        if not self._valid_dev_cart_name(cart):
            return info, None, ("bad_tree", f"{cart!r}: invalid dev cart name")
        if path is None:
            path = os.path.join(self.args.carts, cart)
        if os.path.islink(path):
            return info, None, ("bad_tree", f"{cart}: symlinked dev carts are refused")
        if os.path.isdir(path):
            try:
                man = self._read_manifest_nofollow(path)
                cartjail.check_program(path, man)
                if not getattr(man, "is_builtin_runtime", False):
                    self._check_dev_tree_libs(path, man.exec[0])
            except cartmanifest.Refused as e:
                return info, None, (e.reason, e.detail)
            except OSError as e:
                return info, None, ("manifest_damaged", f"{cart}: {e.strerror}")
            return info, path, None
        key = self.dev_cart_key(path)
        cached = self.dev_checks.get(path)
        if cached and cached[0] == key:
            res, tree = cached[1], cached[2]
        else:
            raise RuntimeError("uncached dev cart must be prepared off the supervisor loop")
        info = {"bytes": res["size"], "validation": {"reason": res["reason"], "took_s": res["took_s"]}}
        if not res["ok"]:
            # The reasons the milestone 001/002 bench knows, kept.
            reason = {"too_large": "cart_too_large", "file_too_large": "cart_too_large"}.get(
                res["reason"], res["reason"] if res["reason"] in DEV_REASONS else "malformed")
            return info, None, (reason, res["detail"])
        return info, tree, None

    @staticmethod
    def dev_cart_key(path):
        return dev_install.source_key(path)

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
        dev_install.retire_pending(self.args.dev_trees, recover=True, recovery_paths=recovery_paths)

    def new_game(self, key, gid, profile, label, save_dir, cache_dir, spec, man=None, tree=None):
        self.display_lost_since = None
        self.display_resumed_at = None
        self.launch_seq += 1
        os.makedirs(self.run_dir, exist_ok=True)
        stem = f"{self.launch_seq:06d}-{label}"
        return Game(key, os.path.join(self.run_dir, stem + ".log"),
                    os.path.join(self.run_dir, stem + ".frames"), game_id=gid, save_path=save_dir,
                    cache_path=cache_dir, spec=spec, frames_max=self.frames_max,
                    profile=profile, man=man, tree=tree, stem=stem)

    def reply_preparation(self, game, result):
        conn, game.prepare_conn = game.prepare_conn, None
        if conn is not None:
            self.reply(conn, {**result, "reply_to": "launch"})

    @staticmethod
    def _dev_refusal_reason(reason):
        return {"too_large": "cart_too_large", "file_too_large": "cart_too_large"}.get(
            reason, reason if reason in DEV_REASONS else "malformed")

    @staticmethod
    def _valid_sha256(value):
        return (isinstance(value, str) and len(value) == 64
                and all(c in "0123456789abcdef" for c in value))

    def prepare_dev_cart(self, cart, conn, staged=None, expected_sha256=None, expected_size=None):
        """Prepare (and optionally promote from a staged upload) a dev cart
        without launching it or interrupting a running game."""
        if not self._valid_dev_cart_name(cart):
            return {"ok": False, "error": "bad_cart", "detail": f"invalid dev cart: {cart!r}"}
        target_path = os.path.join(self.args.carts, cart)
        if os.path.islink(target_path):
            return {"ok": False, "error": "bad_cart", "detail": f"{cart}: symlinked dev carts are refused"}
        staged_path = None
        if staged is not None:
            if (not self._valid_dev_cart_name(staged)
                    or not staged.startswith(dev_install.STAGED_PREFIX)
                    or not staged.endswith(dev_install.STAGED_SUFFIX)):
                return {"ok": False, "error": "bad_staged", "detail": f"invalid staged cart: {staged!r}"}
            if not cart.endswith(".cmx") or os.path.isdir(target_path):
                return {"ok": False, "error": "bad_cart",
                        "detail": f"staged preparation requires a .cmx target cart: {cart!r}"}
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
        if expected_sha256 is not None and not self._valid_sha256(expected_sha256):
            return {"ok": False, "error": "bad_sha256", "detail": "expected_sha256 must be 64 lowercase hex chars"}
        if expected_size is not None and (type(expected_size) is not int or expected_size < 0):
            return {"ok": False, "error": "bad_size", "detail": "expected_size must be a non-negative integer"}
        with self.lock:
            if self.library.closing:
                return {"ok": False, "error": "closing", "detail": "the supervisor is shutting down"}
            if cart in self.dev_prepares:
                return {"ok": False, "error": "busy", "detail": f"{cart} is already being prepared"}
            prep = {"cart": cart, "conn": conn, "cancel": threading.Event()}
            self.dev_prepares[cart] = prep
            threading.Thread(
                target=self._run_prepare_dev_cart,
                args=(prep, target_path, staged_path, expected_sha256, expected_size),
                daemon=True,
            ).start()
            return None

    def _run_prepare_dev_cart(self, prep, target_path, staged_path, expected_sha256, expected_size):
        cart, conn, cancel = prep["cart"], prep["conn"], prep["cancel"]
        started = time.monotonic()
        deadline = started + DEV_PREPARE_SECONDS
        borrower = dev_install.Borrower(self.args.dev_trees)
        promoted = False
        final_key = None
        last_report = {}

        def progress(*_):
            if cancel.is_set() or self.library.closing:
                raise PreparationStopped()
            if time.monotonic() > deadline:
                raise TimeoutError(f"preparing the dev cart exceeded {DEV_PREPARE_SECONDS:g}s")

        def finish(result):
            with self.lock:
                if self.dev_prepares.get(cart) is prep:
                    del self.dev_prepares[cart]
                if conn is not None and not cancel.is_set():
                    self.reply(conn, {**result, "reply_to": "prepare_dev_cart"})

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
            if staged_path is None:
                if not os.path.exists(target_path):
                    if expected_sha256 is not None:
                        finish({"ok": True, "ready": False, "need_upload": True})
                    else:
                        finish({"ok": False, "error": "no_such_cart", "detail": f"no such cart: {cart}"})
                    return
                if os.path.islink(target_path):
                    finish({"ok": False, "error": "bad_cart",
                            "detail": f"{cart}: symlinked dev carts are refused"})
                    return
                if os.path.isdir(target_path):
                    if expected_sha256 is not None:
                        finish({"ok": True, "ready": False, "need_upload": True})
                        return
                    _, _, problem = self.check_dev_cart(cart, target_path)
                    if problem:
                        finish({"ok": False, "reason": problem[0], "detail": problem[1]})
                    else:
                        finish({"ok": True, "ready": True, "reused": True,
                                "took_s": round(time.monotonic() - started, 4)})
                    return
                source_key = self.dev_cart_key(target_path)
                if expected_sha256 is not None:
                    if expected_size is not None and source_key[2] != expected_size:
                        finish({"ok": True, "ready": False, "need_upload": True})
                        return
                    rec = dev_install.locator_record(self.args.dev_trees, target_path)
                    if rec is not None and rec["source"] == list(source_key):
                        if rec["sha256"] != expected_sha256:
                            finish({"ok": True, "ready": False, "need_upload": True})
                            return
                    else:
                        actual = validate.sha256_file(target_path, progress=progress)
                        progress()
                        if actual != expected_sha256:
                            finish({"ok": True, "ready": False, "need_upload": True})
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
                    self.args.dev_trees, target_path, source_key, self.caps,
                    self.args.download_reserve, progress, publish, report,
                    borrower=borrower, can_replace=self._can_replace_dev_install,
                    expected_sha256=expected_sha256)
            else:
                staged_key = self.dev_cart_key(staged_path)

                def publish(operation):
                    with self.lock:
                        if cancel.is_set() or self.library.closing:
                            raise PreparationStopped()
                        progress()
                        if promoted:
                            if self.dev_cart_key(target_path) != final_key:
                                raise OSError("the cart changed while it was being prepared; push it again")
                        elif self.dev_cart_key(staged_path) != staged_key:
                            raise OSError("the staged cart changed while it was being prepared; push it again")
                        operation()

                def promote():
                    nonlocal promoted, final_key
                    if os.path.islink(target_path) or os.path.isdir(target_path):
                        raise OSError(f"{cart}: target path is not a regular file")
                    os.replace(staged_path, target_path)
                    promoted = True
                    final_key = self.dev_cart_key(target_path)
                    return final_key

                res, tree = dev_install.prepare(
                    self.args.dev_trees, staged_path, staged_key, self.caps,
                    self.args.download_reserve, progress, publish, report,
                    borrower=borrower, target_path=target_path, promote=promote,
                    rollback=self._rollback_dev_promote,
                    can_replace=self._can_replace_dev_install,
                    expected_sha256=expected_sha256)

            progress()
            if not res["ok"]:
                reason = self._dev_refusal_reason(res["reason"])
                finish({"ok": False, "reason": reason, "detail": res["detail"]})
                return
            files = dev_install.cache_files(tree) if tree else {}
            if files and not dev_install.cache_valid(files):
                raise OSError("installed content changed during preparation; reinstall the developer cart")
            digest = last_report.get("sha256") or os.path.basename(os.path.dirname(tree))
            reused = bool(last_report.get("reused"))
            with self.lock:
                if cancel.is_set() or self.library.closing:
                    return
                if self.dev_cart_key(target_path) != final_key:
                    raise OSError("the cart changed while it was being prepared; push it again")
                self.dev_checks[target_path] = (final_key, res, tree)
                self.dev_build(cart)
                if promoted:
                    self.broadcast({"event": "carts_changed"})
            finish({
                "ok": True,
                "ready": True,
                "reused": reused,
                "sha256": digest,
                "took_s": round(time.monotonic() - started, 4),
            })
        except PreparationStopped:
            with self.lock:
                if self.dev_prepares.get(cart) is prep:
                    del self.dev_prepares[cart]
        except validate.Refused as e:
            self.events.write("dev_prepare_failed", cart=cart, error=repr(e))
            finish({"ok": False, "reason": self._dev_refusal_reason(e.reason), "detail": e.detail})
        except Exception as e:
            self.events.write("dev_prepare_failed", cart=cart, error=repr(e))
            reason = "prepare_timeout" if isinstance(e, TimeoutError) else "zip_damaged"
            finish({"ok": False, "reason": reason, "detail": f"preparing it failed: {e}"})
        finally:
            if staged_path is not None and not promoted:
                try:
                    os.unlink(staged_path)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
            borrower.close()

    def prepare_dev_launch(self, game, path, source_key, relaunch):
        """Validate and unpack off the loop and lock; publish only this request.

        A cancel detaches the reservation promptly, even if the card is stuck
        in fsync. Late workers can only remove their own staging directory.
        """
        deadline = game.prepare_deadline
        borrower = dev_install.Borrower(self.args.dev_trees)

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
                self.args.dev_trees, path, source_key, self.caps,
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
                self.dev_checks[path] = (source_key, res, tree)
                # Async clients were acknowledged already. Legacy clients get
                # their one reply here, or from the existing pad-wait owner.
                r = self.launch(**game.spec, relaunch=relaunch, preparing=game, conn=game.prepare_conn)
                if r is None:
                    game.prepare_conn = None  # start_when_ready owns the reply
                else:
                    self.reply_preparation(game, r)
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
                    r = self.reject(game.cart, None, reason, f"preparing it failed: {e}")
                    self.reply_preparation(game, r)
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
        if rec["state"] == "unplayable":
            u = rec.get("unplayable") or {}
            return rec, None, ("unplayable", u.get("detail") or u.get("reason") or "this game can't run here")
        if rec["state"] == "needs_data":
            missing = rec.get("byod_missing") or []
            detail = rec.get("byod_instructions") or (
                f"Missing required game files: {', '.join(missing)}" if missing else "Required game data files are missing"
            )
            return rec, None, ("needs_data", detail)
        if rec["state"] != "installed":
            return None, None, f"not installed (state {rec['state']})"
        problem = self.library.check_installed(gid)
        if problem:
            return rec, None, problem
        return rec, {"bytes": rec["size"]}, None

    def precheck_limits(self, key, info):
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

    @staticmethod
    def _detect_link_type_sysfs():
        """Best-effort default-route interface type ('wifi' vs 'ethernet') from /proc + /sys."""
        try:
            with open("/proc/net/route", "r", encoding="ascii", errors="replace") as f:
                lines = f.read().splitlines()
            for line in lines[1:]:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == "00000000":
                    iface = parts[0]
                    if iface and iface != "lo":
                        if os.path.isdir(f"/sys/class/net/{iface}/wireless"):
                            return "wifi"
                        return "ethernet"
        except OSError:
            pass
        return None

    def _query_couchmix_system(self, timeout=0.5):
        """Query couchmix-system over its local Unix socket with a short timeout.
        Returns a status dict or None when unavailable."""
        sock_path = getattr(self.args, "system_socket", None)
        if not sock_path:
            rt = getattr(self.args, "runtime_dir", None) or default_runtime_dir()
            sock_path = os.path.join(rt, "couchmix-system.sock")
        if not sock_path or not os.path.exists(sock_path):
            return None
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(float(timeout))
            s.connect(sock_path)
            try:
                s.sendall(b'{"cmd":"status"}\n')
            except OSError:
                pass
            buf = b""
            deadline = time.monotonic() + float(timeout)
            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                s.settimeout(rem)
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and (
                        "display" in msg or "network" in msg or msg.get("reply_to") == "status"
                    ):
                        return msg
                if len(buf) > 512 * 1024:
                    break
        except OSError:
            return None
        finally:
            try:
                s.close()
            except OSError:
                pass
        return None

    def moonlight_env(self):
        """Return active TV mode, network link type, board, and HW decode status
        for adaptive Auto stream settings (querying couchmix-system safely)."""
        tv_mode = "1080p"
        link_type = None
        data = self._query_couchmix_system(timeout=0.5)
        if isinstance(data, dict):
            disp = data.get("display")
            if isinstance(disp, dict):
                outputs = disp.get("outputs")
                if isinstance(outputs, list) and outputs:
                    chosen = next(
                        (o for o in outputs if isinstance(o, dict) and o.get("enabled", True)),
                        outputs[0] if isinstance(outputs[0], dict) else None,
                    )
                    mode = chosen.get("mode") if isinstance(chosen, dict) else None
                    if isinstance(mode, dict):
                        try:
                            w = int(mode.get("width") or 0)
                            h = int(mode.get("height") or 0)
                            if w >= 3840 or h >= 2160:
                                tv_mode = "4k"
                        except (TypeError, ValueError):
                            pass
            elif isinstance(data.get("tv_mode"), str):
                if data["tv_mode"].strip().lower() in ("4k", "2160p", "3840x2160"):
                    tv_mode = "4k"

            net = data.get("network")
            if isinstance(net, dict):
                eth = net.get("ethernet")
                wifi = net.get("wifi")
                if isinstance(eth, dict) and eth.get("connected") is True:
                    link_type = "ethernet"
                elif isinstance(wifi, dict) and wifi.get("connected") is True:
                    link_type = "wifi"
            elif isinstance(data.get("link_type"), str):
                lt = data["link_type"].strip().lower()
                if lt in ("wifi", "wireless"):
                    link_type = "wifi"
                elif lt in ("ethernet", "eth", "wired"):
                    link_type = "ethernet"

        if link_type is None:
            link_type = self._detect_link_type_sysfs() or "ethernet"

        board = moonlight.detect_board()
        hw_decode = True if board in ("pi5", "rock5c") else moonlight.detect_hw_decode(board)
        return {
            "tv_mode": tv_mode,
            "link_type": link_type,
            "board": board,
            "hw_decode": hw_decode,
        }

    @staticmethod
    def _validate_extra_args(extra_args):
        if not isinstance(extra_args, (list, tuple)):
            return None, "args must be a list of strings"
        if len(extra_args) > cartmanifest.MAX_ARGS:
            return None, f"args has more than {cartmanifest.MAX_ARGS} items"
        cleaned = []
        for a in extra_args:
            if not isinstance(a, str) or "\0" in a:
                return None, f"args has an item that isn't a valid string"
            try:
                encoded = a.encode("utf-8")
            except UnicodeEncodeError:
                return None, "args contains characters that aren't valid UTF-8"
            if len(encoded) > cartmanifest.MAX_ARG_LEN:
                return None, f"args has an item over {cartmanifest.MAX_ARG_LEN} bytes"
            if a == "--script-budget-profile" or a.startswith("--script-budget-profile="):
                return None, "args may not select a developer script budget profile"
            cleaned.append(a)
        return cleaned, None

    def _resolve_moonlight_ipv4(self, address):
        try:
            return str(ipaddress.IPv4Address(address))
        except ValueError:
            pass
        try:
            infos = socket.getaddrinfo(address, None, socket.AF_INET, socket.SOCK_STREAM)
            if infos:
                return str(ipaddress.IPv4Address(infos[0][4][0]))
        except OSError:
            pass
        return None

    def _resolve_live_moonlight_app(self, host, app_id):
        """Best-effort fetch /applist over pinned mTLS to get the authoritative
        live app_name and HDR flag for the validated app_id."""
        try:
            apps = self.library.moonlight_client.app_list(host, force=True, timeout=3.0)
            match = next((a for a in apps if a.get("app_id") == int(app_id)), None)
            if match:
                return str(match.get("name") or ""), bool(match.get("is_hdr_supported"))
        except moonlight.MoonlightError:
            pass
        return None, False

    def _write_moonlight_launch_descriptor(self, host, resolved_ip, rec, effective, *, app_name=None):
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        resolved_app_name = (
            str(app_name)
            if isinstance(app_name, str) and app_name
            else str(src.get("app_name") or rec.get("name") or f"App {src['app_id']}")
        )
        desc = {
            "host": resolved_ip,
            "host_uuid": str(src["host_uuid"]),
            "https_port": int(host.get("port") or moonlight.DEFAULT_HTTPS_PORT),
            "http_port": int(host.get("http_port") or moonlight.DEFAULT_HTTP_PORT),
            "app_id": int(src["app_id"]),
            "app_name": resolved_app_name,
            "resolution": effective["resolution"],
            "width": int(effective["width"]),
            "height": int(effective["height"]),
            "fps": int(effective["fps"]),
            "bitrate_kbps": int(effective["bitrate_kbps"]),
            "codec": effective["codec"],
            "audio_config": effective["audio_config"],
            "decoder": effective["decoder"],
            "stats_overlay": bool(effective["stats_overlay"]),
            "creds_dir": "/run/couchmix/moonlight-creds",
        }
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        path = os.path.join(self.args.runtime_dir, f"couchmix-stream-{os.getpid()}-{self.launch_seq}.json")
        data = (json.dumps(desc, indent=1, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except BaseException:
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        os.chmod(path, 0o600)
        return path

    def _write_moonlight_creds_dir(self, host, resolved_ip, rec, *, app_name=None, is_hdr=False):
        """Create a per-launch 0700 directory containing ONLY Moonlight.conf (0600)
        for the single target host (never mounting hosts.json, settings.json, or
        other paired PCs into the jail)."""
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        aid = int(src["app_id"])
        resolved_app_name = (
            str(app_name)
            if isinstance(app_name, str) and app_name
            else str(src.get("app_name") or rec.get("name") or f"App {aid}")
        )
        http_port = int(host.get("http_port") or moonlight.DEFAULT_HTTP_PORT)
        conf_text = moonlight.render_moonlight_conf(
            self.library.moonlight_store,
            host,
            resolved_ip=resolved_ip,
            http_port=http_port,
            app_id=aid,
            app_name=resolved_app_name,
            is_hdr=bool(is_hdr),
        )
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        creds_dir = tempfile.mkdtemp(
            prefix=f"couchmix-stream-creds-{os.getpid()}-{self.launch_seq}-",
            dir=self.args.runtime_dir,
        )
        try:
            os.chmod(creds_dir, 0o700)
            conf_path = os.path.join(creds_dir, "Moonlight.conf")
            fd = os.open(conf_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(conf_text.encode("utf-8"))
            os.chmod(conf_path, 0o600)
        except BaseException:
            shutil.rmtree(creds_dir, ignore_errors=True)
            raise
        return creds_dir

    def _write_chiaki_creds_dir(self, host_id, preset):
        """Create a per-launch 0700 directory containing ONLY creds.json (0600)
        for the single target PlayStation host (never mounting consoles.json)."""
        creds = self.library.chiaki.build_launch_credentials(host_id, preset=preset)
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        creds_dir = tempfile.mkdtemp(
            prefix=f"couchmix-chiaki-creds-{os.getpid()}-{self.launch_seq}-",
            dir=self.args.runtime_dir,
        )
        try:
            os.chmod(creds_dir, 0o700)
            creds_path = os.path.join(creds_dir, "creds.json")
            data = (json.dumps(creds, indent=1, sort_keys=True) + "\n").encode("utf-8")
            fd = os.open(creds_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(creds_path, 0o600)
        except BaseException:
            shutil.rmtree(creds_dir, ignore_errors=True)
            raise
        return creds_dir

    def _make_ra_ram_dir(self):
        """Create a per-launch 0700 directory mounted at /run/couchmix-ra for
        RetroAchievements RAM snapshots."""
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        ra_dir = tempfile.mkdtemp(
            prefix=f"couchmix-ra-{os.getpid()}-{self.launch_seq}-",
            dir=self.args.runtime_dir,
        )
        os.chmod(ra_dir, 0o700)
        return ra_dir

    @staticmethod
    def _cleanup_moonlight_launch(game):
        path = getattr(game, "moonlight_launch_path", None)
        if path:
            game.moonlight_launch_path = None
            try:
                os.unlink(path)
            except OSError:
                pass
        creds_dir = getattr(game, "moonlight_creds_dir", None)
        if creds_dir and getattr(game, "moonlight_creds_temp", False):
            game.moonlight_creds_dir = None
            game.moonlight_creds_temp = False
            shutil.rmtree(creds_dir, ignore_errors=True)
        chiaki_dir = getattr(game, "chiaki_creds_dir", None)
        if chiaki_dir and getattr(game, "chiaki_creds_temp", False):
            game.chiaki_creds_dir = None
            game.chiaki_creds_temp = False
            shutil.rmtree(chiaki_dir, ignore_errors=True)
        ra_dir = getattr(game, "ra_ram_dir", None)
        if ra_dir and getattr(game, "ra_ram_temp", False):
            game.ra_ram_dir = None
            game.ra_ram_temp = False
            shutil.rmtree(ra_dir, ignore_errors=True)

    def _ensure_moonlight_host_online(self, gid, host, effective, cancel_event):
        """Probe paired host, attempt DHCP mDNS re-discovery, and run Wake-on-LAN
        polling if asleep. Returns (updated_host, None) or (None, (reason, detail))."""
        client = self.library.moonlight_client
        uid = host["uuid"]
        host_name = host.get("name") or uid
        if cancel_event.is_set():
            return None, ("cancelled", "cancelled while starting")

        # 1. Direct probe on cached IP (must match paired host uniqueid).
        info = client.probe_server_info(host["address"], host["http_port"], expected_uuid=uid)
        if info is not None:
            return host, None

        # 2. DHCP mDNS re-discovery with pinned TLS cert verification.
        try:
            updated = client.rediscover_host_ip(uid)
        except moonlight.MoonlightError as e:
            if e.code == "cert_mismatch":
                return None, ("cert_mismatch", e.detail)
            updated = None
        if updated is not None:
            return updated, None

        if cancel_event.is_set():
            return None, ("cancelled", "cancelled while starting")

        # 3. Wake-on-LAN if enabled and MAC address is available.
        mac = host.get("mac") or ""
        if not (effective.get("wol_enabled") and mac):
            return None, ("host_unreachable", f"{host_name} is offline or unreachable.")

        timeout_s = float(getattr(self.args, "moonlight_wol_timeout", moonlight.WOL_TIMEOUT_S))
        try:
            moonlight.send_wol(mac, address=host.get("address"))
        except moonlight.MoonlightError as e:
            return None, ("host_unreachable", e.detail)

        t0 = time.monotonic()
        last_rediscover = t0
        self.events.write("moonlight_waking", game_id=gid, host_uuid=uid, state="waking",
                          elapsed_s=0.0, timeout_s=timeout_s)
        self.broadcast({
            "event": "moonlight_waking",
            "game_id": gid,
            "host_uuid": uid,
            "host_name": host_name,
            "state": "waking",
            "elapsed_s": 0.0,
            "timeout_s": timeout_s,
        })
        while True:
            if cancel_event.is_set() or self.library.closing:
                elapsed = round(time.monotonic() - t0, 1)
                self.broadcast({
                    "event": "moonlight_waking",
                    "game_id": gid,
                    "host_uuid": uid,
                    "host_name": host_name,
                    "state": "cancelled",
                    "elapsed_s": elapsed,
                    "timeout_s": timeout_s,
                })
                return None, ("cancelled", "cancelled while waking PC")

            info = client.probe_server_info(host["address"], host["http_port"], timeout=1.5, expected_uuid=uid)
            if info is not None:
                elapsed = round(time.monotonic() - t0, 1)
                self.events.write("moonlight_waking", game_id=gid, host_uuid=uid, state="online",
                                  elapsed_s=elapsed, timeout_s=timeout_s)
                self.broadcast({
                    "event": "moonlight_waking",
                    "game_id": gid,
                    "host_uuid": uid,
                    "host_name": host_name,
                    "state": "online",
                    "elapsed_s": elapsed,
                    "timeout_s": timeout_s,
                })
                return host, None

            now = time.monotonic()
            if now - last_rediscover >= 5.0:
                last_rediscover = now
                try:
                    updated = client.rediscover_host_ip(uid, timeout=1.5)
                except moonlight.MoonlightError as e:
                    if e.code == "cert_mismatch":
                        return None, ("cert_mismatch", e.detail)
                    updated = None
                if updated is not None:
                    elapsed = round(time.monotonic() - t0, 1)
                    self.broadcast({
                        "event": "moonlight_waking",
                        "game_id": gid,
                        "host_uuid": uid,
                        "host_name": host_name,
                        "state": "online",
                        "elapsed_s": elapsed,
                        "timeout_s": timeout_s,
                    })
                    return updated, None

            elapsed = now - t0
            if elapsed >= timeout_s:
                self.events.write("moonlight_waking", game_id=gid, host_uuid=uid, state="timeout",
                                  elapsed_s=round(elapsed, 1), timeout_s=timeout_s)
                self.broadcast({
                    "event": "moonlight_waking",
                    "game_id": gid,
                    "host_uuid": uid,
                    "host_name": host_name,
                    "state": "timeout",
                    "elapsed_s": round(elapsed, 1),
                    "timeout_s": timeout_s,
                })
                return None, ("host_unreachable", f"{host_name} did not wake within {int(timeout_s)}s.")

            self.broadcast({
                "event": "moonlight_waking",
                "game_id": gid,
                "host_uuid": uid,
                "host_name": host_name,
                "state": "waking",
                "elapsed_s": round(elapsed, 1),
                "timeout_s": timeout_s,
            })
            cancel_event.wait(min(0.5, max(0.05, timeout_s - (time.monotonic() - t0))))

    def prepare_moonlight_launch(self, game, rec, host, effective, relaunch):
        """Verify reachability / Wake-on-LAN and fetch live /applist off the
        supervisor lock, then proceed to launch."""
        try:
            resolved_host, problem = self._ensure_moonlight_host_online(
                game.game_id, host, effective, game.prepare_cancel
            )
            live_app = (None, False)
            if not problem and resolved_host is not None and not game.prepare_cancel.is_set():
                src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                if src.get("app_id") is not None:
                    live_app = self._resolve_live_moonlight_app(resolved_host, int(src["app_id"]))
            with self.lock:
                if (self.game is not game or game.kill_reason or game.prepare_cancel.is_set()
                        or self.library.closing):
                    return
                if problem:
                    reason, detail = problem
                    if reason == "cancelled":
                        self.reply_preparation(game, {"ok": True, "pid": None, "unit": None, "ended": "cancelled"})
                        game.kill_reason, game.kill_detail = "cancelled", detail
                        self.game_ended(game, None)
                    else:
                        reconnectable = reason == "host_unreachable"
                        self.last_stream_disconnect = moonlight.redact({
                            "game_id": game.game_id,
                            "host_uuid": host.get("uuid"),
                            "host_name": host.get("name"),
                            "reason": reason,
                            "reconnectable": reconnectable,
                            "at": time.time(),
                        }, redact_hosts=True)
                        r = self.reject(
                            game.cart,
                            game.game_id,
                            reason,
                            detail,
                            stream_disconnect_reason=reason,
                            reconnectable=reconnectable,
                            host_name=host.get("name") or "",
                        )
                        self.reply_preparation(game, r)
                        if self.game is game:
                            self.game = None
                        if self.state != "idle":
                            self.back_to_idle()
                    return
                game.moonlight_host = resolved_host
                game.moonlight_live_app = live_app
                r = self.launch(**game.spec, relaunch=relaunch, preparing=game, conn=game.prepare_conn)
                if r is None:
                    game.prepare_conn = None
                else:
                    self.reply_preparation(game, r)
                if r is not None and not r.get("ok"):
                    if not r.get("reason"):
                        self.reject(game.cart, game.game_id, r.get("error", "internal_error"),
                                    r.get("detail") or r.get("error", "launch failed"))
                    if self.game is game:
                        self.game = None
                    if self.state != "idle":
                        self.back_to_idle()
        except Exception as e:  # noqa: BLE001
            with self.lock:
                if self.game is game and not game.kill_reason:
                    self.events.write("moonlight_prepare_failed", game=game.game_id, error=moonlight.redact(repr(e)))
                    r = self.reject(
                        game.cart,
                        game.game_id,
                        "host_unreachable",
                        moonlight.redact(str(e)),
                        stream_disconnect_reason="host_unreachable",
                        reconnectable=True,
                        host_name=host.get("name") or "",
                    )
                    self.reply_preparation(game, r)
                    if self.game is game:
                        self.game = None
                    if self.state != "idle":
                        self.back_to_idle()

    def launch(self, cart=None, extra_args=(), game=None, profile=None, conn=None, relaunch=False,
               network_grant=None, preparing=None, async_prepare=False):
        """profile: the active one's, but for a restart's relaunch, which is
        the game's. extra_args go on the game's command line. A launch that
        waits for its pads (pads_wait) says launching and returns None: conn,
        the client that asked, is answered once bwrap has started
        (start_when_ready)."""
        with self.lock:
            if self.game and self.game is not preparing:
                return {"ok": False, "error": "a game is already running"}
            extra_args, arg_err = self._validate_extra_args(extra_args)
            if arg_err is not None:
                return {"ok": False, "error": "bad_args", "detail": arg_err}
            profile = profile or self.library.active
            if not self.library.profile(profile):
                return {"ok": False, "error": f"no such profile: {profile}"}
            is_moonlight = False
            is_chiaki = False
            is_cloud = False
            is_portmaster = False
            moonlight_host = None
            moonlight_effective = None
            chiaki_host = None
            chiaki_resolved_ip = None
            chiaki_creds_dir = None
            cloud_profile_dir = None
            ra_ram_dir = None
            rec = None
            src = {}
            if game:
                if game in self.library.network_pending:
                    return {"ok": False, "error": "network_pending", "detail": "the network choice is still being saved"}
                dl = getattr(self.library, "dl", None)
                if dl and dl.gid == game:
                    return {"ok": False, "error": "downloading", "detail": "wait for the download or update to finish"}
                rec, info, problem = self.check_library_game(game)
                if rec is None:
                    return {"ok": False, "error": problem}
                key, gid, tree = game, game, self.library.cart(game)
                src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
                src_kind = src.get("kind")
                is_moonlight = src_kind == "moonlight"
                is_chiaki = src_kind == "chiaki"
                is_cloud = src_kind == "cloud"
                is_portmaster = src_kind == "portmaster"
                save_dir = None if (
                    is_moonlight or is_chiaki or is_cloud or rec.get("no_local_saves")
                ) else self.game_save_dir(game, profile)
                cache_dir = self.library.cache_dir(game)
                label = game
                problem = problem or self.precheck_limits(key, info)
            else:
                path = self.dev_cart_path(cart)
                if not path or not os.path.exists(path):
                    return {"ok": False, "error": f"no such cart: {cart}"}
                key, gid = cart, None
                label = os.path.splitext(cart)[0]
                save_dir = os.path.join(self.library.profile_dir(profile), f"dev-{label}")
                cache_dir = self.library.dev_cache_dir(label)
                self.dev_build(cart)
                if not os.path.isdir(path):
                    source_key = self.dev_cart_key(path)
                    cached = self.dev_checks.get(path) if preparing is not None else None
                    if not cached or cached[0] != source_key:
                        if preparing is not None:
                            return self.reject(key, None, "zip_damaged", "the cart changed while it was being prepared; launch it again")
                        spec = {"cart": cart, "extra_args": list(extra_args), "game": None,
                                "profile": profile, "network_grant": copy.deepcopy(network_grant)}
                        g = self.game = self.new_game(key, None, profile, label, save_dir, cache_dir, spec)
                        g.preparing = True
                        g.prepare_deadline = time.monotonic() + DEV_PREPARE_SECONDS
                        g.prepare_conn = None if async_prepare else conn
                        self.set_state("launching")
                        g.prepare_thread = threading.Thread(target=self.prepare_dev_launch,
                            args=(g, path, source_key, relaunch), daemon=True)
                        g.prepare_thread.start()
                        if not async_prepare and conn is not None:
                            return None
                        return {"ok": True, "pid": None, "unit": None, "preparing": True,
                                "prepare_within_s": DEV_PREPARE_SECONDS}
                info, tree, problem = self.check_dev_cart(cart, path)
                problem = problem or self.precheck_limits(key, info)
            man = None
            if not problem:
                if is_moonlight:
                    host_uuid = str((rec.get("source") or {}).get("host_uuid") or "").strip().lower()
                    # Always re-verify active pairing in HostStore, even on the post-WoL
                    # preparing pass so unpairing during WoL cannot launch a stream.
                    stored_host = self.library.moonlight_store.get_host(host_uuid)
                    if not stored_host:
                        moonlight_host = None
                        problem = ("host_not_paired", "This PC is no longer paired with Couchmix.")
                    elif preparing is not None and getattr(preparing, "moonlight_host", None):
                        moonlight_host = dict(stored_host)
                        prep_host = preparing.moonlight_host
                        if prep_host.get("address"):
                            moonlight_host["address"] = prep_host["address"]
                        if prep_host.get("port"):
                            moonlight_host["port"] = prep_host["port"]
                        if prep_host.get("http_port"):
                            moonlight_host["http_port"] = prep_host["http_port"]
                    else:
                        moonlight_host = stored_host
                elif is_chiaki:
                    chiaki_host_id = str(src.get("host_id") or "").strip().lower()
                    chiaki_host = self.library.chiaki.store.get(chiaki_host_id, include_secrets=True) if chiaki_host_id else None
                    if not chiaki_host:
                        problem = ("host_not_paired", "This PlayStation console is no longer paired with Couchmix.")
                if not problem:
                    allow_internal = bool(is_moonlight or is_portmaster or is_chiaki or is_cloud)
                    try:
                        man = self._read_manifest_nofollow(tree, allow_internal_runtime=allow_internal)
                        if not internal_runtime_allowed(man, rec):
                            problem = (
                                "runtime_unsupported",
                                f"{man.runtime} requires a matching console-managed source",
                            )
                        elif is_moonlight:
                            payload_data = self._read_stream_payload_nofollow(tree)
                            if (str(payload_data.get("host_uuid") or "").strip().lower() != moonlight_host["uuid"]
                                    or payload_data.get("app_id") != src.get("app_id")):
                                problem = ("cart_changed", "stream.json does not match the pinned Moonlight app")
                        elif is_chiaki:
                            if man.runtime != "couchmix-chiaki":
                                problem = ("runtime_unsupported", "Chiaki tile manifest runtime mismatch")
                            else:
                                payload_data = self._read_stream_payload_nofollow(tree)
                                if str(payload_data.get("host_id") or "").strip().lower() != chiaki_host["host_id"]:
                                    problem = ("cart_changed", "stream.json does not match the paired PlayStation host")
                        elif is_cloud:
                            if man.runtime != "couchmix-cloud":
                                problem = ("runtime_unsupported", "Cloud tile manifest runtime mismatch")
                    except cartmanifest.Refused as e:
                        problem = (e.reason, e.detail)
                    except OSError as e:
                        problem = ("not_installed", f"the cart's files are gone: {e.strerror}")
            self.events.write("precheck", cart=key, game=gid, info=info, problem=problem)
            if problem:
                return self.reject(key, gid, *problem)
            if len(man.exec) + len(extra_args) > cartmanifest.MAX_ARGS:
                return {"ok": False, "error": "bad_args",
                        "detail": f"command line exceeds {cartmanifest.MAX_ARGS} items"}
            if extra_args:
                if getattr(man, "is_builtin_runtime", False):
                    return {"ok": False, "error": "bad_args",
                            "detail": "built-in runtime games do not accept extra arguments"}
                man.exec = man.exec + list(extra_args)
            is_stream_only = bool(
                is_moonlight or is_chiaki or is_cloud
                or (gid and isinstance(rec.get("source"), dict) and rec["source"].get("stream_only"))
            )

            if is_moonlight:
                global_settings = self.library.moonlight_store.load_settings()
                moonlight_effective = moonlight.resolve_stream_settings(
                    global_settings,
                    game_override=rec.get("stream_preset"),
                    host_codecs=moonlight_host.get("codecs"),
                    **self.library._moonlight_env_params(),
                )
                if preparing is None:
                    # Always prepare Moonlight reachability / mDNS / WoL asynchronously
                    # off self.lock so neither normal launches nor relaunch() can block
                    # the supervisor loop or systemd watchdog.
                    wol_timeout = float(getattr(self.args, "moonlight_wol_timeout", moonlight.WOL_TIMEOUT_S))
                    spec = {"cart": cart, "extra_args": list(extra_args), "game": game,
                            "profile": profile, "network_grant": network_grant}
                    g = self.game = self.new_game(key, gid, profile, label, None, cache_dir, spec, man, tree)
                    g.preparing = True
                    g.prepare_deadline = time.monotonic() + wol_timeout + 15.0
                    g.prepare_conn = None if async_prepare else conn
                    g.moonlight_host = moonlight_host
                    self.set_state("launching")
                    g.prepare_thread = threading.Thread(
                        target=self.prepare_moonlight_launch,
                        args=(g, rec, moonlight_host, moonlight_effective, relaunch),
                        daemon=True,
                    )
                    g.prepare_thread.start()
                    if not async_prepare and conn is not None:
                        return None
                    return {"ok": True, "pid": None, "unit": None, "preparing": True,
                            "prepare_within_s": wol_timeout + 15.0}

                resolved_ip = self._resolve_moonlight_ipv4(moonlight_host["address"])
                if not resolved_ip:
                    return self.reject(
                        key, gid, "host_unreachable",
                        f"Couldn't resolve IPv4 address for {moonlight_host.get('name') or moonlight_host['address']}.",
                        stream_disconnect_reason="host_unreachable",
                        reconnectable=True,
                        host_name=moonlight_host.get("name") or "",
                    )
                try:
                    moonlight.validate_host_address(
                        resolved_ip,
                        allow_loopback=bool(getattr(self.args, "allow_private", False)),
                    )
                except moonlight.MoonlightError as e:
                    return self.reject(key, gid, "host_unreachable", e.detail)
                self.library.moonlight_store.ensure_client_identity()
                live_app_name, live_is_hdr = getattr(preparing, "moonlight_live_app", None) or (None, False)
                launch_json_path = self._write_moonlight_launch_descriptor(
                    moonlight_host, resolved_ip, rec, moonlight_effective, app_name=live_app_name
                )
                try:
                    creds_dir = self._write_moonlight_creds_dir(
                        moonlight_host, resolved_ip, rec, app_name=live_app_name, is_hdr=live_is_hdr
                    )
                except BaseException:
                    try:
                        os.unlink(launch_json_path)
                    except OSError:
                        pass
                    raise
            else:
                resolved_ip = None
                launch_json_path = None
                creds_dir = None

            if is_chiaki:
                from runner import network_linux
                chiaki_resolved_ip = self._resolve_moonlight_ipv4(chiaki_host["host_ip"])
                if not chiaki_resolved_ip:
                    return self.reject(
                        key, gid, "host_unreachable",
                        f"Couldn't resolve IPv4 address for {chiaki_host.get('host_name') or chiaki_host['host_ip']}.",
                    )
                try:
                    chiaki_resolved_ip = network_linux.validate_lan_stream_host(chiaki_resolved_ip)
                except network_linux.NetworkError as e:
                    return self.reject(key, gid, "host_unreachable", str(e))
                try:
                    chiaki_creds_dir = self._write_chiaki_creds_dir(
                        chiaki_host["host_id"],
                        src.get("preset") or "1080p60",
                    )
                except streaming.StreamingError as e:
                    return self.reject(key, gid, e.code, streaming.redact(e.detail))

            endpoints = []
            if is_cloud:
                from runner import network as netmod
                endpoints = list(netmod.cloud_stream_endpoints(man.adapter))
                cloud_provider = src.get("provider") or ("xcloud" if man.adapter == "cloud-xcloud" else "gfn")
                try:
                    cloud_profile_dir = self.library.cloud.profile_dir(profile, cloud_provider, create=True)
                except streaming.StreamingError as e:
                    return self.reject(key, gid, e.code, streaming.redact(e.detail))
            elif not is_moonlight and not is_chiaki:
                if gid:
                    if network_policy.grant_matches(rec, man.network_policy_hash):
                        endpoints = man.endpoints
                elif network_grant:
                    try:
                        granted = network_policy.canonical_endpoints({"net": {"endpoints": network_grant}})
                    except network_policy.PolicyError as e:
                        return {"ok": False, "error": "bad_network_grant", "detail": str(e)}
                    if granted != man.endpoints:
                        return {"ok": False, "error": "policy_changed",
                                "detail": "the explicit network grant must match this cart's endpoints"}
                    endpoints = man.endpoints

            if (
                gid
                and getattr(man, "runtime", None) == "couchmix-libretro"
                and getattr(man, "adapter", None) in RA_ELIGIBLE_ADAPTERS
                and hasattr(self.library, "ra_accounts")
                and self.library.ra_accounts.load(profile) is not None
            ):
                ra_ram_dir = self._make_ra_ram_dir()

            os.makedirs(cache_dir, exist_ok=True)
            if save_dir is not None:
                os.makedirs(save_dir, exist_ok=True)

            spec = {"cart": cart, "extra_args": list(extra_args), "game": game,
                    "profile": profile, "network_grant": network_grant}
            g = self.game = preparing or self.new_game(key, gid, profile, label, save_dir, cache_dir, spec, man, tree)
            g.man, g.tree, g.preparing = man, tree, False
            g.stream_only = is_stream_only
            g.network_endpoints = list(endpoints)
            if is_moonlight:
                g.network_mode = "lan_stream"
                g.lan_stream_profile = "moonlight"
                g.lan_stream_host = resolved_ip
                g.lan_stream_https_port = int(moonlight_host.get("port") or moonlight.DEFAULT_HTTPS_PORT)
                g.lan_stream_http_port = int(moonlight_host.get("http_port") or moonlight.DEFAULT_HTTP_PORT)
                g.moonlight_launch_path = launch_json_path
                g.moonlight_creds_dir = creds_dir
                g.moonlight_creds_temp = True
                g.moonlight_host = moonlight_host
                g.native_scale = bool(moonlight_effective["native_scale"])
            elif is_chiaki:
                g.network_mode = "lan_stream"
                g.lan_stream_profile = "chiaki"
                g.lan_stream_host = chiaki_resolved_ip
                g.chiaki_creds_dir = chiaki_creds_dir
                g.chiaki_creds_temp = True
            elif is_cloud:
                g.network_mode = "public-internet"
                g.cloud_profile_dir = cloud_profile_dir
            if ra_ram_dir:
                g.ra_ram_dir = ra_ram_dir
                g.ra_ram_temp = True
            wait = 0.0 if relaunch else self.pads_wait()
            if not wait:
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
            Supervisor._cleanup_moonlight_launch(g)
            if g.frames is not None:
                g.frames.close()
            if self.game is g:
                self.game = None
            self.write_pidfile()
            return {"ok": False, "error": "internal_error", "detail": repr(e)}

    _stream_network_allowed = staticmethod(stream_network_allowed)

    def spawn_game(self, g):
        """bwrap, the game in its jail, and the threads that follow it.
        Under the lock. -> launch's reply. A jail that can't be built or a
        bwrap that won't start is a refusal, and the launch is gone again
        (abandon)."""
        key, gid, profile, save_dir, man = g.cart, g.game_id, g.profile, g.save_path, g.man
        r, w = os.pipe()
        ctl_r, ctl_w = os.pipe()
        env = dict(os.environ)
        # Explicit, because SDL2 prefers X11 whenever DISPLAY is set and
        # labwc exports one for Xwayland (not in the jail anyway).
        if self.args.video_driver:
            env["SDL_VIDEODRIVER"] = self.args.video_driver
        extra_env = {}
        for kv in self.args.game_env:
            k, _, v = kv.partition("=")
            extra_env[k] = v
        if getattr(self, "vram_budget", 0) > 0:
            extra_env.setdefault("COUCHMIX_VRAM_BUDGET", str(self.vram_budget))
        extra_env["COUCHMIX_HEARTBEAT_DEADLINE_NS"] = str(int(self.args.heartbeat_deadline * 1e9))
        network_mode = getattr(g, "network_mode", None)
        uses_lan_stream = network_mode == "lan_stream"
        lan_stream_profile = getattr(g, "lan_stream_profile", None)
        is_chiaki_stream = uses_lan_stream and (
            lan_stream_profile == "chiaki" or getattr(man, "runtime", None) == "couchmix-chiaki"
        )
        uses_cloud = (
            getattr(man, "runtime", None) == "couchmix-cloud"
            and network_mode == "public-internet"
        )
        needs_network = bool(g.network_endpoints) or uses_lan_stream or uses_cloud
        ra_ram_dir = getattr(g, "ra_ram_dir", None)
        jail_kwargs = {
            "heartbeat_fd": w,
            "control_fd": ctl_r,
            "fullscreen": "--fullscreen" in self.args.runner_arg,
            "environ": env,
            "extra_env": extra_env,
            "bwrap": self.args.bwrap,
            "die_with_parent": False,
            "cache_dir": g.cache_path,
            "network": needs_network,
        }
        if is_chiaki_stream:
            jail_kwargs.update({
                "network_mode": "lan_stream",
                "lan_stream_profile": "chiaki",
                "lan_stream_host": getattr(g, "lan_stream_host", None),
                "chiaki_creds_dir": getattr(g, "chiaki_creds_dir", None),
            })
        elif uses_lan_stream:
            jail_kwargs.update({
                "network_mode": "lan_stream",
                "lan_stream_profile": "moonlight",
                "lan_stream_host": getattr(g, "lan_stream_host", None),
                "lan_stream_https_port": getattr(g, "lan_stream_https_port", moonlight.DEFAULT_HTTPS_PORT),
                "lan_stream_http_port": getattr(g, "lan_stream_http_port", moonlight.DEFAULT_HTTP_PORT),
                "moonlight_launch": getattr(g, "moonlight_launch_path", None),
                "moonlight_creds_dir": getattr(g, "moonlight_creds_dir", None),
                "native_scale": getattr(g, "native_scale", None),
            })
        elif uses_cloud:
            jail_kwargs.update({
                "network_mode": "public-internet",
                "cloud_profile_dir": getattr(g, "cloud_profile_dir", None),
            })
        if ra_ram_dir:
            jail_kwargs["ra_ram_dir"] = ra_ram_dir
        j = None
        try:
            j = cartjail.Jail(g.tree, save_dir, man, **jail_kwargs)
            jail_cmd, fds = j.build()
            if ra_ram_dir and "--ra-ram-out" not in jail_cmd:
                try:
                    sep_idx = jail_cmd.index("--")
                    if sep_idx + 1 < len(jail_cmd) and jail_cmd[sep_idx + 1].endswith("/couchmix-libretro"):
                        jail_cmd = (
                            list(jail_cmd[:sep_idx + 2])
                            + ["--ra-ram-out", f"{cartjail.JAIL_RA_DIR}/ram.bin"]
                            + list(jail_cmd[sep_idx + 2:])
                        )
                except ValueError:
                    pass
        except (OSError, RuntimeError, ValueError, cartmanifest.Refused) as e:
            for fd in (r, w, ctl_r, ctl_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            if j is not None:
                j.release()
            Supervisor._cleanup_moonlight_launch(g)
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
                   "-p", f"CPUWeight={self.args.game_cpu_weight}",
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
            Supervisor._cleanup_moonlight_launch(g)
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
        g.jail, g.ctl_w, g.save_dir = j, ctl_w, save_dir
        self.thread_sampler.watch(g)
        no_local_save = bool(getattr(g, "stream_only", False) and getattr(man, "save_max", 0) == 0)
        g.saves = None if (no_local_save or save_dir is None) else SaveWatch(save_dir, man.save_max)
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
            save=None if no_local_save else save_dir,
            cache=g.cache_path,
            profile=profile,
            network="lan_stream" if uses_lan_stream else ("public-internet" if uses_cloud else ("starting" if g.network_endpoints else "none")),
            launch_id=g.launch_id,
            **self.thread_sampler.identity,
        )
        if gid:
            g.played_before = self.library.mark_played(gid, profile)
        g.hb_thread = threading.Thread(target=self.read_heartbeat, args=(g,), daemon=True)
        g.hb_thread.start()
        g.waiter = threading.Thread(target=self.wait_game, args=(g,), daemon=True)
        g.waiter.start()
        if ra_ram_dir and gid:
            g.ra_thread = threading.Thread(target=self.watch_ra_ram, args=(g,), daemon=True, name="ra-ram-watch")
            g.ra_thread.start()
        if needs_network:
            g.network_starting = True
            threading.Thread(target=self.start_network, args=(g,), daemon=True).start()
        if not needs_network:
            threading.Thread(target=self.find_game, args=(g,), daemon=True).start()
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

    def watch_ra_ram(self, game):
        """Poll <ra_ram_dir>/ram.bin once per second while a libretro game runs
        (plus one final pass on exit) and evaluate locked RetroAchievements off self.lock."""
        ra_dir = getattr(game, "ra_ram_dir", None)
        if not ra_dir or not game.game_id:
            return
        ram_path = os.path.join(ra_dir, "ram.bin")
        last_sig = None
        last_bytes = None
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)

        def poll_once():
            nonlocal last_sig, last_bytes
            try:
                st = os.lstat(ram_path)
            except OSError:
                return
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
                return
            if st.st_size > RA_RAM_MAX_BYTES:
                return
            sig = (st.st_mtime_ns, st.st_size)
            if sig == last_sig:
                return
            try:
                fd = os.open(ram_path, flags)
                with os.fdopen(fd, "rb") as f:
                    data = f.read(RA_RAM_MAX_BYTES + 1)
            except OSError:
                return
            if not data or len(data) > RA_RAM_MAX_BYTES:
                return
            last_sig = sig
            if data == last_bytes:
                return
            last_bytes = data
            try:
                self.library.evaluate_ra_snapshot(game.game_id, data, profile_id=game.profile)
            except Exception as e:  # noqa: BLE001
                self.events.write("ra_eval_failed", game=game.game_id, error=retroachievements.redact(str(e)))

        while True:
            gone = game.exited.is_set() or (game.proc is not None and game.proc.poll() is not None)
            poll_once()
            if gone:
                return
            game.exited.wait(1.0)

    def start_network(self, game):
        """Configure the held jail off the supervisor loop, then let it run.

        Cancellation is sticky. No late resolver or helper reply may give
        a revoked launch connectivity, including one that never started.
        """
        detail = None
        release = True
        with game.network_lock:
            try:
                if not game.network_cancel.is_set():
                    netmod = sys.modules.get("runner.network")
                    if netmod is None:
                        from runner import network as netmod
                    pid = game.jail.read_info(3.0)
                    if not pid:
                        raise RuntimeError("bwrap did not report its network namespace")
                    if not game.network_cancel.is_set() and game.proc.poll() is None:
                        if getattr(game, "network_mode", None) == "lan_stream":
                            profile = getattr(game, "lan_stream_profile", None) or (
                                "chiaki"
                                if getattr(getattr(game, "man", None), "runtime", None) == "couchmix-chiaki"
                                else "moonlight"
                            )
                            if profile == "chiaki":
                                game.network = netmod.NetworkSession(
                                    pid, [],
                                    namespace_ids=game.jail.namespace_ids,
                                    launch_id=game.stem,
                                    scope=self.args.scope,
                                    mode="lan_stream",
                                    lan_stream_host=game.lan_stream_host,
                                    lan_stream_profile="chiaki",
                                )
                            else:
                                game.network = netmod.NetworkSession(
                                    pid, [],
                                    namespace_ids=game.jail.namespace_ids,
                                    launch_id=game.stem,
                                    scope=self.args.scope,
                                    mode="lan_stream",
                                    lan_stream_host=game.lan_stream_host,
                                    lan_stream_profile="moonlight",
                                    lan_stream_https_port=getattr(game, "lan_stream_https_port", moonlight.DEFAULT_HTTPS_PORT),
                                    lan_stream_http_port=getattr(game, "lan_stream_http_port", moonlight.DEFAULT_HTTP_PORT),
                                )
                        else:
                            game.network = netmod.NetworkSession(
                                pid, game.network_endpoints,
                                namespace_ids=game.jail.namespace_ids,
                                launch_id=game.stem,
                                scope=self.args.scope,
                            )
                        game.network.start(timeout=10.0)
                        if game.network_cancel.is_set() or game.proc.poll() is not None:
                            game.network.close()
                            game.network = None
            except Exception as e:  # setup failure leaves the cart offline
                detail = str(e)[:300]
                if game.network is not None:
                    try:
                        game.network.close()
                        game.network = None
                    except Exception as teardown:
                        # A failed teardown cannot release the game into a
                        # namespace with an uncertain live transport.
                        release = False
                        detail = f"network teardown failed: {teardown}"[:300]
                        self.fail_network_game(game, detail)
            finally:
                # No partial transport may survive a failed setup before
                # EOF on --block-fd lets the game execute ordinary sockets.
                if release:
                    game.jail.release_network()
                game.network_starting = False
        with self.lock:
            if self.game is game and (not game.kill_reason or not release):
                self.events.write("network", cart=game.cart, game=game.game_id,
                                  state="failed" if not release else "online" if game.network else "offline",
                                  detail=detail)
                # Network setup has its own bounded deadline. The game's
                # first-frame deadline begins when its barrier is released.
                if game.first_frame is None:
                    game.started = time.monotonic()
                if release:
                    # Its process cannot exist before the barrier opens.
                    # Give PID discovery its full timeout after setup, so
                    # a slow DNS start cannot turn a later quit into SIGKILL.
                    threading.Thread(target=self.find_game, args=(game,), daemon=True).start()
        if game.network is not None and release:
            self.watch_network(game)

    def watch_network(self, game):
        """A dead network worker disconnects this run and never restarts."""
        while not game.network_cancel.wait(0.25):
            with game.network_lock:
                session = game.network
                if session is None or session.alive():
                    if session is None:
                        return
                    continue
                detail = session.error or "network worker exited"
            state = "offline"
            try:
                self.close_network(game)
            except Exception as e:
                # If the transport cannot be proved gone, take away the
                # game's namespace. No automatic reconnect is attempted.
                state = "failed"
                detail = str(e)[:300]
            with self.lock:
                if self.game is game:
                    self.events.write("network", cart=game.cart, game=game.game_id,
                                      state=state, detail=detail)
            return

    def fail_network_game(self, game, detail):
        """An unconfirmed transport teardown is infrastructure failure."""
        with self.lock:
            if not game.kill_reason:
                game.kill_reason = "jail_failed"
                game.kill_detail = detail
            self.to_game(game, signal.SIGKILL)

    def close_network(self, game):
        """Revoke and reap the session, never while holding self.lock."""
        game.network_cancel.set()
        with game.network_lock:
            if game.network is not None:
                try:
                    game.network.close()
                except Exception as e:
                    # Revocation must remain fail-closed even if a helper
                    # or systemd stop cannot be confirmed. This also covers
                    # denial, normal quit and supervisor shutdown callers.
                    self.fail_network_game(game, f"network teardown failed: {e}"[:300])
                    raise
                game.network = None

    def revoke_game_network(self, gid, callback):
        """Library denial acknowledges only after the live transport ends."""
        game = self.game
        if not game or game.game_id != gid:
            callback(None)
            return
        game.network_cancel.set()

        def revoke():
            error = None
            try:
                self.close_network(game)
            except Exception as e:
                error = str(e)[:300]
            with self.lock:
                if self.game is game:
                    self.events.write("network", cart=game.cart, game=gid,
                                      state="failed" if error else "offline", detail=error)
                callback(error)

        threading.Thread(target=revoke, daemon=True).start()

    def abandon(self, game, reason, detail):
        """A launch whose game never started: as if it hadn't been asked
        for, but for the refusal, which every client hears. The caller puts
        the state back, if it had gone to launching."""
        Supervisor._cleanup_moonlight_launch(game)
        if self.game is game:
            self.game = None
        return self.reject(game.cart, game.game_id, reason, detail)

    def game_save_dir(self, gid, profile):
        """A library game's save directory: the store's, <saves>/<profile>/<id>/."""
        if hasattr(self.library, "save_dir"):
            return self.library.save_dir(gid, profile)
        return os.path.splitext(self.library.save_path(gid, profile))[0]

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
                    self.broadcast({"event": "saved", "cart": game.cart, "game": game.game_id,
                                    "id": game.game_id, "frame": None})
                if over and self.game is game and not game.kill_reason:
                    if gone:
                        game.kill_reason, game.kill_detail = "save_too_large", over
                    else:
                        self.kill_game("save_too_large", over)
                        if game.exited.is_set() and not game.kill_reason:
                            game.kill_reason, game.kill_detail = "save_too_large", over
                if cache_full and self.game is game and not game.kill_reason:
                    if gone:
                        game.kill_reason, game.kill_detail = "cache_too_large", cache_full
                    else:
                        self.kill_game("cache_too_large", cache_full)
                        if game.exited.is_set() and not game.kill_reason:
                            game.kill_reason, game.kill_detail = "cache_too_large", cache_full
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
        if not game.save_dir or not game.saves:
            return
        settled = {}
        keep_dirs = set()
        for entry in game.saves.reported or ():
            rel = os.path.relpath(entry[0], game.save_dir)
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

        try:
            root_fd = os.open(game.save_dir, dir_flags)
        except OSError:
            return
        walk_clean(root_fd, "")

        if remaining_bytes > game.saves.max_bytes and modified:
            modified.sort(reverse=True)
            for sz, rel in modified:
                if remaining_bytes <= game.saves.max_bytes:
                    break
                if self._unlink_save_rel_nofollow(game.save_dir, rel, dir_flags):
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
        is_stream_only = bool(getattr(game, "stream_only", False))
        if is_stream_only and (
            (game.man and getattr(game.man, "save_max", None) == 0)
            or not game.save_dir
            or not os.path.isdir(game.save_dir)
        ):
            return
        t0 = time.monotonic()

        def progress(record):
            self.events.write("save_sync_phase", cart=game.cart, game=game.game_id,
                              pid=game.game_pid, unit=game.unit, run=game.stem, **record)

        try:
            files, dirs = game.saves.sync(observer=progress)
        except OSError as e:
            if is_stream_only:
                return
            self.events.write("save_sync_failed", cart=game.cart, game=game.game_id, error=str(e),
                              errno=e.errno, progress=game.saves.sync_progress())
            return
        if files or dirs:
            self.events.write("save_synced", cart=game.cart, game=game.game_id, files=files, dirs=dirs,
                              s=round(time.monotonic() - t0, 4), progress=game.saves.sync_progress())

    # ── signals to the game in its jail ──
    def to_game(self, game, sig):
        """sig, as the old runner took it, to the game in its jail:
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
        try:
            size = os.path.getsize(game.log_path)
            if size <= self.run_log_max:
                return
            head = min(size, RUN_LOG_HEAD)
            with open(game.log_path, "ab") as f:
                f.truncate(head)
                f.write(f"\ncouchmix-supervisor: log cut back to its first {head} bytes "
                        f"at {self.run_log_max} bytes\n".encode())
            self.events.write("run_log_cut", cart=game.cart, game=game.game_id, log=game.log_path)
        except OSError:
            pass

    def check_log(self, game, now):
        if now - game.log_checked > 1.0:  # a stat a second, off the loop
            game.log_checked = now
            self.cut_run_log(game)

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
            # frame. Not a heartbeat. The old runner's L, W and E lines are
            # nothing now: the game holds this fd and could write them, or
            # anything else, and a line that isn't a kind, a frame and a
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
        if game.game_id:
            with self.lock:
                self.library.record_info(game.game_id, save_size)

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
        sends the same line forever) is a hang at the usual deadline."""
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
        """When a game sent SIGTERM (a quit, restart, cancel or tasks_max)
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
        the library's, never had (the old runner's L lines put it there).
        From an older couchmix-input that doesn't say it, self.slots'.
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
        supervisor's (19-20 MB on the Pi, milestone 009), and its OOM count
        ours. With a scope, only the scope will do; None means look again."""
        path = self.cgroup_of(game.pid)
        if game.unit and (not path or os.path.basename(path) not in (game.unit, game.unit + ".scope")):
            return None
        return path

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
        count starts at 0. Without one (--no-scope: the sim, the dev
        console) it's our cgroup, and a game that failed after an earlier
        game's OOM kill was said to have run out of memory itself."""
        if game.cgroup:
            game.oom_kills = max(game.oom_kills, oom_kills_in(game.cgroup) - game.oom_base)

    # ── TasksMax (milestone 011) ──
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
        if (not game.tasks_refused or reason in ("tasks_max", "oom", "quit", "force_quit", "cancelled")
                or reason in store.UNPLAYABLE_REASONS):
            return reason, detail, None
        return ("tasks_max", f"{self.tasks_detail(game)}; then {reason}" + (f" ({detail})" if detail else ""),
                reason)

    def tasks_detail(self, game):
        limit = self.args.tasks_max if game.unit else read_number(os.path.join(game.cgroup or "", "pids.max"))
        return f"a new thread was refused at TasksMax={limit or 'max'}"

    def wait_game(self, game):
        rc = game.proc.wait()
        game.exited.set()
        try:
            self.close_network(game)
        except Exception as e:
            self.events.write("network_cleanup_failed", cart=game.cart, detail=str(e)[:300])
        # bwrap killed by itself leaves its jail running: the rest of its
        # process group, which the jail is in. Empty when the game ended.
        try:
            os.killpg(game.pid, signal.SIGKILL)
        except OSError:
            pass
        game.jail.release()  # its Wayland socket goes with it
        if getattr(game, "ra_thread", None) is not None:
            game.ra_thread.join(1.0)
        Supervisor._cleanup_moonlight_launch(game)
        # The control pipe: to_game and close_window write it under the
        # lock, so it's taken from them under the lock, and closed after.
        # Closed while one of them had it, the S, R or Q would go to a
        # closed fd, or to whatever reused its number.
        with self.lock:
            ctl_w, game.ctl_w = game.ctl_w, None
        if ctl_w is not None:
            try:
                os.close(ctl_w)
            except OSError:
                pass
        # Its last lines read, and its frames in .frames, before terminated
        # goes out: the jail has gone, so the heartbeat's end is moments away.
        if game.hb_thread is not None:
            game.hb_thread.join(1.0)
        # Its playtime ends with it, not after the sync below.
        with self.lock:
            self.add_playtime(game, self.behind(game))
        # What it saved as it quit, synced before terminated says it's over
        # (the old runner's last fsync was the game's own exit). A card
        # that takes longer than --save-sync-wait doesn't hold the console:
        # the sync goes on, and the game is over. Meanwhile it's still
        # self.game, but gone (game.exited): the watchdog, a quit's timer
        # and kill_game leave it be, so a game that quit on its own isn't
        # a hang, nor a Close game it obeyed a quit_timeout.
        t0 = time.monotonic()
        for t in (game.save_thread, game.sync_thread):
            if t is not None:
                t.join(max(0.0, self.args.save_sync_wait - (time.monotonic() - t0)))
        if any(t is not None and t.is_alive() for t in (game.save_thread, game.sync_thread)):
            self.events.write("save_sync_late", cart=game.cart, game=game.game_id,
                              waited=round(time.monotonic() - t0, 3),
                              progress=game.saves.sync_progress() if game.saves else None)
        self.read_oom_kills(game)
        self.read_mem_peak(game)
        self.read_tasks(game, ended=True)
        self.finish_game_scope(game, rc)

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

    def classify_stream_disconnect(self, game, rc, reason, detail=None):
        """Classify Moonlight stream exit into (stream_disconnect_reason, reconnectable).

        Returns (None, False) for real supervisor/signal/crash failures so they
        continue to count toward consecutive failures instead of being masked
        as reconnectable network drops.
        """
        # 1. Clean player exit.
        if reason in ("quit", "cancelled", "force_quit"):
            return "clean_disconnect", False

        # 2. Supervisor/signal failures BEFORE any log substring matching.
        if reason in ("oom", "hang", "tasks_max", "quit_timeout", "launch_timeout"):
            return None, False
        if rc is not None and (rc < 0 or rc > 128):
            return None, False

        log = ""
        try:
            with open(game.log_path, errors="replace") as logf:
                log = logf.read()[-20000:].lower()
        except OSError:
            pass
        detail_low = (detail or "").lower()
        combined = f"{detail_low}\n{log}"

        # 3. Explicit decoder failure phrases ONLY (never bare decoder names like
        #    'rkmpp' or 'v4l2_dec' which appear in every normal ROCK 5C / Pi 5 log).
        if any(k in combined for k in (
            "unable to initialize video decoder",
            "failed to initialize video decoder",
            "no working decoder",
            "no video decoder",
            "decoder init failed",
            "decoder_init_failed",
            "failed to open decoder",
            "codec init failed",
            "hardware decoder failed",
            "avcodec_open2 failed",
        )):
            return "decoder_init_failed", False

        # 4. Explicit remote-closed phrases or clean exit rc == 0.
        if rc == 0 or reason == "exited" or any(k in combined for k in (
            "terminated by host",
            "app exited",
            "remote closed",
            "session ended by host",
            "host ended",
            "stream terminated normally",
            "ml_error_graceful_termination",
        )):
            return "remote_closed", False

        # 5. Explicit network termination phrases (never routine handshake tokens
        #    like 'rtsp', 'enet', 'timed out', or 'disconnected').
        if any(k in combined for k in (
            "connection terminated",
            "enet_event_type_disconnect",
            "host did not respond",
            "connection lost",
            "network lost",
            "server unexpectedly closed",
            "peer connection lost",
            "rtsp connection lost",
            "peer reset",
            "network is unreachable",
            "network unreachable",
        )):
            return "network_lost", True

        # 6. Explicit host-unreachable phrases.
        if any(k in combined for k in (
            "connection refused",
            "host unreachable",
            "no route to host",
            "host is down",
            "did not wake",
            "failed to connect to",
            "timed out connecting",
        )):
            return "host_unreachable", True

        # 7. Unknown non-zero exits (crashes, bad argv, wrapper config errors)
        #    stay real failures and count toward consecutive failures.
        return None, False

    def get_stream_diagnostics(self):
        """Return redacted last-session stream disconnect diagnostics."""
        diag = getattr(self, "last_stream_disconnect", None)
        if not diag:
            return None
        return moonlight.redact(diag, redact_hosts=True)

    def game_ended(self, game, rc):
        """The end of a launch: its count, its record, terminated, and then
        idle or a restart's relaunch. rc is bwrap's, or None for a launch
        killed while it waited for its pads, which never started."""
        with self.lock:
            if getattr(game, "reaped", False):
                return
            game.reaped = True
            game.scope_cleanup_error = None
            Supervisor._cleanup_moonlight_launch(game)
            reason, detail = game.kill_reason, game.kill_detail
            if not reason:
                reason, detail = self.classify_exit(game, rc)
            reason, detail, after = self.tasks_reason(game, reason, detail)
            is_stream = (
                getattr(game, "network_mode", None) == "lan_stream"
                or (game.man is not None and getattr(game.man, "runtime", None) == "couchmix-moonlight")
            )
            stream_fields = {}
            stream_non_failure = False
            if is_stream:
                disc_reason, reconnectable = self.classify_stream_disconnect(game, rc, reason, detail)
                game.stream_disconnect_reason = disc_reason
                host_obj = getattr(game, "moonlight_host", None) or {}
                rec_src = ((self.library.games.get(game.game_id) or {}).get("source") or {}) if game.game_id else {}
                host_name = host_obj.get("name") or rec_src.get("host_name") or ""
                host_uuid = host_obj.get("uuid") or rec_src.get("host_uuid") or ""
                self.last_stream_disconnect = moonlight.redact({
                    "game_id": game.game_id,
                    "host_uuid": host_uuid,
                    "host_name": host_name,
                    "reason": disc_reason or reason,
                    "reconnectable": reconnectable,
                    "detail": detail,
                    "at": time.time(),
                }, redact_hosts=True)
                stream_fields = {
                    "stream_disconnect_reason": disc_reason,
                    "reconnectable": reconnectable,
                    "host_name": host_name,
                    "game_id": game.game_id,
                }
                # Unexpected network drops and normal stream exits must NOT increment crash failures.
                if disc_reason in ("clean_disconnect", "remote_closed", "network_lost", "host_unreachable"):
                    stream_non_failure = True

            normal = reason in ("exited", "quit")
            # A cart the runner refuses outright will never run here, so it
            # isn't a failure to count: it's unplayable, with the reason.
            # Nor is a jail bwrap couldn't build: that's the console's
            # trouble, and the same game plays once it's put right.
            unplayable = reason in store.UNPLAYABLE_REASONS
            if normal and game.first_frame is not None:
                self.failures.pop(game.cart, None)  # a launch that worked
            elif (not normal and not unplayable and not stream_non_failure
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
                                    **stream_fields,
                                    consecutive_failures=self.failures.get(game.cart, 0))
            if game.game_id:
                self.library.record_run(game.game_id, game.started_wall, ran_s, reason, detail, rc,
                                        game.mem_peak, tasks_peak=game.tasks_peak)
            if self.game is game:
                self.game = None
            if game.paused and (self.args.pause == "sigstop" or game.sigstop_fallback):
                self.mute_rumble(False)
            self.write_pidfile()
            self.broadcast({"event": "terminated", "cart": rec["cart"], "game": game.game_id,
                            "reason": reason, "detail": detail, "restart": game.restart, **stream_fields})
            if game.restart and self.relaunch(game):
                return
            if game.game_id is None and not self.library.closing:
                threading.Thread(
                    target=dev_install.retire_pending,
                    args=(self.args.dev_trees,),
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

    def relaunch(self, game):
        """The second half of a restart: the same launch again, for the
        same profile, with no wait for pads: couchmix-input kept the game's
        through the restart. A refusal is said like any other, and the
        caller goes back to idle."""
        r = self.launch(**game.spec, relaunch=True, async_prepare=True)
        if r.get("ok"):
            return True
        self.events.write("restart_failed", cart=game.cart, game=game.game_id, result=r)
        if not r.get("reason"):  # launch() said nothing to the clients
            self.broadcast({"event": "rejected", "cart": game.cart, "game": game.game_id,
                            "reason": "restart_failed", "detail": r.get("error")})
        return False

    # ── playtime (milestone 016) ──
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
            # nothing left to signal. Not a hang, a quit_timeout or a force
            # quit, which would count against it.
            return
        game.kill_reason, game.kill_detail = reason, detail
        if not game.network_cancel.is_set():
            game.network_cancel.set()
            threading.Thread(
                target=self.close_network, args=(game,), daemon=True
            ).start()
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
                self.reply_preparation(
                    game, {"ok": True, "pid": None, "unit": None, "ended": reason}
                )
                self.game_ended(game, None)
            return
        capture = reason in ("quit_timeout", "hang", "launch_timeout", "tasks_max") or (
            reason in ("cancelled", "quit") and sig == signal.SIGKILL
        )
        if sig == signal.SIGTERM and game.term_at is None:
            game.term_at = time.monotonic()
        # A game closed already is closing: a second quit (the power button
        # during Close game, B on a restart's starting screen) lets it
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
            if game.paused and sig != signal.SIGKILL and (self.args.pause == "sigstop" or game.sigstop_fallback):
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
        return {"diagnostics": captured,
                "threads": captured.get("threads") if captured else None}

    def close_window(self, game):
        """A quit (Close game, a restart, a cancel) for a game with no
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
            game.sigstop_fallback = False
            self.to_game(game, signal.SIGSTOP if self.args.pause == "sigstop" else signal.SIGUSR1)
            game.paused = True
            if self.args.pause == "sigstop":
                game.stopped_at = time.monotonic()
                game.paused_at = None
            else:
                game.paused_at = time.monotonic()
            played = self.behind(game)
            self.events.write("pause", mode=self.args.pause, t_press=t_press)
            self.set_state("paused")
            self.focus("couchmix-launcher")
            self.events.write("home_done", t_press=t_press, took=time.monotonic() - t0)
            # The playtime after the menu is up too: it's a record to write.
            self.add_playtime(game, played)
            # After the menu is up: scanning the input devices takes ~80 ms
            # on the Pi, and the menu matters more than a short buzz.
            if self.args.pause == "sigstop":
                self.events.write("rumble_muted", pads=self.mute_rumble(True))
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
                # would be told it's running (milestone 014's review).
                return {"ok": False, "error": f"the game is closing ({game.kill_reason})"}
            self.focus("couchmix-game")
            was_fallback = game.sigstop_fallback
            if self.args.pause == "sigstop":
                self.to_game(game, signal.SIGCONT)
            elif was_fallback:
                self.to_game(game, signal.SIGUSR2)
                self.to_game(game, signal.SIGCONT)
            else:
                self.to_game(game, signal.SIGUSR2)
            self.continued(game)
            game.paused = False
            game.paused_at = None
            game.sigstop_fallback = False
            game.suspended = False
            game.last_beat = time.monotonic()  # the watchdog restarts from now
            self.display_lost_since = None
            self.events.write("resume", mode=self.args.pause, t_press=t_press)
            self.set_state("running")
            self.front(game)
            if self.args.pause == "sigstop" or was_fallback:
                self.mute_rumble(False)
            return {"ok": True}

    def quit(self, force=False):
        with self.lock:
            if not self.game:
                return {"ok": False, "error": "no game"}
            game = self.game
            if game.exited.is_set() and game.scope_cleanup_error:
                # Retry only the unconfirmed scope. The process and saves already ended.
                game.restart = False  # Quit also cancels a restart waiting for cleanup.
                if not game.scope_retrying and not game.reaped:
                    game.scope_cleanup_error = None
                    rc = game.exit_rc if game.exit_rc is not None else game.proc.returncode
                    game.waiter = threading.Thread(target=self.finish_game_scope,
                                                   args=(game, rc), daemon=True)
                    game.waiter.start()
                return {"ok": True, "within_s": self.scope_cleanup_within()}
            # Launching with no first frame yet (a restart's old game has had
            # one): the player gave up waiting.
            if (not force and self.state == "launching" and game.first_frame is None
                    and game.kill_reason in (None, "cancelled")):
                return self.cancel(game)
            self.game.restart = False  # quit wins over a restart under way
            if self.game.kill_reason == "oom":
                # Already SIGKILLed over its GPU driver memory: keep why.
                return {"ok": True} if force else {"ok": True, "within_s": self.quit_within(game)}
            if self.game.kill_reason == "tasks_max":
                # Already on its way out, and that's why it ended: Force
                # quit only hurries it.
                if force:
                    self.game.kill_by = None
                    self.kill_game("tasks_max", self.game.kill_detail)
                    return {"ok": True}
                return {"ok": True, "within_s": self.quit_within(game)}
            if force:
                self.kill_game("force_quit", "force quit from the Home menu")
                return {"ok": True}
            self.kill_game("quit", None, signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
            return {"ok": True, "within_s": self.quit_within(game)}

    def restart(self):
        """Quit with a save, then launch the same game again (wait_game
        does the second half). The state is launching from now on: the
        launcher shows nothing of the library in the gap, couchmix-input
        keeps the pads with the game, and the watchdog leaves the old game
        alone (its kill is under way)."""
        with self.lock:
            game = self.game
            if not game or self.state not in ("running", "paused") or game.kill_reason:
                return {"ok": False, "error": f"no game to restart (state {self.state})"}
            game.restart = True
            self.events.write("restart", cart=game.cart, game=game.game_id, state=self.state)
            self.kill_game("quit", None, signal.SIGTERM)
            later(self.args.quit_grace, self._quit_timeout, game)
            played = self.behind(game)
            self.set_state("launching")
            self.add_playtime(game, played)
            reply = {"ok": True}
            if game.game_id is None:
                path = self.dev_cart_path(game.cart)
                try:
                    if path and not os.path.isdir(path):
                        reply.update(preparing=True, prepare_within_s=DEV_PREPARE_SECONDS)
                except OSError:
                    pass  # relaunch reports a missing cart in the usual way
            return reply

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
        play on without SDL's audio thread (milestone 011); and the limit
        has room for several times what any game uses, so it's in trouble. End it now, with the reason, not at
        the launch deadline or the heartbeat's as a hang. SIGTERM first, so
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
        if g and g.unit and g.game_pid and t >= g.gpu_check_at:
            g.gpu_check_at = t + 1.0
            kernel_gpu = panthor_kernel_bytes(g.game_pid, self.proc_root)
        with self.lock:
            t0 = time.monotonic() if now is None else now
            game = self.game
            if game and game.preparing and t0 > game.prepare_deadline:
                prep_msg = (
                    "preparing the stream took too long"
                    if getattr(game, "moonlight_host", None)
                    else "preparing the dev cart took too long"
                )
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
            if game and game.network_starting and not game.kill_reason:
                return  # namespace and DNS setup have their own deadlines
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
                # Loads whose bytes move (wc_init's, or the first
                # frame's) hold it off, up to --load-deadline.
                moving_load = (game.in_load and game.last_beat is not None
                               and now - game.last_beat <= a.heartbeat_deadline)
                limit = max(a.launch_deadline, a.load_deadline) if moving_load else a.launch_deadline
                if moving_load and now - game.started > limit:
                    detail = f"no frame within {limit}s; still loading (--load-deadline {a.load_deadline}s)"
                    self.kill_game("launch_timeout", self.load_stopped(game, detail))
                elif not display_lost and now - effective_started > limit:
                    detail = f"no frame within {limit}s"
                    self.kill_game("launch_timeout", self.load_stopped(game, detail))
            elif (self.state == "paused" and a.pause == "coop" and not game.suspended
                  and not game.sigstop_fallback and not game.kill_reason
                  and game.paused_at is not None and now - game.paused_at >= a.coop_pause_fallback):
                self.to_game(game, signal.SIGSTOP)
                game.sigstop_fallback = True
                game.stopped_at = now
                pads = self.mute_rumble(True)
                self.events.write("pause_fallback", cart=game.cart, game=game.game_id,
                                  mode="sigstop", waited=round(now - game.paused_at, 4), pads=pads)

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
                                "couchmix-game-*.scope", "couchmix-network-*.scope"],
                               capture_output=True, text=True)
            units = [line.split()[0] for line in r.stdout.splitlines() if line.split()]
            for unit in sorted(units, key=lambda u: not u.startswith("couchmix-network-")):
                self.events.write("reap_stale", unit=unit)
                if unit.startswith("couchmix-network-"):
                    subprocess.run(["systemctl", "--user", "kill", "--kill-whom=all",
                                    "--signal=SIGKILL", unit], capture_output=True)
                subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        try:
            # bwrap's pid, its unit, the game's pid, the jail's first
            # process, and their start_ticks (see write_pidfile).
            with open(self.pidfile()) as pf:
                f = pf.read().split()
            pid = int(f[0])
            game_pid = int(f[2]) if len(f) > 2 else 0
            jail_pid = int(f[3]) if len(f) > 3 else 0
            pid_ticks = int(f[4]) if len(f) > 4 else 0
            game_ticks = int(f[5]) if len(f) > 5 else 0
            jail_ticks = int(f[6]) if len(f) > 6 else 0

            pgrp_ok = not self._pgrp_reused(pid, pid_ticks)
            game_ok = self._stale_pid_alive(game_pid, game_ticks) if game_pid else False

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
            if isinstance(v, str):
                if not v or "\0" in v or len(v) > 256:
                    return None, "pad key must be a non-empty string"
                slots[slot_key] = {"key": v, "connected": True}
            elif isinstance(v, dict):
                pkey = v.get("key")
                if not isinstance(pkey, str) or not pkey or "\0" in pkey or len(pkey) > 256:
                    return None, "pad key must be a non-empty string"
                slots[slot_key] = {"key": pkey, "connected": bool(v.get("connected", True))}
            else:
                return None, "pad entry must be a key string or object"
        return slots, None

    # ── main loop ──
    def handle(self, conn, msg):
        cmd = msg.get("cmd")
        safe_msg = moonlight.redact(streaming.redact(gog.redact(retroachievements.redact(itch.redact(msg)))))
        self.events.write("cmd", **{k: v for k, v in safe_msg.items() if k != "t"}, t_client=msg.get("t"))
        if cmd == "list":
            try:
                entries = os.listdir(self.args.carts)
            except FileNotFoundError:
                return {"ok": True, "carts": [], "failures": self.failures}
            carts = []
            for c in sorted(entries):
                p = self.dev_cart_path(c)
                if not p:
                    continue
                if c.endswith(".cmx") and os.path.isfile(p):
                    carts.append(c)
                elif os.path.isdir(p):
                    mp = os.path.join(p, "manifest.json")
                    if not os.path.islink(mp) and os.path.isfile(mp):
                        carts.append(c)
            return {"ok": True, "carts": carts, "failures": self.failures}
        if cmd == "delete_dev_cart":
            return self.delete_dev_cart(msg.get("cart"))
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
                expected_sha256=msg.get("expected_sha256"),
                expected_size=msg.get("expected_size"),
            )
        if cmd == "launch":
            return self.launch(msg.get("cart", ""), msg["args"] if "args" in msg else [],
                               game=msg.get("game"), conn=conn,
                               network_grant=msg.get("network_grant"),
                               async_prepare=msg.get("async_prepare") is True)
        if cmd == "pads_ready":
            return self.pads_ready(msg.get("pads"))
        if cmd in LIBRARY_COMMANDS:
            try:
                if cmd == "set_network" and conn is not None:
                    return self.library.cmd_set_network(
                        msg, lambda result: self.reply(conn, {**result, "reply_to": "set_network"}))
                if cmd in ASYNC_LIBRARY_COMMANDS and conn is not None:
                    return getattr(self.library, "cmd_" + cmd)(
                        msg, reply=lambda result, _c=cmd: self.reply(conn, {**result, "reply_to": _c}))
                return getattr(self.library, "cmd_" + cmd)(msg)
            except OSError as e:
                # A full or failing disk is an answer, not a supervisor crash.
                self.events.write("library_error", cmd=cmd, error=str(e))
                return {"ok": False, "error": "disk_error", "detail": str(e)}
        if cmd == "home":
            return self.home(msg.get("t"))
        if cmd == "resume":
            return self.resume(msg.get("t"))
        if cmd in ("quit", "stop", "cancel_launch"):
            return self.quit(force=False)
        if cmd == "force_quit":
            return self.quit(force=True)
        if cmd == "restart":
            return self.restart()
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
                "cart": g.cart if g else None,
                "game": g.game_id if g else None,
                "pid": g.pid if g else None,
                "pause_mode": self.args.pause,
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
                "last_stream_disconnect": self.get_stream_diagnostics(),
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
        if cmd == "mark":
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
        if cmd == "set_pause_mode":  # lets the bench compare modes
            if self.game:
                return {"ok": False, "error": "a game is running"}
            if msg.get("mode") not in ("sigstop", "coop"):
                return {"ok": False, "error": "mode must be sigstop or coop"}
            self.args.pause = msg["mode"]
            return {"ok": True, "pause_mode": self.args.pause}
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
            self.reap_stale()
            # Snapshot before accepting commands, so no current preparation can
            # enter this list. Cleaning a crashed worker's large tree stays off
            # the loop just like cleaning a retired tree after a successful swap.
            stale = dev_install.stale_preparations(self.args.dev_trees, carts_dir=self.args.carts)
            recoveries = dev_install.retirement_snapshot(self.args.dev_trees)
            if stale or os.path.isdir(self.args.dev_trees):
                threading.Thread(target=self.remove_dev_preparations, args=(stale, recoveries), daemon=True).start()
            with self.lock:
                self.library.reap_stale_worker()
                self.library.reconcile()
                self.load_failures()
            # What reconcile repaired, and the launches load_failures counted,
            # are on disk before anyone is answered.
            self.library.writer.flush()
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
                   help="saves, under <profile id>/; never touched by uninstall or remove")
    p.add_argument("--profile", default="default", type=profile_id,
                   help="the first profile's id, from before there were profiles (milestone 017): "
                        "made Player 1 when there's no profiles.json, and a record from milestone "
                        "016's play history is its")
    p.add_argument("--profiles", default=None,
                   help="the profiles and the active one (default: profiles.json beside --saves)")
    p.add_argument("--accounts", default=None,
                   help="per-profile online account tokens (default: ~/.local/share/couchmix/accounts)")
    p.add_argument("--itch-client-id", default=os.environ.get("COUCHMIX_ITCH_CLIENT_ID")
                   or os.environ.get("ITCH_CLIENT_ID") or "",
                   help="itch.io OAuth application client_id")
    p.add_argument("--itch-allow-web", action="store_true",
                   help="enable Phase 2 HTML5 web uploads via couchmix-web")
    p.add_argument("--itch-curation-index", default=os.environ.get("COUCHMIX_ITCH_CURATION_INDEX") or curation.BUNDLED_INDEX,
                   help="path to Ed25519-signed curation metadata JSON (Phase 2)")
    p.add_argument("--itch-curation-pubkey", default=os.environ.get("COUCHMIX_ITCH_CURATION_PUBKEY") or curation.PUBLIC_KEY,
                   help="base64-encoded 32-byte Ed25519 public key for --itch-curation-index")
    p.add_argument("--fetch-python", default=sys.executable or "python3")
    p.add_argument("--fetch-cpu-weight", type=int, default=20)
    p.add_argument("--fetch-memory-max", default="512M")
    p.add_argument("--download-stall", type=float, default=30.0,
                   help="seconds without progress (DNS included) before a download gives up")
    p.add_argument("--download-reserve", default="256M",
                   help="free space a download must leave for saves and logs")
    p.add_argument("--bwrap", default="bwrap", help="bubblewrap, which builds each game's jail")
    p.add_argument("--dev-trees", default=None,
                   help="where dev carts are unpacked to run (default: dev-trees beside --carts)")
    p.add_argument("--runner-arg", action="append", default=[], choices=["--fullscreen"],
                   help="--runner-arg=--fullscreen: games' SDL2 windows fullscreen")
    p.add_argument("--game-env", action="append", default=[], help="KEY=VALUE for the game")
    p.add_argument("--video-driver", default="wayland" if os.environ.get("WAYLAND_DISPLAY") else "",
                   help="SDL video driver for games (default: wayland when WAYLAND_DISPLAY is set)")
    p.add_argument("--pause", choices=["sigstop", "coop"], default="coop")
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
    p.add_argument("--memory-max", default="auto",
                   help="each game scope's memory limit, or 'auto' to scale from MemTotal up to 3.5 GiB "
                        "(ignored with --no-scope)")
    p.add_argument("--vram-budget", default="auto",
                   help="Vulkan heap budget advertised via COUCHMIX_VRAM_BUDGET: 'auto' clamps advertised "
                        "Vulkan heaps to min(MemoryMax/2, 1.5 GiB); '0' disables clamping")
    p.add_argument("--oom-score-adj", type=int, default=300,
                   help="oom_score_adj written to /proc/<pid>/oom_score_adj for game processes (0 leaves "
                        "unchanged)")
    p.add_argument("--max-cart-bytes", default=None,
                   help="the largest cart to download or launch (default: the validator's, "
                        f"{validate.CAPS['cart_bytes'] >> 30}G)")
    p.add_argument("--max-entry-bytes", default=None,
                   help="the largest file in a cart (default: the validator's, "
                        f"{validate.CAPS['entry_bytes'] >> 20}M; the bench's big_loads check loads 600 MiB "
                        "with 600M)")
    p.add_argument("--tasks-max", type=int, default=64,
                   help="each game scope's TasksMax, bwrap and its jail included: room for several "
                        "times what a game uses (milestone 011 measured them)")
    p.add_argument("--game-cpu-weight", type=int, default=50)
    p.add_argument("--heartbeat-deadline", type=heartbeat_deadline, default=2.0)
    p.add_argument("--launch-deadline", type=float, default=15.0)
    p.add_argument("--warmup", type=float, default=10.0,
                   help="seconds after the first frame during which the launch deadline still applies")
    p.add_argument("--quit-grace", type=float, default=3.0)
    p.add_argument("--save-sync-wait", type=float, default=5.0,
                   help="the longest a game's end waits for its last save to be synced before terminated")
    p.add_argument("--load-deadline", type=float, default=30.0,
                   help="the longest a game may go without a frame while its loads' bytes move: past it, "
                        "a hang; a quit waits for a load no longer (milestone 019)")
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
    p.add_argument("--moonlight-wol-timeout", type=float, default=moonlight.WOL_TIMEOUT_S, help=argparse.SUPPRESS)
    p.add_argument("--system-socket", default=None, help=argparse.SUPPRESS)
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
    if args.dev_trees is None:
        args.dev_trees = os.path.join(os.path.dirname(os.path.abspath(args.carts)), "dev-trees")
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
            game = sup.game
            if sup.game and sup.game.preparing:
                sup.game.prepare_cancel.set()
            for prep in list(sup.dev_prepares.values()):
                prep["cancel"].set()
            sup.dev_prepares.clear()
            if sup.game:  # the next supervisor stops it: its playtime ends here
                sup.add_playtime(sup.game, sup.behind(sup.game))
        if game:
            sup.close_network(game)
        sup.library.stop_lan_drop()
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
