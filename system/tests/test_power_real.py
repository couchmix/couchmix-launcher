#!/usr/bin/env python3
"""Restart over a paused game, against the real supervisor and runner
(console/supervisor running the native savecart in its jail): couchmix-system
has the supervisor quit the game the way Quit does, the game writes its
save on the way out, and only then is logind called. Needs bwrap with user
namespaces, so it runs in the sim image with --privileged; from the repo
root:

  docker run --rm --privileged -v "$PWD":/repo -w /repo/system m5-sim:m021 sh -c \
    'CONSOLE=/repo/console . /repo/console/sim/start-labwc.sh && python3 -m unittest tests.test_power_real'
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "console", "tests"))

from test_library_kit import FIXTURES, Supervisor  # noqa: E402


def fixture_path(name):
    return os.path.join(FIXTURES, name)
from test_service import Base  # noqa: E402

SAVECART_MAGIC = 0x5A5EDA7A  # savecart's save: this, then a frame counter


def jail_works():
    if not shutil.which("bwrap"):
        return False
    return subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"],
                          capture_output=True).returncode == 0


def savecart_saving_on_quit(path):
    """The savecart fixture at path, run to save only as it quits."""
    with zipfile.ZipFile(path + ".src", "w") as out, zipfile.ZipFile(fixture_path("savecart.cmx")) as z:
        for info in z.infolist():
            data = z.read(info)
            if info.filename == "manifest.json":
                m = json.loads(data)
                m["exec"] = m["exec"][:1] + ["--save-every", "0"]
                data = json.dumps(m).encode()
            out.writestr(info, data)
    os.replace(path + ".src", path)


@unittest.skipUnless(jail_works() and os.environ.get("WAYLAND_DISPLAY"),
                     "needs bwrap with user namespaces and a compositor (the sim image, --privileged, "
                     "after console/sim/start-labwc.sh)")
class RestartOverAGame(Base):
    def run_cmd(self, args, **kw):
        if args[0] == "systemctl":
            # What's on disk at the moment logind would be asked.
            try:
                with open(self.save, "rb") as f:
                    self.save_at_logind = f.read()
            except OSError:
                self.save_at_logind = None
        return super().run_cmd(args, **kw)

    def test_the_save_is_on_disk_before_logind(self):
        self.restart_over_a_game(None)

    def test_a_second_profiles_game_saves_to_its_saves(self):
        # Milestone 017: the game is the profile's that launched it, and
        # its save on the way out is that profile's.
        self.restart_over_a_game("Sam")
        self.assertFalse(os.path.exists(os.path.join(self.real.dirs["saves"], "default", "dev-savecart")))

    def restart_over_a_game(self, profile):
        # The real bwrap; the game on the sim's headless labwc, as on the
        # console (SDL's offscreen driver with Mesa's llvmpipe never
        # finishes exiting, in the jail or out of it).
        real = self.real = Supervisor(os.path.join(self.tmp, "real"), extra=("--video-driver", "wayland"))
        savecart_saving_on_quit(os.path.join(real.dirs["carts"], "savecart.cmx"))
        self.save_at_logind = "not asked"
        sup = real.start()
        self.addCleanup(real.cleanup)
        pid = "default"
        if profile:
            pid = sup.call("add_profile", name=profile, color=2)["id"]
            self.assertTrue(sup.call("set_profile", id=pid)["ok"])
        self.save = os.path.join(real.dirs["saves"], pid, "dev-savecart", "savecart.sav")
        os.symlink(real.sock, os.path.join(self.tmp, "sup.sock"))  # where the service looks

        n = sup.mark()
        self.assertTrue(sup.call("launch", cart="savecart.cmx")["ok"])
        running = sup.wait(lambda m: m.get("event") == "state" and m.get("state") == "running", n, 20)
        self.assertTrue(running, real.output())
        time.sleep(1)  # some frames to count
        self.assertTrue(sup.call("home")["ok"])  # paused: the power menu is over the Home menu
        self.assertFalse(os.path.exists(self.save), "nothing saved until it quits")

        c = self.start(dry_run=False)
        deadline = time.monotonic() + 5
        while self.svc.sup_state != "paused" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.svc.sup_state, "paused")
        self.assertTrue(c.call("power", action="reboot")["ok"])
        self.assertTrue(c.state(lambda m: (m["power"] or {}).get("state") == "going", timeout=15), real.output())
        deadline = time.monotonic() + 5  # "going" goes out just before logind is asked
        while not self.logged("power_called") and time.monotonic() < deadline:
            time.sleep(0.05)

        self.assertIsInstance(self.save_at_logind, bytes, "saved before logind was asked")
        magic, frames = struct.unpack("<II", self.save_at_logind)
        self.assertEqual(magic, SAVECART_MAGIC)
        self.assertGreater(frames, 10)
        ended = [e for e in real.events() if e.get("kind") == "terminated"]
        self.assertEqual([e["reason"] for e in ended], ["quit"])
        self.assertEqual(self.logged("power_go")[0]["why"], "game_quit")


if __name__ == "__main__":
    unittest.main()
