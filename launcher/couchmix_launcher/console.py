"""The launcher's logic, without Qt: what's on screen, what each press does,
and what goes to the supervisor, couchmix-input and couchmix-bt.

Console is the launcher's behaviour minus the drawing. The Qt side (backend.py) feeds it socket messages and presses and
reads its view methods (tiles(), page_view(), ...) after each one; QML only
draws those and animates between them. So everything a press can do is
testable here with fake sockets (tests/test_console.py).

Sockets are any objects with send(**msg) -> bool and an `up` attribute.
timer(seconds, fn) runs fn later; every timer callback checks it still
applies, so nothing ever needs cancelling.

Screens (while no game is in front, or one is suspended): home, all
(All games), game (Game info), add, pairing, settings (milestone 014).
Home is one row: the suspended game first, then the library's games,
recently played first, and dev carts, up to HOME_MAX; then All games. Up from the row is the top bar, the profile's avatar, library shortcut,
and Settings gear. A on a game plays it (or resumes it, or downloads it,
or opens Game info when it can't be played); Options (Start on the pad:
+, Menu, Options) opens a menu beside it. Over the screens: that menu, a
confirm dialog (Delete, Clear save data, whether a game may use the
network, before its first Play, or whether to close the suspended game to
play another), a BlueZ prompt, or the power menu (the Pi's power button).
Every dialog has two buttons, the action at the left and Cancel at the
right, and a focus: left and right move it, A presses the focused one, B
cancels (milestone 015).

Home during a game suspends it (the supervisor pauses it) and shows home,
the game's tile first and focused; A on it, or Home again, resumes, and
its Options menu has Close game. look() says what the window shows:
"content" (the screens), "launching" (a game that's slow to start: its
name and a moving bar) or "clear" (nothing, while a game starts or is in
front).

Pads pair on the pairing screen and nowhere else (milestone 012), as on a
Switch: while it's up couchmix-bt pairs every pad put in pairing mode, and
each shows up with its player number. It stays until the player closes it
(B, or Done). It opens by itself when no controller has been connected for
NO_PAD_GRACE_S: at start, when the last pad sleeps or is forgotten, and
over a game whose last pad dropped (the supervisor has paused it; closing
the screen goes back to home, with the game suspended). Mid-game a pad
silent for about 5 s counts as gone, without waiting for the kernel to drop
it (milestone 015).

Settings > Controllers > Change player order is a screen of its own
(order): A on each pad in turn numbers them, and couchmix-input takes the
order (set_slots), which reaches games through the supervisor's sticky
slots from their next start. A on a connected pad's row there offers Test
(padtest, milestone 016): its buttons, sticks and triggers live, from
couchmix-input's test_pad stream. Every press is only shown; holding B for
2 s leaves, and the triggers drive its motors (milestone 018).

With nobody pressing anything over the screens, the screen dims, then goes
off (milestone 016; sleep, check_sleep). The press that wakes it does
nothing else. B on the starting screen cancels a slow launch.

Profiles (milestone 017): the supervisor keeps them and the active one, and
saves, playtime and the library's recent order are the active profile's.
The top bar's avatar is the active profile's; A on it opens the profile
pane (pmenu) to edit the active player, manage linked accounts or change
profiles. Adding a player opens the name and avatar form (profile). Choosing another profile with a game suspended
asks to close it first. With two or more profiles, Who's playing (whos)
comes up at boot and when the screen wakes from off. With one profile it
never does, and nothing else asks anything.

Wi-Fi and the first-time setup (milestone 018) are netsetup.py's, mixed in:
Settings > Network, the password keyboard (wifipass), the join screen
(wifijoin), and the setup's own steps (setupwifi, setuptv) around the
pairing screen and the profile form.

Developer mode (milestone 020) is devmode.py's, mixed in too: A pressed 7
times on Settings > About's version line opens its screen (devmode). And
the time zone (decided 2026-10-08) is timezone.py's: Settings > Time zone,
its region and city pickers, and the zone on the setup's last step.
"""

import json
import math
import os
import stat
import tempfile
import time

from . import catalog_ui
from . import covers
from . import itch_ui
from . import library_ui as lib
from . import devmode
from . import moonlight_ui
from . import netsetup
from . import osk
from . import profiles as prof
from . import timezone
from . import wave34_ui
from .theme import room_theme

GAME_FRONT = ("launching", "running")
SCREENS = ("content",)  # the looks with something to choose on them
STATE_WAIT_S = 1.5  # show the library without a supervisor after this
# A launch shows the starting screen once it has taken LAUNCH_SHOW_S: most
# carts are in front sooner (0.5-0.9 s on the Pi), a Godot one takes 9 s.
# And from LAUNCH_SLOW_S, a line that some games take a while.
LAUNCH_SHOW_S = 1.0
LAUNCH_SLOW_S = 5.0
# No controller connected for this long opens the pairing screen: long
# enough that a pad reconnecting after a launcher restart or a brief drop
# doesn't flash it up.
NO_PAD_GRACE_S = 3.0
# Mid-game, a pad silent this long after couchmix-input says so (0.5 s into
# the silence) counts as gone: the pairing screen comes about 5 s after the
# pad went quiet, without waiting for the kernel to drop the link. The
# 8BitDo's own stalls, up to 3.5 s, ride under it (milestone 015).
SILENT_GONE_S = 4.5
PAIR_RSSI_MIN = -85  # the pairing screen's cutoff: a pad across the street, not across the room
PAIR_RETRY_S = 5.0  # a session couchmix-bt refused or ended is asked for again this often
POWER_PAUSE_S = 3.0  # the power button over a game: the pause it asks for has this long to come
# The Pi's power button reaches the launcher twice: from its evdev node
# (power.py) and, 4-7 ms later, from labwc as a key (libinput takes the
# button for a keyboard). A press by the other way this soon after, with no
# other press between, is the same press (milestone 013).
POWER_ECHO_S = 0.5
ADD_TIMEOUT_S = 10.0  # no reply to "add" by then: say so
TOAST_QUEUE = 4  # toasts waiting beyond this drop the oldest
TOASTS_KEPT = 100  # toasts_said keeps the latest: the launcher runs for weeks
# Home's row: this many games, then All games (a Switch shows twelve).
HOME_MAX = 12
COLS = 6  # All games' columns (qml/AllGames.qml lays out the same)
BAR = ("library", "avatar", "gear")  # the top bar's buttons, left to right
# The avatar the mockups draw, for a supervisor from before profiles.
PROFILE_INITIAL = "C"
WHOS_TITLE = "Who's playing?"
# What the supervisor's refusals of a profile change mean (milestone 017).
PROFILE_ERRORS = {"bad_name": "That name can't be used. Try another.",
                  "name_taken": "Another profile has that name.",
                  "too_many": f"There can be {prof.MAX} profiles at most.",
                  "no_such_profile": "That profile isn't there anymore.",
                  "last_profile": "The last profile can't be deleted."}
ROOM_BACKGROUNDS = {"auto": "Automatic", "dawn": "Dawn", "midday": "Midday",
                    "golden-hour": "Golden hour", "dusk": "Dusk", "late-night": "Late night"}
NOT_ANSWERING = "The console isn't answering. Try again in a moment."

REASONS = {
    "hang": "stopped responding",
    "launch_timeout": "took too long to start",
    "oom": "ran out of memory",
    "tasks_max": "tried to run more threads than this console allows",
    "trap": "crashed",
    "crashed": "crashed",
    "load_failed": "could not be loaded",
    "force_quit": "was force quit",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "is not a valid cartridge",
    "cart_too_large": "is too large",
    "memory_over_budget": "needs more memory than this console allows",
    "repeated_failures": "keeps failing, so it was blocked",
    "format_unsupported": "is in a cartridge format this console doesn't play",
    "runtime_unsupported": "was built for a different version of this console's software",
    "bad_exec": "couldn't be started: its cartridge doesn't say how",
    "bad_env": "asks for settings this console doesn't allow",
    "bad_elf": "isn't built for this console",
    "static_binary": "is built in a way this console doesn't run",
    "no_present": "draws its picture in a way this console doesn't support",
    "bad_tree": "has files in it that this console doesn't accept",
    "save_too_large": "needs more save space than it's allowed",
    "cache_too_large": "used more of the console's storage than it's allowed",
    "missing_library": "needs software this console doesn't have",
    "jail_failed": "couldn't be started: the console couldn't set up its sandbox",
    "not_installed": "isn't installed",
    "needs_data": "needs game files before it can start",
    "cart_changed": "changed on disk since it was installed, so it wasn't started",
    "unplayable": "can't be played on this console",
    "disk_error": "couldn't be started: the console couldn't read its storage",
    "restart_failed": "couldn't be started again",
    "cancelled": "was cancelled",
    "host_unreachable": "couldn't reach your PC",
    "host_not_paired": "is on a PC that isn't paired anymore",
    "cert_mismatch": "couldn't verify your PC's security certificate",
    "moonlight_offline": "couldn't connect because your PC is offline",
}
# How a game ended that needs no toast: the player chose it.
QUIET_ENDS = ("quit", "exited", "cancelled")

# Hints: only what applies here, A rightmost, as on the pad. Start is the
# Options button (+ on a Nintendo pad, Menu on an Xbox pad, Options on a
# PlayStation pad, Start on any other: couchmix-input's "start").
HINTS = {
    "game": [("B", "Back"), ("A", "Select")],
    "game_none": [("B", "Back")],
    "add": [("B", "Cancel"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"), ("Start", "Add"),
            ("A", "Type")],
    "pairing": [("B", "Done")],
    "order": [("B", "Back")],
    "order_done": [("B", "Back"), ("A", "Done")],
    # The test screen draws its own: Hold B to leave, with a ring.
    "padtest": [],
    "whos": [("A", "Select")],
    "options": [("B", "Back"), ("A", "Select")],
    "picker": [("B", "Back"), ("A", "Select")],
}
# The hints name buttons as an Xbox pad does. couchmix-input follows a
# Nintendo pad's labels for the face buttons (A confirms on both), so only
# the shoulders and Start differ there; a PlayStation pad's are symbols.
# The names follow the pad pressed last. "≡" is the Menu and Options
# buttons' three lines (Glyph.qml draws them).
GLYPHS = {"playstation": {"A": "×", "B": "○", "X": "□", "Y": "△", "LB/RB": "L1/R1", "Start": "≡",
                          "Home": "PS"},
          "xbox": {"Start": "≡"},
          "nintendo": {"LB/RB": "L/R", "Start": "+"}}

PAIR_TITLE = "Connect a controller"
PAIR_LINE = "Press a button on a paired controller, or hold the pairing button on a new one."
# Pads listed on the pairing screen: as many as fit at 1080p under its
# line and above its Done (qml/Pairing.qml).
PAIR_ROWS = 5
ORDER_TITLE = "Change player order"
ORDER_LINE = "Press A on each controller in the order you want them."
# Under it while a game is suspended: that game keeps the order it started
# with until it's started again (the supervisor's sticky slots).
ORDER_LATER = "The suspended game keeps its order until it's started again."
MAX_PLAYERS = 4  # couchmix-input's slots

# Milestone 006: Settings, the power menu and the library's place, with
# couchmix-system (system/ at the repo root) behind the first two.
LOW_STORAGE = 1 << 30  # under this free: a warning in Settings, and a toast once
PLACE_SAVE_S = 0.3  # the library's place is written this long after it last moved
POWER_GIVE_UP_S = 60.0  # "Restarting..." and still here: it isn't happening
# A TV goes dark for a few seconds while it takes a new mode, and a second
# A pressed into the dark would keep a mode nobody has seen: Keep counts
# only from this long after the dialog came up (Go back always does).
KEEP_AFTER_S = 2.0
NO_SYSTEM = "The console's system service isn't running, so this isn't available right now."
# Settings, as the milestone 014 mockup draws it: these sections at the
# left, the focused one's settings at the right.
SECTIONS = [("display", "Display"), ("sound", "Sound"), ("controllers", "Controllers"), ("network", "Network"),
            ("moonlight", "PC Streaming"), ("storage", "Storage"), ("timezone", "Time zone"), ("about", "About"),
            ("power", "Power")]
# Rows in view at once, where a list can run long: it scrolls past them.
PICKER_SHOWN = 7  # the TV's modes, in their picker (a TV can offer 44)
PADS_SHOWN = 4  # the pads in Controllers, under Pair a controller and Change player order
POWER_MENU = [("Restart", "reboot"), ("Shut down", "poweroff"), ("Cancel", "cancel")]
POWER_CANCEL = 2  # the menu opens on Cancel
POWER_HINTS = [("B", "Cancel"), ("A", "Select")]
# A dialog's focus starts on its action, except where the action can't be
# taken back: then on Cancel, and A takes a move left first (milestone 015;
# Restart and Shut down since milestone 012). Forget is one: the pad has to
# be paired again.
DESTRUCTIVE = ("remove", "clear_save", "forget", "itch_unlink", "ra_unlink", "gog_unlink",
               "ml_unpair", "ml_unpin", "delete_profile", "forget_net", "discard_download", "devmode_off")
POWER_WORDS = {"reboot": ("Restart", "Restarting..."), "poweroff": ("Shut down", "Shutting down...")}
# The hints on a Settings row whose A isn't Select, by what the row does.
SETTING_HINTS = {"volume": [("B", "Back"), ("←→", "Volume")], "forget": [("B", "Back"), ("A", "Forget")],
                 "test": [("B", "Back"), ("A", "Test")]}
NO_BT = "Bluetooth isn't running, so pairing and forgetting don't work right now."

# Milestone 016: with nobody pressing anything, the screen dims, then goes
# off (couchmix-system turns the output off, and the TV can sleep). Only
# over the screens: never over a game that's playing; a suspended one
# counts as idle. Settings > Display's "Screen off after", kept by
# couchmix-system in settings.json; 0 is Never.
SCREEN_OFF_CHOICES = [(300, "5 minutes"), (900, "15 minutes"), (1800, "30 minutes"), (3600, "1 hour"),
                      (0, "Never")]
SCREEN_OFF_DEFAULT = 900
DIM_FLOOR_S = 120  # dimming comes a third of the way in, but not before this
SLEEP_LEVELS = ("awake", "dim", "off")
# couchmix-system couldn't turn the output on (wlopm failed or hung): asked
# again after these, then every last one, and on a press at most every
# SCREEN_ON_PRESS_S, until it's on. Otherwise the TV stays dark with the
# launcher awake, and no press would ask again.
SCREEN_ON_RETRY_S = (2.0, 5.0, 10.0, 30.0)
SCREEN_ON_PRESS_S = 2.0
# The test screen (Settings > Controllers): the pad's buttons by position,
# named as its own labels say. Positions are SDL's: a is the bottom face
# button, b the right, x the left, y the top.
FACE_LABELS = {"nintendo": {"a": "B", "b": "A", "x": "Y", "y": "X"},
               "playstation": {"a": "×", "b": "○", "x": "□", "y": "△"}}
PAD_LABELS = {"nintendo": {"lb": "L", "rb": "R", "lt": "ZL", "rt": "ZR", "back": "−", "start": "+",
                           "guide": "Home", "ls": "L", "rs": "R"},
              "playstation": {"lb": "L1", "rb": "R1", "lt": "L2", "rt": "R2", "back": "Create", "start": "≡",
                              "guide": "PS", "ls": "L3", "rs": "R3"},
              "xbox": {"lb": "LB", "rb": "RB", "lt": "LT", "rt": "RT", "back": "View", "start": "≡",
                       "guide": "Home", "ls": "LS", "rs": "RS"},
              "generic": {"lb": "LB", "rb": "RB", "lt": "LT", "rt": "RT", "back": "Select", "start": "Start",
                          "guide": "Home", "ls": "LS", "rs": "RS"}}
TEST_TITLE = "Test controller"
# Holding B this long leaves the test screen; a tap only shows (milestone
# 018). B by its label: a Nintendo pad's bottom button, else the right one
# (SDL's positions, as pad_state names them).
TEST_HOLD_S = 2.0
BACK_POSITION = {"nintendo": "a"}


def safe(text, limit=400):
    """Text that's fine to draw: no control characters or lone surrogates
    (a manifest name can carry either), and not absurdly long."""
    text = str(text)[:limit]
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in text)


def battery_text(b):
    """couchmix-bt says a percentage, couchmix-input a level ("80%", "low")."""
    if number(b) is not None:
        return f"{int(b)}%"
    return safe(b, 20) if isinstance(b, str) else ""


def pretty_cart(name):
    stem = name[:-4] if name.endswith(".cmx") else name
    return " ".join(w.capitalize() for w in stem.replace("-", "_").split("_") if w) or name


# What comes off the sockets is checked here, where it comes in, so the rest
# can trust its types: a list that's a number, an id that's a dict or a NaN
# would otherwise raise in a view, and every refresh after it would too.

def string(v):
    """v if it's a non-empty string, else None."""
    return v if isinstance(v, str) and v else None


def number(v):
    """v if it's a finite number (not a bool), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if v == v and abs(v) != float("inf") else None


def slot_of(v):
    """A player slot: a small non-negative int, else None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 64 else None


def dicts(v):
    """The dicts in v, if v is a list."""
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def clean_download(d, gid):
    """A download event, or a record's download, with every field the views
    read of the type they expect."""
    err = d.get("error")
    return {**d, "id": gid, "state": string(d.get("state")), "got": number(d.get("got")),
            "total": number(d.get("total")), "rate": number(d.get("rate")),
            "checked": number(d.get("checked")), "to_check": number(d.get("to_check")),
            "error": err if isinstance(err, dict) else None}


def cover_view(key, rec=None):
    """Use cached itch.io cover art, packaged artwork, or procedural covers."""
    cfile = string((rec or {}).get("cover_file") or (rec or {}).get("cover_path"))
    if cfile and (cfile.startswith("file://") or os.path.isfile(cfile)):
        uri = cfile if cfile.startswith("file://") else "file://" + os.path.abspath(cfile)
        return {"image": uri, "backdrop": "", "title": "#ffffff", "bg": "#161820"}
    art = string((rec or {}).get("bundled_art"))
    if not rec and key and key.endswith(".cmx"):
        art = key[:-4].replace("_", "-")
    filename = covers.BUILTIN_ART.get(art)
    if filename:
        return {"image": "../assets/covers/" + filename, "backdrop": filename,
                "title": "#ffffff", "bg": "#161820"}
    return covers.cover(key)


class NoSocket:
    """A service that isn't there: a Console made without couchmix-system."""
    up = False

    def send(self, **msg):
        return False


def mode_of(v):
    """A display mode from couchmix-system, checked: {id, name}, the name
    as Settings says it ("1920 × 1080 at 60 Hz"), or None."""
    if not isinstance(v, dict) or not string(v.get("id")):
        return None
    w, h, hz = pixels(v.get("width")), pixels(v.get("height")), number(v.get("hz"))
    name = f"{w} × {h}" if w and h else safe(v.get("label") or v["id"], 80)
    if w and h and hz:
        name += " at " + f"{hz:.2f}".rstrip("0").rstrip(".") + " Hz"
    return {"id": safe(v["id"], 40), "name": safe(name, 80)}


