#!/usr/bin/env python3
"""Check that a paused game saves before the system asks logind to reboot.
Run on an arm64 Linux host with the console test image, as documented in
system/README.md.
"""

import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "console", "tests"))

from game_fixture import Supervisor, counter_program, jail_works, stage_game  # noqa: E402
from test_service import Base  # noqa: E402


def saved_count(data):
    """The frame counter in the counter game's save (text, a whole number and
    a newline), or None for anything else."""
    try:
        text = data.decode("ascii")
    except (AttributeError, UnicodeDecodeError):
        return None
    return int(text) if text.endswith("\n") and text.strip().isdigit() else None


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
        # The game is the profile's that launched it, and
        # its save on the way out is that profile's.
        self.restart_over_a_game("Sam")
        self.assertFalse(os.path.exists(self.real.save_path("dev:counter")))

    def restart_over_a_game(self, profile):
        # The real bwrap; the game on the sim's headless labwc, as on the
        # console (SDL's offscreen driver with Mesa's llvmpipe never
        # finishes exiting, in the jail or out of it).
        real = self.real = Supervisor(os.path.join(self.tmp, "real"), extra=("--video-driver", "wayland"))
        # The counter saves only as it quits.
        manifest = {"title": "Counter", "exec": ["bin/game", "--save-every", "0"]}
        stage_game(real.dirs["dev"], "counter", manifest, counter_program())
        self.save_at_logind = "not asked"
        self.addCleanup(real.cleanup)
        sup = real.start()
        registered = sup.call("dev_register", slug="counter", title="Counter", pinned=True)
        self.assertTrue(registered["ok"], registered)
        pid = "default"
        if profile:
            pid = sup.call("add_profile", name=profile)["id"]
            self.assertTrue(sup.call("set_profile", id=pid)["ok"])
        self.save = os.path.join(real.save_path("dev:counter", pid), "counter")
        os.symlink(real.sock, os.path.join(self.tmp, "sup.sock"))  # where the service looks

        n = sup.mark()
        self.assertTrue(sup.call("launch", game="dev:counter")["ok"])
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
        frames = saved_count(self.save_at_logind)
        self.assertIsNotNone(frames, f"a whole save: {self.save_at_logind!r}")
        self.assertGreater(frames, 10)
        ended = [e for e in real.events() if e.get("kind") == "terminated"]
        self.assertEqual([e["reason"] for e in ended], ["quit"])
        self.assertEqual(self.logged("power_go")[0]["why"], "game_quit")


if __name__ == "__main__":
    unittest.main()
