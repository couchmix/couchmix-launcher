#!/usr/bin/env python3
"""Milestone 006 in the launcher, headless (as test_launcher_ui): Settings,
the power menu, the display mode on trial, toasts that wait for a game to
leave the front, the library's place across a restart, and other screen
sizes. Against the fake library supervisor and the real couchmix-system
(system/), run in-process over a recorded TV with fake PipeWire and a
dry run for power.

Needs PySide6: in the sim, from the repo root,

  docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest -v tests.test_settings_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))
from driver import Driver, SPIKE, qt  # noqa: E402

sys.path.insert(0, os.path.join(SPIKE, "tests"))

from couchmix_system.service import Service  # noqa: E402
from test_display import FakeRandr  # noqa: E402
from test_sound import HDMI0, HDMI1, FakeAudio  # noqa: E402

if qt:
    from couchmix_launcher.console import KEEP_AFTER_S, read_place


class System:
    """couchmix-system in a thread: a recorded TV, fake PipeWire, and
    power as a dry run whose logind says yes."""

    def __init__(self, tmp, sup_sock, tv="samsung-4k30"):
        self.randr = FakeRandr(tv)
        self.audio = FakeAudio([HDMI0, HDMI1], default=HDMI1.name)
        args = types.SimpleNamespace(
            listen=os.path.join(tmp, "system.sock"), socket=sup_sock, results=tmp,
            settings=os.path.join(tmp, "settings.json"), wlr_randr="wlr-randr", drm=os.path.join(tmp, "no-drm"),
            kernel_cmdline=os.path.join(tmp, "no-cmdline"), power_dry_run=True, launcher_dir=os.path.join(REPO, "launcher"), spike_dir=SPIKE,
            runner_stamp=os.path.join(tmp, "no-stamp"))
        self.svc = Service(args, randr=self.randr, audio=self.audio, run=self.run)
        self.svc.start()
        self.path = args.listen
        threading.Thread(target=self.loop, daemon=True).start()

    @staticmethod
    def run(args, **kw):
        out = {"busctl": 's "yes"\n', "vcgencmd": "throttled=0x0\n",
               "labwc": "labwc 0.8.4 (+xwayland +nls +rsvg +libsfdo)\n"}.get(args[0])
        if out is None:
            raise FileNotFoundError(args[0])
        return subprocess.CompletedProcess(args, 0, out, "")

    def loop(self):
        while self.svc.running:
            self.svc.step(0.02)

    def close(self):
        self.svc.running = False
        time.sleep(0.05)
        self.svc.close()

    def logged(self, kind):
        with open(os.path.join(self.svc.args.results, "system.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class Headless(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m6ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start_fake(self, play_seconds=0.6):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, carts=None, seed="demo", play_seconds=play_seconds)
        self.fake = fls.Fake(args)
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)

    def ready(self, play_seconds=0.6, state=None, system=True):
        self.start_fake(play_seconds)
        self.sys = None
        if system:
            self.sys = System(self.tmp, self.sock)
            self.addCleanup(self.sys.close)
        la = self.launcher(system_socket=self.sys.path if system else None, state=state)
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"
                                  and (not system or la.output() and la.sys_info), timeout=10))
        return la

    def open_settings(self):
        """From the top bar's gear, up from home's row."""
        la = self.la
        self.tap("up")
        self.tap("right")
        self.assertEqual(la.bar, "gear")
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: la.storage and la.storage.get("total")))
        return la

    def to_row(self, label):
        rows = [r["label"] for r in self.la.settings_view()["items"]]
        self.tap("down", (rows.index(label) - self.la.set_sel) % len(rows))

    def clear_of_hints(self, name):
        """Everything item name draws is on the screen and off the hints."""
        self.draw()
        hints = self.box(self.item("hints"))
        drawn = self.drawn(self.item(name))
        self.assertTrue(drawn, name)
        w, h = self.view.width(), self.view.height()
        for it, (left, top, right, bottom) in drawn:
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h, where)
            self.assertFalse(left < hints[2] and right > hints[0] and top < hints[3] and bottom > hints[1],
                             f"{where} is under the hints at {hints}")

    def test_every_settings_screen(self):
        la = self.ready()
        self.tap("up")
        self.tap("right")
        self.shot("home-gear")
        self.tap("down")
        self.open_settings()
        self.assertEqual(la.settings_view()["items"][0]["detail"], "1080p, 60 Hz",
                         "couchmix-system put the 4K30 TV in 1080p60")
        self.shot("settings-display")
        self.clear_of_hints("setPanel")
        for row, name in (("Appearance", "settings-appearance"), ("Sound", "settings-sound"),
                          ("Controllers", "settings-controllers"), ("Storage", "settings-storage"),
                          ("About", "settings-about"), ("Restart", "settings-restart"),
                          ("Shut down", "settings-shutdown")):
            self.to_row(row)
            self.pump(timeout=0.1)
            self.shot(name)
            self.clear_of_hints("setPanel")
            self.clear_of_hints("setList")
        self.to_row("About")
        lines = {ln["label"]: ln["value"] for ln in la.settings_view()["panel"]["lines"]}
        self.assertEqual((lines["labwc"], lines["Throttled"]), ("0.8.4", "No"))

    def test_volume_and_mute_through_couchmix_system(self):
        la = self.ready()
        self.open_settings()
        self.to_row("Sound")
        self.tap("right")
        self.tap("right")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 90))
        self.assertEqual(self.sys.audio.levels[57], [90, False])
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["muted"]))
        self.assertEqual(self.sys.audio.levels[57], [90, True])
        self.assertEqual(la.settings_view()["items"][2]["detail"], "Muted")
        self.shot("settings-sound-muted")
        self.tap("left")
        self.assertTrue(self.pump(lambda: la.sys["sound"]["volume"] == 85 and not la.sys["sound"]["muted"]))


    def test_appearance_switches_the_theme_at_once(self):
        """Light by default; A on Appearance switches to dark and every
        colour follows, no restart; kept in launcher-state.json."""
        state = os.path.join(self.tmp, "launcher-state.json")
        la = self.ready(state=state, system=False)
        theme = self.view.rootObject().property("cBg").name()
        self.assertEqual(theme, "#f4f4f1")
        self.open_settings()
        self.to_row("Appearance")
        self.tap("a")
        self.assertEqual(self.backend.views["theme"]["ground"], "#121316")
        self.pump(timeout=0.1)
        self.assertEqual(self.view.rootObject().property("cBg").name(), "#121316")
        self.shot("settings-appearance-dark")
        self.assertTrue(self.pump(lambda: (read_place(state) or {}).get("appearance") == "dark", timeout=2))
        self.tap("b")
        self.shot("home-dark")
        self.close_launcher()
        la = self.launcher(state=state)
        self.assertEqual(self.view.rootObject().property("cBg").name(), "#121316", "dark from the first frame")

    def test_a_display_mode_tried_kept_and_undone(self):
        la = self.ready()
        self.open_settings()
        self.tap("a")
        self.assertTrue(la.modes_open)
        self.shot("settings-modes")
        self.clear_of_hints("setList")
        ids = [i[0] for i in la.mode_items()]
        # Tried, and B goes back.
        self.tap("down", ids.index("1920x1080@50000"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "keep"))
        self.assertEqual(self.sys.randr.outs[0].current.key, "1920x1080@50000")
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.output()["mode"]["id"] == "1920x1080@60000"
                                  and not la.sys["display"]["trial"]))
        self.assertEqual(la.screen, "settings")
        # Tried, and kept.
        self.tap("a")
        self.tap("down", ids.index("1280x720@60000"))
        self.shot("settings-modes-720p")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "keep"))
        self.assertEqual(self.sys.randr.outs[0].current.key, "1280x720@60000")
        self.shot("settings-keep-mode")
        time.sleep(KEEP_AFTER_S)  # an A sooner isn't taken as Keep
        self.tap("a")
        self.assertTrue(self.pump(lambda: (la.output()["override"] or {}).get("id") == "1280x720@60000"))
        self.assertEqual(self.backend.views["dialog"], {})
        self.assertTrue(la.settings_view()["panel"]["note"].startswith("Chosen by you."))
        self.shot("settings-display-yours")
        # Automatic again: the list opens on the player's choice.
        self.tap("a")
        self.assertEqual(la.mode_sel, ids.index("1280x720@60000"))
        self.tap("up", ids.index("1280x720@60000"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.output()["override"] is None and la.output()["mode"]["id"]
                                  == "1920x1080@60000"))
        self.assertEqual(self.backend.views["dialog"], {}, "automatic needs no keeping")

    def test_restart_from_settings_is_a_dry_run_here(self):
        la = self.ready()
        self.open_settings()
        self.to_row("Restart")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Restart the console?")
        self.assertEqual(self.backend.views["dialog"]["focus"], "no", "on Cancel")
        self.assertTrue(self.item("dialogHints").isVisible())
        self.shot("settings-restart-confirm")
        self.tap("left")
        self.assertEqual(self.backend.views["dialog"]["focus"], "yes")
        self.shot("settings-restart-confirm-yes")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.logged("toast") and self.logged("toast")[-1]["text"].startswith(
            "Dry run, so no restart")))
        self.assertTrue([r for r in self.logged("power_press") if r["action"] == "reboot"])
        self.assertEqual(self.sys.logged("power_called")[-1]["state"], "dry_run")
        self.assertIsNone(la.powering)

    def test_the_restarting_screen(self):
        la = self.ready()
        self.backend.wrap(la.on_system)({"event": "system", "display": {}, "sound": {},
                                         "power": {"action": "reboot", "state": "quitting"}})
        self.assertTrue(self.item("powerGoing").isVisible())
        self.shot("power-restarting")
        self.tap("right")
        self.assertEqual(la.row_index(), 0, "nothing to choose while it goes")

    def test_power_menu_from_the_power_button(self):
        la = self.ready()
        self.input({"event": "press", "action": "home", "slot": 0, "key": "test-pad", "via": "button",
                    "sent": None})
        self.pump(timeout=2.5)
        self.input({"event": "release", "action": "home", "slot": 0, "key": "test-pad"})
        self.assertFalse(la.power_menu, "Home held is nothing now")
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.item("powerMenu").isVisible())
        self.assertEqual(la.power_view()["focus"], 2, "on Cancel")
        self.shot("power-menu")
        self.tap("up")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Shut down the console?")
        self.shot("power-shutdown-confirm")
        self.tap("b")
        self.assertEqual(self.backend.views["dialog"], {})

    def test_restart_over_a_paused_game_quits_it_first(self):
        """The power button during a game: it suspends the game (as Home
        does), the power menu comes up over home, and Restart has
        couchmix-system quit the game before it would call logind."""
        la = self.ready(play_seconds=30)
        # The fake's starfield-racer has said it's downloading (from 0.8 s in).
        self.assertTrue(self.pump(lambda: any(d.get("state") == "downloading" for d in la.downloads.values())))
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content" and la.power_menu))
        self.assertEqual(la.screen, "home")
        self.shot("power-menu-over-game")
        self.tap("up", 2)
        self.tap("a")  # Restart
        self.assertEqual(self.backend.views["dialog"]["body"],
                         "The game is saved and closed first. starfield-racer stops downloading; "
                         "Resume picks it up later. It comes back on by itself.")
        self.shot("power-restart-confirm-over-game")
        self.tap("left")  # off Cancel
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", timeout=8))
        self.assertTrue(self.pump(lambda: self.sys.logged("power_called")))
        self.assertEqual(self.sys.logged("power_go")[0]["why"], "game_quit")
        self.assertTrue(self.logged("save_seen"), "the game saved on its way out")
        self.assertTrue(self.pump(lambda: la.powering is None))

    def test_toasts_wait_for_the_game_to_leave_the_front(self):
        la = self.ready(play_seconds=1.5, system=False)
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.input({"event": "pads", "pads": [dict(self.PAD), dict(self.PAD, key="p2", slot=1, name="DualSense")]})
        self.pump(timeout=0.3)
        self.assertEqual(la.toasts_said[-1], "DualSense (player 2) connected.")
        self.assertEqual(self.backend.views.get("toast"), "", "not over the game")
        self.assertTrue(self.pump(lambda: la.state == "idle", timeout=5))
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "DualSense (player 2) connected."))
        self.shot("toast-after-game")

    def test_low_storage(self):
        la = self.ready(system=False)
        self.sup_msg({"reply_to": "storage", "ok": True, "free": 700_000_000, "total": 30_000_000_000,
                      "reserve": 256 << 20, "carts_bytes": 28_000_000_000, "saves_bytes": 40_000_000})
        self.assertTrue(self.pump(lambda: (self.backend.views.get("toast") or "").startswith("Storage is almost")))
        self.shot("home-low-storage")
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.to_row("Storage")
        # Settings asked the (fake) supervisor again, and it has room: low again.
        self.pump(timeout=0.2)
        self.sup_msg({"reply_to": "storage", "ok": True, "free": 700_000_000, "total": 30_000_000_000,
                      "reserve": 256 << 20, "carts_bytes": 28_000_000_000, "saves_bytes": 40_000_000})
        self.shot("settings-storage-low")
        self.assertEqual(la.settings_view()["panel"]["note"], "Storage is almost full. Uninstall a game to make room.")

    def test_without_couchmix_system(self):
        la = self.ready(system=False)
        la.open_settings()
        self.pump(timeout=0.1)
        self.shot("settings-no-system")
        self.tap("a")  # Display
        self.assertFalse(la.modes_open)

    def test_the_place_survives_a_restart(self):
        state = os.path.join(self.tmp, "launcher-state.json")
        la = self.ready(state=state, system=False)
        self.tap("right", 3)
        index = la.row_index()
        self.assertEqual(self.backend.views["home"]["focus"], 3)
        self.assertTrue(self.pump(lambda: (read_place(state) or {}).get("index") == index, timeout=2))
        self.shot("place-before-restart")
        self.close_launcher()
        la = self.launcher(state=state)
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.assertEqual((la.row_index(), self.backend.views["home"]["focus"]), (index, index))
        self.shot("place-after-restart")

    def test_other_screen_sizes(self):
        """The launcher scales to the mode: 720p, and a 4:3 PC mode where it
        scales by the width."""
        la = self.ready()
        for w, h in ((1280, 720), (1024, 768)):
            self.view.resize(w, h)
            la.set_screen("home")
            self.pump(timeout=0.2)
            self.shot(f"home-{w}x{h}")
            for name in ("hints", "topBar"):
                left, top, right, bottom = self.box(self.item(name))
                self.assertTrue(left >= 0 and right <= w and bottom <= h, (w, h, name))
            la.open_settings()
            self.pump(timeout=0.2)
            self.shot(f"settings-{w}x{h}")
            self.clear_of_hints("setPanel")
            self.tap("b")
        self.view.resize(1920, 1080)


if __name__ == "__main__":
    unittest.main()
