#!/usr/bin/env python3
"""The dev console (milestone 008, tasks 1 and 2), seen and driven only
through VNC from the Mac, the way Screen Sharing does: dev/rfb.py reads
frames and types.

  - The launcher's library is on screen after up, to dev/rfb.py and to a
    client that opens the way Screen Sharing does.

Needs Docker and the couchmix-dev image (dev/Dockerfile says how to build
it); skips without them. From the repo root, with the Mac's own python3:

  python3 -m unittest discover -s dev/tests -v

Each class runs its own container and volume (couchmix-dev-test*), on a
free port, and removes both after. COUCHMIX_DEV_SHOTS=<dir> saves the
frames it checks as PNGs.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from devconsole import IMAGE, REPO, Console, have_image, rfb
from test_vnc_proxy import ScreenSharingLike

SHOTS = os.environ.get("COUCHMIX_DEV_SHOTS")

# The launcher's room palettes across day and night scenes
# (couchmix_launcher/theme.py): light and dark grounds, text inks and
# focused row/card fills.
GROUNDS = ((244, 244, 241), (18, 19, 22))
TEXT_LIGHT = (25, 25, 21)
TEXT_DARK = (245, 245, 244)
FOCUS_TINTS = ((255, 210, 168), (159, 222, 255), (96, 49, 33), (56, 242, 222))


def near(ref, tol=3):
    return lambda c: all(abs(a - b) <= tol for a, b in zip(c, ref))


def is_text(c):
    return near(TEXT_LIGHT, 8)(c) or near(TEXT_DARK, 12)(c)


def is_library(f):
    """The library as a fresh console has it: home, nothing suspended."""
    u = min(f.height / 1080, f.width / 1920)
    heading = f.crop(int(120 * u), int(45 * u), int(115 * u), int(42 * u))
    return heading.share(is_text, 1) > 0.05


def need_image(cls):
    return unittest.skipUnless(have_image(), "needs Docker and the couchmix-dev image (see dev/Dockerfile)")(cls)


class Base(unittest.TestCase):
    name = "couchmix-dev-test"

    @classmethod
    def setUpClass(cls):
        cls.con = Console(cls.name, cls.name + "-state")
        cls.con.kill()
        cls.con.drop_volume()

    @classmethod
    def tearDownClass(cls):
        cls.con.kill()
        cls.con.drop_volume()

    def shot(self, f, name):
        if SHOTS and f is not None:
            os.makedirs(SHOTS, exist_ok=True)
            f.save(os.path.join(SHOTS, f"{self.name}-{name}.png"))

    def see(self, pred, name, timeout=10.0):
        """Wait for a frame pred accepts; fail with the last one saved."""
        f = self.vnc.wait(pred, timeout=timeout, every=0.05)
        self.shot(f or self.vnc.last, name)
        self.assertIsNotNone(f, f"{name}: not on screen after {timeout}s"
                                f"{' (last frame in ' + SHOTS + ')' if SHOTS else ''}")
        return f

    def wait_log(self, name, pred, since, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hits = [e for e in self.con.jsonl(name, since) if pred(e)]
            if hits:
                return hits
            time.sleep(0.1)
        return []


@need_image
class Keyboard(Base):
    """One console for the whole flow, in order."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.con.up()
        cls.vnc = cls.con.vnc()

    @classmethod
    def tearDownClass(cls):
        cls.vnc.close()
        super().tearDownClass()

    def test_1_the_library_is_on_screen(self):
        f = self.see(is_library, "library", timeout=30)
        self.assertEqual((f.width, f.height), (1920, 1080))

    def test_1_screen_sharing_gets_in(self):
        """Opened the way Screen Sharing opens (RFB 3.3, VNC authentication,
        ZRLE wanted): through vnc-proxy, a whole frame in raw."""
        self.see(is_library, "library", timeout=30)
        c = ScreenSharingLike(self.con.port)
        try:
            c.handshake()
            self.assertEqual(c.first_update(), [(0, 0, 1920, 1080, 0)])
        finally:
            c.close()
        rgb = bytearray(1920 * 1080 * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = c.pixels[2::4], c.pixels[1::4], c.pixels[0::4]
        f = rfb.Frame(1920, 1080, bytes(rgb))
        self.shot(f, "screen-sharing")
        self.assertTrue(is_library(f))

if __name__ == "__main__":
    unittest.main()
