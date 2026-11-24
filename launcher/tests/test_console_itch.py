"""Unit tests for Milestone 022 launcher itch.io UI, QR encoder, and purchase polling."""

import os
import sys
import unittest

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher import qr  # noqa: E402
from couchmix_launcher.console import SECTIONS, Console  # noqa: E402


class FakeSock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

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

    def advance(self, dt):
        self.now += dt
        ready = [t for t in self.timers if t[0] <= self.now]
        self.timers = [t for t in self.timers if t[0] > self.now]
        for _, fn in ready:
            fn()


class QrEncoderTests(unittest.TestCase):
    def test_encodes_short_and_long_urls(self):
        for url in ("https://itch.io/user/oauth/device?code=ABCD-1234",
                    "https://morphcat.itch.io/micromages",
                    "https://itch.io/user/oauth/device?code=tQ8wLk2VnR5xZp9bYc3fHs&extra=123456"):
            res = qr.encode(url)
            n = res["size"]
            self.assertGreaterEqual(n, 21)
            self.assertEqual(len(res["modules"]), n * n)
            # Top-left 7x7 finder outer border is dark
            for i in range(7):
                self.assertEqual(res["modules"][i], 1)
                self.assertEqual(res["modules"][i * n], 1)
                self.assertEqual(res["modules"][6 * n + i], 1)
                self.assertEqual(res["modules"][i * n + 6], 1)
            # Center 3x3 of top-left finder is dark
            self.assertEqual(res["modules"][3 * n + 3], 1)

    def test_empty_input(self):
        self.assertEqual(qr.encode(""), {"size": 0, "modules": []})


