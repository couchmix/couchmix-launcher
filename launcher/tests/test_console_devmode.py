#!/usr/bin/env python3
"""Unit tests for developer mode in the launcher (milestone 020,
couchmix_launcher/devmode.py): About's Developer mode row, the
Developer mode screen in each state (off, turning on, the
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
        """Developer mode's screen, from About's row."""
        c = self.about(**d)
        self.press("confirm")
        self.assertEqual(self.focused(), "Developer mode")
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        return c

    def view(self):
        return self.c.devmode_view()

    def sent(self, cmd):
        return [m for m in self.system.sent if m["cmd"] == cmd]


class AboutRow(DevBase):
    def test_one_press_opens_it(self):
        c = self.about()
        self.assertEqual(self.rows(0), {"Developer mode": "Off"})
        self.press("confirm")  # in among About's rows, on Developer mode
        self.assertEqual((c.pane, self.focused()), (True, "Developer mode"))
        self.press("confirm")
        self.assertEqual(c.screen, "devmode")
        self.assertEqual(c.toast, None, "no hints, no count-down")
        self.assertEqual(self.system.sent[-1], {"cmd": "devmode"}, "asked how it is now")
        self.assertEqual(self.kinds("devmode_open")[-1]["on"], False)

    def test_the_facts_take_no_focus(self):
        c = self.about()
        self.press("confirm")
        self.press("down", "down")
        self.assertEqual(self.focused(), "Developer mode", "the only row that takes the focus")
        self.assertEqual(c.screen, "settings")

    def test_once_its_on_about_says_so(self):
        c = self.settings()
        self.state(on=True, keys=1, extras="installed")
        sections = {s["label"]: s["detail"] for s in c.settings_view()["sections"]}
        self.assertEqual(sections["About"], "Developer mode on")
        self.to("about")
        self.assertEqual(self.rows(0), {"Developer mode": "On"})
        self.press("confirm", "confirm")
        self.assertEqual(c.screen, "devmode")

    def test_off_about_says_nothing(self):
        c = self.about()
        self.assertEqual({s["label"]: s["detail"] for s in c.settings_view()["sections"]}["About"], "")


class Screen(DevBase):
    def test_off(self):
        c = self.to_screen()
        v = self.view()
        self.assertEqual((v["title"], v["line"], v["buttons"], v["focus"]),
                         ("Developer mode", devmode.OFF_LINE, ["Turn on", "Cancel"], 1))
        self.press("confirm")  # Cancel, where the presses that got here land
        self.assertEqual((c.screen, c.section(), c.pane), ("settings", "about", True))
        self.assertEqual(self.sent("devmode")[-1:], [{"cmd": "devmode"}], "nothing turned on")

    def test_b_leaves(self):
        c = self.to_screen()
        self.press("back")
        self.assertEqual((c.screen, c.section()), ("settings", "about"))

    def test_turn_on_then_the_code_then_a_key(self):
        self.to_screen()
        self.press("left", "confirm")
        self.assertEqual(self.sent("devmode")[-1], {"cmd": "devmode", "on": True})
        self.state(busy="on")
        v = self.view()
        self.assertEqual((v["status"]["text"], v["status"]["icon"], v["buttons"]), ("Turning on...", "busy", []))
        self.press("confirm")  # nothing to press
        self.assertEqual(self.sent("devmode_enroll"), [])
        self.state(on=True, extras="installing")
        self.assertEqual(self.sent("devmode_enroll"), [{"cmd": "devmode_enroll", "start": True}], "the code at once")
        self.state(on=True, extras="installing", enroll=code())
        v = self.view()
        self.assertEqual((v["code"], v["command"], v["buttons"]),
                         ("482 913", "dev/couchmix-dev enroll 482913", ["Done"]))
        self.assertIn("5 minutes", v["note"])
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
        self.to_screen(on=True)
        self.press("confirm")  # Add a key
        self.state(on=True, enroll=code())
        self.state(on=True, enroll=code(pending={"fingerprint": FP, "comment": "me@mac", "peer": "192.168.86.20"}))
        v = self.view()
        self.assertEqual(v["key"], {"comment": "me@mac", "fingerprint": FP, "peer": "Sent from 192.168.86.20"})
        self.assertEqual((v["code"], v["buttons"], v["focus"]), ("", ["Add key", "Don't add"], 1))
        self.assertIn("couchmix-dev shows", v["line"])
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
        self.press("confirm")  # About's Developer mode row: straight back in
        self.assertEqual(c.screen, "devmode")
        self.assertEqual(self.view()["status"], {})
        self.assertEqual(len(self.sent("devmode_enroll")), n)

    def test_nothing_drawn_over_a_game(self):
        c = self.to_screen(on=True)
        c.on_sup({"event": "state", "state": "running", "cart": "probe.cmx"})
        self.assertEqual(self.view(), {})


if __name__ == "__main__":
    unittest.main()
