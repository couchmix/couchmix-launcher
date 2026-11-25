"""JSON lines over a Unix socket, on Qt's event loop: the supervisor,
couchmix-input and couchmix-bt all speak this."""

import json
import time

try:
    from PySide6.QtCore import QObject, QTimer
    from PySide6.QtNetwork import QLocalSocket
except ImportError:  # the logic tests run without Qt
    class QObject:
        def __init__(self, parent=None):
            self._parent = parent

    QTimer = QLocalSocket = None

RETRY_MS = 500
LINE_MAX = 1 << 20  # 1 MiB per JSON line before resetting the frame
# Older supervisors send a whole catalog in one reply. Match their client backlog limit.
SUPERVISOR_LINE_MAX = 8 << 20


class LineSocket(QObject):
    """Connects, and reconnects every half second for as long as it lives.
    on_message gets each line that's a JSON object."""

    def __init__(self, path, on_message, on_up=None, on_down=None, parent=None, *, line_max=LINE_MAX):
        super().__init__(parent)
        self.path = path
        self.line_max = line_max
        self.on_message, self.on_up, self.on_down = on_message, on_up, on_down
        self.up = False
        self.closed = False
        self.buf = b""
        self.sock = QLocalSocket(self)
        self.sock.connected.connect(self._connected)
        # Retries follow the state, not errorOccurred: Qt 6.8 emits that
        # while the socket still says Connecting, and a retry keyed on it
        # never happens if the server wasn't up yet.
        self.sock.stateChanged.connect(self._state)
        self.sock.readyRead.connect(self.ready)
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.setInterval(RETRY_MS)
        self.retry.timeout.connect(self._connect)
        # From the event loop: connecting can call on_up at once, before the
        # owner has finished setting up.
        QTimer.singleShot(0, self, self._connect)

    def _connect(self):
        if not self.closed and self.sock.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            self.sock.connectToServer(self.path)

    def _connected(self):
        self.up = True
        self.buf = b""
        if self.on_up:
            self.on_up()

    def _state(self, state):
        if state != QLocalSocket.LocalSocketState.UnconnectedState or self.closed:
            return
        was, self.up = self.up, False
        # on_down from the event loop, not from here: this runs inside
        # send() when the write finds the other end gone, and the owner's
        # on_down would land in the middle of whatever it was sending. On
        # the Pi, couchmix-bt restarting that way left the pairing screen
        # sure of a session nobody had, and nothing scanned (milestone 012).
        QTimer.singleShot(0, self, lambda: self._down(was))

    def _down(self, was):
        if self.closed:
            return
        if was and self.on_down:
            self.on_down()
        self.retry.start()

    def close(self):
        """Stop for good (tests make several launchers in one process)."""
        self.closed = True
        self.buf = b""
        self.retry.stop()
        self.sock.abort()

    def ready(self):
        while not self.closed:
            if hasattr(self.sock, "bytesAvailable") and hasattr(self.sock, "read"):
                if self.sock.bytesAvailable() <= 0:
                    break
                raw = self.sock.read(self.line_max + 1)
            else:
                raw = self.sock.readAll()
            chunk = bytes(raw.data() if hasattr(raw, "data") else raw)
            if not chunk:
                break
            self.buf += chunk
            while not self.closed and b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                if len(line) > self.line_max:
                    self.buf = b""
                    self.sock.abort()
                    return
                try:
                    msg = json.loads(line)
                except (ValueError, RecursionError):  # not JSON, or nested past Python's stack
                    continue
                if isinstance(msg, dict):
                    self.on_message(msg)
            if len(self.buf) > self.line_max:
                self.buf = b""
                self.sock.abort()
                return
            if not (hasattr(self.sock, "bytesAvailable") and hasattr(self.sock, "read")):
                break

    _read = ready

    def send(self, **msg):
        """True if it went, as far as we can tell: False if we're not
        connected, or the write found the other end gone."""
        if not self.up:
            return False
        msg.setdefault("t", time.monotonic())
        self.sock.write((json.dumps(msg) + "\n").encode())
        self.sock.flush()
        return self.up
