#!/usr/bin/env python3
"""Unit tests for handheld UX in the launcher's logic:
TopBar battery indicator, Settings > Display Brightness slider, physical volume
key toasts, and first-time setup auto-skipping controller pairing & internal panel check.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from test_console import TO_GEAR  # noqa: E402
from test_console_network import NetBase, network  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402


ODIN_DEVICE = {
    "board": "odin2portal",
    "form_factor": "handheld",
    "model": "AYN Odin 2 Portal",
    "power": {"has_battery": True, "can_suspend": False, "power_button_names": ["pmic_pwrkey"],
              "can_firmware_setup": False},
    "display": {"internal_panel": True, "dockable": True, "internal_transform": "90", "outputs": ["DSI-1"]},
    "input": {"builtin_pad": True},
    "diagnostics": {"has_throttle_sensor": False},
    "hardware_warnings": [],
}

ODIN_DSI_DISPLAY = {
    "outputs": [{
        "name": "DSI-1",
        "display": "DSI-1",
        "mode": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "auto": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "rule": "largest",
        "override": None,
        "preferred": {"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"},
        "modes": [{"id": "1080x1920@120000", "width": 1080, "height": 1920, "hz": 120.0, "label": "1080x1920@120"}],
    }],
    "trial": None,
    "error": None,
    "screen": {"off_s": 900, "power": "on"},
    "brightness": {"percent": 70, "writable": True},
}


class HandheldSettingsAndHeader(SystemBase):
    def test_header_battery_present_on_handheld_and_absent_on_tv(self):
        c = self.connect()
        tv = system_state()
        c.on_system(tv)
        self.assertNotIn("battery", c.header_view())

        msg = {**tv, "device": ODIN_DEVICE,
               "battery": {"percent": 68, "status": "discharging", "charging": False, "low": False}}
        c.on_system(msg)
        self.assertEqual(c.header_view()["battery"],
                         {"percent": 68, "status": "discharging", "charging": False, "low": False})
        self.assertEqual(c.toasts_said, [])

        # Dropping to low battery shows a one-shot toast, does not spam on 14%, re-arms after charging.
        c.on_system({**msg, "battery": {"percent": 15, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(c.toasts_said, ["Battery is low (15%). Plug in to charge."])
        c.on_system({**msg, "battery": {"percent": 14, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(len(c.toasts_said), 1)
        c.on_system({**msg, "battery": {"percent": 14, "status": "charging", "charging": True, "low": False}})
        c.on_system({**msg, "battery": {"percent": 13, "status": "discharging", "charging": False, "low": True}})
        self.assertEqual(c.toasts_said[-1], "Battery is low (13%). Plug in to charge.")

    def test_display_brightness_slider_and_commands(self):
        c = self.connect()
        msg = {**system_state(), "device": ODIN_DEVICE, "display": ODIN_DSI_DISPLAY}
        c.on_system(msg)
        self.press(*TO_GEAR, "confirm")
        self.to("display")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["label"], "")
        self.assertEqual(groups[1]["label"], "Display mode")
        row = groups[0]["rows"][0]
        self.assertEqual((row["kind"], row["label"], row["detail"]), ("volume", "Brightness", "70%"))
        self.assertAlmostEqual(row["level"], 0.7)

        # Enter Display pane: focus lands on Brightness; left/right sends brightness commands.
        self.press("confirm")
        self.assertEqual(self.focused(), "Brightness")
        self.system.sent.clear()
        self.press("left", "right")
        self.assertEqual(self.system.sent, [
            {"cmd": "brightness", "step": -1},
            {"cmd": "brightness", "step": 1},
        ])

        # Mode picker modal title says "Display mode" on handhelds.
        self.press("down", "confirm")
        self.assertEqual(c.picker_view()["title"], "Display mode")

    def test_tv_display_settings_unchanged_without_brightness(self):
        c = self.settings()
        self.to("display")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["label"], "TV mode")
        self.assertNotIn("Brightness", [g["label"] for g in groups])
        self.press("confirm", "confirm")
        self.assertEqual(c.picker_view()["title"], "TV mode")

    def test_hardware_volume_key_toast_updates_in_place_and_skips_sound_and_game(self):
        c = self.connect()
        base = {**system_state(volume=70), "device": ODIN_DEVICE}
        c.on_system(base)
        self.assertEqual(c.toasts_said, [])

        # Press Vol+ on Home: quiet toast appears.
        c.on_system({**base, "sound": {**base["sound"], "volume": 75, "key_seq": 1}})
        self.assertEqual(c.toast_queue, ["Volume 75%"])
        self.assertEqual(c.next_toast(), "Volume 75%")
        self.assertIn("Volume 75%", c.quiet)

        # Press Vol+ again while toast is visible: replaces active toast in place without queuing.
        c.on_system({**base, "sound": {**base["sound"], "volume": 80, "key_seq": 2}})
        self.assertEqual(c.toast, "Volume 80%")
        self.assertEqual(c.toast_queue, [])

        # Clear toast, move to Settings > Sound: no toast while user is already watching the Volume slider.
        c.toast = None
        self.press(*TO_GEAR, "confirm")
        self.to("sound")
        c.on_system({**base, "sound": {**base["sound"], "volume": 85, "key_seq": 3}})
        self.assertIsNone(c.toast)
        self.assertEqual(c.toast_queue, [])

        # During a running game: no stale toast queued.
        self.press("home")
        c.state = "running"
        c.on_system({**base, "sound": {**base["sound"], "volume": 90, "key_seq": 4}})
        self.assertIsNone(c.toast)
        self.assertEqual(c.toast_queue, [])

    def test_controllers_stick_lights_hidden_without_hardware_and_controls_when_present(self):
        c = self.settings()
        self.to("controllers")
        self.assertNotIn("Stick lights", [g["label"] for g in c.settings_view()["groups"]])

        # Handheld with stick lights (initially off).
        sl_off = {
            "enabled": False,
            "mode": "solid",
            "modes": ["solid"],
            "color": "#ff6b2c",
            "brightness": 50,
            "writable": True,
            "backend": "sysfs-multicolor",
        }
        base = {**system_state(), "device": ODIN_DEVICE, "display": ODIN_DSI_DISPLAY, "stick_lights": sl_off}
        c.on_system(base)
        groups = c.settings_view()["groups"]
        sl_group = next(g for g in groups if g["label"] == "Stick lights")
        self.assertEqual([(r["kind"], r["label"], r["detail"], r["swatch"]) for r in sl_group["rows"]],
                         [("picker", "Color", "Off", "")])

        # Navigate into Controllers -> Stick lights -> Color and open the color picker.
        self.press("confirm")
        while self.focused() != "Color":
            self.press("down")
        self.press("confirm")
        pv = c.picker_view()
        self.assertEqual(pv["title"], "Stick lights")
        self.assertEqual(pv["rows"][0]["label"], "Off")
        self.assertTrue(pv["rows"][0]["check"])
        self.assertEqual(pv["rows"][0]["swatch"], "")
        self.assertEqual(pv["rows"][1]["label"], "Orange")
        self.assertEqual(pv["rows"][1]["swatch"], "#ff6b2c")

        # Choose Orange -> enables stick lights with #ff6b2c.
        self.system.sent.clear()
        self.press("down", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "enabled": True, "color": "#ff6b2c"}])
        self.assertEqual(c.picker_view(), {})

        # Once enabled, Brightness slider appears and Left/Right steps brightness.
        sl_on = {**sl_off, "enabled": True, "color": "#ff6b2c", "brightness": 50}
        c.on_system({**base, "stick_lights": sl_on})
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertEqual([(r["kind"], r["label"], r["detail"], r["swatch"]) for r in sl_group["rows"]], [
            ("picker", "Color", "Orange", "#ff6b2c"),
            ("volume", "Brightness", "50%", ""),
        ])
        self.press("down")
        self.assertEqual(self.focused(), "Brightness")
        self.system.sent.clear()
        self.press("right", "left")
        self.assertEqual(self.system.sent, [
            {"cmd": "stick_lights", "step": 1},
            {"cmd": "stick_lights", "step": -1},
        ])

        # Turning off from the Color picker sends enabled=False.
        self.press("up", "confirm")
        self.assertEqual([r["label"] for r in c.picker_view()["rows"] if r["check"]], ["Orange"])
        self.system.sent.clear()
        self.press("up", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "enabled": False}])

    def test_stick_lights_effect_picker_for_multimode_hardware_and_readonly_state(self):
        c = self.settings()
        self.to("controllers")
        sl_multi = {
            "enabled": True,
            "mode": "solid",
            "modes": ["solid", "breathe", "rainbow"],
            "color": "#00d4ff",
            "brightness": 70,
            "writable": True,
            "backend": "hid-aura",
        }
        base = {**system_state(), "device": ODIN_DEVICE, "stick_lights": sl_multi}
        c.on_system(base)
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertEqual([r["label"] for r in sl_group["rows"]], ["Color", "Effect", "Brightness"])

        self.press("confirm")
        while self.focused() != "Effect":
            self.press("down")
        self.press("confirm")
        self.assertEqual(c.picker_view()["title"], "Stick lights effect")
        self.system.sent.clear()
        self.press("down", "confirm")
        self.assertEqual(self.system.sent, [{"cmd": "stick_lights", "mode": "breathe"}])

        # Read-only hardware shows a note and disables interaction.
        c.on_system({**base, "stick_lights": {**sl_multi, "writable": False}})
        sl_group = next(g for g in c.settings_view()["groups"] if g["label"] == "Stick lights")
        self.assertIn("can't be changed", sl_group["note"])


class HandheldFirstSetup(NetBase):
    def test_builtin_pad_and_internal_panel_skip_pairing_and_tv_check(self):
        c = self.connect()
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"] = ODIN_DSI_DISPLAY
        msg["network"] = network(in_use=None, connectivity="none", saved=())
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        # Jumps straight past controller pairing AND TV check to Wi-Fi as Step 1 of 2!
        self.assertEqual(c.screen, "setupwifi")
        self.assertEqual(c.header_view()["step"], "Step 1 of 2")

        # Pressing B on the first step stays on Wi-Fi instead of backing into skipped pairing.
        self.press("back")
        self.assertEqual(c.screen, "setupwifi")

    def test_builtin_pad_already_online_lands_on_profile_step_1_of_1(self):
        c = self.connect()
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"] = ODIN_DSI_DISPLAY
        msg["network"] = network()  # online already
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        self.assertEqual(c.screen, "profile")
        self.assertEqual(c.header_view()["step"], "Step 1 of 1")

    def test_docked_handheld_still_skips_pairing_but_keeps_tv_check_when_not_1080p60(self):
        c = self.connect()
        msg = system_state()
        msg["device"] = ODIN_DEVICE
        msg["display"]["outputs"][0]["rule"] = "largest"
        msg["network"] = network(in_use=None, connectivity="none", saved=())
        msg["setup"] = {"wanted": True}
        c.on_system(msg)

        self.assertEqual(c.screen, "setuptv")
        self.assertEqual(c.header_view()["step"], "Step 1 of 3")


if __name__ == "__main__":
    unittest.main()
