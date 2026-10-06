#!/usr/bin/env python3
"""Unit tests for milestone 018 in the launcher's logic (netsetup.py, mixed
into console.py): Settings > Network, the password keyboard, joining and
forgetting, and the first-time setup. couchmix-system's network state is
built as its network.py sends it. Standard library only:

  python3 -m unittest tests.test_console_network      (from launcher/)
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher.console import Console  # noqa: E402
from couchmix_launcher.netsetup import join_words, signal_bars  # noqa: E402
from test_console import Base, Sock  # noqa: E402
from test_console_profiles import ONE, TWO, profiles_msg  # noqa: E402
from test_console_settings import system_state  # noqa: E402

HOME, UP, CAFE, GARAGE, NEIGH = "Couchmix Home", "Upstairs", "Cafe Guest", "Garage", "Neighbours 5G"


def nets(in_use=HOME, saved=(HOME,)):
    rows = [(HOME, 78, "psk"), (UP, 61, "psk"), (NEIGH, 44, "psk"), (CAFE, 30, "open"), (GARAGE, 15, "unsupported")]
    return [{"ssid": s, "signal": sig, "security": "" if k == "open" else "WPA2", "secure": k != "open", "kind": k,
             "in_use": s == in_use, "saved": s in saved} for s, sig, k in rows]


def network(in_use=HOME, connectivity="full", saved=(HOME,), ethernet=None, job=None, scanned=True, **kw):
    return {"available": True, "error": None, "ethernet": ethernet,
            "wifi": {"device": "wlan0", "state": "connected" if in_use else "disconnected",
                     "connected": bool(in_use), "enabled": True, "ssid": in_use, "uuid": "u-" + (in_use or ""),
                     "signal": 78 if in_use else None, "security": "WPA2" if in_use else None},
            "connectivity": connectivity if in_use or ethernet else "none",
            "networks": nets(in_use, saved), "saved": list(saved), "scanning": False, "scanned": scanned,
            "job": job, **kw}


class NetBase(Base):
    def setUp(self):
        super().setUp()
        self.system = Sock()
        self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock, system=self.system)

    def sys(self, net=None, setup=False):
        msg = system_state()
        msg["network"] = network() if net is None else net
        msg["setup"] = {"wanted": setup}
        self.c.on_system(msg)

    def to_network(self, net=None):
        c = self.connect()
        self.sys(net)
        self.press("up", "right", "confirm")
        for _ in range(3):
            self.press("down")
        self.assertEqual((c.screen, c.section()), ("settings", "network"))
        return c

    def groups(self):
        return {g["label"]: g for g in self.c.settings_view()["groups"]}

    def on_row(self, label):
        for _ in range(8):
            self.press("up")
        for _ in range(12):
            if next((r["label"] for g in self.c.settings_view()["groups"] for r in g["rows"] if r["focused"]),
                    None) == label:
                return
            self.press("down")
        self.fail(f"no row {label}")

    def job(self, n, state="done", **kw):
        j = {"n": n, "kind": "join", "ssid": kw.pop("ssid", UP), "state": state, "result": None, "error": None,
             "back_to": None}
        j.update(kw)
        return j

    def secret_free(self, *secrets):
        text = json.dumps(self.logged)
        for x in secrets:
            self.assertNotIn(x, text)


class Words(unittest.TestCase):
    def test_bars(self):
        self.assertEqual([signal_bars(s) for s in (None, 0, 10, 25, 49, 50, 74, 75, 100)], [0, 0, 1, 2, 2, 3, 3, 4, 4])

    def test_the_sentences(self):
        def w(**j):
            return join_words({"ssid": "Upstairs", "back_to": "Home", "state": "done", **j})[:2]
        self.assertEqual(w(state="connecting"), ("Joining Upstairs", "Connecting..."))
        self.assertEqual(w(state="checking"), ("Joining Upstairs", "Checking the internet..."))
        self.assertEqual(w(state="falling_back"), ("Joining Upstairs", "Going back to Home..."))
        self.assertEqual(w(result="joined"), ("Connected to Upstairs", ""))
        self.assertEqual(w(result="joined", error="no_internet"), ("Connected to Upstairs", "It has no internet, though."))
        self.assertEqual(w(result="fell_back", error="wrong_password"),
                         ("Couldn't join Upstairs", "That password didn't work. Back on Home."))
        self.assertEqual(w(result="fell_back", error="out_of_range"),
                         ("Couldn't join Upstairs", "Upstairs is out of range. Back on Home."))
        self.assertEqual(w(result="fell_back", error="no_internet"),
                         ("Couldn't join Upstairs", "Upstairs has no internet. Back on Home."))
        self.assertEqual(w(result="failed", error="wrong_password"), ("Couldn't join Upstairs", "That password didn't work."))
        self.assertEqual(w(result="fallback_failed", error="out_of_range"),
                         ("Couldn't join Upstairs", "Upstairs is out of range. Home didn't come back either."))


class NetworkSection(NetBase):
    def test_the_network_in_use_then_whats_nearby(self):
        c = self.to_network()
        g = self.groups()
        self.assertEqual(list(g), ["Wi-Fi", "Nearby networks"])
        cur = g["Wi-Fi"]["rows"][0]
        self.assertEqual((cur["kind"], cur["label"], cur["detail"], cur["signal"], cur["lock"]),
                         ("net", HOME, "Connected", 4, True))
        near = g["Nearby networks"]["rows"]
        self.assertEqual([(r["label"], r["detail"], r["signal"], r["lock"]) for r in near],
                         [(UP, "", 3, True), (NEIGH, "", 2, True), (CAFE, "", 2, False), (GARAGE, "", 1, True)])
        self.assertEqual(self.system.last("wifi_scan"), {"cmd": "wifi_scan"}, "a scan as it comes into view")
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Select")])

    def test_ethernet_above_wifi_and_whats_wrong(self):
        self.to_network(network(ethernet={"connected": True}, connectivity="limited"))
        g = self.groups()
        self.assertEqual(list(g), ["Ethernet", "Wi-Fi", "Nearby networks"])
        self.assertEqual((g["Ethernet"]["rows"][0]["label"], g["Ethernet"]["rows"][0]["detail"]), ("Ethernet", "Connected"))
        self.assertEqual(g["Wi-Fi"]["rows"][0]["detail"], "No internet")
        self.assertEqual(g["Nearby networks"]["more"], "1–3 of 4", "three in view under Ethernet")

    def test_nothing_yet_and_no_network_manager(self):
        self.to_network(network(in_use=None, scanned=False, networks=[]))
        g = self.groups()
        self.assertEqual(g["Wi-Fi"]["rows"][0]["label"], "Not connected")
        self.assertEqual(g["Nearby networks"]["note"], "Looking for networks...")
        self.sys({"available": False, "error": "nmcli isn't installed"})
        self.assertIn("NetworkManager isn't answering", self.c.settings_view()["groups"][0]["note"])

    def test_scans_while_its_up(self):
        c = self.to_network()
        n = self.system.cmds().count("wifi_scan")
        self.advance(20.1)
        self.assertEqual(self.system.cmds().count("wifi_scan"), n + 1)
        self.press("up")  # Controllers
        self.advance(20.1)
        self.advance(20.1)
        self.assertEqual(self.system.cmds().count("wifi_scan"), n + 1, "not once it's left")
        self.assertEqual(c.section(), "controllers")

    def test_joining_a_secured_network_with_its_password(self):
        c = self.to_network()
        self.press("confirm")  # in among the rows: the network in use
        self.press("down")  # Upstairs
        self.assertEqual(c.hints(), [("B", "Back"), ("A", "Join")])
        self.press("confirm")
        self.assertEqual(c.screen, "wifipass")
        v = c.wifipass_view()
        self.assertEqual((v["title"], v["hidden"], v["show"], v["text"]), (UP, True, "Show", ""))
        for a in osk.plan_password("up the stairs")[:-1]:
            self.press(a)
        v = c.wifipass_view()
        self.assertEqual(v["text"], "•" * len("up the stairs"), "hidden")
        c.wifi["kb"].hidden = False
        self.assertEqual(c.wifipass_view()["text"], "up the stairs")
        self.press("start")
        self.assertEqual(c.screen, "wifijoin")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": UP, "password": "up the stairs"})
        self.secret_free("up the stairs")
        self.assertEqual(c.wifijoin_view()["title"], "Joining Upstairs")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 4})
        self.sys(network(job=self.job(4, state="checking")))
        self.assertEqual((c.wifijoin_view()["line"], c.hints()), ("Checking the internet...", [("B", "Back")]))
        self.sys(network(in_use=UP, saved=(HOME, UP), job=self.job(4, result="joined")))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["tone"], v["button"]), ("Connected to Upstairs", "", "ok", "Done"))
        self.press("confirm")
        self.assertEqual((c.screen, c.section(), c.wifi), ("settings", "network", None))

    def test_a_wrong_password_goes_back_and_try_again_keeps_it(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("not it at all")
        self.assertEqual(c.wifi["kb"].text, "not it at all")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 5})
        self.sys(network(job=self.job(5, state="falling_back", back_to=HOME)))
        self.assertEqual(c.wifijoin_view()["line"], "Going back to Couchmix Home...")
        self.sys(network(job=self.job(5, result="fell_back", error="wrong_password", back_to=HOME)))
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["line"], v["button"]),
                         ("Couldn't join Upstairs", "That password didn't work. Back on Couchmix Home.", "Try again"))
        self.assertEqual(c.hints(), [("B", "Done"), ("A", "Try again")])
        self.press("confirm")
        self.assertEqual((c.screen, c.wifi["kb"].text), ("wifipass", "not it at all"), "what was typed, kept")
        self.press("back")
        self.assertEqual((c.screen, c.wifi), ("settings", None))
        self.secret_free("not it at all")

    def test_too_short(self):
        c = self.to_network()
        self.press("confirm", "down", "confirm")
        c.type_text("short")
        self.press("start")
        self.assertEqual((c.screen, c.wifipass_view()["note"]), ("wifipass", "A Wi-Fi password has at least 8 characters."))
        self.assertIsNone(self.system.last("wifi_join"))

    def test_an_open_network_joins_straight_away_and_a_saved_one_offers_join_and_forget(self):
        c = self.to_network(network(saved=(HOME, NEIGH)))
        self.press("confirm", "down", "down")  # Neighbours 5G, saved
        self.press("confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), (NEIGH, ["Join", "Enter password", "Forget"]))
        self.press("confirm")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": NEIGH})
        self.assertEqual(c.screen, "wifijoin")
        self.press("back")  # leaves; the join goes on
        self.assertEqual(c.screen, "settings")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 6})
        self.sys(network(in_use=NEIGH, saved=(HOME, NEIGH), job=self.job(6, ssid=NEIGH, result="joined")))
        self.assertIn("Connected to Neighbours 5G.", c.toasts_said)
        self.on_row(CAFE)
        self.press("confirm")  # Cafe Guest, open
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": CAFE})

    def test_one_it_cant_join(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "down", "confirm")
        self.assertEqual(c.screen, "settings")
        self.assertIn("The console can't join Garage: its security isn't one it supports.", c.toasts_said)

    def test_forgetting_the_network_in_use_asks_twice(self):
        c = self.to_network(network(saved=(HOME, UP)))
        self.press("confirm", "confirm")
        v = c.picker_view()
        self.assertEqual((v["title"], [r["label"] for r in v["rows"]]), (HOME, ["Enter password", "Forget"]))
        self.press("down", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["focus"]), ("Forget Couchmix Home?", "no"), "on Cancel")
        self.press("left", "confirm")
        d = c.dialog_view()
        self.assertEqual((d["title"], d["focus"]), ("Forget the network in use?", "no"), "and again")
        self.assertIn("goes offline", d["body"])
        self.press("confirm")  # Cancel
        self.assertIsNone(self.system.last("wifi_forget"))
        self.press("confirm", "down", "confirm", "left", "confirm", "left", "confirm")
        self.assertEqual(self.system.last("wifi_forget"), {"cmd": "wifi_forget", "ssid": HOME})
        c.on_system({"reply_to": "wifi_forget", "ok": True, "n": 7})
        self.sys(network(in_use=None, saved=(UP,), job={"n": 7, "kind": "forget", "ssid": HOME, "state": "done",
                                                        "result": "forgotten", "error": None, "back_to": None}))
        self.assertIn("Forgot Couchmix Home.", c.toasts_said)

    def test_forgetting_another_asks_once(self):
        c = self.to_network(network(saved=(HOME, UP)))
        self.press("confirm", "down", "confirm")  # Upstairs, saved: Join, Enter password, Forget
        self.press("down", "down", "confirm")
        self.assertEqual(c.dialog_view()["title"], "Forget Upstairs?")
        self.press("left", "confirm")
        self.assertEqual(self.system.last("wifi_forget"), {"cmd": "wifi_forget", "ssid": UP})

    def test_the_network_in_use_with_its_password_typed_again(self):
        """Enter password on the network in use: joined as a new one would
        be, so a wrong one goes back to the connection that works."""
        c = self.to_network()
        self.press("confirm", "confirm", "confirm")  # the network in use: Enter password
        self.assertEqual((c.screen, c.wifipass_view()["title"]), ("wifipass", HOME))
        c.type_text("living room")
        self.press("start")
        self.assertEqual(self.system.last("wifi_join"), {"cmd": "wifi_join", "ssid": HOME, "password": "living room"})

    def test_busy(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest
        c.on_system({"reply_to": "wifi_join", "ok": False, "error": "busy"})
        v = c.wifijoin_view()
        self.assertEqual((v["title"], v["done"]), ("Couldn't join Cafe Guest", True))


class Setup(NetBase):
    """The first-time setup: the pairing screen, Wi-Fi, who's playing, the
    TV check, each with Step N of 4, ending on home."""

    def start(self, net=None, profiles=ONE, state="idle"):
        c = self.connect(state=state)
        c.on_sup(profiles_msg(profiles))
        self.sys(net if net is not None else network(in_use=None), setup=True)
        return c

    def test_from_nothing_to_home(self):
        c = self.start()
        self.assertEqual((c.screen, c.header_view()["step"]), ("pairing", "Step 1 of 4"))
        v = c.pairing_view()
        self.assertEqual((v["done"], v["step"]), ("Next", "Step 1 of 4"))
        self.assertEqual(c.hints(), [("A", "Next")])
        self.press("back")
        c.press("home", "keyboard")
        self.assertEqual(c.screen, "pairing", "B and Home do nothing here")
        self.press("confirm")
        # Offline: the Wi-Fi step.
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 4"))
        self.assertEqual(self.system.last("wifi_scan"), {"cmd": "wifi_scan"})
        v = c.setupwifi_view()
        self.assertEqual([r["label"] for r in v["rows"]], [HOME, UP, NEIGH, CAFE, GARAGE])
        self.assertEqual(v["more"], "1–5 of 6")
        self.press("down", "confirm")  # Upstairs
        self.assertEqual((c.screen, c.wifipass_view()["step"]), ("wifipass", "Step 2 of 4"))
        c.type_text("up the stairs")
        self.press("start")
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 1})
        self.sys(network(in_use=UP, saved=(UP,), job=self.job(1, result="joined")), setup=True)
        self.assertEqual(c.wifijoin_view()["button"], "Next")
        self.press("confirm")
        # Who's playing: the first profile, renamed.
        self.assertEqual(c.screen, "profile")
        v = c.pform_view()
        self.assertEqual((v["title"], v["text"], v["deletable"]), ("Who's playing?", "Player 1", False))
        self.assertEqual(c.hints_for()[-2], ("Start", "Next"))
        c.pform.kb.text, c.pform.kb.cursor = "", 0
        c.type_text("Sam")
        self.press("start")
        self.assertEqual(self.sup.last("edit_profile"), {"cmd": "edit_profile", "id": "default", "name": "Sam",
                                                         "color": 0})
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        # The TV check.
        self.assertEqual(c.screen, "setuptv")
        v = c.setuptv_view()
        self.assertEqual((v["title"], v["line"], v["buttons"], v["focus"], v["step"]),
                         ("Does this look right?", "The TV is showing 1920 × 1080 at 60 Hz, picked automatically.",
                          ["Keep", "Choose another"], 0, "Step 4 of 4"))
        self.press("right", "confirm")
        self.assertEqual(c.picker_view()["title"], "TV mode", "the mode picker, over it")
        self.press("back")
        self.press("left", "confirm")
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.assertEqual(self.system.last("setup"), {"cmd": "setup", "done": True})
        self.assertNotIn("step", c.header_view())
        self.assertEqual([r["step"] for r in self.kinds("setup_step")], [2, 3, 4])

    def test_online_already_skips_wifi_and_back_skips_it_too(self):
        c = self.start(network())
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("profile", "Step 3 of 4"))
        self.press("back")
        self.assertEqual((c.screen, c.step_text()), ("pairing", "Step 1 of 4"))

    def test_set_up_wifi_later(self):
        c = self.start()
        self.press("confirm")
        for _ in range(6):
            self.press("down")
        self.assertTrue(c.setupwifi_view()["rows"][-1]["later"])
        self.press("confirm")
        self.assertEqual(c.screen, "profile")
        self.press("back")
        self.assertEqual(c.screen, "pairing", "Wi-Fi was skipped: back to the first step")

    def test_a_failed_join_goes_back_to_the_list(self):
        c = self.start()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest: open
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 2})
        self.sys(network(in_use=None, job=self.job(2, ssid=CAFE, result="failed", error="portal")), setup=True)
        self.press("confirm")
        self.assertEqual((c.screen, c.step_text()), ("setupwifi", "Step 2 of 4"))

    def test_online_meanwhile_moves_on(self):
        c = self.start()
        self.press("confirm")
        self.assertEqual(c.screen, "setupwifi")
        self.sys(network(ethernet={"connected": True}, in_use=None), setup=True)
        self.assertEqual(c.screen, "profile")

    def test_not_for_the_users_console(self):
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        self.sys(network(), setup=False)
        self.assertEqual((c.screen, c.setup), ("home", None))

    def test_not_over_a_game(self):
        c = self.start(state="paused")
        self.assertIsNone(c.setup)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.screen, c.setup["step"]), ("pairing", 1))

    def test_no_pad_the_pairing_screen_up_already(self):
        """A new console has no pad: the pairing screen is up by itself
        before the setup starts, and becomes its first step (A is Next, not
        Done back to home)."""
        c = self.connect()
        c.on_sup(profiles_msg(ONE))
        c.on_bt_up()
        c.on_input({"event": "pads", "pads": []})
        self.advance(3.1)
        self.assertEqual((c.screen, c.pair_why), ("pairing", "no_controller"))
        self.sys(network(in_use=None), setup=True)
        self.assertEqual((c.screen, c.pairing_view()["done"]), ("pairing", "Next"))
        c.press("confirm", "keyboard")
        self.assertEqual(c.screen, "setupwifi")

    def test_a_state_from_before_the_marker_went_doesnt_start_it_again(self):
        c = self.start(network())
        self.press("confirm")  # online: on to Who's playing
        self.press("start")
        c.on_sup({"reply_to": "edit_profile", "ok": True})
        self.press("confirm")  # Keep
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.sys(network(), setup=True)  # sent before couchmix-system took the marker away
        self.assertEqual((c.screen, c.setup), ("home", None))
        self.sys(network(), setup=False)
        self.sys(network(), setup=True)  # the hidden command, again
        self.assertEqual(c.screen, "pairing")

    def test_a_join_over_before_its_reply_still_says_so(self):
        c = self.to_network()
        self.press("confirm", "down", "down", "down", "confirm")  # Cafe Guest, open
        self.press("back")  # leaves the join screen
        self.sys(network(in_use=CAFE, job=self.job(9, ssid=CAFE, result="joined")))
        c.on_system({"reply_to": "wifi_join", "ok": True, "n": 9})
        self.assertIn("Connected to Cafe Guest.", c.toasts_said)

    def test_no_whos_playing_over_it(self):
        c = self.start(profiles=TWO)
        self.assertEqual(c.screen, "pairing")
        c.open_whos("wake")
        self.assertIsNone(c.whos)


if __name__ == "__main__":
    unittest.main()
