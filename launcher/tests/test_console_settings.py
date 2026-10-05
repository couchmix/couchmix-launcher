#!/usr/bin/env python3
"""Unit tests for milestone 006 in console.py: Settings, the power menu,
the display mode on trial, low storage, and home's place and the
appearance across a restart. couchmix-system's state comes from the real
service's Display (system/couchmix_system) over a recorded TV, so the
launcher reads what the service sends. Standard library only:

  python3 -m unittest tests.test_console_settings      (from launcher/)
"""

import json
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))
sys.path.insert(0, HERE)

from couchmix_launcher.console import (KEEP_AFTER_S, LOW_STORAGE, NO_SYSTEM, PLACE_SAVE_S,  # noqa: E402
                                       POWER_GIVE_UP_S, Console, read_place)
from couchmix_system.display import Display  # noqa: E402
from test_console import GAMES, Base, Clock, Sock, game  # noqa: E402
from test_display import FakeRandr, FakeSettings  # noqa: E402


def system_state(tv="samsung-4k30", volume=80, muted=False, power=None, trial=None):
    """A "system" event as couchmix-system sends it, for a recorded TV
    after its first pass (the 4K30 Samsung is then at 1080p60)."""
    d = Display(FakeRandr(tv), FakeSettings(), lambda *a, **k: None, time.monotonic)
    d.refresh("start")
    if trial:
        d.choose(None, trial)
    return {"event": "system", "display": d.wire(),
            "sound": {"volume": volume, "muted": muted, "step": 5,
                      "output": "Built-in Audio Digital Stereo (HDMI)", "error": None},
            "power": power}


class SystemBase(Base):
    def setUp(self):
        super().setUp()
        self.system = Sock()
        self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock, system=self.system)

    def settings(self, **state):
        c = self.connect()
        c.on_system(system_state(**state))
        self.press("up", "right", "confirm")  # the top bar's gear
        self.assertEqual(c.screen, "settings")
        return c

    def to_row(self, name):
        rows = [r["label"] for r in self.c.settings_view()["items"]]
        while rows[self.c.set_sel] != name:
            self.press("down")

    def panel_lines(self):
        return {ln["label"]: ln["value"] for ln in self.c.settings_view()["panel"]["lines"]}


