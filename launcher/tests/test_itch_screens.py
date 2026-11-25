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

    def test_version_picker_scrolls_and_warns_only_for_browser(self):
        from fake_library_supervisor import Fake
        options = [{"upload_id": 2, "member": f"edition-{i}.nes", "filename": f"edition-{i}.nes",
                    "adapter": "libretro-nes", "label": "NES"} for i in range(6)]
        options.append({"upload_id": 3, "filename": "browser.zip", "label": "Browser",
                        "adapter": "web-html5", "needs_gamepad_warning": True})
        game = {"id": "aaaa1111bbbb2222", "itch_id": 105, "title": "Adventure", "playable": True,
                "can_download": True, "versions": options}
        requests = []
        original = Fake.handle
        def handle(server, msg):
            if msg["cmd"] == "itch_game_info":
                return {"ok": True, "game": game}
            if msg["cmd"] == "itch_add":
                requests.append(msg)
                return {"ok": True}
            return original(server, msg)
        with patch.object(Fake, "handle", handle):
            console = self.start()
            console.itch_acct["linked"] = True
            console.open_itch_game(game)
            self.assertTrue(self.pump(lambda: not console.itch_preview_loading))
            self.tap("a")
            self.assertEqual(console.itch_modal_view()["kind"], "versions")
            self.draw()
            self.assert_item_absent("itchModalHints")
            self.assert_item_absent("hints")
            self.tap("down", 6)
            self.draw()
            current = self.item("itchVersionList").property("currentItem")
            model_data = current.property("modelData")
            if hasattr(model_data, "toVariant"):
                model_data = model_data.toVariant()
            self.assertEqual(model_data["adapter"], "web-html5")
            self.assertGreater(self.item("itchVersionList").property("contentY"), 0)
            self.tap("a")
            self.assertIn("keyboard", console.dialog_view()["body"])
            self.tap("b")
            self.assertEqual(console.itch_modal_view()["index"], 6)
            self.tap("b")
            self.draw()
            self.assert_item_absent("itchModalHints")
            self.assert_item_absent("hints")
            self.assertFalse(requests)
            self.tap("a")
            self.tap("down")
            self.tap("a")
            self.assertTrue(self.pump(lambda: bool(requests)))
            self.assertEqual(requests[0]["version"], {"member": "edition-1.nes", "upload_id": 2,
                                                       "adapter": "libretro-nes"})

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
            self.assertTrue(self.pump(lambda: console.screen == "home" and console.pmenu_view().get("linkedAccounts", [{}])[0].get("linked")))
            self.tap("home")
            console.open_all()
            console.all_key = ("add",)
            self.tap("a")
            self.tap("down")
            self.tap("a")
            self.assertEqual(console.screen, "itch")
            self.assertTrue(self.pump(lambda: len(console.itch_view()["games"]) == 1))
            self.both("itch-browse")
            self.tap("a")
            self.assertTrue(self.pump(lambda: console.screen == "game" and not console.itch_preview_loading))
            self.both("itch-game")
            self.tap("a")
            self.assertEqual(console.itch_modal_view()["kind"], "purchase")
            self.check_rendered_qr("itchModalQr", console.itch_modal_view()["qr"])
            self.assert_item_absent("itchModalHints")
            self.assert_item_absent("hints")
            self.both("itch-purchase")
            self.assertTrue(self.pump(lambda: added == [game["itch_id"]], timeout=7))
