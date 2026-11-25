"""Unit tests for Milestone 024 (Wave 3 & Wave 4) Native TV Launcher UI:
- Wave 3 & 4 runtime badges & source labels
- RetroAchievements status, achievement_unlocked toast queue/dismissal, and GamePage progress
- GOG.com curated native recipes browse, QR auth, preview, and gog_add / PortMaster bridge
- ProfileMenu Linked Accounts (itch.io, RetroAchievements, GOG.com) & profile switch clearing
- Backend property/view exposure
"""

import json
import os
import sys
import unittest

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher import backend as launcher_backend  # noqa: E402
from couchmix_launcher import catalog_ui  # noqa: E402
from couchmix_launcher import itch_ui  # noqa: E402
from couchmix_launcher import wave34_ui  # noqa: E402
from couchmix_launcher.console import Console  # noqa: E402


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

    def advance(self, dt):
        self.now += dt
        ready = [t for t in self.timers if t[0] <= self.now]
        self.timers = [t for t in self.timers if t[0] > self.now]
        for _, fn in ready:
            fn()


class Wave34BadgesAndLabelsTests(unittest.TestCase):
    def test_wave34_runtime_badges_and_fallbacks(self):
        cases = [
            ({"adapter": "libretro-ps1", "runtime": "couchmix-libretro"}, "PS1"),
            ({"adapter": "libretro-n64", "runtime": "couchmix-libretro"}, "N64"),
            ({"adapter": "libretro-dreamcast", "runtime": "couchmix-libretro"}, "Dreamcast"),
            ({"adapter": "libretro-scummvm", "runtime": "couchmix-libretro"}, "ScummVM"),
            ({"adapter": "libretro-dosbox", "runtime": "couchmix-libretro"}, "DOS"),
        ]
        for rec, expected in cases:
            with self.subTest(rec=rec):
                self.assertEqual(itch_ui.runtime_badge(rec), expected)

    def test_wave34_source_labels(self):
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "gog"}}), "GOG.com")


