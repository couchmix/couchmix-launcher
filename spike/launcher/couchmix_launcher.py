#!/usr/bin/env python3
"""Stand-in launcher for Couchmix milestones 001 to 003.

A fullscreen pygame window with the library and a Home menu. Pads come
from couchmix-input (spike/input/couchmix_input.py) on its own socket, as
presses (confirm and back follow a Nintendo pad's labels there); it numbers
players, lights LEDs, watches for silent pads and sends Home to the
supervisor, so the launcher only draws and reacts. The keyboard is read
here, since it follows window focus. Everything else goes through the
supervisor socket.

Controls: d-pad, left stick or arrows to move, A or Enter to choose, B or
Escape to go back, Home or F1 to open the Home menu. A pad without a Home
button opens it by holding Start for 2 s. On the keyboard screen, Y
toggles shift, X (Backspace) deletes, LB/RB (Page Up/Down) move the caret,
and Start submits.

Library (milestone 003): every added game, recently played first, then Add
a game and Controllers. A game opens its page: what the manifest says, the
save data, and Play, Download, Retry, Cancel, Uninstall, Remove and Clear
save. Add a game is an on-screen keyboard (osk.py) that a real keyboard can
type into and paste into. The launcher stays a thin client: the supervisor's
library commands do the work, and download events drive the progress bars.
Against a supervisor without the "library" command it falls back to the
milestone 001/002 list of dev carts.

Player slots are couchmix-input's: it numbers pads in connection order and
hands the table to the supervisor. The launcher shows them.

Controllers: the pairing screen and forgetting, through the Bluetooth
manager (spike/bt/couchmix_bt.py) on its own socket. Pads pair on the
pairing screen and nowhere else (milestone 012, as on a Switch): while it's
up the manager pairs every pad put in pairing mode, in one session, and
each shows with its player number. It stays until B or Done. It opens by
itself when no controller has been connected for NO_PAD_GRACE_S: at start,
when the last pad sleeps or is forgotten, and over a game whose last pad
dropped (the supervisor paused it; closing the screen shows the Home menu).

The Pi's power button opens the power menu (Restart, Shut down, Cancel),
through couchmix-system (system/); over a game it pauses the game first.
The launcher holds logind's power-key inhibitor, so while it runs the
button doesn't shut down by itself.
"""

import argparse
import ctypes
import glob
import json
import os
import queue
import socket
import subprocess
import threading
import time

# Set before SDL initializes.
os.environ.setdefault("SDL_VIDEO_WAYLAND_WMCLASS", "couchmix-launcher")
os.environ.setdefault("SDL_VIDEO_X11_WMCLASS", "couchmix-launcher")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import pygame  # noqa: E402

import library_ui as lib  # noqa: E402
import osk  # noqa: E402

BG = (18, 20, 28)
FG = (235, 235, 240)
DIM = (130, 135, 150)
ACCENT = (255, 196, 64)
WARN = (255, 110, 90)
PANEL = (36, 40, 54)
PANEL_HI = (52, 58, 80)
OK = (120, 210, 140)
BUSY = (110, 175, 255)
PRIMARY = (54, 104, 74)  # the keyboard's Add game key
TONES = {"ok": OK, "busy": BUSY, "bad": WARN, "dim": DIM}

NO_PAD_GRACE_S = 3.0  # no controller this long opens the pairing screen
PAIR_RSSI_MIN = -85  # the pairing screen's cutoff
PAIR_RETRY_S = 5.0  # a session refused or ended is asked for again this often
POWER_PAUSE_S = 3.0  # the power button over a game: the pause it asks for has this long to come
# The Pi's power button reaches the launcher twice: from its evdev node
# (PowerButton) and, a few ms later, from labwc through SDL as K_POWER
# (libinput takes the button for a keyboard). A press by the other way this
# soon after, with no other press between, is the same press (milestone 013).
POWER_ECHO_S = 0.5
PAIR_LINE = "Hold the pairing button on a controller. Paired controllers appear here."
NO_PAD_LINE = "Press a button on a paired controller, or hold the pairing button on a new one."
POWER_MENU = [("Restart", "reboot"), ("Shut down", "poweroff"), ("Cancel", "cancel")]
POWER_WORDS = {"reboot": ("Restart", "Restarting..."), "poweroff": ("Shut down", "Shutting down...")}
# The hints name buttons as an Xbox pad does, or as the pad pressed last
# does (couchmix-input says each pad's layout).
GLYPHS = {"playstation": {"A": "×", "B": "○", "X": "□", "Y": "△", "LB/RB": "L1/R1", "Start": "Options"},
          "nintendo": {"LB/RB": "L/R", "Start": "+"}}
ADD_TIMEOUT_S = 10.0  # no reply to "add" by then: say so
NOT_ANSWERING = "The console isn't answering. Try again in a moment."
TOAST_S = 5.0
POWER_BUTTONS = ("pwr_button", "Couchmix Test Power Button")  # the Pi 5's, and the bench's
REPEATS = ("up", "down", "left", "right", "x", "lb", "rb", "delete")  # held keys repeat
FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/truetype/freefont")


def _sdl():
    """The SDL pygame already loaded, for the clipboard, which pygame
    doesn't wrap. On the Mac it's the dylib bundled with pygame."""
    names = ["libSDL2-2.0.so.0", "libSDL2.so"]
    names += glob.glob(os.path.join(os.path.dirname(pygame.__file__), ".dylibs", "libSDL2*.dylib"))
    for name in names:
        try:
            lib_ = ctypes.CDLL(name)
            lib_.SDL_GetClipboardText.restype = ctypes.c_void_p
            lib_.SDL_free.argtypes = [ctypes.c_void_p]
            return lib_
        except (OSError, AttributeError):
            pass
    return None


SDL = _sdl()


def clipboard_text():
    """What's on the clipboard, or "". SDL hands back a copy we must free."""
    if SDL:
        try:
            p = SDL.SDL_GetClipboardText()
            if p:
                try:
                    return ctypes.string_at(p).decode("utf-8", "replace")
                finally:
                    SDL.SDL_free(p)
        except (OSError, AttributeError):
            pass
    try:
        import pygame.scrap
        if not pygame.scrap.get_init():
            pygame.scrap.init()
        return pygame.scrap.get_text() or ""
    except (pygame.error, AttributeError, ImportError):
        return ""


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
    # Milestone 021: the cart's refusals and the jail's, and the library's
    # launch checks (milestone 003).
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
    "cart_changed": "changed on disk since it was installed, so it wasn't started",
    "unplayable": "can't be played on this console",
    "disk_error": "couldn't be started: the console couldn't read its storage",
}


class PowerButton:
    """The Pi's power button opens the power menu while the launcher runs.

    logind powers off on a press unless someone holds a handle-power-key
    inhibitor. The launcher holds one through systemd-inhibit, whose child
    (cat) lives as long as its stdin pipe: if the launcher dies, the pipe
    closes, the inhibitor goes, and the button shuts down again. A long press
    is a hardware power-off in the Pi's power chip and never reaches us.
    """

    def __init__(self):
        self.inhibitor = None
        self.devs = []
        try:
            self.inhibitor = subprocess.Popen(
                ["systemd-inhibit", "--what=handle-power-key", "--who=Couchmix launcher",
                 "--why=The power button opens the console's power menu", "--mode=block", "cat"],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
        self.rescan()

    def rescan(self):
        try:
            from evdev import InputDevice, ecodes, list_devices
        except ImportError:
            return
        known = {d.path for d in self.devs}
        for path in list_devices():
            if path in known:
                continue
            try:
                d = InputDevice(path)
            except OSError:
                continue
            if d.name in POWER_BUTTONS and ecodes.KEY_POWER in d.capabilities().get(ecodes.EV_KEY, []):
                self.devs.append(d)
            else:
                d.close()

    def pressed(self):
        if not self.devs:
            return False
        from evdev import ecodes
        hit = False
        for d in list(self.devs):
            try:
                while (ev := d.read_one()) is not None:
                    if ev.type == ecodes.EV_KEY and ev.code == ecodes.KEY_POWER and ev.value == 1:
                        hit = True
            except BlockingIOError:
                pass
            except OSError:
                self.devs.remove(d)
        return hit


class Client:
    """Line-delimited JSON over the supervisor socket, reconnecting forever."""

    def __init__(self, path, inbox):
        self.path = path
        self.inbox = inbox
        self.sock = None
        self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(self.path)
            except OSError:
                s.close()
                time.sleep(0.5)
                continue
            with self.lock:
                self.sock = s
            self.inbox.put({"event": "connected", "socket": True})
            buf = b""
            while True:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):  # the handlers all call msg.get
                        self.inbox.put(msg)
            with self.lock:
                self.sock = None
            self.inbox.put({"event": "disconnected", "socket": True})
            time.sleep(0.5)

    def send(self, **msg):
        msg.setdefault("t", time.monotonic())
        with self.lock:
            if not self.sock:
                return False
            try:
                self.sock.sendall((json.dumps(msg) + "\n").encode())
                return True
            except OSError:
                return False


# ── drawing helpers ──

def safe(text, limit=400):
    """Text pygame will draw. It raises on a NUL or a lone surrogate, and a
    cart's manifest name (or a server's error text) can carry either: one
    such name would take the launcher down every time it drew the library.
    Other control characters go too, and long strings are cut before
    they're measured."""
    text = str(text)[:limit]
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else " " if ch.isspace() else "" for ch in text)


