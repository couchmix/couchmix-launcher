"""The launcher's logic, without Qt: what's on screen, what each press does,
and what goes to the supervisor, couchmix-input and couchmix-bt.

Console is the stand-in launcher's behaviour (spike/launcher) minus the
drawing. The Qt side (backend.py) feeds it socket messages and presses and
reads its view methods (tiles(), page_view(), ...) after each one; QML only
draws those and animates between them. So everything a press can do is
testable here with fake sockets (tests/test_console.py).

Sockets are any objects with send(**msg) -> bool and an `up` attribute.
timer(seconds, fn) runs fn later; every timer callback checks it still
applies, so nothing ever needs cancelling.

Screens (while no game is in front): library, game, add, controllers,
pairing. Over them: a confirm dialog (uninstall, remove, clear save,
whether a game may use the network, before its first Play, or whether to
quit the paused game to play another) or a BlueZ prompt. While a game is
paused the Home menu is the screen, over the game, until the player
chooses Browse library: then the screens are back, with the paused game
first in the library, and the game stays paused until Resume (or Home).
look() says which of these the window shows: "content", "menu",
"launching" (a game that's slow to start: its name and a moving bar) or
"clear" (nothing, while a game starts or is in front).

A pad couchmix-bt paired by itself (it watches for pads in pairing mode
while the library is up) gets a pop-up over the screens: press A on it to
keep it. The pop-up isn't a dialog. Every other pad still drives the
screen, except that B on any pad dismisses it, and the new pad's own
presses go to it alone: its A is couchmix-bt's to hear, through
couchmix-input, and mustn't also choose whatever has focus.
"""

import functools
import json
import math
import os
import time

from . import library_ui as lib
from . import osk

GAME_FRONT = ("launching", "running")
SCREENS = ("content", "menu")  # the looks with something to choose on them
STATE_WAIT_S = 1.5  # show the library without a supervisor after this
# A launch shows the starting screen once it has taken LAUNCH_SHOW_S: most
# carts are in front sooner (0.5-0.9 s on the Pi), a Godot one takes 9 s.
# And from LAUNCH_SLOW_S, a line that some games take a while.
LAUNCH_SHOW_S = 1.0
LAUNCH_SLOW_S = 5.0
AUTO_PAIR_AFTER_S = 20.0  # first boot: no controller paired or plugged in by then
PAIR_TIMEOUT_S = 120
ADD_TIMEOUT_S = 10.0  # no reply to "add" by then: say so
TOAST_QUEUE = 4  # toasts waiting beyond this drop the oldest
TOASTS_KEPT = 100  # toasts_said keeps the latest: the launcher runs for weeks
COLS = 5  # the library grid's columns (qml/Library.qml lays out the same)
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
    "abi_unsupported": "was made for an older version of wasmcart, which this console doesn't play",
    "abi_too_new": "was made for a newer version of wasmcart than this console plays",
    "save_too_large": "wants more save space than this console allows",
    "save_invalid": "describes its save data wrongly, so it can't run safely",
    "not_installed": "isn't installed",
    "cart_changed": "changed on disk since it was installed, so it wasn't started",
    "unplayable": "can't be played on this console",
    "disk_error": "couldn't be started: the console couldn't read its storage",
    "restart_failed": "couldn't be started again",
}

# Restart game quits with a save and launches the same game again; the
# supervisor holds the state at launching in between, so the library never
# shows.
MENU = [("Resume", "resume"), ("Browse library", "library"), ("Restart game", "restart"),
        ("Quit to library", "quit"), ("Force quit", "force_quit")]
# The paused game's page, while browsing the library over it.
PAUSED_ACTIONS = [("Resume", "resume"), ("Restart game", "restart"), ("Quit game", "quit"), ("Back", "back")]

HINTS = {
    "library": [("A", "Select")],
    "library_paused": [("A", "Select"), ("B", "Home menu"), ("Home", "Resume")],
    "game": [("A", "Select"), ("B", "Back")],
    "add": [("A", "Type"), ("Y", "Shift"), ("X", "Delete"), ("LB/RB", "Move cursor"),
            ("Start", "Add"), ("B", "Cancel")],
    "controllers": [("A", "Select"), ("B", "Back")],
    "pairing": [("B", "Stop")],
    "menu": [("A", "Select"), ("B", "Resume")],
    "dialog": [("A", "Yes"), ("B", "No")],
}

# Milestone 006: Settings, the power menu and the library's place, with
# couchmix-system (system/ at the repo root) behind the first two.
HOME_HOLD_S = 2.0  # Home held this long in the library, or into the Home menu: the power menu
LOW_STORAGE = 1 << 30  # under this free: a warning in Settings, and a toast once
PLACE_SAVE_S = 0.3  # the library's place is written this long after it last moved
POWER_GIVE_UP_S = 60.0  # "Restarting..." and still here: it isn't happening
# A TV goes dark for a few seconds while it takes a new mode, and a second
# A pressed into the dark would keep a mode nobody has seen: Keep counts
# only from this long after the dialog came up (Go back always does).
KEEP_AFTER_S = 2.0
NO_SYSTEM = "The console's system service isn't running, so this isn't available right now."
SETTINGS_ROWS = [("display", "Display"), ("sound", "Sound"), ("storage", "Storage"), ("about", "About"),
                 ("reboot", "Restart"), ("poweroff", "Shut down"), ("back", "Back")]
POWER_MENU = [("Restart", "reboot"), ("Shut down", "poweroff"), ("Cancel", "cancel")]
POWER_WORDS = {"reboot": ("Restart", "Restarting..."), "poweroff": ("Shut down", "Shutting down...")}
SETTINGS_HINTS = {"rows": [("A", "Select"), ("B", "Back")],
                  "sound": [("←→", "Volume"), ("A", "Mute"), ("B", "Back")],
                  "modes": [("A", "Use"), ("B", "Back")], "power": [("A", "Select"), ("B", "Cancel")]}
RULES = {"1080p60": "Chosen automatically: 1080p at 60 Hz, the best this console does.",
         "largest": "Chosen automatically: the largest mode up to 1080p that this TV offers at 50 Hz or more.",
         "preferred": "Chosen automatically: the TV's own choice, as it offers nothing up to 1080p "
                      "at 50 Hz or more."}
SIZES = {(3840, 2160): "4K", (2560, 1440): "1440p", (1920, 1080): "1080p", (1280, 720): "720p"}


def safe(text, limit=400):
    """Text that's fine to draw: no control characters or lone surrogates
    (a manifest name can carry either), and not absurdly long."""
    text = str(text)[:limit]
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in text)


def hex_color(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def battery_text(b):
    """couchmix-bt says a percentage, couchmix-input a level ("80%", "low")."""
    if number(b) is not None:
        return f"{int(b)}%"
    return safe(b, 20) if isinstance(b, str) else ""


def pretty_cart(name):
    stem = name[:-5] if name.endswith(".wasc") else name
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
            "error": err if isinstance(err, dict) else None}


@functools.lru_cache(maxsize=1024)
def cover_view(key, name):
    """lib.cover's placeholder, with colours QML can read. Cached: every
    refresh rebuilds every tile, and the hash was most of that, on the way
    from Home to the menu too. Nothing changes the dict it returns."""
    c = lib.cover(key, name)
    return {"bg": hex_color(c["bg"]), "stripe": hex_color(c["stripe"]), "stripeW": c["stripe_w"] / 256,
            "gap": c["gap"] / 256, "slant": c["slant"], "initials": c["initials"]}


class NoSocket:
    """A service that isn't there: a Console made without couchmix-system."""
    up = False

    def send(self, **msg):
        return False


def mode_of(v):
    """A display mode from couchmix-system, checked: {id, label, short},
    or None."""
    if not isinstance(v, dict) or not string(v.get("id")):
        return None
    w, h, hz = pixels(v.get("width")), pixels(v.get("height")), number(v.get("hz"))
    short = SIZES.get((w, h)) or (f"{w}x{h}" if w and h else "")
    if hz:
        short += ", " + f"{hz:.2f}".rstrip("0").rstrip(".") + " Hz"
    return {"id": safe(v["id"], 40), "label": safe(v.get("label") or v["id"], 80), "short": safe(short, 40)}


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


