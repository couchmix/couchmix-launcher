"""Drawing nothing behind a game, and the frame records the bench reads.

labwc never tells a covered client to stop drawing (wlroots sends no
suspended state and no wl_surface.leave), and a launcher redrawing 1080p
behind a game cost the game two thirds of its frame rate in milestone 001.
So while a game is in front the Gate holds back the window's update
requests and exposes (Qt Wayland sends an expose on every configure, e.g.
losing focus), and QML pauses every animation on backend.frozen. Qt then
renders nothing at all.

Frames runs on the render thread. afterSynchronizing marks which frame
carries a state change, frameSwapped logs it as "painted", and tells the
backend when a clear frame is out (it freezes on that), and when the dim
or black veil over a sleeping screen is (milestone 016: it freezes on
that too); it also logs
first_frame, first_content, launch_shown (the starting screen is up),
hidden_frame (a frame swapped while the gate was closed: there should be
none), slow_swap (a swap that waited SLOW_SWAP_S or more: Qt Wayland waits
up to 100 ms for the last frame's callback, which a covered window never
gets, so this is a frame drawn under the game; timed only while a game
may be over us, see backend.watch_swaps) and, every 3 s while anything
animates,
"frames" {n, p50_ms, p95_ms, p99_ms, max_ms, dropped, hitches, ui_*,
anims}. Frame times are swap to swap, not presentation. No Python may
block the GUI thread with the GIL held while these run, or both threads
stop: that's why the gate is an event filter and replays what it held by
posting, never sending.
"""

import threading
import time

try:
    from PySide6.QtCore import QEvent, QObject, QSize, QTimer
    from PySide6.QtGui import QExposeEvent, QGuiApplication, QRegion, QResizeEvent, QWindow
except ImportError:  # the logic tests run without Qt
    QObject = object
    QEvent = QSize = QTimer = QExposeEvent = QGuiApplication = QRegion = QResizeEvent = QWindow = None

FRAMES_EVERY_S = 3.0
SLOW_SWAP_S = 0.08


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


class Gate(QObject):
    """Closed while a game is in front: the window gets no update requests,
    exposes or resizes. Also hands key presses and focus changes to the
    backend, and keeps a fullscreen window its screen's size (fit).

    Still while a Resume is on its way: update requests pass, so the clear
    frame is drawn, but exposes and resizes are held. The supervisor puts
    the game in front before it says so, and losing focus brings a
    configure, so an expose, while the gate is still open. Qt renders an
    expose's frame with the GUI thread waiting, and that frame's swap waits
    up to 100 ms for the frame callback of the one before, which the
    covered window never gets: the GUI thread stopped for 100 ms after
    every Resume."""

    HELD = (QEvent.Type.UpdateRequest, QEvent.Type.Expose, QEvent.Type.Resize) if QEvent is not None else ()
    HELD_STILL = (QEvent.Type.Expose, QEvent.Type.Resize) if QEvent is not None else ()

    def __init__(self, view, backend):
        super().__init__()
        self.view, self.backend = view, backend
        self.closed = False
        self.still = False
        self.held = set()
        self.fit_due = False
        self.screen = None
        view.screenChanged.connect(lambda s: (self.watch_screen(s), self.fit_soon()))
        self.watch_screen(view.screen())

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Type.KeyPress:
            return self.backend.key(ev)
        if t in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.backend.focus_changed(t == QEvent.Type.FocusIn)
        if (self.closed and t in self.HELD) or (self.still and t in self.HELD_STILL):
            self.held.add(t)
            return True
        if t == QEvent.Type.Resize and self.misfit(ev.size()):
            # A configure with a size labwc kept from before (fit): not
            # laid out at it, so nothing is drawn zoomed meanwhile.
            self.fit_soon()
            return True
        return False

    def watch_screen(self, screen):
        """The window's screen changing size (a mode set), or another
        screen: fitted to it, for a configure that came before Qt knew the
        screen's new size."""
        if self.screen is not None:
            try:
                self.screen.geometryChanged.disconnect(self.screen_changed)
            except (RuntimeError, TypeError):
                pass
        self.screen = screen
        if screen is not None:
            screen.geometryChanged.connect(self.screen_changed)

    def screen_changed(self, *_):
        self.fit_soon()

    def fit_soon(self):
        """fit, once this event is through: posted, never from inside Qt's
        own resize."""
        if not self.fit_due:
            self.fit_due = True
            QTimer.singleShot(0, self.fit_now)

    def fit_now(self):
        self.fit_due = False
        if not self.closed and not self.still:
            self.fit()

    def close(self):
        self.closed = True

    def set_still(self, still):
        self.still = still
        if not still and not self.closed and self.held:
            self.replay()

    def open(self):
        self.closed = False
        if self.fit():
            self.held.discard(QEvent.Type.Resize)  # the fit's own comes with the new size
        self.replay()

    def misfit(self, size):
        """Fullscreen at a size other than its screen's (not the empty one
        Qt has while no output is connected)."""
        screen = self.view.screen()
        want = screen.size() if screen else QSize()
        return self.view.visibility() == QWindow.Visibility.FullScreen and not want.isEmpty() and size != want

    def fit(self):
        """Fullscreen, the window takes its screen's size if it has another.
        labwc waits 100 ms for a frame at the size it configures, then
        takes the window to be the size it last drew, and a closed gate
        draws nothing. So a mode and back while closed left the window at
        the first: the TV, turned on with the screen off, came back at its
        own 4K, couchmix-system set 1080p again 0.6 s later, and labwc sent
        nothing for a size it thought we had. The launcher woke at 4K on a
        1080p screen, its top-left quarter on the TV. Drawn at the screen's
        size, labwc takes that. Not to the empty screen Qt has while no
        output is connected.

        That isn't the end of it (the review of the hands-on fixes):
        wlroots keeps the 4K labwc asked for, and labwc only puts it right
        when a frame comes at a size other than the one it has, which 1080p
        isn't. So its next configure for anything else (focus, when Home
        comes back from a game) says 4K again. Any resize while the gate is
        open is checked too (eventFilter), and so is the screen's size
        changing: the 4K frame Qt draws for it is followed by one at the
        screen's size, which labwc takes, and its kept size with it."""
        if not self.misfit(self.view.size()):
            return False
        size = self.view.screen().size()
        self.backend.log("window_fit", was=[self.view.width(), self.view.height()], size=[size.width(), size.height()])
        self.view.resize(size)
        return True

    def nudge(self):
        """An update request posted to the window, so Qt Wayland's hold on
        them (a frame callback that never comes) doesn't apply: see
        backend.CLEAR_NUDGE_MS. Not while closed, which would hold it."""
        if not self.closed:
            QGuiApplication.postEvent(self.view, QEvent(QEvent.Type.UpdateRequest))

    def replay(self):
        """Replay what was held, posted rather than sent: a synchronous
        expose would block this thread on the render thread with the GIL
        held."""
        if QEvent.Type.Resize in self.held:
            QGuiApplication.postEvent(self.view, QResizeEvent(self.view.size(), QSize()))
        if QEvent.Type.Expose in self.held:
            region = QRegion(0, 0, self.view.width(), self.view.height()) if self.view.isExposed() else QRegion()
            QGuiApplication.postEvent(self.view, QExposeEvent(region))
        self.held.clear()
        self.view.update()


