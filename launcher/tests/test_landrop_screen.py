import unittest
from unittest.mock import patch

try:
    from .test_library_screens import Base, qt
except ImportError:
    from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class LanDropScreen(Base, unittest.TestCase):
    def test_lan_drop_overflow_caps_idle_restart(self):
        from fake_library_supervisor import Fake

        starts = []
        original = Fake.handle

        def handle(server, msg):
            cmd = msg["cmd"]
            if cmd == "lan_drop_start":
                starts.append(dict(msg))
                return {
                    "ok": True, "active": True,
                    "url": "http://192.168.1.42:49222/drop/testtoken1234",
                    "drops": [],
                }
            if cmd == "lan_drop_stop":
                return {"ok": True}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            la = self.start()

            # 1. General mode with 12 drops -> capped cleanly, fits on screen
            la.open_lan_drop(back_to="all")
            self.assertTrue(self.pump(lambda: la.landrop_view().get("active")))
            twelve_drops = [
                {"id": f"d{i}", "filename": f"game_{i}.cmx", "title": f"Game {i}",
                 "status": "installed"}
                for i in range(12)
            ]
            self.fake.broadcast({
                "event": "lan_drop", "active": True,
                "url": "http://192.168.1.42:49222/drop/testtoken1234",
                "drops": twelve_drops,
            })
            self.assertTrue(self.pump(lambda: len(la.landrop_view().get("drops") or []) == 12))
            self.on_screen("lanDropQr")
            self.on_screen("lanDropDetails")
            more = self.item("lanDropMoreDrops")
            self.assertTrue(more.isVisible())
            self.assertEqual(more.property("text"), "+8 more")

            # 2. Idle timeout -> inactive state + A restarts receiver
            self.fake.broadcast({"event": "lan_drop", "active": False, "url": "", "drops": []})
            self.assertTrue(self.pump(lambda: not la.landrop_view().get("active")))
            prev_starts = len(starts)
            self.tap("a")
            self.assertTrue(self.pump(lambda: len(starts) == prev_starts + 1 and la.landrop_view().get("active")))
