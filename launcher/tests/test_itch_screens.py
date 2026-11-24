"""Controller-driven itch screens. Set COUCHMIX_SCREENS to retain the eight PNGs."""
import unittest
from unittest.mock import patch

try:
    from .test_library_screens import Base, qt
except ImportError:
    from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class ItchScreens(Base, unittest.TestCase):
    def check_rendered_qr(self, name, matrix):
        image = self.draw()
        left, top, right, bottom = self.box(self.item(name))
        count = matrix["size"]
        cell = int(min(right - left, bottom - top) / (count + 8))
        self.assertGreater(cell, 0)
        x = int((left + right - count * cell) / 2) + cell // 2
        y = int((top + bottom - count * cell) / 2) + cell // 2
        for row in range(-4, count + 4):
            for col in range(-4, count + 4):
                dark = image.pixelColor(x + col * cell, y + row * cell).lightness() < 128
                expected = 0 <= row < count and 0 <= col < count and matrix["modules"][row * count + col]
                self.assertEqual(dark, bool(expected), (name, row, col))

    def test_link_browse_game_and_purchase(self):
        from fake_library_supervisor import Fake

        game = {"itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
                "creator": "Morphcat Games", "page_url": "https://morphcatgames.itch.io/micromages",
                "price_text": "$9.99", "min_price": 999, "purchase_required": True,
                "can_download": False, "runtime_label": "NES", "playable": True}
        linked = False
        added = []
        original = Fake.handle

        def handle(server, msg):
            cmd = msg["cmd"]
            if cmd == "itch_status":
                return {"ok": True, "linked": linked}
            if cmd == "itch_auth_start":
                return {"ok": True, "auth": {"state": "pending", "method": "device",
                        "user_code": "TEST-1234", "verification_uri": "https://itch.io/user/oauth/device"}}
            if cmd == "itch_picks":
                return {"ok": True, "collections": [{"title": "Couchmix Picks", "games": [game]}]}
            if cmd == "itch_game_info":
                return {"ok": True, "linked": linked, "game": game}
            if cmd == "itch_check_ownership":
                return {"ok": True, "owned": True, "game_id": game["itch_id"]}
            if cmd == "itch_add":
                added.append(msg["game_id"])
                return {"ok": True}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            console = self.start()
            console.open_pmenu()
            self.tap("up")
            self.tap("a", 2)
            self.assertTrue(self.pump(lambda: console.itchauth_view().get("user_code") == "TEST-1234"))
            self.check_rendered_qr("itchAuthQr", console.itchauth_view()["qr"])
            self.both("itch-auth")
            linked = True
            self.fake.broadcast({"event": "itch_auth", "state": "authorized", "profile": console.current()["id"],
                                 "user": {"username": "couchplayer"}})
            self.assertTrue(self.pump(lambda: console.screen == "home" and console.pmenu_view().get("linked")))
            self.tap("b", 2)
            self.tap("left")
            self.tap("a")  # Library tab
            self.tap("y")
            self.assertTrue(self.pump(lambda: len(console.itch_view()["games"]) == 1))
            self.both("itch-browse")
            self.tap("a")
            self.assertTrue(self.pump(lambda: console.screen == "game" and not console.itch_preview_loading))
            self.both("itch-game")
            self.tap("a")
            self.assertEqual(console.itch_modal_view()["kind"], "purchase")
            self.check_rendered_qr("itchModalQr", console.itch_modal_view()["qr"])
            self.both("itch-purchase")
            self.assertTrue(self.pump(lambda: added == [game["itch_id"]], timeout=7))
