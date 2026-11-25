
import json
import os
import sys
import unittest

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher.navigation import LauncherMenus  # noqa: E402


class FakeSock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def cmds(self):
        return [m.get("cmd") for m in self.sent]

    def last(self, cmd=None):
        items = [m for m in self.sent if cmd is None or m.get("cmd") == cmd]
        return items[-1] if items else None


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.timers = []

    def __call__(self):
        return self.now

    def timer(self, delay, fn):
        self.timers.append((self.now + delay, fn))


class LanDropTests(unittest.TestCase):
    def make_console(self, games=None):
        sup, inp, bt = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = LauncherMenus(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": list(games or [])})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        sup.sent.clear()
        return c, sup, clock

    def test_lan_drop_qr_events_and_cleanup(self):
        c, sup, _ = self.make_console()
        c.open_lan_drop(back_to="all")
        self.assertEqual(c.screen, "landrop")
        self.assertTrue(c.landrop_view()["starting"])
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start"})

        # Server starts and returns URL
        url = "http://192.168.1.42:49152/drop/abc123tokenXYZ"
        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": url, "token_hint": "abc1", "port": 49152,
        })
        lv = c.landrop_view()
        self.assertTrue(lv["active"])
        self.assertEqual(lv["url"], url)
        self.assertGreaterEqual(lv["qr"]["size"], 21)
        self.assertEqual(lv["drops"], [])
        json.dumps(lv)

        sup.sent.clear()
        c.on_sup({
            "event": "lan_drop", "active": True, "url": url,
            "drops": [
                {"id": "ld2", "filename": "demo.cmx", "title": "Godot Demo",
                 "runtime": "couchmix-godot", "adapter": "godot-4", "status": "installed"},
            ],
        })
        lv = c.landrop_view()
        self.assertEqual(len(lv["drops"]), 1)
        self.assertEqual(lv["drops"][0]["tone"], "ok")
        self.assertIn("library", sup.cmds())

        # Leaving via Home stops LAN Drop server
        sup.sent.clear()
        c.press("home", "pad")
        self.assertEqual(c.screen, "home")
        self.assertEqual(sup.last("lan_drop_stop"), {"cmd": "lan_drop_stop"})
        self.assertEqual(c.landrop_view(), {})

    def test_lan_drop_idle_timeout_restart(self):
        c, sup, _ = self.make_console()
        c.open_lan_drop(back_to="all")
        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": "http://192.168.1.42:49210/drop/tokidle", "port": 49210,
        })
        self.assertTrue(c.landrop_view()["active"])

        # Server stops after 15-minute idle timeout (active=False, no error)
        c.on_sup({
            "event": "lan_drop", "active": False, "url": "",
            "drops": [],
        })
        lv = c.landrop_view()
        self.assertFalse(lv["active"])
        self.assertFalse(lv["starting"])
        self.assertEqual(lv["error"], "")

        # Pressing A restarts the LAN Drop receiver
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start"})
        self.assertTrue(c.landrop_view()["starting"])
