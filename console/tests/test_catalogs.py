"""Offline unit tests for Milestone 023 catalog clients and itch.io classifier.

Exercises:
  - HomebrewHubClient (live mock HTTP server, TTL cache, force refresh,
    content-type/size-cap safety, category filtering, offline seed fallback).
  - Tic80SurfClient (JSON and HTML live mock HTTP servers, TTL cache,
    safety caps, category filtering, offline seed fallback).
  - PortMasterClient (real ports.json schema, arch filtering, BYOD seed
    merging, TTL cache, offline seed fallback covering Ready-to-Run + BYOD).
  - portmaster.check_byod_assets (case-insensitive matching, symlink rejection,
    directory symlink rejection, '..' and absolute path traversal rejection).
  - itch.classify_upload & select_best_upload extensions (Genesis, Arcade,
    Ruffle Flash + gamepad warning, Godot .pck + .pck.zip + Godot desktop zips,
    PICO-8 refusal, README/.md guards, and desktop zip precedence).
"""

import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import homebrew_hub, itch, portmaster, tic80_surf, urls  # noqa: E402

REQUIRED_ITEM_KEYS = frozenset((
    "catalog",
    "item_id",
    "id",
    "canonical_id",
    "title",
    "creator",
    "description",
    "cover_url",
    "page_url",
    "download_url",
    "filename",
    "runtime",
    "adapter",
    "runtime_label",
    "players",
    "ready_to_run",
    "needs_data",
    "byod_instructions",
    "required_files",
    "tags",
    "updated_at",
))


