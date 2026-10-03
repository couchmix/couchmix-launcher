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
pairing. Over them: a confirm dialog (uninstall, remove, clear save) or a
BlueZ prompt. While a game is paused the Home menu is the screen, over the
game. look() says which of these the window shows: "content", "menu", or
"clear" (nothing, while a game is starting or in front).

A pad couchmix-bt paired by itself (it watches for pads in pairing mode
while the library is up) gets a pop-up over the screens: press A on it to
keep it. The pop-up isn't a dialog. Every other pad still drives the
screen, except that B on any pad dismisses it, and the new pad's own
presses go to it alone: its A is couchmix-bt's to hear, through
couchmix-input, and mustn't also choose whatever has focus.
"""

import functools
import math
import time

from . import library_ui as lib
from . import osk

GAME_FRONT = ("launching", "running")
STATE_WAIT_S = 1.5  # show the library without a supervisor after this
AUTO_PAIR_AFTER_S = 20.0  # first boot: no controller paired or plugged in by then
PAIR_TIMEOUT_S = 120
ADD_TIMEOUT_S = 10.0  # no reply to "add" by then: say so
TOAST_QUEUE = 4  # toasts waiting beyond this drop the oldest
COLS = 5  # the library grid's columns (qml/Library.qml lays out the same)
NOT_ANSWERING = "The console isn't answering. Try again in a moment."

REASONS = {
    "hang": "stopped responding",
    "launch_timeout": "took too long to start",
    "oom": "ran out of memory",
    "trap": "crashed",
    "crashed": "crashed",
    "load_failed": "could not be loaded",
    "force_quit": "was force quit",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "is not a valid cartridge",
    "cart_too_large": "is too large",
    "memory_over_budget": "needs more memory than this console allows",
    "repeated_failures": "keeps failing, so it was blocked",
    "abi_unsupported": "was made for a newer version of wasmcart than this console runs",
    "save_too_large": "wants more save space than this console allows",
    "save_invalid": "describes its save data wrongly, so it can't run safely",
    "not_installed": "isn't installed",
    "cart_changed": "changed on disk since it was installed, so it wasn't started",
    "unplayable": "can't be played on this console",
    "disk_error": "couldn't be started: the console couldn't read its storage",
}

MENU = [("Resume", "resume"), ("Quit to library", "quit"), ("Force quit", "force_quit")]

HINTS = {
    "library": [("A", "Select")],
    "game": [("A", "Select"), ("B", "Back")],
    "add": [("A", "Type"), ("Y", "Shift"), ("X", "Delete"), ("LB/RB", "Move cursor"),
            ("Start", "Add"), ("B", "Cancel")],
    "controllers": [("A", "Select"), ("B", "Back")],
    "pairing": [("B", "Stop")],
    "menu": [("A", "Select"), ("B", "Resume")],
    "dialog": [("A", "Yes"), ("B", "No")],
}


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


class Console:
    def __init__(self, sup, inp, bt, log, timer, clock=time.monotonic):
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
        self.resume_pending = False  # Resume chosen: clear until the game is in front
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
        self.confirm = None  # {"cmd", "id", "name"} while asking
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
        self.toasts_said = []  # every toast, for tests and the log
        self.quiet = set()  # toasts drawn quietly: news, but nothing to act on
        self.save_warnings = {}  # game or cart -> its "Couldn't save" toast, until a save works
        timer(STATE_WAIT_S, self.state_timeout)
        timer(AUTO_PAIR_AFTER_S, self.check_auto_pair)

    # ── small helpers ──
    def say(self, text, quiet=False):
        text = safe(text, 300)
        self.toasts_said.append(text)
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
        if not self.state_known or self.state in GAME_FRONT:
            return "clear"
        if self.state == "paused":
            return "clear" if self.resume_pending else "menu"
        if self.launch_cmd or self.launch_waiting:
            return "clear"
        return "content"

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
        if action == "home":  # from the keyboard or the power button
            self.log("home_press", source=source, state=self.state)
            if self.state in GAME_FRONT:
                self.sup.send(cmd="home")
            elif self.state == "paused":
                self.menu_choose("resume", source)
            return
        # The game owns every other input while it is in front, and nothing
        # is on screen while a launch is under way.
        if self.state in GAME_FRONT or self.look() == "clear":
            return
        if self.prompt:
            if action in ("confirm", "back"):
                accept = action == "confirm"
                self.log("prompt_answer", id=self.prompt.get("id"), accept=accept)
                self.bt.send(cmd="answer", id=self.prompt.get("id"), accept=accept)
                self.prompt = None
            return
        if self.new_pad_shown():
            if action == "back":
                return self.dismiss_new_pad(source)
            if key is not None and key == self.new_pad["key"]:
                return  # the new pad's: couchmix-bt hears its A itself
        if self.state == "paused":
            return self.press_menu(action, source)
        if self.confirm:
            return self.press_confirm(action)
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
            elif action:
                self.press(action, f"pad{slot}", string(msg.get("key")))

    def on_input_down(self):
        self.pads = []
        self.pads_seen = False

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
        if cmd == "resume":
            self.log("resume_press", source=source)
            # Clear at once: the game is in front again before the next frame.
            self.resume_pending = True
        self.log("menu", cmd=cmd)
        if not self.sup.send(cmd=cmd, t=self.clock()):
            self.resume_pending = False
            self.say(NOT_ANSWERING)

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
        elif action == "confirm":
            key = items[i][0]
            if key[0] == "game":
                self.open_game(key[1])
            elif key[0] == "cart":
                self.log("launch_press", cart=key[1])
                self.play({"cmd": "launch", "cart": key[1]})
            elif key[0] == "add":
                self.open_add()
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
        elif cmd == "play":
            self.log("play_press", id=gid, anyway=gid in self.blocked)
            if gid in self.blocked:
                self.blocked.discard(gid)
                self.sup.send(cmd="reset_failures", game=gid)
            self.play({"cmd": "launch", "game": gid})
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

    def press_confirm(self, action):
        c = self.confirm
        if action == "confirm":
            self.log(c["cmd"] + "_press", id=c["id"])  # uninstall_press, remove_press, ...
            if not self.send_game_cmd(c["cmd"], c["id"]):
                self.say(NOT_ANSWERING)
            self.confirm = None
        elif action == "back":
            self.log("confirm_cancel", cmd=c["cmd"], id=c["id"])
            self.confirm = None

    # ── launching ──
    def play(self, cmd):
        """Clear the window, then launch: backend.py sends it once a clear
        frame is out (send_launch), so a later Home raises an empty window
        over the game, not a stale library."""
        if not self.sup.up:
            self.say(NOT_ANSWERING)
            return
        self.launch_cmd = cmd
        self.log("play", **{k: v for k, v in cmd.items() if k != "cmd"})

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
        self.state = state
        self.state_known = True
        self.cart = msg.get("cart")
        self.game = msg.get("game")
        if state != "paused" or old != "paused":
            # A Resume asked for under an earlier pause is no answer to this one.
            self.resume_pending = False
        if state != "paused":
            self.menu_notice = None
        if state != "idle":
            self.launch_cmd = None
            self.launch_waiting = False
        elif event:
            self.launch_waiting = False  # it started and ended, or never started
        if state == "paused" and old != "paused":
            self.menu_sel = 0
        if event:
            self.log("state", state=state)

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
        elif ev == "download":
            self.on_download(msg)
        elif ev == "library_changed":
            self.refresh_library()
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
        elif rt in ("download", "cancel_download", "uninstall", "remove", "clear_save"):
            self.on_done(msg)
        elif rt in ("home", "resume") and not msg.get("ok"):
            # A race with couchmix-input, which sends these too: nothing for
            # the player to act on. A refused Resume leaves the game paused,
            # so the menu comes back.
            self.log("command_refused", cmd=rt, error=msg.get("error"))
            if rt == "resume":
                self.resume_pending = False
        elif rt == "launch" and not msg.get("ok"):
            self.launch_failed()
            if msg.get("reason"):
                # A refusal with a reason was broadcast as "rejected" first,
                # and that says it better than the bare detail would.
                self.log("launch_refused", reason=msg.get("reason"), detail=msg.get("detail"))
            else:
                self.say(safe(msg.get("detail") or msg.get("error") or "That game didn't start.", 200))
        elif rt and not msg.get("ok") and rt not in ("library", "set_pads", "set_pause_mode", "mark",
                                                     "reset_failures"):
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
                self.games[i] = {**g, **{k: rec[k] for k in ("state", "name", "has_save", "size")
                                          if k in rec}}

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
            else:
                n = len(self.numbered())
                t.update(name="Controllers", status=f"{n} connected" if n else "Pair a controller",
                         tone="ok" if n else "dim")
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
        if self.confirm and self.state == "idle":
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

    def menu_view(self):
        return {"name": safe(self.title_of({"game": self.game, "cart": self.cart}), 120),
                "items": [m[0] for m in MENU], "focus": self.menu_sel, "notice": self.menu_notice or ""}

    def hints(self):
        if self.prompt or (self.confirm and self.state == "idle"):
            return HINTS["dialog"]
        if self.state == "paused":
            return HINTS["menu"]
        if self.screen == "pairing" and not self.pairing:
            return [("B", "Back")]
        return HINTS.get(self.screen, [])