def fit(font, text, width):
    """text, cut short with an ellipsis to fit width pixels."""
    text = safe(text)
    if font.size(text)[0] <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.size(text[:mid] + "…")[0] <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def wrap(font, text, width, max_lines=3):
    lines, cur = [], ""
    for word in safe(text, 2000).split():
        t = f"{cur} {word}" if cur else word
        if cur and font.size(t)[0] > width:
            lines.append(cur)
            cur = word
        else:
            cur = t
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] += " …"
    return [fit(font, line, width) for line in lines]


def blit(surf, font, text, color, **at):
    """Draw text placed like a Rect (topleft=, midright=, ...). Returns its rect."""
    img = font.render(safe(text), True, color)
    r = img.get_rect(**at)
    surf.blit(img, r)
    return r


class Fonts:
    """DejaVu where it's installed (it tells l from 1 from I, which URLs
    need), else pygame's own font. Sizes follow the screen's height, so 1080p
    text is big enough to read from the couch."""

    def __init__(self, h):
        def path(name):
            for d in FONT_DIRS:
                p = os.path.join(d, name)
                if os.path.exists(p):
                    return p
            return None
        self.regular = path("DejaVuSans.ttf") or path("FreeSans.ttf")
        self.bold = path("DejaVuSans-Bold.ttf") or path("FreeSansBold.ttf") or self.regular
        self.monopath = path("DejaVuSansMono.ttf") or path("FreeMono.ttf") or self.regular
        self.cache = {}
        self.title = self.get(self.bold, int(h * 0.062))
        self.big = self.get(self.bold, int(h * 0.05))
        self.mid = self.get(self.regular, int(h * 0.04))
        self.small = self.get(self.regular, int(h * 0.031))
        self.mono = self.get(self.monopath, int(h * 0.04))
        self.mono_w = {}  # the field's per-character widths

    def get(self, path, size):
        size = max(10, size)
        if (path, size) not in self.cache:
            self.cache[(path, size)] = pygame.font.Font(path, size)
        return self.cache[(path, size)]

    def width(self, ch):
        if ch not in self.mono_w:
            self.mono_w[ch] = self.mono.size(ch)[0]
        return self.mono_w[ch]


