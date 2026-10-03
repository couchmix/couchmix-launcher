#!/usr/bin/env python3
"""Couchmix launcher, slice B (milestone 004): Qt Quick from PySide6.

The milestone's shared slice: a library of twelve covers, a game page, the
URL keyboard, the Home menu over a paused game, a toast and an always-on
attract animation. QML (qml/) draws all of it; this file talks to the
sockets and keeps the books. Pads come from couchmix-input as positional
presses, which go to QML's dispatch() as actions, never through Qt's key
handling. The supervisor does the rest, exactly as for the stand-in
launcher: library and list, launch, home, resume, quit, force_quit.

Three things matter more than the screens:

- Nothing is drawn while a game is in front (supervisor state launching or
  running). labwc never tells a covered client to stop, so the launcher
  closes a gate: an event filter swallows the window's update requests and
  exposes (Qt Wayland sends an expose on every configure, e.g. losing
  focus), and every animation in QML pauses on backend.frozen. The gate
  opens on the state change to paused or idle, and the next frame follows.
  Frames swapped while it was closed are logged as hidden_frame (there
  should be none).
- Before a launch, one frame clears the window, so a later Home raises an
  empty (transparent) launcher over the paused game rather than a stale
  library. The window has an alpha channel: the Home menu dims the game
  under it.
- Timing comes from the render thread: afterSynchronizing marks which
  frame carries a state change, frameSwapped logs it as painted. No Python
  may block the GUI thread while holding the GIL, or the render thread's
  Python callbacks deadlock; that's why the gate is an event filter and
  not an event() override.

Until the supervisor says what's in front (or 1.5 s pass), the window is
clear: a launcher restarted under a game draws nothing over it, and hands
focus back to the game with wlrctl, as the supervisor would.

Logs to <results>/launcher.jsonl in the stand-in's format, CLOCK_MONOTONIC:
launcher_start, first_frame (any frame: it maps the window), first_content
(the first with the library on it), state {swaps}, painted {state} (the
first frame after a state change, which the bench's home_resume reads),
focus_moved, screen, pad_button, home_press, resume_press, focus_gained/lost,
launch_sent, refocus_game, hidden_frame, and frames {n, p50_ms, p95_ms,
p99_ms, max_ms, dropped, hitches, ui_*, anims} every 3 s while anything
animates (ui_* leaves out stretches where only the attract loop moved).
Frame times are swap to swap, not presentation.

Keyboard, for development: arrows, Enter, Escape, Backspace (x), Page
Up/Down (lb/rb), F1 or Home (Home), F2 (y: shift), F3 (start); on the URL
keyboard, typing and Ctrl+V go into the field.
"""

import argparse
import json
import os
import signal
import sys
import threading
import time
import zlib

STARTED = time.monotonic()  # before Qt loads
HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
# No client-side title bar, ever: labwc's rule turns server decorations off.
os.environ.setdefault("QT_WAYLAND_DISABLE_WINDOWDECORATION", "1")
sys.path.insert(0, os.path.join(HERE, "..", "..", "launcher"))

import library_ui as lib  # noqa: E402
import osk  # noqa: E402

from PySide6.QtCore import (QAbstractListModel, QByteArray, QEvent, QModelIndex,  # noqa: E402
                            QObject, QProcess, QSize, QTimer, QUrl, Qt, Property, Signal, Slot)
from PySide6.QtGui import (QColor, QExposeEvent, QGuiApplication, QRegion,  # noqa: E402
                           QResizeEvent, QSurfaceFormat)
from PySide6.QtNetwork import QLocalSocket  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402

APP_ID = "couchmix-launcher"  # the labwc rule and the supervisor's wlrctl focus match it
GAME_FRONT = ("launching", "running")
TOTAL_TILES = 12  # the slice's library: padded with demo tiles up to this
FRAMES_EVERY_S = 3.0
LAUNCH_FALLBACK_MS = 150  # send launch even if the clearing frame never comes
STATE_WAIT_MS = 1500  # show the library without a supervisor after this
NOT_ANSWERING = "The console isn't answering. Try again in a moment."

# Covers in assets/covers, in order, with the name a demo tile gets and the
# first lines of its page.
THEMES = [
    ("starfall", "Starfall", "Catch falling stars before they reach the hills, and chain them into constellations for big scores."),
    ("tidepool", "Tidepool", "Guide a school of tiny fish through rippling pools, collecting bubbles and dodging the tide."),
    ("ember-run", "Ember Run", "Race along a sunset ridge, leaping the gaps and keeping your ember lit until nightfall."),
    ("hexfield", "Hexfield", "Claim hexagons faster than your rivals in a glowing arena that rewires itself every round."),
    ("petal-drift", "Petal Drift", "Ride the spring breeze as a single petal, weaving between blossoms in a gentle co-op glide."),
    ("neon-grid", "Neon Grid", "A retro racer down an endless neon highway, timed to a pulsing synth soundtrack."),
    ("canopy", "Canopy", "Climb the forest at dusk, following fireflies to hidden nests high in the trees."),
    ("dune-sea", "Dune Sea", "Surf the dunes on a sand sled, carving long lines and catching air off the crests."),
    ("glacier", "Glacier", "Crack and slide shards of ice to open a path home for your penguin crew."),
    ("orbital", "Orbital", "Slingshot between planets, using gravity to reach the ringed giant at the edge of the system."),
    ("pixel-pals", "Pixel Pals", "Party games starring a gang of chunky pixel creatures, built for four players and a lot of shouting."),
    ("rainfall", "Rainfall", "A quiet city puzzler: route the rain over rooftops and through gutters until every window glows."),
]