class SettingsScreen(SystemBase):
    def test_from_the_gear(self):
        c = self.connect()
        self.press("up", "right", "confirm")
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.system.cmds(), ["info"])
        self.assertEqual(self.sup.cmds()[-1], "storage")
        self.press("back")
        self.assertEqual((c.screen, c.bar), ("home", "gear"))

    def test_appearance_switches_between_light_and_dark(self):
        c = self.settings()
        self.to_row("Appearance")
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Switch")])
        self.assertEqual(self.panel_lines(), {"Now": "Light"})
        self.assertEqual(c.theme_view()["light"], True, "light by default")
        self.press("confirm")
        self.assertEqual((c.appearance, c.theme_view()["light"], c.theme_view()["ground"]), ("dark", False, "#121316"))
        self.assertEqual(c.settings_view()["items"][1]["detail"], "Dark")
        self.assertEqual(self.system.cmds(), ["info"], "the launcher's own: nothing for couchmix-system")
        self.press("confirm")
        self.assertEqual(c.appearance, "light")

    def test_controllers(self):
        c = self.settings()
        self.to_row("Controllers")
        self.press("confirm")
        self.assertEqual(c.screen, "controllers")
        self.press("back")
        self.assertEqual((c.screen, c.setting()), ("settings", "controllers"))

    def test_the_rows_say_what_each_is_now(self):
        c = self.settings()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000})
        v = c.settings_view()
        self.assertEqual(v["title"], "Settings")
        self.assertEqual([(r["label"], r["detail"]) for r in v["items"]],
                         [("Display", "1080p, 60 Hz"), ("Appearance", "Light"), ("Sound", "80%"),
                          ("Controllers", ""), ("Storage", "41.2 GB free"), ("About", ""), ("Restart", ""),
                          ("Shut down", ""), ("Back", "")])
        self.assertEqual(self.panel_lines(), {"TV": "Samsung Electric Company SAMSUNG 0x01000E00",
                                              "Mode": "1080p (1920x1080), 60 Hz",
                                              "TV's choice": "4K (3840x2160), 30 Hz"})
        self.assertTrue(v["panel"]["note"].startswith("Chosen automatically: 1080p at 60 Hz"))
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])

    def test_sound_left_right_and_a(self):
        c = self.settings()
        self.to_row("Sound")
        self.assertEqual(c.hints()[1], ("←→", "Volume"))
        self.press("right", "right", "left", "confirm")
        self.assertEqual(self.system.sent[-4:], [{"cmd": "volume", "step": 1}, {"cmd": "volume", "step": 1},
                                                 {"cmd": "volume", "step": -1}, {"cmd": "mute"}])
        c.on_system(system_state(volume=85, muted=True))
        self.assertEqual(c.settings_view()["items"][2]["detail"], "Muted")
        panel = c.settings_view()["panel"]
        self.assertEqual((self.panel_lines()["Volume"], panel["bar"], panel["barTone"]), ("85%, muted", 0.85, "dim"))

    def test_left_and_right_do_nothing_elsewhere(self):
        c = self.settings()
        self.press("left", "right")
        self.assertEqual(self.system.cmds(), ["info"])
        self.assertEqual(c.set_sel, 0)

    def test_the_rows_wrap_and_about_asks_again(self):
        c = self.settings()
        self.press("up")
        self.assertEqual(c.settings_view()["items"][c.set_sel]["label"], "Back")
        self.press("confirm")
        self.assertEqual((c.screen, c.bar), ("home", "gear"))
        self.press("confirm")
        self.to_row("About")
        self.assertEqual(self.system.cmds()[-1], "info", "uptime and temperature, fresh")

    def test_about(self):
        c = self.settings()
        c.on_system({"reply_to": "info", "ok": True, "uptime_s": 93784, "temperature_c": 57.4,
                     "throttled": {"raw": "0x50000", "now": [], "since_boot": ["under-voltage", "throttled"]},
                     "versions": {"runner": "440d811b6b0a", "launcher": "11c2ae0f00ba", "system": "11c2ae0f00ba",
                                  "spike": "11c2ae0f00ba-dirty", "os": "Debian GNU/Linux 13 (trixie)",
                                  "kernel": "6.12.47+rpt-rpi-2712", "labwc": None}})
        self.to_row("About")
        lines = self.panel_lines()
        self.assertEqual(lines["Runner"], "440d811b6b0a")
        self.assertEqual(lines["labwc"], "Not known")
        self.assertEqual(lines["Uptime"], "1 day, 2 hours")
        self.assertEqual(lines["Temperature"], "57 °C")
        self.assertEqual(lines["Throttled"], "Not now. Since it started: under-voltage, throttled")
        self.assertEqual(Console.throttle_text({"now": ["under-voltage"], "since_boot": []}), "Yes: under-voltage")
        self.assertEqual(Console.throttle_text({"now": [], "since_boot": []}), "No")

    def test_storage(self):
        c = self.settings()
        self.to_row("Storage")
        self.assertEqual(c.settings_view()["panel"]["note"], "The console hasn't said yet.")
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000, "total": 63_000_000_000,
                  "reserve": 256 << 20, "carts_bytes": 1_300_000_000, "saves_bytes": 12_288})
        self.assertEqual(self.panel_lines(), {"Free": "41.2 GB", "Games": "1.3 GB", "Saves": "12 KB",
                                              "Kept free": "268.4 MB, for saves and logs", "Total": "63.0 GB"})
        panel = c.settings_view()["panel"]
        self.assertAlmostEqual(panel["bar"], 1 - 41.2 / 63)
        self.assertEqual((panel["note"], panel["barTone"]), ("", "busy"))

    def test_without_couchmix_system(self):
        self.system.up = False
        c = self.settings()
        self.assertEqual(c.settings_view()["panel"]["note"], NO_SYSTEM)
        self.to_row("Restart")
        self.press("confirm", "left", "confirm")
        self.assertEqual(c.toasts_said[-1], NO_SYSTEM)
        self.assertIsNone(c.powering)
        self.to_row("Storage")
        self.assertNotEqual(c.settings_view()["panel"]["note"], NO_SYSTEM, "storage is the supervisor's")