def pixels(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 < v < 100000 else None


def fmt_uptime(s):
    s = number(s)
    if s is None:
        return None
    d, h, m = int(s // 86400), int(s % 86400 // 3600), int(s % 3600 // 60)
    if d:
        return f"{lib.plural(d, 'day')}, {lib.plural(h, 'hour')}"
    if h:
        return f"{lib.plural(h, 'hour')}, {lib.plural(m, 'minute')}"
    return lib.plural(m, "minute")


def focus_of(focus):
    """A kept focus as a tile's key, or None: a focus on a tile that's gone
    (Controllers, Settings) is dropped."""
    ok = (isinstance(focus, list) and 1 <= len(focus) <= 2 and all(isinstance(k, str) for k in focus)
          and focus[0] in ("game", "cart", "all"))
    return tuple(focus) if ok else None


def read_place(path):
    """What launcher-state.json keeps: home's place and the room background,
    {"focus": (...) or None, "index": n, "background": a room choice,
    "profile": the profile that place is, "places": {profile: {"focus",
    "index"}} for the others (milestone 017)}, or None. A place from before
    milestone 014 (the library grid's) keeps its index; one from before
    milestone 017 is no profile's in particular, so the active one's."""
    try:
        with open(path) as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(p, dict):
        return None
    background = string(p.get("background"))
    places = p.get("places") if isinstance(p.get("places"), dict) else {}
    return {"focus": focus_of(p.get("focus")), "index": slot_of(p.get("index")) or 0,
            "background": background if background in ROOM_BACKGROUNDS else "auto",
            "profile": string(p.get("profile")),
            "places": {k: {"focus": focus_of(v.get("focus")), "index": slot_of(v.get("index")) or 0}
                       for k, v in places.items() if string(k) and isinstance(v, dict)}}


def write_place(path, place):
    """Atomically (a temporary file renamed over it), but not fsynced: an
    fsync on the GUI thread can wait seconds behind a download's writeback
    on the SD card. A kill or crash keeps what was written, and a restart
    from the menu syncs as the system goes down; a power cut may lose the
    last move, which is harmless."""
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    places = {k: {"focus": list(v["focus"]) if v["focus"] else None, "index": v["index"]}
              for k, v in (place.get("places") or {}).items()}
    try:
        with open(tmp, "w") as f:
            json.dump({"focus": list(place["focus"]) if place["focus"] else None, "index": place["index"],
                       "background": place.get("background", "auto"),
                       "profile": place.get("profile"),
                       "places": places}, f)
        os.replace(tmp, path)
    except OSError:
        # A full disk: the last place stays, and no half-written copy is left.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def runtime_dir():
    """Where the runtime sockets and --boot-mark live when nothing says:
    XDG_RUNTIME_DIR if set, else /run/user/<uid> if owned by us, else a
    0o700 per-uid directory in the temp directory."""
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if rt:
        return rt
    uid = os.getuid()
    run_user = f"/run/user/{uid}"
    try:
        st = os.lstat(run_user)
    except OSError:
        st = None
    if st is not None and stat.S_ISDIR(st.st_mode) and st.st_uid == uid and (st.st_mode & 0o022) == 0:
        return run_user
    fallback = os.path.join(tempfile.gettempdir(), f"couchmix-{uid}")
    try:
        os.mkdir(fallback, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(fallback)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise RuntimeError(f"unsafe runtime directory: {fallback}")
    if (st.st_mode & 0o777) != 0o700:
        os.chmod(fallback, 0o700)
    return fallback


def default_socket(name):
    return os.path.join(runtime_dir(), name)


def write_boot_mark(path, text):
    """Write --boot-mark without following symlinks or touching anything
    that isn't our own regular file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None
    if st is not None and (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()):
        raise OSError(f"unsafe boot mark path: {path}")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_uid != os.getuid():
            raise OSError(f"unsafe boot mark file: {path}")
        os.fchmod(fd, 0o600)
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


class Console(netsetup.NetSetup, devmode.DevModeScreen, timezone.TimeZoneScreens,
              itch_ui.ItchMixin, catalog_ui.CatalogMixin, wave34_ui.Wave34Mixin,
              moonlight_ui.MoonlightMixin):
    NO_SYSTEM = NO_SYSTEM
    safe_text = staticmethod(safe)

    def __init__(self, sup, inp, bt, log, timer, clock=time.monotonic, system=None, place_path=None,
                 boot_path=None):
        self.sup, self.inp, self.bt = sup, inp, bt
        self.log = log
        self.timer = timer
        self.clock = clock
        self.started = clock()
        self.init_itch()
        self.init_catalog()
        self.init_wave34()
        self.init_moonlight()
        # The supervisor.
        self.state = "idle"
        self.state_known = False  # nothing on screen until it says what's in front
        self.cart = None
        self.game = None  # the library game in front, if any
        self.carts = []
        self.has_library = None  # None: not asked yet; False: a milestone 001/002 supervisor
        self.games = []  # records, recently played first
        self.downloads = {}  # id -> the latest download event
        self.storage = None
        self.blocked = set()  # games refused for repeated failures
        # command -> [id, ...] in the order sent, for replies that don't name
        # the game: the supervisor answers one connection's commands in order.
        self.pending = {}
        self.network_pending = {}  # game id -> unacknowledged durable choice
        # Launching: the window clears first (see backend.py), then "launch".
        self.launch_cmd = None
        self.launch_waiting = False  # sent; until the state changes or it fails
        # What's starting, from the press until its first frame (or until
        # it doesn't start): {"game", "cart", "restart"}, and since when.
        self.starting = None
        self.starting_since = None
        # The supervisor holds the game's window below ours from its first
        # frame until we say "cleared" (hold_raise): asked when a launch
        # begins, and True once it agreed.
        self.raise_held = False
        self.resume_pending = False  # Resume chosen: clear until the game is in front
        self.switch = None  # ("game", id) or ("cart", name) to play once the suspended game has quit
        self.closing = False  # Close game sent: the suspended game is on its way out
        # couchmix-input.
        self.pads = []
        self.pads_seen = False  # the first list after a (re)connect isn't news
        self.window_focused = None
        self.last_pad = None  # the key of the pad pressed last: the hints name its buttons
        self.press_key = None  # the pad whose press is being handled, None for the keyboard
        # No controller connected: when the pairing screen is due (None
        # while there is one), and whether that should still open it. It's
        # armed when the last pad goes (or the first list is empty), and
        # spent when the screen opens; a player who closes the screen with
        # no pad (from the keyboard) isn't asked again until a pad comes
        # and goes.
        self.no_pad_at = None
        self.no_pad_armed = False
        self.counted = set()  # the keys of the pads that counted as connected at the last look
        self.silent_since = {}  # key -> when couchmix-input first said the pad is silent
        self.game_pad_lost = False  # the last pad dropped while a game was in front or paused
        self.pad_pause_sent = False
        # couchmix-bt.
        self.bt_pads = []
        self.prompt = None
        # The pairing screen: why it opened, where B goes, and the pads
        # pairing on it ({address: {"name", "state", "reason", "n"}}).
        self.pair_why = None
        self.pair_return = "home"
        self.pair_pads = {}
        self.pair_seen = 0
        self.pair_error = None
        # Our session with couchmix-bt, while one runs: {"n", "id"}. The
        # replies to pair_start come in order, so each is matched to the
        # start it answers (pair_starts) and one for a session cancelled
        # meanwhile is ignored.
        self.pair_session = None
        self.pair_n = 0
        self.pair_starts = []
        self.pair_retry_at = None  # refused or ended: asked for again from then
        self.pair_stale = False  # waiting for a session we didn't start (a last launcher's) to end
        # Screens.
        self.screen = "home"
        self.row_key = None  # home's selected tile, kept across re-sorts
        self.row_idx = 0
        self.bar = None  # the top bar's focused button, or None: the row has it
        self.browsing_tabs = False
        self.all_key = None  # All games' focused tile
        self.all_idx = 0
        self.all_row = 0  # All games' first row in view
        self.opts = None  # the Options menu: {"key", "on": "home"|"all", "idx"}
        self.page = None  # Game info's game
        self.page_rec = None
        self.page_sel = None  # the focused button's label
        self.page_idx = 0
        self.page_from = "home"  # where B on Game info goes
        self.background = "auto"
        self.local_hour = time.localtime().tm_hour
        self.confirm = None  # {"cmd", "id", "name"} while asking; "network" also has the launch
        # The dialog on screen (dialog_key) and its focused button, "yes"
        # (the action, at the left) or "no" (Cancel, at the right).
        self.dlg = None
        self.dlg_focus = "yes"
        self.order = None  # Change player order: {"pressed": [key], "before": [key]} while it's up
        # The test screen: {"key", "state": couchmix-input's pad_state} while it's up.
        self.test = None
        # A list over Settings while it's up: {"kind", "idx", "first"}, kind
        # "modes" (the TV's), "screen_off" (Screen off after) or "pad" (a
        # pad's Test and Forget, with its "address" and "key").
        self.picker = None
        self.kb = None  # the on-screen keyboard, on the add screen
        self.add_shortcut = None  # None (field/OSK) | 0 (Browse itch.io) | 1 (Stream from PC)
        self.add_draft = None  # what was typed when B left the keyboard
        self.add_restored = False
        self.add_error = None
        self.add_pending = None  # when "add" was sent
        self.add_url = None
        self.add_opened = None
        # Toasts: one on screen at a time, the rest wait their turn.
        self.toast = None
        self.toast_queue = []
        self.toasts_said = []  # the latest toasts (TOASTS_KEPT), for tests
        self.quiet = set()  # toasts drawn quietly: news, but nothing to act on
        self.save_warnings = {}  # game or cart -> its "Couldn't save" toast, until a save works
        # couchmix-system: Settings, the power menu (milestone 006).
        self.system = system or NoSocket()
        self.sys = {}  # its latest state: display, sound, power
        self.seen_displays = None  # {(name, display)} from the last system event, to notice hotplugs
        self.sys_info = None  # its answer to "info": versions and facts
        # Settings: the focused section; whether its rows have the focus
        # (pane), and which (what it does, else its place); a long list's
        # first row in view (the TV's modes, the pads).
        self.set_sel = 0
        self.pane = False
        self.pane_key = None
        self.pane_idx = 0
        self.rows_first = 0
        self.trial_until = None  # a display mode on trial goes back by itself then
        self.trial_id = None
        self.trial_answered = None  # answered here: hidden until the service agrees
        self.trial_seq = 0
        self.trial_since = None  # when this trial's dialog came up
        self.power_menu = False
        self.power_sel = POWER_CANCEL
        self.power_ask = None  # "reboot" or "poweroff" while its confirm is up
        self.power_ask_key = None  # the pad that opened the confirm: it goes if the pad does
        self.power_ask_n = 0  # one more for each confirm, so each opens on Cancel
        self.powering = None  # the action under way, from the press until the console goes down
        self.power_seen = False  # couchmix-system has said it's under way
        self.power_n = 0
        # The power button over a game: the menu waits for the pause it
        # asked for, until then (a launch's, until the game runs).
        self.power_wait_until = None
        self.power_last = None  # (when, via) of the last power press, for its echo
        self.low_storage = False  # said, until there's room again
        # Home's place and the room background, kept in launcher-state.json
        # across restarts.
        self.place_path = place_path
        self.place_saved = None
        self.place_due = False
        self.place_pending = None  # restored, until the library is in
        # The screen dimming and going off (milestone 016): how far it is
        # ("awake", "dim", "off"), the last press, since when the screens
        # have been up (None while a game is in front: the clock starts
        # again when they come back), the timer pending, and whether a
        # waking press is still held (its repeats are part of it).
        self.sleep = "awake"
        self.active_at = clock()
        self.idle_since = None
        self.sleep_timer = None
        self.wake_hold = False
        self.dark_sent = False  # the output's been asked to go off
        self.screen_on_asked = None  # when the output was last asked to go on
        self.screen_on_tries = 0  # ... and how often since it last said on
        self.screen_on_retry = None  # when the next ask is due
        # B on the starting screen: the quit is on its way, and the screens
        # are back (look), with nothing to press until the launch is gone.
        self.cancelling = False
        # Profiles (milestone 017), as the supervisor says: [{id, name,
        # avatar}], the active one's id, and whether it has profiles at all
        # (None: not said yet; False: one from before them).
        self.profiles = []
        self.profile = None
        self.has_profiles = None
        self.pmenu = None  # the Profile grid focus
        self.legacy_profile_colors = False  # older supervisors require a colour on add_profile
        self.pform = None  # Add or Edit profile (profiles.Form), the "profile" screen
        self.whos = None  # Who's playing: {"idx", "why"}, up or due once the pairing screen closes
        self.profile_sent = None  # a set_profile of ours on its way: the id
        self.profile_deleting = None  # a delete_profile on its way: (name, was active)
        # Who's playing comes up once a boot: a file in the runtime directory
        # (a tmpfs, empty at every boot) says it has, so a launcher that
        # restarts doesn't ask again. Without one, once a Console.
        self.boot_path = boot_path
        self.boot_checked = False
        self.places = {}  # profile -> home's place, for the profiles not in use
        self.init_netsetup()
        self.init_devmode()
        self.init_tz()
        self.restore_place()
        timer(STATE_WAIT_S, self.state_timeout)

    # ── small helpers ──
    def say(self, text, quiet=False):
        text = safe(text, 300)
        self.toasts_said.append(text)
        del self.toasts_said[:-TOASTS_KEPT]
        self.log("toast", text=text, **({"quiet": True} if quiet else {}))
        if quiet:
            self.quiet.add(text)
        else:
            self.quiet.discard(text)
        if text == self.toast or text in self.toast_queue:
            return
        self.toast_queue.append(text)
        del self.toast_queue[:-TOAST_QUEUE]

    def next_toast(self):
        """The Qt side shows a toast for a few seconds, then calls this for
        the next one (None when there's none)."""
        self.toast = self.toast_queue.pop(0) if self.toast_queue else None
        self.quiet &= set(self.toast_queue) | {self.toast}
        return self.toast

    def set_screen(self, name):
        if name != self.screen:
            self.picker = None
        if self.screen == "devmode" and name != "devmode":
            self.devmode_left()  # a code on it goes with it
        if self.screen == "landrop" and name != "landrop":
            self.stop_lan_drop_server()
        if self.screen == "gog" and name != "gog":
            self.cancel_gog_auth()
        if self.screen == "consolepair" and name != "consolepair":
            self.close_consolepair_osk()
        if name != self.screen:
            if "wifipass" in (name, self.screen):
                # The password keyboard: couchmix-input logs presses unnamed
                # while it's up, as on_input does (milestone 018's review).
                self.inp.send(cmd="quiet", on=name == "wifipass")
            self.browsing_tabs = False
            self.screen = name
            focus = self.row_index() if name == "home" else self.all_index() if name == "all" else None
            self.log("screen", screen=name, id=self.page if name == "game" else None, focus=focus)

    def look(self):
        if not self.state_known or self.state == "running":
            return "clear"
        if self.cancelling:
            # Back where it was at once: the cancelled game is held below
            # us and never raised.
            return "content"
        if self.ml_waking and self.ml_waking.get("state") in ("waking", "online"):
            return "launching"
        starting = "launching" if self.starting_shown() else "clear"
        if self.state == "launching":
            return starting
        if self.state == "paused":
            # Home, with the game suspended (and while a switch closes it,
            # until the launch).
            return "clear" if self.resume_pending else "content"
        if self.launch_cmd or self.launch_waiting:
            return starting
        return "content"

    def starting_shown(self):
        """The starting screen is up once a launch has taken LAUNCH_SHOW_S,
        until the game's first frame: the game's window maps below ours,
        and the supervisor raises it once we say the window is clear
        (hold_raise). The frame we draw last is what a later Home raises
        for a frame or two, so it has to be clear (milestone 004), and
        drawn while we're on top: a covered window's frames stall Qt for
        100 ms each.

        A supervisor that won't hold the game raises it with its first
        frame: then the screen goes at "loaded", the runner having loaded
        the cart, for a head start on that frame. It's a race, and on the
        Pi it was lost often (milestone 007)."""
        if self.ml_waking and self.ml_waking.get("state") in ("waking", "online"):
            return True
        s = self.starting
        return (s is not None and (self.raise_held or not s.get("loaded"))
                and self.clock() - self.starting_since >= LAUNCH_SHOW_S)

    def at_screens(self):
        """The screens are up: nothing running, or a game suspended."""
        return self.state in ("idle", "paused")

    def paused_key(self):
        """The suspended game's tile key, ("game", id) or ("cart", name)."""
        if self.state != "paused":
            return None
        if string(self.game):
            return ("game", self.game)
        return ("cart", self.cart) if string(self.cart) else None

    def quitting(self):
        """The suspended game is closing (Close game, or Yes to closing it
        for another): it saves and exits, which can take up to the
        supervisor's --quit-grace, or, for a game in a long asset load, up
        to its --load-deadline (30 s). Until it's gone there's nothing to
        choose, and nothing resumes it: the supervisor refuses that too."""
        return bool(self.switch or self.closing)

    def state_timeout(self):
        if not self.state_known:
            self.state_known = True
            self.log("state_unknown", waited_ms=int(STATE_WAIT_S * 1000))
            self.check_no_pad()
            self.check_sleep()
            self.check_setup()
            self.flush_achievement_toasts()

    def game_rec(self, gid):
        if self.page_rec and self.page_rec.get("id") == gid:
            return self.page_rec
        return next((g for g in self.games if g.get("id") == gid), None)

    def name_of(self, gid):
        rec = self.game_rec(gid)
        return lib.display_name(rec) if rec else "The game"

    def other_game(self, gid):
        """The name of the game that's in the way (the one downloading)."""
        rec = self.game_rec(gid) if gid else None
        return lib.display_name(rec) if rec else "Another game"

    def title_of(self, msg):
        gid = msg.get("game") or msg.get("id")
        if gid and self.game_rec(gid):
            return self.name_of(gid)
        cart = string(msg.get("cart"))
        return pretty_cart(cart) if cart else "The game"

    def numbered(self):
        """The pads that have a player number, by number."""
        return sorted((p for p in self.pads if slot_of(p.get("slot")) is not None), key=lambda p: p["slot"])

    # ── presses ──
    def press(self, action, source, key=None):
        """An action from a pad (couchmix-input, which says which pad as
        key) or the keyboard."""
        self.press_key = key
        self.power_last = None  # a power press after this is a press of its own, not an echo
        if self.powering:
            return  # restarting or shutting down: nothing to choose now
        if action == "back" and self.look() == "launching":
            return self.cancel_launch(source)
        if self.cancelling:
            return  # the cancelled game is on its way out
        if action == "home" and self.screen == "padtest" and self.at_screens():
            return  # shown on the test screen, not acted on: only B leaves it
        if action == "home" and self.setup and self.at_screens():
            self.log("home_press", source=source, state=self.state, setup=self.setup["step"])
            return  # the first-time setup ends on home, by its own steps
        if action == "home":  # from the keyboard or the power button
            for request in self.network_pending.values():
                request["launch"] = None
            self.log("home_press", source=source, state=self.state)
            if self.state in GAME_FRONT:
                self.sup.send(cmd="home")
            elif self.state == "paused" and not self.quitting():
                # Not while it closes (Close game, or a switch): that quit
                # is already on its way, and Home must not race a resume
                # against it. Otherwise resume, and drop any dialog (resume
                # does), so it can't come back stale once the game ends.
                self.resume(source)
            elif self.state == "idle":
                self.go_home(source)
            return
        # The game owns every other input while it is in front, and there's
        # nothing to choose while one starts.
        if self.state in GAME_FRONT or self.look() not in SCREENS:
            return
        if self.prompt:
            return self.press_dialog(action)
        if self.quitting():
            return  # nor while the suspended game closes
        self.drop_stale_options()
        if self.power_menu:
            return self.press_power_menu(action)
        if self.itch_modal:
            return self.press_itch_modal(action)
        if self.dialog_key():
            return self.press_dialog(action)
        if self.opts:
            return self.press_options(action)
        if self.browsing_tabs:
            return self.press_bar(action)
        if self.picker:
            return self.press_picker(action)
        if self.pmenu:
            return self.press_pmenu(action)
        if self.screen == "settings":
            return self.press_settings(action)
        handler = {"pairing": self.press_pairing, "order": self.press_order, "game": self.press_game,
                   "add": self.press_add, "all": self.press_all,
                   "itch": self.press_itch, "itchauth": self.press_itchauth,
                   "catalog": self.press_catalog, "landrop": self.press_landrop,
                   "gog": self.press_gog, "streaming": self.press_streaming,
                   "consolepair": self.press_consolepair,
                   "moonlight_pair": self.press_moonlight_pair, "moonlight_browse": self.press_moonlight_browse,
                   "padtest": self.press_padtest, "whos": self.press_whos,
                   "profile": self.press_pform, "wifipass": self.press_wifipass,
                   "wifijoin": self.press_wifijoin, "setupwifi": self.press_setupwifi,
                   "setuptv": self.press_setuptv, "devmode": self.press_devmode}.get(self.screen, self.press_home)
        handler(action)

    # ── dialogs (milestone 015) ──
    def dialog_key(self):
        """What's asking, in the order dialog_view draws them: (kind, which),
        or None. A new question (a new dict, a new confirm, a new trial) is a
        new key, and its focus starts afresh."""
        if self.prompt:
            return ("prompt", self.prompt)
        if self.power_ask:
            return ("power", self.power_ask_n)
        if self.trial_shown():
            return ("keep", self.trial_seq)
        if self.confirm and self.at_screens():
            return ("confirm", self.confirm)
        return None

    def dialog_focus(self):
        """The focused button, "yes" (the action, at the left) or "no"
        (Cancel, at the right): on the action when a dialog opens, unless
        the action can't be taken back (DESTRUCTIVE, and Restart and Shut
        down)."""
        key = self.dialog_key()
        if key is None:
            self.dlg = None
            return None
        old = self.dlg
        same = old is not None and old[0] == key[0] and (
            old[1] is key[1] if isinstance(key[1], dict) else old[1] == key[1])
        if not same:
            self.dlg = key
            risky = key[0] == "power" or (key[0] == "confirm" and key[1].get("cmd") in DESTRUCTIVE)
            self.dlg_focus = "no" if risky else "yes"
        return self.dlg_focus

    def press_dialog(self, action):
        """Left and right move the focus, A presses the focused button, B
        cancels: on every dialog."""
        focus = self.dialog_focus()
        key = self.dlg
        if focus is None:
            return
        if key[0] == "confirm" and key[1].get("cmd") == "network":
            c = key[1]
            if action == "back":
                request = self.network_pending.get(c["id"])
                if request:
                    request["launch"] = None
                self.confirm = None
                return
            if c.get("waiting"):
                return
            if action in ("up", "down"):
                pages = lib.endpoint_pages(c)
                c["page"] = max(0, min(len(pages) - 1, c.get("page", 0) + (-1 if action == "up" else 1)))
                return
        if action in ("left", "right"):
            new = "yes" if action == "left" else "no"
            if new != focus:
                self.dlg_focus = new
                self.log("focus_moved", screen="dialog", **{"from": focus, "to": new})
        elif action in ("confirm", "back"):
            self.answer_dialog(key, action == "confirm" and focus == "yes", action)

    def answer_dialog(self, key, yes, why):
        kind, which = key
        if kind == "prompt":
            self.log("prompt_answer", id=which.get("id"), accept=yes)
            self.bt.send(cmd="answer", id=which.get("id"), accept=yes)
            self.prompt = None
        elif kind == "power":
            what = self.power_ask
            if yes:
                self.power_ask = None
                self.log("power_press", action=what, state=self.state, game=self.game or self.cart)
                if self.send_system("power", action=what):
                    self.start_powering(what)
            else:
                self.log("power_cancel", action=what, why=why)
                self.power_ask = None
        elif kind == "keep":
            if yes and self.clock() < self.trial_since + KEEP_AFTER_S:
                self.log("mode_keep_too_soon", mode=self.trial_id)
                return
            self.log("mode_answer", mode=self.trial_id, keep=yes)
            self.trial_answered, self.trial_id, self.trial_until = self.trial_id, None, None
            self.trial_seq += 1
            self.send_system("keep_mode" if yes else "revert_mode")
        else:
            self.answer_confirm(which, yes)

    def answer_confirm(self, c, yes):
        cmd = c["cmd"]
        if cmd == "network":
            return self.answer_network(yes)
        if not yes:
            if c.get("version_picker"):
                self.itch_modal = c["version_picker"]
            self.log("confirm_cancel", cmd=cmd, id=c["id"])
            self.confirm = None
            return
        if cmd in ("switch", "profile_switch"):
            return self.start_switch()
        if cmd == "forget_net":
            return self.forget_net_answered(c)
        if cmd == "devmode_off":
            return self.devmode_off_answered()
        self.confirm = None
        if cmd == "itch_unlink":
            if c["id"] == self.profile and not self.sup.send(cmd="itch_sign_out"):
                self.say(NOT_ANSWERING)
            return
        if cmd == "ra_unlink":
            if c["id"] == self.profile and not self.sup.send(cmd="ra_sign_out"):
                self.say(NOT_ANSWERING)
            return
        if cmd == "gog_unlink":
            if c["id"] == self.profile and not self.sup.send(cmd="gog_sign_out"):
                self.say(NOT_ANSWERING)
            return
        if cmd == "ml_unpair":
            if not self.sup.send(cmd="moonlight_unpair", host_uuid=c["id"], remove_pinned=True):
                self.say(NOT_ANSWERING)
            return
        if cmd == "ml_unpin":
            gid = c["id"]
            rec = self.game_rec(gid) or {}
            src = lib.moonlight_source(rec)
            pending_unpin = {"game_id": gid, "host_uuid": src.get("host_uuid"), "app_id": src.get("app_id")}
            if self.sup.send(cmd="moonlight_unpin_app", game_id=gid):
                self.ml_pending_unpin = pending_unpin
                self.ml_pending_unpins.append(pending_unpin)
            else:
                self.say(NOT_ANSWERING)
            return
        if cmd == "ml_reconnect":
            if c.get("id"):
                self.start_play(c["id"])
            return
        if cmd == "delete_profile":
            self.log("delete_profile_press", id=c["id"])
            if self.sup.send(cmd="delete_profile", id=c["id"]):
                self.profile_deleting = (c["name"], c["id"] == self.profile)
            else:
                self.say(NOT_ANSWERING)
            return
        if cmd == "forget":
            self.log("forget_press", address=c["id"])
            if not self.bt.send(cmd="forget", address=c["id"]):
                self.say(NO_BT)
            return
        if cmd == "itch_web_warn":
            self.send_itch_version(c["request"])
            return
        self.log(cmd + "_press", id=c["id"])  # remove_press (Delete), clear_save_press
        if not self.send_game_cmd(cmd, c["id"]):
            self.say(NOT_ANSWERING)

    def dialog_hints(self):
        d = self.dialog_view()
        if d.get("kind") == "network":
            if d.get("waiting"):
                return [("B", "Back")]
            more = [("Up/Down", "Connections")] if d.get("pages", 1) > 1 else []
            return [("B", "Back")] + more + [("A", "Select")]
        return [("B", d.get("no") or "Cancel"), ("A", "Select")]

    def on_input(self, msg):
        """A message from couchmix-input."""
        ev = msg.get("event")
        if ev == "pads":
            self.pads_changed(msg.get("pads"))
        elif ev == "pad_state":
            self.on_pad_state(msg)
        elif ev == "press":
            action, slot = msg.get("action"), msg.get("slot")
            if self.screen == "wifipass" and self.wifi:
                # Not logged: the presses in order spell the password. Only
                # counted, for wifipass_close (milestone 018's review).
                self.wifi["presses"] = self.wifi.get("presses", 0) + 1
            else:
                self.log("pad_button", action=action, slot=slot, repeat=msg.get("repeat"),
                         focused=self.window_focused)
            if string(msg.get("key")):
                self.last_pad = msg["key"]
            if self.woken_by(f"pad{slot}", action, msg.get("repeat") is True):
                return
            if action == "home" and self.screen == "padtest" and self.at_screens():
                return  # couchmix-input held it back from the supervisor too
            if action == "home":
                # couchmix-input has already paused or resumed the game.
                self.log("home_press", source=f"pad{slot}", state=self.state, sent=msg.get("sent"))
                # Only for the pause on screen: couchmix-input can see "paused"
                # a moment longer than we do, and a second Home in that moment
                # sends a resume the supervisor refuses. Taken as pending, it
                # would hide the next pause's home screen. Nor while the game
                # closes: the supervisor refuses that resume too.
                if msg.get("sent") == "resume" and self.state == "paused" and not self.quitting():
                    self.resume_pending = True
                    # Back to the game: a dialog (a switch question, or
                    # Delete on another game) or the Options menu
                    # is moot and must not reappear stale when it ends.
                    self.confirm = None
                    self.opts = None
                elif not msg.get("sent") and self.state == "idle":
                    self.go_home(f"pad{slot}")
            elif action:
                self.press(action, f"pad{slot}", string(msg.get("key")))
        elif msg.get("reply_to") == "set_slots" and not msg.get("ok"):
            self.log("order_refused", error=msg.get("error"))
        elif msg.get("reply_to") == "test_pad" and not msg.get("ok") and self.screen == "padtest":
            self.log("test_refused", error=msg.get("error"))
            self.close_padtest("refused")

    def on_input_up(self):
        """couchmix-input (re)connected: it forgets a test and a sleep with
        the last connection."""
        if self.screen == "padtest" and self.test:
            self.inp.send(cmd="test_pad", key=self.test["key"])
        if self.sleep != "awake":
            self.inp.send(cmd="screen", asleep=True)
        if self.screen == "wifipass":
            self.inp.send(cmd="quiet", on=True)

    def on_input_down(self):
        self.pads = []
        self.pads_seen = False
        self.no_pad_at = None  # not known: no pad is gone
        self.counted = set()
        self.silent_since = {}

    def connected(self):
        """The pads that count as connected, for the pairing screen: every
        one couchmix-input lists, a silent one too, except mid-game once it
        has been silent about 5 s (SILENT_GONE_S after couchmix-input said
        so). In the library a silent pad counts: on the Pi the 8BitDo's
        reports stalled for up to 3.5 s at a time while it sat connected
        with nothing scanning, and the screen came up over it (milestone
        012's review); one that's really gone the kernel drops within its
        link supervision timeout, which couchmix-bt sets to 5 s (milestone
        015), and the screen follows. Mid-game the game is paused at once
        (couchmix-input tells the supervisor), and the screen comes over it
        without waiting for the kernel. A silent pad shows as not
        responding."""
        if self.state not in ("launching", "running", "paused"):
            return self.pads
        now = self.clock()
        return [p for p in self.pads
                if not (p.get("silent") and now - self.silent_since.get(p["key"], now) >= SILENT_GONE_S)]

    def pads_changed(self, pads):
        """Toasts for pads coming and going (the first list after a
        (re)connect isn't news), the pairing screen when the last one goes,
        and a power confirm whose pad went."""
        before = {p.get("key"): p for p in self.pads}
        first, self.pads_seen = not self.pads_seen, True
        self.pads = [p for p in dicts(pads) if string(p.get("key"))]
        now = self.clock()
        for p in self.pads:
            if not p.get("silent"):
                self.silent_since.pop(p["key"], None)
            elif p["key"] not in self.silent_since:
                self.silent_since[p["key"]] = now
                self.timer(SILENT_GONE_S + 0.06, self.silence_due)
        if self.power_ask and self.power_ask_key and self.power_ask_key not in {p["key"] for p in self.pads}:
            # Its pad went: turning a pad off is holding Home, and the
            # presses on the way could be what answered it (milestone 012).
            self.log("power_ask_dropped", action=self.power_ask, key=self.power_ask_key)
            self.power_ask = self.power_ask_key = None
        self.note_no_pad()
        if self.screen == "order":
            self.order_changed()
        if self.screen == "padtest" and self.test and self.test["key"] not in {p["key"] for p in self.pads}:
            self.close_padtest("gone")
        if first:
            return
        now = {p.get("key"): p for p in self.pads}
        if any(key not in before for key in now):
            # A sleeping pad comes back with a press that doesn't reach us as
            # one: it wakes the screen too.
            self.woken_by("pad_connected", None, False)
        for key, p in now.items():
            if key not in before:
                self.say(f"{self.pad_name(p)} connected.")
        for key, p in before.items():
            if key not in now:
                self.say(f"{self.pad_name(p)} disconnected.")

    @staticmethod
    def pad_name(p):
        name = safe(p.get("name") or "A controller", 60)
        slot = p.get("slot")
        return f"{name} (player {slot + 1})" if slot_of(slot) is not None else name

    # ── home: the row and the top bar ──
    def game_items(self):
        """[(key, record or None)]: the library's games, recently played
        first, then dev carts (their file names). Without a library (a
        milestone 001/002 supervisor) just the carts."""
        items = []
        if self.has_library:
            items += [(("game", g["id"]), g) for g in self.games]
        items += [(("cart", c), None) for c in self.carts]
        paused = self.paused_key()
        if paused:
            items.sort(key=lambda item: item[0] != paused)
        return items

    def row_items(self):
        """Home's row: the suspended game first, then up to HOME_MAX games
        in all, then All games."""
        return self.game_items()[:HOME_MAX] + [(("all",), None)]

    def all_items(self):
        """All games: every game, then Add a game (with a library)."""
        return self.game_items() + ([(("add",), None)] if self.has_library else [])

    @staticmethod
    def find(items, key, idx):
        """The index of key in items, or, when it's gone (removed, or not
        loaded yet), the same position, kept in range."""
        for i, (k, _) in enumerate(items):
            if k == key:
                return i
        return max(0, min(idx, len(items) - 1))

    def row_index(self, items=None):
        idx = self.find(self.row_items() if items is None else items, self.row_key, self.row_idx)
        if self.place_pending is None:
            self.row_idx = idx
        return idx

    def all_index(self, items=None):
        self.all_idx = self.find(self.all_items() if items is None else items, self.all_key, self.all_idx)
        return self.all_idx

    def go_home(self, source):
        """Home with nothing suspended: back to home from wherever, the row
        focused. Not over the system's own questions (a BlueZ prompt, the
        power menu, a display mode on trial), which want an answer."""
        if (self.powering or self.look() not in SCREENS or self.prompt or self.power_menu or self.power_ask
                or self.trial_shown() or self.setup):
            return
        self.log("go_home", source=source, screen=self.screen)
        self.to_home()

    def to_home(self):
        """Home, as it is when a game is suspended or Home is pressed: every
        other screen and menu closed (what was typed into Add a game is
        kept), the row focused."""
        self.close_screens()
        self.whos = None
        self.set_screen("home")

    def close_screens(self):
        """Every screen and menu closed, for home or Who's playing."""
        self.opts = None
        self.confirm = None
        self.picker = None
        self.pmenu = None
        self.close_itch_modal()
        if self.screen == "itchauth" and self.itch_auth_state.get("state") in ("starting", "pending"):
            self.sup.send(cmd="itch_auth_cancel")
            self.itch_auth_state = {"state": "idle"}
        if self.screen == "landrop":
            self.stop_lan_drop_server()
        if self.screen == "gog":
            self.cancel_gog_auth()
        if self.screen == "consolepair":
            self.consolepair["pairing"] = False
            self.close_consolepair_osk()
        if self.screen == "moonlight_pair":
            if self.ml_pair_mode == "pin":
                self.sup.send(cmd="moonlight_pair_cancel")
            self.ml_pair_kb = None
            self.ml_pair_state = {}
            self.ml_pair_mode = "discover"
        if self.screen == "pairing":
            self.pair_return = "home"
            self.close_pairing("home")
        elif self.screen == "add":
            self.close_add()
        elif self.screen == "order":
            self.close_order("home")
        elif self.screen == "padtest":
            self.close_padtest("home")
        elif self.screen == "profile":
            self.log("profile_form_close", why="home")
        elif self.screen in ("wifipass", "wifijoin", "setupwifi", "setuptv"):
            if self.screen == "wifijoin":
                self.join_screen_closed()
            self.wifi = None
        self.pform = None
        self.page = self.page_rec = None
        self.bar = None
        self.browsing_tabs = False

    def press_home(self, action):
        if self.bar:
            return self.press_bar(action)
        items = self.row_items()
        i = self.row_index(items)
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(len(items) - 1, i + 1)
        elif action == "up":
            self.focus_tab("library")
            self.log("focus_moved", screen="home", **{"from": i, "to": self.bar})
        elif action == "confirm":
            self.choose(items[i][0])
        elif action == "x" and self.has_library:
            self.open_moonlight(back_to="home")
        elif action == "start":
            self.open_options(items[i][0], "home")
        if j != i:
            self.row_key, self.row_idx = items[j][0], j
            self.place_pending = None
            self.log("focus_moved", screen="home", **{"from": i, "to": j})

    def focus_tab(self, tab):
        """Move controller focus into the header without changing the page."""
        self.bar = tab
        self.browsing_tabs = True

    def press_bar(self, action):
        i = BAR.index(self.bar)
        if action in ("left", "right"):
            j = max(0, min(len(BAR) - 1, i + (1 if action == "right" else -1)))
            if j != i:
                self.focus_tab(BAR[j])
                self.log("focus_moved", screen=self.screen, **{"from": BAR[i], "to": BAR[j]})
        elif action == "back":
            self.to_home()
        elif action == "down":
            # Return to the visible pane, even if a different tab is focused.
            self.bar = "avatar" if self.pmenu else {"all": "library", "settings": "gear"}.get(self.screen)
            self.browsing_tabs = False
        elif action == "confirm":
            self.log(self.bar + "_press")
            if self.bar == "avatar":
                if not self.current():
                    return
                self.set_screen("home")
                if not self.pmenu:
                    self.open_pmenu()
            else:
                self.pmenu = None
                if self.bar == "gear" and self.screen != "settings":
                    self.open_settings()
                elif self.bar == "library" and self.screen != "all":
                    self.open_all()
            self.browsing_tabs = False

    def choose(self, key):
        """A on a tile, on home or All games."""
        kind = key[0]
        if kind == "all":
            return self.open_all()
        if kind == "add":
            return self.open_add()
        if kind == "catalog":
            return self.open_catalog(back_to=self.screen)
        if kind == "landrop":
            return self.open_lan_drop(back_to=self.screen)
        if kind == "gog":
            return self.open_gog_browse(back_to=self.screen)
        if kind == "streaming":
            return self.open_streaming_browse(back_to=self.screen)
        if key == self.paused_key():
            return self.resume("tile")
        if kind == "cart":
            if self.paused_key():
                return self.ask_switch(key, pretty_cart(key[1]))
            self.log("launch_press", cart=key[1])
            return self.play({"cmd": "launch", "cart": key[1]})
        gid = key[1]
        rec = self.game_rec(gid) or {}
        st = lib.state_of(rec, self.downloads.get(gid))
        self.log("tile_press", id=gid, state=st, blocked=gid in self.blocked)
        if st == "installed" and gid not in self.blocked:
            if self.paused_key():
                return self.ask_switch(key, self.name_of(gid))
            return self.start_play(gid)
        if st in ("not_installed", "failed") and lib.is_downloadable(rec):
            return self.download(gid)
        # Can't be played, downloading, non-downloadable stream/LAN tile, or
        # blocked after failing again and again: Game info says why.
        self.open_game(gid)

    def a_does(self, key):
        """What A does on a tile, for the hints."""
        if key[0] in ("all", "add", "catalog", "landrop", "gog", "streaming"):
            return "Select"
        if key == self.paused_key():
            return "Resume"
        if key[0] == "cart":
            return "Start"
        rec = self.game_rec(key[1]) or {}
        st = lib.state_of(rec, self.downloads.get(key[1]))
        if st == "installed" and key[1] not in self.blocked:
            return "Start"
        return "Download" if (st in ("not_installed", "failed") and lib.is_downloadable(rec)) else "Game info"

    def resume(self, source):
        self.log("resume_press", source=source)
        # A dialog (a switch question, or Delete on another game)
        # or the Options menu is moot once we go back to the game, and would
        # reappear stale when it ends.
        self.confirm = None
        self.opts = None
        # Clear at once: the game is in front again before the next frame.
        self.resume_pending = True
        if not self.sup.send(cmd="resume", t=self.clock()):
            self.resume_pending = False
            self.say(NOT_ANSWERING)

    def close_suspended(self, source):
        """Close game: Quit, which saves, and the supervisor stops it by
        force if it doesn't go in time. Until it's gone its tile says
        Closing, and nothing resumes it."""
        self.log("close_press", source=source, game=self.game or self.cart)
        if self.sup.send(cmd="quit", t=self.clock()):
            self.closing = True
        else:
            self.say(NOT_ANSWERING)

    def suspended(self):
        """Home pressed mid-game (or the game paused for a lost pad, or the
        launcher started under a paused game): home, the game's tile first
        and focused."""
        self.to_home()
        self.row_key = self.paused_key()
        self.row_idx = 0
        self.place_pending = None

    def start_switch(self):
        """Yes to closing the suspended game for another: Quit (it saves),
        and play the other once the state is idle."""
        c, self.confirm = self.confirm, None
        self.log("switch_press", quit=self.game or self.cart, play=list(c["play"]))
        self.switch = c["play"]
        if not self.sup.send(cmd="quit", t=self.clock()):
            self.switch = None
            self.say(NOT_ANSWERING)

    def switched(self):
        """The suspended game is gone: play the one chosen, as its A would."""
        kind, key = self.switch
        self.switch = None
        if kind == "profile":
            self.send_profile(key)
        elif kind == "game":
            if self.game_rec(key):
                self.start_play(key)
        else:
            self.play({"cmd": "launch", "cart": key})

    def ask_switch(self, play, name):
        """Play another game while one is suspended: the supervisor runs one
        at a time, so ask to close the suspended one first."""
        self.confirm = {"cmd": "switch", "id": play[1], "name": name, "play": play,
                        "paused": self.title_of({"game": self.game, "cart": self.cart})}
        self.log("confirm_open", cmd="switch", id=play[1])

    def download(self, gid):
        self.log("download_press", id=gid, state=(self.game_rec(gid) or {}).get("state"))
        if self.send_game_cmd("download", gid):
            self.downloads.pop(gid, None)  # the last attempt's result is stale now
        else:
            self.say(NOT_ANSWERING)

    # ── the Options menu ──
    def option_items(self, key):
        """[(label, command)] for a tile's Options menu: Close game on the
        suspended game; Game info; Download when it isn't installed
        (Cancel download while it downloads); Delete, which takes the game
        and its cart and keeps its save (milestone 015: one Delete for
        Uninstall and Remove from library). A dev cart has only Close game,
        when it's suspended. Which apply is library_ui.actions' say.

        The suspended game has only Close game and Game info: the
        supervisor refuses anything else on the game that's running
        (store.py), so nothing else is offered until it's closed. While it
        closes, nothing at all."""
        if key == self.paused_key():
            if self.quitting():
                return []
            if key[0] == "game" and lib.is_moonlight(self.game_rec(key[1])):
                return [("Resume", "resume"), ("Disconnect", "ml_disconnect"),
                        ("Quit PC Game", "ml_quit_remote"), ("Game info", "info")]
            rec = self.game_rec(key[1]) if key[0] == "game" else None
            close_label = "Disconnect stream" if wave34_ui.is_stream_only(rec) else "Close game"
            return [(close_label, "close")] + ([("Game info", "info")] if key[0] == "game" else [])
        items = []
        if key[0] == "game":
            gid = key[1]
            rec = self.game_rec(gid) or {"id": gid}
            if lib.is_moonlight(rec):
                return [("Game info", "info"), ("Unpin from Library", "ml_unpin")]
            cmds = [c for _, c in lib.actions(rec, self.downloads.get(gid))]
            items.append(("Game info", "info"))
            if lib.state_of(rec, self.downloads.get(gid)) == "needs_data":
                items.append(("Drop game files", "lan_drop_data"))
            if "cancel_download" in cmds:
                items.append(("Cancel download", "cancel_download"))
            elif "download" in cmds:
                items.append(("Download", "download"))  # Retry and Resume download too
            if "discard_download" in cmds:
                items.append(("Discard download", "discard_download"))
            items.append(("Delete", "remove"))
        return items

    def open_options(self, key, on):
        if key[0] not in ("game", "cart") or not self.option_items(key):
            return
        if on == "home":
            self.row_key = key
            self.place_pending = None
            self.row_index()
        elif on == "all":
            self.all_key = key
            self.all_index()
        self.opts = {"key": key, "on": on, "idx": 0}
        self.log("options_open", key=list(key), on=on)

    def drop_stale_options(self):
        """The Options menu goes when there's nothing left to show: its tile
        left the list some other way than its own Remove (another client
        removed the game, a suspended dev cart ended), or it has nothing to
        offer. Kept, it would be drawn nowhere and still take the presses.
        After every supervisor message and before every press."""
        if self.opts and not self.options_view():
            self.log("options_close", key=list(self.opts["key"]), why="gone")
            self.opts = None

    def options_index(self, items):
        self.opts["idx"] = max(0, min(self.opts["idx"], len(items) - 1))
        return self.opts["idx"]

    def press_options(self, action):
        o = self.opts
        items = self.option_items(o["key"])
        if not items:
            self.opts = None
            return
        i = self.options_index(items)
        if action in ("up", "down"):
            j = max(0, min(len(items) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                o["idx"] = j
                self.log("focus_moved", screen="options", **{"from": i, "to": j})
        elif action in ("back", "start"):
            self.opts = None
            self.log("options_close", key=list(o["key"]))
        elif action == "confirm":
            self.opts = None
            label, cmd = items[i]
            key = o["key"]
            self.log("options_choose", key=list(key), cmd=cmd)
            if cmd == "close":
                self.close_suspended("options")
            elif cmd == "resume":
                self.resume("options")
            elif cmd == "ml_disconnect":
                self.close_suspended("options")
            elif cmd == "ml_quit_remote":
                self.moonlight_quit_remote(key[1], "options")
            elif cmd == "ml_unpin":
                self.confirm = {"cmd": "ml_unpin", "id": key[1], "name": self.name_of(key[1])}
                self.log("confirm_open", cmd="ml_unpin", id=key[1])
            elif cmd == "info":
                self.open_game(key[1])
            elif cmd == "lan_drop_data":
                self.open_lan_drop(back_to=o["on"], target_game_id=key[1])
            elif cmd == "download":
                self.download(key[1])
            elif cmd == "cancel_download":
                self.log("cancel_press", id=key[1])
                if not self.send_game_cmd("cancel_download", key[1]):
                    self.say(NOT_ANSWERING)
            elif cmd in lib.CONFIRM:
                self.ask_confirm(cmd, key[1])

    # ── All games ──
    def open_all(self):
        """All games, from the header or its tile on home: the whole library, focus on the
        first game."""
        items = self.all_items()
        self.all_key, self.all_idx, self.all_row = (items[0][0] if items else None), 0, 0
        self.set_screen("all")

    def close_all(self):
        if self.bar == "library":
            return self.focus_tab("library")
        self.row_key = ("all",)
        self.place_pending = None
        self.set_screen("home")

    def press_all(self, action):
        items = self.all_items()
        if not items:
            if action == "up":
                self.focus_tab("library")
            elif action == "back":
                self.close_all()
            return
        i = self.all_index(items)
        n = len(items)
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(n - 1, i + 1)
        elif action == "up":
            if i < COLS:
                return self.focus_tab("library")
            j = i - COLS
        elif action == "down":
            j = min(n - 1, i + COLS) if i // COLS < (n - 1) // COLS else i
        elif action == "back":
            return self.close_all()
        elif action == "confirm":
            return self.choose(items[i][0])
        elif action == "y" and self.has_library:
            return self.open_itch_browse(back_to="all")
        elif action == "x" and self.has_library:
            return self.open_moonlight(back_to="all")
        elif action == "rb" and self.has_library:
            return self.open_lan_drop(back_to="all")
        elif action == "lb" and self.has_library:
            return self.open_streaming_browse(back_to="all")
        elif action == "select" and self.has_library:
            return self.open_catalog(back_to="all")
        elif action == "start":
            return self.open_options(items[i][0], "all")
        if j != i:
            self.all_key, self.all_idx = items[j][0], j
            self.log("focus_moved", screen="all", **{"from": i, "to": j})

    def all_first_row(self):
        """All games' first row in view: two rows show, and it scrolls a
        row at a time to keep the focused tile in them."""
        r = self.all_index() // COLS
        if r < self.all_row:
            self.all_row = r
        elif r > self.all_row + 1:
            self.all_row = r - 1
        return self.all_row

    def refresh_library(self):
        """Ask for everything the library screens show. A supervisor that
        predates the library answers "library" with an error, and is then
        asked again only when it reconnects."""
        if self.has_library is False:
            return
        self.sup.send(cmd="library")
        if self.has_library:
            self.refresh_details()

    def refresh_details(self):
        self.sup.send(cmd="storage")
        if self.page and not (self.page_rec and self.page_rec.get("state") in (
                "itch_preview", "catalog_preview", "gog_preview", "cloud_preview")):
            self.send_game_cmd("game", self.page)

    def send_game_cmd(self, cmd, gid, **args):
        if not self.sup.send(cmd=cmd, id=gid, **args):
            return False
        self.pending.setdefault(cmd, []).append(gid)
        return True

    def replied(self, cmd):
        q = self.pending.get(cmd)
        return q.pop(0) if q else None

    # ── Game info ──
    def open_game(self, gid):
        """Game info: the facts, why it can't be played, and its buttons
        (page_actions). B goes back where it was opened from."""
        if self.screen in ("home", "all"):
            self.page_from = self.screen
        self.page = gid
        self.page_rec = dict(self.game_rec(gid) or {"id": gid})
        self.page_sel = None
        self.page_idx = 0
        if self.page_from == "all":
            self.all_key = ("game", gid)
        else:
            self.row_key = ("game", gid)
            self.place_pending = None
        self.set_screen("game")
        self.ra_progress_requested_gid = None
        self.send_game_cmd("game", gid)
        if wave34_ui.is_ra_eligible(self.page_rec):
            self.fetch_ra_game_progress(gid)
        if lib.is_moonlight(self.page_rec):
            self.on_moonlight_game_opened(gid)
        err = lib.error_of(self.page_rec, self.downloads.get(gid))
        self.log("game_open", id=gid, state=self.page_rec.get("state"),
                 error=err.get("kind") if err else None)

    def close_game(self):
        self.page = None
        self.page_rec = None
        self.itch_preview = None
        self.itch_preview_loading = False
        self.catalog_preview = None
        self.catalog_preview_loading = False
        self.catalog_adding = False
        self.gog_preview = None
        self.gog_adding = False
        self.cloud_preview = None
        self.cloud_pinning = False
        self.ra_progress_requested_gid = None
        self.close_itch_modal()
        self.confirm = None  # a question about this game has no answer now
        self.set_screen(self.page_from)

    def page_actions(self):
        """Game info's buttons, in the old game page's order
        (library_ui.actions): first what A on its tile does, when there's
        something to do (Resume on the suspended game, Play, or Play anyway
        once the supervisor has blocked it for failing again and again;
        Download, Retry or Resume download; Cancel download); then the
        network permission (the answer that changes it, both until there
        is one), Delete and Clear save data.

        The suspended game can resume or revoke an existing network grant.
        Close game is in its Options menu. While it closes, nothing."""
        gid = self.page
        rec = self.page_rec or {}
        if rec.get("state") == "gog_preview" and self.gog_preview:
            if self.gog_adding:
                return []
            rk = self.gog_preview.get("recipe_kind") or rec.get("recipe_kind") or ""
            label = "Bridge to PortMaster" if rk == "portmaster_bridge" else "Install"
            return [(label, "gog_install")]
        if rec.get("state") == "cloud_preview" and self.cloud_preview:
            return [] if self.cloud_pinning else [("Pin to Home", "cloud_pin")]
        if rec.get("state") == "catalog_preview" and self.catalog_preview:
            return [] if self.catalog_adding else [("Download", "catalog_download")]
        if rec.get("state") == "itch_preview" and self.itch_preview:
            p = self.itch_preview
            acts = []
            if not self.itch_preview_loading:
                if p.get("purchase_required"):
                    acts.append((f"Get on itch.io ({p.get('price_text') or ''})", "itch_buy"))
                elif p.get("playable") is False:
                    pass
                else:
                    acts.append(("Download", "itch_download"))
            if p.get("page_url"):
                acts.append(("View on itch.io", "itch_page"))
            return acts
        if ("game", gid) == self.paused_key():
            if self.quitting():
                return []
            if lib.is_moonlight(rec):
                return [("Resume", "resume"), ("Disconnect", "ml_disconnect"), ("Quit PC Game", "ml_quit_remote")]
            acts = [("Resume", "resume")]
            if lib.wants_network(rec) and lib.network_choice(rec) == "allow":
                acts.append(("Deny network", "deny_network"))
            return acts
        if lib.is_moonlight(rec):
            host_name = safe(lib.moonlight_source(rec).get("host_name") or "", 60)
            play_label = f"Play on {host_name}" if host_name else "Play"
            acts = [(play_label, "play")]
            if self.moonlight_is_running_remote(rec):
                acts.append(("Quit PC Game", "ml_quit_remote"))
            acts.append((f"Stream preset: {self.moonlight_game_preset_label(gid)}", "ml_game_preset"))
            acts.append(("Unpin from Library", "ml_unpin"))
            return acts
        acts = [a for a in lib.actions(rec, self.downloads.get(gid)) if a[1] != "back"]
        if lib.state_of(rec, self.downloads.get(gid)) == "needs_data":
            acts.insert(0, ("Drop game files", "lan_drop_data"))
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if wave34_ui.is_stream_only(rec):
            acts = [a for a in acts if a[1] != "clear_save"]
            if src.get("kind") == "chiaki" and src.get("host_id"):
                insert_at = 1 if acts and acts[0][1] == "play" else 0
                acts.insert(insert_at, ("Wake console", "chiaki_wake"))
        if src.get("kind") == "itch":
            if rec.get("update_available") and rec.get("state") == "installed":
                acts.insert(1, ("Update game", "update_game"))
            elif rec.get("state") == "installed":
                acts.insert(1, ("Check for updates", "check_updates"))
            if src.get("page_url") or rec.get("url"):
                acts.append(("View on itch.io", "itch_page"))
        if gid in self.blocked:
            return [("Play anyway", "play") if a[1] == "play" else a for a in acts]
        return acts

    def page_index(self, acts=None):
        """The focused button. When it goes away (Clear save data, once
        cleared), focus stays where it was."""
        labels = [a[0] for a in (self.page_actions() if acts is None else acts)]
        if self.page_sel in labels:
            self.page_idx = labels.index(self.page_sel)
        else:
            self.page_idx = max(0, min(self.page_idx, len(labels) - 1))
        return self.page_idx

    def press_game(self, action):
        """A column of buttons, as Settings' rows: up and down, no wrap."""
        acts = self.page_actions()
        if action == "back":
            return self.close_game()
        if action == "start" and self.page and lib.is_moonlight(self.page_rec):
            self.open_picker("ml_game_preset", game_id=self.page)
            return
        if not acts:
            return
        i = self.page_index(acts)
        if action in ("up", "down"):
            j = max(0, min(len(acts) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.page_sel, self.page_idx = acts[j][0], j
                self.log("focus_moved", screen="game", **{"from": i, "to": j})
        elif action == "confirm":
            self.page_sel = acts[i][0]
            self.game_action(acts[i][1])

    def game_action(self, cmd):
        gid = self.page
        if cmd == "resume":
            self.resume("game_info")
        elif cmd == "ml_disconnect":
            self.close_suspended("game_info")
        elif cmd == "ml_quit_remote":
            self.moonlight_quit_remote(gid, "game_info")
        elif cmd == "ml_game_preset" and gid:
            self.open_picker("ml_game_preset", game_id=gid)
        elif cmd == "ml_unpin" and gid:
            self.confirm = {"cmd": "ml_unpin", "id": gid, "name": self.name_of(gid)}
            self.log("confirm_open", cmd="ml_unpin", id=gid)
        elif cmd == "play" and self.paused_key():
            self.ask_switch(("game", gid), self.name_of(gid))
        elif cmd == "play":
            self.start_play(gid)
        elif cmd == "download":
            self.download(gid)
        elif cmd == "cancel_download":
            self.log("cancel_press", id=gid)
            if not self.send_game_cmd("cancel_download", gid):
                self.say(NOT_ANSWERING)
        elif cmd in ("allow_network", "deny_network"):
            allow = cmd == "allow_network"
            self.log("network_press", id=gid, allow=allow)
            if allow:
                self.ask_network(gid)
            elif not self.set_network(gid, False):
                self.say(NOT_ANSWERING)
        elif cmd in lib.CONFIRM:
            self.ask_confirm(cmd, gid)
        elif cmd == "itch_buy" and self.itch_preview:
            self.open_itch_purchase_modal(self.itch_preview)
        elif cmd == "itch_page":
            target = self.itch_preview or self.page_rec or {}
            src = target.get("source") if isinstance(target.get("source"), dict) else {}
            url = target.get("page_url") or src.get("page_url") or target.get("url") or ""
            if url:
                self.open_itch_page_modal({**target, "page_url": url})
        elif cmd == "itch_download" and self.itch_preview:
            p = self.itch_preview
            if not self.itch_acct.get("linked"):
                self.open_itch_auth(back_to="game")
                return
            request = {"cmd": "itch_add", "game_id": p["itch_id"], "page_url": p.get("page_url")}
            if p.get("versions"):
                self.open_itch_versions(p.get("title"), p["versions"], request)
            else:
                request["upload_id"] = p.get("upload_id")
                if p.get("runtime") != "couchmix-auto":
                    request["allow_web"] = p.get("runtime") == "couchmix-web"
                self.confirm_itch_version(request, p.get("title"), p.get("needs_gamepad_warning"))
        elif cmd == "check_updates" and gid:
            self.sup.send(cmd="itch_check_updates", id=gid)
        elif cmd == "update_game" and gid:
            self.sup.send(cmd="update_game", id=gid)
        elif cmd == "catalog_download" and self.catalog_preview:
            self.start_catalog_add()
        elif cmd == "gog_install" and self.gog_preview:
            self.start_gog_add()
        elif cmd == "cloud_pin" and self.cloud_preview:
            self.start_cloud_pin()
        elif cmd == "chiaki_wake":
            src = (self.page_rec or {}).get("source")
            hid = src.get("host_id") if isinstance(src, dict) else None
            if hid and not self.sup.send(cmd="chiaki_wake", host_id=hid):
                self.say(NOT_ANSWERING)
        elif cmd == "lan_drop_data" and gid:
            self.open_lan_drop(back_to="game", target_game_id=gid)

    def ask_confirm(self, cmd, gid):
        """Delete, Clear save data or Discard download asks first; Discard
        download says how much goes (a big game's is gigabytes)."""
        self.confirm = {"cmd": cmd, "id": gid, "name": self.name_of(gid)}
        if cmd == "discard_download":
            self.confirm["size"] = lib.kept_size(self.game_rec(gid) or {})
        self.log("confirm_open", cmd=cmd, id=gid)

    def start_play(self, gid):
        """Play: Play anyway resets a block, and a game that wants the
        network asks first."""
        self.log("play_press", id=gid, anyway=gid in self.blocked)
        if gid in self.blocked:
            self.blocked.discard(gid)
            self.sup.send(cmd="reset_failures", game=gid)
        launch = {"cmd": "launch", "game": gid}
        rec = self.game_rec(gid) or {}
        if gid in self.network_pending:
            self.say("The console is still saving the network choice.")
            return
        if lib.asks_first(rec):
            self.ask_network(gid, launch)
        else:
            self.play(launch)

    def ask_network(self, gid, launch=None):
        rec = self.game_rec(gid) or {}
        if gid in self.network_pending:
            self.say("The console is still saving the network choice.")
            return
        self.confirm = {"cmd": "network", "id": gid, "name": self.name_of(gid),
                        "endpoints": lib.endpoints(rec), "network_policy_hash": rec["network_policy_hash"],
                        "launch": launch}
        self.log("confirm_open", cmd="network", id=gid)

    def answer_network(self, allow):
        """Keep the launch pending until the server confirms a durable choice."""
        c = self.confirm
        self.log("network_answer", id=c["id"], allow=allow)
        if not self.set_network(c["id"], allow, launch=c["launch"], dialog=c,
                                policy_hash=c["network_policy_hash"]):
            self.confirm = None
            self.say(NOT_ANSWERING)
            return
        c["waiting"] = True

    def set_network(self, gid, allow, launch=None, dialog=None, policy_hash=None):
        if gid in self.network_pending:
            self.say("The console is still saving the network choice.")
            return True
        policy_hash = policy_hash or (self.game_rec(gid) or {}).get("network_policy_hash")
        if not policy_hash or not self.sup.send(cmd="set_network", id=gid, allow=allow,
                                                expected_policy_hash=policy_hash):
            return False
        self.network_pending[gid] = {"allow": allow, "policy_hash": policy_hash, "launch": launch,
                                     "dialog": dialog}
        return True

    def on_network(self, msg):
        gid = msg.get("id")
        request = self.network_pending.pop(gid, None) if isinstance(gid, str) else None
        if request is None:
            return  # unrelated or late reply; it must never initiate a launch
        still_asking = self.confirm is request["dialog"] and self.confirm is not None
        if still_asking:
            self.confirm = None
        choice = "allow" if request["allow"] else "deny"
        policy_hash = request["policy_hash"]
        acknowledged = (msg.get("ok") is True and msg.get("network") == choice
                        and msg.get("network_policy_hash") == policy_hash
                        and msg.get("network_grant_hash") == policy_hash)
        current = self.game_rec(gid) or {}
        if acknowledged and current.get("network_policy_hash") == policy_hash:
            for rec in self.games + ([self.page_rec] if self.page_rec else []):
                if rec.get("id") == gid and rec.get("network_policy_hash") == policy_hash:
                    rec.update(network=choice, network_grant_hash=policy_hash)
            if self.page == gid:
                self.page_sel = "Deny network" if request["allow"] else "Allow network"
            if request["launch"] and still_asking and self.state == "idle":
                self.play(request["launch"])
            return
        error = msg if not msg.get("ok") else {"error": "policy_changed"}
        if msg.get("error") == "storage_error":
            if not request["allow"] and self.game == gid and self.state != "idle":
                self.say("Offline for this play. Could not save the choice; it may connect next time.")
            else:
                self.say("The network choice couldn't be saved. Try again.")
        else:
            self.say(lib.command_error(error, self.other_game))
        self.log("command_refused", cmd="set_network", id=gid, error=msg.get("error"),
                 detail=msg.get("detail"))
        self.refresh_library()  # and the page: what the supervisor kept

    # ── launching ──
    def play(self, cmd):
        """Clear the window, then launch: backend.py sends it once a clear
        frame is out (send_launch), so a later Home raises an empty window
        over the game, not a stale library."""
        if not self.sup.up:
            self.say(NOT_ANSWERING)
            return
        self.launch_cmd = cmd
        self.begin_launch({k: cmd[k] for k in ("game", "cart") if k in cmd})
        self.log("play", **{k: v for k, v in cmd.items() if k != "cmd"})
        self.check_sleep()

    def begin_launch(self, what):
        """What the starting screen names. Its clock starts with the first
        launch of an episode; a restart's second launch carries on."""
        if self.starting is None:
            self.starting_since = self.clock()
            # Wake a refresh then: the starting screen comes up, and later
            # says it's taking a while. A little after: Qt's timers can
            # fire up to 5% early.
            self.timer(LAUNCH_SHOW_S + 0.06, lambda: None)
            self.timer(LAUNCH_SLOW_S + 0.06, lambda: None)
        self.starting = {**(self.starting or {}), **{k: v for k, v in what.items() if v is not None}}

    def raise_cleared(self):
        """The window is clear, and frozen on it (backend.py), with the
        game's first frame out: the supervisor may raise the game now."""
        if self.raise_held and self.state == "running":
            self.raise_held = False
            self.log("cleared_sent", state=self.state)
            self.sup.send(cmd="cleared")

    def send_launch(self, via="frame"):
        cmd, self.launch_cmd = self.launch_cmd, None
        if not cmd:
            return
        self.log("launch_sent", via=via)
        if self.sup.send(**cmd):
            self.launch_waiting = True  # clear until the state changes or it fails
        else:
            self.say(NOT_ANSWERING)

    def cancel_launch(self, source):
        """B on the starting screen (milestone 016): the supervisor stops the
        launch as Close game would (its quit: SIGTERM, then a kill), which
        doesn't count toward the failure block, and the screens are back
        where they were at once. Nothing on them takes a press until the
        cancelled game has gone (cancelling)."""
        s = self.starting or {}
        self.log("launch_cancel", source=source, game=s.get("game"), cart=s.get("cart"), state=self.state,
                 waited_s=round(self.clock() - self.starting_since, 2) if self.starting_since else None)
        if self.launch_cmd:  # not sent yet: nothing to stop
            self.launch_cmd = None
            self.starting = None
            self.ml_waking = None
            self.check_sleep()
            self.flush_achievement_toasts()
            return
        if self.sup.send(cmd="quit", t=self.clock()):
            self.cancelling = True
            self.ml_waking = None
            self.flush_achievement_toasts()
        else:
            self.say(NOT_ANSWERING)

    def launch_failed(self):
        self.launch_cmd = None
        self.launch_waiting = False
        self.cancelling = False
        self.ml_waking = None
        if self.state not in GAME_FRONT:
            self.starting = None
        self.flush_achievement_toasts()

    # ── add a game ──
    def open_add(self):
        # A URL can take a couple of hundred presses, so one press of B
        # mustn't throw it away: what was typed comes back, and Clear
        # starts over.
        self.kb = osk.Keyboard(self.add_draft) if self.add_draft else osk.Keyboard()
        self.add_shortcut = None
        self.add_restored = bool(self.add_draft)
        self.add_error = None
        self.add_pending = None
        self.add_opened = self.clock()
        self.all_key = ("add",)
        self.set_screen("add")
        self.log("add_open", draft=bool(self.add_draft))

    def close_add(self):
        """Back to All games, where Add a game is."""
        if self.kb:
            self.add_draft = self.kb.text if self.kb.text != osk.PREFILL else None
        self.kb = None
        self.add_shortcut = None
        self.set_screen("all")

    def press_add(self, action):
        kb = self.kb
        if action == "back":
            self.log("add_cancel", took_s=round(self.clock() - self.add_opened, 2),
                     kept=kb.text != osk.PREFILL)
            self.close_add()
            return
        if self.add_pending:
            return  # waiting for the supervisor's answer
        if self.add_shortcut is not None:
            if action in ("left", "right"):
                nxt = 0 if action == "left" else 1
                if nxt != self.add_shortcut:
                    old = self.add_shortcut
                    self.add_shortcut = nxt
                    self.log("focus_moved", screen="add", **{"from": ["shortcut", old], "to": ["shortcut", nxt]})
            elif action == "down":
                self.add_shortcut = None
                kb.focus_field()
                self.log("focus_moved", screen="add", **{"from": "shortcut", "to": [kb.row, kb.goal]})
            elif action == "up":
                self.add_shortcut = None
                kb.row = len(kb.layout) - 1
                self.log("focus_moved", screen="add", **{"from": "shortcut", "to": [kb.row, kb.goal]})
            elif action == "confirm":
                choice = self.add_shortcut
                if choice == 0:
                    self.open_itch_browse(back_to="add")
                else:
                    self.open_moonlight(back_to="add")
            return
        before = kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action == "up" and kb.row == osk.FIELD and kb.text in ("", osk.PREFILL):
            self.add_shortcut = 0
            self.log("focus_moved", screen="add", **{"from": [kb.row, kb.goal], "to": ["shortcut", 0]})
            return
        if action in moves:
            focus = (kb.row, kb.goal)
            kb.move(*moves[action])
            if (kb.row, kb.goal) != focus:
                self.log("focus_moved", screen="add", **{"from": list(focus), "to": [kb.row, kb.goal]})
        elif action == "confirm":
            if kb.press() == "submit":
                return self.submit_add()
        elif action == "start":
            return self.submit_add()
        elif action == "x":
            kb.backspace()
        elif action == "delete":
            kb.delete()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.text != before:
            self.add_error = None

    def type_text(self, text, paste=False):
        """Text from a real keyboard, or the clipboard. Not while a BlueZ
        prompt is over the keyboard: that takes yes or no."""
        if not self.typing():
            return
        if self.pmenu and self.pmenu.get("editor") == "name":
            form = self.pmenu["form"]
            if form.pending is None and form.kb.type_text(text, paste=paste):
                form.kb.focus_field()
                form.error = None
            return
        if self.screen == "profile":
            f = self.pform
            if f.pending or self.confirm:
                return
            if f.kb.type_text(text, paste=paste):
                f.kb.focus_field()
                f.area, f.error = "field", None  # Enter saves
            return
        if self.screen == "wifipass":
            if self.wifi["kb"].type_text(text, paste=paste):
                self.wifi["kb"].focus_field()  # Enter joins
                self.wifi["error"] = None
            return
        if self.screen == "gog" and self.gog_code_kb:
            if self.gog_code_kb.type_text(text, paste=paste):
                self.gog_code_kb.focus_field()
                self.gog_code_error = ""
            return
        if self.screen == "consolepair":
            if self.consolepair_kb:
                if self.consolepair_kb.type_text(text, paste=paste):
                    self.consolepair_kb.focus_field()
                    self.consolepair_osk_error = ""
                return
            if isinstance(text, str) and text:
                cleaned = osk.clean(text.strip()[:512]) if paste else text
                if cleaned:
                    self.type_consolepair(cleaned)
            return
        if self.screen == "moonlight_pair" and self.ml_pair_mode == "manual_ip" and self.ml_pair_kb:
            if self.ml_pair_kb.type_text(text, paste=paste):
                self.ml_pair_kb.focus_field()
                self.ml_pair_ip_error = ""
            return
        if self.add_pending:
            return
        n = self.kb.type_text(text, paste=paste)
        if paste:
            self.log("paste", chars=n)
            if not n:
                self.add_error = "There's nothing to paste."
        if n:
            # Typing on a real keyboard: the field takes focus, so Enter adds.
            self.add_shortcut = None
            self.kb.focus_field()
            self.add_error = None

    def typing(self):
        """Is a real keyboard typing into Add a game's field, a profile's
        name, a Wi-Fi password, or PlayStation pairing?"""
        if self.prompt or self.look() != "content":
            return False
        if self.text_kb():
            return True
        if (self.screen == "consolepair" and isinstance(self.consolepair, dict)
                and not self.consolepair.get("pairing") and not self.confirm
                and not self.power_menu and not self.power_ask and not self.pmenu):
            return True
        return False

    def text_kb(self):
        """The keyboard a real keyboard types into here, or None."""
        if self.pmenu and self.pmenu.get("editor") == "name":
            return self.pmenu["form"].kb
        if self.screen == "add":
            return self.kb
        if self.screen == "moonlight_pair" and self.ml_pair_mode == "manual_ip" and self.ml_pair_kb:
            return self.ml_pair_kb
        if self.screen == "consolepair" and self.consolepair_kb:
            return self.consolepair_kb
        if self.screen == "gog" and self.gog_code_kb:
            return self.gog_code_kb
        if self.screen == "profile" and self.pform and self.pform.area != "avatars":
            return self.pform.kb
        if self.screen == "wifipass" and self.wifi:
            return self.wifi.get("kb")
        return None

    def caret_home_end(self, end):
        if self.typing():
            kb = self.text_kb()
            if kb:
                kb.caret_end() if end else kb.caret_home()

    def send_add(self, **request):
        self.add_error = None
        if self.sup.send(**request):
            sent = self.add_pending = self.clock()
            self.timer(ADD_TIMEOUT_S, lambda: self.add_timeout(sent))
            return True
        self.add_error = NOT_ANSWERING
        return False

    def submit_add(self):
        kb = self.kb
        if not kb.ready():
            self.add_error = "Type the game's address first."
            return
        url = self.add_url = kb.value()
        self.log("add_submit", url=url, took_s=round(self.clock() - self.add_opened, 2),
                 inputs=kb.inputs, typed=kb.typed, pasted=kb.pasted)
        self.send_add(cmd="add", url=url)

    def add_timeout(self, sent):
        if self.add_pending == sent:
            self.add_pending = None
            self.add_error = "The console didn't answer. Try again."

    # ── profiles (milestone 017) ──
    def current(self):
        """The active profile, {id, name, avatar}, or None."""
        return next((p for p in self.profiles if p["id"] == self.profile), None)

    def profile_name(self, pid):
        p = next((p for p in self.profiles if p["id"] == pid), None)
        return p["name"] if p else "That profile"

    def on_profiles(self, msg):
        """The supervisor's list, in reply to "profiles" or as its event
        after any change: who's here, and who's playing."""
        if not msg.get("ok", True):
            if "unknown command" in str(msg.get("error")):
                self.has_profiles = False  # one from before profiles: the old avatar, no menu
            return
        old = self.profile
        ps = []
        listed = dicts(msg.get("profiles"))[:prof.MAX * 2]
        for p in listed:
            pid = string(p.get("id"))
            if pid and pid not in {q["id"] for q in ps}:
                ps.append({"id": safe(pid, 64), "name": safe(p.get("name") or "Player", 40),
                           "avatar": prof.avatar_index(p)})
        self.legacy_profile_colors = any("color" in p for p in listed)
        old_tiles = self.pmenu_items() if self.pmenu else []
        self.profiles = ps
        self.has_profiles = True
        ids = [p["id"] for p in ps]
        active = string(msg.get("active"))
        self.profile = active if active in ids else (ids[0] if ids else None)
        if old_tiles:
            tile = old_tiles[min(self.pmenu["idx"], len(old_tiles) - 1)]
            tiles = self.pmenu_items()
            self.pmenu["idx"] = tiles.index(tile) if tile in tiles else min(self.pmenu["idx"], len(tiles) - 1)
        if self.picker and self.picker["kind"] == "profile" and self.picker["pid"] not in ids:
            self.picker = None
        for pid in list(self.places):
            if pid not in ids:
                del self.places[pid]  # deleted, and its place with it
        if old is None and self.place_saved and self.place_saved.get("profile") not in (None, self.profile):
            # The place restored is another profile's (one chosen elsewhere
            # since): that one's is kept, and this one's comes in.
            old = self.place_saved["profile"]
        if old is not None and old != self.profile:
            self.profile_changed(old)
        if self.pform and self.pform.pid and self.pform.pid not in ids:
            self.close_pform("gone")
        if self.whos and len(ps) < 2:
            self.close_whos("one_left")
        self.setup_profiles()
        self.check_boot()

    def profile_changed(self, old):
        """Another profile is playing: home's place is each profile's own
        (its recent games come in their order with the library). Ours (the
        menu, Who's playing, a new profile): home, from the start of the
        row unless that profile was somewhere."""
        new = self.profile
        if old in {p["id"] for p in self.profiles}:
            self.places[old] = {"focus": self.row_key, "index": self.row_idx}
        p = self.places.pop(new, None) or {"focus": None, "index": 0}
        self.row_key, self.row_idx = p["focus"], p["index"]
        if self.place_pending is not None:
            self.place_pending = dict(p)
        self.log("profile", id=new, **{"from": old}, ours=self.profile_sent == new)
        self.close_itch_modal()
        if self.confirm and self.confirm.get("cmd") == "itch_web_warn":
            self.confirm = None
        self.itch_lib_games = []
        self.itch_lib_collections = []
        self.itch_acct = {}
        self.pmenu = None
        self.refresh_itch_status()
        self.on_wave34_profile_changed()
        if self.profile_sent == new:
            self.profile_sent = None
            if self.at_screens() and self.screen in ("home", "whos", "profile"):
                self.to_home()
                self.row_key, self.row_idx = p["focus"], p["index"]
        if self.place_pending is None:
            self.keep_place()

    def check_boot(self):
        """Who's playing, once a boot, when the profiles first come in with
        two or more of them and nothing is in front."""
        if self.boot_checked or not self.has_profiles or not self.state_known:
            return
        self.boot_checked = True
        if self.boot_path:
            try:
                st = os.lstat(self.boot_path)
            except FileNotFoundError:
                st = None
            except OSError as e:
                self.log("boot_mark_error", error=str(e))
                st = None
            if st is not None:
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                    return
                self.log("boot_mark_error", error=f"unsafe boot mark path: {self.boot_path}")
            else:
                try:
                    write_boot_mark(self.boot_path, f"{self.profile or ''}\n")
                except OSError as e:
                    self.log("boot_mark_error", error=str(e))
        if len(self.profiles) >= 2 and self.at_screens() and not self.powering and not self.setup_wanted:
            self.open_whos("boot")

    def send_profile(self, pid):
        """set_profile: the supervisor switches, and its profiles event
        brings home (profile_changed)."""
        self.log("profile_set_sent", id=pid, **{"from": self.profile})
        if self.sup.send(cmd="set_profile", id=pid):
            self.profile_sent = pid
        else:
            self.say(NOT_ANSWERING)

    def choose_profile(self, pid, source):
        """A on a profile: the menu's, Who's playing's, or a new one's. The
        one playing already: home. Another, with a game suspended: close
        it first? (Its save is its profile's.) Otherwise switch."""
        self.pmenu = None
        self.log("profile_press", id=pid, source=source, active=self.profile)
        if pid == self.profile:
            if self.screen in ("home", "whos", "profile"):
                paused = self.paused_key()
                self.to_home()
                if paused:
                    self.row_key, self.row_idx = paused, 0
                    self.place_pending = None
            return
        if self.state == "paused":
            self.confirm = {"cmd": "profile_switch", "id": pid, "name": self.profile_name(pid),
                            "play": ("profile", pid), "paused": self.title_of({"game": self.game, "cart": self.cart})}
            self.log("confirm_open", cmd="profile_switch", id=pid)
            return
        self.send_profile(pid)

    def on_profile_reply(self, rt, msg):
        inline = self.pmenu.get("form") if self.pmenu and rt == "edit_profile" else None
        f = inline or self.pform
        if f and rt in ("add_profile", "edit_profile"):
            f.pending = None
        if not msg.get("ok"):
            err = string(msg.get("error")) or ""
            self.log("command_refused", cmd=rt, error=err, detail=msg.get("detail"))
            if err == "game":
                text = f"Close {self.title_of({'game': self.game, 'cart': self.cart})} first."
            else:
                text = PROFILE_ERRORS.get(err) or safe(msg.get("detail") or err or "That didn't work.", 200)
            if f and rt in ("add_profile", "edit_profile") and (inline or self.screen == "profile"):
                f.error = text
            else:
                self.say(text)
            if rt == "set_profile":
                self.profile_sent = None
            elif rt == "delete_profile":
                self.profile_deleting = None
            return
        if rt == "add_profile" and f and self.screen == "profile" and f.setup:
            self.log("profile_form_close", why="added", setup=True)
            self.pform = None
            self.setup_profile_saved()
        elif rt == "add_profile":
            pid = string(msg.get("id"))
            if f and self.screen == "profile":
                self.close_pform("added")
            if pid:
                self.choose_profile(pid, "added")
        elif inline:
            self.pmenu.pop("form")
            self.pmenu.pop("editor")
        elif rt == "edit_profile" and f and self.screen == "profile" and f.setup:
            self.log("profile_form_close", why="saved", setup=True)
            self.pform = None
            self.setup_profile_saved()
        elif rt == "edit_profile" and f and self.screen == "profile":
            self.close_pform("saved")
        elif rt == "delete_profile":
            name, was_active = self.profile_deleting or ("the profile", False)
            self.profile_deleting = None
            self.say(f"Deleted {name}.")
            if self.screen == "profile":
                self.close_pform("deleted")
            if was_active and len(self.profiles) >= 2:
                self.open_whos("deleted")
            elif not was_active and self.screen == "home":
                self.open_pmenu()

    # The profile menu, under the avatar.
    def pmenu_items(self):
        """Player tiles followed by the add tile while there is room."""
        items = [("profile", p["id"]) for p in self.profiles]
        if len(items) < prof.MAX:
            items.append(("add", None))
        return items

    def open_pmenu(self):
        if not self.has_profiles or not self.current():
            return
        ids = [p["id"] for p in self.profiles]
        self.pmenu = {"idx": ids.index(self.profile), "section": 2, "inside": False, "linkedRow": 0}
        self.refresh_itch_status()
        self.refresh_ra_status()
        self.refresh_gog_status()
        self.log("profile_menu_open", profiles=len(ids), active=self.profile)

    def press_pmenu(self, action):
        menu = self.pmenu
        if not menu["inside"]:
            if action == "back" or (action == "up" and menu["section"] == 0):
                self.focus_tab("avatar")
            elif action in ("up", "down"):
                menu["section"] = min(2, max(0, menu["section"] + (1 if action == "down" else -1)))
            elif action in ("confirm", "right"):
                menu["inside"] = True
                if menu["section"] == 0:
                    self.log("profile_form_open", id=self.profile, deletable=self.profile_deletable())
            return
        if menu["section"] == 0:
            return self.press_profile_editor(action)
        if action == "back" or (action == "left" and
                                (menu["section"] == 1 or menu["idx"] % prof.GRID_COLUMNS == 0)):
            menu["inside"] = False
            return
        if menu["section"] == 1:
            row = max(0, min(menu.get("linkedRow", 0), 2))
            if action in ("up", "down"):
                menu["linkedRow"] = max(0, min(2, row + (1 if action == "down" else -1)))
                return
            if action == "confirm":
                if row == 0:
                    if self.itch_acct.get("linked"):
                        self.confirm = {"cmd": "itch_unlink", "id": self.profile, "name": self.profile_name(self.profile)}
                    else:
                        self.pmenu = None
                        self.open_itch_auth(back_to="profile_menu")
                elif row == 1:
                    if self.ra_acct.get("linked"):
                        self.confirm = {"cmd": "ra_unlink", "id": self.profile, "name": self.profile_name(self.profile)}
                    else:
                        self.pmenu = None
                        self.open_lan_drop(back_to="profile_menu", auth_mode="retroachievements")
                elif row == 2:
                    if self.gog_acct.get("linked"):
                        self.confirm = {"cmd": "gog_unlink", "id": self.profile, "name": self.profile_name(self.profile)}
                    else:
                        self.pmenu = None
                        self.open_gog_browse(back_to="profile_menu", start_auth=True)
            return
        tiles = self.pmenu_items()
        last = len(tiles) - 1
        i = self.pmenu["idx"]
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(last, i + 1)
        elif action in ("up", "down"):
            columns = prof.GRID_COLUMNS
            row_start = i - i % columns
            next_start = row_start + (-columns if action == "up" else columns)
            if next_start < 0:
                return self.focus_tab("avatar")
            if next_start <= last:
                # The last row is centered. Move to its nearest visible column.
                count = min(columns, len(tiles) - row_start)
                next_count = min(columns, len(tiles) - next_start)
                # Truncate half-column ties symmetrically for the return trip.
                offset = int((next_count - count) / 2)
                j = next_start + max(0, min(next_count - 1, i % columns + offset))
        elif action == "confirm":
            kind, pid = tiles[i]
            if kind == "add":
                self.pmenu = None
                self.open_pform(None)
            else:
                self.choose_profile(pid, "menu")
        if j != i:
            self.pmenu["idx"] = j
            self.log("focus_moved", screen="profile_menu", **{"from": i, "to": j})

    def press_profile_editor(self, action):
        menu = self.pmenu
        form = menu.get("form")
        if form:
            if form.pending is not None:
                return
            if action == "back":
                menu.pop("form")
                menu.pop("editor")
                return
            kb = form.kb
            if menu["editor"] == "avatar":
                if action in osk.MOVES:
                    form.move(*osk.MOVES[action])
                elif action == "confirm":
                    form.avatar = form.avatar_cursor
                    self.submit_pform(form)
            elif action in osk.MOVES:
                kb.move(*osk.MOVES[action])
            elif action == "x":
                kb.backspace()
            elif action == "delete":
                kb.delete()
            elif action == "y":
                kb.toggle_shift()
            elif action in ("lb", "rb"):
                kb.caret(-1 if action == "lb" else 1)
            elif action == "start" or (action == "confirm" and kb.press() == "submit"):
                self.submit_pform(form)
            return

        last = 2 if self.profile_deletable() else 1
        row = min(menu.get("editRow", 0), last)
        if action in ("back", "left"):
            menu["inside"] = False
        elif action in ("up", "down"):
            menu["editRow"] = min(last, max(0, row + (1 if action == "down" else -1)))
        elif action == "confirm":
            player = self.current()
            if row == 2:
                self.confirm = {"cmd": "delete_profile", "id": self.profile, "name": player["name"]}
                self.log("confirm_open", cmd="delete_profile", id=self.profile)
            else:
                form = prof.Form(self.profile, player["name"], avatar=player["avatar"])
                if row == 1:
                    form.area = "avatars"
                menu.update(editor="avatar" if row else "name", form=form)

    def profile_deletable(self):
        return len(self.profiles) > 1 and self.state != "paused"

    # Add profile and Edit profile.
    def open_pform(self, pid):
        """The name keyboard and avatar chooser. Edit has Delete profile,
        unless it's the last profile, or its game is suspended (that save
        is its)."""
        if pid:
            p = next((p for p in self.profiles if p["id"] == pid), None)
            if not p:
                return
            self.pform = prof.Form(pid, p["name"],
                                   deletable=len(self.profiles) > 1 and self.state != "paused", avatar=p["avatar"])
        else:
            self.pform = prof.Form(avatar=prof.random_avatar(self.profiles))
        self.bar = "avatar"  # where B comes back to
        self.set_screen("profile")
        self.log("profile_form_open", id=pid, deletable=self.pform.deletable)

    def close_pform(self, why):
        self.log("profile_form_close", why=why)
        pid = self.pform.pid if self.pform else None
        self.pform = None
        if self.screen == "profile":
            self.set_screen("home")
            if why in ("cancel", "saved"):
                self.open_pmenu()
                tiles = self.pmenu_items()
                tile = ("profile", pid) if pid else ("add", None)
                if self.pmenu and tile in tiles:
                    self.pmenu["idx"] = tiles.index(tile)

    def press_pform(self, action):
        f = self.pform
        if f is None:
            return self.set_screen("home")
        if f.area == "avatars":
            if action == "back":
                f.area = "avatar"
            elif action == "confirm":
                f.press()
            elif action in osk.MOVES:
                f.move(*osk.MOVES[action])
            return
        if action == "back":
            if f.setup:
                self.pform = None
                return self.setup_back()
            return self.close_pform("cancel")
        if f.pending:
            return  # waiting for the supervisor's answer
        kb, before = f.kb, f.kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            focus = f.focus()
            f.move(*moves[action])
            if f.focus() != focus:
                self.log("focus_moved", screen="profile", **{"from": focus, "to": f.focus()})
        elif action in ("confirm", "start"):
            what = f.press() if action == "confirm" else "submit"
            if what == "submit":
                return self.submit_pform()
            if what == "delete":
                self.confirm = {"cmd": "delete_profile", "id": f.pid, "name": self.profile_name(f.pid)}
                self.log("confirm_open", cmd="delete_profile", id=f.pid)
        elif action == "x":
            kb.backspace()
        elif action == "delete":
            kb.delete()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.text != before:
            f.error = None

    def submit_pform(self, form=None):
        f = form or self.pform
        name = f.kb.value()
        if not name:
            f.error = "Type a name first."
            return
        if any(p["name"].lower() == name.lower() and p["id"] != f.pid for p in self.profiles):
            f.error = PROFILE_ERRORS["name_taken"]
            return
        if f.setup and not f.pid:
            # The setup renames the first profile, which isn't in yet: an
            # add_profile would make a second one (milestone 018's review).
            if self.has_profiles is False:
                self.log("profile_form_close", why="no_profiles", setup=True)
                self.pform = None
                return self.setup_profile_saved()  # a supervisor without profiles: nothing to name
            f.error = netsetup.WAITING
            return
        cmd = {"cmd": "edit_profile", "id": f.pid} if f.pid else {"cmd": "add_profile"}
        if not f.pid and self.legacy_profile_colors:
            cmd["color"] = 0
        self.log("profile_submit", id=f.pid, name=name, avatar=f.avatar)
        if self.sup.send(**cmd, name=name, avatar=f.avatar):
            sent = f.pending = self.clock()
            self.timer(ADD_TIMEOUT_S, lambda: self.pform_timeout(f, sent))
        else:
            f.error = NOT_ANSWERING

    def pform_timeout(self, form, sent):
        if form.pending == sent:
            form.pending = None
            form.error = "The console didn't answer. Try again."

    # Who's playing.
    def open_whos(self, why):
        """Every profile's avatar, the one playing focused, so one A carries
        on. Over the pairing screen it waits for that to close."""
        if len(self.profiles) < 2 or self.powering or self.setup:
            return
        ids = [p["id"] for p in self.profiles]
        self.whos = {"idx": ids.index(self.profile) if self.profile in ids else 0, "why": why}
        if self.screen == "pairing" and self.at_screens():
            self.pair_return = "whos"
            self.log("whos_due", why=why)
            return
        self.close_screens()
        self.set_screen("whos")
        self.log("whos_open", why=why, profiles=len(ids), focus=self.profile)

    def close_whos(self, why):
        self.log("whos_close", why=why)
        self.whos = None
        if self.screen == "whos":
            self.set_screen("home")

    def press_whos(self, action):
        """Left and right along the avatars, A plays as the one focused.
        Nothing else: someone has to say who's playing."""
        if not self.whos:
            return self.set_screen("home")
        n = len(self.profiles)
        i = self.whos["idx"] = max(0, min(self.whos["idx"], n - 1))
        if action in ("left", "right"):
            j = max(0, min(n - 1, i + (1 if action == "right" else -1)))
            if j != i:
                self.whos["idx"] = j
                self.log("focus_moved", screen="whos", **{"from": i, "to": j})
        elif action == "confirm" and n:
            self.choose_profile(self.profiles[i]["id"], "whos")

    # ── pairing ──
    def open_pairing(self, why):
        """Up until the player closes it, whatever opened it: "menu"
        (Settings' Pair a controller) or "no_controller" (nothing
        connected, after the grace). Closed, it goes back to Settings'
        Controllers, or else home (with the game suspended, if one is)."""
        if self.state in GAME_FRONT or self.powering or not self.state_known:
            return False
        if self.screen == "pairing" and self.at_screens():
            return True
        if self.setup:
            self.pair_return = "setup"  # back to the step it came over (the first step is this screen)
        elif self.screen == "settings" and self.section() == "controllers" and self.at_screens():
            self.pair_return = "settings"
        elif self.screen == "whos" and self.whos:
            self.pair_return = "whos"  # someone still has to say who's playing
        else:
            self.pair_return = "home"
        self.log("pair_open", why=why, state=self.state, pads=len(self.connected()))
        self.confirm = None  # a question about what was under it has no answer now
        self.opts = None
        self.picker = None
        self.pmenu = None
        if self.screen == "add":
            self.close_add()
        elif self.screen == "order":
            self.close_order("pairing")
        elif self.screen == "padtest":
            self.close_padtest("pairing")
        elif self.screen == "profile":
            self.close_pform("pairing") if not (self.pform and self.pform.setup) else None
        elif self.screen == "wifipass":
            self.inp.send(cmd="quiet", on=False)
            self.wifi = None
        elif self.screen == "wifijoin":
            self.join_screen_closed()
            self.wifi = None
        self.page = self.page_rec = None
        self.pair_why = why
        self.pair_pads = {}
        self.pair_error = None
        self.no_pad_armed = False
        self.set_screen("pairing")
        self.sync_pairing()
        return True

    def close_pairing(self, why):
        """B, or Done: back where it came from. A game taking the screen
        closes it too (why "game")."""
        if self.screen != "pairing":
            return
        new = [a for a, p in self.pair_pads.items() if p["state"] != "failed"]
        self.log("pair_close", why=why, state=self.state, paired=len(new), pads=len(self.connected()))
        back = self.pair_return
        self.pair_pads = {}
        self.pair_error = None
        if back == "setup" and self.setup and why not in ("game", "home"):
            if self.setup["step"] == 1:
                self.setup_go(2)  # Next
            else:
                self.setup_show()
        elif back == "settings" and why not in ("game", "home"):
            self.set_screen("settings")  # on Controllers, where it was
        elif back == "whos" and self.whos and why != "home":
            self.set_screen("whos")
            i = max(0, min(self.whos["idx"], len(self.profiles) - 1))
            focus = self.profiles[i]["id"] if self.profiles else None
            self.log("whos_open", why=self.whos["why"], profiles=len(self.profiles), focus=focus)
        else:
            self.set_screen("home")
        self.sync_pairing()  # the scanning stops first
        if self.screen == "settings":
            self.bt.send(cmd="list")

    def press_pairing(self, action):
        """B closes it, and so does A (Done, the screen's one button);
        nothing else does: it stays however many pads pair. As the first
        step of the setup, A is Next and B does nothing."""
        if self.setup_first_step():
            if action == "confirm":
                self.close_pairing("done")
            return
        if action in ("back", "confirm"):
            self.close_pairing("done" if action == "confirm" else "back")

    def setup_first_step(self):
        return bool(self.setup) and self.setup["step"] == 1 and self.screen == "pairing"

    def pair_wanted(self):
        """A session runs while the pairing screen is up, and only then:
        scanning disturbs a connected pad (milestone 012, finding 5)."""
        return (self.screen == "pairing" and self.at_screens() and bool(self.bt.up) and not self.powering)

    def sync_pairing(self):
        """Start or stop our session to match the screen."""
        want = self.pair_wanted()
        if want and self.pair_session is None and not self.pair_stale and (
                self.pair_retry_at is None or self.clock() >= self.pair_retry_at):
            self.pair_retry_at = None
            self.pair_n += 1
            if self.bt.send(cmd="pair_start", multi=True, rssi_min=PAIR_RSSI_MIN):
                self.pair_starts.append(self.pair_n)
                self.pair_session = {"n": self.pair_n, "id": None}
                self.log("pair_start_sent", n=self.pair_n)
        elif not want and self.pair_session is not None:
            self.log("pair_cancel_sent", session=self.pair_session["id"])
            self.bt.send(cmd="pair_cancel")
            self.pair_session = None
        if not want:
            self.pair_retry_at = None

    def liven_pairing(self, why):
        """Someone's back at the pairing screen (woke it, or plugged in a
        display): bring discovery back to fast bursts and let pads that
        failed earlier try again."""
        if self.pair_session is not None and self.pair_wanted():
            if self.bt.send(cmd="pair_liven"):
                self.log("pair_liven_sent", session=self.pair_session["id"], why=why)

    def pair_retry(self, at):
        if self.pair_retry_at == at:
            self.pair_retry_at = None
            self.sync_pairing()

    def retry_later(self):
        at = self.pair_retry_at = self.clock() + PAIR_RETRY_S
        self.timer(PAIR_RETRY_S + 0.06, lambda: self.pair_retry(at))

    def ours(self, msg):
        """A session event from our session. couchmix-bt's events carry
        its id, and its reply to a pair_start comes before any event of the
        session it starts, so an event naming a session is ours only once
        the reply has said that one's ours. Not one from a session we
        cancelled: closing the screen and opening it again at once, the old
        one's session_done comes before the new one's reply. Nor from
        whatever we cancelled before couchmix-bt restarted, which numbers
        its sessions from 1 again, so no list of cancelled ids would do. An
        event with no id (couchmix-bt from before ids) is taken as ours."""
        s, sid = self.pair_session, msg.get("session")
        if s is None:
            return False
        return sid is None or s["id"] == sid

    def on_pair_start(self, msg):
        n = self.pair_starts.pop(0) if self.pair_starts else None
        s = self.pair_session
        session = msg.get("session") if isinstance(msg.get("session"), dict) else {}
        if s is None or s["n"] != n:
            return  # cancelled meanwhile: the pair_cancel after it stops it
        if msg.get("ok"):
            sid = session.get("id")
            s["id"] = sid if isinstance(sid, int) and not isinstance(sid, bool) else None
            self.pair_error = None
            return
        self.pair_session = None
        self.log("pair_refused", error=msg.get("error"), session=session or None)
        if session:
            # Someone else's session: one a launcher before this one left
            # running, or a tool's. The screen's comes first.
            self.pair_stale = True
            self.bt.send(cmd="pair_cancel")
        else:
            self.pair_error = f"Can't pair right now: {safe(msg.get('error') or 'Bluetooth said no', 120)}."
            self.retry_later()

    def on_pair_done(self, msg):
        result = string(msg.get("result"))
        if self.ours(msg):
            self.pair_session = None
            self.log("pair_done", result=result, session=msg.get("session"))
            if self.pair_wanted():
                # It ended without our pair_cancel: start another. One that
                # paired a pad and stopped (couchmix-bt before multi-pad
                # sessions) or was cancelled from elsewhere goes again now;
                # a failure, after a while.
                if result in ("paired", "timeout", "canceled", None):
                    self.sync_pairing()
                else:
                    self.pair_error = f"Pairing stopped ({safe(result, 40)}). Trying again..."
                    self.retry_later()
        elif self.pair_stale:
            self.pair_stale = False
            self.sync_pairing()

    def pair_pad(self, msg, state):
        """A pad on the pairing screen, as couchmix-bt goes through it."""
        address = string(msg.get("address"))
        if not address or self.screen != "pairing" or not self.ours(msg):
            return
        p = self.pair_pads.get(address)
        if p is None:
            if len(self.pair_pads) >= 32:
                return
            self.pair_seen += 1
            p = self.pair_pads[address] = {"n": self.pair_seen}
            # A pad in pairing mode: someone's there, and wants to see it
            # pair (or fail to).
            self.woken_by("pairing", None, False)
        if p.get("state") != state:
            self.log("pair_pad", address=address, state=state, reason=msg.get("reason"))
        p.update(name=safe(msg.get("name") or p.get("name") or address, 60), state=state,
                 reason=safe(msg.get("reason") or "", 40))

    def on_bt_up(self):
        # A new connection: whatever session we had went with the last one
        # (couchmix-bt ends a pairing screen's session when its launcher
        # hangs up, and a restarted one has none), even if on_bt_down came
        # in a muddled order.
        self.on_bt_down()
        self.bt.send(cmd="list")
        self.bt.send(cmd="status")
        self.sync_pairing()
        self.check_no_pad()

    def on_bt_down(self):
        self.pair_session = None
        self.pair_starts = []
        self.pair_stale = False
        self.pair_retry_at = None  # a new couchmix-bt is asked at once
        self.pair_error = None
        self.prompt = None

    def on_bt(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if rt == "list" and msg.get("ok"):
            self.bt_pads = [p for p in dicts(msg.get("pads")) if string(p.get("address"))]
        elif rt == "status" and msg.get("ok"):
            # A session the last launcher left running (couchmix-bt keeps a
            # session going until it's cancelled): not ours to leave on.
            s = msg.get("session")
            if isinstance(s, dict) and s.get("multi") is True and self.pair_session is None \
                    and not self.pair_wanted():
                self.log("pair_cancel_sent", session=s.get("id"), why="left_running")
                self.bt.send(cmd="pair_cancel")
        elif rt == "pair_start":
            self.on_pair_start(msg)
        elif rt == "pair_cancel":
            if not msg.get("ok") and self.pair_stale:
                self.pair_stale = False  # it had ended already
                self.sync_pairing()
        elif ev == "pairing":
            self.pair_pad(msg, "pairing")
        elif ev == "paired":
            self.pair_pad(msg, "connecting")
        elif ev == "failed":
            self.pair_pad(msg, "failed")
        elif ev == "session_done":
            self.on_pair_done(msg)
            self.bt.send(cmd="list")
        elif ev in ("forgotten", "connected", "disconnected"):
            address = string(msg.get("address"))
            if ev == "connected" and address in self.pair_pads:
                self.pair_pads[address]["state"] = "connected"
            self.bt.send(cmd="list")
        elif ev == "prompt":
            self.prompt = msg
            self.log("prompt", id=msg.get("id"), request=msg.get("request"), address=msg.get("address"))
            # Someone's connecting a pad, and BlueZ gives them 15 s to say
            # yes: a dark screen would hide the question until it's gone.
            self.woken_by("prompt", None, False)
        elif ev == "prompt_closed":
            if self.prompt and self.prompt.get("id") == msg.get("id"):
                self.prompt = None

    # ── Change player order (milestone 015) ──
    def open_order(self):
        """From Settings' Controllers: A on each pad in turn makes it the
        next player. The pads that haven't pressed keep their order after
        those that have. Each press goes to couchmix-input at once, so each
        pad's player LEDs follow it."""
        before = [p["key"] for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None,
                                                                    slot_of(p.get("slot")) or 0))]
        self.order = {"pressed": [], "before": before}
        self.log("order_open", pads=before, state=self.state)
        self.set_screen("order")

    def order_keys(self):
        """The connected pads in their new order: those pressed, in the
        order they pressed, then the rest as they were (a pad that came
        meanwhile last)."""
        o = self.order or {"pressed": [], "before": []}
        here = [p["key"] for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None,
                                                                  slot_of(p.get("slot")) or 0))]
        keys = [k for k in o["pressed"] if k in here]
        keys += [k for k in o["before"] if k in here and k not in keys]
        return keys + [k for k in here if k not in keys]

    def send_order(self):
        slots = {str(i): k for i, k in enumerate(self.order_keys()[:MAX_PLAYERS])}
        self.log("player_order", slots=slots, pressed=len(self.order["pressed"]), state=self.state)
        if not self.inp.send(cmd="set_slots", slots=slots):
            self.say("The controllers' service isn't running, so the order can't change right now.")

    def order_all_pressed(self):
        """Every pad connected has pressed A (milestone 018): only then is
        there a Done."""
        here = {p["key"] for p in self.pads}
        return bool(here) and here <= set(self.order["pressed"])

    def press_order(self, action):
        """A on a pad that hasn't pressed yet: the next player. Once every
        pad has, Done comes, focused, and A (any pad's, or the keyboard's)
        presses it. Before that A on a pad that has pressed does nothing:
        an early Done left the rest unordered (milestone 018). B leaves at
        any time, keeping what was pressed."""
        if action == "back":
            return self.close_order("back")
        if action != "confirm":
            return
        if self.order_all_pressed():
            return self.close_order("done")
        key = self.press_key
        if key and key in {p["key"] for p in self.pads} and key not in self.order["pressed"]:
            self.order["pressed"].append(key)
            self.log("order_press", key=key, player=len(self.order["pressed"]),
                     done=self.order_all_pressed())
            self.send_order()

    def order_changed(self):
        """A pad came or went while the screen is up: a pad that went is
        dropped from the pressed list, so the next press takes its number."""
        here = {p["key"] for p in self.pads}
        self.order["pressed"] = [k for k in self.order["pressed"] if k in here]

    def close_order(self, why):
        if self.order is None:
            return
        self.log("order_close", why=why, pressed=len(self.order["pressed"]), order=self.order_keys())
        self.order = None
        if why in ("back", "done"):
            self.set_screen("settings")  # on Controllers, on Change player order
        elif why in ("home", "game"):
            self.set_screen("home")

    def order_view(self):
        if self.screen != "order" or not self.order:
            return {}
        names = {p["key"]: p for p in self.pads}
        rows = []
        for i, key in enumerate(self.order_keys()):
            p = names[key]
            pressed = key in self.order["pressed"]
            rows.append({"label": safe(p.get("name") or "Controller", 60),
                         "player": self.player(i if i < MAX_PLAYERS else None),
                         # Its own A: a DualSense's row says Press ×.
                         "status": "" if pressed else f"Press {GLYPHS.get(p.get('layout'), {}).get('A', 'A')}",
                         "tone": "ok" if pressed else "muted"})
        return {"title": ORDER_TITLE, "line": ORDER_LINE.replace("Press A", f"Press {self.glyph('A')}"),
                "note": ORDER_LATER if self.state == "paused" else "",
                "pads": rows[:PAIR_ROWS], "done": "Done" if self.order_all_pressed() else ""}

    # ── the test screen (milestone 016) ──
    def pad_by_key(self, key):
        """The pad couchmix-input lists under key (a Bluetooth pad's key is
        its address, in either case)."""
        key = str(key or "").lower()
        return next((p for p in self.pads if p["key"].lower() == key), None) if key else None

    def open_padtest(self, key):
        """From a pad's row in Settings' Controllers: its buttons, sticks
        and triggers, live (couchmix-input's test_pad stream). B leaves,
        and only B; A also rumbles it."""
        p = self.pad_by_key(key)
        if not p:
            return
        self.test = {"key": p["key"], "state": None}
        self.picker = None
        self.log("test_open", key=p["key"], layout=p.get("layout"))
        self.set_screen("padtest")
        self.inp.send(cmd="test_pad", key=p["key"])

    def close_padtest(self, why):
        """B (back to Controllers, on its row), its pad gone, or something
        taking the screen (home, a game, the pairing screen)."""
        if self.test is None:
            return
        self.log("test_close", why=why, key=self.test["key"])
        self.inp.send(cmd="test_pad", key=None)
        self.test = None
        if self.screen == "padtest":
            self.set_screen("settings" if why in ("back", "held", "gone", "refused") else "home")

    def press_padtest(self, action):
        """Every press of the pad under test is shown (pad_state), and none
        acts: its B lights up like any button, and only held for
        TEST_HOLD_S does it leave (on_pad_state). Its triggers drive its
        motors in couchmix-input. B from anything else (the keyboard,
        another pad) leaves at once."""
        if action == "back" and self.press_key != self.test["key"]:
            return self.close_padtest("back")

    def back_position(self):
        """Where the tested pad's B is, by SDL's positions."""
        p = self.pad_by_key(self.test["key"]) or {}
        return BACK_POSITION.get(p.get("layout"), "b")

    def hold_due(self, since):
        """B held TEST_HOLD_S, or nearly (Qt's timers can fire early)."""
        t = self.test
        if not t or t.get("hold_since") != since or self.screen != "padtest":
            return
        left = since + TEST_HOLD_S - self.clock()
        if left > 0:
            self.timer(left + 0.03, lambda: self.hold_due(since))
            return
        self.log("test_hold", key=t["key"], held_s=round(self.clock() - since, 2))
        self.close_padtest("held")

    def on_pad_state(self, msg):
        if not self.test or msg.get("key") != self.test["key"]:
            return
        if msg.get("gone"):
            return self.close_padtest("gone")
        buttons = msg.get("buttons")
        axes = msg.get("axes") if isinstance(msg.get("axes"), dict) else {}
        st = self.test["state"] = {"buttons": [b for b in buttons if isinstance(b, str)][:32]
                                   if isinstance(buttons, list) else [],
                                   "axes": {k: number(axes.get(k)) or 0 for k in ("lx", "ly", "rx", "ry", "lt", "rt")}}
        # B held: it leaves once it's been held TEST_HOLD_S, and the ring
        # round the hint fills meanwhile.
        if self.back_position() in st["buttons"]:
            if self.test.get("hold_since") is None:
                since = self.test["hold_since"] = self.clock()
                self.timer(TEST_HOLD_S + 0.03, lambda: self.hold_due(since))
        else:
            self.test["hold_since"] = None
        # What the screen shows, coarsely, logged as it changes: each
        # button, a stick past halfway, a trigger past halfway. The bench
        # checks every input reaches the screen by these.
        shown = {"held": sorted(set(st["buttons"])),
                 "axes": {k: (v > 16384) - (v < -16384) for k, v in st["axes"].items() if abs(v) > 16384}}
        if shown != self.test.get("shown"):
            self.test["shown"] = shown
            self.log("test_input", key=self.test["key"], **shown)
            # A stick or trigger moved well is someone using it, though it
            # isn't a press. Not any change: a pad's sticks can drift by a
            # count or two at rest, and the screen would never sleep.
            self.active_at = self.clock()

    def padtest_view(self):
        """The test screen: the pad, what's held (by SDL's positions: a is
        the bottom face button), the sticks from -1 to 1 (y down) and the
        triggers from 0 to 1, and the names its own labels give each."""
        if self.screen != "padtest" or not self.test:
            return {}
        p = self.pad_by_key(self.test["key"]) or {}
        layout = p.get("layout") if p.get("layout") in PAD_LABELS else "xbox"
        st = self.test["state"] or {}
        axes = st.get("axes") or {}

        def stick(k):
            return round(max(-1.0, min(1.0, axes.get(k, 0) / 32767)), 3)

        def trigger(k):
            return round(max(0.0, min(1.0, axes.get(k, 0) / 32767)), 3)

        glyphs = GLYPHS.get(layout, {})
        name, player = safe(p.get("name") or "Controller", 60), self.player(slot_of(p.get("slot")))
        labels = PAD_LABELS[layout]
        return {"title": TEST_TITLE, "name": name, "player": player,
                "line": f"{name} · {player}" if player else name,
                # The triggers drive the motors (milestone 018).
                "motors": f"Pull {labels['lt']} and {labels['rt']} to feel each motor.",
                "labels": {**{"a": "A", "b": "B", "x": "X", "y": "Y"}, **FACE_LABELS.get(layout, {}), **labels},
                "held": sorted(set(st.get("buttons") or [])),
                "lx": stick("lx"), "ly": stick("ly"), "rx": stick("rx"), "ry": stick("ry"),
                "lt": trigger("lt"), "rt": trigger("rt"),
                # Hold B to leave: the ring fills while B is held.
                "hold": {"before": "Hold", "button": glyphs.get("B", "B"), "after": "to leave",
                         "held": self.test.get("hold_since") is not None, "ms": int(TEST_HOLD_S * 1000)},
                "live": st != {}}

    # No controller connected.
    def note_no_pad(self):
        """After a pads list, a state change or a silent pad's time running
        out: if the last pad went (or there was none to start with), the
        pairing screen is due once the grace is over. Mid-game, for pads
        that had gone silent before they went (or were taken as gone for
        it), it's due SILENT_GONE_S after they went quiet, as if the kernel
        had kept them that long."""
        pads = self.connected()
        keys = {p["key"] for p in pads}
        gone, self.counted = self.counted - keys, keys
        try:
            if pads:
                self.no_pad_at = None
                return
            had = bool(gone)
            if not had and self.no_pad_at is not None:
                return
            now = self.clock()
            due = now + NO_PAD_GRACE_S
            silent = [self.silent_since[k] for k in gone if k in self.silent_since]
            if silent and len(silent) == len(gone) and self.state in ("launching", "running", "paused"):
                due = min(due, max(silent) + SILENT_GONE_S)
            self.no_pad_at = due
            self.no_pad_armed = True
            if had and self.state in ("launching", "running", "paused"):
                self.game_pad_lost = True
            self.log("no_pad", state=self.state, had=had, **({"silent_s": round(now - max(silent), 2)}
                                                             if silent else {}))
            self.timer(max(0.0, due - now) + 0.06, self.no_pad_due)
        finally:
            listed = {p["key"] for p in self.pads}
            self.silent_since = {k: v for k, v in self.silent_since.items() if k in listed}

    def silence_due(self):
        """A pad has been silent SILENT_GONE_S, or nearly (Qt's timers can
        fire up to 5% early: then it looks again when it really has)."""
        now = self.clock()
        listed = {p["key"] for p in self.pads if p.get("silent")}
        left = [since + SILENT_GONE_S - now for k, since in self.silent_since.items() if k in listed]
        if any(x > 0 for x in left):
            self.timer(min(x for x in left if x > 0) + 0.06, self.silence_due)
        self.note_no_pad()
        self.check_no_pad()

    def no_pad_due(self):
        """The grace is over, or nearly: Qt's timers this long may fire up
        to 5% early, and then it looks again when it really is."""
        if self.no_pad_at is not None:
            left = self.no_pad_at - self.clock()
            if left > 0:
                self.timer(left + 0.06, self.no_pad_due)
                return
        self.check_no_pad()

    @staticmethod
    def slots_named(slots):
        """Whether the supervisor's slots ({"0": {"key", "connected"}, ...})
        name a pad."""
        return isinstance(slots, dict) and any(
            string(v.get("key") if isinstance(v, dict) else v) for v in slots.values())

    def check_no_pad(self):
        """The pairing screen, if no controller has been connected for
        NO_PAD_GRACE_S (or mid-game, the last was silent about 5 s) and
        nothing's in the way. In a game it waits for the pause: the
        supervisor pauses a game whose pad dropped, and if it didn't (the
        pad went while the game started), we ask."""
        if (not self.no_pad_armed or self.no_pad_at is None or self.connected() or not self.pads_seen
                or self.clock() < self.no_pad_at or not self.bt.up
                or not self.state_known or self.powering):
            return
        if self.screen == "pairing" and self.at_screens():
            self.no_pad_armed = False  # it's up already
            return
        if self.state == "running" and self.game_pad_lost and not self.pad_pause_sent:
            self.pad_pause_sent = True
            self.log("no_pad_pause", state=self.state)
            self.sup.send(cmd="home", t=self.clock())
            return
        if self.state == "paused" and not self.game_pad_lost or self.state != "paused" and self.state != "idle":
            return
        if self.switch or self.launch_cmd or self.launch_waiting or self.resume_pending:
            return  # something's on its way; the state it brings looks again
        self.open_pairing("no_controller")

    # ── the supervisor ──
    def on_sup_up(self):
        self.has_library = None  # it may be a different supervisor now
        self.storage = None
        self.ml_hosts_loaded = False
        self.ml_hosts_requested = False
        self.ml_auto_route_browse = False
        self.sup.send(cmd="list")
        self.sup.send(cmd="status")
        self.refresh_library()
        self.sup.send(cmd="profiles")
        self.refresh_ra_status()
        self.refresh_moonlight_hosts()

    def on_sup_down(self):
        self.switch = None
        self.closing = False
        self.profile_sent = self.profile_deleting = None
        form = self.pform or (self.pmenu or {}).get("form")
        if form and form.pending is not None:
            form.pending = None
            form.error = "Lost touch with the console. Try again in a moment."
        self.raise_held = False  # a supervisor that comes back holds nothing
        if self.add_pending:
            self.add_error = "Lost touch with the console. Try again in a moment."
        self.add_pending = None
        # Replies to what was asked won't come now, and a download that was
        # running may have ended without an event: drop both, or a stale
        # "downloading" would outrank the record forever.
        self.pending.clear()
        if self.network_pending:
            self.network_pending.clear()
            if self.confirm and self.confirm.get("cmd") == "network" and self.confirm.get("waiting"):
                self.confirm = None
            self.say(NOT_ANSWERING)
        self.downloads.clear()
        self.on_catalog_sup_down()
        self.on_wave34_sup_down()
        self.ml_waking = None
        self.ml_discovering = False
        self.ml_apps_loading = False
        self.ml_pending_play = None
        self.ml_hosts_requested = False
        self.ml_auto_route_browse = False
        self.ml_pending_unpin = None
        self.ml_pending_unpins.clear()
        self.ml_pending_settings.clear()
        self.ml_pending_game_preset = None
        self.ml_pending_quit_remote = None
        self.launch_failed()

    def set_state(self, msg, event):
        state = msg.get("state") or "idle"
        if not isinstance(state, str):
            return
        old = self.state
        if state == "launching" and old != "launching":
            # A launch begins (ours or anyone's, or a restart): ask that the
            # game's window stay below ours until we're clear.
            self.raise_held = False
            self.sup.send(cmd="hold_raise")
        elif state not in GAME_FRONT:
            self.raise_held = False
        self.state = state
        self.state_known = True
        self.cart = msg.get("cart")
        self.game = msg.get("game")
        if state != "paused" or old != "paused":
            # A Resume asked for under an earlier pause is no answer to this one.
            self.resume_pending = False
        if state != "paused":
            self.closing = False  # gone (or, from elsewhere, resumed or restarted)
        if state in GAME_FRONT:
            self.switch = None  # a game started meanwhile, from somewhere else
            self.opts = None
            self.pmenu = None
        if state == "launching":
            # Ours, or started from elsewhere (a tool, the bench): either
            # way the starting screen names what the supervisor says.
            mine = self.starting and (self.starting.get("game") or self.starting.get("cart")) in (
                msg.get("game"), msg.get("cart"))
            self.begin_launch({"game": msg.get("game"), "cart": msg.get("cart")} if not mine else {})
        elif (state == "running" or (state == "paused" and old != "paused")
              or (state == "idle" and (event or old != "idle"))):
            # Idle from a status reply too, if it wasn't idle before (the
            # supervisor restarted mid-launch): kept, the next launch's
            # starting screen would show at once, its clock long run.
            # Idle to idle keeps it: a Play waiting on its clear frame.
            self.starting = None
            self.ml_waking = None
        if state in GAME_FRONT:
            self.power_menu, self.power_ask = False, None  # the game took the screen back
            if self.screen == "pairing":
                # Resumed with Home, or a game started from elsewhere: the
                # screen goes (nothing pairs during a game). If no pad is
                # here, it's due again once the game's over.
                self.close_pairing("game")
                self.no_pad_armed = self.no_pad_armed or (self.pads_seen and not self.connected())
            elif self.screen == "order":
                self.close_order("game")
            elif self.screen == "padtest":
                self.close_padtest("game")
            elif self.screen == "landrop":
                self.stop_lan_drop_server()
                self.set_screen("home")
            self.picker = None
        if self.cancelling and state != "launching" and (event or state != old):
            # The cancelled launch is gone (or it got its first frame first,
            # and the quit closes it as Close game would).
            self.cancelling = False
        if state != old:
            self.pad_pause_sent = False
        if state == "idle":
            self.game_pad_lost = False
        elif not event and self.slots_named(msg.get("slots")):
            # A status reply (we've just started, or the supervisor came
            # back): the game's slots say it had a pad, and if none is
            # connected it's gone, though we never saw it go. Otherwise a
            # launcher that restarted with the pairing screen up over the
            # paused game would leave it closed, and nothing scanning.
            self.game_pad_lost = True
        if state != "idle":
            self.launch_cmd = None
            self.launch_waiting = False
        elif event:
            self.launch_waiting = False  # it started and ended, or never started
        if state == "paused" and old != "paused":
            self.suspended()
        if event:
            self.log("state", state=state)
        self.power_wait(old)
        if state == "idle" and self.switch:
            self.switched()
        self.sync_pairing()
        if self.pads_seen:
            self.note_no_pad()  # a silent pad counts in the library, not mid-game
        self.check_no_pad()
        self.check_sleep()
        if state == "idle" and old != "idle" and self.setup and self.screen not in (
                "pairing", "setupwifi", "setuptv", "profile", "wifipass", "wifijoin"):
            self.setup_show()  # a game from elsewhere took the screen meanwhile
        self.check_setup()
        self.flush_achievement_toasts()

    def on_sup(self, msg):
        if self.on_itch_sup(msg):
            return
        if self.on_catalog_sup(msg):
            return
        if self.on_wave34_sup(msg):
            return
        if self.on_moonlight_sup(msg):
            return
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "state":
            self.set_state(msg, True)
        elif ev == "network":
            # Setup can fail before the first frame; worker failure can happen
            # later. The supervisor has already closed the network session.
            game, cart = string(msg.get("game")), string(msg.get("cart"))
            relevant = ((game and game in (self.game, (self.starting or {}).get("game")))
                        or (cart and cart in (self.cart, (self.starting or {}).get("cart"))))
            if relevant and msg.get("state") == "offline" and msg.get("detail"):
                self.say("Network unavailable. Playing offline.")
        elif ev == "pad_lost":
            # The supervisor suspends the game; the toast waits for home.
            slot = msg.get("slot")
            who = f"Player {slot + 1}'s controller" if slot_of(slot) is not None else "A controller"
            self.say(f"{who} disconnected. Reconnect it, then resume.")
            self.log("pad_lost_seen", slot=slot, why=msg.get("why"))
        elif ev in ("terminated", "rejected"):
            self.on_ended(msg)
        elif ev == "loaded":
            # The runner has loaded the cart; its window maps with its first
            # frame. Unless the supervisor holds it below ours, clear now,
            # while we're still in front (starting_shown).
            if self.starting is not None and self.state == "launching":
                self.starting["loaded"] = True
            self.log("loaded_seen", game=msg.get("game"), cart=msg.get("cart"))
        elif ev == "download":
            self.on_download(msg)
        elif ev == "library_changed":
            self.refresh_library()
        elif ev == "profiles" or rt == "profiles":
            self.on_profiles(msg)
        elif rt in ("add_profile", "edit_profile", "set_profile", "delete_profile"):
            self.on_profile_reply(rt, msg)
        elif ev == "carts_changed":
            self.sup.send(cmd="list")  # a dev cart pushed from the Mac (couchmix-dev)
        elif ev == "saved":
            self.on_saved(msg)
        elif ev in ("save_failed", "save_error"):
            self.log("save_failed_seen", id=msg.get("id") or msg.get("game"), reason=msg.get("reason"))
            text = f"Couldn't save {self.title_of(msg)}. Any earlier save is kept."
            if msg.get("detail"):
                text += f" ({safe(msg['detail'], 120)})"
            self.say(text)
            key = self.save_key(msg)
            if key:
                self.save_warnings[key] = safe(text, 300)
        elif ev == "save_set_aside":
            # The save on disk didn't fit the cart, so the runner moved it to
            # <save>.invalid-<n> and the game started fresh.
            self.log("save_set_aside_seen", id=msg.get("id") or msg.get("game"))
            # One line on the toast, for most names.
            self.say(f"{self.title_of(msg)} started fresh: its save didn't match the game, "
                     "and was set aside.")
        elif rt == "list" and msg.get("ok"):
            carts = msg.get("carts")
            self.carts = [c for c in carts if string(c)] if isinstance(carts, list) else []
        elif rt == "status" and msg.get("ok"):
            self.set_state(msg, False)
        elif rt == "library":
            self.on_library(msg)
        elif rt == "game":
            self.on_game(msg)
        elif rt == "add":
            self.on_add(msg)
        elif rt == "storage":
            if msg.get("ok"):
                self.storage = msg
                self.check_storage()
        elif rt in ("download", "cancel_download", "discard_download", "uninstall", "remove", "clear_save"):
            self.on_done(msg)
        elif rt == "set_network":
            self.on_network(msg)
        elif rt == "hold_raise":
            self.raise_held = bool(msg.get("ok")) and self.state == "launching"
            if not msg.get("ok"):
                self.log("command_refused", cmd=rt, error=msg.get("error"))
        elif rt in ("home", "resume") and not msg.get("ok"):
            # A race with couchmix-input, which sends these too: nothing for
            # the player to act on. A refused Resume leaves the game paused,
            # so the menu comes back.
            self.log("command_refused", cmd=rt, error=msg.get("error"))
            if rt == "resume":
                self.resume_pending = False
                self.flush_achievement_toasts()
        elif rt == "quit" and not msg.get("ok") and self.switch and self.state == "idle":
            self.switched()  # it had already gone
        elif rt == "quit" and not msg.get("ok") and (self.closing or self.state == "idle"):
            # Close game with nothing to close: it had already gone, and
            # its idle is here or on the way. Not news.
            self.closing = False
            self.log("command_refused", cmd=rt, error=msg.get("error"))
        elif rt == "launch" and not msg.get("ok"):
            self.launch_failed()
            if msg.get("reason"):
                # A refusal with a reason was broadcast as "rejected" first,
                # and that says it better than the bare detail would.
                self.log("launch_refused", reason=msg.get("reason"), detail=msg.get("detail"))
            else:
                self.say(safe(msg.get("detail") or msg.get("error") or "That game didn't start.", 200))
        elif rt and not msg.get("ok") and rt not in ("library", "set_pads", "set_pause_mode", "mark",
                                                     "reset_failures", "refocus"):
            reason = string(msg.get("reason"))
            self.say(safe(msg.get("detail") or msg.get("error") or REASONS.get(reason, reason)
                          or "That didn't work.", 200))
        self.drop_stale_options()

    def on_ended(self, msg):
        if self.on_moonlight_ended(msg):
            return
        reason = string(msg.get("reason"))
        if reason == "repeated_failures" and string(msg.get("game")):
            self.blocked.add(msg["game"])
            self.say(f"{self.title_of(msg)} keeps failing. Choose Play anyway to try again.")
        elif reason not in QUIET_ENDS:
            text = f"{self.title_of(msg)} {REASONS.get(reason, reason or 'stopped')}."
            if msg.get("detail"):
                text += f" ({safe(msg['detail'], 120)})"
            self.say(text)
        if msg.get("event") == "rejected":
            self.launch_failed()
        self.sup.send(cmd="list")
        self.refresh_library()

    def on_library(self, msg):
        if not msg.get("ok"):
            if "unknown command" in str(msg.get("error")):
                if self.has_library is not False:
                    self.log("library_unsupported")
                self.has_library = False
                self.place_arrived()
                # The supervisor was swapped for one without a library: the
                # Game info and the keyboard have nothing behind them now.
                if self.screen == "game":
                    self.close_game()
                elif self.screen == "add":
                    self.close_add()
            return
        first = not self.has_library
        self.has_library = True
        if first:
            self.refresh_details()
            if not self.ml_hosts_loaded and not self.ml_hosts_requested:
                self.refresh_moonlight_hosts()
        games = msg.get("games")
        if games is None:
            games = msg.get("library")
        self.games = lib.sort_games([g for g in dicts(games) if string(g.get("id"))])
        for g in self.games:
            self.sync_download(g)
        self.sync_moonlight_pinned_from_library()
        self.place_arrived()

    def sync_download(self, rec):
        """Square the download events with a record that's just come in.
        Replies and events arrive in the order the supervisor sent them, so
        a record that says nothing is downloading is newer than an
        in-progress event; and a record that carries its download's
        progress fills in a launcher that started mid-download."""
        gid = rec.get("id")
        dl = rec.get("download")
        cur = self.downloads.get(gid)
        if isinstance(dl, dict) and dl.get("state") in lib.ACTIVE:
            if not cur or cur.get("state") not in lib.ACTIVE:
                self.downloads[gid] = clean_download(dl, gid)
        elif rec.get("state") not in (None, "downloading") and cur and cur.get("state") in lib.ACTIVE:
            del self.downloads[gid]

    def on_game(self, msg):
        asked = self.replied("game")
        rec = msg.get("game") if isinstance(msg.get("game"), dict) else msg
        if not msg.get("ok"):
            if self.page_rec and self.page_rec.get("state") in (
                    "itch_preview", "catalog_preview", "gog_preview", "cloud_preview"):
                return
            gone = asked or msg.get("id")
            if self.page and gone == self.page and self.screen == "game":
                self.close_game()
                self.say("That game isn't in the library anymore.")
            return
        gid = string(rec.get("id")) or asked
        if not gid:
            return
        rec["id"] = gid
        self.sync_download(rec)
        if gid and gid == self.page:
            self.page_rec = rec
            if wave34_ui.is_ra_eligible(rec):
                self.fetch_ra_game_progress(gid)
        for i, g in enumerate(self.games):
            if g.get("id") == gid:
                self.games[i] = {**g, **{k: rec[k] for k in ("state", "name", "has_save", "size",
                                                             "network", "endpoints", "network_policy_hash",
                                                             "network_grant_hash", "byod_missing",
                                                             "byod_instructions") if k in rec}}

    def on_add(self, msg):
        pending, self.add_pending = self.add_pending, None
        if not msg.get("ok"):
            self.log("add_refused", error=msg.get("error"), reason=msg.get("reason"), detail=msg.get("detail"))
            self.add_error = lib.add_error(msg)
            return
        gid = string(msg.get("id"))
        self.log("add_reply", id=gid, duplicate=bool(msg.get("duplicate")),
                 started=msg.get("started"), not_started=msg.get("not_started"),
                 took_s=round(self.clock() - pending, 3) if pending else None)
        if self.add_draft and self.add_draft.strip() == self.add_url:
            self.add_draft = None  # it's in the library now
        if self.screen != "add" or not gid:
            return  # the player left the keyboard meanwhile; the library shows it
        if pending is None and self.kb and self.kb.value() != self.add_url:
            # A late answer, after "didn't answer", and the player has typed
            # on since: don't throw that away to open the page.
            self.say("The address you added earlier is in your library.")
            self.sup.send(cmd="library")
            return
        self.close_add()
        self.add_draft = None
        self.sup.send(cmd="library")
        self.open_game(gid)
        if msg.get("duplicate"):
            self.say("That game is already in your library.")
        elif msg.get("started") is False:
            if msg.get("not_started") == "busy" or msg.get("busy"):
                # One download runs at a time, and another is going.
                self.say(f"Added. {self.other_game(msg.get('busy'))} is downloading; "
                         "download this one when it's done.")
            else:
                self.say("Added. Choose Download to get it.")

    def on_done(self, msg):
        """A reply to a command on a game: from its Options menu, its tile
        or Game info."""
        cmd = msg["reply_to"]
        gid = self.replied(cmd)
        if not msg.get("ok"):
            self.say(lib.command_error(msg, self.other_game))
            self.log("command_refused", cmd=cmd, id=gid, error=msg.get("error"), detail=msg.get("detail"))
            return
        rec = self.game_rec(gid) if gid else None
        name = lib.display_name(rec) if rec else "the game"
        saved = msg["save_kept"] if "save_kept" in msg else rec and lib.has_save(rec)
        kept = " Its save data is kept." if saved else ""
        if cmd == "remove":
            self.games = [g for g in self.games if g.get("id") != gid]
            if self.page == gid:
                self.close_game()
            if self.opts and self.opts["key"] == ("game", gid):
                self.opts = None
            self.say(f"Deleted {name}.{kept}")
        elif cmd == "clear_save":
            rec = self.game_rec(gid)
            if rec:
                rec.update(has_save=False, save={"state": "cleared"})
            self.say("Save data cleared.")
        elif cmd == "discard_download":
            for r in (self.game_rec(gid), self.page_rec if self.page == gid else None):
                if r:
                    r["partial"] = None
            self.say(f"Discarded the download of {name}.")
        self.refresh_library()

    def on_download(self, msg):
        gid = string(msg.get("id"))
        if not gid:
            return
        msg = clean_download(msg, gid)
        st = msg["state"]
        prev = self.downloads.get(gid)
        self.downloads[gid] = msg
        if prev and prev.get("state") == st:
            return
        err = msg["error"] or {}
        self.log("download_seen", id=gid, state=st, got=msg.get("got"), total=msg.get("total"),
                 error=err.get("kind"))
        if st in ("failed", "interrupted") and self.page == gid and self.screen == "game":
            self.log("error_shown", id=gid, error=err.get("kind") or st)
        if st in ("installed", "needs_data", "failed", "cancelled", "interrupted"):
            self.refresh_library()
            if not (self.screen == "game" and self.page == gid):
                name = self.name_of(gid)
                if st == "installed":
                    self.say(f"{name} is ready to play.")
                elif st == "needs_data":
                    self.say(f"{name} needs game files.")
                elif err.get("kind") == "no_space":
                    self.say(f"{name} didn't download: there isn't enough free space.")
                elif st != "cancelled":
                    self.say(f"{name} didn't download.")

    @staticmethod
    def save_key(msg):
        return string(msg.get("id")) or string(msg.get("game")) or string(msg.get("cart"))

    def on_saved(self, msg):
        gid = msg.get("id") or msg.get("game")
        self.log("save_seen", id=gid)
        # A save that worked takes back a "Couldn't save" nobody has seen
        # yet: during a game, toasts wait for the window to show.
        warning = self.save_warnings.pop(self.save_key(msg), None)
        if warning in self.toast_queue:
            self.toast_queue.remove(warning)
        for rec in self.games + ([self.page_rec] if self.page_rec else []):
            if rec.get("id") == gid:
                rec.update(has_save=True, save={"state": "saved", "mtime": time.time()})

    # ── what the screens show (read by backend.py after every change) ──
    def tile(self, key, rec):
        """One tile, for home's row or All games. A game's or dev cart's
        has its generated cover. A badge only when something's off, or for
        the suspended game: {badge, brief (on All games' smaller tiles),
        tone (sky, text, muted, coral: Theme.qml's), icon (busy, pause,
        bad)}; progress is the download's fraction, or -2 for no bar."""
        t = {"key": ":".join(key), "kind": key[0], "name": "", "badge": "", "brief": "", "tone": "text",
             "icon": "", "progress": -2.0, "cover": {}}
        if key[0] == "game":
            dl = self.downloads.get(key[1])
            st = lib.state_of(rec, dl)
            t.update(name=safe(lib.display_name(rec), 120), cover=cover_view(key[1], rec))
            if st == "downloading":
                status, _ = lib.row_status(rec, dl)
                frac, _ = lib.progress(dl)
                # All games' smaller tiles: the percentage, or only the icon
                # (connecting, checking, no size yet).
                brief = status.split()[-1] if status.endswith("%") else ""
                t.update(badge=status, brief=brief, tone="sky", icon="busy",
                         progress=-2.0 if frac is None else float(frac))
            elif st == "not_installed":
                # "Not installed" doesn't fit All games' tiles: what A does.
                t.update(badge="Not installed", brief="Download", tone="muted", icon="busy")
            elif st == "failed":
                t.update(badge="Download failed", brief="Failed", tone="coral", icon="bad")
            elif st == "needs_data":
                t.update(badge="Needs game files", brief="Needs files", tone="sky", icon="busy")
            elif st == "unplayable":
                t.update(badge="Can't be played", brief="Can't play", tone="coral", icon="bad")
        elif key[0] == "cart":
            t.update(name=safe(pretty_cart(key[1]), 120), cover=cover_view(key[1]))
        elif key[0] == "all":
            t.update(name="All games")
        elif key[0] == "catalog":
            t.update(name="Discover Catalogs")
        elif key[0] == "landrop":
            t.update(name="Drop from Phone / PC")
        else:
            t.update(name="Add a game")
        if key == self.paused_key():
            # Closing once Close game (or a switch) has sent its quit, until
            # the game's gone.
            if self.quitting():
                words = "Closing..."
            elif key[0] == "game" and lib.is_moonlight(rec):
                words = "Streaming"
            else:
                words = "Suspended"
            t.update(badge=words, brief=words, tone="text", icon="pause", progress=-2.0)
        return t

    def row_tiles(self):
        return [self.tile(k, rec) for k, rec in self.row_items()]

    def all_tiles(self):
        return [self.tile(k, rec) for k, rec in self.all_items()]

    def home_view(self):
        """Home's focus: the row's selected tile (the big one, at the left),
        and the top bar's button when it has the focus instead ("" when
        not). ring: the focus ring is on the row's tile. Worked out on
        every refresh, which is also when a moved place is booked to be
        saved (once a restored one has met the library)."""
        focus = self.row_index()
        if self.place_pending is None:
            self.keep_place()
        return {"focus": focus, "bar": self.bar or "",
                "ring": not self.bar and not (self.opts and self.opts["on"] == "home")}

    def all_actions(self):
        if not self.has_library:
            return []
        layout = self.pad_layout()
        rb = {"playstation": "R1", "nintendo": "R"}.get(layout, "RB")
        sel = (PAD_LABELS.get(layout) or PAD_LABELS["generic"])["back"]
        return [
            {"id": "catalog", "label": "Discover Catalogs", "glyph": sel},
            {"id": "landrop", "label": "Drop from Phone / PC", "glyph": rb},
            {"id": "itch", "label": "Browse itch.io", "glyph": self.glyph("Y")},
        ]

    def all_extra_actions(self):
        if not self.has_library:
            return []
        layout = self.pad_layout()
        lb = {"playstation": "L1", "nintendo": "L"}.get(layout, "LB")
        return [
            {"id": "streaming", "label": "Streaming", "glyph": lb},
        ]

    def all_view(self):
        if self.screen != "all":
            return {"focus": self.all_index(), "row": self.all_row, "ring": False, "actions": [], "extra_actions": []}
        return {"focus": self.all_index(), "row": self.all_first_row(),
                "ring": not (self.opts and self.opts["on"] == "all"),
                "actions": self.all_actions(),
                "extra_actions": self.all_extra_actions()}

    def options_view(self):
        """The Options menu, beside its tile: {on: "home" | "all", index:
        the tile's place there, items: [label], focus}, or {}."""
        o = self.opts
        if not o or not self.at_screens():
            return {}
        items = self.option_items(o["key"])
        keys = [k for k, _ in (self.row_items() if o["on"] == "home" else self.all_items())]
        if not items or o["key"] not in keys:
            return {}
        return {"on": o["on"], "index": keys.index(o["key"]), "items": [label for label, _ in items],
                "focus": self.options_index(items)}

    def room_scene(self):
        if self.background != "auto":
            return self.background
        if self.local_hour < 5 or self.local_hour >= 21:
            return "late-night"
        if self.local_hour < 9:
            return "dawn"
        if self.local_hour < 16:
            return "midday"
        if self.local_hour < 19:
            return "golden-hour"
        return "dusk"

    def theme_view(self):
        return room_theme(self.room_scene())

    def header_view(self):
        """The active player badge, or the startup monogram until profiles arrive."""
        p = self.current()
        # The first-time setup: "Step 2 of 4" where the buttons are. The
        # zone: the clock is drawn again as soon as it changes.
        step = {"step": self.step_text()} if self.setup else {}
        if self.browsing_tabs:
            step["tabFocus"] = self.bar
        if self.tz.get("zone"):
            step["zone"] = self.tz["zone"]
        if not p:
            return {"initial": PROFILE_INITIAL, **step}
        a = prof.avatar(p)
        return {"art": a["art"], "name": safe(a["name"], 40), **step}

    def pmenu_view(self):
        """Profile grid contents and controller focus."""
        if not self.pmenu or self.screen != "home" or not self.at_screens():
            return {}
        rows = [{"kind": "profile", "label": p["name"], "check": p["id"] == self.profile,
                 "art": prof.avatar(p)["art"]} for p in self.profiles]
        if len(rows) < prof.MAX:
            rows.append({"kind": "add", "label": "Add profile", "check": False})
        form = self.pmenu.get("form")
        kb = form.kb if form else None
        itch_linked = bool(self.itch_acct.get("linked", False))
        itch_user = (self.itch_acct.get("user") or {}).get("username", "")
        ra_linked = bool(self.ra_acct.get("linked", False))
        ra_user = self.ra_acct.get("username", "")
        gog_linked = bool(self.gog_acct.get("linked", False))
        gog_user = self.gog_acct.get("username", "")
        linked_accounts = [
            {
                "id": "itch",
                "label": "Unlink itch.io account" if itch_linked else "Link itch.io account",
                "detail": ("@" + itch_user) if itch_linked and itch_user else ("Linked" if itch_linked else ""),
                "linked": itch_linked,
            },
            {
                "id": "ra",
                "label": "Unlink RetroAchievements" if ra_linked else "Link RetroAchievements",
                "detail": ra_user if ra_linked and ra_user else ("Linked" if ra_linked else "Not linked"),
                "linked": ra_linked,
            },
            {
                "id": "gog",
                "label": "Unlink GOG.com account" if gog_linked else "Link GOG.com account",
                "detail": gog_user if gog_linked and gog_user else ("Linked" if gog_linked else ""),
                "linked": gog_linked,
            },
        ]
        return {"editRow": min(self.pmenu.get("editRow", 0), 2 if self.profile_deletable() else 1),
                "editor": self.pmenu.get("editor", ""), "avatars": list(prof.AVATARS),
                "columns": prof.GRID_COLUMNS, "art": prof.avatar(self.current())["art"],
                "cursor": form.avatar_cursor if form else 0, "keyRow": kb.row if kb else 0,
                "keyCol": kb.focused().col if kb and kb.focused() else -1,
                "before": kb.before() if kb else "", "after": kb.after() if kb else "",
                "note": (form.error or ("Saving…" if form.pending is not None else "")) if form else "",
                "shift": kb.shift if kb else False, "deletable": self.profile_deletable(),
                "rows": rows, "focus": self.pmenu["idx"], "section": self.pmenu["section"],
                "inside": self.pmenu["inside"], "player": self.profile_name(self.profile),
                "linked": itch_linked,
                "user": itch_user,
                "linkedRow": max(0, min(self.pmenu.get("linkedRow", 0), 2)),
                "linkedAccounts": linked_accounts,
                "ra_linked": ra_linked, "ra_username": ra_user,
                "gog_linked": gog_linked, "gog_username": gog_user}

    def whos_view(self):
        """Who's playing: every profile's avatar, the focused one."""
        if self.screen != "whos" or not self.whos:
            return {}
        return {"title": WHOS_TITLE, "focus": max(0, min(self.whos["idx"], len(self.profiles) - 1)),
                "profiles": [{**prof.avatar(p), "active": p["id"] == self.profile} for p in self.profiles]}

    def pform_view(self):
        """Add or Edit profile: the name (as kb_view has the address), the
        avatar preview and current focus."""
        f = self.pform
        if self.screen != "profile" or not f:
            return {}
        kb, k = f.kb, f.kb.focused() if f.area == "keys" else None
        if f.pending:
            note, tone = "Saving..." if f.pid else "Adding...", "busy"
        elif f.error:
            note, tone = f.error, "bad"
        else:
            note, tone = "", "dim"
        return {"title": "Who's playing?" if f.setup else "Edit profile" if f.pid else "Add profile",
                "line": "Choose a name and avatar.",
                "avatars": list(prof.AVATARS) if f.area == "avatars" else [],
                "avatarCursor": f.avatar_cursor, "avatarColumns": prof.AVATAR_COLUMNS,
                "text": kb.text, "cursor": kb.cursor, "before": kb.before(), "after": kb.after(),
                "utf16_cursor": kb.utf16_cursor(), "shift": kb.shift, "area": f.area,
                "row": kb.row if k else -1, "col": k.col if k else 0, "span": k.span if k else osk.COLS,
                "deletable": f.deletable, "note": note, "tone": tone,
                # The keyboard's Done key, as the hints have it: the setup's
                # step goes on, it isn't done (milestone 018's review).
                "done": "Next" if f.setup else "",
                "avatar": {"art": prof.AVATARS[f.avatar]}}

    def page_status_view(self):
        """Game info's state line and progress, apart from the rest of
        the page: they change with every download event, the rest seldom.
        icon is the tile's badge's (busy, bad, pause) or ""."""
        if self.screen != "game" or not self.page:
            return {}
        rec = self.page_rec or {"id": self.page}
        if lib.is_moonlight(rec):
            return self.moonlight_page_status_view(rec)
        if ("game", self.page) == self.paused_key():
            return {"tone": "accent", "status": "Suspended.", "icon": "pause",
                    "detail": "", "progress": -2.0}
        if self.screen == "game" and self.page_rec and self.page_rec.get("state") == "gog_preview" and self.gog_preview:
            p = self.gog_preview
            rbadge = wave34_ui.gog_recipe_badge(p)
            if self.gog_adding:
                return {"tone": "busy", "status": "Installing from GOG.com...", "icon": "busy",
                        "detail": "From GOG.com", "progress": -1.0}
            if p.get("recipe_kind") == "portmaster_bridge":
                return {"tone": "accent",
                        "status": f"Ready to bridge ({rbadge})." if rbadge else "Ready to bridge to PortMaster.",
                        "icon": "", "detail": "From GOG.com", "progress": -2.0}
            return {"tone": "ok",
                    "status": f"Ready to play on Couchmix ({rbadge})." if rbadge else "Ready to play on Couchmix.",
                    "icon": "", "detail": "From GOG.com", "progress": -2.0}
        if self.screen == "game" and self.page_rec and self.page_rec.get("state") == "cloud_preview" and self.cloud_preview:
            p = self.cloud_preview
            prov_name = wave34_ui.CLOUD_PROVIDER_NAMES.get(p.get("provider") or "", "Cloud Gaming")
            if self.cloud_pinning:
                return {"tone": "busy", "status": "Pinning to Home...", "icon": "busy",
                        "detail": prov_name, "progress": -1.0}
            return {"tone": "ok", "status": f"Ready to stream on {prov_name}.",
                    "icon": "", "detail": "Gamepad verified · 1080p60", "progress": -2.0}
        if self.screen == "game" and self.page_rec and self.page_rec.get("state") == "catalog_preview" and self.catalog_preview:
            p = self.catalog_preview
            badge = itch_ui.runtime_badge(p)
            src_name = catalog_ui.CATALOG_TAB_LABELS.get(p.get("catalog") or "", "Catalog")
            if self.catalog_adding:
                return {"tone": "busy", "status": "Adding to library...", "icon": "busy",
                        "detail": f"From {src_name}", "progress": -1.0}
            if p.get("needs_data") or p.get("ready_to_run") is False:
                return {"tone": "busy",
                        "status": f"BYOD Data Required ({badge})." if badge else "BYOD Data Required.",
                        "icon": "", "detail": "Install the port, then drop your game files.", "progress": -2.0}
            return {"tone": "ok",
                    "status": f"Ready to run ({badge})." if badge else "Ready to run.",
                    "icon": "", "detail": f"From {src_name}", "progress": -2.0}
        if self.screen == "game" and self.page_rec and self.page_rec.get("state") == "itch_preview" and self.itch_preview:
            p = self.itch_preview
            if self.itch_preview_loading:
                return {"tone": "busy", "status": "Checking itch.io...", "icon": "busy", "detail": "", "progress": -2.0}
            if p.get("purchase_required"):
                return {"tone": "accent", "status": f"Available on itch.io ({p.get('price_text') or ''}).",
                        "icon": "", "detail": "Buy or claim on itch.io to download.", "progress": -2.0}
            if p.get("playable") is False:
                return {"tone": "bad", "status": "Not supported on Couchmix.", "icon": "bad",
                        "detail": safe(p.get("unsupported_reason") or "", 300), "progress": -2.0}
            badge = lib.runtime_badge(p)
            return {"tone": "ok", "status": f"Ready to download ({badge})." if badge else "Ready to download.",
                    "icon": "", "detail": "From itch.io", "progress": -2.0}
        rec, dl = self.page_rec or {"id": self.page}, self.downloads.get(self.page)
        st = lib.state_of(rec, dl)
        if st == "needs_data":
            raw_missing = rec.get("byod_missing")
            missing = [str(x) for x in raw_missing if isinstance(x, str) and x] if isinstance(raw_missing, list) else []
            detail = string(rec.get("byod_instructions")) or (
                f"Missing: {', '.join(missing[:4])}" if missing else "Drop the required game files to play.")
            return {"tone": "busy", "status": "Needs game files", "icon": "busy",
                    "detail": safe(detail, 300), "progress": -2.0}
        if self.page in self.blocked and st == "installed":
            return {"tone": "bad", "status": "It kept failing, so it was blocked. Play anyway tries again.",
                    "icon": "bad", "detail": "", "progress": -2.0}
        tone, sentence, detail, frac = lib.status(rec, dl)
        icon = {"busy": "busy", "bad": "bad"}.get(tone, "")
        return {"tone": tone, "status": safe(sentence, 300), "icon": icon, "detail": safe(detail or "", 300),
                "progress": -2.0 if frac is None else float(frac)}

    def page_view(self):
        """Game info: the name, the cover, the facts the record has (a fact
        it doesn't have, or that isn't known until the game is downloaded,
        is left out), the notes, and the buttons."""
        if self.screen != "game" or not self.page:
            return {}
        rec = self.page_rec or {"id": self.page}
        dl = self.downloads.get(self.page)
        missing = (lib.NOT_PROVIDED, lib.NOT_KNOWN, None, "")
        # How long it's been played and when (milestone 016): nothing for a
        # game never played.
        src = rec.get("source") if isinstance(rec.get("source"), dict) else {}
        if lib.is_moonlight(rec):
            badge = lib.runtime_badge(rec) or "Stream"
            host_name = src.get("host_name") or ""
            facts = [
                ("Runtime", badge),
                ("PC status", self.moonlight_host_status_label(rec)),
                ("Stream preset", self.moonlight_game_preset_label(self.page)),
                ("Played", lib.playtime_text(rec)),
                ("Last played", lib.last_played_text(rec)),
                ("Save data", lib.save_fact(rec)),
            ]
            acts = self.page_actions()
            return {
                "id": self.page, "name": safe(lib.display_name(rec), 200), "cover": cover_view(self.page, rec),
                "badge": safe(badge, 80), "host_name": safe(host_name, 80),
                "host_status": self.moonlight_host_status_label(rec),
                "facts": [{"label": k, "value": safe(v, 300)} for k, v in facts if v not in missing],
                "notes": [safe(n, 300) for n in lib.notes(rec)],
                "actions": [a[0] for a in acts], "focus": self.page_index(acts),
            }
        src_name = catalog_ui.source_label(rec)
        rt_val = rec.get("runtime")
        show_rt = bool(src_name or string(rec.get("adapter"))
                       or (isinstance(rt_val, str) and rt_val not in ("", "couchmix-1")))
        facts = [("Source", src_name),
                 ("Runtime", itch_ui.runtime_badge(rec) if show_rt else None),
                 ("Creator", rec.get("creator")),
                 ("Played", lib.playtime_text(rec)), ("Last played", lib.last_played_text(rec)),
                 ("Version", lib.version_text(rec)), ("Size", lib.size_text(rec, dl)),
                 ("Players", lib.players_text(rec))]
        facts.extend(("Connection", label) for label in lib.endpoint_labels(rec))
        if lib.wants_network(rec):
            facts.append(("Network use", lib.network_use_text(rec)))
        ra_prog = self.ra_progress_for(self.page)
        if ra_prog:
            facts.append(("Achievements", ra_prog["fact"]))
        if not wave34_ui.is_stream_only(rec):
            facts.append(("Save data", lib.save_fact(rec)))
        facts.append(("Address", rec.get("url") or rec.get("normalized_url")))
        acts = self.page_actions()
        page_notes = [safe(n, 300) for n in lib.notes(rec)]
        st = lib.state_of(rec, dl)
        if st in ("gog_preview", "cloud_preview"):
            desc = string(rec.get("description"))
            if desc:
                page_notes.append(safe(desc, 300))
        elif st == "catalog_preview":
            desc = string(rec.get("description"))
            if desc:
                page_notes.append(safe(desc, 300))
            if rec.get("needs_data") or rec.get("ready_to_run") is False:
                page_notes.append("BYOD Data Required: drop your own game files after installing.")
                instr = string(rec.get("byod_instructions"))
                if instr:
                    page_notes.append(safe(instr, 300))
                raw_req = rec.get("required_files")
                req = [str(x) for x in raw_req if isinstance(x, str) and x] if isinstance(raw_req, list) else []
                if req:
                    page_notes.append(safe("Required files: " + ", ".join(req[:6]), 300))
        elif st == "needs_data":
            raw_missing = rec.get("byod_missing") if isinstance(rec.get("byod_missing"), list) else rec.get("required_files")
            byod_missing = [str(x) for x in raw_missing if isinstance(x, str) and x] if isinstance(raw_missing, list) else []
            if byod_missing:
                page_notes.append(safe("Required files: " + ", ".join(byod_missing[:6]), 300))
            instr = string(rec.get("byod_instructions"))
            if instr:
                page_notes.append(safe(instr, 300))
        return {
            "id": self.page, "name": safe(lib.display_name(rec), 200), "cover": cover_view(self.page, rec),
            "facts": [{"label": k, "value": safe(v, 300)} for k, v in facts if v not in missing],
            "notes": page_notes,
            "ra_progress": ra_prog,
            "actions": [a[0] for a in acts], "focus": self.page_index(acts),
        }

    def kb_view(self):
        kb = self.kb
        if self.screen != "add" or not kb:
            return {}
        k = kb.focused()
        if self.add_pending:
            note, tone = "Adding...", "busy"
        elif self.add_error:
            note, tone = self.add_error, "bad"
        elif kb.shift:
            note, tone = "Shift is on: letters are capitals.", "accent"
        elif self.add_restored and not (kb.inputs or kb.typed or kb.pasted):
            note, tone = "This is what you typed last time. Clear starts over.", "dim"
        else:
            note, tone = "", "dim"
        shortcut = -1 if self.add_shortcut is None else self.add_shortcut
        row = -2 if self.add_shortcut is not None else (-1 if k is None else kb.row)
        return {"text": kb.text, "cursor": kb.cursor, "before": kb.before(), "after": kb.after(),
                "utf16_cursor": kb.utf16_cursor(), "shift": kb.shift,
                "row": row, "col": 0 if k is None else k.col,
                "span": osk.COLS if k is None else k.span, "note": note, "tone": tone,
                "shortcut": shortcut}

    @staticmethod
    def player(slot):
        """A pad's player, as Settings and the pairing screen say it after
        its name ("Pro Controller · Player 1"), so a long name is cut short
        before it, not the number: "" before it has one."""
        return f"Player {slot + 1}" if slot is not None else ""

    def pairing_view(self):
        """The pairing screen (milestone 014's G-Pairing): what to do, and
        every pad, by player number: those connected (ticked), then those
        couchmix-bt is pairing that couchmix-input hasn't listed yet. Under
        them, a last line that says it's looking, or what's wrong."""
        if self.screen != "pairing":
            return {}
        rows, listed = [], set()
        for p in sorted(self.pads, key=lambda p: (slot_of(p.get("slot")) is None, p.get("slot") or 0)):
            listed.add(p["key"].lower())
            silent = bool(p.get("silent"))
            rows.append({"label": safe(p.get("name") or "Controller", 60), "player": self.player(slot_of(p.get("slot"))),
                         "status": "Not responding" if silent else "", "tone": "bad" if silent else "ok"})
        for address, p in sorted(self.pair_pads.items(), key=lambda kv: kv[1]["n"]):
            if address.lower() in listed:
                continue
            status, tone = {"pairing": ("Pairing...", "busy"), "connecting": ("Connecting...", "busy"),
                            "connected": ("Connecting...", "busy"),
                            "failed": ("Didn't pair: hold its pairing button again", "bad")}[p["state"]]
            rows.append({"label": p["name"], "player": "", "status": status, "tone": tone})
        if not self.bt.up:
            status, tone = "Bluetooth isn't running, so nothing can pair. It starts again by itself.", "bad"
        elif self.pair_error:
            status, tone = self.pair_error, "bad"
        else:
            status, tone = "Looking for controllers", "busy"
        return {"title": PAIR_TITLE, "line": PAIR_LINE, "pads": rows[:PAIR_ROWS], "status": status, "tone": tone,
                "active": self.pair_session is not None, "done": "Next" if self.setup_first_step() else "Done",
                "step": self.step_text()}

    def dialog_view(self):
        """The dialog on screen: its question, a line on what it means,
        its two buttons (yes, the action, drawn at the left; no, Cancel or
        what stands for it, at the right) and which has the focus."""
        d = self.dialog_words()
        if d:
            d["focus"] = self.dialog_focus() or "yes"
        return d

    def dialog_words(self):
        if self.prompt:
            who = safe(self.prompt.get("name") or self.prompt.get("address") or "A controller", 60)
            if self.prompt.get("request") == "confirmation":
                return {"kind": "prompt", "title": f"Pair {who}?", "body": "", "yes": "Pair", "no": "Cancel"}
            return {"kind": "prompt", "title": f"Let {who} connect?", "body": "", "yes": "Connect", "no": "Cancel"}
        if self.power_ask or self.trial_shown():
            return self.system_dialog()
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "switch":
            c = self.confirm
            return {"kind": "confirm", "title": safe(f"Close {c['paused']} and start {c['name']}?", 300),
                    "body": safe(f"{c['paused']} is saved and closed first. One game runs at a time.", 400),
                    "yes": "Close and start", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "network":
            c = self.confirm
            if c.get("waiting"):
                return {"kind": "network", "title": "Saving network choice...",
                        "body": "The game starts after the console saves your choice." if c.get("launch")
                                else "Waiting for the console to save your choice.",
                        "yes": "Saving...", "no": "Play offline", "waiting": True}
            title, body = lib.NET_ASK
            pages = lib.endpoint_pages(c) or [[]]
            page = min(c.get("page", 0), len(pages) - 1)
            text = body.format(endpoints="\n".join(pages[page]))
            if len(pages) > 1:
                text += f"\nConnections: page {page + 1} of {len(pages)}"
            return {"kind": "network", "title": safe(title.format(name=c["name"]), 300),
                    "body": "\n".join(safe(line, 300) for line in text.splitlines()),
                    "yes": "Allow connections", "no": "Play offline" if c.get("launch") else "Deny network",
                    "pages": len(pages)}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "profile_switch":
            c = self.confirm
            who = safe((self.current() or {}).get("name") or "this profile", 40)
            return {"kind": "confirm", "title": safe(f"Close {c['paused']} and switch to {c['name']}?", 300),
                    "body": safe(f"{c['paused']} is saved and closed first. Its save stays with {who}.", 400),
                    "yes": "Close and switch", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "itch_unlink":
            return {"kind": "confirm", "title": f"Unlink itch.io from {self.confirm['name']}?",
                    "body": "Installed games stay playable offline.", "yes": "Unlink", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "ra_unlink":
            return {"kind": "confirm", "title": f"Unlink RetroAchievements from {self.confirm['name']}?",
                    "body": "Synced achievements stay on your RetroAchievements profile.", "yes": "Unlink", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "gog_unlink":
            return {"kind": "confirm", "title": f"Unlink GOG.com from {self.confirm['name']}?",
                    "body": "Installed games stay playable offline.", "yes": "Unlink", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "ml_unpair":
            return {"kind": "confirm", "title": safe(f"Unpair {self.confirm['name']}?", 300),
                    "body": "Pinned games from this PC will be removed from Couchmix. Your PC games stay untouched.",
                    "yes": "Unpair", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "ml_unpin":
            return {"kind": "confirm", "title": safe(f"Unpin {self.confirm['name']}?", 300),
                    "body": "It will be removed from your Couchmix library. The game stays on your PC.",
                    "yes": "Unpin", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "ml_reconnect":
            c = self.confirm
            host_name = c.get("host_name") or "your PC"
            if c.get("rejected") or c.get("reason") in ("host_unreachable", "moonlight_offline"):
                return {"kind": "confirm", "title": safe(f"Couldn't reach {host_name}", 300),
                        "body": "Make sure your PC is awake, on the same network, and running Sunshine.",
                        "yes": "Try again", "no": "Back to Library"}
            return {"kind": "confirm", "title": safe(f"Lost connection to {host_name}", 300),
                    "body": "The stream connection dropped. Your game may still be running on your PC.",
                    "yes": "Reconnect", "no": "Back to Library"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "delete_profile":
            name = self.confirm["name"]
            return {"kind": "confirm", "title": safe(f"Delete {name} and {name}'s saves?", 300),
                    "body": "Their playtime and recent games go too. This can't be undone.",
                    "yes": "Delete", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "forget_net":
            return self.forget_net_words(self.confirm)
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "devmode_off":
            return self.devmode_off_words()
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "forget":
            return {"kind": "confirm", "title": safe(f"Forget {self.confirm['name']}?", 300),
                    "body": "To play with it again, pair it again.", "yes": "Forget", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "itch_web_warn":
            return {"kind": "confirm", "title": safe(f"Download {self.confirm['name']}?", 300),
                    "body": "This HTML5 game isn't tagged for gamepads and may need a keyboard or mouse.",
                    "yes": "Download anyway", "no": "Cancel"}
        if self.confirm and self.at_screens():
            title, body, yes = lib.CONFIRM[self.confirm["cmd"]]
            size = self.confirm.get("size")
            body = body.replace("{size}", lib.DISCARD_SIZE.format(size=size) if size else "")
            return {"kind": "confirm", "title": safe(title.format(name=self.confirm["name"]), 300),
                    "body": body, "yes": yes, "no": "Cancel"}
        return {}

    def pad_layout(self):
        """What the buttons of the pad in use say (couchmix-input's
        layout): the pad pressed last, else player 1's."""
        pads = [p for p in self.pads if p.get("key") == self.last_pad] or self.numbered() or self.pads
        layout = pads[0].get("layout") if pads else None
        return layout if isinstance(layout, str) else "xbox"

    def glyph(self, label):
        return GLYPHS.get(self.pad_layout(), {}).get(label, label)

    def launch_view(self):
        """The starting screen, for a game that's slow to start: on the Pi
        a Godot cart took 9 s to its first frame, which was a blank screen."""
        if self.look() != "launching":
            return {}
        if self.ml_waking and self.ml_waking.get("state") in ("waking", "online"):
            w = self.ml_waking
            gid = string(w.get("game_id")) or string((self.starting or {}).get("game"))
            host_name = safe(w.get("host_name") or "your PC", 80)
            name = self.name_of(gid) if gid and self.game_rec(gid) else ""
            if w["state"] == "waking":
                elapsed = max(0.0, float(w.get("elapsed_s") or 0.0))
                timeout = max(1.0, float(w.get("timeout_s") or 45.0))
                frac = min(1.0, elapsed / timeout)
                note = f"Waiting for PC ({int(elapsed)}s / {int(timeout)}s)..." if elapsed > 0 else "Sending Wake-on-LAN packet..."
                return {
                    "title": safe(f"Waking {host_name}...", 200),
                    "cover": cover_view(gid, self.game_rec(gid)) if gid and self.game_rec(gid) else {},
                    "name": safe(name, 120),
                    "note": note,
                    "waking": True,
                    "progress": frac,
                }
            return {
                "title": safe(f"Connecting to {host_name}...", 200),
                "cover": cover_view(gid, self.game_rec(gid)) if gid and self.game_rec(gid) else {},
                "name": safe(name, 120),
                "note": "PC is awake. Starting stream...",
                "waking": True,
                "progress": -1.0,
            }
        if not self.starting:
            return {}
        gid, cart = string(self.starting.get("game")), string(self.starting.get("cart"))
        # A library game's name is in its record, which a launcher that has
        # just started may not have yet.
        name = self.name_of(gid) if gid and self.game_rec(gid) else pretty_cart(cart) if cart and not gid else None
        slow = self.clock() - self.starting_since >= LAUNCH_SLOW_S
        return {"title": safe(f"Starting {name}..." if name else "Starting a game...", 200),
                "cover": cover_view(gid or cart, self.game_rec(gid) if gid else None) if name else {}, "name": safe(name or "", 120),
                "note": "Some games take a while to start." if slow else ""}

    def hints(self):
        """The buttons that do something here, named as on the pad in use."""
        return [(self.glyph(b), what) for b, what in self.hints_for()]

    def hints_for(self):
        if self.look() == "launching":
            return [("B", "Cancel")]  # the starting screen's (Launching.qml)
        if self.cancelling:
            return []  # nothing to press until the cancelled game has gone
        # The power menu, and the screen while the console goes down, cover
        # a dialog under them and show their own; a BlueZ prompt is over both.
        if self.dialog_key() and (self.prompt or not (self.power_menu or self.powering)):
            return self.dialog_hints()
        if self.browsing_tabs and not (self.power_menu or self.powering or self.quitting()):
            return [("B", "Back"), ("A", "Select")] if self.bar != "avatar" or self.current() else [("B", "Back")]
        if (more := self.system_hints()) is not None:
            return more
        if self.state == "paused" and self.quitting():
            return []  # nothing to press until the suspended game has gone
        if self.pmenu and self.pmenu.get("editor") == "name":
            kb = self.pmenu["form"].kb
            save = kb.row == osk.FIELD or kb.focused().action == osk.DONE
            return [("B", "Cancel"), ("X", "Delete"), ("Start", "Save"), ("A", "Save" if save else "Type")]
        if self.pmenu and self.pmenu.get("editor") == "avatar":
            return [("B", "Cancel"), ("A", "Select")]
        if self.itch_modal and self.itch_modal["kind"] == "versions":
            return [("B", "Back"), ("A", "Select")]
        if self.opts or self.pmenu:
            return HINTS["options"]
        if self.screen == "profile" and self.pform:
            f = self.pform
            if f.area == "avatars":
                return [("B", "Back"), ("A", "Select")]
            if f.pending:
                return [("B", "Cancel")] if not f.setup else []
            if f.setup:
                a = f.a_does()
                return [("B", "Back"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"),
                        ("Start", "Next"), ("A", "Next" if a == "Save" else a)]
            return [("B", "Cancel"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"),
                    ("Start", "Save" if f.pid else "Add"), ("A", f.a_does())]
        if self.screen == "wifipass" and self.wifi:
            k = self.wifi["kb"].focused()
            a = "Join" if k is None or k.action == osk.DONE else "Show" if k.action == osk.SHOW and \
                self.wifi["kb"].hidden else "Hide" if k.action == osk.SHOW else "Type"
            return [("B", "Cancel"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"), ("Start", "Join"),
                    ("A", a)]
        if self.screen == "wifijoin" and self.wifi:
            v = self.wifijoin_view()
            if not v.get("done"):
                return [("B", "Back")]
            if v["button"] in ("Try again", "Enter password"):
                return [("B", "Done"), ("A", v["button"])]
            return [("A", v["button"])]
        if self.screen == "setupwifi" and self.setup and self.setup_wifi_mode() == "pick":
            return [("B", "Back"), ("LB/RB", "Letters"), ("A", "Select")]
        if self.screen in ("setupwifi", "setuptv"):
            return [("B", "Back"), ("A", "Select")]
        if self.screen == "devmode" and self.devscreen is not None:
            return self.devmode_hints()
        if self.setup_first_step():
            return [("A", "Next")]
        if self.itch_modal:
            if self.itch_modal.get("kind") == "purchase":
                return [("B", "Close"), ("A", "Check now")]
            return [("B", "Close")]
        if self.screen == "itchauth":
            st = self.itch_auth_state.get("state")
            if st in ("denied", "expired", "error", "cancelled"):
                return [("B", "Back"), ("A", "Try again")]
            return [("B", "Cancel")]
        if self.screen == "itch":
            if self.itch_tab == "library" and not self.itch_acct.get("linked"):
                return [("B", "Back"), ("LB/RB", "Switch tab"), ("A", "Link itch.io")]
            return [("B", "Back"), ("LB/RB", "Switch tab"), ("X", "Refresh"), ("A", "View")]
        if self.screen == "catalog":
            return [("B", "Back"), ("LB/RB", "Switch tab"), ("Y", "Refresh"), ("X", "GOG.com"), ("A", "View")]
        if self.screen == "landrop":
            if not self.landrop_state.get("active") and not self.landrop_state.get("starting"):
                if self.landrop_state.get("error"):
                    return [("B", "Back"), ("A", "Try again")]
                return [("B", "Back"), ("A", "Restart")]
            return [("B", "Back"), ("X", "Refresh")]
        if self.screen == "gog":
            if self.gog_code_kb is not None:
                k = self.gog_code_kb.focused()
                done = k is None or k.action == osk.DONE
                return [("B", "Cancel"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"),
                        ("Start", "Connect"), ("A", "Connect" if done else "Type")]
            ast = self.gog_auth_state.get("state")
            if ast == "starting":
                return [("B", "Cancel")]
            if ast == "pending":
                return [("B", "Cancel"), ("Y", "Enter code")]
            if ast == "error":
                return [("B", "Back"), ("A", "Try again")]
            if not self.gog_acct.get("linked") and not self.gog_games:
                return [("B", "Back"), ("A", "Connect GOG.com")]
            if not self.gog_acct.get("linked"):
                return [("B", "Back"), ("Y", "Connect GOG.com"), ("X", "Refresh"), ("A", "View")]
            return [("B", "Back"), ("X", "Refresh"), ("A", "View")]
        if self.screen == "streaming":
            if self.streaming_tab == "playstation":
                return [("B", "Back"), ("LB/RB", "Switch tab"), ("X", "Discover"), ("A", "Select")]
            signed_in = wave34_ui._cloud_is_signed_in(self.cloud_accts.get(self.streaming_tab))
            games = self.cloud_games.get(self.streaming_tab) or []
            hints = [("B", "Back"), ("LB/RB", "Switch tab")]
            if signed_in:
                hints.append(("Y", "Clear Cloud Session"))
            hints.append(("X", "Refresh"))
            if games:
                hints.append(("A", "View"))
            return hints
        if self.screen == "consolepair":
            if self.consolepair_kb is not None:
                k = self.consolepair_kb.focused()
                done = k is None or k.action == osk.DONE
                return [("B", "Cancel"), ("LB/RB", "Move cursor"), ("X", "Delete"), ("Y", "Shift"),
                        ("Start", "Done"), ("A", "Done" if done else "Type")]
            ef = (self.consolepair or {}).get("edit_field")
            a_lbl = "Edit" if ef in ("host_ip", "psn_account_id") else "Select"
            return [("B", "Back"), ("Y", "PS5/PS4"), ("X", "Delete"), ("Start", "Pair"), ("A", a_lbl)]
        if self.screen == "moonlight_pair":
            return self.moonlight_pair_hints()
        if self.screen == "moonlight_browse":
            return self.moonlight_browse_hints()
        if self.screen == "home":
            if self.bar:
                menu = self.bar != "avatar" or self.current() is not None
                return [("B", "Back"), ("A", "Select")] if menu else [("B", "Back")]
            return self.tile_hints(self.row_items()[self.row_index()][0], [])
        if self.screen == "all":
            items = self.all_items()
            return self.tile_hints(items[self.all_index()][0], [("B", "Back")]) if items else [("B", "Back")]
        if self.screen == "add" and self.add_shortcut is not None:
            return [("B", "Cancel"), ("A", "Select")]
        if self.screen == "game":
            return HINTS["game"] if self.page_actions() else HINTS["game_none"]
        if self.screen == "order" and self.order and self.order_all_pressed():
            return HINTS["order_done"]
        return HINTS.get(self.screen, [])

    def tile_hints(self, key, back):
        """Options when the tile has a menu, then B (on All games), then
        Stream from PC (when Moonlight is available), then what A does, rightmost."""
        options = [("Start", "Options")] if key[0] in ("game", "cart") and self.option_items(key) else []
        stream = [("X", "Stream from PC")] if self.has_library and self.ml_hosts_loaded else []
        return options + back + stream + [("A", self.a_does(key))]

    # ── the screen dimming and going off (milestone 016) ──
    def screen_setting(self):
        """(off_s, dim_s): Screen off after, as couchmix-system keeps it (0:
        Never; the default until it says), and when to dim if a tool or a
        test set that (else None)."""
        s = (self.sys.get("display") or {}).get("screen") or {}
        off = s.get("off_s")
        return (off if off is not None else SCREEN_OFF_DEFAULT), s.get("dim_s")

    def sleep_times(self):
        """(dim after, off after): seconds with no press. Dimming comes a
        third of the way in, at least DIM_FLOOR_S, and not at all if that's
        no sooner than off. (None, None) for Never."""
        off, dim = self.screen_setting()
        if not off:
            return None, None
        if dim is None:
            dim = max(off / 3, DIM_FLOOR_S)
        return (dim if dim < off else None), off

    def idle_applies(self):
        """The screens are up (a suspended game counts) with nothing
        starting or going: the only time the screen dims."""
        return (self.state_known and self.at_screens() and self.look() in SCREENS and not self.powering
                and not self.cancelling)

    def check_sleep(self):
        """After whatever changes what's in front or the setting, and on its
        own timer: dim, then off, once nothing has been pressed for long
        enough, counting from the last press or from when the screens came
        back. It only ever goes deeper here; a press wakes it (woken_by). A
        game in front wakes it at once. One timer at a time, a check at
        most every 30 s: Qt's coarse timers can be 5% late."""
        now = self.clock()
        if not self.idle_applies():
            self.idle_since = None
            if self.sleep != "awake":
                self.wake("game" if self.state in GAME_FRONT else "screens", None)
            return
        if self.idle_since is None:
            self.idle_since = now
        dim, off = self.sleep_times()
        if off is None:
            return
        since = max(self.active_at, self.idle_since)
        want = "off" if now - since >= off else "dim" if dim is not None and now - since >= dim else "awake"
        if SLEEP_LEVELS.index(want) > SLEEP_LEVELS.index(self.sleep):
            self.go_dark(want, now - since)
        nxt = {"awake": dim if dim is not None else off, "dim": off}.get(self.sleep)
        if nxt is not None:
            due = since + nxt
            if self.sleep_timer is None or due < self.sleep_timer:
                self.sleep_timer = due
                self.timer(min(max(0.0, due - now) + 0.06, 30.0), lambda: self.sleep_due(due))

    def sleep_due(self, due):
        if self.sleep_timer == due:
            self.sleep_timer = None
        self.check_sleep()

    def go_dark(self, level, quiet):
        """Dim (the screen under a black veil at 70%), or off: black, then
        the output off once that frame is out (dark_drawn). Either way the
        launcher draws nothing more until it wakes (backend.py freezes)."""
        old, self.sleep = self.sleep, level
        self.dark_sent = False
        self.log("screen_" + level, after_s=round(quiet, 1), state=self.state, screen=self.screen,
                 **{"from": old})
        if old == "awake":
            self.inp.send(cmd="screen", asleep=True)  # Home mustn't resume a suspended game
        if level == "off" and self.screen == "padtest" and self.test:
            # couchmix-input silences the motors while it's dark; the test
            # itself ends with the screen (milestone 018's review).
            self.close_padtest("asleep")

    def dark_drawn(self):
        """The black frame is out (backend.py): couchmix-system turns the
        output off, and the TV shows no signal and can sleep."""
        if self.sleep == "off" and not self.dark_sent:
            self.dark_sent = True
            self.log("screen_power", on=False)
            self.system.send(cmd="screen_power", on=False)

    def woken_by(self, source, action, repeat):
        """A press, the power button or a pad connecting: the last activity.
        If the screen is dim or off it wakes, and that press does nothing
        else, nor do the repeats of it held. True when it's taken."""
        if repeat and self.wake_hold:
            return True
        if not repeat:
            self.wake_hold = False
        self.active_at = self.clock()
        if self.sleep == "awake":
            if self.output_dark() and self.clock() - (self.screen_on_asked or -1e9) >= SCREEN_ON_PRESS_S:
                self.screen_on("press")  # still dark from an on that failed: try again
            return False
        self.wake(source, action)
        self.wake_hold = action is not None
        return True

    def wake(self, source, action):
        old, self.sleep = self.sleep, "awake"
        self.log("screen_wake", source=source, action=action, state=self.state, **{"from": old})
        self.inp.send(cmd="screen", asleep=False)
        if old == "off" or self.dark_sent:
            self.screen_on(None)
        self.dark_sent = False
        if old == "off" and self.at_screens() and self.look() in SCREENS and len(self.profiles) >= 2:
            # Back from off, it may be someone else on the sofa (milestone 017).
            self.open_whos("wake")
        self.join_screen_seen()
        if old != "awake":
            self.scan_now()  # a list of networks up: none were asked for in the dark
            if source != "pairing":
                self.liven_pairing(source)
        self.check_sleep()

    def output_power(self):
        """Whether the output is on, as couchmix-system last said."""
        return ((self.sys.get("display") or {}).get("screen") or {}).get("power")

    def output_dark(self):
        """The output is off, and we want it on."""
        return self.sleep != "off" and self.output_power() == "off"

    def screen_on(self, why):
        self.screen_on_asked = self.clock()
        self.log("screen_power", on=True, **({"why": why} if why else {}))
        self.system.send(cmd="screen_power", on=True)

    def screen_power_replied(self, msg):
        """couchmix-system's answer, with the output's power as it is now.
        An on that didn't take is asked again (SCREEN_ON_RETRY_S). An off
        refused (no wlopm, say) leaves the screen black, drawn by us."""
        screen = (self.sys.get("display") or {}).get("screen")
        if screen is not None and msg.get("power") in ("on", "off"):
            screen["power"] = msg["power"]
        if not msg.get("ok"):
            self.log("system_refused", cmd="screen_power", error=msg.get("error"), detail=msg.get("detail"),
                     power=msg.get("power"))
        if not self.output_dark():
            self.screen_on_tries = 0
            return
        if self.screen_on_retry is not None:
            return
        wait = SCREEN_ON_RETRY_S[min(self.screen_on_tries, len(SCREEN_ON_RETRY_S) - 1)]
        self.screen_on_tries += 1
        at = self.screen_on_retry = self.clock() + wait
        self.timer(wait, lambda: self.screen_on_due(at))

    def screen_on_due(self, at):
        if self.screen_on_retry != at:
            return
        self.screen_on_retry = None
        if self.output_dark():
            self.screen_on("retry")

    def screen_power_seen(self):
        """couchmix-system says the output is off while we're not (a
        launcher before this one turned it off, say): on again. Not again
        within SCREEN_ON_PRESS_S of the last ask: a wlopm that hangs holds
        couchmix-system up for its timeout each time."""
        if self.output_dark() and self.clock() - (self.screen_on_asked or -1e9) >= SCREEN_ON_PRESS_S:
            self.screen_on("was_off")

    def sleep_view(self):
        return self.sleep

    # ── couchmix-system: Settings and the power menu (milestone 006) ──
    def on_system_up(self):
        self.system.send(cmd="info")

    def on_system_down(self):
        self.sys = {}
        self.dev = {}  # developer mode: not known until it's back
        self.tz = {}
        self.trial_until = self.trial_id = None
        self.on_net_down()
        # A restart takes the service down with everything else, so the
        # screen stays as it is; if the service comes back instead, its
        # first state ends it.
        self.power_seen = bool(self.powering)

    def on_system(self, msg):
        """A message from couchmix-system."""
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "system":
            power = msg.get("power")
            self.sys = {"display": self.clean_display(msg.get("display")),
                        "sound": self.clean_sound(msg.get("sound")),
                        "power": power if isinstance(power, dict) else None}
            now_displays = {(o["name"], o["display"]) for o in self.sys["display"]["outputs"]}
            new_display = self.seen_displays is not None and bool(now_displays - self.seen_displays)
            self.seen_displays = now_displays
            self.trial_changed()
            self.power_changed()
            if new_display and not self.woken_by("display", None, False):
                self.liven_pairing("display")
            self.screen_power_seen()
            self.check_sleep()  # Screen off after may have changed
            self.on_country_state(msg.get("wifi_country"))
            self.on_net_state(msg.get("network"))
            self.on_setup_state(msg.get("setup"))
            self.on_dev_state(msg.get("devmode"))
            self.on_tz_state(msg.get("time_zone"))
        elif rt == "info" and msg.get("ok"):
            self.sys_info = msg
        elif rt == "screen_power":
            self.screen_power_replied(msg)
        elif rt in ("wifi_join", "wifi_forget"):
            self.on_net_reply(rt, msg)
        elif rt == "setup":
            self.on_setup_reply(msg)
        elif rt in ("devmode", "devmode_enroll"):
            self.on_dev_reply(rt, msg)
        elif rt == "wifi_country":
            self.on_country_reply(msg)
        elif rt == "time_zone":
            self.on_tz_reply(msg)
        elif rt == "set_screen_off" and not msg.get("ok"):
            self.log("system_refused", cmd=rt, error=msg.get("error"), detail=msg.get("detail"))
            self.say(safe(msg.get("error") or "That didn't work.", 200))
        elif rt in ("set_mode", "keep_mode", "revert_mode", "volume", "mute", "power") and not msg.get("ok"):
            self.log("system_refused", cmd=rt, error=msg.get("error"), detail=msg.get("detail"))
            if rt == "power":
                verb = POWER_WORDS.get(self.powering, ("do that",))[0].lower()
                self.powering = None
                self.say(f"The console couldn't {verb} right now.")
            else:
                self.say(safe(msg.get("error") or "That didn't work.", 200))

    @staticmethod
    def clean_display(d):
        d = d if isinstance(d, dict) else {}
        outs = []
        for o in dicts(d.get("outputs")):
            name = string(o.get("name"))
            if name:
                outs.append({"name": safe(name, 40), "display": safe(o.get("display") or name, 120),
                             "mode": mode_of(o.get("mode")), "auto": mode_of(o.get("auto")),
                             "rule": string(o.get("rule")), "override": mode_of(o.get("override")),
                             "preferred": mode_of(o.get("preferred")),
                             "modes": [m for m in map(mode_of, dicts(o.get("modes"))[:200]) if m]})
        t = d.get("trial") if isinstance(d.get("trial"), dict) else {}
        mode = mode_of(t.get("mode"))
        trial = {"mode": mode, "seconds": number(t.get("seconds")) or 0} if mode else None
        return {"outputs": outs, "trial": trial, "error": string(d.get("error")),
                "screen": Console.clean_screen(d.get("screen"))}

    @staticmethod
    def clean_screen(s):
        """Screen off after (off_s, 0 for Never), dim_s (a tool's, else
        None) and whether the output is on, as couchmix-system says."""
        s = s if isinstance(s, dict) else {}
        off = s.get("off_s")
        off = off if isinstance(off, int) and not isinstance(off, bool) and 0 <= off <= 86400 else SCREEN_OFF_DEFAULT
        dim = s.get("dim_s")
        dim = dim if isinstance(dim, int) and not isinstance(dim, bool) and 0 < dim else None
        return {"off_s": off, "dim_s": dim, "power": "off" if s.get("power") == "off" else "on"}

    @staticmethod
    def clean_sound(s):
        s = s if isinstance(s, dict) else {}
        vol = number(s.get("volume"))
        return {"volume": None if vol is None else int(max(0, min(100, vol))), "muted": s.get("muted") is True,
                "output": string(s.get("output")), "error": string(s.get("error"))}

    def output(self):
        """The display the launcher is on: couchmix-system's first."""
        outs = (self.sys.get("display") or {}).get("outputs") or []
        return outs[0] if outs else None

    # The display mode on trial: Keep, or it goes back by itself.
    def trial_changed(self):
        t = self.sys["display"]["trial"]
        if not t:
            self.trial_until = self.trial_id = self.trial_answered = None
        elif t["mode"]["id"] not in (self.trial_id, self.trial_answered):
            self.trial_id = t["mode"]["id"]
            self.trial_until = self.clock() + t["seconds"]  # its clock may not be ours: count from now
            self.trial_since = self.clock()
            self.trial_seq += 1
            self.trial_tick(self.trial_seq)

    def trial_tick(self, seq):
        """Once a second while the trial counts down, so the dialog's time
        is worked out again."""
        if seq == self.trial_seq and self.trial_until and self.clock() < self.trial_until:
            self.timer(min(1.0, self.trial_until - self.clock()), lambda: self.trial_tick(seq))

    def trial_shown(self):
        return bool(self.trial_id) and self.look() in SCREENS

    # The power menu, its confirm, and the screen while it happens.
    def power_pressed(self, via="button"):
        """The Pi's power button (power.py, via "button"), or a keyboard's
        power key (the compositor's key event, via "key"): the power menu.
        Over a game it pauses the game first, as Home does, and the menu
        comes up over the Home menu once it has. It no longer opens pairing
        (milestone 012): the pairing screen comes up by itself when no pad
        is here. On the Pi one press of the button comes both ways; the
        second is its echo, logged as power_button_echo and dropped."""
        now = self.clock()
        last, self.power_last = self.power_last, (now, via)
        if last and last[1] != via and now - last[0] < POWER_ECHO_S:
            self.power_last = None  # the next one, whichever way, is a press of its own
            self.log("power_button_echo", via=via, first=last[1], after_ms=round((now - last[0]) * 1000, 1))
            return
        self.log("power_button", state=self.state, via=via)
        if self.woken_by("power", None, False) or self.powering:
            return
        if self.state in GAME_FRONT:
            self.power_wait_until = self.clock() + POWER_PAUSE_S
            if self.state == "running":
                self.sup.send(cmd="home", t=self.clock())
            return  # a launch: paused once it runs (power_wait)
        self.open_power_menu("power_button")

    def power_wait(self, old):
        """The state changed while the power button waits for its pause."""
        if self.power_wait_until is None:
            return
        if self.state == "running" and old == "launching":
            self.power_wait_until = self.clock() + POWER_PAUSE_S
            self.sup.send(cmd="home", t=self.clock())
        elif self.state == "paused" and old != "paused" and self.clock() <= self.power_wait_until:
            self.power_wait_until = None
            self.open_power_menu("power_button")
        elif self.state not in GAME_FRONT or self.clock() > self.power_wait_until:
            self.power_wait_until = None

    def open_power_menu(self, why):
        """It stays until it's answered or cancelled, from any pad or the
        keyboard. A BlueZ prompt shows over it (power_view)."""
        if self.powering or self.state not in ("idle", "paused") or self.look() not in SCREENS:
            return
        if not self.power_menu:
            self.power_menu, self.power_sel = True, POWER_CANCEL
        self.log("power_menu", why=why, state=self.state)

    def press_power_menu(self, action):
        n = len(POWER_MENU)
        if action in ("up", "left"):
            self.power_sel = (self.power_sel - 1) % n
        elif action in ("down", "right"):
            self.power_sel = (self.power_sel + 1) % n
        elif action == "back":
            self.power_menu = False
        elif action == "confirm":
            self.power_menu = False
            what = POWER_MENU[self.power_sel][1]
            if what in POWER_WORDS:
                self.ask_power(what)

    def ask_power(self, action):
        """The confirm, with the focus on Cancel: Restart or Shut down is
        A only once the focus is moved to it. If the pad that opened it
        disconnects, it goes (pads_changed): turning a pad off takes
        presses."""
        self.power_ask = action
        self.power_ask_key = self.press_key
        self.power_ask_n += 1
        self.log("power_ask", action=action, state=self.state, key=self.press_key)

    def start_powering(self, action):
        """Nothing to choose until the console goes down. If it hasn't
        after POWER_GIVE_UP_S, the screen comes back."""
        if self.powering == action:
            return
        self.powering, self.power_seen = action, False
        self.power_menu, self.power_ask = False, None
        self.power_n += 1
        n = self.power_n
        self.timer(POWER_GIVE_UP_S, lambda: self.power_done(None, "", n))
        self.sync_pairing()  # going down: nothing more to pair

    def power_changed(self):
        """couchmix-system says how a restart or shutdown is going: under
        way, failed, or (a dry run) not done. Once it has said it's under
        way, a state with no power in it means it stopped (the service
        restarted, say)."""
        p = self.sys.get("power") or {}
        state, action = string(p.get("state")), p.get("action")
        if state in ("quitting", "going") and action in POWER_WORDS:
            self.start_powering(action)  # asked here, or from elsewhere (a tool over SSH)
            self.power_seen = True
        elif self.powering and (state in ("failed", "dry_run") or self.power_seen):
            self.power_done(state, safe(p.get("detail") or "", 160))

    def power_done(self, state, detail, n=None):
        if not self.powering or n is not None and n != self.power_n:
            return
        verb = POWER_WORDS[self.powering][0].lower()
        self.powering = None
        self.log("power_stopped", state=state, detail=detail)
        self.sync_pairing()
        if state == "dry_run":
            self.say(f"Dry run, so no {verb}: {detail}.", quiet=True)
        elif detail:
            self.say(f"The console couldn't {verb}. ({detail})")
        else:
            self.say(f"The console didn't {verb}.")

    def system_dialog(self):
        """The power confirm, or Keep this display mode."""
        if self.power_ask:
            verb = POWER_WORDS[self.power_ask][0]
            game = "The game is saved and closed first. " if self.state == "paused" else ""
            busy = next((g for g, d in self.downloads.items()
                         if d.get("state") in ("connecting", "downloading", "verifying")), None)
            if busy:  # cut off, it's "interrupted" after the restart
                game += f"{self.name_of(busy)} stops downloading; Resume picks it up later. "
            if self.power_ask == "reboot":
                return {"kind": "confirm", "title": "Restart the console?",
                        "body": game + "It comes back on by itself.", "yes": verb, "no": "Cancel"}
            return {"kind": "confirm", "title": "Shut down the console?",
                    "body": game + "To turn it on again, press its power button.", "yes": verb, "no": "Cancel"}
        mode = self.sys["display"]["trial"]["mode"]
        left = max(0, math.ceil(self.trial_until - self.clock())) if self.trial_until else 0
        return {"kind": "keep", "title": "Keep this display mode?",
                "body": f"{mode['name']}. If you don't answer, it goes back in {left} s.",
                "yes": "Keep", "no": "Go back"}

    def system_hints(self):
        """The hints for what's here, or None to leave it to hints()."""
        if self.power_menu or self.powering:
            return []  # the power menu shows its own
        if self.screen == "settings" and self.at_screens() and not self.confirm:
            if self.picker and self.picker.get("kind") == "tzcity":
                return timezone.TZ_HINTS  # LB and RB a letter at a time, as the setup's countries
            return HINTS["picker"] if self.picker else self.settings_hints()
        if self.screen in ("setuptv", "game") and self.picker and self.at_screens():
            return HINTS["picker"]
        return None

    def power_view(self):
        if self.powering:
            quitting = (self.sys.get("power") or {}).get("state") == "quitting"
            return {"going": True, "title": POWER_WORDS[self.powering][1],
                    "detail": "Saving and closing the game first." if quitting else ""}
        # A pairing prompt takes the keys over the menu (press), so it's on
        # screen instead; the menu comes back once it's answered.
        if self.power_menu and not self.prompt:
            return {"menu": True, "title": "Power", "items": [m[0] for m in POWER_MENU], "focus": self.power_sel,
                    "hints": [[self.glyph(b), what] for b, what in POWER_HINTS]}
        return {}

    # Settings (milestone 014's G-Settings), from the top bar's gear: the
    # sections at the left (Display, Sound, Controllers, Network, Storage,
    # Time zone, About, Power), the focused one's settings at the right. A
    # or right goes in among them, B or left comes back out, and B from
    # the sections goes back to the gear.
    def open_settings(self, section="display"):
        self.set_sel = [s for s, _ in SECTIONS].index(section)
        self.dev_taps = 0  # the version line's count starts again
        self.pane = False
        self.pane_key, self.pane_idx = None, 0
        self.rows_first = 0
        self.set_screen("settings")
        self.system.send(cmd="info")
        if self.has_library:
            self.sup.send(cmd="storage")  # what's free is on Storage's row
        if section == "controllers":
            self.bt.send(cmd="list")
        elif section == "moonlight":
            self.refresh_moonlight_hosts()
            self.refresh_moonlight_settings()

    def section(self):
        return SECTIONS[self.set_sel][0]

    def section_shown(self):
        """A section came into view: ask again for what it shows."""
        what = self.section()
        if what == "about":
            self.system.send(cmd="info")  # uptime and temperature, as they are now
        elif what == "controllers":
            self.bt.send(cmd="list")
        elif what == "storage" and self.has_library:
            self.sup.send(cmd="storage")
        elif what == "network":
            self.scan_now()
        elif what == "moonlight":
            self.refresh_moonlight_hosts()
            self.refresh_moonlight_settings()
        elif what == "timezone":
            self.ask_zones()  # the pickers' list, before A asks for it

    def send_system(self, cmd, **kw):
        self.log("system_cmd", cmd=cmd, **kw)
        if not self.system.send(cmd=cmd, **kw):
            self.say(NO_SYSTEM)
            return False
        return True

    def press_settings(self, action):
        acts = self.setting_acts()
        if self.pane and acts:
            return self.press_pane(action, acts)
        self.pane = False
        i = self.set_sel
        if action == "up" and i == 0:
            return self.focus_tab("gear")
        if action in ("up", "down"):
            j = max(0, min(len(SECTIONS) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.set_sel = j
                self.pane_key, self.pane_idx, self.rows_first = None, 0, 0
                self.log("focus_moved", screen="settings", **{"from": i, "to": j})
                self.section_shown()
        elif action in ("confirm", "right") and acts:
            self.pane = True
            if self.pane_key not in acts:
                self.pane_key = acts[0]  # its first row: Display's is the TV mode
            self.log("focus_moved", screen="settings", **{"from": i, "to": list(self.pane_key)})
        elif action == "back":
            if self.bar == "gear":
                self.focus_tab("gear")
            else:
                self.set_screen("home")

    def press_pane(self, action, acts):
        """Among a section's settings: up and down move, left and right
        change the volume on its row, A does what the row says."""
        i = self.setting_index(acts)
        act = acts[i]
        if action in ("up", "down"):
            j = max(0, min(len(acts) - 1, i + (1 if action == "down" else -1)))
            if j != i:
                self.pane_key, self.pane_idx = acts[j], j
                self.log("focus_moved", screen="settings", **{"from": list(act), "to": list(acts[j])})
        elif action in ("left", "right") and act[0] == "volume":
            self.send_system("volume", step=1 if action == "right" else -1)
        elif action in ("back", "left"):
            self.pane = False
            self.log("focus_moved", screen="settings", **{"from": list(act), "to": self.set_sel})
        elif action == "confirm":
            self.setting_do(act)

    def setting_do(self, act):
        if self.moonlight_setting_do(act):
            return
        what = act[0]
        if what in ("modes", "screen_off", "background"):
            self.open_picker(what)
        elif what == "padmenu":
            self.open_picker("pad", address=act[1], key=act[2])
        elif what == "test":
            self.open_padtest(act[1])
        elif what == "mute":
            self.send_system("mute")
        elif what == "pair":
            self.open_pairing("menu")
        elif what == "order":
            self.open_order()
        elif what == "forget":
            self.confirm = {"cmd": "forget", "id": act[1], "name": self.bt_name(act[1])}
            self.log("confirm_open", cmd="forget", id=act[1])
        elif what == "power":
            self.ask_power(act[1])
        elif what == "netmenu":
            self.open_picker("net", ssid=act[1])
        elif what == "version":
            self.version_press()  # developer mode's way in (devmode.py)
        elif what == "tz":
            self.open_tz()  # the regions, then the cities (timezone.py)
        elif what == "netjoin":
            x = self.network_of(act[1])
            if x and x["saved"]:
                self.open_picker("net", ssid=act[1])  # Join, Forget
            else:
                self.choose_network(act[1], "settings")

    def bt_name(self, address):
        pad = next((p for p in self.bt_pads if p["address"] == address), {})
        return safe(pad.get("name") or address, 60)

    # Lists over Settings, chosen from as the power menu is: the TV's modes
    # (milestone 015: a TV can offer 44, and listed in Display they pushed
    # other settings off the screen), Screen off after, and a pad's Test and
    # Forget (milestone 016).
    def picker_items(self, kind=None):
        """[(id, name, detail)] for the picker's kind. The TV's: Automatic
        first, saying what it would pick (and that mode not listed again
        unless it's the player's own), then every mode the TV offers."""
        kind = kind or (self.picker or {}).get("kind", "modes")
        if kind == "profile":
            return [("select", "Select", ""), ("edit", "Edit", "")]
        if kind == "background":
            return [(key, label, "Local time" if key == "auto" else "") for key, label in ROOM_BACKGROUNDS.items()]
        if kind == "screen_off":
            return [(s, label, "") for s, label in SCREEN_OFF_CHOICES]
        if kind == "pad":
            p = self.picker or {}
            items = [("test", "Test", "")] if self.pad_by_key(p.get("key")) else []
            return items + [("forget", "Forget", "")]
        if kind == "net":
            return self.net_picker_items((self.picker or {}).get("ssid"))
        if kind in ("tzregion", "tzcity"):
            return self.tz_items(kind, (self.picker or {}).get("region"))
        ml_items = self.moonlight_picker_items(kind)
        if ml_items is not None:
            return ml_items
        o = self.output()
        if not o or not o["modes"]:
            return []
        mine, auto = (o["override"] or {}).get("id"), o["auto"]
        items = [("auto", "Automatic", auto["name"] if auto else "")]
        items += [(m["id"], m["name"], "") for m in o["modes"]
                  if not (auto and m["id"] == auto["id"] and m["id"] != mine)]
        return items

    def picker_chosen(self, kind=None):
        """The id ticked: the mode in use, or Screen off after's setting;
        a pad's list has none."""
        kind = kind or (self.picker or {}).get("kind", "modes")
        if kind == "background":
            return self.background
        if kind == "screen_off":
            return self.screen_setting()[0]
        if kind in ("pad", "net", "profile", "ml_host"):
            return None
        if kind in ("tzregion", "tzcity"):
            return self.tz_chosen(kind)
        if kind in ("ml_preset", "ml_codec", "ml_bitrate", "ml_game_preset"):
            return self.moonlight_picker_chosen(kind)
        o = self.output() or {}
        return (o.get("override") or {}).get("id") or "auto"

    def open_picker(self, kind="modes", **more):
        self.picker = {"kind": kind, **more}  # what picker_items reads for a pad's list
        items = self.picker_items(kind)
        if not items:
            self.picker = None
            return
        ids = [i for i, _, _ in items]
        chosen = self.picker_chosen(kind)
        at = ids.index(chosen) if chosen in ids else 0
        self.picker.update(idx=at, first=max(0, min(at - PICKER_SHOWN // 2, len(items) - PICKER_SHOWN)))
        self.log("picker_open", list=kind, items=len(items), focus=at)

    def press_picker(self, action):
        """Up and down along the list, A chooses (a mode goes on trial: the
        Keep dialog follows), B goes back to Settings."""
        items = self.picker_items()
        if not items or not self.picker_on_screen():
            self.picker = None
            return
        i = max(0, min(self.picker["idx"], len(items) - 1))
        if action in ("up", "down") or (action in ("lb", "rb") and self.picker["kind"] == "tzcity"):
            if action in ("up", "down"):
                j = max(0, min(len(items) - 1, i + (1 if action == "down" else -1)))
            else:
                j = self.tz_letter(items, i, 1 if action == "rb" else -1)
            if j != i:
                self.picker["idx"] = j
                self.log("focus_moved", screen="picker", **{"from": i, "to": j})
        elif action == "back" and self.picker["kind"] == "tzcity":
            self.log("picker_close", why="back", list="tzcity")
            self.tz_back(self.picker.get("region"))  # to the regions, on this one
        elif action == "back":
            self.picker = None
            self.log("picker_close", why="back")
        elif action == "confirm":
            p, self.picker = self.picker, None
            chosen = items[i][0]
            self.log("picker_close", why="chosen", list=p["kind"], chosen=chosen)
            if p["kind"] == "profile":
                if chosen == "select":
                    self.choose_profile(p["pid"], "menu")
                else:
                    self.pmenu = None
                    self.open_pform(p["pid"])
            elif p["kind"] == "background":
                self.set_background(chosen)
            elif p["kind"] == "screen_off":
                self.send_system("set_screen_off", seconds=chosen)
            elif p["kind"] == "pad" and chosen == "test":
                self.open_padtest(p["key"])
            elif p["kind"] == "tzregion":
                self.open_picker("tzcity", region=chosen)
            elif p["kind"] == "tzcity":
                self.choose_tz(chosen)
            elif p["kind"] == "net" and chosen == "join":
                self.start_join(p["ssid"], None, "settings")
            elif p["kind"] == "net" and chosen == "password":
                self.open_wifipass(p["ssid"], "settings")
            elif p["kind"] == "net":
                self.ask_forget_net(p["ssid"])
            elif p["kind"] == "pad":
                self.confirm = {"cmd": "forget", "id": p["address"], "name": self.bt_name(p["address"])}
                self.log("confirm_open", cmd="forget", id=p["address"])
            elif self.moonlight_picker_choose(p, chosen):
                pass
            else:
                self.send_system("set_mode", mode=chosen, output=self.output()["name"])

    def picker_title(self):
        p = self.picker or {}
        if p.get("kind") == "profile":
            return self.profile_name(p["pid"])
        if p.get("kind") == "background":
            return "Room background"
        if p.get("kind") == "screen_off":
            return "Screen off after"
        if p.get("kind") == "pad":
            return self.bt_name(p.get("address"))
        if p.get("kind") == "net":
            return safe(p.get("ssid") or "", 64)
        if p.get("kind") == "tzregion":
            return "Time zone"
        if p.get("kind") == "tzcity":
            return safe(p.get("region") or "", 40)
        ml_title = self.moonlight_picker_title(p)
        if ml_title is not None:
            return ml_title
        return "TV mode"

    def picker_on_screen(self):
        if self.picker["kind"] == "profile":
            return self.screen == "home" and self.pmenu is not None
        if self.picker["kind"] == "ml_game_preset":
            return self.screen == "game"
        return self.screen in ("settings", "setuptv")

    def picker_view(self):
        """{title, rows: [{label, detail, check, focused}], more: "1-7 of
        44"}, the rows cut to PICKER_SHOWN around the focus, or {}."""
        if not self.picker or not self.picker_on_screen() or not self.at_screens():
            return {}
        items = self.picker_items()
        if not items:
            return {}
        n = len(items)
        i = self.picker["idx"] = max(0, min(self.picker["idx"], n - 1))
        first = max(0, min(self.picker["first"], n - PICKER_SHOWN))
        first = i if i < first else i - PICKER_SHOWN + 1 if i >= first + PICKER_SHOWN else first
        self.picker["first"] = first
        chosen = self.picker_chosen()
        rows = [{"label": safe(name, 80), "detail": safe(detail, 80), "check": mid == chosen, "focused": k == i}
                for k, (mid, name, detail) in enumerate(items)][first:first + PICKER_SHOWN]
        return {"title": self.picker_title(), "rows": rows,
                "more": f"{first + 1}–{min(n, first + PICKER_SHOWN)} of {n}" if n > PICKER_SHOWN else ""}

    def set_background(self, scene):
        if scene in ROOM_BACKGROUNDS and scene != self.background:
            self.background = scene
            self.keep_place()

    # A section's settings: groups of rows, each group under a label, as
    # the TV mode and room background. A row's act is what A (or left
    # and right) does on it: a tuple, also how its focus is kept while the
    # rows change under it; None on a row that's only to read.
    @staticmethod
    def setting_row(kind, label, detail="", act=None, check=False, tone="", icon="", level=-1.0, player="",
                    signal=-1, lock=False):
        """kind: "choice" (a tick when it's the one chosen), "picker" (what's
        chosen; A opens the list to choose from), "action",
        "pad" (with its player after its name), "volume" (a bar at level,
        0 to 1), "bar" (the same, under the words), "info" (a label and
        its value, detail) or "net" (a network: its signal, 0 to 4 bars,
        and a lock when it's secured; milestone 018)."""
        return {"kind": kind, "label": safe(label, 120), "player": player, "detail": safe(detail, 200), "act": act,
                "check": check, "tone": tone, "icon": icon, "level": float(level), "signal": signal, "lock": lock}

    @staticmethod
    def setting_group(label="", rows=(), note="", tone="muted", window=0):
        """window: rows in view at once, scrolled to the focus (0: all)."""
        return {"label": label, "rows": list(rows), "note": safe(note, 400), "tone": tone, "window": window}

    def setting_groups(self, what=None):
        what = what or self.section()
        return {"display": self.display_groups, "sound": self.sound_groups, "controllers": self.controller_groups,
                "network": self.network_groups, "moonlight": self.moonlight_groups,
                "storage": self.storage_groups, "timezone": self.tz_groups,
                "about": self.about_groups, "power": self.power_groups}[what]()

    def setting_acts(self):
        return [r["act"] for g in self.setting_groups() for r in g["rows"] if r["act"]]

    def setting_index(self, acts):
        """The focused row among acts: the same setting while it's there,
        else the same place."""
        if self.pane_key in acts:
            self.pane_idx = acts.index(self.pane_key)
        else:
            self.pane_idx = max(0, min(self.pane_idx, len(acts) - 1))
            self.pane_key = acts[self.pane_idx]
        return self.pane_idx

    def display_groups(self):
        """The TV mode, one row saying what's in use ("Automatic  1920 x
        1080 at 60 Hz", or the player's own mode): A opens the picker with
        every mode offered by the TV."""
        R, G = self.setting_row, self.setting_group
        o = self.output()
        if not self.system.up:
            modes = G("TV mode", note=NO_SYSTEM, tone="bad")
        elif not o or not o["modes"]:
            err = (self.sys.get("display") or {}).get("error")
            modes = G("TV mode", note=f"No display information: {err}" if err else "No display information yet.")
        else:
            mine, auto = o["override"], o["auto"]
            if mine:
                row = R("picker", mine["name"], "", ("modes",))
            else:
                row = R("picker", "Automatic", (auto or o["mode"] or {}).get("name") or "", ("modes",))
            modes = G("TV mode", [row])
        # Screen off after (milestone 016): one row saying what's chosen; A
        # opens the choices. It dims a third of the way in.
        off = self.screen_setting()[0]
        label = dict(SCREEN_OFF_CHOICES).get(off) or lib.plural(round(off / 60), "minute")
        return [modes, G("Screen off after", [R("picker", label, "", ("screen_off",))]),
                G("Room background", [R("picker", ROOM_BACKGROUNDS[self.background], "", ("background",))])]

    def sound_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=NO_SYSTEM, tone="bad")]
        s = self.sys.get("sound") or {}
        vol = s.get("volume")
        if vol is None:
            err = s.get("error")
            return [G(note=f"No sound information: {err}" if err else "No sound information yet.")]
        muted = s.get("muted") is True
        out = [G(rows=[R("volume", "Volume", "Muted" if muted else f"{vol}%", ("volume",), level=vol / 100,
                         tone="muted" if muted else ""),
                       R("choice", "Mute", "", ("mute",), muted)])]
        if s.get("output"):
            out.append(G("Output", [R("info", s["output"])]))
        return out

    def controller_groups(self):
        """Pair a controller, then the pads: those playing by player
        number, then the rest paired over Bluetooth. A on a connected
        paired one offers Test and Forget (milestone 016), on one that
        isn't connected asks to forget it, and on one by cable (nothing
        to forget) opens Test."""
        R, G = self.setting_row, self.setting_group
        connected = {p["key"].lower(): p for p in self.pads}
        out = [G(note=NO_BT, tone="bad")] if not self.bt.up else []
        actions = [R("action", "Pair a controller", act=("pair",), icon="add")]
        if self.pads:
            actions.append(R("action", "Change player order", act=("order",), icon="order"))
        out.append(G(rows=actions))
        pads = []  # (slot or None, row)
        for pad in self.bt_pads:
            address = pad["address"]
            p = connected.pop(address.lower(), None)
            name = safe(pad.get("name") or (p or {}).get("name") or address, 60)
            slot = slot_of((p or {}).get("slot"))
            detail, tone = self.pad_state(p, pad.get("connected") is True, pad.get("battery"), "Connected")
            act = ("padmenu", address, p["key"]) if p else ("forget", address)
            pads.append((slot, R("pad", name, detail, act, tone=tone, icon="pad", player=self.player(slot))))
        for key, p in connected.items():
            slot = slot_of(p.get("slot"))
            detail, tone = self.pad_state(p, True, None, "Wired")
            pads.append((slot, R("pad", safe(p.get("name") or "Controller", 60), detail, ("test", p["key"]),
                                 tone=tone, icon="pad", player=self.player(slot))))
        rows = [row for _, row in sorted(pads, key=lambda s: (s[0] is None, s[0] or 0))]
        out.append(G(rows=rows or [R("info", "No controllers yet")], window=PADS_SHOWN))
        return out

    @staticmethod
    def pad_state(p, connected, battery, plain):
        """What a pad's row says at its right end, from couchmix-input's p
        if it lists the pad, else from couchmix-bt; plain when there's
        nothing more to say of a connected pad."""
        if p and p.get("silent"):
            return "Not responding", "coral"
        b = battery_text((p or {}).get("battery") or battery)
        if p or connected:
            return (f"Battery {b}" if b else plain), "muted"
        return "Not connected", "muted"

    def storage_groups(self):
        R, G = self.setting_row, self.setting_group
        st = self.storage or {}
        free, total = number(st.get("free")), number(st.get("total"))
        if free is None:
            return [G(note="The console hasn't said yet." if self.sup.up else "Waiting for the console...")]
        low = self.storage_low()
        size = lib.fmt_size
        reserve = size(st.get("reserve"))
        rows = [R("bar", f"{size(free)} free", f"of {size(total)}" if total else "",
                  level=1 - free / total if total else -1.0, tone="coral" if low else "")]
        rows += [R("info", k, v or "Not known", tone="" if v else "muted") for k, v in (
            ("Games", size(st.get("carts_bytes"))), ("Saves", size(st.get("saves_bytes"))))]
        # Downloads that stopped part way keep what they got, to resume:
        # with big games that's gigabytes. The game's Discard download
        # gives it back, and Delete takes it with the game.
        parts = number(st.get("downloads_bytes"))
        if parts:
            rows.append(R("info", "Unfinished downloads", size(parts)))
        # Each game's shader cache (milestone 021), kept between launches
        # so it starts faster: up to 128 MiB a game, gone with the game.
        caches = number(st.get("caches_bytes"))
        if caches:
            rows.append(R("info", "Game caches", size(caches)))
        rows.append(R("info", "Kept free", f"{reserve}, for saves and logs" if reserve else "Not known",
                      tone="" if reserve else "muted"))
        return [G(rows=rows, note="Storage is almost full. Delete a game to make room." if low else "",
                  tone="bad")]

    def about_groups(self):
        R, G = self.setting_row, self.setting_group
        if not self.system.up:
            return [G(note=NO_SYSTEM, tone="bad")]
        i = self.sys_info or {}
        v = i.get("versions") if isinstance(i.get("versions"), dict) else {}
        temp = number(i.get("temperature_c"))
        model = v.get("model").strip() if isinstance(v.get("model"), str) else ""
        throttled = self.throttle_text(i.get("throttled"))
        facts = [("Launcher", v.get("launcher")), ("System", v.get("system")), ("Runner", v.get("runner")),
                 ("Console", v.get("console"))]
        if model:
            facts.append(("Model", model))
        facts += [("OS", v.get("os")), ("Kernel", v.get("kernel")),
                  ("labwc", v.get("labwc")), ("Uptime", fmt_uptime(i.get("uptime_s"))),
                  ("Temperature", None if temp is None else f"{temp:.0f} °C")]
        if throttled is not None or not self.sys_info:
            facts.append(("Throttled", throttled))
        # The first, the launcher's version, is the version line: A on it 7
        # times opens developer mode (milestone 020), as a phone's build
        # number does. Nothing says so.
        return [G(rows=[R("info", k, safe(val, 200) if isinstance(val, str) and val else "Not known",
                          act=("version",) if i == 0 else None, tone="" if isinstance(val, str) and val else "muted")
                        for i, (k, val) in enumerate(facts)])]

    def power_groups(self):
        R, G = self.setting_row, self.setting_group
        return [G(rows=[R("action", POWER_WORDS[a][0], act=("power", a)) for a in ("reboot", "poweroff")])]

    def settings_view(self):
        """Settings: the sections, the focused one, and its settings, the
        focused row marked (when the focus is among them), long lists cut
        to their window."""
        if self.screen != "settings":
            return {}
        groups = self.setting_groups()
        acts = [r["act"] for g in groups for r in g["rows"] if r["act"]]
        pane = self.pane and bool(acts)
        key = acts[self.setting_index(acts)] if pane else None
        for g in groups:
            for r in g["rows"]:
                r["focused"] = r.pop("act") == key and key is not None
            n, w = len(g["rows"]), g.pop("window")
            g["more"] = ""
            if w and n > w:
                # The focused row in view; with the focus back on the
                # sections, the one ticked.
                at = next((k for k, r in enumerate(g["rows"]) if r["focused"]), None)
                if at is None and not pane:
                    at = next((k for k, r in enumerate(g["rows"]) if r["check"]), 0)
                first = max(0, min(self.rows_first, n - w))
                if at is not None:
                    first = at if at < first else at - w + 1 if at >= first + w else first
                self.rows_first = first
                g["rows"] = g["rows"][first:first + w]
                g["more"] = f"{first + 1}–{first + w} of {n}"
        free = lib.fmt_size((self.storage or {}).get("free"))
        # Developer mode on says so beside About (milestone 020).
        ml_count = len(self.ml_hosts)
        detail = {"moonlight": (f"{ml_count} PC" + ("s" if ml_count != 1 else "")) if ml_count else "",
                  "storage": f"{free} free" if free else "", "timezone": self.tz.get("city") or "",
                  "about": "Developer mode on" if self.dev.get("on") else ""}
        return {"title": "Settings", "focus": self.set_sel, "pane": pane, "groups": groups,
                "sections": [{"label": label, "detail": detail.get(s, "")} for s, label in SECTIONS]}

    def settings_hints(self):
        acts = self.setting_acts()
        if self.section() == "about" and not self.dev.get("on"):
            return [("B", "Back")]  # the version line's A isn't one to show
        if not (self.pane and acts):
            return [("B", "Back"), ("A", "Select")] if acts else [("B", "Back")]
        act = acts[self.setting_index(acts)]
        if act[0] == "version":
            return [("B", "Back"), ("A", "Developer mode")]
        if act[0] == "netjoin":
            x = self.network_of(act[1])
            return [("B", "Back"), ("A", "Select" if x and x["saved"] else "Join")]
        return SETTING_HINTS.get(act[0], [("B", "Back"), ("A", "Select")])

    @staticmethod
    def throttle_text(t):
        if not isinstance(t, dict):
            return None
        now = [safe(x, 40) for x in t.get("now") or [] if isinstance(x, str)]
        before = [safe(x, 40) for x in t.get("since_boot") or [] if isinstance(x, str)]
        if now:
            return "Yes: " + ", ".join(now)
        if before:
            return "Not now. Since it started: " + ", ".join(before)
        return "No"

    # Storage running low.
    def storage_low(self):
        free = number((self.storage or {}).get("free"))
        return free is not None and free < LOW_STORAGE

    def check_storage(self):
        """A toast once when free space drops under LOW_STORAGE, and again
        only after there's been a quarter more than that."""
        free = number(self.storage.get("free"))
        if free is None:
            return
        if free < LOW_STORAGE and not self.low_storage:
            self.say(f"Storage is almost full: {lib.fmt_size(free)} free. Delete a game to make room.")
        self.low_storage = free < LOW_STORAGE or (self.low_storage and free < LOW_STORAGE * 1.25)

    # ── home's place and the room background, across restarts (launcher-state.json) ──
    def restore_place(self):
        p = read_place(self.place_path) if self.place_path else None
        if not p:
            return
        self.background = p["background"]
        self.row_key, self.row_idx = p["focus"], p["index"]
        self.places = {k: dict(v) for k, v in p["places"].items() if k != p["profile"]}
        self.place_pending = self.place_saved = p
        self.log("place_restored", focus=list(p["focus"]) if p["focus"] else None, index=p["index"],
                 background=self.background, profile=p["profile"])

    def place_arrived(self):
        """The library is in. A restored game that's gone leaves focus at
        its position."""
        p, self.place_pending = self.place_pending, None
        if p:
            if self.row_key not in [k for k, _ in self.row_items()]:
                self.row_idx = p["index"]
            self.row_index()
            self.keep_place()

    def place(self):
        """Home's place for the profile playing (and which it is, once the
        supervisor has said), the other profiles' places, the room background."""
        return {"focus": self.row_key, "index": self.row_idx,
                "background": self.background,
                "profile": self.profile if self.profile is not None else (self.place_saved or {}).get("profile"),
                "places": {k: dict(v) for k, v in self.places.items()}}

    def keep_place(self):
        """Book a save of the place, if it moved. Called on every refresh
        (home_view), once the restored place has met the library, and when
        the room background changes."""
        if self.place_path and not self.place_due and self.place() != self.place_saved:
            self.place_due = True
            self.timer(PLACE_SAVE_S, self.save_place)

    def save_place(self):
        self.place_due = False
        place = self.place()
        if place == self.place_saved:
            return
        self.place_saved = place
        try:
            write_place(self.place_path, place)
        except OSError as e:
            self.log("place_error", error=str(e))