class _MockCatalogServer:
    """Configurable local loopback HTTP server for catalog client tests."""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.requests = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parent.requests.append(self.path)
                status, ctype, body = parent.handler_fn(self.path)
                if isinstance(body, (dict, list)):
                    raw = json.dumps(body).encode("utf-8")
                elif isinstance(body, str):
                    raw = body.encode("utf-8")
                else:
                    raw = body
                self.send_response(status)
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

            def log_message(self, fmt, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class _SchemaMixin:
    def assertValidCatalogItem(self, item, expected_catalog, expected_prefix):
        self.assertIsInstance(item, dict)
        self.assertTrue(REQUIRED_ITEM_KEYS.issubset(item.keys()), f"missing keys: {REQUIRED_ITEM_KEYS - set(item)}")
        self.assertEqual(item["catalog"], expected_catalog)
        self.assertTrue(item["item_id"])
        self.assertTrue(item["canonical_id"].startswith(expected_prefix), item["canonical_id"])
        self.assertEqual(item["id"], urls.game_id(item["canonical_id"]))
        self.assertEqual(len(item["id"]), 16)
        self.assertTrue(item["title"])
        self.assertTrue(item["page_url"].startswith(("http://", "https://")))
        self.assertTrue(item["download_url"].startswith(("http://", "https://")))
        if item["cover_url"] is not None:
            self.assertTrue(item["cover_url"].startswith(("http://", "https://")))
        self.assertNotIn("..", item["filename"])
        self.assertNotIn("/", item["filename"])
        self.assertIsInstance(item["players"], int)
        self.assertGreaterEqual(item["players"], 1)
        self.assertIsInstance(item["ready_to_run"], bool)
        self.assertIsInstance(item["needs_data"], bool)
        self.assertEqual(item["ready_to_run"], not item["needs_data"])
        self.assertIsInstance(item["required_files"], list)
        self.assertIsInstance(item["tags"], list)


class HomebrewHubTests(unittest.TestCase, _SchemaMixin):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-hh-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_offline_seed_fallback_and_categories(self):
        client = homebrew_hub.HomebrewHubClient(
            api_base="http://127.0.0.1:1/api",
            allow_private=True,
            timeout=1.0,
        )
        games = client.list_games()
        self.assertGreaterEqual(len(games), 10)
        slugs = {g["item_id"] for g in games}
        for expected in ("tobu-tobu-girl-deluxe", "unearthed", "apotris", "deadeus", "2048-gb"):
            self.assertIn(expected, slugs)
        for g in games:
            self.assertValidCatalogItem(g, "homebrew_hub", "hh://")
            self.assertEqual(g["runtime"], "couchmix-libretro")
            self.assertIn(g["adapter"], ("libretro-gb", "libretro-gbc", "libretro-gba"))
            self.assertTrue(g["ready_to_run"])

        gba_only = client.list_games(category="gba")
        self.assertTrue(gba_only)
        self.assertTrue(all(g["adapter"] == "libretro-gba" for g in gba_only))

        gbc_only = client.list_games(category="gbc")
        self.assertTrue(gbc_only)
        self.assertTrue(all(g["adapter"] == "libretro-gbc" for g in gbc_only))

        one = client.get_game("apotris")
        self.assertEqual(one["title"], "Apotris")
        self.assertEqual(one["canonical_id"], "hh://apotris")

        with self.assertRaises(KeyError):
            client.get_game("does-not-exist-xyz")
        with self.assertRaises(KeyError):
            client.get_game("../../etc/passwd")

    def test_live_server_ttl_cache_force_and_safety(self):
        mode = {"state": "ok"}

        def handle(path):
            u = urllib.parse.urlsplit(path)
            if mode["state"] == "html":
                return 200, "text/html", "<html>blocked</html>"
            if mode["state"] == "oversize":
                return 200, "application/json", b" " * (homebrew_hub.MAX_RESPONSE_BYTES + 16)
            if u.path == "/api/search":
                return 200, "application/json", {
                    "entries": [
                        {
                            "slug": "micro-racer-gba",
                            "title": "Micro Racer GBA",
                            "developer": "PixelTeam",
                            "platform": "GBA",
                            "description": "Fast Mode-7 racer.",
                            "files": [{"default": True, "filename": "micro-racer.gba", "playable": True}],
                            "screenshots": ["shot.png"],
                            "tags": ["Racing", "Arcade"],
                            "date": "2026-05-01",
                        },
                        {
                            "slug": "ignored-nes",
                            "title": "Unsupported NES Platform",
                            "platform": "NES",
                            "rom": "game.nes",
                        },
                    ]
                }
            if u.path == "/api/entry/micro-racer-gba.json":
                return 200, "application/json", {
                    "slug": "micro-racer-gba",
                    "title": "Micro Racer GBA",
                    "developer": "PixelTeam",
                    "platform": "GBA",
                    "rom": "micro-racer.gba",
                }
            return 404, "application/json", {"error": "not found"}

        srv = _MockCatalogServer(handle)
        self.addCleanup(srv.close)

        cache_path = os.path.join(self.tmp, "hh-cache.json")
        client = homebrew_hub.HomebrewHubClient(
            api_base=f"{srv.base}/api",
            allow_private=True,
            cache_path=cache_path,
            ttl_s=60.0,
        )

        # First call fetches live and ignores non-GB/GBC/GBA platform
        games = client.list_games()
        self.assertEqual(len(games), 1)
        self.assertValidCatalogItem(games[0], "homebrew_hub", "hh://")
        self.assertEqual(games[0]["item_id"], "micro-racer-gba")
        self.assertEqual(games[0]["adapter"], "libretro-gba")
        self.assertEqual(games[0]["runtime_label"], "GBA")
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(stat.S_IMODE(os.stat(cache_path).st_mode), 0o600)

        # Second call hits TTL cache (no new HTTP request)
        games_cached = client.list_games()
        self.assertEqual(len(games_cached), 1)
        self.assertEqual(len(srv.requests), 1)

        # force=True bypasses cache
        client.list_games(force=True)
        self.assertEqual(len(srv.requests), 2)

        # Direct get_game with force=True hits /api/entry/<slug>.json
        one = client.get_game("micro-racer-gba", force=True)
        self.assertEqual(one["title"], "Micro Racer GBA")
        self.assertEqual(len(srv.requests), 3)

        # Short TTL expiry triggers refetch
        short_client = homebrew_hub.HomebrewHubClient(
            api_base=f"{srv.base}/api",
            allow_private=True,
            ttl_s=0.05,
        )
        before = len(srv.requests)
        short_client.list_games()
        self.assertEqual(len(srv.requests), before + 1)
        time.sleep(0.08)
        short_client.list_games()
        self.assertEqual(len(srv.requests), before + 2)

        # Bad content-type or oversized response safely falls back to seeds
        mode["state"] = "html"
        fresh = homebrew_hub.HomebrewHubClient(api_base=f"{srv.base}/api", allow_private=True)
        self.assertGreaterEqual(len(fresh.list_games()), 10)

        mode["state"] = "oversize"
        fresh2 = homebrew_hub.HomebrewHubClient(api_base=f"{srv.base}/api", allow_private=True)
        self.assertGreaterEqual(len(fresh2.list_games()), 10)


class Tic80SurfTests(unittest.TestCase, _SchemaMixin):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-tic-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_offline_seed_fallback_and_categories(self):
        client = tic80_surf.Tic80SurfClient(
            base_url="http://127.0.0.1:1",
            allow_private=True,
            timeout=1.0,
        )
        games = client.list_games()
        self.assertGreaterEqual(len(games), 10)
        for g in games:
            self.assertValidCatalogItem(g, "tic80_surf", "tic80://")
            self.assertEqual(g["runtime"], "couchmix-tic80")
            self.assertEqual(g["adapter"], "tic80")
            self.assertEqual(g["runtime_label"], "TIC-80")
            self.assertTrue(g["filename"].endswith(".tic"))

        puzzles = client.list_games(category="puzzle")
        self.assertTrue(puzzles)
        self.assertTrue(all("puzzle" in g["tags"] for g in puzzles))

        one = client.get_game(games[0]["item_id"])
        self.assertEqual(one["id"], games[0]["id"])
        with self.assertRaises(KeyError):
            client.get_game("nonexistent-cart-999999")

    def test_live_json_and_html_parsing_with_ttl_cache(self):
        mode = {"kind": "json"}

        def handle(path):
            if mode["kind"] == "json":
                return 200, "application/json", {
                    "carts": [
                        {
                            "id": "5555",
                            "title": "Laser Drift 80",
                            "author": "synthdev",
                            "description": "Neon drift racer.",
                            "hash": "abc123def456",
                            "filename": "laser-drift.tic",
                            "players": 2,
                            "tags": ["racing", "arcade"],
                        }
                    ]
                }
            if mode["kind"] == "html":
                return 200, "text/html; charset=utf-8", (
                    '<html><body>'
                    '<a href="/play?cart=7777"><span>Crystal Cavern</span></a>'
                    '<a href="/play?cart=8888">Moon Hopper</a>'
                    '</body></html>'
                )
            return 200, "application/zip", b"PK\x03\x04not-a-catalog"

        srv = _MockCatalogServer(handle)
        self.addCleanup(srv.close)

        client = tic80_surf.Tic80SurfClient(
            base_url=srv.base,
            allow_private=True,
            cache_path=os.path.join(self.tmp, "tic-cache.json"),
            ttl_s=60.0,
        )
        games = client.list_games()
        self.assertEqual(len(games), 1)
        self.assertValidCatalogItem(games[0], "tic80_surf", "tic80://")
        self.assertEqual(games[0]["canonical_id"], "tic80://5555")
        self.assertEqual(games[0]["players"], 2)
        self.assertIn("/cart/abc123def456/laser-drift.tic", games[0]["download_url"])
        self.assertEqual(len(srv.requests), 1)

        # Cached hit
        self.assertEqual(len(client.list_games()), 1)
        self.assertEqual(len(srv.requests), 1)

        # Switch server to HTML and force refresh
        mode["kind"] = "html"
        html_games = client.list_games(force=True)
        self.assertEqual(len(srv.requests), 2)
        self.assertEqual([g["item_id"] for g in html_games], ["7777", "8888"])
        self.assertEqual(html_games[0]["title"], "Crystal Cavern")
        for g in html_games:
            self.assertValidCatalogItem(g, "tic80_surf", "tic80://")

        # Unexpected binary content-type falls back cleanly to seeds (no crash)
        mode["kind"] = "binary"
        fresh = tic80_surf.Tic80SurfClient(base_url=srv.base, allow_private=True)
        self.assertGreaterEqual(len(fresh.list_games()), 10)


class PortMasterTests(unittest.TestCase, _SchemaMixin):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-pm-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_offline_seed_fallback_ready_and_byod(self):
        client = portmaster.PortMasterClient(
            manifest_url="http://127.0.0.1:1/ports.json",
            allow_private=True,
            timeout=1.0,
        )
        games = client.list_games()
        self.assertGreaterEqual(len(games), 12)
        by_slug = {g["item_id"]: g for g in games}

        for rtr_slug in ("hydracastlelabyrinth", "spelunky", "cavestory", "supertuxkart",
                         "opentyrian", "mindustry", "wesnoth"):
            self.assertIn(rtr_slug, by_slug)
            g = by_slug[rtr_slug]
            self.assertValidCatalogItem(g, "portmaster", "portmaster://")
            self.assertTrue(g["ready_to_run"])
            self.assertFalse(g["needs_data"])
            self.assertEqual(g["runtime"], "couchmix-portmaster")
            self.assertEqual(g["adapter"], "portmaster")
            self.assertEqual(g["runtime_label"], "PortMaster")

        for byod_slug in ("stardewvalley", "celeste", "balatro", "shovelknight", "undertale", "tmntsr"):
            self.assertIn(byod_slug, by_slug)
            g = by_slug[byod_slug]
            self.assertValidCatalogItem(g, "portmaster", "portmaster://")
            self.assertFalse(g["ready_to_run"])
            self.assertTrue(g["needs_data"])
            self.assertTrue(g["byod_instructions"])
            self.assertTrue(g["required_files"])

        ready_list = client.list_games(category="ready")
        self.assertTrue(ready_list)
        self.assertTrue(all(g["ready_to_run"] for g in ready_list))

        byod_list = client.list_games(category="byod")
        self.assertTrue(byod_list)
        self.assertTrue(all(g["needs_data"] for g in byod_list))

        stardew = client.get_game("stardewvalley")
        self.assertEqual(stardew["canonical_id"], "portmaster://stardewvalley")
        with self.assertRaises(KeyError):
            client.get_game("not-a-real-port")

    def test_live_ports_json_parsing_arch_filter_and_ttl_cache(self):
        manifest = {
            "ports": {
                "spelunky.zip": {
                    "name": "spelunky.zip",
                    "attr": {
                        "title": "Spelunky Classic HD",
                        "porter": ["PortMaster"],
                        "desc": "Procedural cave platformer.",
                        "genres": ["roguelike", "platformer"],
                        "image": {"cover": "cover.png"},
                        "rtr": True,
                        "arch": ["aarch64"],
                    },
                    "source": {
                        "url": "https://example.org/releases/spelunky.zip",
                        "date_updated": "2026-03-01",
                    },
                },
                "stardewvalley.zip": {
                    "name": "stardewvalley.zip",
                    "attr": {
                        "title": "Stardew Valley",
                        "porter": ["JohnnyOnFlame", "kloptops"],
                        "desc": "Farming RPG.",
                        "inst": "Copy Linux compatibility files into gamedata/.",
                        "genres": ["rpg"],
                        "rtr": False,
                        "arch": ["aarch64"],
                    },
                    "source": {
                        "url": "https://example.org/releases/stardewvalley.zip",
                        "date_updated": "2026-03-02",
                    },
                },
                "x86only.zip": {
                    "name": "x86only.zip",
                    "attr": {
                        "title": "Unsupported x86 Port",
                        "rtr": True,
                        "arch": ["x86_64"],
                    },
                },
            }
        }

        srv = _MockCatalogServer(lambda _p: (200, "text/plain; charset=utf-8", manifest))
        self.addCleanup(srv.close)

        client = portmaster.PortMasterClient(
            manifest_url=f"{srv.base}/ports.json",
            allow_private=True,
            cache_path=os.path.join(self.tmp, "pm-cache.json"),
            ttl_s=60.0,
        )
        games = client.list_games()
        self.assertEqual([g["item_id"] for g in games], ["spelunky", "stardewvalley"])
        self.assertTrue(games[0]["ready_to_run"])
        self.assertTrue(games[1]["needs_data"])
        # Known BYOD required_files merged cleanly when upstream ports.json omits them
        self.assertIn("gamedata/Stardew Valley.dll", games[1]["required_files"])
        self.assertEqual(len(srv.requests), 1)

        # Cached hit
        self.assertEqual(len(client.list_games()), 2)
        self.assertEqual(len(srv.requests), 1)

        # force=True refetches
        client.list_games(force=True)
        self.assertEqual(len(srv.requests), 2)

    def test_check_byod_assets_case_insensitive_and_security(self):
        payload = os.path.join(self.tmp, "payload")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(payload, "GameData", "Content", "XACT"))
        os.makedirs(outside)

        # Empty requirements -> ready
        self.assertEqual(portmaster.check_byod_assets(payload, []),
                         {"ready": True, "present": [], "missing": []})

        # Create one file with different casing
        dll_path = os.path.join(payload, "GameData", "STARDEW VALLEY.DLL")
        with open(dll_path, "wb") as f:
            f.write(b"MZ")

        reqs = [
            "gamedata/Stardew Valley.dll",
            "gamedata/Content/XACT/Wave Bank.xwb",
        ]
        partial = portmaster.check_byod_assets(payload, reqs)
        self.assertFalse(partial["ready"])
        self.assertEqual(partial["present"], ["gamedata/Stardew Valley.dll"])
        self.assertEqual(partial["missing"], ["gamedata/Content/XACT/Wave Bank.xwb"])

        # Add second file -> ready!
        xwb_path = os.path.join(payload, "GameData", "Content", "XACT", "wave bank.xwb")
        with open(xwb_path, "wb") as f:
            f.write(b"WBND")
        done = portmaster.check_byod_assets(payload, reqs)
        self.assertTrue(done["ready"])
        self.assertEqual(done["present"], reqs)
        self.assertEqual(done["missing"], [])

        # Symlink file pointing outside MUST be rejected
        secret = os.path.join(outside, "secret.dat")
        with open(secret, "wb") as f:
            f.write(b"secret")
        os.symlink(secret, os.path.join(payload, "escape_file.dat"))
        res_sym_out = portmaster.check_byod_assets(payload, ["escape_file.dat"])
        self.assertFalse(res_sym_out["ready"])
        self.assertEqual(res_sym_out["missing"], ["escape_file.dat"])

        # Symlink file pointing inside payload MUST also be rejected
        os.symlink(dll_path, os.path.join(payload, "alias.dll"))
        res_sym_in = portmaster.check_byod_assets(payload, ["alias.dll"])
        self.assertFalse(res_sym_in["ready"])
        self.assertEqual(res_sym_in["missing"], ["alias.dll"])

        # Symlink directory component MUST be rejected
        os.symlink(outside, os.path.join(payload, "linked_dir"))
        res_sym_dir = portmaster.check_byod_assets(payload, ["linked_dir/secret.dat"])
        self.assertFalse(res_sym_dir["ready"])
        self.assertEqual(res_sym_dir["missing"], ["linked_dir/secret.dat"])

        # Symlink payload_dir itself MUST be rejected
        payload_link = os.path.join(self.tmp, "payload-link")
        os.symlink(payload, payload_link)
        res_root_link = portmaster.check_byod_assets(payload_link, ["gamedata/Stardew Valley.dll"])
        self.assertFalse(res_root_link["ready"])

        # Path traversal and absolute paths MUST be rejected
        for bad in ("../outside/secret.dat", "gamedata/../../outside/secret.dat", "/etc/passwd", r"gamedata\file.dll"):
            res_bad = portmaster.check_byod_assets(payload, [bad])
            self.assertFalse(res_bad["ready"], bad)
            self.assertEqual(res_bad["missing"], [bad])

        # Directory matching a required file name MUST NOT count as a file
        res_dir_as_file = portmaster.check_byod_assets(payload, ["gamedata/Content"])
        self.assertFalse(res_dir_as_file["ready"])


