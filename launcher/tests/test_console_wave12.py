"""Unit tests for Milestone 024 (Wave 1 + Wave 2) launcher UI:
Catalog Browser, QR LAN Drop, PortMaster BYOD needs_data flow, and new runtime badges.
"""

import json
import os
import sys
import unittest

LAUNCHER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if LAUNCHER not in sys.path:
    sys.path.insert(0, LAUNCHER)

from couchmix_launcher.navigation import LauncherMenus  # noqa: E402
from couchmix_launcher import backend as launcher_backend  # noqa: E402
from couchmix_launcher import catalog_ui  # noqa: E402
from couchmix_launcher import itch_ui  # noqa: E402
from couchmix_launcher import library_ui  # noqa: E402
from couchmix_launcher.console import REASONS  # noqa: E402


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


class RuntimeBadgeTests(unittest.TestCase):
    def test_wave12_adapter_badges_and_runtime_fallbacks(self):
        self.assertNotIn("godot-3", library_ui.RUNTIME_LABELS)
        cases = [
            ({"adapter": "libretro-genesis", "runtime": "couchmix-libretro"}, "Genesis"),
            ({"adapter": "libretro-arcade", "runtime": "couchmix-libretro"}, "Arcade"),
            ({"adapter": "godot-3", "runtime": "couchmix-godot"}, "Godot"),
            ({"adapter": "godot-4", "runtime": "couchmix-godot"}, "Godot 4"),
            ({"adapter": "ruffle-swf", "runtime": "couchmix-ruffle"}, "Flash"),
            ({"adapter": "portmaster", "runtime": "couchmix-portmaster"}, "PortMaster"),
            ({"adapter": "moonlight", "runtime": "couchmix-moonlight"}, "Stream"),
            ({"runtime": "couchmix-moonlight"}, "Stream"),
            ({"runtime": "couchmix-godot"}, "Godot"),
            ({"runtime": "couchmix-ruffle"}, "Flash"),
            ({"runtime": "couchmix-portmaster"}, "PortMaster"),
            ({"runtime": "couchmix-1"}, "Cartridge"),
            ({"runtime": "custom-unknown", "runtime_label": "Custom"}, "Custom"),
        ]
        for rec, expected in cases:
            with self.subTest(rec=rec):
                self.assertEqual(itch_ui.runtime_badge(rec), expected)

    def test_source_attribution_labels(self):
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "itch"}}), "itch.io")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "portmaster"}}), "PortMaster")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "homebrew_hub"}}), "Homebrew Hub")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "tic80_surf"}}), "TIC-80 Surf")
        self.assertEqual(catalog_ui.source_label({"source": {"kind": "lan_drop"}}), "Local Drop")
        self.assertIsNone(catalog_ui.source_label({}))