BODY = """{name} is made for the couch. Pick up any controller and you're in: the console numbers players in the order their controllers connect, and the game reads them straight from the console, so there's nothing to set up. Up to four people can play at once, and anyone can drop out without stopping the others.

Every run is short. A round lasts a few minutes, which makes it easy to hand the controller over or try one more time before dinner. The rules are simple to learn and slow to master: you'll have the basics in the first minute, then spend weeks finding better routes, tighter timing and new ways to help or hinder your friends.

Progress saves on its own. Press Home and the game stops exactly where it is; Resume picks it up on the very next frame. Quit to the library whenever you like, and the next time you start {name} it will be waiting where you left it, with every unlock and high score kept.

The game runs entirely on this console. It needs no account, shows no ads, and talks only to the network addresses listed for it, if any. Text is sized to be read from across the room, and every screen works with a controller alone.

Controls: move with the left stick or the d-pad, A to jump or choose, B to go back, X and Y for each game's special moves. On a controller without a Home button, hold Start for two seconds to open the console's menu. If a controller runs out of battery in the middle of a round, the game pauses and waits: plug it in or pair another, then choose Resume to carry on."""

REASONS = {
    "hang": "stopped responding", "launch_timeout": "took too long to start",
    "oom": "ran out of memory", "trap": "crashed", "crashed": "crashed",
    "load_failed": "could not be loaded", "force_quit": "was force quit",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "is not a valid cartridge", "cart_too_large": "is too large",
    "memory_over_budget": "needs more memory than this console allows",
    "repeated_failures": "keeps failing, so it was blocked",
    "not_installed": "isn't installed", "unplayable": "can't be played on this console",
}


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def pretty_cart(name):
    stem = name[:-5] if name.endswith(".wasc") else name
    return " ".join(w.capitalize() for w in stem.replace("-", "_").split("_") if w) or name


class Log:
    """launcher.jsonl. Written from the GUI and render threads."""

    def __init__(self, results):
        os.makedirs(results, exist_ok=True)
        self.f = open(os.path.join(results, "launcher.jsonl"), "a", buffering=1)
        self.lock = threading.Lock()

    def __call__(self, kind, t=None, **fields):
        line = json.dumps({"t": time.monotonic() if t is None else t, "kind": kind, **fields}) + "\n"
        with self.lock:
            self.f.write(line)


class LineSocket(QObject):
    """JSON lines over a Unix socket, reconnecting every half second."""

    def __init__(self, path, on_message, on_up=None, on_down=None):
        super().__init__()
        self.path = path
        self.on_message, self.on_up, self.on_down = on_message, on_up, on_down
        self.up = False
        self.buf = b""
        self.sock = QLocalSocket(self)
        self.sock.connected.connect(self._connected)
        self.sock.disconnected.connect(self._disconnected)
        self.sock.readyRead.connect(self._read)
        self.sock.errorOccurred.connect(self._error)
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.setInterval(500)
        self.retry.timeout.connect(self._connect)
        # From the event loop: connecting can call on_up at once, before the
        # owner has kept a reference to this object.
        QTimer.singleShot(0, self._connect)

    def _connect(self):
        if self.sock.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            self.sock.connectToServer(self.path)

    def _connected(self):
        self.up = True
        self.buf = b""
        if self.on_up:
            self.on_up()

    def _disconnected(self):
        was, self.up = self.up, False
        if was and self.on_down:
            self.on_down()
        self.retry.start()

    def _error(self, _err):
        if self.sock.state() == QLocalSocket.LocalSocketState.UnconnectedState and not self.up:
            self.retry.start()

    def _read(self):
        self.buf += bytes(self.sock.readAll().data())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict):
                self.on_message(msg)

    def send(self, **msg):
        if not self.up:
            return False
        msg.setdefault("t", time.monotonic())
        self.sock.write((json.dumps(msg) + "\n").encode())
        self.sock.flush()
        return True


class Tiles(QAbstractListModel):
    """The library grid, for QML's Repeater. A reset only when the set of
    tiles changes, so focus and animations survive status updates."""

    ROLES = ("key", "kind", "name", "cover", "status", "tone")

    def __init__(self):
        super().__init__()
        self.rows = []
        self.roles = {Qt.UserRole + i: QByteArray(r.encode()) for i, r in enumerate(self.ROLES)}

    def roleNames(self):
        return self.roles

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        name = self.ROLES[role - Qt.UserRole] if Qt.UserRole <= role < Qt.UserRole + len(self.ROLES) else None
        return self.rows[index.row()].get(name, "") if name else None

    def set_rows(self, rows):
        if [r["key"] for r in rows] != [r["key"] for r in self.rows]:
            self.beginResetModel()
            self.rows = rows
            self.endResetModel()
            return True
        for i, (old, new) in enumerate(zip(self.rows, rows)):
            if old != new:
                self.rows[i] = new
                self.dataChanged.emit(self.index(i), self.index(i))
        return False


