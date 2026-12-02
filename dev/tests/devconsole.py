"""An isolated microsandbox for opt-in production console tests."""
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import uuid
import zlib

DEV = Path(__file__).resolve().parents[1]
REPO = str(DEV.parent)
sys.path.insert(0, str(DEV))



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


class Console:
    def __init__(self, image):
        self.name = "cmx-image-test-" + uuid.uuid4().hex
        self.volume = self.name + "-state"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.env = dict(os.environ, COUCHMIX_DEV_IMAGE=image, COUCHMIX_DEV_CONTAINER=self.name,
                        COUCHMIX_DEV_PORT=str(self.port), COUCHMIX_DEV_VOLUME=self.volume,
                        MSB_BACKEND="local")

    def cli(self, *args):
        subprocess.run([sys.executable, str(DEV / "couchmix-dev"), *args, "--target", "sim"],
                       env=self.env, check=True, timeout=1800)

    def close(self):
        # Only the uniquely named sandbox and volume created by this fixture.
        try:
            self.cli("down")
        finally:
            for args in (["--local", "remove", self.name], ["volume", "remove", self.volume]):
                subprocess.run(["msb", *args], env=self.env, timeout=45, check=False)

    def screen(self):
        raw = subprocess.check_output(
            ["msb", "--local", "exec", "--stream", "--no-stdin", "-q", "--user", "couch",
             "-e", "XDG_RUNTIME_DIR=/tmp/xdg", "-e", "WAYLAND_DISPLAY=wayland-0",
             self.name, "--", "grim", "-t", "ppm", "-"], env=self.env, timeout=15)
        kind, size, levels, pixels = raw.split(b"\n", 3)
        width, height = map(int, size.split())
        if kind != b"P6" or levels != b"255" or len(pixels) != width * height * 3:
            raise ValueError("incomplete compositor frame")
        return Frame(width, height, pixels)