class DisplayModes(SystemBase):
    def test_the_list(self):
        c = self.settings()
        self.press("confirm")  # Display
        v = c.settings_view()
        self.assertEqual(v["title"], "Display mode")
        items = [(r["label"], r["detail"]) for r in v["items"]]
        self.assertEqual(items[0], ("Automatic: 1080p, 60 Hz", "On"))
        self.assertEqual(items[1], ("4K (3840x2160), 30 Hz", "TV's choice"))
        self.assertIn(("1080p (1920x1080), 60 Hz", "In use"), items)
        self.assertEqual(len(items), 40)
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Use")])
        self.press("back")
        self.assertEqual((c.screen, c.modes_open), ("settings", False))

    def test_choose_then_keep(self):
        c = self.settings()
        self.press("confirm")
        ids = [i[0] for i in c.mode_items()]
        for _ in range(ids.index("1280x720@60000")):
            self.press("down")
        self.assertIn("goes back by itself in 15 seconds", c.settings_view()["panel"]["note"])
        self.press("confirm")
        self.assertEqual(self.system.last("set_mode"),
                         {"cmd": "set_mode", "mode": "1280x720@60000", "output": "HDMI-A-1"})
        self.assertFalse(c.modes_open)
        c.on_system(system_state(trial="1280x720@60000"))
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"], d["no"]),
                         ("keep", "Keep this display mode?", "Keep", "Go back"))
        self.assertEqual(d["body"], "720p (1280x720), 60 Hz. If you don't answer, it goes back in 15 s.")
        self.assertEqual(c.hints(), [("B", "No"), ("A", "Yes")])
        self.advance(5)
        self.assertIn("goes back in 10 s", c.dialog_view()["body"])
        self.press("down")  # nothing but A or B
        self.press("confirm")
        self.assertEqual(self.system.cmds()[-1], "keep_mode")
        self.assertEqual(c.dialog_view(), {})
        c.on_system(system_state(trial="1280x720@60000"))  # sent before the keep arrived
        self.assertEqual(c.dialog_view(), {}, "the same trial doesn't come back")

    def test_an_a_into_the_dark_doesnt_keep_it(self):
        """The A that chose the mode, pressed again while the TV is still
        dark taking it: not a Keep. B still goes back at once."""
        c = self.settings()
        self.press("confirm")
        c.on_system(system_state(trial="1280x720@60000"))
        self.press("confirm")
        self.assertNotIn("keep_mode", self.system.cmds())
        self.assertEqual(c.dialog_view()["kind"], "keep", "still asking")
        self.advance(KEEP_AFTER_S)
        self.press("confirm")
        self.assertEqual(self.system.cmds()[-1], "keep_mode")
        c.on_system(system_state(trial="1920x1080@50000"))
        self.press("back")
        self.assertEqual(self.system.cmds()[-1], "revert_mode")

    def test_b_goes_back(self):
        c = self.settings()
        c.on_system(system_state(trial="1920x1080@50000"))
        self.press("back")
        self.assertEqual(self.system.cmds()[-1], "revert_mode")
        self.assertEqual(c.screen, "settings", "B answered the dialog, not the screen")

    def test_automatic_from_the_list(self):
        self.settings()
        self.press("confirm", "confirm")
        self.assertEqual(self.system.last("set_mode")["mode"], "auto")

    def test_a_tv_with_nothing_to_choose(self):
        c = self.settings(tv="headless")
        self.assertEqual(c.settings_view()["items"][0]["detail"], "1080p")
        self.assertIn("leaves this display's mode as it is", c.settings_view()["panel"]["note"])