class ConsoleWave12Tests(unittest.TestCase):
    def make_console(self, games=None):
        sup, inp, bt = FakeSock(), FakeSock(), FakeSock()
        clock = FakeClock()
        logs = []
        c = LauncherMenus(sup, inp, bt, lambda ev, **kw: logs.append((ev, kw)), clock.timer, clock=clock)
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": True, "games": list(games or [])})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "default",
                  "profiles": [{"id": "default", "name": "Chris", "avatar": 0}]})
        # Opening a tab below retries a catalog unavailable at startup.
        for cat in catalog_ui.CATALOG_TAB_IDS:
            c.on_sup({"reply_to": "catalog_list", "catalog": cat, "ok": False, "error": "offline"})
        sup.sent.clear()
        return c, sup, clock

    def test_all_games_action_shortcuts_and_labels(self):
        c, sup, _ = self.make_console()
        c.open_all()
        # Select opens CatalogBrowse; X inside CatalogBrowse opens GOG.com; Y refreshes; B returns
        c.press("select", "pad")
        self.assertEqual(c.screen, "catalog")
        self.assertEqual(sup.last("catalog_list")["catalog"], "portmaster")
        c.on_sup({"reply_to": "catalog_list", "ok": True, "catalog": "portmaster", "games": []})
        c.press("x", "pad")
        self.assertEqual(c.screen, "gog")
        c.press("back", "pad")
        self.assertEqual(c.screen, "catalog")
        sup.sent.clear()
        c.press("y", "pad")
        self.assertEqual(sup.last("catalog_list"), {
            "cmd": "catalog_list", "catalog": "portmaster", "force": True, "category": None, "cursor": 0,
        })
        c.press("back", "pad")
        self.assertEqual(c.screen, "all")

        c.press("x", "pad")
        c.press("y", "pad")
        self.assertEqual((c.screen, c.all_view()["filter"], c.all_view()["sort"]),
                         ("all", "Installed", "A–Z"))

        # RB opens LanDrop, B stops server and returns to AllGames
        sup.sent.clear()
        c.press("rb", "pad")
        self.assertEqual(c.screen, "landrop")
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start", "target_game_id": None})
        c.press("back", "pad")
        self.assertEqual(c.screen, "all")
        self.assertEqual(sup.last("lan_drop_stop"), {"cmd": "lan_drop_stop"})

    def test_catalog_refresh_commits_once_and_keeps_selected_item(self):
        c, sup, _ = self.make_console()
        cat = "portmaster"
        reply = {"reply_to": "catalog_list", "catalog": cat, "ok": True}
        old = [{"item_id": "first"}, {"item_id": "selected"}]
        c.open_catalog()
        c.on_sup({**reply, "games": old})  # Older supervisor ignores cursor.
        c.press("right", "pad")
        c.fetch_catalog_tab(force=True)
        new = [{"item_id": "new"}] + old
        page = {**reply, "snapshot": "s", "cursor": 0, "next_cursor": 1, "games": new[:1]}
        c.on_sup(page)
        self.assertEqual(c.catalog_active_games(), old)
        self.assertEqual(sup.last()["cursor"], 1)
        self.assertEqual(sup.last()["snapshot"], "s")
        n = len(sup.sent)
        c.on_sup(page)  # Delayed duplicate must not get appended twice.
        self.assertEqual(len(sup.sent), n)
        c.on_sup({**reply, "snapshot": "s", "cursor": 1, "next_cursor": None, "games": new[1:]})
        self.assertEqual(c.catalog_active_games(), new)
        self.assertEqual(c.catalog_sel, 2)
        self.assertTrue(c.catalog_loaded[cat])
        self.assertFalse(c.catalog_loaded["tic80_surf"])

        c.fetch_catalog_tab(force=True)
        c.on_sup({**page, "next_cursor": 0})
        self.assertNotIn(cat, c.catalog_pending)
        self.assertTrue(c.catalog_error[cat])
        self.assertEqual(c.catalog_active_games(), new)

    def test_catalog_browse_tabs_preview_and_install(self):
        c, sup, _ = self.make_console()
        c.open_catalog(back_to="all")
        self.assertEqual(c.screen, "catalog")
        self.assertEqual(c.catalog_view()["tab"], "portmaster")
        self.assertTrue(c.catalog_view()["loading"])
        self.assertEqual(sup.last("catalog_list"), {
            "cmd": "catalog_list", "catalog": "portmaster", "force": False, "category": None, "cursor": 0,
        })

        # Populate PortMaster tab (1 freeware ready-to-run, 1 BYOD)
        pm_games = [
            {
                "catalog": "portmaster", "item_id": "hydracastlelabyrinth", "id": "pm00112233445566",
                "title": "Hydra Castle Labyrinth", "creator": "Buster",
                "description": "Classic action-adventure platformer.",
                "page_url": "https://portmaster.games/detail.html?name=hydracastlelabyrinth",
                "download_url": "https://example.invalid/hcl.zip",
                "runtime": "couchmix-portmaster", "adapter": "portmaster", "runtime_label": "PortMaster",
                "players": 1, "ready_to_run": True, "needs_data": False,
            },
            {
                "catalog": "portmaster", "item_id": "celeste", "id": "pm99887766554433",
                "title": "Celeste", "creator": "EXOK",
                "description": "Climb Celeste Mountain.",
                "page_url": "https://portmaster.games/detail.html?name=celeste",
                "download_url": "https://example.invalid/celeste.zip",
                "runtime": "couchmix-portmaster", "adapter": "portmaster", "runtime_label": "PortMaster",
                "players": 1, "ready_to_run": False, "needs_data": True,
                "byod_instructions": "Copy your Linux/Itch Celeste game files.",
                "required_files": ["Celeste.exe", "Content/"],
            },
        ]
        c.on_sup({"reply_to": "catalog_list", "ok": True, "catalog": "portmaster", "games": pm_games})
        cv = c.catalog_view()
        self.assertFalse(cv["loading"])
        self.assertEqual(len(cv["games"]), 2)
        self.assertEqual(cv["games"][0]["badge"], "PortMaster")
        self.assertEqual(cv["games"][1]["badge"], "BYOD")
        self.assertTrue(cv["games"][1]["needs_data"])

        # Switch tab: portmaster -> homebrew_hub -> tic80_surf -> portmaster
        c.press("rb", "pad")
        self.assertEqual(c.catalog_view()["tab"], "homebrew_hub")
        self.assertEqual(sup.last("catalog_list")["catalog"], "homebrew_hub")
        hh_games = [{
            "catalog": "homebrew_hub", "item_id": "deadeus", "id": "hh00112233445566",
            "title": "Deadeus", "creator": "IZMA",
            "description": "Horror adventure for Game Boy.",
            "page_url": "https://hh.gbdev.io/game/deadeus",
            "download_url": "https://hh.gbdev.io/game/deadeus/deadeus.gb",
            "runtime": "couchmix-libretro", "adapter": "libretro-gb", "runtime_label": "GB",
            "ready_to_run": True, "needs_data": False,
        }]
        c.on_sup({"reply_to": "catalog_list", "ok": True, "catalog": "homebrew_hub", "games": hh_games})
        self.assertEqual(c.catalog_view()["games"][0]["badge"], "GB")

        c.press("rb", "pad")
        self.assertEqual(c.catalog_view()["tab"], "tic80_surf")
        self.assertEqual(sup.last("catalog_list")["catalog"], "tic80_surf")
        tic_games = [{
            "catalog": "tic80_surf", "item_id": "cart-42", "id": "tc00112233445566",
            "title": "Tiny Racer", "creator": "PixelWiz",
            "description": "Retro micro racer.",
            "page_url": "https://tic80.com/play?cart=42",
            "download_url": "https://tic80.com/cart/42/cart.tic",
            "runtime": "couchmix-tic80", "adapter": "tic80", "runtime_label": "TIC-80",
            "ready_to_run": True, "needs_data": False,
        }]
        c.on_sup({"reply_to": "catalog_list", "ok": True, "catalog": "tic80_surf", "games": tic_games})
        self.assertEqual(c.catalog_view()["games"][0]["badge"], "TIC-80")

        # Up onto tab bar -> Left switches back to homebrew_hub -> Down back to grid
        c.press("up", "pad")
        self.assertTrue(c.catalog_view()["tabs_focused"])
        c.press("left", "pad")
        self.assertEqual(c.catalog_view()["tab"], "homebrew_hub")
        c.press("down", "pad")
        self.assertFalse(c.catalog_view()["tabs_focused"])

        # Preview Homebrew Hub game on GamePage
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "game")
        self.assertEqual(sup.last("catalog_game_info"), {
            "cmd": "catalog_game_info", "catalog": "homebrew_hub", "item_id": "deadeus",
        })
        c.on_sup({"reply_to": "catalog_game_info", "ok": True, "game": hh_games[0]})
        pv = c.page_view()
        ps = c.page_status_view()
        self.assertEqual(pv["name"], "Deadeus")
        self.assertIn({"label": "Source", "value": "Homebrew Hub"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "GB"}, pv["facts"])
        self.assertIn("Horror adventure for Game Boy.", pv["notes"])
        self.assertEqual(pv["actions"], ["Download"])
        self.assertEqual(ps["status"], "Ready to run (GB).")

        # Background library_changed / stale no_such_game must not dismiss catalog_preview
        sup.sent.clear()
        c.on_sup({"event": "library_changed"})
        self.assertIsNone(sup.last("game"))
        c.on_sup({"reply_to": "game", "ok": False, "error": "no_such_game", "id": "hh00112233445566"})
        self.assertEqual(c.screen, "game")

        # Press A on Download -> sends catalog_add
        c.press("confirm", "pad")
        add_cmd = sup.last("catalog_add")
        self.assertIsNotNone(add_cmd)
        self.assertEqual(add_cmd["catalog"], "homebrew_hub")
        self.assertEqual(add_cmd["item_id"], "deadeus")

        # Supervisor accepts catalog_add and starts download
        c.on_sup({"reply_to": "catalog_add", "ok": True, "id": "hh00112233445566",
                  "started": True, "duplicate": False, "needs_data": False})
        self.assertIsNone(c.catalog_preview)
        self.assertEqual(sup.last("game"), {"cmd": "game", "id": "hh00112233445566"})

    def test_lan_drop_qr_events_and_cleanup(self):
        c, sup, _ = self.make_console()
        c.open_lan_drop(back_to="all")
        self.assertEqual(c.screen, "landrop")
        self.assertTrue(c.landrop_view()["starting"])
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start", "target_game_id": None})

        # Server starts and returns URL
        url = "http://192.168.1.42:49152/drop/abc123tokenXYZ"
        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": url, "token_hint": "abc1", "port": 49152,
            "target_game_id": None, "target_name": "", "required_files": [],
            "byod_instructions": "", "drops": [],
        })
        lv = c.landrop_view()
        self.assertTrue(lv["active"])
        self.assertEqual(lv["url"], url)
        self.assertGreaterEqual(lv["qr"]["size"], 21)
        self.assertEqual(lv["drops"], [])
        json.dumps(lv)

        # Broadcast event arrives with a dropped Genesis ROM and Godot 4 PCK
        sup.sent.clear()
        c.on_sup({
            "event": "lan_drop", "active": True, "url": url,
            "target_game_id": None, "target_name": "", "required_files": [],
            "byod_instructions": "",
            "drops": [
                {"id": "ld1", "filename": "sonic.md", "title": "Sonic",
                 "runtime": "couchmix-libretro", "adapter": "libretro-genesis", "status": "installed"},
                {"id": "ld2", "filename": "demo.pck", "title": "Godot Demo",
                 "runtime": "couchmix-godot", "adapter": "godot-4", "status": "installed"},
            ],
        })
        lv = c.landrop_view()
        self.assertEqual(len(lv["drops"]), 2)
        self.assertEqual(lv["drops"][0]["badge"], "Genesis")
        self.assertEqual(lv["drops"][0]["tone"], "ok")
        self.assertEqual(lv["drops"][1]["badge"], "Godot 4")
        self.assertIn("library", sup.cmds())

        # Leaving via Home stops LAN Drop server
        sup.sent.clear()
        c.press("home", "pad")
        self.assertEqual(c.screen, "home")
        self.assertEqual(sup.last("lan_drop_stop"), {"cmd": "lan_drop_stop"})
        self.assertEqual(c.landrop_view(), {})

    def test_portmaster_needs_data_to_targeted_landrop_to_installed(self):
        gid = "pm99887766554433"
        byod_rec = {
            "id": gid, "name": "Celeste", "state": "needs_data",
            "runtime": "couchmix-portmaster", "adapter": "portmaster",
            "byod_missing": ["Celeste.exe", "Content/"],
            "byod_instructions": "Drop Celeste.exe and Content/ from your Linux/Itch copy.",
            "source": {
                "kind": "portmaster", "slug": "celeste",
                "ready_to_run": False, "required_files": ["Celeste.exe", "Content/"],
                "byod_instructions": "Drop Celeste.exe and Content/ from your Linux/Itch copy.",
            },
        }
        c, sup, _ = self.make_console(games=[byod_rec])

        # Home tile shows friendly badge and pressing A opens GamePage
        tile = c.tile(*c.row_items()[0])
        self.assertEqual(tile["badge"], "Needs game files")
        c.press("confirm", "pad")
        self.assertEqual((c.screen, c.page), ("game", gid))
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(byod_rec)})

        pv = c.page_view()
        ps = c.page_status_view()
        self.assertEqual(ps["status"], "Needs game files")
        self.assertEqual(pv["actions"][0], "Drop game files")
        self.assertIn({"label": "Source", "value": "PortMaster"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "PortMaster"}, pv["facts"])
        self.assertTrue(any("Celeste.exe" in n for n in pv["notes"]))

        # Pressing A on "Drop game files" opens targeted LanDrop
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(c.screen, "landrop")
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start", "target_game_id": gid})
        self.assertEqual(c.landrop_view()["target_name"], "Celeste")
        self.assertEqual(c.landrop_view()["required_files"], ["Celeste.exe", "Content/"])

        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": "http://192.168.1.42:50000/drop/byodtoken", "port": 50000,
            "target_game_id": gid, "target_name": "Celeste",
            "required_files": ["Celeste.exe", "Content/"],
            "byod_instructions": byod_rec["byod_instructions"],
            "drops": [],
        })
        self.assertGreaterEqual(c.landrop_view()["qr"]["size"], 21)

        # User uploads assets; closing LanDrop stops server, returns to GamePage, and refreshes
        sup.sent.clear()
        c.press("back", "pad")
        self.assertEqual(c.screen, "game")
        self.assertEqual(sup.last("lan_drop_stop"), {"cmd": "lan_drop_stop"})
        self.assertEqual(sup.last("game"), {"cmd": "game", "id": gid})

        # Supervisor reports installed state -> GamePage updates to Ready to play + Play action
        installed_rec = {**byod_rec, "state": "installed", "byod_missing": []}
        c.on_sup({"reply_to": "game", "ok": True, "game": installed_rec})
        self.assertEqual(c.page_status_view()["status"], "Ready to play.")
        self.assertEqual(c.page_view()["actions"][0], "Play")

    def test_backend_exposes_catalog_and_landrop_views(self):
        self.assertIn("catalog", launcher_backend.Backend.VIEWS)
        self.assertIn("landrop", launcher_backend.Backend.VIEWS)
        self.assertTrue(hasattr(launcher_backend.Backend, "catalog"))
        self.assertTrue(hasattr(launcher_backend.Backend, "catalogChanged"))
        self.assertTrue(hasattr(launcher_backend.Backend, "landrop"))
        self.assertTrue(hasattr(launcher_backend.Backend, "landropChanged"))

    def test_needs_data_page_view_filters_unset_facts(self):
        gid = "pm11223344556677"
        byod_rec = {
            "id": gid, "name": "Celeste", "state": "needs_data",
            "runtime": "couchmix-portmaster", "adapter": "portmaster",
            "creator": None, "version": None, "players": None, "size": None,
            "manifest": {},
            "byod_missing": ["Celeste.exe", "Content/"],
            "byod_instructions": "Drop Celeste.exe and Content/.",
            "source": {"kind": "portmaster", "slug": "celeste"},
        }
        c, _, _ = self.make_console(games=[byod_rec])
        c.open_game(gid)
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(byod_rec)})
        pv = c.page_view()
        fact_values = [f["value"] for f in pv["facts"]]
        fact_labels = [f["label"] for f in pv["facts"]]
        self.assertIn({"label": "Source", "value": "PortMaster"}, pv["facts"])
        self.assertIn({"label": "Runtime", "value": "PortMaster"}, pv["facts"])
        for bad in ("None", "", library_ui.NOT_PROVIDED, library_ui.NOT_KNOWN):
            self.assertNotIn(bad, fact_values)
        for unset_label in ("Creator", "Played", "Last played", "Version", "Size", "Players", "Save data", "Address"):
            self.assertNotIn(unset_label, fact_labels)
        self.assertTrue(any("Required files: Celeste.exe, Content/" in n for n in pv["notes"]))

    def test_needs_data_terminal_download_state(self):
        gid = "pm55667788990011"
        rec = {
            "id": gid, "name": "Celeste", "state": "downloading",
            "runtime": "couchmix-portmaster", "adapter": "portmaster",
        }
        self.assertEqual(library_ui.state_of(rec, {"state": "needs_data"}), "needs_data")
        self.assertEqual(library_ui.row_status({"state": "needs_data"}), ("Needs game files", "busy"))
        self.assertEqual(library_ui.status({"state": "needs_data"})[:2], ("busy", "Needs game files."))

        c, sup, _ = self.make_console(games=[rec])
        c.on_sup({"event": "download", "id": gid, "state": "downloading", "got": 100, "total": 200})
        sup.sent.clear()
        c.on_sup({"event": "download", "id": gid, "state": "needs_data"})

        self.assertEqual(library_ui.state_of(c.game_rec(gid), c.downloads.get(gid)), "needs_data")
        self.assertEqual(c.tile(*c.row_items()[0])["badge"], "Needs game files")
        self.assertEqual(c.next_toast(), "Celeste needs game files.")
        self.assertIn("library", sup.cmds())

    def test_lan_drop_reason_accepted_and_byod_file_progress(self):
        gid = "pm22334455667788"
        byod_rec = {
            "id": gid, "name": "Celeste", "state": "needs_data",
            "runtime": "couchmix-portmaster", "adapter": "portmaster",
            "byod_missing": ["Celeste.exe", "Content/"],
            "byod_instructions": "Upload Celeste.exe and Content/.",
            "source": {
                "kind": "portmaster", "slug": "celeste",
                "required_files": ["Celeste.exe", "Content/"],
                "byod_instructions": "Upload Celeste.exe and Content/.",
            },
        }
        c, _, _ = self.make_console(games=[byod_rec])

        # General mode: accepted -> ok tone, rejection reason surfaces on TV
        c.open_lan_drop(back_to="all")
        url = "http://192.168.1.42:49200/drop/tok123"
        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": url, "port": 49200, "target_game_id": None, "target_name": "",
            "required_files": [], "present_files": [], "missing_files": [],
            "byod_instructions": "", "drops": [],
        })
        c.on_sup({
            "event": "lan_drop", "active": True, "url": url,
            "target_game_id": None, "target_name": "",
            "required_files": [], "present_files": [], "missing_files": [],
            "drops": [
                {"id": "d1", "filename": "cart.tic", "title": "Tiny Cart",
                 "runtime": "couchmix-tic80", "adapter": "tic80", "status": "accepted"},
                {"id": "d2", "filename": "notes.txt", "title": "notes.txt",
                 "supported": False, "status": "unsupported", "reason": "Unrecognized file type"},
                {"id": "d3", "filename": "broken.zip", "title": "broken.zip",
                 "status": "error", "reason": "Corrupt archive"},
            ],
        })
        lv = c.landrop_view()
        self.assertEqual(lv["drops"][0]["tone"], "ok")
        self.assertEqual(lv["drops"][0]["status"], "accepted")
        self.assertEqual(lv["drops"][1]["tone"], "bad")
        self.assertEqual(lv["drops"][1]["status"], "Unrecognized file type")
        self.assertEqual(lv["drops"][2]["tone"], "bad")
        self.assertEqual(lv["drops"][2]["status"], "Corrupt archive")
        c.close_lan_drop()

        # Targeted BYOD mode: present_files / missing_files update across drops & status
        c.open_lan_drop(back_to="game", target_game_id=gid)
        lv = c.landrop_view()
        self.assertEqual(lv["required_files"], ["Celeste.exe", "Content/"])
        self.assertEqual(lv["present_files"], [])
        self.assertEqual(lv["missing_files"], ["Celeste.exe", "Content/"])
        self.assertFalse(lv["all_files_received"])

        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": "http://192.168.1.42:49201/drop/byod123", "port": 49201,
            "target_game_id": gid, "target_name": "Celeste",
            "required_files": ["Celeste.exe", "Content/"],
            "present_files": [], "missing_files": ["Celeste.exe", "Content/"],
            "byod_instructions": byod_rec["byod_instructions"],
            "drops": [],
        })
        self.assertFalse(c.landrop_view()["all_files_received"])

        # First file arrives
        c.on_sup({
            "event": "lan_drop", "active": True,
            "url": "http://192.168.1.42:49201/drop/byod123",
            "target_game_id": gid, "target_name": "Celeste",
            "required_files": ["Celeste.exe", "Content/"],
            "present_files": ["Celeste.exe"], "missing_files": ["Content/"],
            "drops": [{"filename": "Celeste.exe", "title": "Celeste.exe", "status": "received"}],
        })
        lv = c.landrop_view()
        self.assertEqual(lv["present_files"], ["Celeste.exe"])
        self.assertEqual(lv["missing_files"], ["Content/"])
        self.assertFalse(lv["all_files_received"])

        # Final file arrives via lan_drop_status
        c.on_sup({
            "reply_to": "lan_drop_status", "ok": True, "active": True,
            "url": "http://192.168.1.42:49201/drop/byod123",
            "target_game_id": gid, "target_name": "Celeste",
            "required_files": ["Celeste.exe", "Content/"],
            "present_files": ["Celeste.exe", "Content/"], "missing_files": [],
            "drops": [
                {"filename": "Celeste.exe", "title": "Celeste.exe", "status": "received"},
                {"filename": "Content.zip", "title": "Content.zip", "status": "installed"},
            ],
        })
        lv = c.landrop_view()
        self.assertEqual(lv["present_files"], ["Celeste.exe", "Content/"])
        self.assertEqual(lv["missing_files"], [])
        self.assertTrue(lv["all_files_received"])
        json.dumps(lv)

    def test_needs_data_launch_rejection_reason(self):
        self.assertIn("needs_data", REASONS)
        self.assertNotEqual(REASONS["needs_data"], "needs_data")
        gid = "pm33445566778899"
        c, _, _ = self.make_console(games=[{"id": gid, "name": "Celeste", "state": "needs_data"}])
        c.on_sup({
            "event": "rejected", "game": gid, "reason": "needs_data",
            "detail": "Missing required game files: Celeste.exe",
        })
        toast = c.next_toast()
        self.assertIsNotNone(toast)
        self.assertIn(REASONS["needs_data"], toast)
        self.assertIn("Celeste.exe", toast)

    def test_lan_drop_idle_timeout_restart(self):
        c, sup, _ = self.make_console()
        c.open_lan_drop(back_to="all")
        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": "http://192.168.1.42:49210/drop/tokidle", "port": 49210,
            "target_game_id": None, "target_name": "", "required_files": [],
            "byod_instructions": "", "drops": [],
        })
        self.assertTrue(c.landrop_view()["active"])

        # Server stops after 15-minute idle timeout (active=False, no error)
        c.on_sup({
            "event": "lan_drop", "active": False, "url": "",
            "target_game_id": None, "target_name": "", "required_files": [],
            "drops": [],
        })
        lv = c.landrop_view()
        self.assertFalse(lv["active"])
        self.assertFalse(lv["starting"])
        self.assertEqual(lv["error"], "")

        # Pressing A restarts the LAN Drop receiver
        sup.sent.clear()
        c.press("confirm", "pad")
        self.assertEqual(sup.last("lan_drop_start"), {"cmd": "lan_drop_start", "target_game_id": None})
        self.assertTrue(c.landrop_view()["starting"])

    def test_lan_drop_auth_mode_retroachievements_auto_closes(self):
        c, sup, _ = self.make_console()
        c.open_lan_drop(back_to="profile_menu", auth_mode="retroachievements")
        self.assertEqual(c.screen, "landrop")
        self.assertEqual(
            sup.last("lan_drop_start"),
            {"cmd": "lan_drop_start", "target_game_id": None, "auth_mode": "retroachievements"},
        )
        self.assertEqual(c.landrop_view()["auth_mode"], "retroachievements")

        c.on_sup({
            "reply_to": "lan_drop_start", "ok": True, "active": True,
            "url": "http://192.168.1.42:49215/drop/raauth123", "port": 49215,
            "auth_mode": "retroachievements", "drops": [],
        })
        lv = c.landrop_view()
        self.assertTrue(lv["active"])
        self.assertEqual(lv["auth_mode"], "retroachievements")
        self.assertGreaterEqual(lv["qr"]["size"], 21)

        # Phone submits RetroAchievements credentials -> ra_auth authorized auto-closes LanDrop to ProfileMenu
        sup.sent.clear()
        c.on_sup({
            "event": "ra_auth", "state": "authorized",
            "profile": "default", "username": "retrohero",
        })
        self.assertTrue(c.ra_acct["linked"])
        self.assertEqual(c.ra_acct["username"], "retrohero")
        self.assertEqual(c.screen, "home")
        self.assertEqual(sup.last("lan_drop_stop"), {"cmd": "lan_drop_stop"})
        pmv = c.pmenu_view()
        self.assertEqual(pmv["section"], 1)
        self.assertTrue(pmv["inside"])
        self.assertEqual(pmv["linkedRow"], 1)


if __name__ == "__main__":
    unittest.main()
