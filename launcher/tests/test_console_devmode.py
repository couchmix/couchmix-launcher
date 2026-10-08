#!/usr/bin/env python3
"""Unit tests for developer mode in the launcher (milestone 020,
couchmix_launcher/devmode.py): the version line's seven presses and the
count-down, the Developer mode screen in each state (off, turning on, the
code, a key in, a code run out, on, set up by setup.sh, not there at all),
Turn off's question, the code ended whenever the screen goes, and what
About says. couchmix-system's side is faked: its state, as devmode.py in
system/ sends it. Standard library only:

  python3 -m unittest tests.test_console_devmode      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from couchmix_launcher import devmode  # noqa: E402
from couchmix_launcher.console import NO_SYSTEM  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402

FP = "SHA256:47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU"


def dev(on=False, busy=None, locked=None, enroll=None, available=True, keys=0, extras="none", error=None,
        ssh=None):
    return {"available": available, "on": on, "locked": locked, "busy": busy, "how": "ui" if on else None,
            "ssh": ssh or ("active" if on else "inactive"), "keys": keys, "user": "couchmix", "host": "couchmix",
            "extras": extras, "extras_error": None, "error": error, "enroll": enroll}


def code(c="482913", tries=3, ended=None, key=None, pending=None):
    return {"code": None if ended else c, "for_s": 300, "tries_left": tries, "port": 7979, "advertised": True,
            "ended": ended, "error": None, "key": key, "pending": pending}


THEIRS = "SHA256:Zk9q1H4m2ZPOoPoOK0mQ0w4FvN3oX1o5WJ0w7sYc7a8"


class DevBase(SystemBase):
    def state(self, **d):
        self.c.on_system({**system_state(), "devmode": dev(**d)})

    def about(self, **d):
        c = self.settings()
        self.state(**d)
        self.to("about")
        return c

    def to_screen(self, **d):
        """Developer mode's screen, the hidden way."""
        c = self.about(**d)
        self.press("confirm")
        self.assertEqual(self.focused(), "Launcher")
        for _ in range(devmode.VERSION_TAPS):
            self.press("confirm")
            if c.screen == "devmode":
                break
        self.assertEqual(c.screen, "devmode")
        return c

    def view(self):
        return self.c.devmode_view()

    def sent(self, cmd):
        return [m for m in self.system.sent if m["cmd"] == cmd]


class VersionLine(DevBase):
    def test_seven_presses_and_a_count_down_from_the_third(self):
        c = self.about()
        self.press("confirm")  # in among About's rows, on the version line
        toasts = []
        for n in range(1, 7):
            self.press("confirm")
            self.assertEqual(c.screen, "settings", n)
            toasts.append(c.toast or (c.toast_queue[-1] if c.toast_queue else None))
            self.assertLessEqual(len([t for t in c.toast_queue + [c.toast] if t in c.dev_toasts]), 1,
                                 "each takes the last one's place")
            if c.toast is None:
                c.next_toast()  # as the backend shows the first
        self.assertEqual(toasts, [None, None, "Press A 4 more times for developer mode.",
                                  "Press A 3 more times for developer mode.",
                                  "Press A 2 more times for developer mode.",
                                  "Press A once more for developer mode."])
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        self.assertNotIn(c.toast, c.dev_toasts, "the count-down's last goes as the screen comes")
        self.assertEqual(self.system.sent[-1], {"cmd": "devmode"}, "asked how it is now")
        self.assertEqual([r["n"] for r in self.kinds("version_press")], [1, 2, 3, 4, 5, 6, 7])

    def test_presses_far_apart_start_again(self):
        c = self.about()
        self.press("confirm")
        for _ in range(5):
            self.press("confirm")
        self.clock.t += devmode.TAP_GAP_S + 0.1
        for _ in range(5):
            self.press("confirm")
        self.assertEqual(c.screen, "settings")
        self.press("confirm", "confirm")
        self.assertEqual(c.screen, "devmode")

    def test_other_rows_and_sections_dont_count(self):
        c = self.about()
        self.press("confirm")
        for _ in range(4):
            self.press("confirm")
        self.press("back", "up", "down")  # out to the sections and back
        self.assertEqual(c.dev_taps, 4, "still counting within the gap")
        c.open_settings("about")
        self.assertEqual(c.dev_taps, 0, "Settings again: from the start")

    def test_once_its_on_one_press_opens_it_and_about_says_so(self):
        c = self.settings()
        self.state(on=True, keys=1, extras="installed")
        sections = {s["label"]: s["detail"] for s in c.settings_view()["sections"]}
        self.assertEqual(sections["About"], "Developer mode on")
        self.to("about")
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])
        self.press("confirm")
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Developer mode")])
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        self.assertEqual(c.toast, None)

    def test_off_about_says_nothing(self):
        c = self.about()
        self.assertEqual({s["label"]: s["detail"] for s in c.settings_view()["sections"]}["About"], "")
        self.assertEqual(c.hints(), [("B", "Back")])