class PowerMenu(SystemBase):
    """The Pi's power button (milestone 012): Restart, Shut down, Cancel,
    on Cancel. Home held does nothing now: turning an 8BitDo off is holding
    its Home, and the presses after it restarted the Pi."""

    def pad(self, action, key="p0"):
        self.c.on_input({"event": "press", "action": action, "slot": 0, "key": key, "repeat": False,
                         "via": "button", "sent": {"running": "home", "paused": "resume"}.get(self.c.state)
                         if action == "home" else None})

    def test_the_power_button_opens_it_on_cancel(self):
        c = self.connect()
        c.power_pressed()
        self.assertTrue(c.power_menu)
        v = c.power_view()
        self.assertEqual((v["title"], v["items"], v["focus"]), ("Power", ["Restart", "Shut down", "Cancel"], 2))
        self.assertEqual(v["hints"], [["B", "Cancel"], ["A", "Select"]])
        self.assertEqual(c.hints(), [], "the menu shows its own")
        self.assertEqual(self.kinds("power_menu")[-1]["why"], "power_button")
        self.press("confirm")  # Cancel
        self.assertEqual((c.power_menu, c.power_ask, c.dialog_view()), (False, None, {}))
        c.power_pressed()
        self.press("up", "confirm")  # Shut down
        self.assertFalse(c.power_menu)
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"]), ("confirm", "Shut down the console?", "Shut down"))
        self.press("back")
        self.assertEqual((c.dialog_view(), c.power_ask), ({}, None))
        c.power_pressed()
        self.press("back")
        self.assertFalse(c.power_menu)
        self.assertNotIn("power", self.system.cmds())

    def test_it_never_opens_pairing(self):
        c = self.connect()
        c.on_bt_up()
        c.power_pressed()
        self.assertEqual(c.screen, "home")
        self.assertNotIn("pair_start", self.bt.cmds())
        self.assertEqual(self.kinds("power_button")[-1]["state"], "idle")

    def test_holding_home_does_nothing(self):
        c = self.connect()
        self.pad("home")
        self.advance(5)
        c.on_input({"event": "release", "action": "home", "slot": 0, "key": "p0"})
        self.assertFalse(c.power_menu)
        self.assertEqual(self.kinds("power_menu"), [])

    def test_a_pairing_prompt_shows_over_it(self):
        """A prompt takes A and B while it's up, so it's the prompt that's
        drawn, not the menu A would seem to choose from."""
        c = self.connect()
        c.power_pressed()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "1C:00"})
        self.assertEqual(c.power_view(), {})
        self.assertEqual(c.dialog_view()["kind"], "prompt")
        self.press("back")
        self.assertEqual(self.bt.sent[-1], {"cmd": "answer", "id": 3, "accept": False})
        self.assertTrue(c.power_view()["menu"], "back once it's answered")
        self.assertNotIn("power", self.system.cmds())

    def test_one_press_that_comes_both_ways_counts_once(self):
        """On the Pi a press reaches the launcher from the button's evdev
        node and, 4-7 ms later, from labwc as a key: two power_button
        records for one press (milestone 013). Whichever way comes first,
        the other is its echo."""
        c = self.connect()
        c.power_pressed("button")
        self.advance(0.006)
        c.power_pressed("key")
        self.assertEqual([r["via"] for r in self.kinds("power_button")], ["button"])
        echo = self.kinds("power_button_echo")[-1]
        self.assertEqual((echo["via"], echo["first"], echo["after_ms"]), ("key", "button", 6.0))
        self.assertEqual(len(self.kinds("power_menu")), 1)
        self.press("back")
        self.assertFalse(c.power_menu)
        # The next press is a press of its own, whichever way comes first.
        self.advance(2)
        c.power_pressed("key")
        self.advance(0.004)
        c.power_pressed("button")
        self.assertEqual([r["via"] for r in self.kinds("power_button")], ["button", "key"])
        self.assertEqual(len(self.kinds("power_button_echo")), 2)
        self.assertTrue(c.power_menu)
        self.press("back")
        # The same way twice is two presses; so are two a while apart.
        self.advance(2)
        c.power_pressed("button")
        self.press("back")
        self.advance(0.6)
        c.power_pressed("key")
        self.assertEqual(len(self.kinds("power_button")), 4)
        self.assertEqual(len(self.kinds("power_button_echo")), 2)
        # Nor is one after another press, however soon.
        self.press("back")
        self.advance(2)
        c.power_pressed("button")
        self.press("back")
        self.advance(0.1)
        c.power_pressed("key")
        self.assertTrue(c.power_menu)
        self.assertEqual(len(self.kinds("power_button")), 6)
        self.assertEqual(len(self.kinds("power_button_echo")), 2)

    def test_over_a_game_both_ways_send_one_home(self):
        c = self.connect(state="running")
        c.power_pressed("button")
        self.advance(0.005)
        c.power_pressed("key")
        self.assertEqual(self.sup.cmds().count("home"), 1)
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertTrue(c.power_menu)
        self.assertEqual(len(self.kinds("power_menu")), 1)

    def test_over_a_running_game_it_pauses_first(self):
        c = self.connect(state="running")
        c.power_pressed()
        self.assertEqual(self.sup.last("home")["cmd"], "home")
        self.assertFalse(c.power_menu, "not over the game")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.look(), c.screen), ("content", "home"))
        self.assertTrue(c.power_menu)
        self.assertEqual(c.power_view()["focus"], 2)
        self.press("up", "up", "confirm")  # Restart
        d = c.dialog_view()
        self.assertEqual(d["body"], "The game is saved and closed first. It comes back on by itself.")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})
        self.assertEqual(c.power_view()["title"], "Restarting...")

    def test_over_a_paused_game_at_once(self):
        c = self.connect(state="paused")
        c.power_pressed()
        self.assertTrue(c.power_menu)
        self.assertNotIn("home", self.sup.cmds())

    def test_during_a_launch_once_the_game_runs(self):
        c = self.connect()
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.power_pressed()
        self.assertNotIn("home", self.sup.cmds(), "a game starting can't be paused")
        self.advance(5)  # a slow start
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(self.sup.cmds()[-1], "home")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertTrue(c.power_menu)

    def test_a_pause_long_after_isnt_the_power_buttons(self):
        c = self.connect(state="running")
        c.power_pressed()
        self.advance(4)  # the pause never came; the player pauses later
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertFalse(c.power_menu)

    def test_a_confirm_goes_with_the_pad_that_opened_it(self):
        """Settings' Restart, answered by the pad being turned off (holding
        its Home), would restart the console: the confirm goes with it."""
        c = self.settings()
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p1", "slot": 1, "name": "Pro Controller"}]})
        self.to_row("Restart")
        self.pad("confirm", key="p1")
        self.assertEqual(c.power_ask, "reboot")
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertEqual((c.power_ask, c.dialog_view()), (None, {}))
        self.assertEqual(self.kinds("power_ask_dropped")[-1]["key"], "p1")
        # Another pad's going leaves it; so does any pad's for one the
        # keyboard opened.
        self.pad("confirm")
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p2", "slot": 1, "name": "DualSense"}]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.assertEqual(c.power_ask, "reboot")
        self.press("back")
        c.press("confirm", "keyboard")
        c.on_input({"event": "pads", "pads": []})
        self.assertEqual(c.power_ask, "reboot")
        self.assertNotIn("power", self.system.cmds())

    def test_the_power_buttons_menu_stays_when_a_pad_goes(self):
        c = self.connect()
        c.power_pressed()
        c.on_input({"event": "pads", "pads": []})
        self.assertTrue(c.power_menu)
        # Its confirm, chosen with a pad that then goes, goes with it.
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        self.pad("up")
        self.pad("confirm")
        self.assertEqual(c.power_ask, "poweroff")
        c.on_input({"event": "pads", "pads": []})
        self.assertIsNone(c.power_ask)

    def test_gone_when_the_game_resumes(self):
        c = self.connect(state="paused")
        c.power_pressed()
        self.press("up", "up", "confirm")
        self.assertEqual(c.power_ask, "reboot")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})  # resumed from elsewhere
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.power_menu, c.power_ask, c.dialog_view()), (False, None, {}))

    def test_its_confirm_opens_on_cancel(self):
        """Restart and Shut down's confirm: A presses the button with the
        focus, which starts on Cancel (milestone 012's decision)."""
        c = self.settings()
        self.to_row("Restart")
        self.press("confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Restart the console?", "Restart", "Cancel", "no"))
        self.assertEqual(c.hints(), [("B", "Cancel"), ("A", "Select")])
        self.press("confirm")  # Cancel
        self.assertEqual((c.power_ask, c.dialog_view(), c.screen), (None, {}, "settings"))
        self.assertEqual(self.kinds("power_cancel")[-1]["why"], "confirm")
        self.press("confirm")
        self.press("right")
        self.assertEqual(c.dialog_view()["focus"], "yes")
        self.press("right")
        self.assertEqual(c.dialog_view()["focus"], "no", "two buttons: it goes back and forth")
        self.press("up")
        self.assertEqual(c.dialog_view()["focus"], "yes")
        self.press("back")  # B cancels wherever the focus is
        self.assertIsNone(c.power_ask)
        self.press("confirm")
        self.assertEqual(c.dialog_view()["focus"], "no", "on Cancel again")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})

    def test_the_power_buttons_shut_down_asks_on_cancel_too(self):
        c = self.connect()
        c.power_pressed()
        self.press("up", "confirm")  # Shut down
        self.assertEqual((c.power_ask, c.dialog_view()["focus"]), ("poweroff", "no"))
        self.press("confirm")
        self.assertEqual((c.power_ask, c.power_menu), (None, False))
        self.assertNotIn("power", self.system.cmds())

    def test_nothing_while_restarting(self):
        c = self.connect()
        c.power_pressed()
        self.press("up", "up", "confirm", "left", "confirm")
        self.assertEqual(c.power_view()["title"], "Restarting...")
        c.power_pressed()
        self.assertFalse(c.power_menu)