class ItchMilestone023ClassifierTests(unittest.TestCase):
    def test_genesis_roms_and_md_guards(self):
        for fn in ("xenocrisis.gen", "sonic-hack.smd"):
            c = itch.classify_upload({"id": 1, "filename": fn, "storage": "hosted"})
            self.assertTrue(c["playable"], c)
            self.assertEqual(c["runtime"], "couchmix-libretro")
            self.assertEqual(c["adapter"], "libretro-genesis")
            self.assertEqual(c["label"], "Genesis")
            self.assertEqual(c["priority"], 79)

        # Real-sized .md ROM upload -> playable as Genesis
        c_md_size = itch.classify_upload(
            {"id": 2, "filename": "tanglewood.md", "size": 2 * 1024 * 1024, "storage": "hosted"}
        )
        self.assertTrue(c_md_size["playable"], c_md_size)
        self.assertEqual(c_md_size["adapter"], "libretro-genesis")
        self.assertEqual(c_md_size["priority"], 79)

        # .md with explicit Genesis game metadata -> playable as Genesis
        c_md_tag = itch.classify_upload(
            {"id": 3, "filename": "demo.md", "storage": "hosted"},
            game={"title": "Demo", "tags": [{"name": "sega-genesis"}]},
        )
        self.assertTrue(c_md_tag["playable"], c_md_tag)
        self.assertEqual(c_md_tag["adapter"], "libretro-genesis")

        # Documentation .md files are ALWAYS rejected even if large or tagged Genesis
        for doc_fn in ("README.md", "CHANGELOG.md", "manual.md", "LICENSE.md"):
            c_doc = itch.classify_upload(
                {"id": 4, "filename": doc_fn, "size": 512 * 1024, "storage": "hosted"},
                game={"tags": [{"name": "sega-genesis"}]},
            )
            self.assertFalse(c_doc["playable"], (doc_fn, c_doc))

        # Compound .gen.zip and untagged megadrive zip
        c_gz = itch.classify_upload({"id": 5, "filename": "game.gen.zip", "storage": "hosted"})
        self.assertTrue(c_gz["playable"])
        self.assertEqual((c_gz["adapter"], c_gz["wrapped_zip"]), ("libretro-genesis", True))

        c_hint = itch.classify_upload({"id": 6, "filename": "tanglewood-megadrive.zip", "storage": "hosted"})
        self.assertTrue(c_hint["playable"])
        self.assertEqual((c_hint["adapter"], c_hint["wrapped_zip"]), ("libretro-genesis", True))

    def test_arcade_roms(self):
        c = itch.classify_upload({"id": 10, "filename": "shmups.fba", "storage": "hosted"})
        self.assertTrue(c["playable"])
        self.assertEqual((c["runtime"], c["adapter"], c["label"], c["priority"]),
                         ("couchmix-libretro", "libretro-arcade", "Arcade", 78))

        cz = itch.classify_upload({"id": 11, "filename": "shmups.fba.zip", "storage": "hosted"})
        self.assertTrue(cz["playable"])
        self.assertEqual((cz["adapter"], cz["wrapped_zip"], cz["priority"]), ("libretro-arcade", True, 76))

        ch = itch.classify_upload({"id": 12, "filename": "neogeo-homebrew.zip", "storage": "hosted"})
        self.assertTrue(ch["playable"])
        self.assertEqual((ch["adapter"], ch["wrapped_zip"]), ("libretro-arcade", True))

    def test_ruffle_flash_and_gamepad_warning(self):
        c_warn = itch.classify_upload(
            {"id": 20, "filename": "super-flash.swf", "storage": "hosted"},
            game={"title": "Super Flash"},
        )
        self.assertTrue(c_warn["playable"])
        self.assertEqual((c_warn["runtime"], c_warn["adapter"], c_warn["label"], c_warn["priority"]),
                         ("couchmix-ruffle", "ruffle-swf", "Flash", 72))
        self.assertTrue(c_warn["needs_gamepad_warning"])

        c_pad = itch.classify_upload(
            {"id": 21, "filename": "super-flash.swf.zip", "storage": "hosted"},
            game={"title": "Super Flash", "tags": [{"name": "gamepad"}]},
        )
        self.assertTrue(c_pad["playable"])
        self.assertEqual((c_pad["adapter"], c_pad["wrapped_zip"], c_pad["priority"]), ("ruffle-swf", True, 70))
        self.assertFalse(c_pad["needs_gamepad_warning"])

    def test_godot_pck_and_desktop_zip_extraction(self):
        # Direct .pck
        c_pck = itch.classify_upload({"id": 30, "filename": "game.pck", "storage": "hosted"})
        self.assertTrue(c_pck["playable"])
        self.assertEqual((c_pck["runtime"], c_pck["adapter"], c_pck["label"], c_pck["priority"]),
                         ("couchmix-godot", "godot-4", "Godot 4", 73))
        self.assertFalse(c_pck["wrapped_zip"])

        # Compound .pck.zip
        c_pck_zip = itch.classify_upload({"id": 31, "filename": "game.pck.zip", "storage": "hosted"})
        self.assertTrue(c_pck_zip["playable"])
        self.assertEqual((c_pck_zip["runtime"], c_pck_zip["adapter"], c_pck_zip["wrapped_zip"], c_pck_zip["godot_extract"]),
                         ("couchmix-godot", "godot-4", True, True))
        self.assertEqual(c_pck_zip["priority"], 71)

        # Godot-tagged desktop zip (filename hint) -> playable with godot_extract=True
        c_desk_fn = itch.classify_upload(
            {"id": 32, "filename": "star-jumper-godot-linux.zip", "p_linux": True, "storage": "hosted"}
        )
        self.assertTrue(c_desk_fn["playable"], c_desk_fn)
        self.assertEqual((c_desk_fn["runtime"], c_desk_fn["adapter"], c_desk_fn["wrapped_zip"], c_desk_fn["godot_extract"]),
                         ("couchmix-godot", "godot-4", True, True))

        # Godot-tagged desktop zip (game tag hint, Godot 3)
        c_desk_tag = itch.classify_upload(
            {"id": 33, "filename": "platformer-win64.zip", "p_windows": True, "storage": "hosted"},
            game={"title": "Platformer", "tags": [{"name": "godot3"}]},
        )
        self.assertTrue(c_desk_tag["playable"], c_desk_tag)
        self.assertEqual((c_desk_tag["runtime"], c_desk_tag["adapter"], c_desk_tag["label"], c_desk_tag["godot_extract"]),
                         ("couchmix-godot", "godot-3", "Godot 3", True))

        # Android Godot zip still rejected
        c_android = itch.classify_upload(
            {"id": 34, "filename": "game-godot-android.zip", "p_android": True, "storage": "hosted"}
        )
        self.assertFalse(c_android["playable"])

        # Non-Godot desktop zip still rejected
        c_win = itch.classify_upload(
            {"id": 35, "filename": "unity-game-win64.zip", "p_windows": True, "storage": "hosted"},
            game={"title": "Unity Game", "tags": [{"name": "unity"}]},
        )
        self.assertFalse(c_win["playable"])

        # Priority ordering: direct .pck beats Godot desktop zip
        best, _ = itch.select_best_upload([
            {"id": 32, "filename": "star-jumper-godot-linux.zip", "p_linux": True, "storage": "hosted"},
            {"id": 30, "filename": "star-jumper.pck", "storage": "hosted"},
        ])
        self.assertEqual(best["upload_id"], 30)

    def test_pico8_refusal_reason(self):
        expected_reason = "Raw PICO-8 cartridge (requires an HTML5 export on Couchmix)."
        for fn in ("celeste.p8", "celeste.p8.png", "celeste.p8.zip", "celeste.p8.png.zip"):
            c = itch.classify_upload({"id": 40, "filename": fn, "storage": "hosted"})
            self.assertFalse(c["playable"], (fn, c))
            self.assertEqual(c["reason"], expected_reason)


if __name__ == "__main__":
    unittest.main()
