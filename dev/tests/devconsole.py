"""An isolated microsandbox for opt-in production console tests."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import uuid

DEV = Path(__file__).resolve().parents[1]
REPO = str(DEV.parent)
sys.path.insert(0, str(DEV))
import rfb  # noqa: E402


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
        return rfb.Frame(width, height, pixels)