class Restarting(SystemBase):
    def restart(self):
        c = self.settings()
        self.to_row("Restart")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Restart the console?")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("power"), {"cmd": "power", "action": "reboot"})
        return c

    def test_a_download_under_way_is_mentioned(self):
        c = self.settings()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 10, "total": 100})
        self.to_row("Restart")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["body"],
                         "Gamma stops downloading; Resume picks it up later. It comes back on by itself.")
        self.press("back")
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        self.press("confirm")
        self.assertEqual(c.dialog_view()["body"], "It comes back on by itself.")

    def test_the_screen_while_it_happens(self):
        c = self.restart()
        self.assertEqual(c.power_view(), {"going": True, "title": "Restarting...", "detail": ""})
        self.press("back", "down")
        self.assertEqual(c.screen, "settings", "nothing to choose now")
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        self.assertTrue(c.power_view()["going"])
        self.assertEqual(c.hints(), [])

    def test_a_game_saved_first(self):
        """Asked over SSH while a game runs: the screen says so once the
        game is out of the way."""
        c = self.connect(state="running")
        c.on_system(system_state(power={"action": "poweroff", "state": "quitting", "detail": None}))
        self.assertEqual(c.power_view(), {"going": True, "title": "Shutting down...",
                                          "detail": "Saving and closing the game first."})

    def test_dry_run(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "dry_run",
                                        "detail": "logind answers yes to CanReboot"}))
        self.assertEqual((c.powering, c.power_view()), (None, {}))
        self.assertEqual(c.toasts_said[-1], "Dry run, so no restart: logind answers yes to CanReboot.")

    def test_logind_says_no(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "failed",
                                        "detail": "Call to Reboot failed: Access denied"}))
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console couldn't restart. (Call to Reboot failed: Access denied)")

    def test_a_state_from_before_the_ask_is_no_answer(self):
        c = self.restart()
        c.on_system(system_state())  # sent before the service read the ask
        self.assertEqual(c.powering, "reboot")

    def test_the_service_restarted_instead(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        c.on_system_down()
        self.assertTrue(c.power_view()["going"], "going down is what a restart looks like")
        c.on_system(system_state())
        self.assertEqual((c.powering, c.toasts_said[-1]), (None, "The console didn't restart."))

    def test_the_service_went_before_it_answered(self):
        c = self.restart()
        c.on_system_down()
        c.on_system(system_state())
        self.assertIsNone(c.powering)

    def test_it_never_happened(self):
        c = self.restart()
        c.on_system(system_state(power={"action": "reboot", "state": "going", "detail": None}))
        self.advance(POWER_GIVE_UP_S)
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console didn't restart.")
        self.press("down")
        self.assertEqual(c.set_sel, 7, "the screen answers again")

    def test_an_old_failure_isnt_news(self):
        c = self.connect()
        c.on_system(system_state(power={"action": "reboot", "state": "failed", "detail": "x"}))
        self.assertEqual(c.toasts_said, [])

    def test_refused(self):
        c = self.restart()
        c.on_system({"reply_to": "power", "ok": False, "error": "busy"})
        self.assertIsNone(c.powering)
        self.assertEqual(c.toasts_said[-1], "The console couldn't restart right now.")


class LowStorage(SystemBase):
    def test_a_toast_once_and_a_warning(self):
        c = self.connect()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 800_000_000, "total": 30_000_000_000})
        self.assertEqual(c.toasts_said[-1], "Storage is almost full: 800.0 MB free. Uninstall a game to make room.")
        c.on_sup({"reply_to": "storage", "ok": True, "free": 700_000_000})
        c.on_sup({"reply_to": "storage", "ok": True, "free": LOW_STORAGE + 1000})  # barely back
        c.on_sup({"reply_to": "storage", "ok": True, "free": 900_000_000})
        self.assertEqual(len([t for t in c.toasts_said if t.startswith("Storage")]), 1)
        c.on_sup({"reply_to": "storage", "ok": True, "free": 5_000_000_000})  # room again
        c.on_sup({"reply_to": "storage", "ok": True, "free": 900_000_000})
        self.assertEqual(len([t for t in c.toasts_said if t.startswith("Storage")]), 2)
        self.press("up", "right", "confirm")
        self.to_row("Storage")
        panel = c.settings_view()["panel"]
        self.assertEqual((panel["note"], panel["tone"], panel["barTone"]),
                         ("Storage is almost full. Uninstall a game to make room.", "bad", "bad"))


