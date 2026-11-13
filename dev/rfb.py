#!/usr/bin/env python3
"""A small VNC client (RFB 3.8), standard library only, for the dev
console's tests and for a look without Screen Sharing.

  python3 dev/rfb.py [--port 5901] shot out.png      one frame, as PNG
  python3 dev/rfb.py keys F1 Return [--gap 0.3]      tap keys in order
  python3 dev/rfb.py rate [--seconds 5]              frames the server sends

It speaks only what the tests need: no authentication (the console's
wayvnc has none, on the Mac's loopback), raw encoding, key events and
the clipboard.
Runs on Python 3.9 or later.
"""

import argparse
import socket
import struct
import sys
import time
import zlib

# X11 keysyms (RFB key events carry them).
KEYSYMS = {
    "BackSpace": 0xFF08, "Tab": 0xFF09, "Return": 0xFF0D, "Escape": 0xFF1B,
    "Home": 0xFF50, "Left": 0xFF51, "Up": 0xFF52, "Right": 0xFF53, "Down": 0xFF54,
    "Page_Up": 0xFF55, "Page_Down": 0xFF56, "End": 0xFF57, "Delete": 0xFFFF,
    "Shift_L": 0xFFE1, "Shift_R": 0xFFE2, "Control_L": 0xFFE3, "Alt_L": 0xFFE9,
    "space": 0x20,
}
KEYSYMS.update({f"F{n}": 0xFFBE + n - 1 for n in range(1, 13)})

RAW = 0
DESKTOP_SIZE = -223  # pseudo-encoding: the server may resize the framebuffer


def keysym(name):
    """A key's keysym: a name from KEYSYMS, or one printable character."""
    if name in KEYSYMS:
        return KEYSYMS[name]
    if len(name) == 1 and 0x20 <= ord(name) <= 0x7E:
        return ord(name)
    raise ValueError(f"unknown key {name!r}")


class Frame:
    """A framebuffer: width, height, and rgb (3 bytes a pixel, rows top to
    bottom)."""

    def __init__(self, width, height, rgb):
        self.width, self.height, self.rgb = width, height, rgb

    def pixel(self, x, y):
        i = (y * self.width + x) * 3
        return tuple(self.rgb[i:i + 3])

    def colors(self, step=4):
        """{(r, g, b): count} over every step-th pixel of every step-th row:
        a quick histogram for telling screens apart."""
        out = {}
        w, rgb = self.width, self.rgb
        for y in range(0, self.height, step):
            row = rgb[y * w * 3:(y + 1) * w * 3]
            for i in range(0, len(row), 3 * step):
                c = (row[i], row[i + 1], row[i + 2])
                out[c] = out.get(c, 0) + 1
        return out

    def share(self, pred, step=4):
        """The fraction of sampled pixels whose color passes pred."""
        hist = self.colors(step)
        total = sum(hist.values())
        return sum(n for c, n in hist.items() if pred(c)) / total if total else 0.0

    def crop(self, x, y, w, h):
        rows = [self.rgb[((y + j) * self.width + x) * 3:((y + j) * self.width + x + w) * 3] for j in range(h)]
        return Frame(w, h, b"".join(rows))

    def png(self, level=1):
        """PNG bytes: 8-bit RGB, no filtering, one IDAT."""
        stride = self.width * 3
        raw = b"".join(b"\x00" + self.rgb[y * stride:(y + 1) * stride] for y in range(self.height))

        def chunk(kind, data):
            return (struct.pack(">I", len(data)) + kind + data
                    + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

        return (b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, level))
                + chunk(b"IEND", b""))

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.png())


class RFBError(Exception):
    pass