class Gate(QObject):
    """Closed while a game is in front: the window gets no update requests,
    exposes or resizes, so Qt renders nothing. Also turns the keyboard
    into actions."""

    HELD = (QEvent.Type.UpdateRequest, QEvent.Type.Expose, QEvent.Type.Resize)

    def __init__(self, view, backend):
        super().__init__()
        self.view, self.backend = view, backend
        self.closed = False
        self.held = set()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.KeyPress:
            return self.backend.key(ev)
        if t in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.backend.log("focus_gained" if t == QEvent.Type.FocusIn else "focus_lost",
                             state=self.backend.state_)
        if self.closed and t in self.HELD:
            self.held.add(t)
            return True
        return False

    def close(self):
        self.closed = True

    def open(self):
        """Replay what was held, posted rather than sent: a synchronous
        expose would block this thread on the render thread with the GIL
        held."""
        self.closed = False
        if QEvent.Type.Resize in self.held:
            QGuiApplication.postEvent(self.view, QResizeEvent(self.view.size(), QSize()))
        if QEvent.Type.Expose in self.held:
            region = QRegion(0, 0, self.view.width(), self.view.height()) if self.view.isExposed() else QRegion()
            QGuiApplication.postEvent(self.view, QExposeEvent(region))
        self.held.clear()
        self.view.update()


class Frames:
    """Frame bookkeeping on the render thread (the GUI thread is blocked in
    sync when synced() runs, so reading the backend's fields is safe)."""

    def __init__(self, backend, log, period):
        self.b, self.log = backend, log
        self.period = period
        self.main_ident = threading.get_ident()
        self.first = True
        self.content = False
        self.count = 0  # frames swapped, ever
        self.sync_frozen = False
        self.sync_anims = False
        self.sync_look = None
        self.paint = None
        self.restart = False  # set by the GUI thread when the gate opens
        self.last = None
        self.prev_anims = self.sync_anims = False
        self.prev_ui = self.sync_ui = False
        self.window_start = None
        self.dts = []
        self.ui_dts = []  # intervals while something besides the attract loop moved
        self.names = set()

    def synced(self):
        b = self.b
        self.sync_frozen = b.gate.closed
        self.sync_look = b.look_
        self.sync_anims = bool(b.anims)
        self.sync_ui = any(n != "attract" for n in b.anims)
        self.names.update(b.anims)
        if self.restart:
            # The gap since the last frame was the game's time in front.
            self.restart = False
            self.prev_anims = self.prev_ui = False
        if b.pending_paint is not None:
            self.paint = b.pending_paint
            b.pending_paint = None

    def swapped(self):
        t = time.monotonic()
        self.count += 1
        if self.first:
            self.first = False
            self.log("first_frame", t=t, since_start_s=round(t - self.b.started, 3),
                     render_thread=threading.get_ident() != self.main_ident)
            self.b.firstFrame.emit()
        if not self.content and self.sync_look == "content":
            # The first frame with the library (or a page) on it.
            self.content = True
            self.log("first_content", t=t, since_start_s=round(t - self.b.started, 3))
        if self.sync_frozen:
            self.log("hidden_frame", t=t, state=self.b.state_, swaps=self.count)
        if self.paint is not None:
            self.log("painted", t=t, state=self.paint)
            self.paint = None
        if self.sync_look == "clear" and self.b.launch_cmd:
            self.b.cleared.emit()
        if self.last is not None and self.prev_anims and self.sync_anims:
            self.dts.append(t - self.last)
            if self.prev_ui and self.sync_ui:
                self.ui_dts.append(t - self.last)
            if self.window_start is None:
                self.window_start = self.last
        self.prev_anims, self.prev_ui = self.sync_anims, self.sync_ui
        self.last = t
        if self.window_start is not None and t - self.window_start >= FRAMES_EVERY_S:
            self.flush(t)

    def dropped(self, dts):
        """Refreshes missed: an unbroken stretch of n frames over time T
        should have been T / period frames. Counts a steady 20 ms cadence
        on a 16.7 ms display too, which a per-frame threshold wouldn't."""
        return max(0, round(sum(dts) / self.period) - len(dts))

    def hitches(self, dts):
        return sum(1 for dt in dts if dt > 1.5 * self.period)

    def flush(self, t):
        dts, self.dts = self.dts, []
        ui, self.ui_dts = self.ui_dts, []
        names, self.names = self.names, set()
        self.window_start = None
        if not dts:
            return
        ms = lambda v: round(v * 1000, 2) if v is not None else None  # noqa: E731
        self.log("frames", t=t, n=len(dts), p50_ms=ms(pct(dts, 50)), p95_ms=ms(pct(dts, 95)),
                 p99_ms=ms(pct(dts, 99)), max_ms=ms(max(dts)), dropped=self.dropped(dts),
                 hitches=self.hitches(dts), ui_n=len(ui), ui_p95_ms=ms(pct(ui, 95)),
                 ui_max_ms=ms(max(ui) if ui else None), ui_dropped=self.dropped(ui),
                 period_ms=ms(self.period), anims=sorted(names))