class OddMessages(SystemBase):
    def test_nothing_from_couchmix_system_breaks_a_view(self):
        c = self.settings()
        odd = [
            {"event": "system"},
            {"event": "system", "display": [], "sound": "loud", "power": 5},
            {"event": "system", "display": {"outputs": [5, {"name": 7}, {"name": "X", "modes": [1, {"id": 3}],
                                                                       "mode": {"id": "a", "width": True,
                                                                                "hz": float("nan")}}],
                                            "trial": {"mode": {"id": None}}},
             "sound": {"volume": float("inf"), "muted": "yes"}, "power": {"state": "going", "action": "explode"}},
            {"event": "system", "display": {"outputs": [{"name": "X", "modes": [{"id": "1x1@1", "label": "\x00"}]}],
                                            "trial": {"mode": {"id": "1x1@1"}, "seconds": "soon"}}},
            {"reply_to": "info", "ok": True, "versions": [], "uptime_s": "long", "throttled": {"now": [1, None]}},
        ]
        for msg in odd:
            c.on_system(msg)
            for row in range(7):
                c.set_sel = row
                json.dumps(c.settings_view())
            json.dumps([c.dialog_view(), c.power_view(), c.hints(), c.row_tiles()])
        self.assertIsNone(c.powering)
        c.modes_open = True
        json.dumps(c.settings_view())
        self.press("confirm")