def read_place(path):
    """The library's place from launcher-state.json: {"focus": [...],
    "index": n, "first_row": n}, or None."""
    try:
        with open(path) as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(p, dict):
        return None
    focus = p.get("focus")
    ok = (isinstance(focus, list) and 1 <= len(focus) <= 2 and all(isinstance(k, str) for k in focus)
          and focus[0] in ("game", "cart", "add", "controllers", "settings"))
    return {"focus": tuple(focus) if ok else None, "index": slot_of(p.get("index")) or 0,
            "first_row": slot_of(p.get("first_row")) or 0}


def write_place(path, place):
    """Atomically (a temporary file renamed over it), but not fsynced: an
    fsync on the GUI thread can wait seconds behind a download's writeback
    on the SD card. A kill or crash keeps what was written, and a restart
    from the menu syncs as the system goes down; a power cut may lose the
    last move, which is harmless."""
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        with open(tmp, "w") as f:
            json.dump({"focus": list(place["focus"]) if place["focus"] else None, "index": place["index"],
                       "first_row": place["first_row"]}, f)
        os.replace(tmp, path)
    except OSError:
        # A full disk: the last place stays, and no half-written copy is left.
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


class Console:
    def __init__(self, sup, inp, bt, log, timer, clock=time.monotonic, system=None, place_path=None):
        self.sup, self.inp, self.bt = sup, inp, bt
        self.log = log
        self.timer = timer
        self.clock = clock
        self.started = clock()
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
        self.restart_pending = False  # Restart chosen: clear until the supervisor answers
        self.browsing = False  # the screens over the paused game, not the Home menu
        self.switch = None  # ("game", id) or ("cart", name) to play once the paused game has quit
        self.menu_sel = 0
        self.menu_notice = None  # on the Home menu: a pad that dropped
        # couchmix-input.
        self.pads = []
        self.pads_seen = False  # the first list after a (re)connect isn't news
        self.window_focused = None
        # couchmix-bt.
        self.bt_pads = []
        self.pairing = False
        self.pair_lines = []
        self.prompt = None
        self.auto_pair_done = False
        # A pad couchmix-bt paired by itself, waiting for A on it:
        # {"address", "key", "name", "keep_by", "seconds"}.
        self.new_pad = None
        self.new_pad_seq = 0  # one countdown tick chain per pop-up
        # Screens.
        self.screen = "library"
        self.lib_key = None  # the focused tile, kept across re-sorts
        self.lib_idx = 0
        self.page = None  # the open game page's id
        self.page_rec = None
        self.page_sel = None  # the focused button's label
        self.page_idx = 0
        self.confirm = None  # {"cmd", "id", "name"} while asking; "network" also has the launch
        self.ctl_sel = 0
        self.kb = None  # the on-screen keyboard, on the add screen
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
        self.sys_info = None  # its answer to "info": versions and facts
        self.set_sel = 0  # the focused Settings row
        self.modes_open = False  # Settings' list of display modes
        self.mode_sel = 0
        self.trial_until = None  # a display mode on trial goes back by itself then
        self.trial_id = None
        self.trial_answered = None  # answered here: hidden until the service agrees
        self.trial_seq = 0
        self.trial_since = None  # when this trial's dialog came up
        self.power_menu = False
        self.power_sel = 0
        self.power_ask = None  # "reboot" or "poweroff" while its confirm is up
        self.powering = None  # the action under way, from the press until the console goes down
        self.power_seen = False  # couchmix-system has said it's under way
        self.power_n = 0
        self.home_held = None  # (pad key, n) while a pad's Home is down
        self.home_n = 0
        self.low_storage = False  # said, until there's room again
        # The library's place, kept in launcher-state.json across restarts.
        self.place_path = place_path
        self.first_row = 0  # the first row in view
        self.place_saved = None
        self.place_due = False
        self.place_pending = None  # restored, until the library is in
        self.restore_place()
        timer(STATE_WAIT_S, self.state_timeout)
        timer(AUTO_PAIR_AFTER_S, self.check_auto_pair)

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
            self.screen = name
            self.log("screen", screen=name, id=self.page if name == "game" else None,
                     focus=self.lib_index() if name == "library" else None)

    def look(self):
        if not self.state_known or self.state == "running":
            return "clear"
        starting = "launching" if self.starting_shown() else "clear"
        if self.state == "launching":
            return starting
        if self.state == "paused":
            if self.resume_pending:
                return "clear"  # the game is in front again before the next frame
            if self.restart_pending:
                return starting
            if self.switch:
                return "content"  # until the paused game has quit; then the launch
            return "content" if self.browsing else "menu"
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
        s = self.starting
        return (s is not None and (self.raise_held or not s.get("loaded"))
                and self.clock() - self.starting_since >= LAUNCH_SHOW_S)

    def at_screens(self):
        """The screens are up: nothing running, or the library browsed over
        the paused game."""
        return self.state == "idle" or (self.state == "paused" and self.browsing)

    def paused_key(self):
        """The paused game's library key, ("game", id) or ("cart", name)."""
        if self.state != "paused":
            return None
        if string(self.game):
            return ("game", self.game)
        return ("cart", self.cart) if string(self.cart) else None

    def state_timeout(self):
        if not self.state_known:
            self.state_known = True
            self.log("state_unknown", waited_ms=int(STATE_WAIT_S * 1000))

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
        """A positional action from a pad (couchmix-input, which says which
        pad as key) or the keyboard."""
        if self.powering:
            return  # restarting or shutting down: nothing to choose now
        if action == "home":  # from the keyboard or the power button
            self.log("home_press", source=source, state=self.state)
            if self.state in GAME_FRONT:
                self.sup.send(cmd="home")
            elif self.state == "paused" and not self.switch:
                # Not mid-switch: that quit is already on its way, and Home
                # must not race a resume against it. Otherwise resume, and
                # drop any browse dialog (menu_choose does), so it can't come
                # back stale once the game ends.
                self.menu_choose("resume", source)
            return
        # The game owns every other input while it is in front, and there's
        # nothing to choose while one starts.
        if self.state in GAME_FRONT or self.look() not in SCREENS or self.switch:
            return
        if self.prompt:
            if action in ("confirm", "back"):
                accept = action == "confirm"
                self.log("prompt_answer", id=self.prompt.get("id"), accept=accept)
                self.bt.send(cmd="answer", id=self.prompt.get("id"), accept=accept)
                self.prompt = None
            return
        if self.power_menu:
            return self.press_power_menu(action)
        if self.power_ask:
            return self.press_power_ask(action)
        if self.trial_shown():
            return self.press_trial(action)
        if self.new_pad_shown():
            if action == "back":
                return self.dismiss_new_pad(source)
            if key is not None and key == self.new_pad["key"]:
                return  # the new pad's: couchmix-bt hears its A itself
        if self.state == "paused" and not self.browsing:
            return self.press_menu(action, source)
        if self.confirm:
            return self.press_confirm(action)
        if self.screen == "settings":
            return self.press_settings(action)
        handler = {"controllers": self.press_controllers, "pairing": self.press_pairing,
                   "game": self.press_game, "add": self.press_add}.get(self.screen, self.press_library)
        handler(action)

    def on_input(self, msg):
        """A message from couchmix-input."""
        ev = msg.get("event")
        if ev == "pads":
            self.pads_changed(msg.get("pads"))
        elif ev == "press":
            action, slot = msg.get("action"), msg.get("slot")
            self.log("pad_button", action=action, slot=slot, repeat=msg.get("repeat"),
                     focused=self.window_focused)
            if action == "home":
                # couchmix-input has already paused or resumed the game.
                self.log("home_press", source=f"pad{slot}", state=self.state, sent=msg.get("sent"))
                # Only for the pause on screen: couchmix-input can see "paused"
                # a moment longer than we do, and a second Home in that moment
                # sends a resume the supervisor refuses. Taken as pending, it
                # would hide the next pause's menu.
                if msg.get("sent") == "resume" and self.state == "paused":
                    self.resume_pending = True
                    # Back to the game: a browse dialog (a switch question,
                    # or Uninstall/Remove on another game's page) is moot and
                    # must not reappear stale over the library when it ends.
                    self.confirm = None
                self.home_down(string(msg.get("key")), msg.get("via"))
            elif action:
                self.press(action, f"pad{slot}", string(msg.get("key")))
        elif ev == "release" and msg.get("action") == "home":
            self.home_up(string(msg.get("key")))

    def on_input_down(self):
        self.pads = []
        self.pads_seen = False
        self.home_held = None

    def pads_changed(self, pads):
        """Toasts for pads coming and going. The first list after a
        (re)connect isn't news."""
        before = {p.get("key"): p for p in self.pads}
        first, self.pads_seen = not self.pads_seen, True
        self.pads = [p for p in dicts(pads) if string(p.get("key"))]
        if first:
            return
        now = {p.get("key"): p for p in self.pads}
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

    # ── the Home menu ──
    def press_menu(self, action, source):
        if action == "up":
            self.menu_sel = (self.menu_sel - 1) % len(MENU)
        elif action == "down":
            self.menu_sel = (self.menu_sel + 1) % len(MENU)
        elif action == "back":
            self.menu_choose("resume", source)
        elif action == "confirm":
            self.menu_choose(MENU[self.menu_sel][1], source)

    def menu_choose(self, cmd, source):
        if cmd == "library":
            return self.browse_library(source)
        if cmd == "resume":
            self.log("resume_press", source=source)
            # A browse dialog (a switch question, or Uninstall/Remove on
            # another game's page) is moot once we go back to the game, and
            # would reappear stale over the library when it ends.
            self.confirm = None
            # Clear at once: the game is in front again before the next frame.
            self.resume_pending = True
        elif cmd == "restart":
            self.log("restart_press", source=source, game=self.game or self.cart)
            # Clear at once, while we're in front: the new game's window
            # will cover ours.
            self.restart_pending = True
            self.begin_launch({"game": self.game, "cart": self.cart, "restart": True})
        self.log("menu", cmd=cmd)
        if not self.sup.send(cmd=cmd, t=self.clock()):
            self.resume_pending = self.restart_pending = False
            self.starting = None
            self.say(NOT_ANSWERING)

    def browse_library(self, source):
        """Browse library: the screens over the paused game, the game's tile
        first and focused. B in the library goes back to the Home menu;
        Resume on its page, or Home, plays on."""
        self.log("browse_library", source=source, game=self.game or self.cart)
        self.browsing = True
        if self.screen == "add":
            self.close_add()
        self.page = self.page_rec = None
        self.confirm = None
        self.lib_key = self.paused_key()
        self.set_screen("library")

    def start_switch(self):
        """Yes to quitting the paused game for another: Quit (it saves), and
        play the other once the state is idle."""
        c, self.confirm = self.confirm, None
        self.log("switch_press", quit=self.game or self.cart, play=list(c["play"]))
        self.switch = c["play"]
        if not self.sup.send(cmd="quit", t=self.clock()):
            self.switch = None
            self.say(NOT_ANSWERING)

    def switched(self):
        """The paused game is gone: play the one chosen, as its Play would."""
        kind, key = self.switch
        self.switch = None
        if kind == "game":
            if self.game_rec(key):
                self.start_play(key)
        else:
            self.play({"cmd": "launch", "cart": key})

    def ask_switch(self, play, name):
        """Play on another game while one is paused: the supervisor runs one
        at a time, so ask to quit the paused one first."""
        self.confirm = {"cmd": "switch", "id": play[1], "name": name, "play": play,
                        "paused": self.title_of({"game": self.game, "cart": self.cart})}
        self.log("confirm_open", cmd="switch", id=play[1])

    # ── library ──
    def lib_items(self):
        """[(key, record or None)]: games, dev carts, Add a game, Controllers.
        Without a library it's the milestone 001/002 list: carts, Controllers.
        A paused game comes first."""
        items = []
        if self.has_library:
            items += [(("game", g["id"]), g) for g in self.games]
        items += [(("cart", c), None) for c in self.carts]
        paused = self.paused_key()
        if paused:
            items.sort(key=lambda item: item[0] != paused)
        if self.has_library:
            items.append((("add",), None))
        items.append((("controllers",), None))
        items.append((("settings",), None))
        return items

    def lib_index(self, items=None):
        items = self.lib_items() if items is None else items
        for i, (key, _) in enumerate(items):
            if key == self.lib_key:
                self.lib_idx = i
                return i
        # Gone (removed, or not loaded yet): stay at the same position.
        self.lib_idx = max(0, min(self.lib_idx, len(items) - 1))
        return self.lib_idx

    def press_library(self, action):
        items = self.lib_items()
        i = self.lib_index(items)
        n = len(items)
        j = i
        if action == "left":
            j = max(0, i - 1)
        elif action == "right":
            j = min(n - 1, i + 1)
        elif action == "up":
            j = i - COLS if i >= COLS else i
        elif action == "down":
            j = min(n - 1, i + COLS) if i // COLS < (n - 1) // COLS else i
        elif action == "back" and self.state == "paused":
            self.browsing = False  # back to the Home menu
            self.log("menu_again", source="library")
        elif action == "confirm":
            key = items[i][0]
            if key[0] == "game":
                self.open_game(key[1])
            elif key[0] == "cart" and key == self.paused_key():
                self.menu_choose("resume", "library")
            elif key[0] == "cart" and self.paused_key():
                self.ask_switch(key, pretty_cart(key[1]))
            elif key[0] == "cart":
                self.log("launch_press", cart=key[1])
                self.play({"cmd": "launch", "cart": key[1]})
            elif key[0] == "add":
                self.open_add()
            elif key[0] == "settings":
                self.open_settings()
            else:
                self.open_controllers()
            return
        if j != i:
            self.lib_key, self.lib_idx = items[j][0], j
            self.log("focus_moved", screen="library", **{"from": i, "to": j})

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
        if self.page:
            self.send_game_cmd("game", self.page)

    def send_game_cmd(self, cmd, gid):
        if not self.sup.send(cmd=cmd, id=gid):
            return False
        self.pending.setdefault(cmd, []).append(gid)
        return True

    def replied(self, cmd):
        q = self.pending.get(cmd)
        return q.pop(0) if q else None

    # ── game page ──
    def open_game(self, gid):
        self.page = gid
        self.page_rec = dict(self.game_rec(gid) or {"id": gid})
        self.page_sel = None
        self.page_idx = 0
        self.lib_key = ("game", gid)
        self.set_screen("game")
        self.send_game_cmd("game", gid)
        err = lib.error_of(self.page_rec, self.downloads.get(gid))
        self.log("game_open", id=gid, state=self.page_rec.get("state"),
                 error=err.get("kind") if err else None)

    def close_game(self):
        self.page = None
        self.page_rec = None
        self.confirm = None  # a question about this game has no answer now
        self.set_screen("library")

    def page_actions(self):
        if self.page and ("game", self.page) == self.paused_key():
            return PAUSED_ACTIONS
        acts = lib.actions(self.page_rec or {}, self.downloads.get(self.page))
        if self.page in self.blocked:
            # The supervisor stopped launching it after repeated failures;
            # Play anyway resets the count, so a controller can get it back.
            acts = [("Play anyway", c) if c == "play" else (label, c) for label, c in acts]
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
        acts = self.page_actions()
        i = self.page_index(acts)
        if action in ("left", "up", "right", "down"):
            j = (i + (1 if action in ("right", "down") else -1)) % len(acts)
            self.page_sel, self.page_idx = acts[j][0], j
            self.log("focus_moved", screen="game", **{"from": i, "to": j})
        elif action == "back":
            self.close_game()
        elif action == "confirm":
            self.page_sel = acts[i][0]
            self.game_action(acts[i][1])

    def game_action(self, cmd):
        gid = self.page
        if cmd == "back":
            self.close_game()
        elif cmd in ("resume", "restart", "quit") and ("game", gid) == self.paused_key():
            if cmd == "quit":
                self.page_sel = "Play"  # what's first once it's quit
            self.menu_choose(cmd, "page")
        elif cmd == "play" and self.paused_key():
            self.ask_switch(("game", gid), self.name_of(gid))
        elif cmd == "play":
            self.start_play(gid)
        elif cmd in ("allow_network", "deny_network"):
            allow = cmd == "allow_network"
            self.log("network_press", id=gid, allow=allow)
            if self.set_network(gid, allow):
                # The button pressed goes, and its opposite takes the focus.
                self.page_sel = "Deny network" if allow else "Allow network"
            else:
                self.say(NOT_ANSWERING)
        elif cmd == "download":
            self.log("download_press", id=gid, state=(self.page_rec or {}).get("state"))
            if self.send_game_cmd("download", gid):
                self.downloads.pop(gid, None)  # the last attempt's result is stale now
            else:
                self.say(NOT_ANSWERING)
        elif cmd == "cancel_download":
            self.log("cancel_press", id=gid)
            if not self.send_game_cmd("cancel_download", gid):
                self.say(NOT_ANSWERING)
        elif cmd in lib.CONFIRM:
            self.confirm = {"cmd": cmd, "id": gid, "name": self.name_of(gid)}
            self.log("confirm_open", cmd=cmd, id=gid)

    def start_play(self, gid):
        """Play, as pressed on the game's page: Play anyway resets a block,
        and a game that wants the network asks first."""
        self.log("play_press", id=gid, anyway=gid in self.blocked)
        if gid in self.blocked:
            self.blocked.discard(gid)
            self.sup.send(cmd="reset_failures", game=gid)
        launch = {"cmd": "launch", "game": gid}
        rec = self.game_rec(gid) or {}
        if lib.asks_first(rec):
            self.confirm = {"cmd": "network", "id": gid, "name": self.name_of(gid),
                            "domains": lib.domains(rec), "launch": launch}
            self.log("confirm_open", cmd="network", id=gid)
        else:
            self.play(launch)

    def press_confirm(self, action):
        c = self.confirm
        if c["cmd"] == "switch":
            if action == "confirm":
                self.start_switch()
            elif action == "back":
                self.log("confirm_cancel", cmd="switch", id=c["id"])
                self.confirm = None
            return
        if c["cmd"] == "network":
            if action in ("confirm", "back"):
                self.answer_network(action == "confirm")
            return
        if action == "confirm":
            self.log(c["cmd"] + "_press", id=c["id"])  # uninstall_press, remove_press, ...
            if not self.send_game_cmd(c["cmd"], c["id"]):
                self.say(NOT_ANSWERING)
            self.confirm = None
        elif action == "back":
            self.log("confirm_cancel", cmd=c["cmd"], id=c["id"])
            self.confirm = None

    def answer_network(self, allow):
        """Allow (A) or Not now (B), then the launch it was asked for. The
        answer goes first: the supervisor reads the record at launch, and
        answers one connection's commands in order."""
        c, self.confirm = self.confirm, None
        self.log("network_answer", id=c["id"], allow=allow)
        if not self.set_network(c["id"], allow):
            self.say(NOT_ANSWERING)
            return
        self.play(c["launch"])

    def set_network(self, gid, allow):
        if not self.sup.send(cmd="set_network", id=gid, allow=allow):
            return False
        self.pending.setdefault("set_network", []).append(gid)
        # Shown now, not after the round trip: the page's buttons change
        # under the focus. A refusal fetches the record again.
        for rec in self.games + ([self.page_rec] if self.page_rec else []):
            if rec.get("id") == gid:
                rec["network"] = "allow" if allow else "deny"
        return True

    def on_network(self, msg):
        gid = self.replied("set_network")
        if msg.get("ok"):
            return
        self.say(lib.command_error(msg, self.other_game))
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

    def launch_failed(self):
        self.launch_cmd = None
        self.launch_waiting = False
        if self.state not in GAME_FRONT:
            self.starting = None

    # ── add a game ──
    def open_add(self):
        # A URL can take a couple of hundred presses, so one press of B
        # mustn't throw it away: what was typed comes back, and Clear
        # starts over.
        self.kb = osk.Keyboard(self.add_draft) if self.add_draft else osk.Keyboard()
        self.add_restored = bool(self.add_draft)
        self.add_error = None
        self.add_pending = None
        self.add_opened = self.clock()
        self.lib_key = ("add",)
        self.set_screen("add")
        self.log("add_open", draft=bool(self.add_draft))

    def close_add(self):
        if self.kb:
            self.add_draft = self.kb.text if self.kb.text != osk.PREFILL else None
        self.kb = None
        self.set_screen("library")

    def press_add(self, action):
        kb = self.kb
        if action == "back":
            self.log("add_cancel", took_s=round(self.clock() - self.add_opened, 2),
                     kept=kb.text != osk.PREFILL)
            self.close_add()
            return
        if self.add_pending:
            return  # waiting for the supervisor's answer
        before = kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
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
        if not self.typing() or self.add_pending:
            return
        n = self.kb.type_text(text, paste=paste)
        if paste:
            self.log("paste", chars=n)
            if not n:
                self.add_error = "There's nothing to paste."
        if n:
            # Typing on a real keyboard: the field takes focus, so Enter adds.
            self.kb.focus_field()
            self.add_error = None

    def typing(self):
        """Is a real keyboard typing into Add a game's field?"""
        return self.screen == "add" and bool(self.kb) and not self.prompt and self.look() == "content"

    def caret_home_end(self, end):
        if self.typing():
            self.kb.caret_end() if end else self.kb.caret_home()

    def submit_add(self):
        kb = self.kb
        if not kb.ready():
            self.add_error = "Type the game's address first."
            return
        url = self.add_url = kb.value()
        self.log("add_submit", url=url, took_s=round(self.clock() - self.add_opened, 2),
                 inputs=kb.inputs, typed=kb.typed, pasted=kb.pasted)
        if self.sup.send(cmd="add", url=url):
            sent = self.add_pending = self.clock()
            self.timer(ADD_TIMEOUT_S, lambda: self.add_timeout(sent))
        else:
            self.add_error = NOT_ANSWERING

    def add_timeout(self, sent):
        if self.add_pending == sent:
            self.add_pending = None
            self.add_error = "The console didn't answer. Try again."

    # ── controllers and pairing ──
    def controller_items(self):
        items = [("Pair a controller", ("pair", None))]
        for pad in self.bt_pads:
            state = "connected" if pad.get("connected") else "not connected"
            items.append((f"Forget {safe(pad.get('name') or pad.get('address'), 60)} ({state})",
                          ("forget", pad.get("address"))))
        items.append(("Back", ("back", None)))
        return items

    def open_controllers(self):
        self.lib_key = ("controllers",)
        self.ctl_sel = 0
        self.set_screen("controllers")
        self.bt.send(cmd="list")

    def press_controllers(self, action):
        items = self.controller_items()
        self.ctl_sel = min(self.ctl_sel, len(items) - 1)
        if action in ("up", "down", "left", "right"):
            i = self.ctl_sel
            self.ctl_sel = (i + (1 if action in ("down", "right") else -1)) % len(items)
            self.log("focus_moved", screen="controllers", **{"from": i, "to": self.ctl_sel})
        elif action == "back":
            self.set_screen("library")
        elif action == "confirm":
            what, address = items[self.ctl_sel][1]
            if what == "pair":
                self.start_pairing("menu")
            elif what == "forget":
                self.log("forget_press", address=address)
                self.bt.send(cmd="forget", address=address)
            else:
                self.set_screen("library")

    def press_pairing(self, action):
        if action == "back":
            if self.pairing:
                self.bt.send(cmd="pair_cancel")
            self.ctl_sel = 0
            self.lib_key = ("controllers",)
            self.set_screen("controllers")
            self.bt.send(cmd="list")

    def start_pairing(self, why):
        if self.state != "idle":
            if self.at_screens():  # Controllers, over the paused game
                self.say("Quit the game first, then pair a controller.")
            return
        self.log("pair_open", why=why)
        self.confirm = None
        if self.screen == "add":
            self.close_add()
        self.page = self.page_rec = None
        self.set_screen("pairing")
        self.pair_lines = ["Put your controller in pairing mode.",
                           "Hold its pairing or sync button until the lights flash."]
        if not self.bt.up:
            self.pair_lines = ["Bluetooth isn't running."]
            self.pairing = False
            return
        self.pairing = True
        self.bt.send(cmd="pair_start", timeout=PAIR_TIMEOUT_S)

    def power_pressed(self):
        """The Pi's power button (power.py): pairing, or out of the game first."""
        self.log("power_press", state=self.state)
        if self.state in ("running", "launching", "paused"):
            self.say("Quit the game first, then press the power button to pair.")
            if self.state == "running":
                self.press("home", "power")
        else:
            self.start_pairing("power_button")

    def check_auto_pair(self):
        """First boot: nothing paired, nothing plugged in. Open pairing."""
        if self.auto_pair_done:
            return
        self.auto_pair_done = True
        if self.pads or self.bt_pads or self.state != "idle" or not self.bt.up:
            return
        self.start_pairing("no_controller")

    def on_bt_up(self):
        self.bt.send(cmd="list")

    def on_bt_down(self):
        self.pairing = False
        self.prompt = None
        self.new_pad = None  # couchmix-bt sends it again if it's still waiting
        if self.screen == "pairing":
            self.pair_lines = ["Bluetooth stopped. Press B to go back."]

    # ── a pad couchmix-bt paired by itself ──
    def new_pad_shown(self):
        """Not under a dialog: B there is the dialog's No."""
        p = self.new_pad
        return (bool(p) and self.state == "idle" and self.look() == "content" and not self.prompt
                and not self.confirm and self.clock() < p["keep_by"])

    def on_new_pad(self, msg):
        address = string(msg.get("address"))
        if not address:
            return
        seconds = number(msg.get("seconds"))
        seconds = seconds if seconds and seconds > 0 else 30.0
        keep_by = number(msg.get("keep_by"))
        left = None if keep_by is None else keep_by - self.clock()
        if left is None or not -2 < left <= seconds + 2:
            keep_by = self.clock() + seconds  # not our clock: count from now
        self.new_pad = {"address": address, "key": address.lower(),
                        "name": safe(msg.get("name") or address, 60), "keep_by": keep_by, "seconds": seconds}
        self.log("new_pad_shown", address=address, left=round(keep_by - self.clock(), 1))
        self.new_pad_seq += 1
        self.new_pad_tick(self.new_pad_seq)

    def new_pad_tick(self, seq):
        """Once a second while the pop-up counts down, so the view (and the
        time it shows) is worked out again."""
        p = self.new_pad
        if seq == self.new_pad_seq and p and self.clock() < p["keep_by"]:
            self.timer(min(1.0, p["keep_by"] - self.clock()), lambda: self.new_pad_tick(seq))

    def new_pad_done(self, msg):
        address = string(msg.get("address"))
        if self.new_pad and self.new_pad["address"] == address:
            self.new_pad = None

    def dismiss_new_pad(self, source):
        p, self.new_pad = self.new_pad, None
        self.log("new_pad_dismissed", address=p["address"], source=source)
        if not self.bt.send(cmd="auto_pair_drop", address=p["address"]):
            self.say(NOT_ANSWERING)

    def on_bt(self, msg):
        ev = msg.get("event")
        name = safe(msg.get("name") or msg.get("address") or "the controller", 60)
        if msg.get("reply_to") == "list" and msg.get("ok"):
            self.bt_pads = [p for p in dicts(msg.get("pads")) if string(p.get("address"))]
            self.ctl_sel = min(self.ctl_sel, len(self.controller_items()) - 1)
        elif msg.get("reply_to") == "pair_start" and not msg.get("ok"):
            self.pair_lines = [f"Can't pair right now: {safe(msg.get('error'), 120)}"]
            self.pairing = False
        elif ev == "found" and msg.get("verdict") == "candidate":
            self.pair_lines = [f"Found {name}."]
        elif ev == "pairing":
            self.pair_lines = [f"Pairing {name}..."]
        elif ev == "paired":
            self.pair_lines = [f"Paired {name}. Press any button on it."]
        elif ev == "failed":
            self.pair_lines = [f"Pairing didn't work ({safe(msg.get('reason'), 60)}).",
                               "Press B to go back, or put the controller in pairing mode again."]
        elif ev == "session_done":
            self.pairing = False
            self.log("pair_done", result=msg.get("result"), address=msg.get("address"))
            if msg.get("result") == "timeout":
                self.pair_lines = ["No controller in pairing mode turned up.", "Press B to go back."]
            self.bt.send(cmd="list")
        elif ev in ("forgotten", "connected", "disconnected"):
            self.bt.send(cmd="list")
        elif ev == "prompt":
            self.prompt = msg
            self.log("prompt", id=msg.get("id"), request=msg.get("request"), address=msg.get("address"))
        elif ev == "prompt_closed":
            if self.prompt and self.prompt.get("id") == msg.get("id"):
                self.prompt = None
        elif ev == "auto_paired":
            self.on_new_pad(msg)
            self.bt.send(cmd="list")
        elif ev == "auto_pair_kept":
            self.new_pad_done(msg)
            self.log("new_pad_kept", address=msg.get("address"), why=msg.get("why"))
            self.say(f"{name} is ready.")
            self.bt.send(cmd="list")
        elif ev == "auto_pair_dropped":
            self.new_pad_done(msg)
            self.log("new_pad_dropped", address=msg.get("address"), reason=msg.get("reason"))
            self.say(f"{name} wasn't kept.", quiet=True)
            self.bt.send(cmd="list")

    # ── the supervisor ──
    def on_sup_up(self):
        self.has_library = None  # it may be a different supervisor now
        self.storage = None
        self.sup.send(cmd="list")
        self.sup.send(cmd="status")
        self.refresh_library()

    def on_sup_down(self):
        self.switch = None
        self.raise_held = False  # a supervisor that comes back holds nothing
        if self.add_pending:
            self.add_error = "Lost touch with the console. Try again in a moment."
        self.add_pending = None
        # Replies to what was asked won't come now, and a download that was
        # running may have ended without an event: drop both, or a stale
        # "downloading" would outrank the record forever.
        self.pending.clear()
        self.downloads.clear()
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
            self.resume_pending = self.restart_pending = False
        if state != "paused":
            self.browsing = False
        if state in GAME_FRONT:
            self.switch = None  # a game started meanwhile, from somewhere else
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
        if state != "paused":
            self.menu_notice = None
        if state in GAME_FRONT:
            self.power_menu, self.power_ask = False, None  # the game took the screen back
        if state != "idle":
            self.launch_cmd = None
            self.launch_waiting = False
        elif event:
            self.launch_waiting = False  # it started and ended, or never started
        if state == "paused" and old != "paused":
            self.menu_sel = 0
        if event:
            self.log("state", state=state)
        if state == "idle" and self.switch:
            self.switched()

    def on_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "state":
            self.set_state(msg, True)
        elif ev == "pad_lost":
            # The supervisor pauses the game, so this goes on the Home menu,
            # for as long as it's up: a toast would expire before the pad is
            # back, or outlive the pause.
            slot = msg.get("slot")
            who = f"Player {slot + 1}'s controller" if slot_of(slot) is not None else "A controller"
            self.menu_notice = f"{who} disconnected. Reconnect it, then Resume."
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
            self.say(f"{self.title_of(msg)}'s save data didn't match the game, so it was "
                     "set aside and the game started fresh.")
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
        elif rt in ("download", "cancel_download", "uninstall", "remove", "clear_save"):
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
        elif rt == "quit" and not msg.get("ok") and self.switch and self.state == "idle":
            self.switched()  # it had already gone
        elif rt == "restart" and not msg.get("ok"):
            # The game ended meanwhile, or a supervisor from before restart.
            self.restart_pending = False
            self.starting = None
            self.log("command_refused", cmd=rt, error=msg.get("error"))
            self.say("The game couldn't be restarted.")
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

    def on_ended(self, msg):
        reason = string(msg.get("reason"))
        if reason == "repeated_failures" and string(msg.get("game")):
            self.blocked.add(msg["game"])
            self.say(f"{self.title_of(msg)} keeps failing, so it wasn't started. "
                     "Choose Play anyway to try again.")
        elif reason not in ("quit", "exited"):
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
                # game page and the keyboard have nothing behind them now.
                if self.screen == "game":
                    self.close_game()
                elif self.screen == "add":
                    self.close_add()
            return
        first = not self.has_library
        self.has_library = True
        if first:
            self.refresh_details()
        games = msg.get("games")
        if games is None:
            games = msg.get("library")
        self.games = lib.sort_games([g for g in dicts(games) if string(g.get("id"))])
        for g in self.games:
            self.sync_download(g)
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
        for i, g in enumerate(self.games):
            if g.get("id") == gid:
                self.games[i] = {**g, **{k: rec[k] for k in ("state", "name", "has_save", "size",
                                                             "network", "domains") if k in rec}}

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
        """A reply to a command from the game page."""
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
            self.say(f"Removed {name}.{kept}")
        elif cmd == "uninstall":
            self.say(f"Uninstalled {name}.{kept}")
        elif cmd == "clear_save":
            rec = self.game_rec(gid)
            if rec:
                rec.update(has_save=False, save={"state": "cleared"})
            self.say("Save data cleared.")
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
        if st in ("installed", "failed", "cancelled", "interrupted"):
            self.refresh_library()
            if not (self.screen == "game" and self.page == gid):
                name = self.name_of(gid)
                if st == "installed":
                    self.say(f"{name} is ready to play.")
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
    def tiles(self):
        out = []
        paused = self.paused_key()
        for key, rec in self.lib_items():
            t = {"key": ":".join(key), "kind": key[0], "name": "", "status": "", "tone": "dim",
                 "progress": -2.0, "cover": {}}
            if key[0] == "game":
                dl = self.downloads.get(key[1])
                status, tone = lib.row_status(rec, dl)
                t.update(name=safe(lib.display_name(rec), 120), tone=tone,
                         status="" if status == "Installed" else status,
                         cover=cover_view(key[1], lib.display_name(rec)))
                if lib.state_of(rec, dl) == "downloading":
                    frac, _ = lib.progress(dl)
                    t["progress"] = -1.0 if frac is None else frac
            elif key[0] == "cart":
                t.update(name=safe(pretty_cart(key[1]), 120), status="Dev cart",
                         cover=cover_view(key[1], pretty_cart(key[1])))
            elif key[0] == "add":
                t.update(name="Add a game", status="")
            elif key[0] == "settings":
                low = self.storage_low()
                t.update(name="Settings", status="Low on storage" if low else "", tone="bad" if low else "dim")
            else:
                n = len(self.numbered())
                t.update(name="Controllers", status=f"{n} connected" if n else "Pair a controller",
                         tone="ok" if n else "dim")
            if key == paused:
                t.update(status="Paused", tone="accent", progress=-2.0)
            out.append(t)
        return out

    def header_view(self):
        if not self.sup.up:
            status = "Waiting for the console..."
        else:
            status = "Connected"
            free = lib.fmt_size((self.storage or {}).get("free"))
            if free:
                status = f"{free} free"
        return {"status": status, "connected": bool(self.sup.up),
                "empty": bool(self.has_library and not self.games)}

    def players_view(self):
        """couchmix-input's pads, by player number."""
        out = []
        for p in self.numbered():
            out.append({"slot": p["slot"] + 1, "name": safe(p.get("name") or "Controller", 60),
                        "battery": battery_text(p.get("battery")), "silent": bool(p.get("silent"))})
        return out

    def page_status_view(self):
        """The game page's state line and progress, apart from the rest of
        the page: they change with every download event, the rest seldom."""
        if self.screen != "game" or not self.page:
            return {}
        if ("game", self.page) == self.paused_key():
            return {"tone": "accent", "status": "Paused. Resume plays on from where you left it.",
                    "detail": "", "progress": -2.0}
        tone, sentence, detail, frac = lib.status(self.page_rec or {"id": self.page}, self.downloads.get(self.page))
        return {"tone": tone, "status": safe(sentence, 300), "detail": safe(detail or "", 300),
                "progress": -2.0 if frac is None else float(frac)}

    def page_view(self):
        if self.screen != "game" or not self.page:
            return {}
        rec = self.page_rec or {"id": self.page}
        dl = self.downloads.get(self.page)
        name = lib.display_name(rec)
        size = lib.size_text(rec, dl)
        facts = [("Creator", lib.NOT_PROVIDED)]
        if lib.known(rec):
            facts += [("Version", lib.version_text(rec)), ("Size", size),
                      ("Players", lib.players_text(rec)), ("Network", lib.network_text(rec))]
            if lib.wants_network(rec):
                facts.append(("Network use", lib.network_use_text(rec)))
        else:
            if size != lib.NOT_KNOWN:
                facts.append(("Size", size))
            facts.append(("Details", "Version, players and network show once it's downloaded."))
        facts += [("Save data", lib.save_text(rec)), ("Description", lib.NOT_PROVIDED),
                  ("Address", rec.get("url") or rec.get("normalized_url") or "")]
        acts = self.page_actions()
        return {
            "id": self.page, "name": safe(name, 200), "cover": cover_view(self.page, name),
            "facts": [{"label": k, "value": safe(v, 300),
                       "dim": v in (lib.NOT_PROVIDED, lib.NOT_KNOWN) or k == "Details"} for k, v in facts],
            "notes": [safe(n, 300) for n in lib.notes(rec)],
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
        return {"text": kb.text, "cursor": kb.cursor, "shift": kb.shift,
                "row": -1 if k is None else kb.row, "col": 0 if k is None else k.col,
                "span": osk.COLS if k is None else k.span, "note": note, "tone": tone}

    def controllers_view(self):
        items = self.controller_items()
        self.ctl_sel = min(self.ctl_sel, len(items) - 1)
        rows = []
        for label, (what, address) in items:
            pad = next((p for p in self.bt_pads if p.get("address") == address), None) if address else None
            detail = ""
            if pad:
                # Whether it's connected, and its battery, at the row's right
                # end: at the end of the label a long name would cut them off.
                label = f"Forget {safe(pad.get('name') or address, 60)}"
                battery = battery_text(pad.get("battery"))
                detail = "Connected" if pad.get("connected") else "Not connected"
                detail += f"  ·  {battery}" if battery else ""
            rows.append({"label": label, "kind": what, "detail": detail})
        return {"items": rows, "focus": self.ctl_sel, "bt": bool(self.bt.up)}

    def pairing_view(self):
        return {"lines": list(self.pair_lines), "active": self.pairing}

    def dialog_view(self):
        if self.prompt:
            who = safe(self.prompt.get("name") or self.prompt.get("address") or "A controller", 60)
            title = f"Pair {who}?" if self.prompt.get("request") == "confirmation" else f"Let {who} connect?"
            return {"kind": "prompt", "title": title, "body": "", "yes": "Yes", "no": "No"}
        if self.power_ask or self.trial_shown():
            return self.system_dialog()
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "switch":
            c = self.confirm
            return {"kind": "confirm", "title": safe(f"Quit {c['paused']} and play {c['name']}?", 300),
                    "body": safe(f"{c['paused']} is saved and closed first. One game runs at a time.", 400),
                    "yes": "Quit and play", "no": "Cancel"}
        if self.confirm and self.at_screens() and self.confirm["cmd"] == "network":
            title, body = lib.NET_ASK
            return {"kind": "network", "title": safe(title.format(name=self.confirm["name"]), 300),
                    "body": safe(body.format(domains=lib.some_domains(self.confirm["domains"])), 600),
                    "yes": "Allow", "no": "Not now"}
        if self.confirm and self.at_screens():
            title, body, yes = lib.CONFIRM[self.confirm["cmd"]]
            return {"kind": "confirm", "title": safe(title.format(name=self.confirm["name"]), 300),
                    "body": body, "yes": yes, "no": "Cancel"}
        return {}

    def new_pad_view(self):
        """The pop-up for a pad couchmix-bt paired by itself. left is whole
        seconds, so the view changes once a second, not on every refresh."""
        if not self.new_pad_shown():
            return {}
        p = self.new_pad
        left = max(1, math.ceil(p["keep_by"] - self.clock()))
        return {"title": f"New controller: {p['name']}.", "body": "Press A on it to keep it.",
                "left": left, "fraction": min(1.0, left / p["seconds"]), "no": "Not mine"}

    def launch_view(self):
        """The starting screen, for a game that's slow to start: on the Pi
        a Godot cart took 9 s to its first frame, which was a blank screen."""
        if self.look() != "launching" or not self.starting:
            return {}
        gid, cart = string(self.starting.get("game")), string(self.starting.get("cart"))
        # A library game's name is in its record, which a launcher that has
        # just started may not have yet.
        name = self.name_of(gid) if gid and self.game_rec(gid) else pretty_cart(cart) if cart and not gid else None
        verb = "Restarting" if self.starting.get("restart") else "Starting"
        slow = self.clock() - self.starting_since >= LAUNCH_SLOW_S
        return {"title": safe(f"{verb} {name}..." if name else f"{verb} a game...", 200),
                "cover": cover_view(gid or cart, name) if name else {},
                "note": "Some games take a while to start." if slow else ""}

    def menu_view(self):
        return {"name": safe(self.title_of({"game": self.game, "cart": self.cart}), 120),
                "items": [m[0] for m in MENU], "focus": self.menu_sel, "notice": self.menu_notice or ""}

    def hints(self):
        if not self.prompt and (more := self.system_hints()) is not None:
            return more
        if self.prompt or (self.confirm and self.at_screens()):
            return HINTS["dialog"]
        if self.state == "paused" and not self.browsing:
            return HINTS["menu"]
        if self.screen == "library" and self.state == "paused":
            return HINTS["library_paused"]
        if self.screen == "pairing" and not self.pairing:
            return [("B", "Back")]
        return HINTS.get(self.screen, [])

    # ── couchmix-system: Settings and the power menu (milestone 006) ──
    def on_system_up(self):
        self.system.send(cmd="info")

    def on_system_down(self):
        self.sys = {}
        self.trial_until = self.trial_id = None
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
            self.trial_changed()
            self.power_changed()
        elif rt == "info" and msg.get("ok"):
            self.sys_info = msg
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
        return {"outputs": outs, "trial": trial, "error": string(d.get("error"))}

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

    def press_trial(self, action):
        if action in ("confirm", "back"):
            keep = action == "confirm"
            if keep and self.clock() < self.trial_since + KEEP_AFTER_S:
                self.log("mode_keep_too_soon", mode=self.trial_id)
                return
            self.log("mode_answer", mode=self.trial_id, keep=keep)
            self.trial_answered, self.trial_id, self.trial_until = self.trial_id, None, None
            self.trial_seq += 1
            self.send_system("keep_mode" if keep else "revert_mode")

    # The power menu, its confirm, and the screen while it happens.
    def home_down(self, key, via):
        """A pad's Home went down. Held for HOME_HOLD_S, it opens the power
        menu: in the library, or over the game this press paused. Start
        held into Home ("hold") is released at once, so it never is."""
        if key is None or via == "hold":
            return
        self.home_n += 1
        n = self.home_n
        self.home_held = (key, n)
        self.timer(HOME_HOLD_S, lambda: self.home_hold_due(n))

    def home_up(self, key):
        if self.home_held and self.home_held[0] == key:
            self.home_held = None

    def home_hold_due(self, n):
        if not self.home_held or self.home_held[1] != n:
            return
        key, _ = self.home_held
        self.home_held = None
        if key not in {p.get("key") for p in self.pads}:
            return  # the pad dropped while held: no release was coming
        self.open_power_menu("home_held")

    def open_power_menu(self, why):
        if self.powering or self.prompt or self.state not in ("idle", "paused") or self.look() not in SCREENS:
            return
        self.power_menu, self.power_sel = True, 0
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
        self.power_ask = action
        self.log("power_ask", action=action, state=self.state)

    def press_power_ask(self, action):
        if action == "confirm":
            what, self.power_ask = self.power_ask, None
            self.log("power_press", action=what, state=self.state, game=self.game or self.cart)
            if self.send_system("power", action=what):
                self.start_powering(what)
        elif action == "back":
            self.log("power_cancel", action=self.power_ask)
            self.power_ask = None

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
                "body": f"{mode['label']}. If you don't answer, it goes back in {left} s.",
                "yes": "Keep", "no": "Go back"}

    def system_hints(self):
        """The hints for what's here, or None to leave it to hints()."""
        if self.power_ask or self.trial_shown():
            return HINTS["dialog"]
        if self.power_menu or self.powering:
            return []  # the power menu shows its own
        if self.screen == "settings" and self.at_screens():
            if self.modes_open:
                return SETTINGS_HINTS["modes"]
            return SETTINGS_HINTS["sound" if self.setting() == "sound" else "rows"]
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
                    "hints": [list(h) for h in SETTINGS_HINTS["power"]]}
        return {}

    # Settings: Display, Sound, Storage, About, Restart, Shut down.
    def open_settings(self):
        self.lib_key = ("settings",)
        self.set_sel = 0
        self.modes_open = False
        self.set_screen("settings")
        self.system.send(cmd="info")
        if self.has_library:
            self.sup.send(cmd="storage")

    def setting(self):
        return SETTINGS_ROWS[self.set_sel][0]

    def send_system(self, cmd, **kw):
        self.log("system_cmd", cmd=cmd, **kw)
        if not self.system.send(cmd=cmd, **kw):
            self.say(NO_SYSTEM)
            return False
        return True

    def press_settings(self, action):
        if self.modes_open:
            return self.press_modes(action)
        what = self.setting()
        if action in ("up", "down"):
            i = self.set_sel
            self.set_sel = (i + (1 if action == "down" else -1)) % len(SETTINGS_ROWS)
            self.log("focus_moved", screen="settings", **{"from": i, "to": self.set_sel})
            if self.setting() == "about":
                self.system.send(cmd="info")  # uptime and temperature, as they are now
        elif action in ("left", "right") and what == "sound":
            self.send_system("volume", step=1 if action == "right" else -1)
        elif action == "back" or action == "confirm" and what == "back":
            self.set_screen("library")
        elif action == "confirm":
            if what == "display":
                self.open_modes()
            elif what == "sound":
                self.send_system("mute")
            elif what in POWER_WORDS:
                self.ask_power(what)

    def mode_items(self):
        """[(mode id or "auto", label, detail)] for the display's list."""
        o = self.output()
        if not o:
            return []
        cur = (o["mode"] or {}).get("id")
        pref = (o["preferred"] or {}).get("id")
        auto = f"Automatic: {o['auto']['short']}" if o["auto"] else "Automatic"
        items = [("auto", auto, "" if o["override"] else "On")]
        for m in o["modes"]:
            detail = "In use" if m["id"] == cur else "TV's choice" if m["id"] == pref else ""
            items.append((m["id"], m["label"], detail))
        return items

    def open_modes(self):
        o = self.output()
        if not o or not o["modes"]:
            self.say(NO_SYSTEM if not self.system.up else "This display has no modes to choose from.")
            return
        ids = [i[0] for i in self.mode_items()]
        mine = (o["override"] or {}).get("id")
        self.mode_sel = ids.index(mine) if mine in ids else 0
        self.modes_open = True
        self.log("modes_open", output=o["name"], modes=len(o["modes"]))

    def press_modes(self, action):
        items = self.mode_items()
        if not items:
            self.modes_open = False
            return
        i = self.mode_sel = min(self.mode_sel, len(items) - 1)
        if action in ("up", "down"):
            self.mode_sel = (i + (1 if action == "down" else -1)) % len(items)
            self.log("focus_moved", screen="modes", **{"from": i, "to": self.mode_sel})
        elif action == "back":
            self.modes_open = False
        elif action == "confirm":
            self.modes_open = False
            self.send_system("set_mode", mode=items[i][0], output=self.output()["name"])

    def settings_view(self):
        if self.screen != "settings":
            return {}
        up = bool(self.system.up)
        if self.modes_open:
            items = self.mode_items()
            self.mode_sel = min(self.mode_sel, max(0, len(items) - 1))
            return {"title": "Display mode", "items": [{"label": label, "detail": d} for _, label, d in items],
                    "focus": self.mode_sel, "panel": self.mode_panel(items[self.mode_sel] if items else None),
                    "system": up}
        return {"title": "Settings", "items": [{"label": label, "detail": self.setting_detail(what)}
                                               for what, label in SETTINGS_ROWS],
                "focus": self.set_sel, "panel": self.setting_panel(self.setting()), "system": up}

    def setting_detail(self, what):
        if what == "display":
            o = self.output()
            return o["mode"]["short"] if o and o["mode"] else ""
        if what == "sound":
            s = self.sys.get("sound")
            if not s or s["volume"] is None:
                return ""
            return "Muted" if s["muted"] else f"{s['volume']}%"
        if what == "storage":
            free = lib.fmt_size((self.storage or {}).get("free"))
            return f"{free} free" if free else ""
        return ""

    @staticmethod
    def panel(title, lines=(), note="", tone="dim", bar=-2.0, bar_tone="accent"):
        """What the right of Settings shows: a title, label and value lines
        ("Not known" for a value that's missing), a bar from 0 to 1 (-2:
        none) and a note."""
        rows = [{"label": k, "value": safe(v, 200) if v else "Not known", "dim": not v} for k, v in lines]
        return {"title": title, "note": safe(note, 400), "tone": tone, "bar": bar, "barTone": bar_tone, "lines": rows}

    def setting_panel(self, what):
        if what == "storage":
            return self.storage_panel()
        if what == "back":
            return {}
        if not self.system.up:
            return self.panel(dict(SETTINGS_ROWS)[what], note=NO_SYSTEM, tone="bad")
        if what == "display":
            o = self.output()
            if not o:
                err = (self.sys.get("display") or {}).get("error")
                return self.panel("Display", note=f"No display information: {err}" if err else
                                  "No display information yet.")
            if o["override"]:
                how = "Chosen by you." + (f" Automatic would be {o['auto']['label']}." if o["auto"] else "")
            else:
                how = RULES.get(o["rule"], "The console leaves this display's mode as it is.")
            return self.panel("Display", [("TV", o["display"]), ("Mode", (o["mode"] or {}).get("label")),
                                          ("TV's choice", (o["preferred"] or {}).get("label"))],
                              how + " Press A to choose another mode.")
        if what == "sound":
            s = self.sys.get("sound") or {}
            vol = s.get("volume")
            level = None if vol is None else f"{vol}%" + (", muted" if s.get("muted") else "")
            return self.panel("Sound", [("Volume", level), ("Output", s.get("output") or s.get("error"))],
                              "Left and right change the volume. A mutes and unmutes.",
                              bar=(vol or 0) / 100, bar_tone="dim" if s.get("muted") else "accent")
        if what == "about":
            i = self.sys_info or {}
            v = i.get("versions") if isinstance(i.get("versions"), dict) else {}
            temp = number(i.get("temperature_c"))
            return self.panel("About", [
                ("Runner", v.get("runner")), ("Launcher", v.get("launcher")), ("System", v.get("system")),
                ("Spike", v.get("spike")), ("OS", v.get("os")), ("Kernel", v.get("kernel")),
                ("labwc", v.get("labwc")),
                ("Uptime", fmt_uptime(i.get("uptime_s"))),
                ("Temperature", None if temp is None else f"{temp:.0f} °C"),
                ("Throttled", self.throttle_text(i.get("throttled")))])
        if what == "reboot":
            return self.panel("Restart", note="Restarts the console. It comes back on by itself.")
        return self.panel("Shut down", note="Turns the console off. To turn it on again, press its power button.")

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

    def storage_panel(self):
        st = self.storage or {}
        free, total = number(st.get("free")), number(st.get("total"))
        if free is None:
            return self.panel("Storage", note="The console hasn't said yet." if self.sup.up else
                              "Waiting for the console...")
        low = self.storage_low()
        reserve = lib.fmt_size(st.get("reserve"))
        return self.panel("Storage", [
            ("Free", lib.fmt_size(free)), ("Games", lib.fmt_size(st.get("carts_bytes"))),
            ("Saves", lib.fmt_size(st.get("saves_bytes"))),
            ("Kept free", f"{reserve}, for saves and logs" if reserve else None), ("Total", lib.fmt_size(total))],
            "Storage is almost full. Uninstall a game to make room." if low else "", "bad" if low else "dim",
            bar=1 - free / total if total else -2.0, bar_tone="bad" if low else "busy")

    def mode_panel(self, item):
        if not item:
            return {}
        mid, label, _ = item
        if mid == "auto":
            rule = RULES.get(self.output()["rule"], "The console leaves this display's mode as it is.")
            return self.panel("Automatic", note=rule + " It picks again for another TV.")
        return self.panel(label, note="You'll be asked to keep it. If the TV shows nothing, wait: it goes back "
                                      "by itself in 15 seconds.")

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
            self.say(f"Storage is almost full: {lib.fmt_size(free)} free. Uninstall a game to make room.")
        self.low_storage = free < LOW_STORAGE or (self.low_storage and free < LOW_STORAGE * 1.25)

    # ── the library's place, across restarts (launcher-state.json) ──
    def restore_place(self):
        p = read_place(self.place_path) if self.place_path else None
        if not p:
            return
        self.lib_key, self.lib_idx, self.first_row = p["focus"], p["index"], p["first_row"]
        self.place_pending = self.place_saved = p
        self.log("place_restored", focus=list(p["focus"]) if p["focus"] else None, index=p["index"],
                 first_row=p["first_row"])

    def place_arrived(self):
        """The library is in. A restored game that's gone leaves focus at
        its position."""
        p, self.place_pending = self.place_pending, None
        if p and self.lib_key not in [k for k, _ in self.lib_items()]:
            self.lib_idx = p["index"]

    def lib_first_row(self):
        """The library's first row in view (Library.qml scrolls to it). It
        moves only to keep the focused tile in view, and comes back where
        it was after a restart. Worked out on every refresh, which is also
        when a moved place is booked to be saved."""
        if self.place_pending is not None and not self.sup.up:
            # The restored row waits for the library, which can't come while
            # the supervisor is away: meanwhile, what there is stays in view.
            return max(0, self.lib_index() // COLS - 1)
        if self.place_pending is None:
            r = self.lib_index() // COLS
            if r < self.first_row:
                self.first_row = r
            elif r > self.first_row + 1:
                self.first_row = r - 1
            self.keep_place()
        return self.first_row

    def place(self):
        return {"focus": self.lib_key, "index": self.lib_idx, "first_row": self.first_row}

    def keep_place(self):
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