class Frames:
    """Frame bookkeeping on the render thread. synced() runs while the GUI
    thread is blocked in the scene graph's sync, so reading the backend's
    fields there is safe."""

    def __init__(self, backend, log, period):
        self.b, self.log = backend, log
        self.period = period
        self.main_ident = threading.get_ident()
        self.first = True
        self.content = False
        self.count = 0  # frames swapped, ever
        self.frozen_count = 0  # ... of them synced with the gate closed (hidden_frame: there should be none)
        self.sync_frozen = False
        self.sync_look = None
        self.sync_seq = 0
        self.sync_state = "idle"
        self.sync_launch_cmd = False
        self.launch_seq = None  # the look_seq whose starting screen was logged
        self.sync_sleep = 0  # the backend's sleep_done at the sync: a veil whose fade is over
        self.sleep_said = 0  # the last of those reported out
        self.paint = None
        self.rendered = None  # when the frame being swapped was rendered
        self.restart = False  # set by the GUI thread when the gate opens
        self.last = None
        self.prev_anims = self.sync_anims = False
        self.prev_ui = self.sync_ui = False
        self.window_start = None
        self.dts = []
        self.ui_dts = []  # intervals while something besides the background loops moved
        self.names = set()

    def synced(self):
        b = self.b
        c = b.console
        self.sync_frozen = b.gate.closed
        self.sync_look = b.look_
        self.sync_seq = b.look_seq
        self.sync_state = c.state
        self.sync_launch_cmd = bool(c.launch_cmd)
        self.sync_sleep = b.sleep_done
        self.sync_anims = bool(b.anims)
        self.sync_ui = any(n not in b.LOOPS for n in b.anims)
        self.names.update(b.anims)
        if self.restart:
            # The gap since the last frame was the game's time in front.
            self.restart = False
            self.prev_anims = self.prev_ui = False
        if b.pending_paint is not None:
            self.paint = b.pending_paint
            b.pending_paint = None

    def rendered_now(self):  # afterRendering, while the backend watches swaps
        self.rendered = time.monotonic()

    def swapped(self):
        t = time.monotonic()
        self.count += 1
        rendered, self.rendered = self.rendered, None
        if rendered is not None and t - rendered >= SLOW_SWAP_S:
            self.log("slow_swap", t=t, ms=round((t - rendered) * 1000, 1), look=self.sync_look,
                     state=self.sync_state)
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
            self.frozen_count += 1
            self.log("hidden_frame", t=t, state=self.sync_state, swaps=self.count)
        if self.paint is not None:
            self.log("painted", t=t, state=self.paint)
            self.paint = None
        if self.sync_look == "clear":
            self.b.clearDrawn.emit(self.sync_seq)
            if self.sync_launch_cmd:
                self.b.cleared.emit()
        if self.sync_sleep != self.sleep_said:
            # The screen's veil at its end (dim, or black before the output
            # goes off): the backend freezes on this frame.
            self.sleep_said = self.sync_sleep
            self.b.sleepDrawn.emit(self.sync_sleep)
        if self.sync_look == "launching" and self.launch_seq != self.sync_seq:
            self.launch_seq = self.sync_seq
            self.log("launch_shown", t=t, state=self.sync_state)
            self.b.launchDrawn.emit()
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
