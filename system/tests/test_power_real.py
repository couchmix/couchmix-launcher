#!/usr/bin/env python3
"""Restart over a paused game, against the real supervisor and runner
(spike/supervisor, wasmcart-run): couchmix-system has the supervisor quit
the game the way Quit does, the runner writes its save on the way out,
and only then is logind called. Needs wasmcart-run, so it runs in the sim
image; from the repo root:

  docker run --rm -v "$PWD":/repo -w /repo/system m5-sim python3 -m unittest tests.test_power_real
"""

import os
import shutil
import struct
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "spike", "tests"))

from test_library_kit import Supervisor, fixture  # noqa: E402
from test_service import Base  # noqa: E402

RUNNER = shutil.which("wasmcart-run")
SAVECART_MAGIC = 0x5A5EDA7A  # savecart's save: this, then a frame counter


@unittest.skipIf(RUNNER is None, "needs wasmcart-run (the couchmix-sim image has it)")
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
        self.assertFalse(os.path.exists(os.path.join(self.real.dirs["saves"], "default", "dev-savecart.sav")))

    def restart_over_a_game(self, profile):
        real = self.real = Supervisor(os.path.join(self.tmp, "real"), runner=RUNNER, save_every=0)  # saves only on exit
        with open(os.path.join(real.dirs["carts"], "savecart.wasc"), "wb") as f:
            f.write(fixture("savecart.wasc"))
        self.save_at_logind = "not asked"
        sup = real.start()
        self.addCleanup(real.cleanup)
        pid = "default"
        if profile:
            pid = sup.call("add_profile", name=profile, color=2)["id"]
            self.assertTrue(sup.call("set_profile", id=pid)["ok"])
        self.save = os.path.join(real.dirs["saves"], pid, "dev-savecart.sav")
        os.symlink(real.sock, os.path.join(self.tmp, "sup.sock"))  # where the service looks

        n = sup.mark()
        self.assertTrue(sup.call("launch", cart="savecart.wasc")["ok"])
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