class RFB:
    """One connection. frame() asks for and returns the whole screen;
    key() and tap() type.

    wayvnc captures the screen only while someone is connected, and until
    its first capture it serves what it had: a blank screen, or the last
    client's last frame. So a new connection waits warmup seconds, then
    asks for whole frames only: an incremental request left unanswered (no
    change) would be answered later, ahead of the next frame asked for."""

    def __init__(self, host="127.0.0.1", port=5901, timeout=10.0, warmup=0.3):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.handshake()
            self.frame()  # starts the capture
        except BaseException:
            self.sock.close()
            raise
        time.sleep(warmup)

    def close(self):
        self.sock.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ── wire ──
    def recv(self, n):
        buf = bytearray(n)
        view = memoryview(buf)
        got = 0
        while got < n:
            k = self.sock.recv_into(view[got:], n - got)
            if not k:
                raise RFBError("the server closed the connection")
            got += k
        return bytes(buf)

    def unpack(self, fmt):
        return struct.unpack(fmt, self.recv(struct.calcsize(fmt)))

    def reason(self):
        (n,) = self.unpack(">I")
        return self.recv(n).decode("utf-8", "replace")

    def handshake(self):
        version = self.recv(12)
        if not version.startswith(b"RFB 003."):
            raise RFBError(f"not a VNC server: {version!r}")
        self.sock.sendall(b"RFB 003.008\n")
        (n,) = self.unpack(">B")
        if n == 0:
            raise RFBError(f"refused: {self.reason()}")
        types = self.recv(n)
        if 1 not in types:  # 1: None
            raise RFBError(f"the server wants a password (security types {list(types)})")
        self.sock.sendall(b"\x01")
        (result,) = self.unpack(">I")
        if result != 0:
            raise RFBError(f"refused: {self.reason()}")
        self.sock.sendall(b"\x01")  # ClientInit: share the desktop
        self.width, self.height = self.unpack(">HH")
        self.recv(16)  # the server's pixel format: ours replaces it
        (n,) = self.unpack(">I")
        self.name = self.recv(n).decode("utf-8", "replace")
        # 32 bits a pixel, little-endian, red at bit 16: B, G, R, X in memory.
        fmt = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        self.sock.sendall(b"\x00\x00\x00\x00" + fmt)
        encs = (RAW, DESKTOP_SIZE)
        self.sock.sendall(struct.pack(">BxH", 2, len(encs)) + struct.pack(f">{len(encs)}i", *encs))
        self.fb = bytearray(self.width * self.height * 4)

    # ── screen ──
    def request(self, incremental=False):
        self.sock.sendall(struct.pack(">BBHHHH", 3, int(incremental), 0, 0, self.width, self.height))

    def update(self):
        """Read messages up to and including one FramebufferUpdate, into
        self.fb. Returns the rectangles it had."""
        while True:
            (kind,) = self.unpack(">B")
            if kind == 0:
                break
            if kind == 1:  # SetColourMapEntries: not for a true-colour format
                _, n = self.unpack(">xHH")
                self.recv(6 * n)
            elif kind == 2:  # Bell
                pass
            elif kind == 3:  # ServerCutText
                self.unpack(">3x")
                self.reason()
            else:
                raise RFBError(f"unexpected message type {kind}")
        (n,) = self.unpack(">xH")
        rects = []
        for _ in range(n):
            x, y, w, h, enc = self.unpack(">HHHHi")
            if enc == RAW:
                data = self.recv(w * h * 4)
                cw = min(w, max(0, self.width - x))
                ch = min(h, max(0, self.height - y))
                if cw > 0 and ch > 0:
                    stride = self.width * 4
                    for j in range(ch):
                        at = (y + j) * stride + x * 4
                        self.fb[at:at + cw * 4] = data[j * w * 4:j * w * 4 + cw * 4]
            elif enc == DESKTOP_SIZE:
                self.width, self.height = w, h
                self.fb = bytearray(w * h * 4)
            else:
                raise RFBError(f"unasked-for encoding {enc}")
            rects.append((x, y, w, h, enc))
        return rects

    def frame(self):
        """The screen now: a whole-frame request is answered at once."""
        self.request(False)
        self.update()
        return self.snapshot()

    def wait(self, pred, timeout=10.0, every=0.1):
        """The first frame pred accepts, or None once timeout has passed
        (then self.last is the last frame seen)."""
        deadline = time.monotonic() + timeout
        while True:
            self.last = self.frame()
            if pred(self.last):
                return self.last
            if time.monotonic() > deadline:
                return None
            time.sleep(every)

    def snapshot(self):
        fb, rgb = self.fb, bytearray(self.width * self.height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = fb[2::4], fb[1::4], fb[0::4]
        return Frame(self.width, self.height, bytes(rgb))

    # ── keyboard ──
    def key(self, name, down):
        self.sock.sendall(struct.pack(">BBxxI", 4, int(down), keysym(name)))

    def tap(self, name, hold=0.05):
        self.key(name, True)
        time.sleep(hold)
        self.key(name, False)

    # ── clipboard ──
    def cut(self, text):
        """Put text on the server's clipboard (ClientCutText), as a viewer
        does when the Mac's clipboard changes. RFB's text is Latin-1."""
        data = text.encode("latin-1")
        self.sock.sendall(struct.pack(">B3xI", 6, len(data)) + data)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5901)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("shot", help="save one frame as PNG")
    s.add_argument("out")
    k = sub.add_parser("keys", help="tap keys in order: F1, Return, Escape, Up, a, ...")
    k.add_argument("names", nargs="+")
    k.add_argument("--gap", type=float, default=0.3, help="seconds between keys")
    k.add_argument("--hold", type=float, default=0.05)
    r = sub.add_parser("rate", help="count the updates the server sends while the screen changes")
    r.add_argument("--seconds", type=float, default=5.0)
    a = p.parse_args(argv)
    try:
        with RFB(a.host, a.port) as c:
            if a.cmd == "shot":
                c.frame().save(a.out)
                print(f"{a.out}: {c.width}x{c.height} from {c.name!r}")
            elif a.cmd == "keys":
                for i, name in enumerate(a.names):
                    if i:
                        time.sleep(a.gap)
                    c.tap(name, a.hold)
            else:
                c.frame()
                n, t0 = 0, time.monotonic()
                while time.monotonic() - t0 < a.seconds:
                    c.request(incremental=True)
                    c.update()
                    n += 1
                took = time.monotonic() - t0
                print(f"{n} updates in {took:.1f} s: {n / took:.1f}/s")
    except (OSError, RFBError, ValueError) as e:
        print(f"rfb: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
