#!/usr/bin/env python3
"""Unit tests for the time zone in the launcher (decided 2026-10-08,
couchmix_launcher/timezone.py): Settings > Time zone and what it says of
how the zone came to be, the regions and then the cities over it (LB and RB
a letter at a time, B back a level), the household's choice sent and seen
through, the zone on the setup's last step, and the clock's zone in the
header. couchmix-system's side is faked: its state and its list, as
timezone.py in system/ sends them. Standard library only:

  python3 -m unittest tests.test_console_timezone      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from couchmix_launcher import timezone  # noqa: E402
from couchmix_launcher.console import NO_SYSTEM, PICKER_SHOWN  # noqa: E402
from test_console_network import NetBase, network  # noqa: E402
from test_console_profiles import ONE, profiles_msg  # noqa: E402
from test_console_settings import SystemBase, system_state  # noqa: E402

ZONES = [["America/Argentina/Buenos_Aires", "Americas", "Buenos Aires", "Argentina"],
         ["America/Bogota", "Americas", "Bogota", "Colombia"],
         ["America/Chicago", "Americas", "Chicago", "United States"],
         ["America/Denver", "Americas", "Denver", "United States"],
         ["America/Indiana/Knox", "Americas", "Knox, Indiana", "United States"],
         ["America/Lima", "Americas", "Lima", "Peru"],
         ["America/Los_Angeles", "Americas", "Los Angeles", "United States"],
         ["America/Mexico_City", "Americas", "Mexico City", "Mexico"],
         ["America/New_York", "Americas", "New York", "United States"],
         ["America/Toronto", "Americas", "Toronto", "Canada"],
         ["Asia/Tokyo", "Asia", "Tokyo", "Japan"],
         ["Europe/Amsterdam", "Europe", "Amsterdam", "Netherlands"],
         ["Europe/London", "Europe", "London", "United Kingdom"]]


def tz(zone="Europe/London", auto=True, busy=None, how=None, error=None, gave_up=False):
    z = next((x for x in ZONES if x[0] == zone), [zone, "", zone.split("/")[-1], ""])
    return {"zone": zone, "region": z[1], "city": z[2], "country": z[3], "auto": auto, "busy": busy, "how": how,
            "error": error, "gave_up": gave_up}


class TzBase(SystemBase):
    def state(self, net=None, **t):
        msg = system_state()
        msg["time_zone"] = tz(**t)
        msg["network"] = net or network(in_use=None, connectivity="none")
        self.c.on_system(msg)

    def to_tz(self, **t):
        c = self.settings()
        self.state(**t)
        self.to("timezone")
        return c

    def zones(self):
        self.c.on_system({"reply_to": "time_zone", "ok": True, "time_zone": tz(), "zones": ZONES})

    def picker(self):
        v = self.c.picker_view()
        return v["title"], [r["label"] for r in v["rows"] if r["focused"]], [r["label"] for r in v["rows"]
                                                                              if r["check"]]


class Section(TzBase):
    def test_the_section_says_the_zone(self):
        c = self.to_tz()
        sections = {s["label"]: s["detail"] for s in c.settings_view()["sections"]}
        self.assertEqual(sections["Time zone"], "London")
        self.assertEqual(self.system.cmds()[-1], "time_zone", "the list asked for as the section shows")
        g = c.settings_view()["groups"]
        self.assertEqual([(r["kind"], r["label"], r["detail"]) for r in g[0]["rows"]],
                         [("picker", "London", "United Kingdom")])
        self.assertEqual(g[0]["note"], "The console looks up its time zone the first time it's online, or you can "
                                       "choose it here.")
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])

    def test_how_it_came_to_be(self):
        c = self.to_tz()

        def note(**t):
            self.state(**t)
            return c.settings_view()["groups"][0]["note"]
        self.assertEqual(note(busy="looking"), "Looking up the time zone where the console is...")
        self.assertIn("couldn't look up its time zone. It tries again later",
                      note(error="lookup_failed"))
        self.assertEqual(note(zone="America/Los_Angeles", auto=False, how="looked_up"),
                         "Looked up from where the console's internet connection is.")
        self.assertEqual(note(zone="America/Los_Angeles", auto=False, how="chosen"), "")
        self.assertEqual(note(zone="America/Los_Angeles", auto=False), "", "set up by setup.sh: nothing to say")
        self.state(net=network(), auto=True)
        self.assertEqual(c.settings_view()["groups"][0]["note"], "Looking up the time zone where the console is...",
                         "online and never chosen: it's on its way")
        self.state(net=network(), auto=True, error="lookup_failed", gave_up=True)
        self.assertEqual(c.settings_view()["groups"][0]["note"],
                         "The console couldn't look up its time zone. You can choose it here.", "given up")
        self.state(net=network(in_use=None, ethernet={"connected": True}, connectivity="limited"), auto=True)
        self.assertEqual(c.settings_view()["groups"][0]["note"], "The console looks up its time zone the first "
                         "time it's online, or you can choose it here.",
                         "Ethernet with no way out: couchmix-system doesn't look it up, so it isn't said to")

    def test_without_couchmix_system(self):
        c = self.to_tz()
        self.system.up = False
        self.assertEqual(c.settings_view()["groups"][0]["note"], NO_SYSTEM)


class Pickers(TzBase):
    def test_a_region_then_a_city(self):
        c = self.to_tz(zone="America/Los_Angeles", auto=False, how="looked_up")
        self.zones()
        self.press("confirm", "confirm")  # in among its settings, A on the zone
        self.assertEqual(self.picker(), ("Time zone", ["Americas"], ["Americas"]), "on the region in use")
        v = c.picker_view()
        self.assertEqual([r["label"] for r in v["rows"]], ["Americas", "Asia", "Europe"])
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], v["more"]), ("Americas", f"4–{3 + PICKER_SHOWN} of 10"))
        self.assertEqual(self.picker()[1:], (["Los Angeles"], ["Los Angeles"]), "on the zone in use, ticked")
        self.assertEqual(next(r["detail"] for r in v["rows"] if r["focused"]), "United States")
        self.assertEqual(c.hints(), timezone.TZ_HINTS)
        self.press("down", "down")
        self.assertEqual(self.picker()[1], ["New York"])
        self.press("confirm")
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "America/New_York"})
        self.assertEqual((c.screen, c.picker, c.pane), ("settings", None, True))
        self.state(zone="America/New_York", auto=False, how="chosen")
        self.assertIsNone(c.tz_picked)
        self.assertEqual(c.settings_view()["groups"][0]["rows"][0]["label"], "New York")
        self.assertEqual(c.header_view()["zone"], "America/New_York", "the clock drawn again")
        self.assertEqual(c.toasts_said, [])

    def test_letters_and_b_back_a_level(self):
        c = self.to_tz()
        self.zones()
        self.press("confirm", "confirm")
        self.assertEqual(self.picker()[1], ["Europe"])
        self.press("up", "up", "confirm")  # Americas, from London: none ticked there
        self.assertEqual(self.picker(), ("Americas", ["Buenos Aires"], []))
        self.press("rb")
        self.assertEqual(self.picker()[1], ["Chicago"], "B")
        self.press("rb")
        self.assertEqual(self.picker()[1], ["Denver"], "C")
        self.press("rb", "rb", "rb")
        self.assertEqual(self.picker()[1], ["Mexico City"], "D, K, L")
        self.press("down", "lb")
        self.assertEqual(self.picker()[1], ["Mexico City"], "within N: to the start of M")
        self.press("lb")
        self.assertEqual(self.picker()[1], ["Lima"])
        self.press("back")
        self.assertEqual(self.picker(), ("Time zone", ["Americas"], ["Europe"]), "the regions, on the one left")
        self.press("back")
        self.assertEqual((c.screen, c.picker), ("settings", None))
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone"}, "nothing chosen")

    def test_a_before_the_list_came(self):
        c = self.to_tz()
        self.press("confirm", "confirm")
        self.assertIsNone(c.picker)
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone"})
        self.zones()
        self.assertEqual(self.picker()[0], "Time zone", "it opens when the list comes")

    def test_choosing_while_never_chosen_ends_the_looking(self):
        """London kept on purpose is a choice: couchmix-system is told,
        and never looks it up after."""
        self.to_tz()
        self.zones()
        self.press("confirm", "confirm", "confirm")
        self.assertEqual(self.picker()[1], ["London"])
        self.press("confirm")
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "Europe/London"})

    def test_the_zone_in_use_chosen_again_sends_nothing(self):
        self.to_tz(auto=False, how="chosen")
        self.zones()
        n = len(self.system.sent)
        self.press("confirm", "confirm", "confirm", "confirm")
        self.assertEqual(len(self.system.sent), n)

    def test_a_choice_that_didnt_take(self):
        c = self.to_tz(auto=False)
        self.zones()
        self.press("confirm", "confirm", "up", "confirm", "confirm")  # Asia, Tokyo
        self.assertEqual(self.system.last("time_zone"), {"cmd": "time_zone", "set": "Asia/Tokyo"})
        self.state(auto=False, busy="setting")
        self.assertEqual(c.toasts_said, [])
        self.state(auto=False, error="denied")
        self.assertEqual(c.toasts_said, [timezone.TZ_FAILED])
        self.assertIsNone(c.tz_picked)

    def test_refused(self):
        c = self.to_tz(auto=False)
        self.zones()
        self.press("confirm", "confirm", "up", "confirm", "confirm")
        c.on_system({"reply_to": "time_zone", "ok": False, "error": "unknown_zone"})
        self.assertEqual(c.toasts_said, [timezone.TZ_FAILED])

    def test_the_list_cleaned(self):
        bad = [["../../etc/passwd", "Europe", "x", "y"], ["Europe/Paris", "", "Paris", "France"], "Europe/Rome",
               ["Europe/Rome", "Europe", "Rome"], ["Europe/Oslo", "Europe", "Oslo", "Norway"],
               ["Europe/Oslo", "Europe", "Oslo again", "Norway"]]
        self.assertEqual(timezone.clean_zones(bad, lambda s, n: s[:n]), [("Europe/Oslo", "Europe", "Oslo", "Norway")])
        self.assertIsNone(timezone.clean_zones("nope", lambda s, n: s))
        self.assertEqual(timezone.clean_tz({"zone": "../x", "auto": "yes", "busy": "rm"}, lambda s, n: s)["zone"],
                         None)


class SetupsLastStep(NetBase):
    def to_step_4(self, **t):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        msg = system_state()
        msg.update(network=network(), setup={"wanted": True}, time_zone=tz(**t))
        c.on_system(msg)
        self.press("confirm")  # online: Wi-Fi skipped
        c.pform.kb.text, c.pform.kb.cursor = "", 0
        c.type_text("Sam")
        self.press("start")
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.assertEqual(c.screen, "setuptv")
        return c

    def test_the_zone_under_the_buttons(self):
        c = self.to_step_4(zone="America/Los_Angeles", auto=False, how="looked_up")
        self.assertEqual(c.setuptv_view()["zone"],
                         "Time zone: Los Angeles, United States. You can change it in Settings.")

    def test_still_looking(self):
        c = self.to_step_4(busy="looking")
        self.assertEqual(c.setuptv_view()["zone"],
                         "Time zone: London, United Kingdom for now. Looking up the one where the console is...")

    def test_online_and_failed(self):
        """Wi-Fi joined at step 2 and the first look failed (a refusal, a
        timeout): online, and tried again later."""
        c = self.to_step_4(error="lookup_failed")
        self.assertEqual(c.setuptv_view()["zone"], "Time zone: London, United Kingdom for now. The console couldn't "
                                                   "look up its own yet and tries again later. You can choose it in "
                                                   "Settings.")

    def test_offline(self):
        c = self.to_step_4()
        for net in (network(in_use=None, connectivity="none"),
                    network(in_use=None, ethernet={"connected": True}, connectivity="limited")):
            for error in (None, "lookup_failed"):
                msg = system_state()
                msg.update(network=net, setup={"wanted": True}, time_zone=tz(error=error))
                c.on_system(msg)
                self.assertEqual(c.setuptv_view()["zone"], "Time zone: London, United Kingdom, until the console is "
                                                           "online and looks up its own. You can choose it in "
                                                           "Settings.", (net["connectivity"], error))

    def test_given_up(self):
        c = self.to_step_4(error="lookup_failed", gave_up=True)
        self.assertEqual(c.setuptv_view()["zone"], "Time zone: London, United Kingdom. The console couldn't look up "
                                                   "its own: you can choose it in Settings.")


if __name__ == "__main__":
    unittest.main()
