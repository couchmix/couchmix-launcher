"""Real PySide6 QML loading & render tests for Waves 1–4 screens:
CatalogBrowse, LanDrop (general, BYOD overflow, idle restart, RA auth mode),
GogBrowse (QR auth, OSK code fallback, library grid), and
AchievementToast (loads with zero QML warnings, defers while game runs, renders on Home).
"""

import unittest
from unittest.mock import patch

try:
    from .test_library_screens import Base, qt
except ImportError:
    from test_library_screens import Base, qt


@unittest.skipIf(qt is None, "requires PySide6")
class Wave14QmlScreens(Base, unittest.TestCase):
    def find_all(self, name):
        out = []
        def walk(it):
            if it is None:
                return
            if it.objectName() == name:
                out.append(it)
            for child in it.childItems():
                walk(child)
        walk(self.view.rootObject())
        return out

    def assert_boxes_on_screen(self, items, label, size=(1920, 1080)):
        self.draw()

        visible_items = [it for it in items if it.isVisible() and it.opacity() > 0]
        self.assertTrue(visible_items, label)
        for it in visible_items:
            left, top, right, bottom = self.box(it)
            where = f"{label}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= size[0] and bottom <= size[1], where)

    def test_catalog_browse_tabs_tiles_and_gog_shortcut(self):
        from fake_library_supervisor import Fake

        pm_games = [
            {
                "catalog": "portmaster", "item_id": f"pm_{i}", "id": f"pm0000000000000{i}",
                "title": f"Port Game {i + 1}", "creator": "Indie Dev",
                "runtime": "couchmix-portmaster", "adapter": "portmaster",
                "runtime_label": "PortMaster", "ready_to_run": (i % 2 == 0),
                "needs_data": (i % 2 == 1),
            }
            for i in range(6)
        ]
        hh_games = [{
            "catalog": "homebrew_hub", "item_id": "deadeus", "id": "hh00112233445566",
            "title": "Deadeus", "creator": "IZMA",
            "runtime": "couchmix-libretro", "adapter": "libretro-gb",
            "runtime_label": "GB", "ready_to_run": True, "needs_data": False,
        }]
        original = Fake.handle

        def handle(server, msg):
            cmd = msg["cmd"]
            if cmd == "catalog_list":
                cat = msg.get("catalog")
                return {"ok": True, "catalog": cat, "games": pm_games if cat == "portmaster" else hh_games}
            if cmd == "gog_status":
                return {"ok": True, "linked": False, "username": None}
            if cmd == "gog_library":
                return {"ok": True, "linked": False, "games": []}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            la = self.start()
            la.open_all()
            self.draw()
            av = la.all_view()
            glyphs = [a["glyph"] for a in av["actions"] + av["extra_actions"]]
            for bogus in ("LT", "L2", "ZL"):
                self.assertNotIn(bogus, glyphs)

            # Select opens CatalogBrowse
            self.tap("select")
            self.assertTrue(self.pump(lambda: la.screen == "catalog" and not la.catalog_view().get("loading")))
            self.on_screen("catalogTabs")
            self.assert_boxes_on_screen(self.find_all("catalogTile"), "catalogTile")

            # RB switches to Homebrew Hub
            self.tap("rb")
            self.assertTrue(self.pump(lambda: la.catalog_view().get("tab") == "homebrew_hub"
                                      and not la.catalog_view().get("loading")))
            self.on_screen("catalogTabs")

            # X inside CatalogBrowse opens GOG.com, B returns to CatalogBrowse
            self.tap("x")
            self.assertTrue(self.pump(lambda: la.screen == "gog"))
            self.tap("b")
            self.assertTrue(self.pump(lambda: la.screen == "catalog"))

    def test_lan_drop_overflow_caps_idle_restart_and_ra_auth_mode(self):
        from fake_library_supervisor import Fake

        starts = []
        original = Fake.handle

        def handle(server, msg):
            cmd = msg["cmd"]
            if cmd == "lan_drop_start":
                starts.append(dict(msg))
                mode = msg.get("auth_mode") or ""
                tgid = msg.get("target_game_id")
                return {
                    "ok": True, "active": True,
                    "url": "http://192.168.1.42:49222/drop/testtoken1234",
                    "port": 49222,
                    "auth_mode": mode,
                    "target_game_id": tgid,
                    "target_name": "Celeste" if tgid else "",
                    "required_files": [f"Asset_{i}.pak" for i in range(8)] if tgid else [],
                    "present_files": ["Asset_0.pak", "Asset_1.pak"] if tgid else [],
                    "missing_files": [f"Asset_{i}.pak" for i in range(2, 8)] if tgid else [],
                    "byod_instructions": "Drop your Linux Celeste game assets here." if tgid else "",
                    "drops": [],
                }
            if cmd == "lan_drop_stop":
                return {"ok": True}
            if cmd in ("ra_status", "gog_status", "itch_status"):
                return {"ok": True, "linked": False, "username": None}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            la = self.start()

            # 1. General mode with 12 drops -> capped cleanly, zero overflow under Hints
            la.open_lan_drop(back_to="all")
            self.assertTrue(self.pump(lambda: la.landrop_view().get("active")))
            twelve_drops = [
                {"id": f"d{i}", "filename": f"game_{i}.gb", "title": f"Homebrew Game {i}",
                 "runtime": "couchmix-libretro", "adapter": "libretro-gb", "status": "installed"}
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
            self.assertIn(("A", "Restart"), la.hints())
            prev_starts = len(starts)
            self.tap("a")
            self.assertTrue(self.pump(lambda: len(starts) == prev_starts + 1 and la.landrop_view().get("active")))

            # 3. Targeted BYOD mode with 8 required files + 6 drops -> zero overflow under Hints
            la.close_lan_drop()
            la.open_lan_drop(back_to="all", target_game_id="pm_celeste_01")
            self.assertTrue(self.pump(lambda: la.landrop_view().get("active")
                                      and la.landrop_view().get("target_game_id") == "pm_celeste_01"))
            six_drops = [
                {"id": f"b{i}", "filename": f"Asset_{i}.pak", "title": f"Asset_{i}.pak", "status": "received"}
                for i in range(6)
            ]
            self.fake.broadcast({
                "event": "lan_drop", "active": True,
                "url": "http://192.168.1.42:49222/drop/testtoken1234",
                "target_game_id": "pm_celeste_01", "target_name": "Celeste",
                "required_files": [f"Asset_{i}.pak" for i in range(8)],
                "present_files": ["Asset_0.pak", "Asset_1.pak"],
                "missing_files": [f"Asset_{i}.pak" for i in range(2, 8)],
                "byod_instructions": "Drop your Linux Celeste game assets here.",
                "drops": six_drops,
            })
            self.assertTrue(self.pump(lambda: len(la.landrop_view().get("drops") or []) == 6))
            self.on_screen("lanDropQr")
            self.on_screen("lanDropDetails")
            self.assertTrue(self.item("lanDropMoreRequired").isVisible())
            self.assertTrue(self.item("lanDropMoreDrops").isVisible())
            la.close_lan_drop()

            # 4. ProfileMenu -> Linked accounts -> RetroAchievements opens LanDrop in auth_mode
            la.set_screen("home")
            la.open_pmenu()
            self.tap("up")    # section 1: Linked accounts
            self.tap("a")     # inside Linked accounts, row 0 = itch.io
            self.tap("down")  # row 1 = RetroAchievements
            self.tap("a")
            self.assertTrue(self.pump(lambda: la.screen == "landrop" and la.landrop_view().get("active")))
            self.assertEqual(starts[-1].get("auth_mode"), "retroachievements")
            self.on_screen("lanDropQr")
            self.on_screen("lanDropDetails")
            self.assertEqual(self.item("lanDropHeading").property("text"), "Link RetroAchievements")
            self.assertTrue(self.item("lanDropAuthHint").isVisible())

            # ra_auth authorized auto-closes LanDrop back to ProfileMenu
            self.fake.broadcast({
                "event": "ra_auth", "state": "authorized",
                "profile": la.current()["id"], "username": "retrohero",
            })
            self.assertTrue(self.pump(lambda: la.screen == "home" and la.ra_acct.get("linked")))

    def test_gog_browse_qr_auth_osk_fallback_and_library_grid(self):
        from fake_library_supervisor import Fake

        linked = False
        gog_games = [
            {
                "id": f"gog_game_{i}", "product_id": str(1000 + i), "slug": f"classic_{i}",
                "title": f"Classic Adventure {i + 1}", "creator": "Classic Studio",
                "recipe_kind": "scummvm" if i % 2 == 0 else "dosbox",
                "runtime": "couchmix-libretro", "adapter": "libretro-scummvm",
            }
            for i in range(6)
        ]
        original = Fake.handle

        def handle(server, msg):
            cmd = msg["cmd"]
            if cmd == "gog_status":
                return {"ok": True, "linked": linked, "username": "drmfreefan" if linked else None}
            if cmd == "gog_library":
                return {"ok": True, "linked": linked, "games": gog_games if linked else []}
            if cmd == "gog_auth_start":
                return {
                    "ok": True,
                    "auth": {
                        "state": "pending",
                        "companion_url": "http://192.168.1.42:49300/drop/gogtoken99",
                        "user_code": "GOG-4242",
                    },
                }
            if cmd == "gog_auth_cancel":
                return {"ok": True}
            return original(server, msg)

        with patch.object(Fake, "handle", handle):
            la = self.start()
            la.open_gog_browse(back_to="all")
            self.assertTrue(self.pump(lambda: not la.gog_loading))
            self.on_screen("gogStatus")

            # Confirm starts LAN companion QR auth
            self.tap("a")
            self.assertTrue(self.pump(lambda: la.gog_view().get("auth", {}).get("state") == "pending"))
            self.on_screen("gogAuthPane")
            self.assertTrue(self.item("gogAuthQr").isVisible())

            # Y opens on-console OSK fallback cleanly above Hints
            self.tap("y")
            self.assertTrue(self.pump(lambda: la.gog_view().get("code_osk") is True))
            self.on_screen("gogCodeField")
            self.on_screen("gogCodeKeys")
            self.tap("b")
            self.assertTrue(self.pump(lambda: la.gog_view().get("code_osk") is False))

            # Linking completes -> refreshes GOG grid cleanly above Hints
            linked = True
            self.fake.broadcast({
                "event": "gog_auth", "state": "authorized",
                "profile": la.current()["id"], "username": "drmfreefan",
            })
            self.assertTrue(self.pump(lambda: len(la.gog_view().get("games") or []) == 6))
            self.on_screen("gogStatus")
            self.on_screen("gogGrid")

    def test_achievement_toast_loads_defers_while_running_and_renders_on_return(self):
        la = self.start()
        gid = next(g["id"] for g in la.games if g.get("name") == "Probe")
        la.row_key = ("game", gid)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        try:
            # Unlock arrives while game is in front -> deferred, not shown
            self.fake.broadcast({
                "event": "achievement_unlocked",
                "profile": la.current()["id"],
                "game_id": gid,
                "achievement": {
                    "id": 301, "title": "First Trophy",
                    "description": "Cleared stage 1 without taking damage.",
                    "points": 15, "badge_url": "", "hardcore": True,
                },
            })
            self.assertTrue(self.pump(lambda: len(la.ach_toast_queue) == 1))
            self.assertEqual(la.achievement_toast_view(), {})
            self.assertFalse(self.item("achievementToast").isVisible())

            # Return to Home menu (state=paused, look=content) -> toast flushes and renders cleanly
            self.tap("home")
            self.assertTrue(self.pump(lambda: la.state == "paused"
                                      and la.achievement_toast_view().get("visible") is True))
            self.on_screen("achievementToast")
            self.assertEqual(self.item("achievementTitle").property("text"), "First Trophy")
            self.assertTrue(self.item("achievementDescription").isVisible())
        finally:
            self.fake_call({"cmd": "force_quit"})


if __name__ == "__main__":
    unittest.main()
