"""Unit tests for Milestone 024 (Wave 3 & Wave 4) Native TV Launcher UI:
- Wave 3 & 4 runtime badges & source labels
- RetroAchievements status, achievement_unlocked toast queue/dismissal, and GamePage progress
- GOG.com curated native recipes browse, QR auth, preview, and gog_add / PortMaster bridge
- Streaming Hub (PlayStation Remote Play, Xbox Cloud, GeForce NOW), chiaki_discover,
  ConsolePair 8-digit PIN pairing, chiaki_pin/wake/unpair, cloud_pin
- Streamed game GamePage hiding Clear save data, Wake console action, and Home Options
  showing "Disconnect stream" (sending cmd="quit")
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
            ({"adapter": "chiaki-ps", "runtime": "couchmix-chiaki"}, "PS Remote"),
            ({"adapter": "cloud-xcloud", "runtime": "couchmix-cloud"}, "xCloud"),
            ({"adapter": "cloud-gfn", "runtime": "couchmix-cloud"}, "GeForce NOW"),
            ({"runtime": "couchmix-chiaki"}, "PS Remote"),
            ({"runtime": "couchmix-cloud"}, "Cloud"),
        ]
        for rec, expected in cases:
            with self.subTest(rec=rec):
                self.assertEqual(itch_ui.runtime_badge(rec), expected)

    def test_wave34_source_labels(self):
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "gog"}}), "GOG.com")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "chiaki"}}), "PlayStation Remote Play")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "cloud"}}), "Cloud Gaming")
        self.assertEqual(
            catalog_ui.source_label({"source": {"kind": "cloud", "provider": "xcloud"}}),
            "Xbox Cloud Gaming",
        )
        self.assertEqual(
            catalog_ui.source_label({"source": {"kind": "cloud", "provider": "gfn"}}),
            "GeForce NOW",
        )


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
        for name in ("gog", "streaming", "consolePair", "achievementToast"):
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
                         ["Streaming"])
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

        # LB opens StreamingBrowse, B returns to AllGames
        sup.sent.clear()
        c.press("lb", "pad")
        self.assertEqual(c.screen, "streaming")
        self.assertIsNotNone(sup.last("streaming_status"))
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

    def test_streaming_hub_playstation_discover_pair_pin_wake_unpair(self):
        c, sup, _ = self.make_console()
        c.open_streaming_browse(back_to="all")
        self.assertEqual(c.screen, "streaming")
        self.assertEqual(c.streaming_view()["tab"], "playstation")
        self.assertEqual([t["id"] for t in c.streaming_view()["tabs"]], ["playstation", "xcloud", "gfn"])

        # Empty initial consoles -> rows are [Discover on LAN, Pair PlayStation]
        c.on_sup({
            "reply_to": "streaming_status", "ok": True, "consoles": [],
            "cloud_accounts": {"xcloud": {"linked": False}, "gfn": {"linked": False}},
        })
        sv = c.streaming_view()
        self.assertEqual([r["kind"] for r in sv["ps_rows"]], ["discover", "pair"])

        # Confirm on "Discover on LAN" sends chiaki_discover
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("chiaki_discover"), {"cmd": "chiaki_discover"})
        c.on_sup({
            "reply_to": "chiaki_discover", "ok": True,
            "discovered": [{"host_name": "Living Room PS5", "host_ip": "192.168.1.50", "host_type": "ps5", "mac": "AA:BB:CC:DD:EE:FF"}],
        })
        sv = c.streaming_view()
        self.assertEqual(sv["ps_rows"][0]["kind"], "discovered")
        self.assertEqual(sv["ps_rows"][0]["host_ip"], "192.168.1.50")

        # Select discovered PS5 -> opens ConsolePair pre-filled with host IP/type/MAC
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "consolepair")
        cpv = c.consolepair_view()
        self.assertEqual(cpv["host_ip"], "192.168.1.50")
        self.assertEqual(cpv["host_type"], "ps5")
        self.assertEqual(cpv["pin"], "")

        # Enter 8-digit PIN "12345678" via controller keypad presses!
        # Row 0: 1, 2, 3
        c.press("confirm", "pad")  # 1
        c.press("right", "pad")
        c.press("confirm", "pad")  # 2
        c.press("right", "pad")
        c.press("confirm", "pad")  # 3
        # Row 1: 4, 5, 6
        c.press("down", "pad")
        c.press("left", "pad")
        c.press("left", "pad")
        c.press("confirm", "pad")  # 4
        c.press("right", "pad")
        c.press("confirm", "pad")  # 5
        c.press("right", "pad")
        c.press("confirm", "pad")  # 6
        # Row 2: 7, 8
        c.press("down", "pad")
        c.press("left", "pad")
        c.press("left", "pad")
        c.press("confirm", "pad")  # 7
        c.press("right", "pad")
        c.press("confirm", "pad")  # 8 -> auto-focuses Pair console button!

        cpv = c.consolepair_view()
        self.assertEqual(cpv["pin"], "12345678")
        self.assertTrue(cpv["pin_ready"])
        self.assertFalse(cpv["pair_ready"])
        self.assertTrue(cpv["pair_focused"])
        json.dumps(cpv)

        # Pressing Confirm without PSN Account ID shows inline validation and does NOT send chiaki_pair
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertIsNone(sup.last("chiaki_pair"))
        cpv = c.consolepair_view()
        self.assertEqual(cpv["edit_field"], "psn_account_id")
        self.assertTrue(cpv["psn_focused"])
        self.assertIn("PSN Account ID", cpv["error"])

        # Enter Base64 PSN Account ID, return to Pair button via D-pad down, and submit
        self.assertTrue(c.type_consolepair("YWJjZGVmMTI="))
        c.press("down", "pad")  # row 0 on PIN keypad
        c.press("down", "pad")  # row 1
        c.press("down", "pad")  # row 2
        c.press("down", "pad")  # row 3
        c.press("down", "pad")  # row 4 = Pair console button
        cpv = c.consolepair_view()
        self.assertEqual(cpv["edit_field"], "pin")
        self.assertEqual(cpv["psn_account_id"], "YWJjZGVmMTI=")
        self.assertTrue(cpv["pair_ready"])
        self.assertTrue(cpv["pair_focused"])
        json.dumps(cpv)

        # Press Confirm on "Pair console" -> sends chiaki_pair with non-empty psn_account_id
        sup.sent.clear()
        c.press("confirm", "pad")
        pair_cmd = sup.last("chiaki_pair")
        self.assertIsNotNone(pair_cmd)
        self.assertEqual(pair_cmd["host_ip"], "192.168.1.50")
        self.assertEqual(pair_cmd["host_type"], "ps5")
        self.assertEqual(pair_cmd["pin"], "12345678")
        self.assertEqual(pair_cmd["psn_account_id"], "YWJjZGVmMTI=")

        # Pair succeeds -> returns to StreamingBrowse with paired PS5 listed
        c.on_sup({
            "reply_to": "chiaki_pair", "ok": True,
            "host": {"host_id": "ps5-living", "host_name": "Living Room PS5",
                     "host_type": "ps5", "host_ip": "192.168.1.50", "mac": "AA:BB:CC:DD:EE:FF"},
        })
        self.assertEqual(c.screen, "streaming")
        sv = c.streaming_view()
        self.assertEqual(sv["ps_rows"][0]["kind"], "console")
        self.assertEqual(sv["ps_rows"][0]["actions"], ["Pin to Home", "Wake", "Unpair"])

        # Action 0: Pin to Home
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("chiaki_pin"), {"cmd": "chiaki_pin", "host_id": "ps5-living", "preset": "1080p60"})
        c.on_sup({"reply_to": "chiaki_pin", "ok": True, "id": "chiaki_ps5_01", "host_id": "ps5-living"})
        self.assertIn("library", sup.cmds())

        # Action 1: Wake
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(sup.last("chiaki_wake"), {"cmd": "chiaki_wake", "host_id": "ps5-living"})
        c.on_sup({"reply_to": "chiaki_wake", "ok": True, "sent": True})
        self.assertIn("wake", c.toasts_said[-1].lower())

        # Action 2: Unpair
        c.press("right", "pad")
        c.press("confirm", "pad")
        self.assertEqual(sup.last("chiaki_unpair"), {"cmd": "chiaki_unpair", "host_id": "ps5-living"})
        c.on_sup({"reply_to": "chiaki_unpair", "ok": True, "host_id": "ps5-living"})
        self.assertEqual([r["kind"] for r in c.streaming_view()["ps_rows"] if r["kind"] == "console"], [])

    def test_streaming_hub_cloud_tabs_honest_session_clear_and_pin(self):
        c, sup, _ = self.make_console()
        c.open_streaming_browse(back_to="all")

        # RB -> xcloud tab
        c.press("rb", "pad")
        self.assertEqual(c.streaming_view()["tab"], "xcloud")
        self.assertEqual(sup.last("cloud_catalog"), {"cmd": "cloud_catalog", "provider": "xcloud", "force": False})

        # Honest status: no fake QR auth modal; unauthenticated shows "Sign in on first launch"
        c.on_sup({
            "reply_to": "cloud_catalog", "ok": True, "provider": "xcloud",
            "linked": False, "signed_in": False,
            "games": [{
                "id": "xc_halo_01", "game_id": "halo-infinite", "title": "Halo Infinite",
                "creator": "343 Industries", "description": "Master Chief returns.",
                "launch_url": "https://www.xbox.com/play/games/halo-infinite/9PP5G1F0C2B6",
                "runtime": "couchmix-cloud", "adapter": "cloud-xcloud",
            }],
        })
        sv = c.streaming_view()
        self.assertNotIn("auth", sv)
        self.assertFalse(sv["signed_in"])
        self.assertEqual(sv["session_status"], "Sign in on first launch")
        self.assertFalse(sv["can_clear_session"])
        self.assertEqual(sv["games"][0]["badge"], "xCloud")
        json.dumps(sv)

        # Pressing Y when not signed in does not send cloud_sign_out or cloud_auth_start
        sup.sent.clear()
        c.press("y", "pad")
        self.assertIsNone(sup.last("cloud_auth_start"))
        self.assertIsNone(sup.last("cloud_sign_out"))

        # Confirm on Halo Infinite -> GamePage cloud_preview -> Pin to Home -> cloud_pin
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        pv = c.page_view()
        self.assertEqual(pv["actions"], ["Pin to Home"])
        self.assertIn({"label": "Source", "value": "Xbox Cloud Gaming"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "xCloud"}, pv["facts"])
        sup.sent.clear()
        c.press("confirm", "pad")
        pin_cmd = sup.last("cloud_pin")
        self.assertEqual(pin_cmd["provider"], "xcloud")
        self.assertEqual(pin_cmd["game_id"], "halo-infinite")
        c.on_sup({"reply_to": "cloud_pin", "ok": True, "id": "xc_halo_01"})
        self.assertIsNone(c.cloud_preview)
        self.assertIn("Pinned Halo Infinite", c.toasts_said[-1])

        # Back to StreamingBrowse: once browser profile exists (signed_in/profile_exists),
        # status says "Signed in" and Y clears the cloud session via cloud_sign_out
        c.press("back", "pad")
        self.assertEqual(c.screen, "streaming")
        c.on_sup({
            "reply_to": "streaming_status", "ok": True, "consoles": [],
            "cloud_accounts": {"xcloud": {"profile_exists": True, "username": "Chief117"}, "gfn": {"profile_exists": False}},
        })
        sv_signed = c.streaming_view()
        self.assertTrue(sv_signed["signed_in"])
        self.assertEqual(sv_signed["session_status"], "Signed in")
        self.assertTrue(sv_signed["can_clear_session"])
        self.assertIn(("Y", "Clear Cloud Session"), c.hints())

        sup.sent.clear()
        c.press("y", "pad")
        self.assertEqual(sup.last("cloud_sign_out"), {"cmd": "cloud_sign_out", "provider": "xcloud"})
        c.on_sup({"reply_to": "cloud_sign_out", "ok": True, "provider": "xcloud"})
        sv_cleared = c.streaming_view()
        self.assertFalse(sv_cleared["signed_in"])
        self.assertEqual(sv_cleared["session_status"], "Sign in on first launch")

        # Switch to GeForce NOW tab
        c.press("rb", "pad")
        self.assertEqual(c.streaming_view()["tab"], "gfn")
        self.assertEqual(sup.last("cloud_catalog")["provider"], "gfn")

    def test_streamed_game_hides_clear_save_shows_wake_and_disconnect_stream(self):
        ps_rec = {
            "id": "ps5_tile_1", "name": "Living Room PS5", "state": "installed",
            "runtime": "couchmix-chiaki", "adapter": "chiaki-ps",
            "has_save": True, "save": {"state": "saved"},
            "source": {
                "kind": "chiaki", "host_id": "ps5-living", "host_name": "Living Room PS5",
                "host_type": "ps5", "host_ip": "192.168.1.50", "stream_only": True,
            },
        }
        xc_rec = {
            "id": "xc_tile_1", "name": "Forza Horizon 5", "state": "installed",
            "runtime": "couchmix-cloud", "adapter": "cloud-xcloud",
            "has_save": True, "save": {"state": "saved"},
            "source": {
                "kind": "cloud", "provider": "xcloud", "game_id": "fh5", "stream_only": True,
            },
        }
        c, sup, _ = self.make_console(games=[ps_rec, xc_rec])

        # PlayStation tile on GamePage: hides Clear save data & Save data fact, shows Wake console
        c.open_game("ps5_tile_1")
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(ps_rec)})
        pv = c.page_view()
        self.assertNotIn("Clear save data", pv["actions"])
        self.assertIn("Wake console", pv["actions"])
        self.assertNotIn("Save data", [f["label"] for f in pv["facts"]])
        self.assertIn({"label": "Source", "value": "PlayStation Remote Play"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "PS Remote"}, pv["facts"])

        # Trigger Wake console action
        sup.sent.clear()
        c.game_action("chiaki_wake")
        self.assertEqual(sup.last("chiaki_wake"), {"cmd": "chiaki_wake", "host_id": "ps5-living"})

        # Cloud tile on GamePage: hides Clear save data, no Wake console
        c.open_game("xc_tile_1")
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(xc_rec)})
        pv2 = c.page_view()
        self.assertNotIn("Clear save data", pv2["actions"])
        self.assertNotIn("Wake console", pv2["actions"])

        # Suspended streamed game Options menu says "Disconnect stream" and sends cmd="quit"
        c.on_sup({"event": "state", "state": "running", "game": "ps5_tile_1"})
        c.on_sup({"event": "state", "state": "paused", "game": "ps5_tile_1"})
        c.press("start", "pad")
        self.assertEqual(c.options_view()["items"], ["Disconnect stream", "Game info"])
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("quit")["cmd"], "quit")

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

        # Profile switch clears per-profile RA, GOG, and cloud state and refreshes statuses
        c.ra_acct = {"linked": True, "username": "old_ra"}
        c.gog_games = [{"product_id": "123", "title": "Old Game"}]
        c.cloud_games["xcloud"] = [{"game_id": "old", "title": "Old Cloud"}]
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
        self.assertEqual(c.cloud_games["xcloud"], [])
        self.assertIn("ra_status", sup.cmds())
        self.assertIn("gog_status", sup.cmds())
        self.assertIn("streaming_status", sup.cmds())

    def test_auth_linked_broadcast_completes_gog_and_cloud_auth(self):
        """Regression #5: store.py broadcasts state='linked' on GOG & Cloud auth completion."""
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

        # Cloud auth broadcast updates signed_in status and refreshes catalog
        c.open_streaming_browse(back_to="all", tab="xcloud")
        sup.sent.clear()
        c.on_sup({
            "event": "cloud_auth",
            "state": "linked",
            "profile": "default",
            "provider": "xcloud",
            "username": "spartan117",
        })
        self.assertTrue(c.cloud_accts["xcloud"]["linked"])
        self.assertTrue(c.streaming_view()["signed_in"])
        self.assertEqual(c.cloud_accts["xcloud"]["username"], "spartan117")
        self.assertEqual(
            sup.last("cloud_catalog"),
            {"cmd": "cloud_catalog", "provider": "xcloud", "force": True},
        )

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

    def test_consolepair_psn_account_id_editing_and_validation(self):
        """Regression #7: ConsolePair exposes PSN Account ID editing, toggles, and inline validation."""
        c, sup, _ = self.make_console()
        c.open_console_pair({
            "host_name": "Den PS5",
            "host_ip": "192.168.1.77",
            "host_type": "ps5",
            "mac": "11:22:33:44:55:66",
        })

        cpv = c.consolepair_view()
        self.assertEqual(cpv["edit_field"], "pin")
        self.assertFalse(cpv["psn_focused"])
        self.assertEqual(cpv["psn_hint"], wave34_ui.PSN_ACCOUNT_ID_HINT)
        self.assertEqual(cpv["psn_account_id"], "")

        # D-pad up from top keypad row moves focus to PSN Account ID field
        c.press("up", "pad")
        cpv = c.consolepair_view()
        self.assertEqual(cpv["edit_field"], "psn_account_id")
        self.assertTrue(cpv["psn_focused"])
        self.assertFalse(any(k["focused"] for k in cpv["keypad"]))

        # Typing valid Base64 chars (ignoring spaces/control chars) + backspace
        self.assertTrue(c.type_consolepair("Q291Y2h taXg="))
        self.assertEqual(c.consolepair_view()["psn_account_id"], "Q291Y2htaXg=")
        c.press("x", "pad")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "Q291Y2htaXg")
        self.assertTrue(c.type_consolepair("="))
        self.assertEqual(c.consolepair_view()["psn_account_id"], "Q291Y2htaXg=")

        # D-pad down moves back to PIN keypad; type_consolepair enters PIN digits
        c.press("down", "pad")
        self.assertEqual(c.consolepair_view()["edit_field"], "pin")
        self.assertTrue(c.type_consolepair("87654321"))
        cpv = c.consolepair_view()
        self.assertEqual(cpv["pin"], "87654321")
        self.assertTrue(cpv["pair_focused"])
        self.assertTrue(cpv["pair_ready"])
        json.dumps(cpv)

        # Invalid PSN ID format rejected inline without sending chiaki_pair
        c.set_console_pair_fields(psn_account_id="bad id with spaces!")
        sup.sent.clear()
        c.press("start", "pad")
        self.assertIsNone(sup.last("chiaki_pair"))
        cpv = c.consolepair_view()
        self.assertEqual(cpv["edit_field"], "psn_account_id")
        self.assertIn("Invalid PSN Account ID", cpv["error"])

        # Valid PSN ID succeeds and sends chiaki_pair with psn_account_id populated
        c.set_console_pair_fields(psn_account_id="Q291Y2htaXg=")
        sup.sent.clear()
        c.press("start", "pad")
        pair_cmd = sup.last("chiaki_pair")
        self.assertIsNotNone(pair_cmd)
        self.assertEqual(pair_cmd["psn_account_id"], "Q291Y2htaXg=")
        self.assertEqual(pair_cmd["pin"], "87654321")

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

    def test_consolepair_keyboard_typing_paste_caret_and_backspace(self):
        """Regression #7 wiring: real keyboard typing, Ctrl+V paste, Home/End, and Backspace on consolepair."""
        c, sup, _ = self.make_console()
        self.assertFalse(c.typing())

        c.open_console_pair({
            "host_name": "Living Room PS5",
            "host_ip": "192.168.1.50",
            "host_type": "ps5",
            "mac": "AA:BB:CC:DD:EE:FF",
        })
        self.assertEqual(c.screen, "consolepair")
        self.assertTrue(c.typing())

        # Home / End on consolepair must not raise AttributeError when text_kb() is None
        self.assertIsNone(c.text_kb())
        c.caret_home_end(True)
        c.caret_home_end(False)

        # Focus PSN Account ID field and paste via type_text(..., paste=True)
        c.press("up", "keyboard")
        self.assertEqual(c.consolepair_view()["edit_field"], "psn_account_id")
        c.type_text("  QWERTY123456==\r\n", paste=True)
        self.assertEqual(c.consolepair_view()["psn_account_id"], "QWERTY123456==")

        # Keyboard Backspace (mapped to "x" in backend.KEYS) removes one character
        c.press("x", "keyboard")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "QWERTY123456=")
        # Typing another printable char restores it; Delete also backspaces
        c.type_text("=")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "QWERTY123456==")
        c.press("delete", "keyboard")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "QWERTY123456=")
        c.type_text("=")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "QWERTY123456==")

        # Home / End while editing PSN Account ID still safe
        c.caret_home_end(True)
        c.caret_home_end(False)

        # Move to PIN field via Down and type PIN digits via type_text + backspace via keyboard
        c.press("down", "keyboard")
        self.assertEqual(c.consolepair_view()["edit_field"], "pin")
        c.type_text("12345679")
        self.assertEqual(c.consolepair_view()["pin"], "12345679")
        c.press("x", "keyboard")
        self.assertEqual(c.consolepair_view()["pin"], "1234567")
        c.type_text("8")
        self.assertEqual(c.consolepair_view()["pin"], "12345678")

        # Modal / pairing states disable typing()
        c.confirm = {"cmd": "remove", "id": "x", "name": "X"}
        self.assertFalse(c.typing())
        c.type_text("IGNORED")
        self.assertEqual(c.consolepair_view()["pin"], "12345678")
        c.confirm = None

        c.prompt = {"id": "p1", "text": "Pair?"}
        self.assertFalse(c.typing())
        c.prompt = None

        c.consolepair["pairing"] = True
        self.assertFalse(c.typing())
        c.consolepair["pairing"] = False
        self.assertTrue(c.typing())

    def test_consolepair_controller_only_osk_manual_ip_psn_and_y_toggle(self):
        """Controller-only ConsolePair: Y toggles PS5/PS4, LB/RB cycles consoles + Manual IP,
        Select re-discovers, and A on Host IP or PSN Account ID opens the built-in osk.Keyboard."""
        from couchmix_launcher import osk

        c, sup, _ = self.make_console()
        c.ps_discovered = [
            {"host_name": "Living Room PS5", "host_ip": "192.168.1.50", "host_type": "ps5", "mac": "AA:BB"},
            {"host_name": "Bedroom PS4", "host_ip": "192.168.1.60", "host_type": "ps4", "mac": "CC:DD"},
        ]
        c.open_console_pair(c.ps_discovered[0])
        self.assertIn(("Y", "PS5/PS4"), c.hints())

        # Y toggles PS5 <-> PS4
        self.assertEqual(c.consolepair_view()["host_type"], "ps5")
        c.press("y", "pad")
        self.assertEqual(c.consolepair_view()["host_type"], "ps4")
        c.press("y", "pad")
        self.assertEqual(c.consolepair_view()["host_type"], "ps5")

        # RB cycles through discovered consoles and Manual IP
        c.press("rb", "pad")
        self.assertEqual(c.consolepair_view()["host_ip"], "192.168.1.60")
        self.assertEqual(c.consolepair_view()["host_type"], "ps4")
        c.press("rb", "pad")
        self.assertTrue(c.consolepair_view()["manual_host"])
        self.assertEqual(c.consolepair_view()["host_ip"], "")

        # Select triggers LAN discovery
        sup.sent.clear()
        c.press("select", "pad")
        self.assertEqual(sup.last("chiaki_discover"), {"cmd": "chiaki_discover"})

        # Navigate up twice from keypad row 0 -> PSN ID (row -1) -> Host IP (row -2)
        c.press("up", "pad")
        self.assertEqual(c.consolepair_view()["edit_field"], "psn_account_id")
        c.press("up", "pad")
        self.assertEqual(c.consolepair_view()["edit_field"], "host_ip")

        # Press A on Host IP -> opens built-in OSK, enter IP purely with controller presses
        c.press("confirm", "pad")
        self.assertEqual(c.consolepair_view()["osk_field"], "host_ip")
        self.assertIsNotNone(c.text_kb())
        for step in osk.plan("192.168.1.99"):
            c.press(step, "pad")
        self.assertEqual(c.consolepair_view()["osk_field"], "")
        self.assertEqual(c.consolepair_view()["host_ip"], "192.168.1.99")

        # Down to PSN Account ID -> press A -> enter Base64 ID purely with controller presses (incl. Shift)
        c.press("down", "pad")
        self.assertEqual(c.consolepair_view()["edit_field"], "psn_account_id")
        c.press("confirm", "pad")
        self.assertEqual(c.consolepair_view()["osk_field"], "psn_account_id")
        for step in osk.plan("Ab12=="):
            c.press(step, "pad")
        self.assertEqual(c.consolepair_view()["osk_field"], "")
        self.assertEqual(c.consolepair_view()["psn_account_id"], "Ab12==")

        # Toggle PS4 -> PS5, navigate down to keypad and enter 8-digit PIN "11111111" with pad
        c.press("y", "pad")
        self.assertEqual(c.consolepair_view()["host_type"], "ps5")
        c.press("down", "pad")
        for _ in range(8):
            c.press("confirm", "pad")  # keypad (0,0) = "1"; 8th digit auto-focuses Pair button
        self.assertTrue(c.consolepair_view()["pair_focused"])
        self.assertTrue(c.consolepair_view()["pair_ready"])

        # Press A on Pair console -> sends chiaki_pair with controller-entered IP, PSN ID, host_type, PIN
        sup.sent.clear()
        c.press("confirm", "pad")
        pair_cmd = sup.last("chiaki_pair")
        self.assertIsNotNone(pair_cmd)
        self.assertEqual(pair_cmd["host_ip"], "192.168.1.99")
        self.assertEqual(pair_cmd["host_type"], "ps5")
        self.assertEqual(pair_cmd["psn_account_id"], "Ab12==")
        self.assertEqual(pair_cmd["pin"], "11111111")


if __name__ == "__main__":
    unittest.main()