class Backend(QObject):
    action = Signal(str)
    toast = Signal(str)
    showPage = Signal()
    showLibrary = Signal()
    firstFrame = Signal()
    cleared = Signal()  # a frame with nothing on it was swapped

    stateChanged = Signal()
    lookChanged = Signal()
    frozenChanged = Signal()
    infoChanged = Signal()
    pageChanged = Signal()
    kbChanged = Signal()

    def __init__(self, args, log):
        super().__init__()
        self.args, self.log = args, log
        self.started = STARTED
        self.view = None
        self.gate = None
        self.frames = None
        self.state_ = ""
        # Nothing on screen until the supervisor says what's in front: a
        # launcher restarted under a game mustn't paint the library over it.
        self.state_known = False
        self.look_ = "clear"
        self.frozen_ = False
        self.first_done = False
        self.content_shown = False
        self.refocused = False
        self.pending_paint = None
        self.launch_cmd = None  # waiting for the clearing frame
        self.launch_waiting = False  # sent, waiting for the state to change
        self.resume_pending = False
        self.game_name = ""
        self.screen = "library"
        self.anims = {}
        # Supervisor data.
        self.has_library = None
        self.games = []
        self.recs = {}
        self.downloads = {}
        self.carts = []
        self.pads = []
        self.tiles = Tiles()
        self.page_key = None
        self.page_ = {}
        self.kb = osk.Keyboard()
        self.kb_draft = None
        self.kb_error = ""
        self.kb_busy = False
        self.launch_timer = QTimer(self)
        self.launch_timer.setSingleShot(True)
        self.launch_timer.timeout.connect(self.send_launch)
        self.cleared.connect(self.send_launch, Qt.QueuedConnection)
        self.firstFrame.connect(self.on_first_frame, Qt.QueuedConnection)
        # No supervisor by then: show the library anyway, saying so.
        QTimer.singleShot(STATE_WAIT_MS, self.state_timeout)
        self.rebuild_tiles()
        self.sup = LineSocket(args.socket, self.on_sup, self.on_sup_up, self.on_sup_down)
        self.input = LineSocket(args.input_socket, self.on_input, None, self.on_input_down)

    # ── properties for QML ──
    def _get_state(self):
        return self.state_

    def _get_look(self):
        return self.look_

    def _get_frozen(self):
        return self.frozen_

    def _get_game_name(self):
        return self.game_name

    def _get_pads_text(self):
        n = len([p for p in self.pads if isinstance(p.get("slot"), int)])
        if not self.input.up:
            return "Controllers: not connected"
        return "No controllers" if n == 0 else f"{n} controller" + ("s" if n != 1 else "")

    def _get_connected(self):
        return self.sup.up

    def _get_tiles(self):
        return self.tiles

    def _get_page(self):
        return self.page_

    def _get_kb_layout(self):
        out = []
        for r, row in enumerate(osk.LAYOUT):
            for k in row:
                out.append({"row": r, "col": k.col, "span": k.span, "label": k.label,
                            "upper": k.caption(True), "action": k.action or ""})
        return out

    def _get_kb_text(self):
        return self.kb.text

    def _get_kb_cursor(self):
        return self.kb.cursor

    def _get_kb_shift(self):
        return self.kb.shift

    def _get_kb_focus(self):
        k = self.kb.focused()
        if k is None:
            return {"row": -1, "col": 0, "span": osk.COLS}
        return {"row": self.kb.row, "col": k.col, "span": k.span}

    def _get_kb_note(self):
        if self.kb_busy:
            return "Adding..."
        return self.kb_error or "A types a key, Y shift, X delete, LB/RB move the caret, Start adds the game."

    state = Property(str, _get_state, notify=stateChanged)
    look = Property(str, _get_look, notify=lookChanged)
    frozen = Property(bool, _get_frozen, notify=frozenChanged)
    gameName = Property(str, _get_game_name, notify=stateChanged)
    padsText = Property(str, _get_pads_text, notify=infoChanged)
    connected = Property(bool, _get_connected, notify=infoChanged)
    tilesModel = Property(QObject, _get_tiles, constant=True)
    page = Property("QVariantMap", _get_page, notify=pageChanged)
    kbLayout = Property("QVariantList", _get_kb_layout, constant=True)
    kbText = Property(str, _get_kb_text, notify=kbChanged)
    kbCursor = Property(int, _get_kb_cursor, notify=kbChanged)
    kbShift = Property(bool, _get_kb_shift, notify=kbChanged)
    kbFocus = Property("QVariantMap", _get_kb_focus, notify=kbChanged)
    kbNote = Property(str, _get_kb_note, notify=kbChanged)

    # ── state, look and the gate ──
    def apply(self):
        """Work out the look and the gate from the state."""
        if not self.state_known or self.state_ in GAME_FRONT:
            look = "clear"
        elif self.state_ == "paused":
            look = "clear" if self.resume_pending else "menu"
        elif self.launch_cmd or self.launch_waiting:
            look = "clear"
        else:
            look = "content"
        frozen = self.first_done and self.state_ in GAME_FRONT
        if frozen != self.frozen_:
            self.frozen_ = frozen
            if frozen:
                self.gate.close()
            else:
                if self.frames:
                    self.frames.restart = True
                self.gate.open()
            self.frozenChanged.emit()
        if look != self.look_:
            self.look_ = look
            self.lookChanged.emit()

    def on_first_frame(self):
        self.first_done = True
        self.apply()
        self.refocus()

    def state_timeout(self):
        if not self.state_known:
            self.state_known = True
            self.log("state_unknown", waited_ms=STATE_WAIT_MS)
            self.apply()

    def refocus(self):
        """Started (or restarted) with a game in front: labwc gives a new
        window focus and puts it on top, so hand both back to the game, as
        the supervisor would. Once, after the first frame has mapped us."""
        if self.refocused or not self.first_done or self.state_ not in GAME_FRONT:
            return
        self.refocused = True
        self.log("refocus_game", state=self.state_)
        QProcess.startDetached("wlrctl", ["toplevel", "focus", "app_id:couchmix-game"])

    def set_state(self, msg, event):
        state = msg.get("state") or "idle"
        old = self.state_
        self.state_ = state
        self.state_known = True
        gid, cart = msg.get("game"), msg.get("cart")
        rec = self.recs.get(gid) or next((g for g in self.games if g.get("id") == gid), None)
        self.game_name = lib.display_name(rec) if rec else (pretty_cart(cart) if cart else "Your game")
        if state != "paused":
            self.resume_pending = False
        if state != "idle":
            self.launch_cmd = None
            self.launch_waiting = False
            self.launch_timer.stop()
        elif event:
            self.launch_waiting = False  # it started and ended, or never started
        if event:
            # swaps: frames swapped so far; between launching and paused or
            # idle it must not move.
            self.log("state", state=state, swaps=self.frames.count if self.frames else None)
            # The stand-in's rule: the first frame after the change, unless
            # nothing will be drawn.
            self.pending_paint = None if state in GAME_FRONT else state
        elif state not in GAME_FRONT and old in GAME_FRONT:
            self.pending_paint = state
        self.stateChanged.emit()
        self.apply()
        if not event:
            self.refocus()

    # ── QML calls ──
    @Slot(str, bool)
    def anim(self, name, running):
        n = self.anims.get(name, 0) + (1 if running else -1)
        if n > 0:
            self.anims[name] = n
        else:
            self.anims.pop(name, None)

    @Slot(str, int, int)
    def focusMoved(self, screen, frm, to):
        self.log("focus_moved", screen=screen, **{"from": frm, "to": to})

    @Slot(str)
    def screenShown(self, name):
        if name != self.screen:
            self.screen = name
            self.log("screen", screen=name, id=self.page_key if name == "page" else None)
        if name == "keyboard":
            self.kb = osk.Keyboard(self.kb_draft or osk.PREFILL)
            self.kb_error = ""
            self.kbChanged.emit()
        elif name == "library":
            self.page_key = None

    @Slot(int)
    def openTile(self, index):
        if not 0 <= index < len(self.tiles.rows):
            return
        row = self.tiles.rows[index]
        self.page_key = row["key"]
        if row["kind"] == "game":
            self.sup.send(cmd="game", id=row["ref"])
        self.build_page()
        self.showPage.emit()

    @Slot(int)
    def pageAction(self, i):
        acts = self.page_.get("commands") or []
        if not 0 <= i < len(acts):
            return
        cmd = acts[i]
        row = self.page_row()
        if cmd == "back":
            self.showLibrary.emit()
        elif cmd == "play" and row:
            self.play(row)
        elif cmd in ("download", "cancel_download") and row:
            if not self.sup.send(cmd=cmd, id=row["ref"]):
                self.toast.emit(NOT_ANSWERING)

    @Slot(str)
    def menu(self, cmd):
        t = time.monotonic()
        if cmd == "resume":
            self.log("resume_press", source="menu")
            self.resume_pending = True
            self.apply()
        self.log("menu", cmd=cmd)
        if not self.sup.send(cmd=cmd, t=t):
            self.toast.emit(NOT_ANSWERING)

    @Slot(int, int)
    def kbMove(self, dx, dy):
        before = self._get_kb_focus()
        self.kb.move(dx, dy)
        after = self._get_kb_focus()
        if after != before:
            self.log("focus_moved", screen="keyboard", **{"from": [before["row"], before["col"]],
                                                          "to": [after["row"], after["col"]]})
        self.kbChanged.emit()

    @Slot()
    def kbPress(self):
        if self.kb.press() == "submit":
            self.kbSubmit()
        self.kbChanged.emit()

    @Slot()
    def kbShiftToggle(self):
        self.kb.toggle_shift()
        self.kbChanged.emit()

    @Slot()
    def kbBackspace(self):
        self.kb.backspace()
        self.kbChanged.emit()

    @Slot(int)
    def kbCaret(self, dx):
        self.kb.caret(dx)
        self.kbChanged.emit()

    @Slot()
    def kbSubmit(self):
        if self.kb_busy:
            return
        if not self.kb.ready():
            self.kb_error = "Type the game's address first."
        elif not self.sup.send(cmd="add", url=self.kb.value()):
            self.kb_error = NOT_ANSWERING
        else:
            self.kb_busy = True
            self.kb_error = ""
            self.log("add_sent", inputs=self.kb.inputs, typed=self.kb.typed, pasted=self.kb.pasted)
        self.kbChanged.emit()

    @Slot()
    def kbLeave(self):
        self.kb_draft = self.kb.value() if self.kb.value() != osk.PREFILL else None

    # ── keyboard (development) ──
    KEYS = {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left", Qt.Key_Right: "right",
            Qt.Key_Return: "confirm", Qt.Key_Enter: "confirm", Qt.Key_Select: "confirm",
            Qt.Key_Escape: "back", Qt.Key_Back: "back", Qt.Key_Backspace: "x",
            Qt.Key_PageUp: "lb", Qt.Key_PageDown: "rb", Qt.Key_F1: "home", Qt.Key_Home: "home",
            Qt.Key_F2: "y", Qt.Key_F3: "start"}

    def key(self, ev):
        mods = ev.modifiers()
        if self.screen == "keyboard" and self.look_ == "content":
            if ev.key() == Qt.Key_V and mods & (Qt.ControlModifier | Qt.MetaModifier):
                self.kb.type_text(QGuiApplication.clipboard().text(), paste=True)
                self.kbChanged.emit()
                return True
            if ev.key() not in self.KEYS and ev.text() and ev.text().isprintable():
                self.kb.type_text(ev.text())
                self.kbChanged.emit()
                return True
        action = self.KEYS.get(ev.key())
        if action == "home":
            self.log("home_press", source="keyboard", state=self.state_)
            if self.state_ in GAME_FRONT:
                self.sup.send(cmd="home")
            elif self.state_ == "paused":
                self.menu("resume")
        elif action and self.state_ not in GAME_FRONT:
            self.action.emit(action)
        return True

    # ── couchmix-input ──
    def on_input(self, msg):
        ev = msg.get("event")
        if ev == "pads":
            self.pads = msg.get("pads") or []
            self.infoChanged.emit()
        elif ev == "press":
            action, slot = msg.get("action"), msg.get("slot")
            self.log("pad_button", action=action, slot=slot, repeat=msg.get("repeat"))
            if action == "home":
                # couchmix-input has already paused or resumed the game.
                self.log("home_press", source=f"pad{slot}", state=self.state_, sent=msg.get("sent"))
                if msg.get("sent") == "resume":
                    self.resume_pending = True
                    self.apply()
            elif action and self.state_ not in GAME_FRONT:
                self.action.emit(action)

    def on_input_down(self):
        self.pads = []
        self.infoChanged.emit()

    # ── supervisor ──
    def on_sup_up(self):
        self.has_library = None
        self.sup.send(cmd="list")
        self.sup.send(cmd="status")
        self.sup.send(cmd="library")
        self.infoChanged.emit()

    def on_sup_down(self):
        self.downloads.clear()
        if self.kb_busy:
            self.kb_busy = False
            self.kb_error = "Lost touch with the console. Try again in a moment."
            self.kbChanged.emit()
        self.launch_failed()
        self.infoChanged.emit()

    def on_sup(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "state":
            self.set_state(msg, True)
        elif ev in ("terminated", "rejected"):
            reason = msg.get("reason")
            if reason not in ("quit", "exited"):
                name = self.title_of(msg)
                why = REASONS.get(reason, reason or "stopped")
                self.toast.emit(f"{name} {why}.")
            if ev == "rejected":
                self.launch_failed()
            self.sup.send(cmd="list")
            self.refresh_library()
        elif ev == "download":
            self.on_download(msg)
        elif ev == "library_changed":
            self.refresh_library()
        elif ev == "pad_lost":
            slot = msg.get("slot")
            who = f"Player {slot + 1}'s controller" if isinstance(slot, int) else "A controller"
            self.toast.emit(f"{who} disconnected. Reconnect it, then Resume.")
        elif ev in ("save_failed", "save_error"):
            self.toast.emit(f"Couldn't save {self.title_of(msg)}. Any earlier save is kept.")
        elif rt == "list" and msg.get("ok"):
            self.carts = [c for c in msg.get("carts") or [] if isinstance(c, str)]
            self.rebuild_tiles()
        elif rt == "status" and msg.get("ok"):
            self.set_state(msg, False)
        elif rt == "library":
            self.on_library(msg)
        elif rt == "game":
            if msg.get("ok"):
                rec = msg.get("game") if isinstance(msg.get("game"), dict) else msg
                if rec.get("id"):
                    self.recs[rec["id"]] = rec
                    self.build_page()
        elif rt == "add":
            self.on_add(msg)
        elif rt == "launch" and not msg.get("ok"):
            if not msg.get("reason"):  # with a reason, "rejected" said it already
                self.toast.emit(msg.get("detail") or msg.get("error") or "That game didn't start.")
            self.launch_failed()
        elif rt and not msg.get("ok") and rt not in ("library", "set_pads"):
            self.toast.emit(lib.command_error(msg, self.name_of))

    def refresh_library(self):
        if self.has_library is not False:
            self.sup.send(cmd="library")

    def on_library(self, msg):
        if not msg.get("ok"):
            if "unknown command" in str(msg.get("error")):
                self.has_library = False
                self.rebuild_tiles()
            return
        self.has_library = True
        games = msg.get("games")
        if games is None:
            games = msg.get("library") or []
        self.games = lib.sort_games([g for g in games if isinstance(g, dict) and g.get("id")])
        for g in self.games:
            dl = g.get("download")
            if isinstance(dl, dict) and dl.get("state") in lib.ACTIVE:
                self.downloads.setdefault(g["id"], {"id": g["id"], **dl})
            elif g.get("state") != "downloading":
                cur = self.downloads.get(g["id"])
                if cur and cur.get("state") in lib.ACTIVE:
                    del self.downloads[g["id"]]
        self.rebuild_tiles()

    def on_download(self, msg):
        gid, st = msg.get("id"), msg.get("state")
        prev = self.downloads.get(gid)
        self.downloads[gid] = msg
        if st in ("installed", "failed", "cancelled", "interrupted") and (not prev or prev.get("state") != st):
            self.refresh_library()
            if self.page_key != f"game:{gid}":
                if st == "installed":
                    self.toast.emit(f"{self.name_of(gid)} is ready to play.")
                elif st != "cancelled":
                    self.toast.emit(f"{self.name_of(gid)} didn't download.")
        self.rebuild_tiles()

    def on_add(self, msg):
        self.kb_busy = False
        if not msg.get("ok"):
            self.kb_error = lib.add_error(msg)
            self.log("add_refused", error=msg.get("error"), reason=msg.get("reason"))
            self.kbChanged.emit()
            return
        gid = msg.get("id")
        self.log("add_reply", id=gid, duplicate=bool(msg.get("duplicate")))
        # It's in the library now: the next keyboard starts empty.
        self.kb_draft = None
        self.kb = osk.Keyboard()
        self.kbChanged.emit()
        if msg.get("duplicate"):
            self.toast.emit("That game is already in your library.")
        elif msg.get("started") is False:
            self.toast.emit("Added. Choose Download to get it.")
        else:
            self.toast.emit("Added. It's downloading now.")
        self.refresh_library()
        if gid and self.screen == "keyboard":
            self.page_key = f"game:{gid}"
            self.sup.send(cmd="game", id=gid)
            self.build_page()
            self.showPage.emit()

    def title_of(self, msg):
        gid = msg.get("game") or msg.get("id")
        if gid and (gid in self.recs or any(g.get("id") == gid for g in self.games)):
            return self.name_of(gid)
        cart = msg.get("cart")
        return pretty_cart(cart) if cart else "The game"

    def name_of(self, gid):
        rec = self.recs.get(gid) or next((g for g in self.games if g.get("id") == gid), None)
        return lib.display_name(rec) if rec else "The game"

    # ── launching ──
    def play(self, row):
        if not self.sup.up:
            self.toast.emit(NOT_ANSWERING)
            return
        if row["kind"] == "game":
            cmd = {"cmd": "launch", "game": row["ref"]}
        elif row.get("ref"):
            cmd = {"cmd": "launch", "cart": row["ref"]}
        else:
            self.toast.emit("There's no cartridge to start for this demo.")
            return
        # Clear the window first (see the docstring), then send.
        self.launch_cmd = cmd
        self.log("play", **{k: v for k, v in cmd.items() if k != "cmd"})
        self.apply()
        self.launch_timer.start(LAUNCH_FALLBACK_MS)

    def send_launch(self):
        cmd, self.launch_cmd = self.launch_cmd, None
        via = "timer" if not self.launch_timer.isActive() else "frame"
        self.launch_timer.stop()
        if not cmd:
            return
        self.log("launch_sent", via=via)
        # The window stays clear until the state changes or the launch fails.
        if self.sup.send(**cmd):
            self.launch_waiting = True
        else:
            self.toast.emit(NOT_ANSWERING)
        self.apply()

    def launch_failed(self):
        if self.launch_cmd or self.launch_waiting:
            self.launch_cmd = None
            self.launch_waiting = False
            self.launch_timer.stop()
            self.apply()

    # ── tiles and the page ──
    def rebuild_tiles(self):
        rows = []
        if self.has_library:
            for g in self.games:
                status, tone = lib.row_status(g, self.downloads.get(g["id"]))
                rows.append({"key": f"game:{g['id']}", "kind": "game", "ref": g["id"],
                             "name": lib.display_name(g), "status": "" if status == "Installed" else status,
                             "tone": tone})
        for c in self.carts:
            rows.append({"key": f"cart:{c}", "kind": "cart", "ref": c, "name": pretty_cart(c),
                         "status": "Dev cart", "tone": "dim"})
        # Covers: each real tile prefers one by its key, then the next free.
        used = set()
        for r in rows:
            want = zlib.crc32(r["key"].encode()) % len(THEMES)
            for k in range(len(THEMES)):
                c = (want + k) % len(THEMES)
                if c not in used or len(used) >= len(THEMES):
                    used.add(c)
                    r["theme"] = c
                    break
        demo_cart = "probe.wasc" if "probe.wasc" in self.carts else (self.carts[0] if self.carts else None)
        for c in range(len(THEMES)):
            if len(rows) >= TOTAL_TILES:
                break
            if c in used:
                continue
            rows.append({"key": f"demo:{THEMES[c][0]}", "kind": "demo", "ref": demo_cart,
                         "name": THEMES[c][1], "status": "", "tone": "", "theme": c})
        for r in rows:
            r["cover"] = self.cover_url(r["theme"])
        if self.has_library:
            rows.append({"key": "add", "kind": "add", "ref": None, "name": "Add a game",
                         "status": "", "tone": "", "theme": -1, "cover": ""})
        self.tiles.set_rows(rows)
        if self.page_key:
            self.build_page()

    def cover_url(self, theme):
        i = theme % len(THEMES)
        return QUrl.fromLocalFile(os.path.join(HERE, "assets", "covers", f"{i + 1:02d}-{THEMES[i][0]}.png")).toString()

    def page_row(self):
        return next((r for r in self.tiles.rows if r["key"] == self.page_key), None)

    def build_page(self):
        row = self.page_row()
        if not row:
            if self.page_key and self.page_key.startswith("game:"):
                gid = self.page_key[5:]
                rec = self.recs.get(gid) or {"id": gid}
                row = {"key": self.page_key, "kind": "game", "ref": gid,
                       "name": lib.display_name(rec), "theme": zlib.crc32(self.page_key.encode()) % len(THEMES)}
                row["cover"] = self.cover_url(row["theme"])
            else:
                return
        theme = row["theme"] % len(THEMES)
        name = row["name"]
        meta, status, tone = [], "Ready to play.", "ok"
        labels, commands = ["Play", "Back"], ["play", "back"]
        if row["kind"] == "game":
            rec = {**next((g for g in self.games if g.get("id") == row["ref"]), {}), **self.recs.get(row["ref"], {})}
            dl = self.downloads.get(row["ref"])
            meta = [s for s in (lib.version_text(rec), lib.players_text(rec), lib.size_text(rec, dl))
                    if s and s not in (lib.NOT_KNOWN, lib.NOT_PROVIDED)]
            tone, status, detail, _ = lib.status(rec, dl)
            if detail:
                status += f" ({detail})"
            acts = [a for a in lib.actions(rec, dl) if a[1] in ("play", "download", "cancel_download")][:1]
            labels = [a[0] for a in acts] + ["Back"]
            commands = [a[1] for a in acts] + ["back"]
        elif row["kind"] == "cart":
            meta = ["Dev cart", row["ref"]]
        else:
            meta = ["Demo", f"starts {row['ref']}" if row.get("ref") else "nothing to start"]
        body = THEMES[theme][2] + "\n\n" + BODY.format(name=name)
        self.page_ = {"key": row["key"], "name": name, "cover": row["cover"], "meta": "  ·  ".join(meta),
                      "status": status, "tone": tone, "body": body, "labels": labels, "commands": commands}
        self.pageChanged.emit()


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--windowed", action="store_true")
    p.add_argument("--size", default="1280x720", help="window size with --windowed")
    args = p.parse_args()

    # SIGTERM and SIGINT just end the process: a Python handler would need
    # the event loop to wake up for it.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    log = Log(args.results)

    app = QGuiApplication(sys.argv)
    app.setDesktopFileName(APP_ID)  # Qt Wayland's xdg app_id
    app.setApplicationName(APP_ID)
    backend = Backend(args, log)
    view = QQuickView()
    backend.view = view
    fmt = view.requestedFormat()
    fmt.setAlphaBufferSize(8)  # the Home menu dims the game under it
    # Qt Quick draws opaque items front to back against the depth buffer;
    # without one, things behind paint over things in front.
    fmt.setDepthBufferSize(24)
    fmt.setStencilBufferSize(8)
    view.setFormat(fmt)
    view.setColor(QColor(0, 0, 0, 0))
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setTitle("Couchmix")
    view.setCursor(Qt.BlankCursor)
    gate = Gate(view, backend)
    backend.gate = gate
    view.installEventFilter(gate)
    view.rootContext().setContextProperty("backend", backend)
    view.setSource(QUrl.fromLocalFile(os.path.join(HERE, "qml", "Main.qml")))
    if view.status() != QQuickView.Status.Ready:
        for e in view.errors():
            print(e.toString(), file=sys.stderr)
        return 1
    screen = view.screen()
    hz = screen.refreshRate() if screen and screen.refreshRate() > 1 else 60.0
    frames = Frames(backend, log, 1.0 / hz)
    backend.frames = frames
    # Direct: these run on the render thread, timed there.
    view.afterSynchronizing.connect(frames.synced, Qt.DirectConnection)
    view.frameSwapped.connect(frames.swapped, Qt.DirectConnection)
    if args.windowed:
        w, h = (int(v) for v in args.size.split("x"))
        view.resize(w, h)
        view.show()
    else:
        view.showFullScreen()  # before the first frame: no decorated flash
    log("launcher_start", size=[view.width(), view.height()], platform=QGuiApplication.platformName(),
        render_loop=os.environ.get("QSG_RENDER_LOOP", "default"), refresh_hz=round(hz, 2),
        startup_s=round(time.monotonic() - backend.started, 3))
    code = app.exec()
    # Skip teardown: closing the window waits on the render thread.
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
