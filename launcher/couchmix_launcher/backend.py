"""The bridge between Console (the launcher's logic) and QML.

Every socket message, press, key and timer goes to the Console, and then
refresh() works out what changed: each view (the theme, home's row, Game
info, the keyboard, ...) is recomputed and handed to QML only if it
differs. While
the window is clear for a game (starting or in front) nothing is handed
over at all: QML wouldn't draw it, and re-evaluating bindings behind a game
is wasted CPU. The views catch up the moment the game leaves the front,
before the first frame.

The backend also owns what needs Qt: the render gate and frame records
(render.py), clearing the window before a launch, toasts' timing, the
keyboard and clipboard, and asking the supervisor to hand the focus back
to a game after a restart.
"""

import os
import time
import traceback
import types

try:
    from PySide6.QtCore import (QAbstractListModel, QByteArray, QModelIndex, QObject, QProcess, QTimer,
                                Qt, Property, Signal, Slot)
    from PySide6.QtGui import QGuiApplication
except ImportError:
    class _BoundSignal:
        def __init__(self):
            self._slots = []

        def connect(self, fn, *_a):
            self._slots.append(fn)

        def disconnect(self, fn=None):
            if fn is None:
                self._slots.clear()
            elif fn in self._slots:
                self._slots.remove(fn)

        def emit(self, *a):
            for fn in list(self._slots):
                fn(*a)

    class Signal:
        def __init__(self, *_a):
            self._name = f"_sig_{id(self)}"

        def __get__(self, obj, _owner=None):
            if obj is None:
                return self
            sig = obj.__dict__.get(self._name)
            if sig is None:
                sig = obj.__dict__[self._name] = _BoundSignal()
            return sig

    def Property(_kind, fget, notify=None, constant=False):
        return property(fget)

    def Slot(*_types, **_options):
        return lambda fn: fn

    class QObject:
        def __init__(self, parent=None):
            self._parent = parent

    class QModelIndex:
        def __init__(self, row=-1):
            self._row = row

        def isValid(self):
            return self._row >= 0

        def row(self):
            return self._row

    class QAbstractListModel(QObject):
        dataChanged = Signal()

        def index(self, row):
            return QModelIndex(row)

        def beginResetModel(self):
            pass

        def endResetModel(self):
            pass

        def beginRemoveRows(self, *_a):
            pass

        def endRemoveRows(self):
            pass

        def beginInsertRows(self, *_a):
            pass

        def endInsertRows(self):
            pass

        def beginMoveRows(self, *_a):
            pass

        def endMoveRows(self):
            pass

    class QByteArray(bytes):
        pass

    class QTimer(QObject):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._single = False
            self._interval = 0
            self._active = False
            self.timeout = _BoundSignal()

        def setSingleShot(self, on):
            self._single = bool(on)

        def setInterval(self, ms):
            self._interval = int(ms)

        def interval(self):
            return self._interval

        def start(self, ms=None):
            if ms is not None:
                self._interval = int(ms)
            self._active = True

        def stop(self):
            self._active = False

        def isActive(self):
            return self._active

        @staticmethod
        def singleShot(_ms, *args):
            pass

    QProcess = None
    QGuiApplication = None
    Qt = types.SimpleNamespace(
        UserRole=256, QueuedConnection=0, DirectConnection=0,
        Key_Up=1, Key_Down=2, Key_Left=3, Key_Right=4, Key_Return=5, Key_Enter=6, Key_Select=7,
        Key_Escape=8, Key_Back=9, Key_Backspace=10, Key_Delete=11, Key_PageUp=12, Key_PageDown=13,
        Key_F1=14, Key_Home=15, Key_F2=16, Key_F3=17, Key_Menu=18, Key_PowerOff=19, Key_PowerDown=20,
        Key_V=21, Key_End=22, ControlModifier=1, MetaModifier=2,
    )

from . import osk
from .console import GAME_FRONT, SCREENS, Console, default_socket, runtime_dir
from .power import PowerButton
from .sockets import LineSocket