class Place(Base):
    """launcher-state.json: home's place, and the appearance (milestone
    014), across a restart."""

    def setUp(self):
        super().setUp()
        self.path = os.path.join(tempfile.mkdtemp(prefix="m6-place-"), "couchmix", "launcher-state.json")
        self.c = self.console()

    def console(self):
        self.timers = []
        return Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock, place_path=self.path)

    def many(self, n=11):
        return [game(f"g{i:02}", f"Game {i}", last_played=1000 - i) for i in range(n)]

    def test_kept_across_a_restart(self):
        c = self.connect(games=self.many())
        self.press("right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path), {"focus": ("game", "g03"), "index": 3, "appearance": "light"})
        self.c = c = self.console()
        self.connect(games=self.many())
        self.assertEqual(c.row_index(), 3)
        self.assertTrue(self.kinds("place_restored"))

    def test_the_appearance_is_kept_too(self):
        c = self.connect()
        self.assertEqual((c.appearance, c.theme_view()["ground"]), ("light", "#F4F4F1"))
        c.set_appearance("dark")
        self.assertEqual(c.theme_view()["ground"], "#121316")
        self.assertEqual(self.kinds("appearance")[-1]["appearance"], "dark")
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path)["appearance"], "dark")
        self.c = c = self.console()
        self.assertEqual(c.theme_view()["light"], False, "dark from the first frame, before the library")

    def test_game_info_keeps_its_game_s_place(self):
        c = self.connect(games=self.many())
        self.press("right", "start", "confirm")  # Game info
        self.assertEqual(c.screen, "game")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path)["focus"], ("game", "g01"))

    def test_a_removed_game_leaves_focus_where_it_was(self):
        c = self.connect(games=self.many())
        self.press("right", "right", "right", "right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.c = c = self.console()
        self.connect(games=[g for g in self.many() if g["id"] != "g06"])
        self.assertEqual(c.row_index(), 6)
        self.assertEqual(c.row_items()[6][0], ("game", "g07"))

    def test_written_once_a_burst_of_moves_settles(self):
        c = self.connect(games=self.many())
        for _ in range(4):
            self.press("right")
            c.home_view()
        self.assertEqual(len(self.timers), 1 + 1, "one save booked (and the start-up timer)")
        self.advance(PLACE_SAVE_S)
        self.assertEqual(read_place(self.path)["index"], 4)

    def test_with_the_supervisor_away_it_waits_for_the_library(self):
        """The restored place is a game, but with no supervisor there's no
        library: All games is all there is. The place comes back once the
        library is in, and nothing is written meanwhile."""
        c = self.connect(games=self.many())
        self.press("right", "right", "right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.sup.up = False
        self.c = c = self.console()
        c.state_timeout()
        self.assertEqual(c.look(), "content")
        self.assertEqual((c.row_index(), c.place_due), (0, False))
        self.sup.up = True
        self.connect(games=self.many())
        self.assertEqual(c.row_index(), 3)

    def test_a_place_from_before_milestone_14(self):
        """The library grid's: a focus on Settings or Controllers is gone,
        its index kept; first_row is ignored."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            json.dump({"focus": ["settings"], "index": 2, "first_row": 1}, f)
        self.assertEqual(read_place(self.path), {"focus": None, "index": 2, "appearance": "light"})
        self.c = c = self.console()
        self.connect()
        self.assertEqual(c.row_index(), 2)

    def test_a_broken_file_is_ignored(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        for text in ("", "{", "[1]", '{"focus": ["nope"], "index": -3}', '{"focus": [1, 2], "first_row": "x"}',
                     '{"appearance": "purple"}', '{"appearance": 7}'):
            with open(self.path, "w") as f:
                f.write(text)
            self.c = c = self.console()
            self.connect()
            self.assertEqual((c.row_index(), c.appearance), (0, "light"), text)

    def test_nowhere_to_write_is_logged(self):
        self.path = "/proc/no/such/dir/launcher-state.json"
        self.c = c = self.console()
        self.connect()
        self.press("right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertTrue(self.kinds("place_error"))

    def test_a_failed_write_leaves_no_half_written_copy(self):
        os.makedirs(self.path)  # a directory where the file goes: the rename fails
        self.c = c = self.console()
        self.connect()
        self.press("right")
        c.home_view()
        self.advance(PLACE_SAVE_S)
        self.assertTrue(self.kinds("place_error"))
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["launcher-state.json"])

    def test_without_a_path_nothing_is_written(self):
        c = Console(Sock(), Sock(), Sock(), self.log, self.timer, clock=Clock())
        c.on_sup({"reply_to": "library", "ok": True, "games": GAMES})
        c.home_view()
        c.set_appearance("dark")
        self.assertFalse(c.place_due)


if __name__ == "__main__":
    unittest.main()
