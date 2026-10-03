"""JSON lines over a Unix socket, on Qt's event loop: the supervisor,
couchmix-input and couchmix-bt all speak this."""

import json
import time

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QLocalSocket

RETRY_MS = 500


class LineSocket(QObject):
    """Connects, and reconnects every half second for as long as it lives.
    on_message gets each line that's a JSON object."""

    def __init__(self, path, on_message, on_up=None, on_down=None, parent=None):
        super().__init__(parent)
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
        self.retry.setInterval(RETRY_MS)
        self.retry.timeout.connect(self._connect)
        # From the event loop: connecting can call on_up at once, before the
        # owner has finished setting up.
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
