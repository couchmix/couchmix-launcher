"""The two paused views, modal precedence, and in-game settings."""
import os
import tempfile
from unittest.mock import patch

from couchmix_launcher.console import PLACE_SAVE_S, read_place
from couchmix_launcher.quickmenu import MODE_REPLY_TIMEOUT_S, button_target
from test_console_settings import SystemBase


def mode(width, hz):
    return dict(width=width, height=1080, id=f"{width}x1080@{hz}", hz=hz)


class QuickMenuTests(SystemBase):
    def drawer(self, gid="dev:a1", **fields):
        c = self.connect()
        self.fields = dict(event="state", state="paused", game=gid, quick_menu=True,
                           fps_limit_supported=True, controller_remap={}, fps_limit=0, **fields)
        c.on_sup(self.fields)
        return c

    def focus(self, key):
        c = self.c
        rows = c.quick_rows()
        delta = next(i for i, r in enumerate(rows) if r["key"] == key) - c.quick_index
        self.press(*(["up" if delta < 0 else "down"] * abs(delta)))

    def pad(self, action, **kwargs):
        self.c.on_input(dict(event="press", slot=0, key="p0", action=action, **kwargs))

    def test_same_state_switch_and_sent_press_echo(self):
        c = self.drawer()
        self.assertEqual(c.look(), "quickmenu")
        self.assertEqual(c.quick_view()["rows"][0]["key"], "resume")
        self.pad("quick_menu", sent="quick_menu")
        self.assertNotIn("resume", self.sup.cmds())
        self.focus("remap")
        self.press("confirm")
        c.on_sup(self.fields)
        self.assertEqual(c.quick_page, "remap", "a settings broadcast preserves focus")
        self.pad("home")
        self.assertEqual(self.sup.cmds()[-1], "home")
        c.on_sup(dict(self.fields, quick_menu=False))
        self.assertEqual((c.look(), c.screen, c.row_key), ("content", "home", ("game", c.game)))
        self.press("start", "down", "down", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "quick_menu")
        c.on_sup(self.fields)
        self.assertIsNone(c.opts)
        self.assertEqual(c.quick_page, "root")
        self.pad("quick_menu", sent=None)
        self.assertEqual(c.look(), "clear")
        self.assertNotIn("resume", self.sup.cmds())
        c.send_prepared_resume(c.quick_resume)
        self.advance(1)
        self.assertEqual(self.sup.cmds().count("resume"), 1)

    def test_unexposed_resume_and_exit_while_drawer_is_open(self):
        c = self.drawer()
        self.press("confirm")  # no clear-frame callback in this harness
        self.advance(1)
        self.assertEqual(self.sup.cmds().count("resume"), 1)
        c.on_sup(dict(reply_to="resume", ok=False))
        self.assertEqual(c.look(), "quickmenu")
        self.focus("close")
        self.press("confirm")
        self.assertEqual(c.dialog_view()["focus"], "no")
        self.pad("home")
        self.pad("quick_menu")
        self.assertNotIn("home", self.sup.cmds())
        self.assertEqual(self.sup.cmds().count("resume"), 1)
        self.press("back")
        self.assertIsNone(c.confirm)
        self.press("confirm", "left", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen, c.quick_menu, c.picker), ("content", "home", False, None))

    def test_shortcut_returns_to_game_from_remap(self):
        c = self.drawer()
        self.focus("remap")
        self.press("confirm", "back")
        self.assertEqual((c.quick_page, c.resume_pending), ("root", False))
        self.press("confirm")
        self.pad("quick_menu", sent=None)
        self.assertEqual(c.look(), "clear")
        self.advance(1)
        self.assertEqual(self.sup.cmds().count("resume"), 1)

    def test_only_current_resolution_and_trial_captures_home_and_back(self):
        c = self.drawer()
        base, faster, other = mode(1920, 59.94), mode(1920, 120), mode(2560, 144)
        c.on_system(dict(event="system", display={"outputs": [dict(name="HDMI-A-1", mode=base,
                    modes=[other, faster, base, dict(base, id="dup")])] }, sound={"volume": 65, "muted": True}))
        self.focus("volume")
        self.press("left", "right", "down", "confirm")
        self.assertEqual(self.system.sent[-3:], [dict(cmd="volume", step=-1), dict(cmd="volume", step=1), dict(cmd="mute")])
        self.focus("refresh")
        self.press("confirm")
        self.assertEqual([r["label"] for r in c.picker_view()["rows"]], ["59.94 Hz", "120 Hz"])
        self.press("down", "confirm")
        self.assertEqual(self.system.sent[-1], dict(cmd="set_mode", mode=faster["id"], output="HDMI-A-1"))
        self.pad("home")  # the display is switching, before its state arrives
        self.press("back")
        self.assertFalse(c.resume_pending)
        c.on_system(dict(event="system", display={"trial": {"mode": faster, "seconds": 15}}))
        self.assertEqual(c.dialog_view()["kind"], "keep")
        self.pad("home")
        self.pad("quick_menu")
        self.assertNotIn("home", self.sup.cmds())
        self.assertFalse(c.resume_pending)
        self.press("back")
        self.assertEqual(self.system.cmds()[-1], "revert_mode")
        self.assertEqual(c.look(), "quickmenu")
        c.on_system(dict(event="system", display={"outputs": [dict(name="TV", mode=faster, modes=[other, faster])]}))
        rate = next(r for r in c.quick_rows() if r["key"] == "refresh")
        self.assertEqual((rate["enabled"], rate["detail"]), (False, "Only 120 Hz supported"))
        self.press("confirm")
        self.assertIsNone(c.picker)

    def choose_refresh(self):
        c = self.c
        base, faster = mode(1920, 60), mode(1920, 120)
        display = {"outputs": [dict(name="TV", mode=base, modes=[base, faster])], "trial": None}
        c.on_system(dict(event="system", display=display))
        self.focus("refresh")
        self.press("confirm", "down", "confirm")
        self.assertTrue(c.quick_mode_pending)
        return display, faster

    def test_refresh_reply_recovers_with_expired_or_unbroadcast_trial(self):
        c = self.drawer()
        for message in ({"event": "system"}, {"reply_to": "status", "ok": True}):
            with self.subTest(message=message):
                display, _ = self.choose_refresh()
                c.on_system(dict(reply_to="set_mode", ok=True))
                self.assertEqual(self.system.cmds()[-1], "status")
                c.on_system(dict(message, display=display))
                self.assertFalse(c.quick_mode_pending)
                self.pad("home")
                self.assertEqual(self.sup.cmds()[-1], "home")

    def test_repeated_refresh_trial_and_missing_reply(self):
        c = self.drawer()
        display, faster = self.choose_refresh()
        c.trial_answered = faster["id"]
        c.on_system(dict(event="system", display=dict(display, trial={"mode": faster, "seconds": 12})))
        self.assertEqual(c.dialog_view()["kind"], "keep")
        self.assertFalse(c.quick_mode_pending)
        self.press("back")
        self.advance(2)
        self.choose_refresh()
        self.advance(MODE_REPLY_TIMEOUT_S - 1)
        self.assertTrue(c.quick_mode_pending, "an earlier request's timeout must not release this one")
        self.advance(2)
        self.assertFalse(c.quick_mode_pending)
        self.press("back")
        self.assertTrue(c.resume_pending)

    def test_frame_limit_refusal_is_a_single_settings_message(self):
        c = self.drawer("steam:71")
        detail = "The game frame rate limiter is unavailable."
        with patch.object(c, "launch_failed") as failed:
            c.on_sup(dict(event="rejected", reason="fps_limit_unavailable", detail=detail))
            c.on_sup(dict(reply_to="set_fps_limit", ok=False, reason="fps_limit_unavailable", detail=detail))
        self.assertEqual(c.toast_queue, [detail])
        failed.assert_not_called()

    def test_steam_fps_hud_preference_and_unavailable_controls(self):
        c = self.drawer("steam:25")
        self.assertIn("continues running", c.quick_view()["note"])
        self.focus("fps_limit")
        self.press("confirm", "down", "down", "confirm")
        self.assertEqual(self.sup.sent[-1], dict(cmd="set_fps_limit", game=c.game, fps_limit=40))
        c.on_sup(dict(self.fields, fps_limit=40, fps_limit_supported=False))
        self.press("confirm")
        self.assertIsNone(c.picker)
        self.focus("hud_mode")
        self.assertEqual(c.quick_view()["hint"], "Unavailable in this session")
        self.press("confirm")
        self.assertIsNone(c.picker)
        self.system.up = False
        self.focus("volume")
        self.assertEqual(c.quick_view()["hint"], "System service unavailable")
        self.focus("hud_mode")
        c.hud_available = True
        with tempfile.TemporaryDirectory() as tmp:
            c.place_path = os.path.join(tmp, "launcher-state.json")
            self.press("confirm", "down", "down", "confirm")
            self.assertEqual(c.hud_mode, "detailed")
            self.advance(PLACE_SAVE_S + 0.1)
            self.assertEqual(read_place(c.place_path)["hud_mode"], "detailed")
        c.on_input({"event": "pads", "pads": []})
        remap = next(r for r in c.quick_rows() if r["key"] == "remap")
        self.assertEqual((remap["enabled"], remap["detail"]), (False, "Connect a controller"))

    def test_presets_and_custom_positional_bindings_follow_selected_controller(self):
        c = self.drawer("steam:25")
        c.pads_changed([{"key": "p0", "slot": 0, "layout": "nintendo", "can_chord": True},
                        {"key": "p1", "slot": 1, "layout": "playstation", "can_chord": True}])
        self.focus("remap")
        self.press("confirm")
        self.assertIn("all players", c.quick_view()["note"])
        self.assertIn("before Steam Input", c.quick_view()["note"])
        self.press("confirm", "down", "confirm")
        saved = self.sup.sent[-1]["remap"]
        self.assertEqual(saved, {"swap_face_ab": True, "swap_face_xy": True})
        c.on_sup(dict(self.fields, controller_remap=saved))
        c.on_sup(dict(reply_to="set_controller_remap", ok=True))
        self.focus("a")
        self.pad("confirm")
        self.assertEqual(c.picker_view()["title"], "Map B to")
        self.press("down", "down", "down", "confirm")
        self.assertEqual(self.sup.sent[-1], dict(cmd="set_controller_remap", game=c.game,
                                                  remap={**saved, "buttons": {"a": "x"}}))
        self.assertEqual(button_target("a", self.sup.sent[-1]["remap"]), "x")
        c.on_sup(dict(self.fields, controller_remap=self.sup.sent[-1]["remap"]))
        c.on_sup(dict(reply_to="set_controller_remap", ok=True))
        self.focus("reset")
        self.press("confirm")
        self.assertEqual(self.sup.sent[-1]["remap"], {})
        self.press("back")
        self.assertEqual(c.quick_page, "root")
        self.assertFalse(c.resume_pending)

    def test_pairing_power_pad_loss_and_layout_hints(self):
        c = self.drawer()
        c.pads_changed([dict(key="p0", slot=0, layout="playstation", can_chord=True)])
        self.assertIn("PS + ×", c.quick_hint())
        c.power_pressed()
        self.assertTrue(c.power_view()["menu"])
        self.pad("home")
        self.assertNotIn("home", self.sup.cmds())
        self.press("back")
        self.assertFalse(c.power_menu)
        c.prompt = dict(request="confirmation", id=3, name="DualSense")
        self.pad("home")
        self.assertEqual(c.dialog_view()["kind"], "prompt")
        self.press("back")
        self.assertFalse(self.bt.sent[-1]["accept"])
        c.pads_changed([])
        self.advance(3.2)
        self.assertEqual(self.sup.cmds()[-1], "home")
        c.on_sup(dict(self.fields, quick_menu=False))
        self.assertEqual(c.screen, "pairing")
        c.pads_changed([dict(key="p0", slot=0, can_chord=False)])
        self.assertIn("Options", c.quick_hint())
        self.assertEqual(c.option_items(c.paused_key())[-1], ("Quick menu", "quick_menu"))
        c.on_sup(dict(self.fields, quick_menu=False, paused_during_launch=True))
        self.assertNotIn("quick_menu", [cmd for _, cmd in c.option_items(c.paused_key())])