LAUNCH_FALLBACK_MS = 150  # send launch even if the clearing frame never comes
# A clear frame that hasn't come this long after the game went in front:
# ask for it around Qt Wayland, which holds a window's update requests
# until its last frame's callback, and wlroots sends none to a covered
# surface. So a frame of ours in flight as the game's window covered
# ours (a Resume while the Home menu fades in) kept the clear frame from
# ever coming. Asked, Qt draws it, waits its 100 ms for that callback and
# swaps it anyway. Not sooner: the frame in flight may still be in that
# wait, and the GUI thread would wait on it to sync.
CLEAR_NUDGE_MS = 150
# Freeze behind a game even if the clear frame never comes. Past the nudge
# and its 100 ms.
FREEZE_FALLBACK_MS = 450
# The same while the supervisor holds the game's window below ours: we're
# on top, so the clear frame will come. Past its --raise-hold (0.5 s), when
# it raises the game anyway.
FREEZE_HELD_FALLBACK_MS = 1000
# The veil over the screen as it dims (to 30%) and goes black before the
# output goes off (milestone 016), and as it lifts (Main.qml's).
SLEEP_FADE_MS = {"dim": 800, "off": 400, "awake": 150}
TOAST_MS = 4500
TOAST_GAP_MS = 350  # between one toast leaving and the next arriving
# Keys that repeat while held, as couchmix-input repeats a pad's buttons.
REPEATS = ("up", "down", "left", "right", "x", "lb", "rb", "delete")
GAME_APP_ID = "couchmix-game"


