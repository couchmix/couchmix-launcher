#!/usr/bin/env python3
"""LineSocket (couchmix_launcher/sockets.py) against a real Unix socket, on
Qt's event loop. Needs PySide6, so it runs in the launcher test image
(console/sim/Dockerfile.launcher):

  python3 -m unittest tests.test_sockets      (from launcher/)
"""

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

try:
    from PySide6.QtCore import QCoreApplication

    from couchmix_launcher.sockets import LINE_MAX, LineSocket
except ImportError:
    LINE_MAX = 0
    LineSocket = None


@unittest.skipIf(LineSocket is None, "needs PySide6 (run it in the launcher test image)")
class LineSocketTest(unittest.TestCase):
    def setUp(self):
        self.app = QCoreApplication.instance() or QCoreApplication([])
        self.tmp = tempfile.mkdtemp(prefix="linesock-")
        self.path = os.path.join(self.tmp, "s.sock")
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(4)
        self.calls = []
        self.sending = False
        self.ls = LineSocket(self.path, lambda m: self.calls.append(("msg", m.get("event"))),
                             lambda: self.calls.append(("up", self.sending)),
                             lambda: self.calls.append(("down", self.sending)))

    def tearDown(self):
        self.ls.close()
        self.srv.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pump(self, until, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if until():
                return True
            time.sleep(0.01)
        return False

    def kinds(self, kind):
        return [c for c in self.calls if c[0] == kind]

    def test_on_down_never_runs_inside_send(self):
        """A write that finds the other end gone took the socket down from
        inside send(), and the owner's on_down ran in the middle of what it
        was sending: on the Pi the launcher then recorded a pairing session
        on a connection that had gone, and asked for none on the next."""
        self.assertTrue(self.pump(lambda: self.kinds("up")))
        conn, _ = self.srv.accept()
        conn.sendall(b'{"event": "hello"}\n')
        self.assertTrue(self.pump(lambda: self.kinds("msg")))
        conn.close()
        time.sleep(0.2)  # gone, and Qt hasn't looked yet
        self.sending = True
        sent = [self.ls.send(cmd="pair_start"), self.ls.send(cmd="list")]
        self.sending = False
        self.assertEqual(self.kinds("down"), [], "not from inside send()")
        self.assertFalse(sent[-1], "a send after it went says so")
        self.assertTrue(self.pump(lambda: self.kinds("down")))
        self.assertEqual(self.kinds("down"), [("down", False)])
        self.assertFalse(self.ls.up)
        # And it connects again.
        self.assertTrue(self.pump(lambda: len(self.kinds("up")) == 2))
        self.assertEqual(self.kinds("up"), [("up", False), ("up", False)])
        self.srv.accept()[0].close()

    def test_closed_for_good_says_nothing_more(self):
        self.assertTrue(self.pump(lambda: self.kinds("up")))
        self.ls.close()
        self.pump(lambda: False, timeout=0.3)
        self.assertEqual(self.kinds("down"), [])

    def test_oversized_frame_resets_and_reconnects_cleanly(self):
        self.check_oversized_frame(b"x" * (LINE_MAX + 64))

    def test_oversized_frame_with_newline(self):
        self.check_oversized_frame(b"x" * (LINE_MAX + 10) + b'\n{"ok": true}\n')

    def check_oversized_frame(self, frame):
        self.assertTrue(self.pump(lambda: self.kinds("up")))
        conn, _ = self.srv.accept()

        def send_oversized():
            try:
                conn.sendall(frame)
            except OSError:
                pass

        writer = threading.Thread(target=send_oversized, daemon=True)
        writer.start()
        try:
            self.assertTrue(self.pump(lambda: self.kinds("down")))
            self.assertEqual(self.ls.buf, b"")
        finally:
            conn.close()
            writer.join(timeout=2.0)
        self.assertTrue(self.pump(lambda: len(self.kinds("up")) == 2))
        conn2, _ = self.srv.accept()
        conn2.sendall(b'{"event": "after_reset"}\n')
        self.assertTrue(self.pump(lambda: ("msg", "after_reset") in self.calls))
        conn2.close()

    def test_close_inside_on_message_stops_reading_and_clears_buf(self):
        self.assertTrue(self.pump(lambda: self.kinds("up")))
        c1, _ = self.srv.accept()
        self.addCleanup(c1.close)
        seen = []
        ls2 = LineSocket(self.path, lambda m: (seen.append(m.get("n")), ls2.close() if m.get("n") == 1 else None))
        self.addCleanup(ls2.close)
        self.assertTrue(self.pump(lambda: ls2.up))
        c2, _ = self.srv.accept()
        self.addCleanup(c2.close)
        c2.sendall(b'{"n": 1}\n{"n": 2}\npartial')
        self.assertTrue(self.pump(lambda: bool(seen)))
        self.assertEqual(seen, [1])
        self.assertEqual(ls2.buf, b"")


if __name__ == "__main__":
    unittest.main()