class Screen(DevBase):
    def test_off(self):
        c = self.to_screen()
        v = self.view()
        self.assertEqual((v["title"], v["line"], v["buttons"], v["focus"]),
                         ("Developer mode", devmode.OFF_LINE, ["Turn on", "Cancel"], 1))
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])
        self.press("confirm")  # Cancel, where the presses that got here land
        self.assertEqual((c.screen, c.section(), c.pane), ("settings", "about", True))
        self.assertEqual(self.sent("devmode")[-1:], [{"cmd": "devmode"}], "nothing turned on")

    def test_b_leaves(self):
        c = self.to_screen()
        self.press("back")
        self.assertEqual((c.screen, c.section()), ("settings", "about"))

    def test_turn_on_then_the_code_then_a_key(self):
        c = self.to_screen()
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode")[-1], {"cmd": "devmode", "on": True})
        self.state(busy="on")
        v = self.view()
        self.assertEqual((v["status"]["text"], v["status"]["icon"], v["buttons"]), ("Turning on...", "busy", []))
        self.assertEqual(c.hints(), [("B", "Back")])
        self.press("confirm")  # nothing to press
        self.assertEqual(self.sent("devmode_enroll"), [])
        self.state(on=True, extras="installing")
        self.assertEqual(self.sent("devmode_enroll"), [{"cmd": "devmode_enroll", "start": True}], "the code at once")
        self.state(on=True, extras="installing", enroll=code())
        v = self.view()
        self.assertEqual((v["code"], v["command"], v["buttons"]),
                         ("482 913", "dev/couchmix-dev enroll 482913", ["Done"]))
        self.assertIn("5 minutes", v["note"])
        self.assertEqual(c.hints(), [("A", "Done")])
        self.state(on=True, enroll=code(tries=2))
        self.assertIn("A wrong code was sent: 2 tries left.", self.view()["note"])
        self.state(on=True, keys=1, enroll=code(ended="enrolled",
                                                key={"fingerprint": FP, "comment": "me@mac", "added": True}))
        v = self.view()
        self.assertEqual((v["status"]["text"], v["status"]["detail"], v["status"]["icon"], v["code"]),
                         ("Added me@mac's key.", FP, "check", ""))
        self.assertEqual(v["note"], "Connect with ssh couchmix@couchmix.local")
        self.assertEqual(v["buttons"], ["Done"])
        self.press("confirm")  # Done
        self.assertEqual(self.sent("devmode_enroll")[-1], {"cmd": "devmode_enroll", "stop": True})
        self.state(on=True, keys=1, extras="installed")
        v = self.view()
        self.assertEqual(v["rows"], [{"label": "Developer mode", "detail": "On", "tone": ""},
                                     {"label": "SSH", "detail": "couchmix@couchmix.local", "tone": ""},
                                     {"label": "Keys", "detail": "1", "tone": ""},
                                     {"label": "Bench tools", "detail": "Installed", "tone": ""}])
        self.assertEqual((v["buttons"], v["focus"]), (["Add a key", "Turn off"], 0))

    def test_a_key_on_the_tv_is_added_only_with_add_key(self):
        """The right code isn't enough: the TV shows the key's fingerprint,
        and only Add key, chosen there, adds it."""
        c = self.to_screen(on=True)
        self.press("confirm")  # Add a key
        self.state(on=True, enroll=code())
        self.state(on=True, enroll=code(pending={"fingerprint": FP, "comment": "me@mac", "peer": "192.168.86.20"}))
        v = self.view()
        self.assertEqual(v["key"], {"comment": "me@mac", "fingerprint": FP, "peer": "Sent from 192.168.86.20"})
        self.assertEqual((v["code"], v["buttons"], v["focus"]), ("", ["Add key", "Don't add"], 1))
        self.assertIn("couchmix-dev shows", v["line"])
        self.assertEqual(c.hints(), [("B", "Don't add"), ("A", "Select")])
        n = len(self.sent("devmode_enroll"))
        self.press("left", "confirm")  # a moment too soon: an A meant for Done mustn't add it
        self.assertEqual(self.sent("devmode_enroll")[n:], [])
        self.clock.t += devmode.CONFIRM_SETTLE_S
        self.press("confirm")
        self.assertEqual(self.sent("devmode_enroll")[n:], [{"cmd": "devmode_enroll", "accept": True}])
        self.state(on=True, keys=1, enroll=code(ended="enrolled",
                                                key={"fingerprint": FP, "comment": "me@mac", "added": True}))
        self.assertEqual(self.view()["status"]["text"], "Added me@mac's key.")

    def test_a_key_thats_not_yours(self):
        c = self.to_screen(on=True)
        self.press("confirm")
        self.state(on=True, enroll=code(pending={"fingerprint": THEIRS, "comment": "me@mac", "peer": "192.168.86.66"}))
        self.clock.t += devmode.CONFIRM_SETTLE_S
        n = len(self.sent("devmode_enroll"))
        self.press("confirm")  # Don't add, where the focus is
        self.assertEqual(self.sent("devmode_enroll")[n:], [{"cmd": "devmode_enroll", "accept": False}])
        self.state(on=True, enroll=code(ended="declined"))
        v = self.view()
        self.assertEqual((v["status"]["text"], v["buttons"]), ("The key wasn't added.", ["New code", "Done"]))
        self.assertEqual(c.screen, "devmode")

    def test_b_on_a_key_adds_nothing(self):
        self.to_screen(on=True)
        self.press("confirm")
        self.state(on=True, enroll=code(pending={"fingerprint": FP, "comment": "", "peer": ""}))
        self.assertEqual(self.view()["key"]["comment"], "A key with no name")
        self.press("back")
        self.assertEqual(self.sent("devmode_enroll")[-1], {"cmd": "devmode_enroll", "stop": True})
        self.assertNotIn({"cmd": "devmode_enroll", "accept": True}, self.sent("devmode_enroll"))

    def test_a_code_run_out_and_too_many_wrong_codes(self):
        c = self.to_screen(on=True)
        for ended, words in (("expired", "The code ran out."), ("too_many", "Too many wrong codes, so it stopped.")):
            self.state(on=True, enroll=code(ended=ended))
            v = self.view()
            self.assertEqual((v["status"]["icon"], v["buttons"], v["focus"]), ("bad", ["New code", "Done"], 0))
            self.assertTrue(v["status"]["text"].startswith(words), v["status"]["text"])
            n = len(self.sent("devmode_enroll"))
            self.press("confirm")
            self.assertEqual(self.sent("devmode_enroll")[n:], [{"cmd": "devmode_enroll", "start": True}])
        self.assertEqual(c.screen, "devmode")

    def test_add_a_key(self):
        self.to_screen(on=True, keys=2, extras="installed")
        self.press("confirm")
        self.assertEqual(self.sent("devmode_enroll"), [{"cmd": "devmode_enroll", "start": True}])

    def test_turn_off_asks_first_on_cancel(self):
        c = self.to_screen(on=True, keys=1, extras="installed")
        self.press("right", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["yes"], d["no"], d["focus"]),
                         ("Turn off developer mode?", "Turn off", "Cancel", "no"))
        self.assertIn("keys, sudo", d["body"])
        self.press("confirm")  # Cancel
        self.assertEqual([m for m in self.sent("devmode") if "on" in m], [])
        self.press("confirm")  # Turn off again
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode")[-1], {"cmd": "devmode", "on": False})
        self.state(busy="off")
        self.assertEqual(self.view()["status"]["text"], "Turning off...")
        self.state()
        self.assertEqual((c.screen, self.view()["buttons"]), ("devmode", ["Turn on", "Cancel"]))

    def test_set_up_by_setup_sh(self):
        c = self.to_screen(on=True, locked="setup.sh", keys=1)
        v = self.view()
        self.assertEqual(v["rows"][0], {"label": "Developer mode", "detail": "On, set up by setup.sh", "tone": ""})
        self.assertNotIn("Bench tools", [r["label"] for r in v["rows"]], "setup.sh's own")
        self.assertEqual(v["buttons"], ["Add a key", "Done"], "no Turn off")
        self.assertIn("stays on", v["line"])
        self.press("right", "confirm")
        self.assertEqual((c.screen, c.confirm), ("settings", None))
        self.assertEqual([m for m in self.sent("devmode") if m.get("on") is False], [])

    def test_not_on_this_console(self):
        c = self.to_screen(available=False)
        v = self.view()
        self.assertEqual((v["line"], v["buttons"]), (devmode.NOT_INSTALLED, ["Back"]))
        self.assertEqual(c.hints(), [("A", "Back")])
        self.press("confirm")
        self.assertEqual(c.screen, "settings")

    def test_without_couchmix_system(self):
        c = self.to_screen()
        self.system.up = False
        c.on_system_down()
        self.assertEqual(self.view()["line"], NO_SYSTEM)

    def test_a_refusal_and_a_failure_are_said(self):
        self.to_screen()
        self.press("left", "confirm")
        self.c.on_system({"reply_to": "devmode", "ok": False, "error": "not_allowed"})
        v = self.view()
        self.assertEqual((v["note"], v["tone"]), (devmode.ERRORS["not_allowed"], "bad"))
        self.press("confirm")  # again
        self.state(busy="on")
        self.state(error="failed")
        v = self.view()
        self.assertEqual((v["note"], v["buttons"]), (devmode.ERRORS["failed"], ["Turn on", "Cancel"]))
        self.assertEqual(self.sent("devmode_enroll"), [], "no code for a console that isn't on")


