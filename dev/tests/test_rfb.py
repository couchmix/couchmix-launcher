#!/usr/bin/env python3
"""dev/rfb.py against a fake VNC server in a thread: the handshake, raw
rectangles, a resize, PNG output, key events and the clipboard. No Docker.

  python3 -m unittest discover -s dev/tests -p test_rfb.py -v
"""

import socket
import struct
import threading
import unittest
import zlib

from devconsole import rfb


def bgrx(r, g, b):
    return bytes((b, g, r, 0))


class FakeServer(threading.Thread):
    """Answers one client. Each whole-frame request gets self.updates[i]:
    a list of (x, y, w, h, encoding, payload)."""

    def __init__(self, width=4, height=2, security=(1,), updates=()):
        super().__init__(daemon=True)
        self.lsock = socket.socket()
        self.lsock.bind(("127.0.0.1", 0))
        self.lsock.listen(1)
        self.port = self.lsock.getsockname()[1]
        self.width, self.height, self.security = width, height, security
        self.updates = list(updates)
        self.got = {"pixel_format": None, "encodings": None, "keys": [], "requests": [], "cut": []}
        self.done = threading.Event()

    def recv(self, n):
        buf = b""
        while len(buf) < n:
            d = self.c.recv(n - len(buf))
            if not d:
                raise EOFError
            buf += d
        return buf

    def run(self):
        self.c, _ = self.lsock.accept()
        try:
            self.serve()
        except EOFError:
            pass
        finally:
            self.c.close()
            self.lsock.close()
            self.done.set()

    def serve(self):
        c = self.c
        c.sendall(b"RFB 003.008\n")
        assert self.recv(12) == b"RFB 003.008\n"
        c.sendall(bytes([len(self.security), *self.security]))
        if 1 not in self.security:
            return
        assert self.recv(1) == b"\x01"
        c.sendall(struct.pack(">I", 0))
        self.recv(1)  # ClientInit
        name = b"fake"
        c.sendall(struct.pack(">HH", self.width, self.height) + b"\x10" * 16 + struct.pack(">I", len(name)) + name)
        while True:
            (kind,) = self.recv(1)
            if kind == 0:
                self.got["pixel_format"] = self.recv(19)[3:]
            elif kind == 2:
                (n,) = struct.unpack(">xH", self.recv(3))
                self.got["encodings"] = struct.unpack(f">{n}i", self.recv(4 * n))
            elif kind == 3:
                self.got["requests"].append(struct.unpack(">BHHHH", self.recv(9)))
                rects = self.updates.pop(0) if self.updates else []
                c.sendall(b"\x02")  # a Bell first: the client skips it
                c.sendall(struct.pack(">BxH", 0, len(rects)))
                for x, y, w, h, enc, payload in rects:
                    c.sendall(struct.pack(">HHHHi", x, y, w, h, enc) + payload)
            elif kind == 4:
                down, key = struct.unpack(">BxxI", self.recv(7))
                self.got["keys"].append((down, key))
            elif kind == 5:
                self.recv(5)  # a pointer event
            elif kind == 6:
                # Negative: an extended clipboard message of -n bytes.
                (n,) = struct.unpack(">3xi", self.recv(7))
                self.got["cut"].append(self.recv(abs(n)))
            else:
                raise AssertionError(f"client message {kind}")