class Tiles(QAbstractListModel):
    """Home's row or All games' grid, for QML's Repeater. Tiles that come
    and go are inserted and removed, and the same tiles in another order
    (the suspended game comes first) are moved, so focus and animations
    survive, and so do the other tiles: a reset recreates every tile and
    its cover, about 25 ms in the sim and 40-100 ms on the Pi. The order
    changes on every Home and Resume, and the set too when the suspended
    game wasn't on home's row (past its twelve). Reset only from empty, or
    when most of it changes."""

    ROLES = ("kind", "name", "badge", "brief", "tone", "icon", "progress", "cover")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rows = []
        self.roles = {Qt.UserRole + i: QByteArray(r.encode()) for i, r in enumerate(self.ROLES)}

    def roleNames(self):
        return self.roles

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        i = role - Qt.UserRole
        return self.rows[index.row()].get(self.ROLES[i]) if 0 <= i < len(self.ROLES) else None

    def set_rows(self, rows):
        keys = [r["key"] for r in rows]
        old = [r["key"] for r in self.rows]
        gone = set(old) - set(keys)
        came = set(keys) - set(old)
        if (len(set(keys)) != len(keys) or not self.rows
                or len(gone) + len(came) > max(4, len(keys) // 2)):
            if keys != old or rows != self.rows:
                self.beginResetModel()
                self.rows = rows
                self.endResetModel()
            return
        for i in range(len(self.rows) - 1, -1, -1):
            if self.rows[i]["key"] in gone:
                self.beginRemoveRows(QModelIndex(), i, i)
                del self.rows[i]
                self.endRemoveRows()
        for i, row in enumerate(rows):
            key = row["key"]
            if i < len(self.rows) and self.rows[i]["key"] == key:
                continue
            if key in came:
                self.beginInsertRows(QModelIndex(), i, i)
                self.rows.insert(i, row)
                self.endInsertRows()
                continue
            j = next(j for j in range(i + 1, len(self.rows)) if self.rows[j]["key"] == key)
            self.beginMoveRows(QModelIndex(), j, j, QModelIndex(), i)
            self.rows.insert(i, self.rows.pop(j))
            self.endMoveRows()
        for i, (old, new) in enumerate(zip(self.rows, rows)):
            if old != new:
                self.rows[i] = new
                self.dataChanged.emit(self.index(i), self.index(i))


def view_property(name, kind):
    """A read-only property for QML whose value lives in self.views."""
    signal = Signal()
    return signal, Property(kind, lambda self: self.views.get(name), notify=signal)


class Backend(QObject):
    # Animations that run on their own rather than in answer to a press:
    # the frame records' ui_* figures leave them out.
    LOOPS = ("progress", "pairing", "joining", "devmode", "focusPulse")

    firstFrame = Signal()
    cleared = Signal()  # a frame with nothing on it was swapped (render thread)
    clearDrawn = Signal(int)  # the same, with the look_seq it was drawn under
    launchDrawn = Signal()  # the starting screen is out (render thread)
    sleepDrawn = Signal(int)  # the veil's last frame for that sleep_seq is out (render thread)

    lookChanged = Signal()
    frozenChanged = Signal()
    themeChanged, theme = view_property("theme", "QVariantMap")
    screenChanged, screen = view_property("screen", str)
    homeChanged, home = view_property("home", "QVariantMap")
    allGamesChanged, allGames = view_property("allGames", "QVariantMap")
    optionsChanged, options = view_property("options", "QVariantMap")
    headerChanged, header = view_property("header", "QVariantMap")
    pmenuChanged, pmenu = view_property("pmenu", "QVariantMap")
    whosChanged, whos = view_property("whos", "QVariantMap")
    pformChanged, pform = view_property("pform", "QVariantMap")
    pageChanged, page = view_property("page", "QVariantMap")
    pageStatusChanged, pageStatus = view_property("pageStatus", "QVariantMap")
    kbChanged, kb = view_property("kb", "QVariantMap")
    pairingChanged, pairing = view_property("pairing", "QVariantMap")
    orderChanged, order = view_property("order", "QVariantMap")
    padtestChanged, padtest = view_property("padtest", "QVariantMap")
    # Milestone 018: the password keyboard, the join screen, the setup's own.
    wifipassChanged, wifipass = view_property("wifipass", "QVariantMap")
    wifijoinChanged, wifijoin = view_property("wifijoin", "QVariantMap")
    setupwifiChanged, setupwifi = view_property("setupwifi", "QVariantMap")
    setuptvChanged, setuptv = view_property("setuptv", "QVariantMap")
    # Milestone 020: developer mode's screen.
    devmodeChanged, devmode = view_property("devmode", "QVariantMap")
    # Milestone 022: itch.io browse, QR auth, and purchase/attribution modal.
    itchChanged, itch = view_property("itch", "QVariantMap")
    itchAuthChanged, itchAuth = view_property("itchAuth", "QVariantMap")
    itchModalChanged, itchModal = view_property("itchModal", "QVariantMap")
    # Milestone 023: Moonlight PC streaming pairing and browse screens.
    moonlightPairChanged, moonlightPair = view_property("moonlightPair", "QVariantMap")
    moonlightBrowseChanged, moonlightBrowse = view_property("moonlightBrowse", "QVariantMap")
    # Milestone 024: catalog browser and QR LAN Drop.
    catalogChanged, catalog = view_property("catalog", "QVariantMap")
    landropChanged, landrop = view_property("landrop", "QVariantMap")
    # Milestone 025: GOG recipes, Streaming Hub, PlayStation pairing, and RetroAchievements toast.
    gogChanged, gog = view_property("gog", "QVariantMap")
    streamingChanged, streaming = view_property("streaming", "QVariantMap")
    consolePairChanged, consolePair = view_property("consolePair", "QVariantMap")
    achievementToastChanged, achievementToast = view_property("achievementToast", "QVariantMap")
    sleepChanged, sleep = view_property("sleep", str)
    pickerChanged, picker = view_property("picker", "QVariantMap")
    dialogChanged, dialog = view_property("dialog", "QVariantMap")
    launchChanged, launch = view_property("launch", "QVariantMap")
    hintsChanged, hints = view_property("hints", "QVariantList")
    toastChanged, toast = view_property("toast", str)
    toastQuietChanged, toastQuiet = view_property("toastQuiet", bool)
    settingsChanged, settings = view_property("settings", "QVariantMap")
    powerScreenChanged, powerScreen = view_property("powerScreen", "QVariantMap")

    VIEWS = {
        # First: everything else is drawn in its colours.
        "theme": Console.theme_view,
        "screen": lambda c: c.screen,
        "home": Console.home_view,
        "allGames": Console.all_view,
        "options": Console.options_view,
        "header": Console.header_view,
        "pmenu": Console.pmenu_view,
        "whos": Console.whos_view,
        "pform": Console.pform_view,
        "page": Console.page_view,
        "pageStatus": Console.page_status_view,
        "kb": Console.kb_view,
        "pairing": Console.pairing_view,
        "order": Console.order_view,
        "padtest": Console.padtest_view,
        "wifipass": Console.wifipass_view,
        "wifijoin": Console.wifijoin_view,
        "setupwifi": Console.setupwifi_view,
        "setuptv": Console.setuptv_view,
        "devmode": Console.devmode_view,
        "itch": Console.itch_view,
        "itchAuth": Console.itchauth_view,
        "itchModal": Console.itch_modal_view,
        "catalog": Console.catalog_view,
        "landrop": Console.landrop_view,
        "gog": Console.gog_view,
        "streaming": Console.streaming_view,
        "consolePair": Console.consolepair_view,
        "achievementToast": Console.achievement_toast_view,
        "moonlightPair": Console.moonlight_pair_view,
        "moonlightBrowse": Console.moonlight_browse_view,
        "sleep": Console.sleep_view,
        "picker": Console.picker_view,
        "dialog": Console.dialog_view,
        "launch": Console.launch_view,
        "hints": lambda c: [list(h) for h in c.hints()],
        # Before toast: Toast.qml reads it when the text changes.
        "toastQuiet": lambda c: c.toast in c.quiet,
        "toast": lambda c: c.toast or "",
        "settings": Console.settings_view,
        "powerScreen": Console.power_view,
    }

    def __init__(self, args, log, started=None, power=True):
        super().__init__()
        self.log = log
        self.started = time.monotonic() if started is None else started
        self.view = None
        self.gate = None
        self.frames = None
        self.views = {}
        self.look_ = "clear"
        self.look_seq = 0  # one more every time the look changes
        self.look_since = time.monotonic()  # when it last did
        self.clear_drawn = False  # a clear frame is out since the look became clear
        self.clear_fallback = False  # ... or, past FREEZE_FALLBACK_MS, taken as out
        self.watching = False  # afterRendering connected: see watch_swaps()
        self.frozen_ = False
        self.first_done = False
        self.refocused = False
        self.pending_paint = None  # the state whose first frame to log as painted
        self.anims = {}
        self.errors_logged = set()
        self.row_ = Tiles(self)  # home's row
        self.all_ = Tiles(self)  # All games
        self.launch_armed = None
        self.launch_timer = QTimer(self)
        self.launch_timer.setSingleShot(True)
        self.launch_timer.timeout.connect(lambda: self.send_launch("timer"))
        self.cleared.connect(lambda: self.send_launch("frame"), Qt.QueuedConnection)
        self.clearDrawn.connect(self.on_clear_drawn, Qt.QueuedConnection)
        self.launchDrawn.connect(self.refresh, Qt.QueuedConnection)
        self.freeze_timer = QTimer(self)
        self.freeze_timer.setSingleShot(True)
        self.freeze_timer.setInterval(FREEZE_FALLBACK_MS)
        self.freeze_timer.timeout.connect(self.freeze_anyway)
        self.nudge_timer = QTimer(self)
        self.nudge_timer.setSingleShot(True)
        self.nudge_timer.setInterval(CLEAR_NUDGE_MS)
        self.nudge_timer.timeout.connect(self.nudge_clear)
        self.nudge_seq = None  # the look_seq the nudge timer last started for: once each
        self.firstFrame.connect(self.on_first_frame, Qt.QueuedConnection)
        # The screen's sleep (sleep_changed): its level as last handed to
        # QML, numbered; the number whose fade is over (sleep_done, which
        # Frames reads) and whose frame after it is out (sleep_drawn).
        self.sleep_level = "awake"
        self.sleep_seq = 0
        self.sleep_done = 0
        self.sleep_drawn = 0
        self.slept = None  # (when, frames.count) as it froze for the sleep
        self.sleep_fade = QTimer(self)
        self.sleep_fade.setSingleShot(True)
        self.sleep_fade.timeout.connect(self.sleep_settled)
        self.sleepDrawn.connect(self.on_sleep_drawn, Qt.QueuedConnection)
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.setInterval(TOAST_MS)
        self.toast_timer.timeout.connect(self.toast_done)
        self.toast_gap = False
        self.toast_timed = None  # the toast the timer runs for
        self.sup = LineSocket(args.socket, self.wrap(self.on_sup), self.wrap(self.on_sup_up),
                              self.wrap(lambda: self.console.on_sup_down()), parent=self)
        self.inp = LineSocket(args.input_socket, self.wrap(lambda m: self.console.on_input(m)),
                              self.wrap(lambda: self.console.on_input_up()),
                              self.wrap(lambda: self.console.on_input_down()), parent=self)
        self.bt = LineSocket(args.bt_socket, self.wrap(lambda m: self.console.on_bt(m)),
                             self.wrap(lambda: self.console.on_bt_up()),
                             self.wrap(lambda: self.console.on_bt_down()), parent=self)
        # couchmix-system: Settings and the power menu (milestone 006).
        self.system = LineSocket(getattr(args, "system_socket", None) or default_socket("couchmix-system.sock"),
                                 self.wrap(lambda m: self.console.on_system(m)),
                                 self.wrap(lambda: self.console.on_system_up()),
                                 self.wrap(lambda: self.console.on_system_down()), parent=self)
        controller = Console
        if getattr(args, "menu_prototype", False):
            from .menu_prototype import MenuPrototype
            controller = MenuPrototype
            self.VIEWS = {**self.VIEWS, "home": controller.home_view, "pmenu": controller.pmenu_view,
                          "settings": controller.settings_view}
        self.console = controller(self.sup, self.inp, self.bt, log, self.timer, system=self.system,
                               place_path=getattr(args, "state", None), boot_path=getattr(args, "boot_mark", None))
        # The power button is watched from the first frame on (on_first_frame):
        # its scan, systemd-inhibit and python3-evdev's import are 0.15 s of a
        # cold start at boot, and nothing can show a press before then anyway.
        self.power = None
        self.power_wanted = power
        self.closed = False
        self.push()  # QML reads every view as it loads

    # ── plumbing ──
    def wrap(self, fn):
        """fn, then refresh. A bug that raises on some message is logged and
        goes no further: the screen still follows everything after it."""
        def run(*a):
            try:
                fn(*a)
            except Exception as e:  # noqa: BLE001
                self.error("handler", e)
            self.refresh()
        return run

    def error(self, where, e):
        key = (where, type(e).__name__, str(e)[:200])
        if key not in self.errors_logged:  # once each: a view raising would repeat on every refresh
            self.errors_logged.add(key)
            self.log("error", where=where, error=repr(e)[:500], trace=traceback.format_exc()[-2000:])

    def timer(self, seconds, fn):
        QTimer.singleShot(int(seconds * 1000), self, self.wrap(fn))

    def attach(self, view, gate, frames):
        self.view, self.gate, self.frames = view, gate, frames
        self.refresh()

    def refresh(self):
        """Hand QML what changed, and open or close the gate."""
        if self.gate is None:
            return
        c = self.console
        look = c.look()
        if look != self.look_:
            self.look_seq += 1
            self.look_since = time.monotonic()
            self.clear_drawn = self.clear_fallback = False
        # Frozen while a game is in front, but only once a frame with
        # nothing on it is out: that's the frame a later Home raises over
        # the game (milestone 004), so it mustn't be a screen from before.
        # The first frame is also what maps the window.
        front = self.first_done and c.state in GAME_FRONT
        hidden = front and look == "clear"
        game_frozen = hidden and self.clear_drawn
        # Dim or off (milestone 016): frozen too, once the veil's last frame
        # is out, so the dark screen costs nothing.
        asleep = self.sleep_changed(c.sleep)
        frozen = game_frozen or asleep
        if frozen and not self.frozen_:
            self.frozen_ = True
            self.gate.close()
            self.frozenChanged.emit()
            self.log("frozen", state=c.state, why="sleep" if asleep else "game",
                     clear_ms=round((time.monotonic() - self.look_since) * 1000, 1))
            if asleep:
                self.slept = (time.monotonic(), self.frames.count, self.frames.frozen_count)
        if game_frozen and c.state == "running" and not self.clear_fallback:
            c.raise_cleared()  # the game's window waits below ours for this
        # Frozen yet or not: pushed while the clear frame was on its way,
        # the running game's views (the library in another order) kept the
        # UI thread busy past it, 100 ms on the Pi, and the next Home had to
        # undo them before the menu. Not while the screen sleeps: it
        # catches up when it wakes, before the gate opens.
        if not hidden and not asleep:
            self.push()
        if look != self.look_:
            self.look_ = look
            self.lookChanged.emit()
        if not frozen and self.frozen_:
            if self.slept:
                # What the dark screen cost (milestone 016): frames swapped
                # since the freeze (the veil's last one can still be in
                # flight as it freezes), and drawn from anything after it
                # (none).
                since, count, hidden = self.slept
                self.log("slept", seconds=round(time.monotonic() - since, 1), frames=self.frames.count - count,
                         drawn=self.frames.frozen_count - hidden)
                self.slept = None
            self.frozen_ = False
            self.frames.restart = True
            self.gate.open()
            self.frozenChanged.emit()
        # From when the game went in front. With its window over ours and a
        # frame of ours in flight, Qt draws nothing more here until asked
        # around its hold (CLEAR_NUDGE_MS); unexposed, not even then. Held
        # below us, the game waits for the clear frame, which will come.
        if front and look == "clear" and not frozen:
            wait = FREEZE_HELD_FALLBACK_MS if c.raise_held else FREEZE_FALLBACK_MS
            if not self.freeze_timer.isActive() or self.freeze_timer.interval() != wait:
                self.freeze_timer.start(wait)
            if not c.raise_held and self.nudge_seq != self.look_seq:
                self.nudge_seq = self.look_seq
                self.nudge_timer.start()
        else:
            self.freeze_timer.stop()
            self.nudge_timer.stop()
        # Still (see render.Gate): a Resume on its way, or the game running
        # and the clear frame not out yet. The game's window is over ours,
        # or about to be, and an expose drawn under it would stall this
        # thread. Also once the starting screen is out: the game's window
        # maps below ours and takes the focus, and that expose, drawn with
        # the starting screen animating, held this thread for 40-70 ms in
        # the sim, past the "running" that clears it. Not before it's out:
        # the gate opening for it replays what it held, and an expose held
        # again then could keep it from ever being drawn. Nor before our
        # first frame, which is what maps the window: a launcher restarted
        # under a running game that heard "running" before its first expose
        # held that expose, and stayed unmapped until Home.
        starting_out = look == "launching" and self.frames is not None and self.frames.launch_seq == self.look_seq
        still = ((c.state == "paused" and c.resume_pending)
                 or (c.state == "running" and not frozen and self.first_done) or starting_out)
        if still != self.gate.still:
            self.gate.set_still(still)
        self.watch_swaps(not frozen and (front or (c.state == "paused" and c.resume_pending)))
        self.schedule_toast()
        self.schedule_launch()

    def sleep_changed(self, level):
        """Whether the window is to stay frozen for the screen's sleep: the
        console is dim or off, and the frame with the veil at its end is
        out (on_sleep_drawn). A new level numbers itself, so a frame drawn
        for the last one doesn't count."""
        if level != self.sleep_level:
            self.sleep_level = level
            self.sleep_seq += 1
            self.sleep_fade.stop()
            if level != "awake":
                self.sleep_fade.start(SLEEP_FADE_MS[level] + 50)
        return level != "awake" and self.sleep_drawn == self.sleep_seq

    def sleep_settled(self):
        """The veil's fade is over: one more frame, which Frames reports
        once it's out (sleepDrawn), and then the window freezes. Not while
        a loop still runs (Main.qml stops them all as the veil comes
        down): a render-thread animator frozen mid-run goes on drawing,
        and only a sync stops it."""
        loops = [n for n in self.LOOPS if n in self.anims]
        if loops and self.sleep_fade.interval() < 3000:
            self.log("sleep_waits", anims=loops)
            self.sleep_fade.start(self.sleep_fade.interval() + 200)
            return
        self.sleep_done = self.sleep_seq
        self.view.update()

    def on_sleep_drawn(self, seq):
        if seq == self.sleep_seq and self.sleep_level != "awake" and self.sleep_drawn != seq:
            self.sleep_drawn = seq
            if self.sleep_level == "off":
                self.console.dark_drawn()  # black: the output can go off
            self.refresh()

    def on_clear_drawn(self, seq):
        if seq == self.look_seq and not self.clear_drawn:
            self.clear_drawn = True
            self.refresh()

    def nudge_clear(self):
        """No clear frame yet, CLEAR_NUDGE_MS after the game went in front:
        ask for it with an update request posted to the window, which Qt
        Wayland's hold never sees."""
        c = self.console
        if (self.first_done and c.state in GAME_FRONT and c.look() == "clear" and not self.frozen_
                and not self.clear_drawn and not c.raise_held):
            self.log("clear_nudged", state=c.state, ms=round((time.monotonic() - self.look_since) * 1000, 1))
            self.gate.nudge()

    def freeze_anyway(self):
        """No clear frame came, even nudged (a window that isn't exposed
        draws none): freeze all the same, or the launcher would keep
        drawing behind the game. Not a clear frame, so no "cleared" for it:
        a game held below us waits for the supervisor's own timeout."""
        c = self.console
        if self.first_done and c.state in GAME_FRONT and c.look() == "clear" and not self.frozen_:
            self.log("freeze_without_clear_frame", state=c.state, held=c.raise_held)
            self.clear_drawn = self.clear_fallback = True
            self.refresh()

    def watch_swaps(self, on):
        """Time swaps (render.Frames' slow_swap) only while a game's window
        may cover ours with frames still to draw: while it starts or runs,
        up to the freeze, and while a Resume is on its way. The slot takes
        the GIL every frame, so not otherwise."""
        if on == self.watching:
            return
        self.watching = on
        self.frames.rendered = None  # a frame rendered before this isn't timed
        if on:
            self.view.afterRendering.connect(self.frames.rendered_now, Qt.DirectConnection)
        else:
            self.view.afterRendering.disconnect(self.frames.rendered_now)

    def push(self):
        """Each view on its own: one that raises keeps its last value, and
        the rest still update."""
        c = self.console
        for name, model, fn in (("row", self.row_, c.row_tiles), ("all", self.all_, c.all_tiles)):
            try:
                model.set_rows(fn())
            except Exception as e:  # noqa: BLE001
                self.error(name + "_tiles", e)
        for name, fn in self.VIEWS.items():
            try:
                v = fn(c)
                if name == "home":
                    rows = self.row_.rows
                    v["backdrop"] = rows[v["focus"]]["cover"].get("backdrop", "") if rows else ""
            except Exception as e:  # noqa: BLE001
                self.error(name, e)
                continue
            if name not in self.views or self.views[name] != v:
                self.views[name] = v
                getattr(self, name + "Changed").emit()

    # ── properties and slots for QML ──
    look = Property(str, lambda self: self.look_, notify=lookChanged)
    frozen = Property(bool, lambda self: self.frozen_, notify=frozenChanged)
    rowTiles = Property(QObject, lambda self: self.row_, constant=True)
    allTiles = Property(QObject, lambda self: self.all_, constant=True)

    def _kb_layout(self):
        return [{"row": r, "col": k.col, "span": k.span, "label": k.label, "upper": k.caption(True),
                 "action": k.action or ""} for r, row in enumerate(osk.LAYOUT) for k in row]

    kbLayout = Property("QVariantList", _kb_layout, constant=True)

    def _name_layout(self):
        return [{"row": r, "col": k.col, "span": k.span, "label": k.label, "upper": k.caption(True),
                 "action": k.action or ""} for r, row in enumerate(osk.NAMES) for k in row]

    nameLayout = Property("QVariantList", _name_layout, constant=True)

    def _pass_layout(self):
        return [{"row": r, "col": k.col, "span": k.span, "label": k.label, "upper": k.caption(True),
                 "action": k.action or ""} for r, row in enumerate(osk.PASSWORD) for k in row]

    passLayout = Property("QVariantList", _pass_layout, constant=True)

    @Slot(int)
    def setLocalHour(self, hour):
        if hour != self.console.local_hour:
            self.console.local_hour = hour
            theme = self.console.theme_view()
            if theme != self.views["theme"]:
                self.views["theme"] = theme
                self.themeChanged.emit()

    @Slot(str, bool)
    def anim(self, name, running):
        n = self.anims.get(name, 0) + (1 if running else -1)
        if n > 0:
            self.anims[name] = n
        else:
            self.anims.pop(name, None)

    # ── the supervisor ──
    def on_sup_up(self):
        self.console.on_sup_up()

    def on_sup(self, msg):
        c = self.console
        if msg.get("event") == "state":
            state = msg.get("state") or "idle"
            # Log the first frame after a state change,
            # unless nothing will be drawn.
            self.pending_paint = None if state in GAME_FRONT else state
        elif msg.get("reply_to") == "status" and msg.get("ok"):
            state = msg.get("state") or "idle"
            if state not in GAME_FRONT and c.state in GAME_FRONT:
                self.pending_paint = state
        c.on_sup(msg)
        if msg.get("reply_to") == "status":
            self.refocus()
        elif msg.get("reply_to") == "refocus" and not msg.get("ok"):
            self.refocus_refused(msg)

    def on_first_frame(self):
        self.first_done = True
        self.refresh()
        self.refocus()
        if self.power_wanted:
            self.power_wanted = False
            QTimer.singleShot(0, self, self.watch_power)

    def watch_power(self):
        if self.closed:
            return
        self.power = PowerButton(self.wrap(lambda: self.console.power_pressed("button")), self)

    def refocus(self):
        """Started (or restarted) with a game in front: labwc gives a new
        window focus and puts it on top, so the supervisor hands both back
        to the game. Once, after the first frame has mapped us. Not wlrctl
        from here: the supervisor's state can have moved on by the time it
        lands (Home, a moment after our first frame), and it would put the
        game over the menu. The supervisor decides under the same lock as
        Home."""
        if self.refocused or not self.first_done or self.console.state not in GAME_FRONT:
            return
        self.refocused = True
        self.log("refocus_game", state=self.console.state)
        self.sup.send(cmd="refocus")

    def refocus_refused(self, msg):
        """A supervisor from before "refocus": wlrctl, as before it."""
        self.log("refocus_refused", error=msg.get("error"))
        if self.console.state in GAME_FRONT:
            QProcess.startDetached("wlrctl", ["toplevel", "focus", f"app_id:{GAME_APP_ID}"])

    # ── launching ──
    def schedule_launch(self):
        cmd = self.console.launch_cmd
        if cmd is not None and cmd is not self.launch_armed:
            self.launch_armed = cmd
            self.launch_timer.start(LAUNCH_FALLBACK_MS)

    def send_launch(self, via):
        self.launch_timer.stop()
        if self.console.launch_cmd is None:
            return
        self.console.send_launch(via)
        self.refresh()

    # ── toasts ──
    def schedule_toast(self):
        c = self.console
        if self.look_ not in SCREENS or c.sleep != "awake":
            # Nobody can see it, or a game is about to cover it, or the
            # screen's dark: hold it until there's a screen again.
            self.toast_timer.stop()
            self.toast_timed = None
            return
        if c.toast is None and c.toast_queue and not self.toast_gap:
            c.next_toast()
            self.push()
        if c.toast is None:
            self.toast_timer.stop()
            self.toast_timed = None
        elif not self.toast_timer.isActive() or c.toast != self.toast_timed:
            # A toast that took another's place (developer mode's count-down)
            # gets its whole time.
            self.toast_timed = c.toast
            self.toast_timer.start()

    def toast_done(self):
        self.console.toast = None
        self.toast_timed = None
        self.toast_gap = True
        QTimer.singleShot(TOAST_GAP_MS, self, self.end_toast_gap)
        self.refresh()

    def end_toast_gap(self):
        self.toast_gap = False
        self.refresh()

    # ── the window ──
    def focus_changed(self, gained):
        self.console.window_focused = gained
        self.log("focus_gained" if gained else "focus_lost", state=self.console.state)

    KEYS = {Qt.Key_Up: "up", Qt.Key_Down: "down", Qt.Key_Left: "left", Qt.Key_Right: "right",
            Qt.Key_Return: "confirm", Qt.Key_Enter: "confirm", Qt.Key_Select: "confirm",
            Qt.Key_Escape: "back", Qt.Key_Back: "back", Qt.Key_Backspace: "x", Qt.Key_Delete: "delete",
            Qt.Key_PageUp: "lb", Qt.Key_PageDown: "rb", Qt.Key_F1: "home", Qt.Key_Home: "home",
            Qt.Key_F2: "y", Qt.Key_F3: "start", Qt.Key_Menu: "start"}

    def key(self, ev):
        """A key on a real keyboard (for development, and the Mac later):
        arrows, Enter, Escape, Backspace (X), Page Up/Down (LB/RB), F1 or
        Home (Home), F2 (Y), F3 or the Menu key (Start: Options), the power
        key (the power menu). On Add a game, typing and Ctrl+V go
        into the field and Home/End move the caret. Held keys repeat only
        where a pad's would: a held Enter would choose again on the next
        screen, e.g. Remove in the confirm its first press opened."""
        c = self.console
        k, mods = ev.key(), ev.modifiers()
        if k in (Qt.Key_PowerOff, Qt.Key_PowerDown):
            # A keyboard's power key: the power menu, as the Pi's button
            # opens it. power.py watches that one itself, and on the Pi its
            # press comes here too (labwc takes the button for a keyboard):
            # the console drops that echo.
            if not ev.isAutoRepeat():
                self.wrap(c.power_pressed)("key")
            return True
        # Any key wakes a dim or dark screen, and does nothing else; held,
        # its repeats don't either (milestone 016).
        try:
            woke = c.woken_by("keyboard", self.KEYS.get(k) or "key", ev.isAutoRepeat())
        except Exception as e:  # noqa: BLE001
            self.error("key", e)
            woke = False
        if woke:
            self.refresh()
            return True
        if c.typing():
            if k == Qt.Key_V and mods & (Qt.ControlModifier | Qt.MetaModifier):
                self.wrap(c.type_text)(QGuiApplication.clipboard().text(), True)
                return True
            if k in (Qt.Key_Home, Qt.Key_End):
                self.wrap(c.caret_home_end)(k == Qt.Key_End)
                return True
            if k not in self.KEYS and ev.text() and ev.text().isprintable():
                self.wrap(c.type_text)(ev.text())
                return True
        action = self.KEYS.get(k)
        if action and (action in REPEATS or not ev.isAutoRepeat()):
            self.wrap(c.press)(action, "keyboard")
        return True

    def close(self):
        """Stop talking to everything (tests make several backends)."""
        self.closed = True
        self.power_wanted = False
        if self.power is not None:
            power, self.power = self.power, None
            close = getattr(power, "close", None)
            if callable(close):
                close()
        for s in (self.sup, self.inp, self.bt, self.system):
            s.close()
        for t in (self.launch_timer, self.freeze_timer, self.nudge_timer, self.sleep_fade, self.toast_timer):
            t.stop()
        self.toast_timed = None