class TheCodeGoesWithTheScreen(DevBase):
    def test_b_ends_the_code_then_leaves(self):
        c = self.to_screen(on=True)
        self.press("confirm")  # Add a key
        self.state(on=True, enroll=code())
        self.press("back")
        self.assertEqual((c.screen, self.sent("devmode_enroll")[-1]), ("devmode", {"cmd": "devmode_enroll",
                                                                                   "stop": True}))
        self.assertEqual(self.view()["code"], "", "gone from the screen at once")
        self.state(on=True)
        self.press("back")
        self.assertEqual(c.screen, "settings")

    def test_home_ends_it(self):
        c = self.to_screen(on=True)
        self.state(on=True, enroll=code())
        c.press("home", "pad0")
        self.assertEqual(c.screen, "home")
        self.assertEqual(self.sent("devmode_enroll")[-1], {"cmd": "devmode_enroll", "stop": True})

    def test_a_code_nobody_can_see_is_ended(self):
        c = self.settings()
        self.state(on=True, enroll=code())
        self.assertEqual(c.screen, "settings")
        self.assertEqual(self.sent("devmode_enroll"), [{"cmd": "devmode_enroll", "stop": True}])

    def test_how_it_ended_is_said_once(self):
        c = self.to_screen(on=True)
        self.state(on=True, enroll=code(ended="expired"))
        self.press("right", "confirm")  # Done
        self.state(on=True)
        self.press("back")
        self.assertEqual(c.screen, "settings")
        n = len(self.sent("devmode_enroll"))
        self.press("confirm")  # the version line, on: straight back in
        self.assertEqual(c.screen, "devmode")
        self.assertEqual(self.view()["status"], {})
        self.assertEqual(len(self.sent("devmode_enroll")), n)

    def test_nothing_drawn_over_a_game(self):
        c = self.to_screen(on=True)
        c.on_sup({"event": "state", "state": "running", "cart": "probe.wasc"})
        self.assertEqual(self.view(), {})


if __name__ == "__main__":
    unittest.main()