def png_pixels(data):
    """(width, height, rgb) back out of the PNGs Frame.png writes."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    at, chunks = 8, {}
    while at < len(data):
        (n,) = struct.unpack(">I", data[at:at + 4])
        kind, body = data[at + 4:at + 8], data[at + 8:at + 8 + n]
        (crc,) = struct.unpack(">I", data[at + 8 + n:at + 12 + n])
        assert crc == zlib.crc32(kind + body) & 0xFFFFFFFF
        chunks[kind] = body
        at += 12 + n
    w, h, depth, color = struct.unpack(">IIBB", chunks[b"IHDR"][:10])
    assert (depth, color) == (8, 2)
    raw = zlib.decompress(chunks[b"IDAT"])
    rows = [raw[y * (w * 3 + 1):(y + 1) * (w * 3 + 1)] for y in range(h)]
    assert all(r[0] == 0 for r in rows)
    return w, h, b"".join(r[1:] for r in rows)


RED, GREEN, BLUE, WHITE = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)


class Client(unittest.TestCase):
    def connect(self, server):
        server.start()
        c = rfb.RFB(port=server.port, timeout=5, warmup=0)
        self.addCleanup(c.close)
        return c

    def test_a_whole_frame_in_raw(self):
        whole = b"".join(bgrx(*p) for p in [RED, GREEN, BLUE, WHITE] * 2)
        srv = FakeServer(updates=[[(0, 0, 4, 2, 0, whole)]])
        c = self.connect(srv)
        f = c.snapshot()
        self.assertEqual((f.width, f.height), (4, 2))
        self.assertEqual([f.pixel(x, 1) for x in range(4)], [RED, GREEN, BLUE, WHITE])
        self.assertEqual(c.name, "fake")
        # 32 bits, depth 24, little-endian, true colour, 255 a channel, red at 16.
        self.assertEqual(srv.got["pixel_format"], struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
        self.assertEqual(srv.got["encodings"], (0, -223))
        self.assertEqual(srv.got["requests"][0], (0, 0, 0, 4, 2), "a whole-frame request")

    def test_rectangles_land_where_they_say(self):
        whole = bgrx(*BLUE) * 8
        patch = bgrx(*RED) + bgrx(*GREEN)
        srv = FakeServer(updates=[[(0, 0, 4, 2, 0, whole)], [(1, 1, 2, 1, 0, patch)]])
        c = self.connect(srv)
        f = c.frame()
        self.assertEqual([f.pixel(x, 1) for x in range(4)], [BLUE, RED, GREEN, BLUE])
        self.assertEqual([f.pixel(x, 0) for x in range(4)], [BLUE] * 4)

    def test_a_resize(self):
        srv = FakeServer(updates=[[], [(0, 0, 2, 1, -223, b""), (0, 0, 2, 1, 0, bgrx(*WHITE) * 2)]])
        c = self.connect(srv)
        f = c.frame()
        self.assertEqual((f.width, f.height, f.pixel(1, 0)), (2, 1, WHITE))

    def test_out_of_bounds_raw_rectangles_are_clipped_without_resizing_fb(self):
        """A RAW rectangle overflowing width/height (e.g. a resize race)
        must consume its wire bytes, clip in-bounds pixels, and never alter
        len(self.fb)."""
        srv = FakeServer(updates=[
            [(0, 0, 4, 2, 0, bgrx(*BLUE) * 8)],
            [
                # Shrinks desktop to 2x1, followed by a stale 4x2 RAW rect and completely OOB rects.
                (0, 0, 2, 1, -223, b""),
                (1, 0, 4, 2, 0, bgrx(*RED) + bgrx(*GREEN) * 7),
                (5, 0, 2, 2, 0, bgrx(*WHITE) * 4),
                (0, 3, 2, 2, 0, bgrx(*WHITE) * 4),
            ],
        ])
        c = self.connect(srv)
        f = c.frame()
        self.assertEqual(len(c.fb), 2 * 1 * 4)
        self.assertEqual((f.width, f.height), (2, 1))
        self.assertEqual([f.pixel(0, 0), f.pixel(1, 0)], [(0, 0, 0), RED])

    def test_png_round_trip(self):
        whole = b"".join(bgrx(*p) for p in [RED, GREEN, BLUE, WHITE, WHITE, BLUE, GREEN, RED])
        c = self.connect(FakeServer(updates=[[(0, 0, 4, 2, 0, whole)]]))
        f = c.snapshot()
        self.assertEqual(png_pixels(f.png()), (4, 2, f.rgb))

    def test_keys(self):
        srv = FakeServer()
        c = self.connect(srv)
        c.tap("F1", hold=0)
        c.key("Return", True)
        c.key("z", False)
        c.close()
        srv.done.wait(5)
        self.assertEqual(srv.got["keys"], [(1, 0xFFBE), (0, 0xFFBE), (1, 0xFF0D), (0, ord("z"))])

    def test_the_clipboard(self):
        srv = FakeServer()
        c = self.connect(srv)
        c.cut("https://example.com/caf\xe9.cmx")
        c.close()
        srv.done.wait(5)
        self.assertEqual(srv.got["cut"], [b"https://example.com/caf\xe9.cmx"])

    def test_a_password_is_refused_clearly(self):
        srv = FakeServer(security=(2,))
        srv.start()
        with self.assertRaisesRegex(rfb.RFBError, "password"):
            rfb.RFB(port=srv.port, timeout=5, warmup=0)

    def test_share_and_crop(self):
        f = rfb.Frame(2, 2, bytes(RED + GREEN + BLUE + RED))
        self.assertEqual(f.share(lambda p: p == RED, 1), 0.5)
        self.assertEqual(f.crop(1, 1, 1, 1).rgb, bytes(RED))

    def test_unknown_keys(self):
        with self.assertRaises(ValueError):
            rfb.keysym("Hyper_Q")

    def test_update_clips_oob_raw_rect_in_memory(self):
        import io
        import struct
        wire = io.BytesIO(
            b"\x00\x00" + struct.pack(">H", 3)
            + struct.pack(">HHHHi", 1, 0, 4, 2, 0) + (bgrx(*RED) + bgrx(*GREEN) * 7)
            + struct.pack(">HHHHi", 5, 0, 2, 2, 0) + bgrx(*WHITE) * 4
            + struct.pack(">HHHHi", 0, 3, 2, 2, 0) + bgrx(*WHITE) * 4
        )
        c = object.__new__(rfb.RFB)
        c.width, c.height = 2, 1
        c.fb = bytearray(2 * 1 * 4)
        c.recv = lambda n: wire.read(n)
        c.update()
        self.assertEqual(wire.read(), b"", "all wire bytes consumed")
        self.assertEqual(len(c.fb), 2 * 1 * 4, "framebuffer length unchanged")
        f = c.snapshot()
        self.assertEqual([f.pixel(0, 0), f.pixel(1, 0)], [(0, 0, 0), RED])


if __name__ == "__main__":
    unittest.main()