class ConsoleItchUiTests(unittest.TestCase):
    def make_console(self):
        sup, inp, bt = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = Console(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": []})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        sup.sent.clear()
        return c, sup, clock

    def test_settings_accounts_qr_auth_flow(self):
        c, sup, _ = self.make_console()
        c.open_settings("accounts")
        self.assertEqual(c.section(), "accounts")
        sv = c.settings_view()
        self.assertEqual(sv["sections"][[s for s, _ in SECTIONS].index("accounts")]["label"], "Accounts")

        # Enter Accounts pane -> A on "Link itch.io account"
        c.press("confirm", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "itchauth")
        self.assertEqual(sup.last("itch_auth_start")["method"], "device")

        # Pending QR arrives
        c.on_sup({
            "reply_to": "itch_auth_start", "ok": True,
            "auth": {
                "state": "pending", "method": "device", "user_code": "KX7T-4MPB",
                "verification_uri": "https://itch.io/user/oauth/device",
                "verification_uri_complete": "https://itch.io/user/oauth/device?code=KX7T-4MPB",
            },
        })
        av = c.itchauth_view()
        self.assertEqual(av["user_code"], "KX7T-4MPB")
        self.assertGreaterEqual(av["qr"]["size"], 21)

        # Authorized event returns to settings & shows @username
        c.on_sup({"event": "itch_auth", "state": "authorized", "profile": "default",
                  "user": {"id": 42, "username": "couchplayer", "display_name": "Couch Player"}})
        self.assertEqual(c.screen, "settings")
        self.assertEqual(c.settings_view()["sections"][[s for s, _ in SECTIONS].index("accounts")]["detail"],
                         "@couchplayer")

    def test_browse_picks_and_paid_purchase_poll_auto_download(self):
        c, sup, clock = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        # Open All Games -> Y opens Browse itch.io
        c.open_all()
        c.press("y", "pad")
        self.assertEqual(c.screen, "itch")
        self.assertIsNotNone(sup.last("itch_picks"))

        # Populate picks with 1 free GBA game + 1 paid NES game (Micro Mages)
        c.on_sup({
            "reply_to": "itch_picks", "ok": True,
            "collections": [{
                "id": 8552871, "title": "Couchmix Test Picks",
                "games": [
                    {"itch_id": 101, "id": "aaaa1111bbbb2222", "title": "Pocket Quest",
                     "creator": "Indie Dev", "page_url": "https://indiedev.itch.io/pocket-quest",
                     "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True},
                    {"itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
                     "creator": "Morphcat", "page_url": "https://morphcat.itch.io/micromages",
                     "price_text": "$9.99", "min_price": 999, "purchase_required": True, "can_download": False},
                ],
            }],
        })
        iv = c.itch_view()
        self.assertEqual(len(iv["games"]), 2)
        self.assertEqual(iv["games"][1]["badge"], "$9.99")

        # Move right to Micro Mages and press A -> opens GamePage & lazily queries itch_game_info
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        self.assertEqual(sup.last("itch_game_info")["game_id"], 415749)

        c.on_sup({
            "reply_to": "itch_game_info", "ok": True, "linked": True,
            "game": {
                "itch_id": 415749, "id": "cccc3333dddd4444", "title": "Micro Mages",
                "creator": "Morphcat", "page_url": "https://morphcat.itch.io/micromages",
                "price_text": "$9.99", "min_price": 999, "purchase_required": True, "can_download": False,
                "playable": True, "runtime": "couchmix-libretro", "adapter": "libretro-nes",
                "runtime_label": "NES", "upload_id": 2001, "upload_size": 40960,
            },
        })
        pv = c.page_view()
        self.assertIn("Get on itch.io ($9.99)", pv["actions"])
        self.assertIn("View on itch.io", pv["actions"])
        self.assertIn({"label": "Source", "value": "itch.io"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "NES"}, pv["facts"])

        # Press A on "Get on itch.io ($9.99)" -> opens QR purchase modal
        c.press("confirm", "pad")
        mv = c.itch_modal_view()
        self.assertEqual(mv["kind"], "purchase")
        self.assertGreaterEqual(mv["qr"]["size"], 21)

        # Advance 5s -> automatic ownership poll fires
        sup.sent.clear()
        clock.advance(5.1)
        self.assertEqual(sup.last("itch_check_ownership")["game_id"], 415749)

        # Ownership flips to True -> modal closes & itch_add starts automatically!
        c.on_sup({"reply_to": "itch_check_ownership", "ok": True, "game_id": 415749, "owned": True})
        self.assertEqual(c.itch_modal_view(), {})
        self.assertEqual(sup.last("itch_add")["game_id"], 415749)

    def test_tab_switching_unlinked_library_prompts_link(self):
        c, sup, _ = self.make_console()
        c.open_itch_browse(back_to="all")
        c.press("rb", "pad")
        self.assertEqual(c.itch_view()["tab"], "library")
        self.assertFalse(c.itch_view()["linked"])
        # Confirm on unlinked library launches QR auth
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "itchauth")

    def test_html5_gamepad_warning_dialog_confirm_and_cancel(self):
        c, sup, _ = self.make_console()
        c.on_sup({"reply_to": "itch_status", "ok": True, "linked": True,
                  "user": {"id": 42, "username": "couchplayer"}})
        c.open_itch_game({
            "itch_id": 104, "id": "eeee5555ffff6666", "title": "Web Jam",
            "creator": "Web Dev", "page_url": "https://webdev.itch.io/web-jam",
            "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
        })
        c.on_sup({
            "reply_to": "itch_game_info", "ok": True, "linked": True,
            "game": {
                "itch_id": 104, "id": "eeee5555ffff6666", "title": "Web Jam",
                "creator": "Web Dev", "page_url": "https://webdev.itch.io/web-jam",
                "price_text": "Free", "min_price": 0, "purchase_required": False, "can_download": True,
                "playable": True, "runtime": "couchmix-web", "adapter": "web-html5",
                "runtime_label": "HTML5", "upload_id": 1004, "needs_gamepad_warning": True,
            },
        })
        sup.sent.clear()
        # Pressing A on Download opens the gamepad warning confirm dialog
        c.press("confirm", "pad")
        dv = c.dialog_view()
        self.assertEqual(dv["yes"], "Download anyway")
        self.assertIn("keyboard or mouse", dv["body"])
        self.assertIsNone(sup.last("itch_add"))

        # Canceling dismisses without sending itch_add
        c.press("back", "pad")
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(sup.last("itch_add"))

        # Opening again and confirming sends itch_add with allow_web=True
        c.press("confirm", "pad")
        c.press("confirm", "pad")
        add = sup.last("itch_add")
        self.assertIsNotNone(add)
        self.assertEqual(add["game_id"], 104)
        self.assertTrue(add["allow_web"])

    def test_profile_switch_clears_itch_library_and_refreshes_status(self):
        c, sup, _ = self.make_console()
        c.itch_lib_games = [{"itch_id": 101, "title": "Pocket Quest"}]
        sup.sent.clear()
        c.on_sup({
            "event": "profiles", "active": "p2",
            "profiles": [
                {"id": "default", "name": "Chris", "avatar": 0},
                {"id": "p2", "name": "Alex", "avatar": 1},
            ],
        })
        self.assertEqual(c.itch_lib_games, [])
        self.assertIsNotNone(sup.last("itch_status"))

    def test_installed_itch_game_update_and_view_page_modal(self):
        c, sup, _ = self.make_console()
        gid = "1111222233334444"
        rec = {
            "id": gid, "name": "Pocket Quest", "state": "installed", "size": 4096,
            "runtime": "couchmix-libretro", "adapter": "libretro-gba",
            "source": {"kind": "itch", "game_id": 101, "page_url": "https://indiedev.itch.io/pocket-quest"},
            "update_available": {"upload_id": 1001, "build_id": 11},
        }
        c.on_sup({"reply_to": "library", "ok": True, "games": [rec]})
        c.open_game(gid)
        c.on_sup({"reply_to": "game", "ok": True, "game": {**rec, "save": {"state": "none"}}})
        pv = c.page_view()
        self.assertIn("Update game", pv["actions"])
        self.assertIn("View on itch.io", pv["actions"])
        self.assertIn({"label": "Source", "value": "itch.io"}, pv["facts"])

        # Trigger Update game
        sup.sent.clear()
        c.game_action("update_game")
        self.assertEqual(sup.last("update_game")["id"], gid)

        # Trigger View on itch.io QR modal
        c.game_action("itch_page")
        mv = c.itch_modal_view()
        self.assertEqual(mv["kind"], "page")
        self.assertEqual(mv["url"], "https://indiedev.itch.io/pocket-quest")
        self.assertGreaterEqual(mv["qr"]["size"], 21)


if __name__ == "__main__":
    unittest.main()