class ConsoleWave34Tests(unittest.TestCase):
    def make_console(self, games=None):
        sup, inp, bt = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = Console(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": list(games or [])})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        sup.sent.clear()
        return c, sup, clock

    def test_backend_exposes_wave34_views(self):
        for name in ("gog", "achievementToast"):
            self.assertIn(name, launcher_backend.Backend.VIEWS)
            self.assertTrue(hasattr(launcher_backend.Backend, name))
            self.assertTrue(hasattr(launcher_backend.Backend, name + "Changed"))

    def test_all_games_extra_action_shortcuts_preserve_wave12_actions(self):
        c, sup, _ = self.make_console()
        c.open_all()
        av = c.all_view()
        self.assertEqual([a["label"] for a in av["actions"]],
                         ["Discover Catalogs", "Drop from Phone / PC", "Browse itch.io"])
        self.assertEqual([a["label"] for a in av["extra_actions"]],
                         [])
        all_glyphs = [a["glyph"] for a in av["actions"] + av["extra_actions"]]
        for bogus in ("LT", "L2", "ZL"):
            self.assertNotIn(bogus, all_glyphs)
        self.assertIn(av["actions"][0]["glyph"], ("View", "Create", "−", "Select"))

        # Bogus LT does nothing on AllGames
        c.press("lt", "pad")
        self.assertEqual(c.screen, "all")

        # Select opens CatalogBrowse, X inside CatalogBrowse opens GogBrowse, B returns cleanly
        c.press("select", "pad")
        self.assertEqual(c.screen, "catalog")
        sup.sent.clear()
        c.press("x", "pad")
        self.assertEqual(c.screen, "gog")
        self.assertIsNotNone(sup.last("gog_status"))
        self.assertIsNotNone(sup.last("gog_library"))
        c.press("back", "pad")
        self.assertEqual(c.screen, "catalog")
        c.press("back", "pad")
        self.assertEqual(c.screen, "all")


    def test_achievement_toast_deferred_while_game_in_front(self):
        gid = "ps1_crash_0001"
        rec = {
            "id": gid, "name": "Crash Bandicoot", "state": "installed",
            "runtime": "couchmix-libretro", "adapter": "libretro-ps1",
        }
        c, _, clock = self.make_console(games=[rec])

        # Game is running in front -> look() == "clear"
        c.on_sup({"event": "state", "state": "running", "game": gid})
        self.assertEqual(c.look(), "clear")

        c.on_sup({
            "event": "achievement_unlocked", "profile": "default", "game_id": gid,
            "achievement": {"id": 201, "title": "First Unlock", "description": "While in game.", "points": 10},
        })
        c.on_sup({
            "event": "achievement_unlocked", "profile": "default", "game_id": gid,
            "achievement": {"id": 202, "title": "Second Unlock", "description": "Also in game.", "points": 25},
        })

        # Deferred while running: nothing shown, timer NOT started
        self.assertEqual(c.achievement_toast_view(), {})
        self.assertIsNone(c.ach_toast)
        self.assertEqual(len(c.ach_toast_queue), 2)
        clock.advance(30.0)
        self.assertEqual(c.achievement_toast_view(), {})
        self.assertEqual(len(c.ach_toast_queue), 2)

        # Opening Home menu (state -> paused, look -> content) flushes the first toast with a fresh 5s timer
        c.on_sup({"event": "state", "state": "paused", "game": gid})
        self.assertEqual(c.look(), "content")
        tv1 = c.achievement_toast_view()
        self.assertTrue(tv1["visible"])
        self.assertEqual(tv1["title"], "First Unlock")

        clock.advance(wave34_ui.ACHIEVEMENT_TOAST_S + 0.1)
        tv2 = c.achievement_toast_view()
        self.assertTrue(tv2["visible"])
        self.assertEqual(tv2["title"], "Second Unlock")

        clock.advance(wave34_ui.ACHIEVEMENT_TOAST_S + 0.1)
        self.assertEqual(c.achievement_toast_view(), {})

    def test_retroachievements_toast_queue_dismissal_and_gamepage_progress(self):
        gid = "ps1_crash_0001"
        rec = {
            "id": gid, "name": "Crash Bandicoot", "state": "installed",
            "runtime": "couchmix-libretro", "adapter": "libretro-ps1",
        }
        c, sup, clock = self.make_console(games=[rec])

        # Startup on_sup_up requests ra_status
        c.on_sup_up()
        self.assertIn("ra_status", sup.cmds())
        c.on_sup({"reply_to": "ra_status", "ok": True, "linked": True, "username": "retrohero"})
        self.assertTrue(c.ra_acct["linked"])
        self.assertEqual(c.ra_acct["username"], "retrohero")

        # Two achievements unlock back-to-back -> queued cleanly
        c.on_sup({
            "event": "achievement_unlocked", "profile": "default", "game_id": gid,
            "achievement": {
                "id": 101, "title": "N. Sanity Beach", "description": "Clear the first level.",
                "points": 10, "badge_url": "https://ra.example/101.png", "hardcore": True,
            },
        })
        c.on_sup({
            "event": "achievement_unlocked", "profile": "default", "game_id": gid,
            "achievement": {
                "id": 102, "title": "Box Breaker", "description": "Smash every crate.",
                "points": 25, "badge_url": None, "hardcore": False,
            },
        })
        # Event for another profile is ignored
        c.on_sup({
            "event": "achievement_unlocked", "profile": "other_profile", "game_id": gid,
            "achievement": {"id": 999, "title": "Not Ours", "description": "", "points": 5, "hardcore": False},
        })

        tv1 = c.achievement_toast_view()
        self.assertTrue(tv1["visible"])
        self.assertEqual(tv1["title"], "N. Sanity Beach")
        self.assertEqual(tv1["points"], 10)
        self.assertTrue(tv1["hardcore"])
        json.dumps(tv1)

        # Auto-dismiss advances to queued second achievement
        clock.advance(wave34_ui.ACHIEVEMENT_TOAST_S + 0.1)
        tv2 = c.achievement_toast_view()
        self.assertTrue(tv2["visible"])
        self.assertEqual(tv2["title"], "Box Breaker")
        self.assertEqual(tv2["points"], 25)
        self.assertFalse(tv2["hardcore"])

        # After second expires, toast view is empty
        clock.advance(wave34_ui.ACHIEVEMENT_TOAST_S + 0.1)
        self.assertEqual(c.achievement_toast_view(), {})

        # Opening retro game on GamePage fetches ra_game_progress and renders summary
        sup.sent.clear()
        c.open_game(gid)
        self.assertEqual(sup.last("ra_game_progress"), {"cmd": "ra_game_progress", "id": gid})
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(rec)})
        c.on_sup({
            "reply_to": "ra_game_progress", "ok": True, "id": gid, "ra_game_id": 11223,
            "unlocked_count": 4, "total_count": 20, "unlocked_points": 65, "total_points": 400,
            "achievements": [{"id": 101, "title": "N. Sanity Beach", "points": 10, "unlocked": True}],
        })
        pv = c.page_view()
        self.assertEqual(pv["ra_progress"]["summary"], "Achievements: 4 / 20 (65 pts)")
        self.assertAlmostEqual(pv["ra_progress"]["fraction"], 0.2)
        self.assertIn({"label": "Achievements", "value": "4 / 20 (65 pts)"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "PS1"}, pv["facts"])
        json.dumps(pv)

    def test_gog_browse_unlinked_qr_link_preview_and_install_and_bridge(self):
        c, sup, _ = self.make_console()
        c.open_gog_browse(back_to="all")
        self.assertEqual(c.screen, "gog")
        self.assertTrue(c.gog_view()["loading"])

        # Unlinked with empty library -> Confirm starts QR auth
        c.on_sup({"reply_to": "gog_status", "ok": True, "linked": False, "username": None})
        c.on_sup({"reply_to": "gog_library", "ok": True, "linked": False, "games": []})
        self.assertFalse(c.gog_view()["linked"])
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("gog_auth_start"), {"cmd": "gog_auth_start"})

        c.on_sup({
            "reply_to": "gog_auth_start", "ok": True,
            "auth": {
                "state": "pending",
                "user_code": "GOG-9988",
                "verification_uri_complete": "https://auth.gog.com/device?code=GOG-9988",
            },
        })
        gv = c.gog_view()
        self.assertEqual(gv["auth"]["state"], "pending")
        self.assertEqual(gv["auth"]["user_code"], "GOG-9988")
        self.assertGreaterEqual(gv["auth"]["qr"]["size"], 21)
        json.dumps(gv)

        # Auth succeeds -> refreshes GOG library
        sup.sent.clear()
        c.on_sup({"event": "gog_auth", "state": "authorized", "profile": "default", "username": "drmfreefan"})
        self.assertTrue(c.gog_acct["linked"])
        self.assertEqual(c.gog_acct["username"], "drmfreefan")
        self.assertEqual(sup.last("gog_library"), {"cmd": "gog_library", "force": True})

        gog_games = [
            {
                "id": "gog_sky_01", "product_id": "1207658695", "slug": "beneath_a_steel_sky",
                "title": "Beneath a Steel Sky", "creator": "Revolution Software",
                "description": "Classic cyberpunk point-and-click adventure.",
                "recipe_kind": "scummvm", "runtime": "couchmix-libretro", "adapter": "libretro-scummvm",
                "page_url": "https://www.gog.com/game/beneath_a_steel_sky",
            },
            {
                "id": "gog_stardew_02", "product_id": "1453375253", "slug": "stardew_valley",
                "title": "Stardew Valley", "creator": "ConcernedApe",
                "description": "Cozy farming RPG.",
                "recipe_kind": "portmaster_bridge", "target_port_slug": "stardewvalley",
                "runtime": "couchmix-portmaster", "adapter": "portmaster",
                "page_url": "https://www.gog.com/game/stardew_valley",
            },
        ]
        c.on_sup({"reply_to": "gog_library", "ok": True, "linked": True, "games": gog_games})
        gv = c.gog_view()
        self.assertEqual(len(gv["games"]), 2)
        self.assertEqual(gv["games"][0]["badge"], "ScummVM")
        self.assertEqual(gv["games"][1]["badge"], "PortMaster Bridge")

        # Open ScummVM game -> gog_preview with "Install" -> gog_add
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        pv = c.page_view()
        self.assertEqual(pv["name"], "Beneath a Steel Sky")
        self.assertEqual(pv["actions"], ["Install"])
        self.assertIn({"label": "Source", "value": "GOG.com"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "ScummVM"}, pv["facts"])
        sup.sent.clear()
        c.press("confirm", "pad")
        add_cmd = sup.last("gog_add")
        self.assertIsNotNone(add_cmd)
        self.assertEqual(add_cmd["product_id"], "1207658695")

        c.on_sup({"reply_to": "gog_add", "ok": True, "id": "gog_sky_01", "started": True, "bridged_portmaster": False})
        self.assertIsNone(c.gog_preview)
        self.assertEqual(sup.last("game"), {"cmd": "game", "id": "gog_sky_01"})

        # Go back to GOG, select PortMaster Bridge game -> action is "Bridge to PortMaster"
        c.press("back", "pad")
        self.assertEqual(c.screen, "gog")
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.page_view()["actions"], ["Bridge to PortMaster"])
        c.press("confirm", "pad")
        self.assertEqual(sup.last("gog_add")["product_id"], "1453375253")
        c.on_sup({"reply_to": "gog_add", "ok": True, "id": "gog_stardew_02", "started": True, "bridged_portmaster": True})
        self.assertIn("PortMaster", c.toasts_said[-1])

    def test_profile_menu_linked_accounts_and_profile_switch_clears_wave34_state(self):
        c, sup, _ = self.make_console()
        c.on_sup({"reply_to": "ra_status", "ok": True, "linked": True, "username": "ra_chris"})
        c.on_sup({"reply_to": "gog_status", "ok": True, "linked": True, "username": "gog_chris"})

        c.open_pmenu()
        c.press("up", "pad")      # section 1 = Linked accounts
        c.press("confirm", "pad")  # inside Linked accounts, row 0 = itch.io
        pmv = c.pmenu_view()
        self.assertEqual([a["id"] for a in pmv["linkedAccounts"]], ["itch", "ra", "gog"])
        self.assertEqual(pmv["linkedRow"], 0)
        self.assertTrue(pmv["ra_linked"])
        self.assertTrue(pmv["gog_linked"])

        # Row 1 = RetroAchievements -> unlink confirm -> ra_sign_out
        c.press("down", "pad")
        self.assertEqual(c.pmenu_view()["linkedRow"], 1)
        c.press("confirm", "pad")
        self.assertEqual(c.dialog_view()["focus"], "no")
        c.press("left", "pad")
        c.press("confirm", "pad")
        self.assertEqual(sup.last("ra_sign_out"), {"cmd": "ra_sign_out"})
        c.on_sup({"reply_to": "ra_sign_out", "ok": True, "linked": False})
        self.assertFalse(c.ra_acct["linked"])

        # Clicking unlinked RetroAchievements opens LanDrop in retroachievements auth_mode (no fake setup helper toast!)
        sup.sent.clear()
        prev_toasts = len(c.toasts_said)
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "landrop")
        self.assertEqual(
            sup.last("lan_drop_start"),
            {"cmd": "lan_drop_start", "target_game_id": None, "auth_mode": "retroachievements"},
        )
        self.assertEqual(c.landrop_view()["auth_mode"], "retroachievements")
        self.assertEqual(len(c.toasts_said), prev_toasts)
        # Back returns to ProfileMenu > Linked accounts at row 1
        c.press("back", "pad")
        self.assertEqual(c.screen, "home")
        self.assertEqual(c.pmenu_view()["linkedRow"], 1)

        # Row 2 = GOG.com -> unlink confirm -> gog_sign_out
        c.press("down", "pad")
        self.assertEqual(c.pmenu_view()["linkedRow"], 2)
        c.press("confirm", "pad")
        self.assertEqual(c.dialog_view()["focus"], "no")
        c.press("left", "pad")
        c.press("confirm", "pad")
        self.assertEqual(sup.last("gog_sign_out"), {"cmd": "gog_sign_out"})
        c.on_sup({"reply_to": "gog_sign_out", "ok": True, "linked": False})
        self.assertFalse(c.gog_acct["linked"])

        # Profile switch clears per-profile RA and GOG state and refreshes statuses
        c.ra_acct = {"linked": True, "username": "old_ra"}
        c.gog_games = [{"product_id": "123", "title": "Old Game"}]
        sup.sent.clear()
        c.on_sup({
            "event": "profiles", "active": "p2",
            "profiles": [
                {"id": "default", "name": "Chris", "avatar": 0},
                {"id": "p2", "name": "Alex", "avatar": 1},
            ],
        })
        self.assertFalse(c.ra_acct["linked"])
        self.assertEqual(c.gog_games, [])
        self.assertIn("ra_status", sup.cmds())
        self.assertIn("gog_status", sup.cmds())
        self.assertNotIn("streaming_status", sup.cmds())

    def test_auth_linked_broadcast_completes_gog_auth(self):
        """Regression #5: store.py broadcasts state='linked' on GOG auth completion."""
        c, sup, _ = self.make_console()

        # GOG auth completion with state="linked"
        c.open_gog_browse(back_to="all")
        c.start_gog_auth()
        c.on_sup({
            "event": "gog_auth",
            "state": "pending",
            "profile": "default",
            "auth_url": "https://auth.gog.com/auth?client_id=test",
        })
        self.assertEqual(c.gog_view()["auth"]["state"], "pending")

        sup.sent.clear()
        c.on_sup({
            "event": "gog_auth",
            "state": "linked",
            "profile": "default",
            "username": "gog_linked_user",
        })
        self.assertTrue(c.gog_acct["linked"])
        self.assertEqual(c.gog_acct["username"], "gog_linked_user")
        self.assertEqual(c.gog_view()["auth"]["state"], "idle")
        self.assertEqual(sup.last("gog_library"), {"cmd": "gog_library", "force": True})

    def test_gog_companion_qr_url_partial_merge_and_osk_fallback(self):
        """GOG prefers LAN companion_url / verification_uri_complete, preserves URLs across partial merges,
        and supports on-console OSK code entry fallback."""
        c, sup, _ = self.make_console()

        # GOG: broadcast with only auth_url renders valid QR
        c.open_gog_browse(back_to="all")
        c.start_gog_auth()
        c.on_sup({
            "event": "gog_auth",
            "state": "pending",
            "profile": "default",
            "auth_url": "https://auth.gog.com/auth?code=ONLYAUTHURL",
        })
        gv = c.gog_view()
        self.assertEqual(gv["auth"]["state"], "pending")
        self.assertEqual(gv["auth"]["url"], "https://auth.gog.com/auth?code=ONLYAUTHURL")
        self.assertGreaterEqual(gv["auth"]["qr"]["size"], 21)

        # GOG: LAN companion_url is preferred over verification_uri_complete & auth_url, and preserved on partial events
        c.on_sup({
            "reply_to": "gog_auth_start",
            "ok": True,
            "auth": {
                "state": "pending",
                "companion_url": "http://192.168.1.42:49300/drop/gogtoken",
                "verification_uri_complete": "https://auth.gog.com/device?code=KEEP-1234",
                "verification_uri": "https://auth.gog.com/device",
                "user_code": "KEEP-1234",
            },
        })
        c.on_sup({
            "event": "gog_auth",
            "state": "pending",
            "profile": "default",
            "auth_url": "https://auth.gog.com/auth?fallback=1",
        })
        gv2 = c.gog_view()
        self.assertEqual(gv2["auth"]["url"], "http://192.168.1.42:49300/drop/gogtoken")
        self.assertEqual(gv2["auth"]["user_code"], "KEEP-1234")
        self.assertGreaterEqual(gv2["auth"]["qr"]["size"], 21)

        # Pressing Y while pending opens the on-console OSK fallback; submitting sends gog_auth_start(code=...)
        c.press("y", "pad")
        self.assertTrue(c.gog_view()["code_osk"])
        c.type_text("GOG_REDIRECT_CODE_123")
        sup.sent.clear()
        c.press("start", "pad")
        self.assertFalse(c.gog_view()["code_osk"])
        self.assertEqual(sup.last("gog_auth_start"), {"cmd": "gog_auth_start", "code": "GOG_REDIRECT_CODE_123"})

        # GOG: top-level auth_url on gog_auth_start reply (without nested auth dict) works
        c.cancel_gog_auth()
        c.start_gog_auth()
        c.on_sup({
            "reply_to": "gog_auth_start",
            "ok": True,
            "auth_url": "https://auth.gog.com/top-level",
            "user_code": "TOP-1",
        })
        gv3 = c.gog_view()
        self.assertEqual(gv3["auth"]["state"], "pending")
        self.assertEqual(gv3["auth"]["url"], "https://auth.gog.com/top-level")
        self.assertGreaterEqual(gv3["auth"]["qr"]["size"], 21)

    def test_gog_portmaster_bridge_installed_opens_gamepage_directly(self):
        """Regression #9: installed PortMaster-bridged GOG game resolves via game_id/bridge_target_id."""
        pm_installed = {
            "id": "pm_stardew_99",
            "name": "Stardew Valley",
            "state": "installed",
            "runtime": "couchmix-portmaster",
            "adapter": "portmaster",
        }
        pm_needs_data = {
            "id": "pm_celeste_88",
            "name": "Celeste",
            "state": "needs_data",
            "runtime": "couchmix-portmaster",
            "adapter": "portmaster",
        }
        c, sup, _ = self.make_console(games=[pm_installed, pm_needs_data])
        c.open_gog_browse(back_to="all")
        c.on_sup({
            "reply_to": "gog_library",
            "ok": True,
            "linked": True,
            "games": [
                {
                    "id": "gog_stardew_01",
                    "game_id": "pm_stardew_99",
                    "bridge_target_id": "pm_stardew_99",
                    "product_id": "1453375253",
                    "slug": "stardew_valley",
                    "title": "Stardew Valley",
                    "recipe_kind": "portmaster_bridge",
                    "target_port_slug": "stardewvalley",
                    "installed": False,
                },
                {
                    "id": "gog_stardew_bridge_only",
                    "game_id": None,
                    "bridge_target_id": "pm_stardew_99",
                    "product_id": "1453375254",
                    "slug": "stardew_valley_alt",
                    "title": "Stardew Valley Alt",
                    "recipe_kind": "portmaster_bridge",
                    "target_port_slug": "stardewvalley",
                },
                {
                    "id": "gog_celeste_02",
                    "game_id": "pm_celeste_88",
                    "bridge_target_id": "pm_celeste_88",
                    "product_id": "1111111111",
                    "slug": "celeste",
                    "title": "Celeste",
                    "recipe_kind": "portmaster_bridge",
                    "target_port_slug": "celeste",
                },
            ],
        })

        gv = c.gog_view()
        self.assertTrue(gv["games"][0]["installed"])
        self.assertEqual(gv["games"][0]["badge"], "Installed")
        self.assertEqual(gv["games"][0]["tone"], "ok")
        self.assertTrue(gv["games"][1]["installed"])
        self.assertFalse(gv["games"][2]["installed"])
        self.assertEqual(gv["games"][2]["badge"], "PortMaster Bridge")

        # Selecting installed bridged game opens PortMaster GamePage directly (not gog_preview)
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        self.assertEqual(c.page, "pm_stardew_99")
        self.assertIsNone(c.gog_preview)
        self.assertEqual(c.page_rec["state"], "installed")
        self.assertEqual(sup.last("game"), {"cmd": "game", "id": "pm_stardew_99"})

        # Back to GOG -> selecting tile with only bridge_target_id also opens pm_stardew_99
        c.press("back", "pad")
        self.assertEqual(c.screen, "gog")
        c.press("right", "pad")
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(c.page, "pm_stardew_99")
        self.assertIsNone(c.gog_preview)

        # Back to GOG -> selecting unbridged PortMaster shell (needs_data) still opens gog_preview
        c.press("back", "pad")
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        self.assertIsNotNone(c.gog_preview)
        self.assertEqual(c.page_view()["actions"], ["Bridge to PortMaster"])


if __name__ == "__main__":
    unittest.main()