class Launcher:
    def __init__(self, args):
        self.args = args
        self.inbox = queue.Queue()
        self.client = Client(args.socket, self.inbox)
        os.makedirs(args.results, exist_ok=True)
        self.log_f = open(os.path.join(args.results, "launcher.jsonl"), "a", buffering=1)
        self.connected = False
        self.carts = []
        self.state = "idle"
        self.cart = None
        self.game = None  # the library game the supervisor is running, if any
        self.menu_sel = 0
        self.message = None
        # Pads, from couchmix-input: [{"key", "slot", "name", "battery", ...}].
        self.input_inbox = queue.Queue()
        self.input = Client(args.input_socket, self.input_inbox)
        self.pads = []
        self.pending_paint = None  # log the first paint after this state change
        # Bluetooth: its own socket, its own inbox.
        self.bt_inbox = queue.Queue()
        self.bt = Client(args.bt_socket, self.bt_inbox)
        self.bt_up = False
        self.bt_pads = []  # paired pads, from the manager's list
        # library | game | add | controllers | pairing (pairing also over a
        # paused game, in place of the Home menu)
        self.screen = "library"
        self.ctl_sel = 0
        self.prompt = None  # an authorization request waiting for yes/no
        self.started = time.monotonic()
        # The pairing screen: where B goes, its pads ({address: {"name",
        # "state", "n"}}), and our session with the manager ({"n", "id"}),
        # matched to the replies to pair_start in order.
        self.pair_return = "library"
        self.pair_pads = {}
        self.pair_error = None
        self.pair_session = None
        self.pair_n = 0
        self.pair_starts = []
        self.pair_retry_at = None
        self.pair_stale = False  # waiting for a session we didn't start to end
        # No controller connected: since when, whether that still opens the
        # pairing screen, and whether the last one went during a game.
        self.no_pad_since = None
        self.no_pad_armed = False
        self.game_pad_lost = False
        self.pad_pause_sent = False
        self.pads_seen = False
        self.last_pad = None  # the pad pressed last: the hints name its buttons
        self.press_key = None
        # The power menu (the Pi's power button) and its confirm, through
        # couchmix-system.
        self.system_inbox = queue.Queue()
        self.system = Client(getattr(args, "system_socket", None)
                             or os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "couchmix-system.sock"),
                             self.system_inbox)
        self.system_up = False
        self.power_menu = False
        self.power_sel = 2  # Cancel
        self.power_ask = None
        self.power_ask_key = None
        self.power_ask_yes = False  # the confirm's focus: on Cancel until moved
        self.power_wait_until = None
        self.power_last = None  # (when, via) of the last power press, for its echo
        self.powering = None
        self.power = PowerButton()
        self.power_scanned = time.monotonic()
        # The library (milestone 003). None until the supervisor says whether
        # it has one; False means a milestone 001/002 supervisor.
        self.has_library = None
        self.games = []  # records, recently played first
        self.downloads = {}  # id -> the latest download event
        self.storage = None
        self.lib_key = None  # the focused library item, kept across re-sorts
        self.lib_idx = 0
        self.lib_first = 0  # the first row shown
        self.page = None  # the open game page's id
        self.page_rec = None
        self.page_sel = None  # the focused action's label
        self.page_idx = 0
        self.confirm = None  # {"cmd", "id", "name"} while asking
        # command -> [id, ...] in the order sent, for replies that don't name
        # the game: the supervisor answers one connection's commands in order.
        self.pending = {}
        self.kb = None  # the on-screen keyboard, on the add screen
        self.kb_scroll = 0
        self.add_draft = None  # what was typed when B left the keyboard
        self.add_restored = False
        self.add_error = None
        self.add_pending = None  # when "add" was sent
        self.add_url = None  # what was sent
        self.add_opened = None
        self.toast = None  # (text, until, quiet)
        self.save_warning = None  # (game, the message) after a save failed
        self.blocked = set()  # games the supervisor refused for repeated failures
        self.repeater = osk.Repeater()  # held keys on a real keyboard
        self.surface = None
        self.fonts = None
        self.dirty = True
        self.last_draw = 0.0
        self.redraw_at = None  # an animation's next frame

    def log(self, kind, **fields):
        self.log_f.write(json.dumps({"t": time.monotonic(), "kind": kind, **fields}) + "\n")

    def set_screen(self, name):
        if name != self.screen:
            self.screen = name
            self.repeater.clear()
            self.log("screen", screen=name, id=self.page if name == "game" else None)

    def say(self, text, quiet=False):
        """quiet: news with nothing to act on, drawn dimmer."""
        self.toast = (text, time.monotonic() + TOAST_S, quiet)
        self.log("toast", text=text, **({"quiet": True} if quiet else {}))

    # ── input ──
    def handle_input(self, msg):
        """A message from couchmix-input."""
        ev = msg.get("event")
        if ev == "pads":
            self.pads_changed([p for p in (msg.get("pads") or []) if isinstance(p, dict) and p.get("key")])
        elif ev == "disconnected" and msg.get("socket"):
            self.pads = []
            self.pads_seen = False
            self.no_pad_since = None
        elif ev == "press":
            action, source = msg.get("action"), f"pad{msg.get('slot')}"
            self.log("pad_button", action=action, slot=msg.get("slot"), repeat=msg.get("repeat"),
                     focused=pygame.key.get_focused())
            if isinstance(msg.get("key"), str):
                self.last_pad = msg["key"]
            if action == "home":
                # couchmix-input has already paused or resumed the game.
                self.log("home_press", source=source, state=self.state, sent=msg.get("sent"))
            elif action:
                self.press(action, source, msg.get("key"))

    def pads_connected(self):
        """couchmix-input's pads, a silent one too: on the Pi the 8BitDo's
        reports stalled for seconds at a time while it sat connected, and
        the pairing screen came up over it. One that's really gone the
        kernel drops within its link supervision timeout (20 s)."""
        return self.pads

    def pads_changed(self, pads):
        had = bool(self.pads_connected())
        self.pads = pads
        self.pads_seen = True
        if self.power_ask and self.power_ask_key and self.power_ask_key not in {p["key"] for p in pads}:
            # Its pad went: turning a pad off takes presses (milestone 012).
            self.log("power_ask_dropped", action=self.power_ask, key=self.power_ask_key)
            self.power_ask = self.power_ask_key = None
        if self.pads_connected():
            self.no_pad_since = None
        elif had or self.no_pad_since is None:
            self.no_pad_since = time.monotonic()
            self.no_pad_armed = True
            if had and self.state in ("launching", "running", "paused"):
                self.game_pad_lost = True
            self.log("no_pad", state=self.state, had=had)

    def glyph(self, label):
        pads = [p for p in self.pads if p.get("key") == self.last_pad] or self.numbered() or self.pads
        layout = pads[0].get("layout") if pads else None
        return GLYPHS.get(layout if isinstance(layout, str) else "xbox", {}).get(label, label)

    def hint_text(self, hints):
        """[("A", "select"), ...] as the hints line, named as on the pad in use."""
        return "    ".join(f"{self.glyph(b)}: {what}" for b, what in hints)

    def press(self, action, source, key=None):
        t = time.monotonic()
        self.press_key = key
        self.power_last = None  # a power press after this is a press of its own, not an echo
        if self.powering:
            return
        if action == "home":  # from the keyboard
            self.log("home_press", source=source, state=self.state)
            if self.state in ("running", "launching"):
                self.client.send(cmd="home", t=t)
            elif self.state == "paused":
                self.client.send(cmd="resume", t=t)
            return
        # The game owns every other input while it is in front.
        if self.state in ("running", "launching"):
            return
        if self.prompt:
            if action in ("confirm", "back"):
                accept = action == "confirm"
                self.log("prompt_answer", id=self.prompt["id"], accept=accept)
                self.bt.send(cmd="answer", id=self.prompt["id"], accept=accept)
                self.prompt = None
            return
        if self.power_menu:
            return self.press_power_menu(action)
        if self.power_ask:
            return self.press_power_ask(action)
        if self.screen == "pairing":
            if action in ("back", "confirm"):  # B, or Done: nothing else closes it
                self.close_pairing("done" if action == "confirm" else "back")
            return
        if self.state == "paused":
            items = self.menu_items()
            if action == "up":
                self.menu_sel = (self.menu_sel - 1) % len(items)
            elif action == "down":
                self.menu_sel = (self.menu_sel + 1) % len(items)
            elif action == "back":
                self.log("resume_press", source=source)
                self.client.send(cmd="resume", t=t)
            elif action == "confirm":
                cmd = items[self.menu_sel][1]
                if cmd == "resume":
                    self.log("resume_press", source=source)
                self.client.send(cmd=cmd, t=t)
            return
        if self.confirm:
            return self.press_confirm(action)
        if self.screen == "controllers":
            return self.press_controllers(action)
        if self.screen == "game":
            return self.press_game(action)
        if self.screen == "add":
            return self.press_add(action)
        return self.press_library(action)

    # ── the power menu ──
    def power_pressed(self, via="button"):
        """The Pi's power button (via "button"), or a keyboard's power key
        (via "key"): the power menu. Over a game it pauses the game first,
        as Home does, and the menu comes over the Home menu. On the Pi one
        press of the button comes both ways; the second is its echo, logged
        as power_button_echo and dropped."""
        now = time.monotonic()
        last, self.power_last = self.power_last, (now, via)
        if last and last[1] != via and now - last[0] < POWER_ECHO_S:
            self.power_last = None  # the next one, whichever way, is a press of its own
            self.log("power_button_echo", via=via, first=last[1], after_ms=round((now - last[0]) * 1000, 1))
            return
        self.log("power_button", state=self.state, via=via)
        if self.powering:
            return
        if self.state in ("running", "launching"):
            self.power_wait_until = time.monotonic() + POWER_PAUSE_S
            if self.state == "running":
                self.client.send(cmd="home", t=time.monotonic())
            return
        self.open_power_menu()

    def open_power_menu(self):
        if not self.power_menu:
            self.power_menu, self.power_sel = True, 2  # on Cancel
        self.log("power_menu", why="power_button", state=self.state)

    def press_power_menu(self, action):
        if action in ("up", "left"):
            self.power_sel = (self.power_sel - 1) % len(POWER_MENU)
        elif action in ("down", "right"):
            self.power_sel = (self.power_sel + 1) % len(POWER_MENU)
        elif action == "back":
            self.power_menu = False
        elif action == "confirm":
            self.power_menu = False
            what = POWER_MENU[self.power_sel][1]
            if what in POWER_WORDS:
                # Its confirm opens on Cancel: A presses the focused button.
                self.power_ask, self.power_ask_key, self.power_ask_yes = what, self.press_key, False
                self.log("power_ask", action=what, key=self.press_key)

    def press_power_ask(self, action):
        if action in ("left", "right", "up", "down"):
            self.power_ask_yes = not self.power_ask_yes
        elif action == "confirm" and self.power_ask_yes:
            what, self.power_ask = self.power_ask, None
            self.log("power_press", action=what, state=self.state)
            if self.system.send(cmd="power", action=what):
                self.powering = what
                self.say(POWER_WORDS[what][1])
            else:
                self.message = "The console's system service isn't running, so this isn't available right now."
        elif action in ("confirm", "back"):
            self.log("power_cancel", action=self.power_ask, why=action)
            self.power_ask = None

    def handle_system(self, msg):
        """couchmix-system: how a restart or shutdown went."""
        ev = msg.get("event")
        if ev == "connected" and msg.get("socket"):
            self.system_up = True
        elif ev == "disconnected" and msg.get("socket"):
            self.system_up = False
        elif ev == "system" and self.powering:
            p = msg.get("power") if isinstance(msg.get("power"), dict) else {}
            if p.get("state") in ("failed", "dry_run"):
                verb = POWER_WORDS[self.powering][0].lower()
                self.powering = None
                detail = safe(p.get("detail") or "", 160)
                self.say(f"Dry run, so no {verb}: {detail}." if p.get("state") == "dry_run"
                         else f"The console couldn't {verb}. ({detail})", quiet=p.get("state") == "dry_run")
        elif msg.get("reply_to") == "power" and not msg.get("ok") and self.powering:
            self.say(f"The console couldn't {POWER_WORDS[self.powering][0].lower()} right now.")
            self.powering = None

    # ── library ──
    def lib_items(self):
        """[(key, record or None)]: games, dev carts, Add a game, Controllers.
        Without a library it's the milestone 001/002 list: carts, Controllers."""
        items = []
        if self.has_library:
            items += [(("game", g["id"]), g) for g in self.games]
        items += [(("cart", c), None) for c in self.carts]
        if self.has_library:
            items.append((("add",), None))
        items.append((("controllers",), None))
        return items

    def lib_index(self, items):
        for i, (key, _) in enumerate(items):
            if key == self.lib_key:
                self.lib_idx = i
                return i
        # Gone (removed, or not loaded yet): stay at the same position.
        self.lib_idx = max(0, min(self.lib_idx, len(items) - 1))
        return self.lib_idx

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

    def press_library(self, action):
        items = self.lib_items()
        i = self.lib_index(items)
        if action in ("up", "down"):
            i = (i + (1 if action == "down" else -1)) % len(items)
            self.lib_key, self.lib_idx = items[i][0], i
        elif action == "confirm":
            self.message = None
            key = items[i][0]
            if key[0] == "game":
                self.open_game(key[1])
            elif key[0] == "cart":
                self.log("launch_press", cart=key[1])
                self.client.send(cmd="launch", cart=key[1])  # with couchmix-input's slots
            elif key[0] == "add":
                self.open_add()
            else:
                self.open_controllers()

    def refresh_library(self):
        """Ask for everything the library screens show. The supervisor
        answers "library" with an error if it predates milestone 003, and
        then it's asked again only when it reconnects."""
        if self.has_library is False:
            return
        self.client.send(cmd="library")
        if self.has_library:
            self.refresh_details()

    def refresh_details(self):
        self.client.send(cmd="storage")
        if self.page:
            self.send_game_cmd("game", self.page)

    def send_game_cmd(self, cmd, gid):
        """A library command about one game. Its reply doesn't always name
        the game, so it's matched back in the order sent."""
        if not self.client.send(cmd=cmd, id=gid):
            return False
        self.pending.setdefault(cmd, []).append(gid)
        return True

    def replied(self, cmd):
        """The game the oldest unanswered cmd was about."""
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
        acts = lib.actions(self.page_rec or {}, self.downloads.get(self.page))
        if self.page in self.blocked:
            # The supervisor stopped launching it after repeated failures;
            # Play anyway resets the count, so a controller can get it back.
            acts = [("Play anyway", c) if c == "play" else (label, c) for label, c in acts]
        return acts

    def page_index(self, acts):
        """The focused button. When it goes away (Clear save data, once
        cleared), focus stays where it was, as in the library."""
        labels = [a[0] for a in acts]
        if self.page_sel in labels:
            self.page_idx = labels.index(self.page_sel)
        else:
            self.page_idx = max(0, min(self.page_idx, len(labels) - 1))
        return self.page_idx

    def press_game(self, action):
        acts = self.page_actions()
        i = self.page_index(acts)
        if action in ("left", "up", "right", "down"):
            i = (i + (1 if action in ("right", "down") else -1)) % len(acts)
            self.page_sel = acts[i][0]
        elif action == "back":
            self.close_game()
        elif action == "confirm":
            self.message = None
            self.page_sel = acts[i][0]
            self.game_action(acts[i][1])

    def game_action(self, cmd):
        gid = self.page
        if cmd == "back":
            self.close_game()
        elif cmd == "play":
            self.log("play_press", id=gid, anyway=gid in self.blocked)
            if gid in self.blocked:
                self.blocked.discard(gid)
                self.client.send(cmd="reset_failures", game=gid)
            self.client.send(cmd="launch", game=gid)  # with couchmix-input's slots
        elif cmd == "download":
            self.log("download_press", id=gid, state=(self.page_rec or {}).get("state"))
            if self.send_game_cmd("download", gid):
                self.downloads.pop(gid, None)  # the last attempt's result is stale now
            else:
                self.message = NOT_ANSWERING
        elif cmd == "cancel_download":
            self.log("cancel_press", id=gid)
            if not self.send_game_cmd("cancel_download", gid):
                self.message = NOT_ANSWERING
        elif cmd in lib.CONFIRM:
            self.confirm = {"cmd": cmd, "id": gid, "name": self.name_of(gid)}
            self.log("confirm_open", cmd=cmd, id=gid)

    def press_confirm(self, action):
        c = self.confirm
        if action == "confirm":
            self.log(c["cmd"] + "_press", id=c["id"])  # uninstall_press, remove_press, ...
            if not self.send_game_cmd(c["cmd"], c["id"]):
                self.message = NOT_ANSWERING
            self.confirm = None
        elif action == "back":
            self.log("confirm_cancel", cmd=c["cmd"], id=c["id"])
            self.confirm = None

    # ── add a game ──
    def open_add(self):
        # A URL can take a couple of hundred presses, so one press of B
        # mustn't throw it away: what was typed comes back, and Clear
        # starts over.
        self.kb = osk.Keyboard(self.add_draft) if self.add_draft else osk.Keyboard()
        self.add_restored = bool(self.add_draft)
        self.kb_scroll = 0
        self.message = None  # it would sit on the keyboard's bottom row
        self.add_error = None
        self.add_pending = None
        self.add_opened = time.monotonic()
        self.lib_key = ("add",)
        self.set_screen("add")
        pygame.key.start_text_input()
        self.log("add_open", draft=bool(self.add_draft))

    def close_add(self):
        if self.kb:
            self.add_draft = self.kb.text if self.kb.text != osk.PREFILL else None
        self.kb = None
        pygame.key.stop_text_input()
        self.set_screen("library")

    def press_add(self, action):
        kb = self.kb
        if action == "back":
            self.log("add_cancel", took_s=round(time.monotonic() - self.add_opened, 2),
                     kept=kb.text != osk.PREFILL)
            self.close_add()
            return
        if self.add_pending:
            return  # waiting for the supervisor's answer
        before = kb.text
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            kb.move(*moves[action])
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
        if self.screen != "add" or not self.kb or self.add_pending or self.state != "idle":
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

    def submit_add(self):
        kb = self.kb
        if not kb.ready():
            self.add_error = "Type the game's address first."
            return
        url = self.add_url = kb.value()
        self.log("add_submit", url=url, took_s=round(time.monotonic() - self.add_opened, 2),
                 inputs=kb.inputs, typed=kb.typed, pasted=kb.pasted)
        if self.client.send(cmd="add", url=url):
            self.add_pending = time.monotonic()
        else:
            self.add_error = NOT_ANSWERING

    def check_add_timeout(self):
        if self.add_pending and time.monotonic() - self.add_pending > ADD_TIMEOUT_S:
            self.add_pending = None
            self.add_error = "The console didn't answer. Try again."
            return True
        return False

    # ── controllers and pairing ──
    def controller_items(self):
        items = [("Pair controllers", ("pair", None))]
        for pad in self.bt_pads:
            state = "connected" if pad.get("connected") else "not connected"
            items.append((f"Forget {pad.get('name') or pad['address']} ({state})",
                          ("forget", pad["address"])))
        items.append(("Back", ("back", None)))
        return items

    def open_controllers(self):
        self.set_screen("controllers")
        self.ctl_sel = 0
        self.bt.send(cmd="list")

    def press_controllers(self, action):
        items = self.controller_items()
        if action == "up":
            self.ctl_sel = (self.ctl_sel - 1) % len(items)
        elif action == "down":
            self.ctl_sel = (self.ctl_sel + 1) % len(items)
        elif action == "back":
            self.set_screen("library")
        elif action == "confirm":
            what, address = items[self.ctl_sel][1]
            if what == "pair":
                self.open_pairing("menu")
            elif what == "forget":
                self.log("forget_press", address=address)
                self.bt.send(cmd="forget", address=address)
            else:
                self.set_screen("library")

    def open_pairing(self, why):
        """The pairing screen: up until B or Done, whatever opened it. Over
        a paused game it takes the Home menu's place."""
        if self.state in ("running", "launching") or self.screen == "pairing":
            return
        self.log("pair_open", why=why, state=self.state, pads=len(self.pads_connected()))
        self.pair_return = "controllers" if self.screen == "controllers" and self.state == "idle" else "library"
        self.confirm = None
        if self.screen == "add":
            self.close_add()
        self.page = self.page_rec = None
        self.pair_pads = {}
        self.pair_error = None
        self.no_pad_armed = False
        self.set_screen("pairing")
        self.sync_pairing()

    def close_pairing(self, why):
        if self.screen != "pairing":
            return
        self.log("pair_close", why=why, state=self.state, paired=len(self.pair_pads))
        self.pair_pads = {}
        self.set_screen(self.pair_return if why != "game" else "library")
        self.sync_pairing()  # stop scanning first
        if self.screen == "controllers":
            self.ctl_sel = 0
            self.bt.send(cmd="list")

    def sync_pairing(self):
        """A session with the manager while the pairing screen is up, and
        only then: scanning disturbs a connected pad (milestone 012)."""
        want = self.screen == "pairing" and self.state in ("idle", "paused") and self.bt_up and not self.powering
        if want and self.pair_session is None and not self.pair_stale and (
                self.pair_retry_at is None or time.monotonic() >= self.pair_retry_at):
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

    def ours(self, msg):
        """The manager's reply to pair_start comes before any event of the
        session it starts, so an event naming a session is ours only once
        the reply has said so. Not one from a session we cancelled (closing
        and opening the screen at once, its session_done comes before the
        new one's reply), nor from one we cancelled before the manager
        restarted, which numbers its sessions from 1 again."""
        s, sid = self.pair_session, msg.get("session")
        if s is None:
            return False
        return sid is None or s["id"] == sid

    def pair_pad(self, msg, state):
        address = msg.get("address")
        if not isinstance(address, str) or not address or self.screen != "pairing" or not self.ours(msg):
            return
        p = self.pair_pads.setdefault(address, {"n": len(self.pair_pads)})
        if p.get("state") != state:
            self.log("pair_pad", address=address, state=state, reason=msg.get("reason"))
        p.update(name=safe(msg.get("name") or p.get("name") or address, 60), state=state)

    def handle_bt(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev in ("connected", "disconnected") and msg.get("socket"):
            # Either way, a session we had went with the last connection
            # (the manager ends the screen's when its launcher hangs up).
            self.bt_up = ev == "connected"
            self.pair_session = None
            self.pair_starts = []
            self.pair_stale = False
            self.pair_retry_at = None
            self.pair_error = None
            self.prompt = None
            if self.bt_up:
                self.bt.send(cmd="list")
                self.bt.send(cmd="status")
                self.sync_pairing()
        elif rt == "list" and msg.get("ok"):
            self.bt_pads = [p for p in (msg.get("pads") or []) if isinstance(p, dict) and p.get("address")]
            self.ctl_sel = min(self.ctl_sel, len(self.controller_items()) - 1)
        elif rt == "status" and msg.get("ok"):
            s = msg.get("session")
            if isinstance(s, dict) and s.get("multi") is True and self.pair_session is None \
                    and self.screen != "pairing":
                self.log("pair_cancel_sent", session=s.get("id"), why="left_running")
                self.bt.send(cmd="pair_cancel")
        elif rt == "pair_start":
            n = self.pair_starts.pop(0) if self.pair_starts else None
            s = self.pair_session
            session = msg.get("session") if isinstance(msg.get("session"), dict) else {}
            if s is None or s["n"] != n:
                return  # cancelled meanwhile: the pair_cancel after it stops it
            if msg.get("ok"):
                s["id"] = session.get("id") if isinstance(session.get("id"), int) else None
                self.pair_error = None
                return
            self.pair_session = None
            self.log("pair_refused", error=msg.get("error"))
            if session:  # someone else's session: the screen's comes first
                self.pair_stale = True
                self.bt.send(cmd="pair_cancel")
            else:
                self.pair_error = f"Can't pair right now: {safe(msg.get('error') or 'Bluetooth said no', 120)}."
                self.pair_retry_at = time.monotonic() + PAIR_RETRY_S
        elif rt == "pair_cancel":
            if not msg.get("ok") and self.pair_stale:
                self.pair_stale = False
                self.sync_pairing()
        elif ev == "pairing":
            self.pair_pad(msg, "pairing")
        elif ev == "paired":
            self.pair_pad(msg, "connecting")
        elif ev == "failed":
            self.pair_pad(msg, "failed")
        elif ev == "session_done":
            if self.ours(msg):
                self.pair_session = None
                self.log("pair_done", result=msg.get("result"), session=msg.get("session"))
                if msg.get("result") not in ("paired", "timeout", "canceled", None):
                    self.pair_error = f"Pairing stopped ({safe(msg.get('result'), 40)}). Trying again..."
                    self.pair_retry_at = time.monotonic() + PAIR_RETRY_S
                self.sync_pairing()  # it ended by itself: another, while the screen's up
            elif self.pair_stale:
                self.pair_stale = False
                self.sync_pairing()
            self.bt.send(cmd="list")
        elif ev in ("forgotten", "connected", "disconnected"):
            if ev == "connected" and msg.get("address") in self.pair_pads:
                self.pair_pads[msg["address"]]["state"] = "connected"
            self.bt.send(cmd="list")
        elif ev == "prompt":
            self.prompt = msg
            self.log("prompt", id=msg.get("id"), request=msg.get("request"), address=msg.get("address"))
        elif ev == "prompt_closed":
            if self.prompt and self.prompt.get("id") == msg.get("id"):
                self.prompt = None

    def pair_rows(self):
        """Every pad by player number, then those pairing that
        couchmix-input hasn't listed yet: (player, name, status, color)."""
        rows, listed = [], set()
        for p in sorted(self.pads, key=lambda p: (not isinstance(p.get("slot"), int), p.get("slot") or 0)):
            listed.add(p["key"])
            slot = p.get("slot")
            status = ("not responding" if p.get("silent") else
                      "paired" if p["key"].upper() in self.pair_pads else "connected")
            rows.append((f"P{slot + 1}" if isinstance(slot, int) else "", p.get("name") or "Controller", status,
                         WARN if p.get("silent") else OK))
        for address, p in sorted(self.pair_pads.items(), key=lambda kv: kv[1]["n"]):
            if address.lower() in listed:
                continue
            status, color = {"pairing": ("pairing...", BUSY), "connecting": ("connecting...", BUSY),
                             "connected": ("connecting...", BUSY),
                             "failed": ("didn't pair: hold its pairing button to try again", WARN)}[p["state"]]
            rows.append(("", p["name"], status, color))
        return rows[:8]

    def pair_line(self):
        if not self.bt_up:
            return "Bluetooth isn't running, so nothing can pair. It starts again by itself.", WARN
        if self.pair_error:
            return self.pair_error, WARN
        return (PAIR_LINE if self.pads_connected() else NO_PAD_LINE), FG

    def check_no_pad(self):
        """The pairing screen once no controller has been connected for
        NO_PAD_GRACE_S. In a game it waits for the pause (the supervisor's,
        for a pad that dropped; ours if that didn't come)."""
        if (not self.no_pad_armed or self.no_pad_since is None or self.pads_connected() or not self.pads_seen
                or time.monotonic() - self.no_pad_since < NO_PAD_GRACE_S or not self.bt_up or self.powering):
            return False
        if self.screen == "pairing":
            self.no_pad_armed = False
            return False
        if self.state == "running" and self.game_pad_lost and not self.pad_pause_sent:
            self.pad_pause_sent = True
            self.log("no_pad_pause", state=self.state)
            self.client.send(cmd="home", t=time.monotonic())
            return False
        if self.state == "paused" and not self.game_pad_lost or self.state not in ("idle", "paused"):
            return False
        self.open_pairing("no_controller")
        return True

    def numbered(self):
        """The pads that have a player number, by number."""
        return sorted((p for p in self.pads if isinstance(p.get("slot"), int)), key=lambda p: p["slot"])

    def menu_items(self):
        return [("Resume", "resume"), ("Quit to library", "quit"), ("Force quit", "force_quit")]

    # ── pygame events ──
    KEYS = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left",
            pygame.K_RIGHT: "right", pygame.K_RETURN: "confirm", pygame.K_KP_ENTER: "confirm",
            pygame.K_ESCAPE: "back", pygame.K_AC_BACK: "back", pygame.K_F1: "home",
            pygame.K_HOME: "home", pygame.K_BACKSPACE: "x", pygame.K_DELETE: "delete",
            pygame.K_PAGEUP: "lb", pygame.K_PAGEDOWN: "rb",
            0x40000077: "confirm"}  # SDLK_SELECT, which pygame doesn't name: a TV remote's OK
    def handle_pygame(self, ev):
        now = time.monotonic()
        if ev.type == pygame.QUIT:
            return False
        if ev.type == pygame.KEYDOWN:
            # The modifiers when the key went down, not now: events are read
            # once a frame, and a quick Ctrl+V has let go of Ctrl by then.
            mods = getattr(ev, "mod", 0)
            if self.screen == "add" and ev.key == pygame.K_v and mods & (pygame.KMOD_CTRL | pygame.KMOD_META):
                self.type_text(clipboard_text(), paste=True)
            elif self.screen == "add" and ev.key in (pygame.K_HOME, pygame.K_END) and self.kb \
                    and self.state == "idle":
                self.kb.caret_home() if ev.key == pygame.K_HOME else self.kb.caret_end()
            elif ev.key == pygame.K_POWER:
                # A keyboard's power key, as the Pi's button; on the Pi, the
                # button's own press too, which PowerButton has read.
                self.power_pressed("key")
            elif ev.key in self.KEYS:
                action = self.KEYS[ev.key]
                self.press(action, "keyboard")
                if action in REPEATS:
                    self.repeater.down(("key", ev.key), action, now)
        elif ev.type == pygame.KEYUP:
            self.repeater.up(("key", ev.key))
        elif ev.type == pygame.TEXTINPUT:
            self.type_text(ev.text)
        elif ev.type == pygame.WINDOWFOCUSGAINED:
            self.log("focus_gained", state=self.state)
        elif ev.type == pygame.WINDOWFOCUSLOST:
            self.log("focus_lost", state=self.state)
        self.dirty = True
        return True

    # ── supervisor messages ──
    def state_changed(self, old):
        """What follows the supervisor's state: the pairing screen goes when
        a game takes the front (and is due again after it if no pad is
        here), the power button's menu waits for its pause."""
        if self.state in ("running", "launching"):
            self.power_menu, self.power_ask = False, None
            if self.screen == "pairing":
                self.close_pairing("game")
                self.no_pad_armed = self.no_pad_armed or (self.pads_seen and not self.pads_connected())
        if self.state != old:
            self.pad_pause_sent = False
        if self.state == "idle":
            self.game_pad_lost = False
        if self.power_wait_until is not None:
            now = time.monotonic()
            if self.state == "running" and old == "launching":
                self.power_wait_until = now + POWER_PAUSE_S
                self.client.send(cmd="home", t=now)
            elif self.state == "paused" and old != "paused" and now <= self.power_wait_until:
                self.power_wait_until = None
                self.open_power_menu()
            elif self.state not in ("running", "launching") or now > self.power_wait_until:
                self.power_wait_until = None
        self.sync_pairing()

    def title_of(self, msg):
        gid = msg.get("game") or msg.get("id")
        if gid and self.game_rec(gid):
            return self.name_of(gid)
        return msg.get("cart") or "The game"

    def handle_msg(self, msg):
        ev = msg.get("event")
        rt = msg.get("reply_to")
        if ev == "connected":
            self.connected = True
            self.has_library = None  # it may be a different supervisor now
            self.storage = None
            self.client.send(cmd="list")
            self.client.send(cmd="status")
            self.refresh_library()
        elif ev == "disconnected":
            self.connected = False
            if self.add_pending:
                self.add_error = "Lost touch with the console. Try again in a moment."
            self.add_pending = None
            # Replies to what was asked won't come now, and a download that
            # was running may have ended without an event: drop both, or a
            # stale "downloading" would outrank the record forever.
            self.pending.clear()
            self.downloads.clear()
        elif ev == "state":
            old, self.state = self.state, msg["state"]
            self.cart = msg.get("cart")
            self.game = msg.get("game")
            self.menu_sel = 0
            self.repeater.clear()
            self.pending_paint = self.state
            self.log("state", state=self.state)
            self.state_changed(old)
        elif ev == "pad_lost":
            slot = msg.get("slot")
            who = f"Player {slot + 1}'s controller" if slot is not None else "A controller"
            self.message = f"{who} disconnected. Reconnect it, then Resume."
        elif ev in ("terminated", "rejected"):
            reason = msg.get("reason")
            if reason == "repeated_failures" and msg.get("game"):
                self.blocked.add(msg["game"])
                self.message = (f"{self.title_of(msg)} keeps failing, so it wasn't started. "
                                "Choose Play anyway to try again.")
            elif reason not in ("quit", "exited"):
                why = REASONS.get(reason, reason)
                self.message = f"{self.title_of(msg)} {why}."
                if msg.get("detail"):
                    self.message += f" ({msg['detail']})"
            self.client.send(cmd="list")
            self.refresh_library()
        elif ev == "download":
            self.on_download(msg)
        elif ev == "library_changed":
            self.refresh_library()
        elif ev == "saved":
            self.on_saved(msg)
        elif ev in ("save_failed", "save_error"):
            self.log("save_failed_seen", id=msg.get("id") or msg.get("game"), reason=msg.get("reason"))
            self.message = f"Couldn't save {self.title_of(msg)}. Any earlier save is kept."
            if msg.get("detail"):
                self.message += f" ({msg['detail']})"
            self.save_warning = (msg.get("id") or msg.get("game"), self.message)
        elif ev == "save_set_aside":
            # The save on disk didn't fit the cart, so the runner moved it to
            # <save>.invalid-<n> and the game started fresh.
            self.log("save_set_aside_seen", id=msg.get("id") or msg.get("game"))
            self.message = (f"{self.title_of(msg)}'s save data didn't match the game, so it was "
                            "set aside and the game started fresh.")
        elif rt == "list" and msg.get("ok"):
            self.carts = msg["carts"]
        elif rt == "status" and msg.get("ok"):
            old, self.state = self.state, msg["state"]
            self.cart = msg.get("cart")
            self.game = msg.get("game")
            slots = msg.get("slots")
            if self.state != "idle" and isinstance(slots, dict) and any(
                    (v.get("key") if isinstance(v, dict) else v) for v in slots.values()):
                # The game had a pad: if none is connected it's gone, though
                # we (just started) never saw it go, and the pairing screen
                # comes up over the game again.
                self.game_pad_lost = True
            self.state_changed(old)
        elif rt == "library":
            self.on_library(msg)
        elif rt == "game":
            self.on_game(msg)
        elif rt == "add":
            self.on_add(msg)
        elif rt == "storage":
            if msg.get("ok"):
                self.storage = msg
        elif rt in ("download", "cancel_download", "uninstall", "remove", "clear_save"):
            self.on_done(msg)
        elif rt == "launch" and not msg.get("ok") and msg.get("reason"):
            # A refusal with a reason was broadcast as "rejected" first, and
            # that message says it better than the bare detail would.
            self.log("launch_refused", reason=msg.get("reason"), detail=msg.get("detail"))
        elif rt and not msg.get("ok"):
            reason = msg.get("reason")
            self.message = msg.get("detail") or msg.get("error") or REASONS.get(reason, reason)

    def on_library(self, msg):
        if not msg.get("ok"):
            if "unknown command" in str(msg.get("error")):
                if self.has_library is not False:
                    self.log("library_unsupported")
                self.has_library = False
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
            games = msg.get("library") or []
        self.games = lib.sort_games([g for g in games if isinstance(g, dict) and g.get("id")])
        for g in self.games:
            self.sync_download(g)

    def sync_download(self, rec):
        """Square the download events with a record that's just come in.
        Replies and events arrive in the order the supervisor sent them, so
        a record that says nothing is downloading is newer than an
        in-progress event (one left over from a supervisor that restarted,
        say); and a record that carries its download's progress fills in a
        launcher that started mid-download."""
        gid = rec.get("id")
        dl = rec.get("download")
        cur = self.downloads.get(gid)
        if isinstance(dl, dict) and dl.get("state") in lib.ACTIVE:
            if not cur or cur.get("state") not in lib.ACTIVE:
                self.downloads[gid] = {"id": gid, **dl}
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
        gid = rec.get("id") or asked
        rec.setdefault("id", gid)
        self.sync_download(rec)
        if gid and gid == self.page:
            self.page_rec = rec
        for i, g in enumerate(self.games):
            if g.get("id") == gid:
                self.games[i] = {**g, **{k: rec[k] for k in ("state", "name", "has_save", "size")
                                          if k in rec}}

    def on_add(self, msg):
        pending, self.add_pending = self.add_pending, None
        if not msg.get("ok"):
            err = msg.get("error")
            self.log("add_refused", error=err, reason=msg.get("reason"), detail=msg.get("detail"))
            self.add_error = lib.add_error(msg)
            return
        gid = msg.get("id")
        self.log("add_reply", id=gid, duplicate=bool(msg.get("duplicate")),
                 started=msg.get("started"), not_started=msg.get("not_started"),
                 took_s=round(time.monotonic() - pending, 3) if pending else None)
        if self.add_draft and self.add_draft.strip() == self.add_url:
            self.add_draft = None  # it's in the library now
        if self.screen != "add" or not gid:
            return  # the player left the keyboard meanwhile; the library shows it
        if pending is None and self.kb and self.kb.value() != self.add_url:
            # A late answer, after "didn't answer", and the player has typed
            # on since: don't throw that away to open the page.
            self.say("The address you added earlier is in your library.")
            self.client.send(cmd="library")
            return
        self.close_add()
        self.add_draft = None
        self.client.send(cmd="library")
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
            self.message = lib.command_error(msg, self.other_game)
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
        gid, st = msg.get("id"), msg.get("state")
        prev = self.downloads.get(gid)
        self.downloads[gid] = msg
        if not prev or prev.get("state") != st:
            err = msg.get("error") or {}
            self.log("download_seen", id=gid, state=st, got=msg.get("got"), total=msg.get("total"),
                     error=err.get("kind"))
            if st in ("failed", "interrupted") and self.page == gid and self.screen == "game":
                self.log("error_shown", id=gid, error=err.get("kind") or st)
        if st in ("installed", "failed", "cancelled", "interrupted"):
            if not prev or prev.get("state") != st:
                self.refresh_library()
                if not (self.screen == "game" and self.page == gid):
                    name = self.name_of(gid)
                    if st == "installed":
                        self.say(f"{name} is ready to play.")
                    elif st != "cancelled":
                        self.say(f"{name} didn't download.")

    def on_saved(self, msg):
        gid = msg.get("id") or msg.get("game")
        self.log("save_seen", id=gid)
        # A later save that worked takes back "Couldn't save".
        if self.save_warning and self.save_warning[0] == gid and self.message == self.save_warning[1]:
            self.message = None
        self.save_warning = None
        for rec in self.games + ([self.page_rec] if self.page_rec else []):
            if rec.get("id") == gid:
                rec.update(has_save=True, save={"state": "saved", "mtime": time.time()})

    # ── drawing ──
    def draw(self, s):
        F = self.fonts
        s.fill(BG)
        w, h = s.get_size()
        x = self.margin = int(w * 0.06)
        y = int(h * 0.05)
        blit(s, F.big, "Couchmix", FG, topleft=(x, y))
        status = "connected" if self.connected else "waiting for supervisor..."
        if self.connected and self.storage and lib.fmt_size(self.storage.get("free")):
            status += f"  ·  {lib.fmt_size(self.storage['free'])} free"
        blit(s, F.small, status, DIM, midright=(w - x, y + F.big.get_height() // 2))
        top = y + int(F.big.get_height() * 1.6)
        hints = []

        if self.screen == "pairing" and self.state in ("idle", "paused"):
            self.draw_pairing(s, top)
            hints = [("B", "done")]
        elif self.state == "paused":
            title = self.title_of({"game": self.game, "cart": self.cart})
            blit(s, F.mid, f"Paused: {title}", DIM, topleft=(x, top))
            self.draw_list(s, [label for label, _ in self.menu_items()], self.menu_sel,
                           top + int(F.mid.get_height() * 1.6))
            hints = [("A", "select"), ("B", "resume")]
        elif self.state in ("running", "launching"):
            title = self.title_of({"game": self.game, "cart": self.cart})
            blit(s, F.mid, f"{self.state.title()}: {title}", DIM, topleft=(x, top))
        elif self.screen == "controllers":
            blit(s, F.mid, "Controllers", DIM, topleft=(x, top))
            self.draw_list(s, [label for label, _ in self.controller_items()], self.ctl_sel,
                           top + int(F.mid.get_height() * 1.6))
            hints = [("A", "select"), ("B", "back")]
        elif self.screen == "game":
            self.draw_game(s, top)
            hints = [("A", "select"), ("B", "back")]
        elif self.screen == "add":
            self.draw_add(s, top)
            hints = [("A", "type"), ("Y", "shift"), ("X", "delete"), ("LB/RB", "move cursor"), ("Start", "add"),
                     ("B", "cancel")]
        else:
            self.draw_library(s, top)
            hints = [("A", "select")]

        foot = h - int(h * 0.04)
        if hints and not self.power_menu:
            blit(s, F.small, self.hint_text(hints), DIM, bottomright=(w - x, foot))
        yy = foot - int(h * 0.05)  # the message's baseline, above the hints
        if self.screen == "library" and self.state == "idle":
            # Controllers, by player slot.
            yy = foot
            for pad in reversed(self.numbered()):
                text = f"P{pad['slot'] + 1}  {pad.get('name') or 'Controller'}"
                if pad.get("battery"):
                    text += f"  ·  battery {pad['battery']}"
                if pad.get("silent"):
                    text += "  ·  not responding"
                yy = blit(s, F.small, text, DIM, bottomleft=(x, yy)).top
        if self.toast and time.monotonic() < self.toast[1]:
            # Up to two lines: the end of a toast ("Its save data is kept.")
            # is often the part that matters, so it isn't cut to one. A
            # quiet one is dimmer.
            quiet = self.toast[2]
            lines = wrap(F.mid, self.toast[0], int(w * 0.62), 2) or [" "]
            imgs = [F.mid.render(line, True, DIM if quiet else FG) for line in lines]
            r = pygame.Rect(0, 0, max(i.get_width() for i in imgs), sum(i.get_height() for i in imgs))
            r.midtop = (w // 2, y)
            pygame.draw.rect(s, PANEL if quiet else PANEL_HI, r.inflate(int(h * 0.05), int(h * 0.025)),
                             border_radius=12)
            ty = r.y
            for img in imgs:
                s.blit(img, img.get_rect(midtop=(w // 2, ty)))
                ty += img.get_height()
        if self.message:
            blit(s, F.small, fit(F.small, self.message, w - 2 * x), WARN,
                 bottomleft=(x, min(yy - 8, foot - int(h * 0.05))))
        a, b = self.glyph("A"), self.glyph("B")
        if self.confirm:
            self.draw_confirm(s)
        if self.power_menu and not self.prompt:
            self.draw_power_menu(s)
        if self.power_ask:
            verb = POWER_WORDS[self.power_ask][0]
            title = "Restart the console?" if self.power_ask == "reboot" else "Shut down the console?"
            body = ("The game is saved and closed first. " if self.state == "paused" else "") + (
                "It comes back on by itself." if self.power_ask == "reboot"
                else "To turn it on again, press its power button.")
            self.draw_dialog(s, title, body, (verb, "Cancel"), WARN, focus=0 if self.power_ask_yes else 1)
        if self.prompt:
            who = self.prompt.get("name") or self.prompt.get("address")
            ask = f"Let {who} connect?" if self.prompt.get("request") != "confirmation" \
                else f"Pair {who}?"
            self.draw_dialog(s, ask, None, (f"{a}: yes", f"{b}: no"), ACCENT)

    def draw_pairing(self, s, top):
        """The pairing screen: what to do, then every pad by player number."""
        F = self.fonts
        w, h = s.get_size()
        x = self.margin
        y = blit(s, F.big, "Pair controllers", FG, topleft=(x, top - 4)).bottom + 8
        line, color = self.pair_line()
        for text in wrap(F.mid, line, w - 2 * x, 2):
            y = blit(s, F.mid, text, color, topleft=(x, y)).bottom
        y += int(h * 0.04)
        for player, name, status, color in self.pair_rows():
            blit(s, F.mid, player, ACCENT, topleft=(x, y))
            nx = x + F.mid.size("P4")[0] + int(w * 0.02)
            r = blit(s, F.mid, fit(F.mid, name, int(w * 0.45)), FG, topleft=(nx, y))
            blit(s, F.small, fit(F.small, status, w - x - r.right - 30), color, midleft=(r.right + 30, r.centery))
            y = r.bottom + int(h * 0.015)
        if self.pair_session is not None:
            blit(s, F.small, "Looking for controllers...", BUSY, bottomleft=(x, h - int(h * 0.04)))

    def draw_power_menu(self, s):
        F = self.fonts
        w, h = s.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 150))
        s.blit(shade, (0, 0))
        box = pygame.Rect(0, 0, int(w * 0.4), int(h * 0.5))
        box.center = (w // 2, h // 2)
        pygame.draw.rect(s, PANEL, box, border_radius=16)
        pygame.draw.rect(s, ACCENT, box, 3, border_radius=16)
        y = blit(s, F.big, "Power", FG, topleft=(box.x + 40, box.y + 30)).bottom + 20
        row = int(F.mid.get_height() * 1.45)
        for i, (label, _) in enumerate(POWER_MENU):
            r = pygame.Rect(box.x + 30, y + i * row, box.w - 60, row - 8)
            if i == self.power_sel:
                pygame.draw.rect(s, PANEL_HI, r, border_radius=10)
                pygame.draw.rect(s, ACCENT, r, 3, border_radius=10)
            blit(s, F.mid, label, ACCENT if i == self.power_sel else FG, midleft=(r.x + 20, r.centery))
        blit(s, F.small, self.hint_text([("A", "select"), ("B", "cancel")]), DIM,
             bottomright=(box.right - 30, box.bottom - 20))

    def draw_list(self, s, labels, sel, top):
        """The plain menus (Home, Controllers): one row each, the focused one boxed."""
        F = self.fonts
        w, h = s.get_size()
        x = self.margin
        row = int(F.mid.get_height() * 1.45)
        for i, label in enumerate(labels):
            r = pygame.Rect(x - 20, top + i * row, w - 2 * x + 40, row - 8)
            if i == sel:
                pygame.draw.rect(s, PANEL_HI, r, border_radius=10)
                pygame.draw.rect(s, ACCENT, r, 3, border_radius=10)
            blit(s, F.mid, fit(F.mid, label, r.w - 40), ACCENT if i == sel else FG,
                 midleft=(x, r.centery))

    def draw_library(self, s, top):
        F = self.fonts
        w, h = s.get_size()
        x = self.margin
        items = self.lib_items()
        sel = self.lib_index(items)
        if self.has_library and not self.games:
            blit(s, F.small, "No games yet. Choose Add a game to add one by its address.",
                 DIM, topleft=(x, top))
            top += int(F.small.get_height() * 1.8)
        row = int(h * 0.078)
        bottom = h - int(h * 0.17) - int(F.small.get_height() * 1.2) * len(self.numbered())
        shown = max(1, (bottom - top) // row)
        if sel < self.lib_first:
            self.lib_first = sel
        elif sel >= self.lib_first + shown:
            self.lib_first = sel - shown + 1
        self.lib_first = max(0, min(self.lib_first, max(0, len(items) - shown)))
        y = top
        for i in range(self.lib_first, min(len(items), self.lib_first + shown)):
            key, rec = items[i]
            r = pygame.Rect(x - 20, y, w - 2 * x + 40, row - 10)
            focused = i == sel
            if key[0] == "add" and i > 0:
                pygame.draw.line(s, PANEL_HI, (x, y - 5), (w - x, y - 5), 2)
            if focused:
                pygame.draw.rect(s, PANEL_HI, r, border_radius=10)
                pygame.draw.rect(s, ACCENT, r, 3, border_radius=10)
            right, tone, frac = "", "dim", None
            if key[0] == "game":
                label = lib.display_name(rec)
                dl = self.downloads.get(key[1])
                right, tone = lib.row_status(rec, dl)
                if lib.state_of(rec, dl) == "downloading":
                    frac, _ = lib.progress(dl)
            elif key[0] == "cart":
                label, right = key[1], "Dev cart"
            elif key[0] == "add":
                label, right = "Add a game", "by its web address"
            else:
                label = "Controllers"
                right = f"{len(self.pads)} connected" if self.pads else "Pair controllers"
            rimg = F.small.render(right, True, TONES[tone])
            rr = rimg.get_rect(midright=(r.right - 24, r.centery))
            s.blit(rimg, rr)
            blit(s, F.mid, fit(F.mid, label, rr.left - x - 30), ACCENT if focused else FG,
                 midleft=(x, r.centery))
            if frac is not None:
                bar = pygame.Rect(x, r.bottom - 2, r.right - 24 - x, 5)  # in the gap below the row
                pygame.draw.rect(s, PANEL, bar, border_radius=3)
                pygame.draw.rect(s, BUSY, (bar.x, bar.y, int(bar.w * frac), bar.h), border_radius=3)
            y += row
        # Arrows when the list runs off either end.
        ax = w - x + 4
        if self.lib_first > 0:
            pygame.draw.polygon(s, DIM, [(ax, top - 18), (ax + 24, top - 18), (ax + 12, top - 32)])
        if self.lib_first + shown < len(items):
            pygame.draw.polygon(s, DIM, [(ax, y + 4), (ax + 24, y + 4), (ax + 12, y + 18)])

    def draw_cover(self, s, rect, gid, name):
        """The placeholder tile: no manifest has a cover yet."""
        spec = lib.cover(gid, name)
        tile = pygame.Surface(rect.size)
        tile.fill(spec["bg"])
        side = rect.w
        sw = max(2, side * spec["stripe_w"] // 256)
        step = sw + max(2, side * spec["gap"] // 256)
        for off in range(-side, 2 * side, step):
            a, b = ((off, side), (off + side, 0)) if spec["slant"] > 0 else ((off, 0), (off + side, side))
            pygame.draw.line(tile, spec["stripe"], a, b, sw)
        font = self.fonts.get(self.fonts.bold, int(side * 0.36))
        blit(tile, font, spec["initials"], FG, center=(side // 2, side // 2))
        s.blit(tile, rect)
        pygame.draw.rect(s, PANEL_HI, rect, 3)

    def draw_game(self, s, top):
        F = self.fonts
        w, h = s.get_size()
        x = self.margin
        rec = self.page_rec or {"id": self.page}
        dl = self.downloads.get(self.page)
        name = lib.display_name(rec)
        by = h - int(h * 0.22)  # the buttons' top; below them only the message line
        line = int(F.small.get_height() * 1.2)

        # Left: a placeholder, since no manifest has a cover yet.
        side = int(h * 0.34)
        cover = pygame.Rect(x, top + 6, side, side)
        self.draw_cover(s, cover, self.page, name)
        blit(s, F.small, fit(F.small, f"Cover: {lib.NOT_PROVIDED}", side), DIM,
             topleft=(x, cover.bottom + 14))

        x2 = cover.right + int(w * 0.03)
        width = w - x - x2
        y = blit(s, F.title, fit(F.title, name, width), FG, topleft=(x2, top - 4)).bottom + 8

        # What state it's in: the most important line on the page.
        tone, sentence, detail, frac = lib.status(rec, dl)
        for text in wrap(F.mid, sentence, width, 2):
            y = blit(s, F.mid, text, TONES[tone], topleft=(x2, y)).bottom
        if detail:
            y = blit(s, F.small, fit(F.small, detail, width), DIM, topleft=(x2, y + 4)).bottom
        if frac is not None:
            bar = pygame.Rect(x2, y + 14, width, int(h * 0.024))
            pygame.draw.rect(s, PANEL, bar, border_radius=bar.h // 2)
            if frac >= 0:
                pygame.draw.rect(s, BUSY, (bar.x, bar.y, max(bar.h, int(bar.w * frac)), bar.h),
                                 border_radius=bar.h // 2)
            else:  # size unknown: a block that sweeps across
                p = (time.monotonic() * 0.6) % 1.0
                pygame.draw.rect(s, BUSY, (bar.x + int((bar.w - bar.w // 5) * p), bar.y,
                                           bar.w // 5, bar.h), border_radius=bar.h // 2)
                # 20 frames a second is smooth enough, and a whole-screen
                # redraw at 60 takes CPU from the download (CPUWeight 20).
                self.redraw_at = time.monotonic() + 0.05
            y = bar.bottom
        y += int(h * 0.03)

        # The manifest's facts. Before the first download none are known,
        # and one line says so instead of four.
        size = lib.size_text(rec, dl)
        rows = [("Creator", lib.NOT_PROVIDED)]
        if lib.known(rec):
            rows += [("Version", lib.version_text(rec)), ("Size", size),
                     ("Players", lib.players_text(rec)), ("Network", lib.network_text(rec))]
        else:
            if size != lib.NOT_KNOWN:
                rows.append(("Size", size))
            rows.append(("Details", "Version, players and network show once it's downloaded."))
        rows += [("Save data", lib.save_text(rec)),
                 ("Description", lib.NOT_PROVIDED),
                 ("Address", rec.get("url") or rec.get("normalized_url") or "")]
        label_w = max(F.small.size(label)[0] for label, _ in rows) + int(w * 0.02)
        for label, value in rows:
            if y + line > by:
                break
            blit(s, F.small, label, DIM, topleft=(x2, y))
            color = DIM if value in (lib.NOT_PROVIDED, lib.NOT_KNOWN) or label == "Details" else FG
            blit(s, F.small, fit(F.small, value, width - label_w), color, topleft=(x2 + label_w, y))
            y += line
        y += line // 3
        for note in lib.notes(rec):
            for text in wrap(F.small, note, width, 2):
                if y + line > by:
                    break
                y = blit(s, F.small, text, ACCENT, topleft=(x2, y)).bottom

        # The buttons, along the bottom.
        acts = self.page_actions()
        sel = self.page_index(acts)
        font = F.mid
        pad, gap = int(w * 0.018), int(w * 0.012)
        if sum(font.size(a[0])[0] + 2 * pad + gap for a in acts) > w - 2 * x:
            font = F.small
        bx, bh = x, int(h * 0.07)
        for i, (label, _) in enumerate(acts):
            r = pygame.Rect(bx, by, font.size(label)[0] + 2 * pad, bh)
            focused = i == sel
            pygame.draw.rect(s, ACCENT if focused else PANEL, r, border_radius=12)
            blit(s, font, label, BG if focused else FG, center=r.center)
            bx = r.right + gap

    def draw_add(self, s, top):
        F = self.fonts
        kb = self.kb
        w, h = s.get_size()
        x = self.margin
        y = blit(s, F.big, "Add a game", FG, topleft=(x, top - 4)).bottom + 4
        blit(s, F.small, "Type the address of a .cmx file. A keyboard works too, and Ctrl+V pastes.",
             DIM, topleft=(x, y))
        y += int(F.small.get_height() * 1.5)

        # The field, scrolled so the caret is always in sight.
        field = pygame.Rect(x, y, w - 2 * x, int(h * 0.085))
        on_field = kb.row == osk.FIELD
        pygame.draw.rect(s, PANEL, field, border_radius=10)
        pygame.draw.rect(s, ACCENT if on_field else DIM, field, 4 if on_field else 2, border_radius=10)
        inner = field.inflate(-80, 0)  # room for "…" at either end
        widths = [F.width(c) for c in kb.text]
        start, end = osk.view(widths, kb.cursor, inner.w - 6, self.kb_scroll)
        self.kb_scroll = start
        blit(s, F.mono, kb.text[start:end], FG, midleft=(inner.x, field.centery))
        cx = inner.x + sum(widths[start:kb.cursor])
        ch = F.mono.get_height()
        pygame.draw.rect(s, ACCENT, (cx - 1, field.centery - ch // 2, 4, ch))
        if start > 0:
            blit(s, F.small, "…", DIM, midright=(inner.x - 6, field.centery))
        if end < len(kb.text):
            blit(s, F.small, "…", DIM, midleft=(inner.right + 6, field.centery))
        y = field.bottom + 10

        # One line under the field: what went wrong, or what's happening.
        if self.add_pending:
            blit(s, F.small, "Adding...", BUSY, topleft=(x, y))
        elif self.add_error:
            blit(s, F.small, fit(F.small, self.add_error, w - 2 * x), WARN, topleft=(x, y))
        elif kb.shift:
            blit(s, F.small, "Shift is on: letters are capitals.", ACCENT, topleft=(x, y))
        elif self.add_restored and not (kb.inputs or kb.typed or kb.pasted):
            blit(s, F.small, "This is what you typed last time. Clear starts over.", DIM, topleft=(x, y))
        y += int(F.small.get_height() * 1.5)

        # The grid.
        gap = int(w * 0.006)
        unit = (w - 2 * x - (osk.COLS - 1) * gap) / osk.COLS
        kh = int((h * 0.955 - F.small.get_height() * 1.6 - y) / len(osk.LAYOUT)) - gap
        focus = kb.focused()
        for r, keys in enumerate(osk.LAYOUT):
            ky = y + r * (kh + gap)
            for k in keys:
                rect = pygame.Rect(int(x + k.col * (unit + gap)), ky,
                                   int(k.span * unit + (k.span - 1) * gap), kh)
                fill, color = PANEL, FG
                if k.action == osk.DONE:
                    fill = PRIMARY
                if k is focus:
                    fill, color = ACCENT, BG
                pygame.draw.rect(s, fill, rect, border_radius=8)
                if k.action == osk.SHIFT and kb.shift:
                    pygame.draw.rect(s, ACCENT, rect, 4, border_radius=8)
                    if k is not focus:
                        color = ACCENT
                cap = k.caption(kb.shift)
                font = F.mid if len(cap) == 1 else F.small
                blit(s, font, fit(font, cap, rect.w - 8), color, center=rect.center)

    def draw_dialog(self, s, title, body, buttons, color, focus=None):
        """A yes/no question: A's answer in the dialog's color, B's plain.
        With focus (0 or 1), two buttons, the focused one lit, and A presses
        it: Restart and Shut down's confirm, which opens on Cancel."""
        F = self.fonts
        w, h = s.get_size()
        shade = pygame.Surface((w, h), pygame.SRCALPHA)
        shade.fill((0, 0, 0, 150))
        s.blit(shade, (0, 0))
        box = pygame.Rect(0, 0, int(w * 0.64), int(h * 0.28))
        box.center = (w // 2, h // 2)
        pygame.draw.rect(s, PANEL, box, border_radius=16)
        pygame.draw.rect(s, color, box, 3, border_radius=16)
        y = box.y + int(h * 0.04)
        for line in wrap(F.big, title, box.w - 80, 2):
            y = blit(s, F.big, line, FG, midtop=(box.centerx, y)).bottom
        if body:
            y += 10
            for line in wrap(F.small, body, box.w - 80, 2):
                y = blit(s, F.small, line, DIM, midtop=(box.centerx, y)).bottom
        if focus is None:
            # A's answer in the dialog's color, B's plain.
            yes, no = (F.mid.render(t, True, c) for t, c in zip(buttons, (color, FG)))
        else:
            yes, no = (F.mid.render(t, True, ACCENT if i == focus else FG) for i, t in enumerate(buttons))
        gap = int(w * 0.05)
        left = box.centerx - (yes.get_width() + gap + no.get_width()) // 2
        base = box.bottom - int(h * 0.035)
        rects = [yes.get_rect(bottomleft=(left, base)), no.get_rect(bottomleft=(left + yes.get_width() + gap, base))]
        if focus is not None:
            pygame.draw.rect(s, PANEL_HI, rects[focus].inflate(30, 14), border_radius=10)
            pygame.draw.rect(s, ACCENT, rects[focus].inflate(30, 14), 3, border_radius=10)
            blit(s, F.small, self.hint_text([("A", "select"), ("B", "cancel")]), DIM,
                 midtop=(box.centerx, box.bottom + 12))
        s.blit(yes, rects[0])
        s.blit(no, rects[1])

    def draw_confirm(self, s):
        title, body, yes = lib.CONFIRM[self.confirm["cmd"]]
        self.draw_dialog(s, title.format(name=self.confirm["name"]), body,
                         (f"{self.glyph('A')}: {yes.lower()}", f"{self.glyph('B')}: cancel"), WARN)

    # ── main loop ──
    def setup(self):
        # Only what's drawn with. pygame.init() would also open an audio
        # stream that runs all the time, and the joystick subsystem, which
        # couchmix-input has.
        pygame.display.init()
        pygame.font.init()
        flags = 0 if self.args.windowed else pygame.FULLSCREEN
        size = tuple(int(v) for v in self.args.size.split("x")) if self.args.windowed else (0, 0)
        self.surface = pygame.display.set_mode(size, flags)
        pygame.display.set_caption("Couchmix")
        pygame.mouse.set_visible(False)
        pygame.key.stop_text_input()  # only the keyboard screen takes text
        self.fonts = Fonts(self.surface.get_height())
        self.log("launcher_start", size=self.surface.get_size(), driver=pygame.display.get_driver())
        self.clock = pygame.time.Clock()

    def tick(self):
        """One pass of the loop. Returns False to quit."""
        running = True
        for ev in pygame.event.get():
            running = self.handle_pygame(ev) and running
        now = time.monotonic()
        for action in self.repeater.due(now):
            self.press(action, "repeat")
            self.dirty = True
        while True:
            try:
                msg = self.input_inbox.get_nowait()
            except queue.Empty:
                break
            self.handle_input(msg)
            if msg.get("event") != "release":  # nothing acts on a release
                self.dirty = True
        while True:
            try:
                self.handle_bt(self.bt_inbox.get_nowait())
                self.dirty = True
            except queue.Empty:
                break
        if now - self.power_scanned > 3.0:  # one plugged in later
            self.power_scanned = now
            self.power.rescan()
        if self.power.pressed():
            self.power_pressed("button")
            self.dirty = True
        while True:
            try:
                self.handle_system(self.system_inbox.get_nowait())
                self.dirty = True
            except queue.Empty:
                break
        if self.pair_retry_at is not None and now >= self.pair_retry_at:
            self.sync_pairing()
            self.dirty = True
        if self.check_no_pad():
            self.dirty = True
        while True:
            try:
                self.handle_msg(self.inbox.get_nowait())
                self.dirty = True
            except queue.Empty:
                break
        if self.check_add_timeout():
            self.dirty = True
        # Once a second for the clock-driven bits ("2 minutes ago", toasts),
        # and sooner when something animates.
        if now - self.last_draw > 1.0 or (self.redraw_at and now >= self.redraw_at):
            self.redraw_at = None
            self.dirty = True
        # Draw only when something changed, and never while a game is in
        # front: a hidden launcher redrawing 1080p at 60fps cost games on
        # the Pi 5 two thirds of their frame rate (a Godot cart went from
        # 27 fps to 9). Home doesn't wait for this loop: couchmix-input
        # sends it to the supervisor.
        if self.state in ("running", "launching"):
            self.pending_paint = None
            self.dirty = False
        elif self.dirty:
            self.dirty = False
            self.last_draw = now
            self.draw(self.surface)
            pygame.display.flip()
            if self.pending_paint:
                self.log("painted", state=self.pending_paint)
                self.pending_paint = None
        return running

    def run(self):
        self.setup()
        while self.tick():
            self.clock.tick(60)


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--bt-socket", default=os.path.join(rt, "couchmix-bt.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--system-socket", default=os.path.join(rt, "couchmix-system.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--windowed", action="store_true")
    p.add_argument("--size", default="1280x720", help="window size with --windowed")
    Launcher(p.parse_args()).run()


if __name__ == "__main__":
    main()
