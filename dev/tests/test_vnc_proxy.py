#!/usr/bin/env python3
"""dev/console/vnc-proxy between a fake wayvnc (test_rfb's FakeServer) and
two clients: dev/rfb.py, passed through, and one that opens the way macOS
Screen Sharing does (recorded from Screen Sharing on macOS 15.7). No
Docker.

  python3 -m unittest discover -s dev/tests -p test_vnc_proxy.py -v
"""

import importlib.machinery
import importlib.util
import os
import socket
import struct
import threading
import unittest
import zlib

from devconsole import REPO, rfb
from test_rfb import BLUE, RED, FakeServer, bgrx

PATH = os.path.join(REPO, "dev", "console", "vnc-proxy")
loader = importlib.machinery.SourceFileLoader("vnc_proxy", PATH)
spec = importlib.util.spec_from_loader("vnc_proxy", loader)
vnc_proxy = importlib.util.module_from_spec(spec)
loader.exec_module(vnc_proxy)

# What Screen Sharing sent, in order, after authenticating: its encodings
# (Apple's own, zlib, ZRLE, cursor, desktop size) and a 32-bit pixel
# format at depth 32.
APPLE_ENCODINGS = (1011, 1002, 6, 16, -239, 1104, 1100, -223, 1101, 1105, 1107, 1109, 1110)
APPLE_PIXELS = struct.pack(">BBBBHHHBBB3x", 32, 32, 0, 1, 255, 255, 255, 16, 8, 0)


class ScreenSharingLike:
    """The client side of what Screen Sharing does: RFB 3.3, VNC
    authentication, then its encodings and pixel format, then one whole
    frame. Returns the first update's rectangles as (x, y, w, h, encoding)."""

    def __init__(self, port, timeout=10):
        self.s = socket.create_connection(("127.0.0.1", port), timeout=timeout)

    def recv(self, n):
        return vnc_proxy.recv(self.s, n)

    def handshake(self):
        assert self.recv(12).startswith(b"RFB 003.")
        self.s.sendall(b"RFB 003.003\n")
        (kind,) = struct.unpack(">I", self.recv(4))
        assert kind == 2, f"security type {kind}, not VNC authentication"
        self.recv(16)
        self.s.sendall(bytes(range(16)))  # any answer
        assert struct.unpack(">I", self.recv(4))[0] == 0
        self.s.sendall(b"\x01")
        self.width, self.height = struct.unpack(">HH", self.recv(4))
        self.recv(16)
        (n,) = struct.unpack(">I", self.recv(4))
        self.name = self.recv(n)
        encs = struct.pack(f">BxH{len(APPLE_ENCODINGS)}i", 2, len(APPLE_ENCODINGS), *APPLE_ENCODINGS)
        self.s.sendall(encs + b"\x00\x00\x00\x00" + APPLE_PIXELS + encs)

    def first_update(self):
        self.s.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, self.width, self.height))
        while True:
            (kind,) = self.recv(1)
            if kind == 0:
                break
            assert kind == 2, f"message {kind}"  # a Bell
        (n,) = struct.unpack(">xH", self.recv(3))
        rects = []
        for _ in range(n):
            x, y, w, h, enc = struct.unpack(">HHHHi", self.recv(12))
            if enc == 0:
                self.pixels = self.recv(w * h * 4)
            rects.append((x, y, w, h, enc))
        return rects

    def close(self):
        self.s.close()


class Proxy(unittest.TestCase):
    def start(self, server):
        server.start()
        lsock = socket.socket()
        lsock.bind(("127.0.0.1", 0))
        lsock.listen(1)
        self.addCleanup(lsock.close)

        def accept():
            c, _ = lsock.accept()
            vnc_proxy.serve(c, ("127.0.0.1", server.port))
        threading.Thread(target=accept, daemon=True).start()
        return lsock.getsockname()[1]

    def test_screen_sharing_gets_in_without_zrle(self):
        whole = bgrx(*RED) * 8
        srv = FakeServer(updates=[[(0, 0, 4, 2, 0, whole)]])
        c = ScreenSharingLike(self.start(srv))
        self.addCleanup(c.close)
        c.handshake()
        self.assertEqual((c.width, c.height, c.name), (4, 2, b"fake"))
        self.assertEqual(c.first_update(), [(0, 0, 4, 2, 0)])
        self.assertEqual(c.pixels, whole)
        self.assertEqual(srv.got["encodings"], tuple(e for e in APPLE_ENCODINGS if e != 16))
        self.assertEqual(srv.got["pixel_format"], APPLE_PIXELS, "its pixel format goes through as it is")

    def test_keys_from_screen_sharing_go_through(self):
        srv = FakeServer()
        c = ScreenSharingLike(self.start(srv))
        c.handshake()
        c.s.sendall(struct.pack(">BBxxI", 4, 1, 0xFFBE) + struct.pack(">BBHH", 5, 0, 10, 10)
                    + struct.pack(">BBxxI", 4, 0, 0xFFBE))
        c.close()
        srv.done.wait(5)
        self.assertEqual(srv.got["keys"], [(1, 0xFFBE), (0, 0xFFBE)])

    def test_an_extended_clipboard_message_doesnt_stop_the_keys(self):
        srv = FakeServer()
        c = ScreenSharingLike(self.start(srv))
        c.handshake()
        # Extended clipboard: a negative length, then that many bytes (the
        # flags word for "provide text" and its zlib'd text).
        body = struct.pack(">I", 0x08000001) + zlib.compress(struct.pack(">I", 6) + b"hello\0")
        c.s.sendall(struct.pack(">B3xi", 6, -len(body)) + body + struct.pack(">BBxxI", 4, 1, 0xFF0D)
                    + struct.pack(">B3xI", 6, 2) + b"hi" + struct.pack(">BBxxI", 4, 0, 0xFF0D))
        c.close()
        srv.done.wait(5)
        self.assertEqual(srv.got["cut"], [body, b"hi"])
        self.assertEqual(srv.got["keys"], [(1, 0xFF0D), (0, 0xFF0D)])

    def test_other_clients_pass_through(self):
        whole = bgrx(*BLUE) * 8
        srv = FakeServer(updates=[[(0, 0, 4, 2, 0, whole)]])
        c = rfb.RFB(port=self.start(srv), timeout=5, warmup=0)
        self.addCleanup(c.close)
        self.assertEqual(c.snapshot().pixel(3, 1), BLUE)
        self.assertEqual(srv.got["encodings"], (0, -223))


if __name__ == "__main__":
    unittest.main()
