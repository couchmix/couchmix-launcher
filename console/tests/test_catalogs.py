"""Offline unit tests for Milestone 024/025 catalog clients, itch.io classifier,
and ROM/disc/archive auto-identification accuracy.

Exercises:
  - HomebrewHubClient (hh3.gbdev.io API & static URLs with basepath & nested
    file/screenshot paths, dict/list/str developer shapes, TTL cache, force
    refresh, content-type/size-cap safety, category filtering, verified offline
    seed fallback).
  - Tic80SurfClient (real tic80.com /play/games/top `<div class="cart">` HTML
    fixture, 32-hex MD5 hash validation, real `/cart/<md5>/cart.tic` &
    `/cart/<md5>/cover.gif` URLs, hashless entry rejection, JSON fallback, TTL
    cache, safety caps, category filtering, verified offline seed fallback).
  - PortMasterClient (real ports.json schema, dynamic rtr/needs_data & inst /
    instmd BYOD instructions for ALL non-seed ports, shovel.knight slug, arch
    filtering, BYOD seed merging, TTL cache, offline seed fallback).
  - portmaster.check_byod_assets (case-insensitive matching, symlink rejection,
    directory symlink rejection, '..' and absolute path traversal rejection).
  - itch.classify_upload & select_best_upload (Genesis .gen/.smd/.md guards
    refusing large walkthrough.md and requiring Genesis/Mega Drive/Sega
    metadata, Arcade, Ruffle Flash + gamepad warning, strict Godot .pck /
    .pck.zip / godot-pck godot-4 classification without letting game text
    hijack Windows/Linux desktop zips or ROM zips, PICO-8 refusal).
  - identify.identify_file (loose .cue/.gdi/.m3u/.scummvm/.conf refusal, CHD
    v4/v5 metadata tag detection for Dreamcast CHGD vs PS1 CHT2/CDTR and
    refusal of Saturn/Sega CD/PS2/PSP/DVD, ISO9660 PVD & magic detection for
    PS1/Dreamcast vs PS2/PSP/GameCube/Wii/Saturn/Sega CD, Sega 32X refusal,
    real MAME/FBNeo arcade zip heuristic accepting Pac-Man/Galaga/SF2 while
    rejecting single Genesis .bin/ScummVM/Atari .a26, DOS MZ .exe zip vs
    Windows PE .exe zip, zipped disc track validation & Dreamcast .gdi/.cue
    routing).
"""

import io
import json
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import homebrew_hub, identify, itch, portmaster, tic80_surf, urls  # noqa: E402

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


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _make_iso_pvd(sys_id, *, raw_2352=False, extra_pvd=b"", udf=False, sec0=b""):
    pvd_off = 0x9318 if raw_2352 else 0x8000
    stride = 2352 if raw_2352 else 2048
    buf = bytearray(pvd_off + stride + 64)
    if sec0:
        off0 = 0x10 if raw_2352 else 0
        buf[off0: off0 + len(sec0)] = sec0
    buf[pvd_off: pvd_off + 6] = b"\x01CD001"
    raw_sys = sys_id.encode("ascii")[:32].ljust(32, b" ")
    buf[pvd_off + 0x08: pvd_off + 0x28] = raw_sys
    if extra_pvd:
        buf[pvd_off + 0x40: pvd_off + 0x40 + len(extra_pvd)] = extra_pvd
    if udf:
        buf[pvd_off + stride: pvd_off + stride + 6] = b"\x00BEA01"
    return bytes(buf)


def _make_chd_v5(meta_entries=(), *, compressors=b"cdlz\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00",
                 uncompressed_body=b""):
    """Build a valid synthetic CHD v5 binary image with linked metadata entries."""
    header_len = 124
    meta_start = header_len + len(uncompressed_body)
    meta_blob = bytearray()
    cur_off = meta_start
    for idx, (tag, payload) in enumerate(meta_entries):
        assert len(tag) == 4
        next_off = (cur_off + 16 + len(payload)) if (idx + 1 < len(meta_entries)) else 0
        plen = len(payload)
        mhdr = (
            tag
            + bytes([0, (plen >> 16) & 0xFF, (plen >> 8) & 0xFF, plen & 0xFF])
            + struct.pack(">Q", next_off)
        )
        meta_blob.extend(mhdr)
        meta_blob.extend(payload)
        cur_off += 16 + plen

    hdr = bytearray(header_len)
    hdr[0:8] = b"MComprHD"
    struct.pack_into(">II", hdr, 8, header_len, 5)
    hdr[0x10:0x20] = compressors[:16].ljust(16, b"\x00")
    struct.pack_into(">Q", hdr, 0x30, meta_start if meta_entries else 0)
    return bytes(hdr) + uncompressed_body + bytes(meta_blob)


def _make_chd_v4(meta_entries=(), *, compression=1):
    """Build a valid synthetic CHD v4 binary image with linked metadata entries."""
    header_len = 108
    meta_start = header_len
    meta_blob = bytearray()
    cur_off = meta_start
    for idx, (tag, payload) in enumerate(meta_entries):
        next_off = (cur_off + 16 + len(payload)) if (idx + 1 < len(meta_entries)) else 0
        plen = len(payload)
        mhdr = (
            tag
            + bytes([0, (plen >> 16) & 0xFF, (plen >> 8) & 0xFF, plen & 0xFF])
            + struct.pack(">Q", next_off)
        )
        meta_blob.extend(mhdr)
        meta_blob.extend(payload)
        cur_off += 16 + plen

    hdr = bytearray(header_len)
    hdr[0:8] = b"MComprHD"
    struct.pack_into(">II", hdr, 8, header_len, 4)
    struct.pack_into(">I", hdr, 0x14, compression)
    struct.pack_into(">Q", hdr, 0x24, meta_start if meta_entries else 0)
    return bytes(hdr) + bytes(meta_blob)


def _make_dos_mz_exe(size=256):
    buf = bytearray(size)
    buf[0:2] = b"MZ"
    struct.pack_into("<H", buf, 2, size % 512)
    struct.pack_into("<H", buf, 4, 1)
    struct.pack_into("<H", buf, 8, 2)  # 32-byte header (no PE pointer)
    return bytes(buf)


def _make_windows_pe_exe(pe_offset=0x80):
    buf = bytearray(pe_offset + 64)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_offset)
    buf[pe_offset: pe_offset + 4] = b"PE\x00\x00"
    return bytes(buf)


def _make_genesis_rom(magic=b"SEGA MEGA DRIVE ", title="SONIC HOMEBREW"):
    buf = bytearray(0x200)
    buf[0x100: 0x100 + len(magic)] = magic
    t = title.encode("ascii")[:48].ljust(48, b" ")
    buf[0x120:0x150] = t
    buf[0x150:0x180] = t
    return bytes(buf)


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

    def test_hh3_defaults_and_verified_seed_fallback(self):
        self.assertEqual(homebrew_hub.API_BASE_DEFAULT, "https://hh3.gbdev.io/api")
        self.assertEqual(homebrew_hub.STATIC_BASE_DEFAULT, "https://hh3.gbdev.io/static")

        client = homebrew_hub.HomebrewHubClient(
            api_base="http://127.0.0.1:1/api",
            allow_private=True,
            timeout=1.0,
        )
        games = client.list_games()
        self.assertEqual(len(games), 12)
        by_slug = {g["item_id"]: g for g in games}
        expected_slugs = (
            "xenocide21_orion-gb",
            "waternet",
            "skull-buster",
            "ryuha-studio_drakoko-gbc",
            "chagas12_dont-cross-the-bridge",
            "chagas12_augury",
            "dreadhollow-gbc",
            "precrna-rupa",
            "dicebits",
            "totp-gba",
            "no-rights-reserved",
            "dare-to-doku",
        )
        for slug in expected_slugs:
            self.assertIn(slug, by_slug)

        for g in games:
            self.assertValidCatalogItem(g, "homebrew_hub", "hh://")
            self.assertEqual(g["runtime"], "couchmix-libretro")
            self.assertIn(g["adapter"], ("libretro-gb", "libretro-gbc", "libretro-gba"))
            self.assertTrue(g["ready_to_run"])
            self.assertTrue(g["download_url"].startswith("https://hh3.gbdev.io/static/database-"))
            self.assertTrue(g["cover_url"].startswith("https://hh3.gbdev.io/static/database-"))

        # Verify nested file & screenshot paths are preserved in static URLs while filename stays basename
        orion = by_slug["xenocide21_orion-gb"]
        self.assertEqual(orion["title"], "Orion GB")
        self.assertEqual(orion["filename"], "orion-gb-v1.2.gb")
        self.assertEqual(
            orion["download_url"],
            "https://hh3.gbdev.io/static/database-gb/entries/xenocide21_orion-gb/files/orion-gb-v1.2.gb",
        )
        self.assertEqual(
            orion["cover_url"],
            "https://hh3.gbdev.io/static/database-gb/entries/xenocide21_orion-gb/screenshots/01.png",
        )

        dice = by_slug["dicebits"]
        self.assertEqual(dice["adapter"], "libretro-gba")
        self.assertEqual(
            dice["download_url"],
            "https://hh3.gbdev.io/static/database-gba/entries/dicebits/dicebits_gba_v132_demo.gba",
        )
        self.assertEqual(
            dice["cover_url"],
            "https://hh3.gbdev.io/static/database-gba/entries/dicebits/title.png",
        )

        gba_only = client.list_games(category="gba")
        self.assertEqual(len(gba_only), 4)
        self.assertTrue(all(g["adapter"] == "libretro-gba" for g in gba_only))

        gbc_only = client.list_games(category="gbc")
        self.assertEqual(len(gbc_only), 4)
        self.assertTrue(all(g["adapter"] == "libretro-gbc" for g in gbc_only))

        one = client.get_game("dicebits")
        self.assertEqual(one["title"], "DICEBITS")
        self.assertEqual(one["canonical_id"], "hh://dicebits")

        with self.assertRaises(KeyError):
            client.get_game("does-not-exist-xyz")
        with self.assertRaises(KeyError):
            client.get_game("../../etc/passwd")

    def test_live_hh3_schema_developer_types_ttl_cache_and_safety(self):
        mode = {"state": "ok"}

        def handle(path):
            u = urllib.parse.urlsplit(path)
            if mode["state"] == "html":
                return 200, "text/html", "<html>blocked</html>"
            if mode["state"] == "oversize":
                return 200, "application/json", b" " * (homebrew_hub.MAX_RESPONSE_BYTES + 16)
            if u.path == "/api/search":
                return 200, "application/json", {
                    "results": 3,
                    "entries": [
                        {
                            "slug": "xenocide21_orion-gb",
                            "title": "Orion GB",
                            "developer": {"name": "xenocide21", "username": "xenocide21"},
                            "platform": "GB",
                            "basepath": "database-gb",
                            "description": "Sci-fi GB homebrew.",
                            "files": [{"default": True, "filename": "files/orion-gb-v1.2.gb", "playable": True}],
                            "screenshots": ["screenshots/01.png"],
                            "tags": ["Action"],
                            "date": "2026-05-01",
                        },
                        {
                            "slug": "dicebits",
                            "title": "DICEBITS",
                            "developer": [{"name": "Team A"}, {"username": "dev_b"}],
                            "platform": "GBA",
                            "basepath": "database-gba",
                            "description": "Dice roguelike.",
                            "files": [{"default": True, "filename": "dicebits_gba_v132_demo.gba", "playable": True}],
                            "screenshots": ["title.png"],
                            "tags": ["Roguelike"],
                        },
                        {
                            "slug": "ignored-nes",
                            "title": "Unsupported NES Platform",
                            "platform": "NES",
                            "rom": "game.nes",
                        },
                    ],
                }
            if u.path == "/api/entry/dicebits.json":
                return 200, "application/json", {
                    "slug": "dicebits",
                    "title": "DICEBITS",
                    "developer": "PlainStringDev",
                    "platform": "GBA",
                    "basepath": "database-gba",
                    "files": [{"default": True, "filename": "dicebits_gba_v132_demo.gba"}],
                    "screenshots": ["title.png"],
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
        self.assertEqual(len(games), 2)
        for g in games:
            self.assertValidCatalogItem(g, "homebrew_hub", "hh://")
        self.assertEqual(games[0]["item_id"], "xenocide21_orion-gb")
        self.assertEqual(games[0]["creator"], "xenocide21")
        self.assertEqual(
            games[0]["download_url"],
            f"{srv.base}/static/database-gb/entries/xenocide21_orion-gb/files/orion-gb-v1.2.gb",
        )
        self.assertEqual(
            games[0]["cover_url"],
            f"{srv.base}/static/database-gb/entries/xenocide21_orion-gb/screenshots/01.png",
        )
        self.assertEqual(games[1]["item_id"], "dicebits")
        self.assertEqual(games[1]["creator"], "Team A, dev_b")
        self.assertEqual(games[1]["adapter"], "libretro-gba")
        self.assertEqual(
            games[1]["download_url"],
            f"{srv.base}/static/database-gba/entries/dicebits/dicebits_gba_v132_demo.gba",
        )
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(stat.S_IMODE(os.stat(cache_path).st_mode), 0o600)

        # Second call hits TTL cache (no new HTTP request)
        games_cached = client.list_games()
        self.assertEqual(len(games_cached), 2)
        self.assertEqual(len(srv.requests), 1)

        # force=True bypasses cache
        client.list_games(force=True)
        self.assertEqual(len(srv.requests), 2)

        # Direct get_game with force=True hits /api/entry/<slug>.json (str developer)
        one = client.get_game("dicebits", force=True)
        self.assertEqual(one["title"], "DICEBITS")
        self.assertEqual(one["creator"], "PlainStringDev")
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
        self.assertEqual(len(fresh.list_games()), 12)

        mode["state"] = "oversize"
        fresh2 = homebrew_hub.HomebrewHubClient(api_base=f"{srv.base}/api", allow_private=True)
        self.assertEqual(len(fresh2.list_games()), 12)


class Tic80SurfTests(unittest.TestCase, _SchemaMixin):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-tic-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_offline_seed_fallback_real_md5_hashes_and_categories(self):
        client = tic80_surf.Tic80SurfClient(
            base_url="http://127.0.0.1:1",
            allow_private=True,
            timeout=1.0,
        )
        games = client.list_games()
        self.assertGreaterEqual(len(games), 10)
        md5_url_re = re.compile(r"^https://tic80\.com/cart/[0-9a-f]{32}/cart\.tic$")
        cover_url_re = re.compile(r"^https://tic80\.com/cart/[0-9a-f]{32}/cover\.gif$")
        for g in games:
            self.assertValidCatalogItem(g, "tic80_surf", "tic80://")
            self.assertEqual(g["runtime"], "couchmix-tic80")
            self.assertEqual(g["adapter"], "tic80")
            self.assertEqual(g["runtime_label"], "TIC-80")
            self.assertTrue(g["filename"].endswith(".tic"))
            self.assertRegex(g["download_url"], md5_url_re)
            self.assertRegex(g["cover_url"], cover_url_re)

        panda = client.get_game("btco-8_bit_panda")
        self.assertEqual(panda["title"], "8 BIT PANDA")
        self.assertEqual(panda["creator"], "Bruno Oliveira")
        self.assertEqual(panda["page_url"], "https://tic80.com/dev/btco/8_bit_panda")
        self.assertEqual(
            panda["download_url"],
            "https://tic80.com/cart/b88b74e7a6f923251de764d89d6f3507/cart.tic",
        )
        self.assertEqual(
            panda["cover_url"],
            "https://tic80.com/cart/b88b74e7a6f923251de764d89d6f3507/cover.gif",
        )

        puzzles = client.list_games(category="puzzle")
        self.assertTrue(puzzles)
        self.assertTrue(all("puzzle" in g["tags"] for g in puzzles))

        with self.assertRaises(KeyError):
            client.get_game("nonexistent-cart-999999")

    def test_live_real_html_cart_blocks_and_hashless_rejection(self):
        real_html_fixture = (
            '<!doctype html><html><body><div class="carts">'
            '<div class="cart">'
            '  <a href="/dev/btco/8_bit_panda">'
            '    <img src="/cart/b88b74e7a6f923251de764d89d6f3507/cover.gif" width="240" height="136">'
            '  </a>'
            '  <div class="info">'
            '    <h2><a href="/dev/btco/8_bit_panda">8 BIT PANDA</a></h2>'
            '    <p>17 levels of classic panda platforming.</p>'
            '    <span class="author">by Bruno Oliveira</span>'
            '  </div>'
            '</div>'
            '<div class="cart">'
            '  <a href="/dev/superwaddledee/harderdelivery">'
            '    <img src="/cart/d00e434d28ec464bf98aa96a4d53cefe/cover.gif">'
            '  </a>'
            '  <h2>Harder Delivery</h2>'
            '  <p>Fast arcade courier game.</p>'
            '  <div>by <a href="/dev/superwaddledee">superwaddledee</a></div>'
            '</div>'
            '<div class="cart">'
            '  <a href="/play?cart=9999">Broken Hashless Cart</a>'
            '  <h2>No Hash Cart</h2>'
            '</div>'
            '</div></body></html>'
        )
        mode = {"kind": "html"}

        def handle(path):
            if mode["kind"] == "html":
                if path == "/play/games/top":
                    return 200, "text/html; charset=utf-8", real_html_fixture
                return 404, "text/plain", "not found"
            if mode["kind"] == "json":
                if path == "/play/games/top":
                    return 200, "application/json", {
                        "carts": [
                            {
                                "id": "5555",
                                "title": "Laser Drift 80",
                                "author": "synthdev",
                                "description": "Neon drift racer.",
                                "hash": "4fb4348371246d26e9eb7f30e89a444d",
                                "filename": "laser-drift.tic",
                                "players": 2,
                                "tags": ["racing", "arcade"],
                            },
                            {
                                "id": "6666",
                                "title": "Invalid Hashless Entry",
                                "filename": "no-hash.tic",
                            },
                        ]
                    }
                return 404, "text/plain", "not found"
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
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(srv.requests[0], "/play/games/top")
        # Hashless cart block is ignored; only the 2 carts with real 32-hex MD5 hashes are emitted
        self.assertEqual(len(games), 2)
        for g in games:
            self.assertValidCatalogItem(g, "tic80_surf", "tic80://")

        g0, g1 = games[0], games[1]
        self.assertEqual(g0["item_id"], "btco-8_bit_panda")
        self.assertEqual(g0["title"], "8 BIT PANDA")
        self.assertEqual(g0["creator"], "Bruno Oliveira")
        self.assertEqual(g0["description"], "17 levels of classic panda platforming.")
        self.assertEqual(g0["page_url"], f"{srv.base}/dev/btco/8_bit_panda")
        self.assertEqual(g0["download_url"], f"{srv.base}/cart/b88b74e7a6f923251de764d89d6f3507/cart.tic")
        self.assertEqual(g0["cover_url"], f"{srv.base}/cart/b88b74e7a6f923251de764d89d6f3507/cover.gif")

        self.assertEqual(g1["item_id"], "superwaddledee-harderdelivery")
        self.assertEqual(g1["title"], "Harder Delivery")
        self.assertEqual(g1["creator"], "superwaddledee")
        self.assertEqual(g1["download_url"], f"{srv.base}/cart/d00e434d28ec464bf98aa96a4d53cefe/cart.tic")

        # Cached hit (no new HTTP request)
        self.assertEqual(len(client.list_games()), 2)
        self.assertEqual(len(srv.requests), 1)

        # JSON mode: valid 32-hex MD5 accepted, hashless entry without explicit download_url rejected
        mode["kind"] = "json"
        json_games = client.list_games(force=True)
        self.assertEqual(len(json_games), 1)
        self.assertEqual(json_games[0]["item_id"], "5555")
        self.assertEqual(
            json_games[0]["download_url"],
            f"{srv.base}/cart/4fb4348371246d26e9eb7f30e89a444d/cart.tic",
        )

        # Direct _normalize_entry refuses hashless entry without explicit download_url
        self.assertIsNone(tic80_surf._normalize_entry({"id": "1001", "title": "Bad", "filename": "x.tic"}))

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

        for rtr_slug in ("hydra.castle.labyrinth", "spelunky", "cave.story", "supertuxkart",
                         "opentyrian", "mindustry", "wesnoth"):
            self.assertIn(rtr_slug, by_slug)
            g = by_slug[rtr_slug]
            self.assertValidCatalogItem(g, "portmaster", "portmaster://")
            self.assertTrue(g["ready_to_run"])
            self.assertFalse(g["needs_data"])
            self.assertEqual(g["runtime"], "couchmix-portmaster")
            self.assertEqual(g["adapter"], "portmaster")
            self.assertEqual(g["runtime_label"], "PortMaster")

        for byod_slug in ("stardewvalley", "celeste", "balatro", "shovel.knight", "undertale", "tmntsr"):
            self.assertIn(byod_slug, by_slug)
            g = by_slug[byod_slug]
            self.assertValidCatalogItem(g, "portmaster", "portmaster://")
            self.assertFalse(g["ready_to_run"])
            self.assertTrue(g["needs_data"])
            self.assertTrue(g["byod_instructions"])
            self.assertTrue(g["required_files"])

        self.assertNotIn("shovelknight", by_slug)
        self.assertEqual(by_slug["shovel.knight"]["filename"], "shovel.knight.zip")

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

    def test_live_ports_json_dynamic_rtr_false_byod_instructions_and_arch_filter(self):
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
                "hollowknight.zip": {
                    "name": "hollowknight.zip",
                    "attr": {
                        "title": "Hollow Knight",
                        "porter": ["PortMaster"],
                        "desc": "Metroidvania action adventure.",
                        "instmd": "Copy your Steam or GOG Hollow Knight data into gamedata/.",
                        "genres": ["action"],
                        "rtr": False,
                        "arch": ["aarch64"],
                    },
                    "source": {
                        "url": "https://example.org/releases/hollowknight.zip",
                        "date_updated": "2026-03-03",
                    },
                },
                "unlistedcommercial.zip": {
                    "name": "unlistedcommercial.zip",
                    "attr": {
                        "title": "Commercial Port No Inst",
                        "rtr": False,
                        "arch": ["aarch64"],
                    },
                    "source": {
                        "url": "https://example.org/releases/unlistedcommercial.zip",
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
        by_slug = {g["item_id"]: g for g in games}
        self.assertEqual(set(by_slug.keys()), {"spelunky", "stardewvalley", "hollowknight", "unlistedcommercial"})

        # RTR port
        self.assertTrue(by_slug["spelunky"]["ready_to_run"])
        self.assertFalse(by_slug["spelunky"]["needs_data"])

        # Known seed BYOD port
        self.assertFalse(by_slug["stardewvalley"]["ready_to_run"])
        self.assertTrue(by_slug["stardewvalley"]["needs_data"])
        self.assertIn("gamedata/Stardew Valley.dll", by_slug["stardewvalley"]["required_files"])

        # Non-seed live rtr=False port with instmd populates needs_data & byod_instructions dynamically
        hk = by_slug["hollowknight"]
        self.assertFalse(hk["ready_to_run"])
        self.assertTrue(hk["needs_data"])
        self.assertIn("Hollow Knight data", hk["byod_instructions"])

        # Non-seed live rtr=False port without inst/instmd still gets default byod_instructions
        uc = by_slug["unlistedcommercial"]
        self.assertFalse(uc["ready_to_run"])
        self.assertTrue(uc["needs_data"])
        self.assertIn("Commercial Port No Inst", uc["byod_instructions"])

        self.assertEqual(len(srv.requests), 1)

        # Cached hit
        self.assertEqual(len(client.list_games()), 4)
        self.assertEqual(len(srv.requests), 1)

        # force=True refetches
        client.list_games(force=True)
        self.assertEqual(len(srv.requests), 2)

    def test_check_byod_assets_case_insensitive_and_security(self):
        payload = os.path.join(self.tmp, "payload")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(payload, "GameData", "Content", "XACT"))
        os.makedirs(outside)

        self.assertEqual(portmaster.check_byod_assets(payload, []),
                         {"ready": True, "present": [], "missing": []})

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

        xwb_path = os.path.join(payload, "GameData", "Content", "XACT", "wave bank.xwb")
        with open(xwb_path, "wb") as f:
            f.write(b"WBND")
        done = portmaster.check_byod_assets(payload, reqs)
        self.assertTrue(done["ready"])
        self.assertEqual(done["present"], reqs)
        self.assertEqual(done["missing"], [])

        secret = os.path.join(outside, "secret.dat")
        with open(secret, "wb") as f:
            f.write(b"secret")
        os.symlink(secret, os.path.join(payload, "escape_file.dat"))
        res_sym_out = portmaster.check_byod_assets(payload, ["escape_file.dat"])
        self.assertFalse(res_sym_out["ready"])
        self.assertEqual(res_sym_out["missing"], ["escape_file.dat"])

        os.symlink(dll_path, os.path.join(payload, "alias.dll"))
        res_sym_in = portmaster.check_byod_assets(payload, ["alias.dll"])
        self.assertFalse(res_sym_in["ready"])
        self.assertEqual(res_sym_in["missing"], ["alias.dll"])

        os.symlink(outside, os.path.join(payload, "linked_dir"))
        res_sym_dir = portmaster.check_byod_assets(payload, ["linked_dir/secret.dat"])
        self.assertFalse(res_sym_dir["ready"])
        self.assertEqual(res_sym_dir["missing"], ["linked_dir/secret.dat"])

        payload_link = os.path.join(self.tmp, "payload-link")
        os.symlink(payload, payload_link)
        res_root_link = portmaster.check_byod_assets(payload_link, ["gamedata/Stardew Valley.dll"])
        self.assertFalse(res_root_link["ready"])

        for bad in ("../outside/secret.dat", "gamedata/../../outside/secret.dat", "/etc/passwd", r"gamedata\file.dll"):
            res_bad = portmaster.check_byod_assets(payload, [bad])
            self.assertFalse(res_bad["ready"], bad)
            self.assertEqual(res_bad["missing"], [bad])

        res_dir_as_file = portmaster.check_byod_assets(payload, ["gamedata/Content"])
        self.assertFalse(res_dir_as_file["ready"])


class ItchMilestone023ClassifierTests(unittest.TestCase):
    def test_genesis_roms_and_md_walkthrough_refusal(self):
        for fn in ("xenocrisis.gen", "sonic-hack.smd"):
            c = itch.classify_upload({"id": 1, "filename": fn, "storage": "hosted"})
            self.assertTrue(c["playable"], c)
            self.assertEqual(c["runtime"], "couchmix-libretro")
            self.assertEqual(c["adapter"], "libretro-genesis")
            self.assertEqual(c["label"], "Genesis")
            self.assertEqual(c["priority"], 79)

        # Large >= 64 KiB .md WITHOUT Genesis/Mega Drive/Sega metadata MUST be refused
        c_big_md = itch.classify_upload(
            {"id": 2, "filename": "walkthrough.md", "size": 120 * 1024, "storage": "hosted"},
            game={"title": "Jam Game"},
        )
        self.assertFalse(c_big_md["playable"], c_big_md)

        c_big_plain = itch.classify_upload(
            {"id": 20, "filename": "tanglewood.md", "size": 2 * 1024 * 1024, "storage": "hosted"}
        )
        self.assertFalse(c_big_plain["playable"], c_big_plain)

        # Large walkthrough.md alongside HTML5 or LOVE build MUST NOT beat HTML5/LOVE
        best_web, _ = itch.select_best_upload(
            [
                {"id": 21, "filename": "walkthrough.md", "size": 256 * 1024, "storage": "hosted"},
                {"id": 22, "filename": "game-html5.zip", "type": "html", "storage": "hosted"},
            ],
            game={"title": "Adventure"},
            allow_web=True,
        )
        self.assertEqual(best_web["upload_id"], 22)
        self.assertEqual(best_web["adapter"], "web-html5")

        # .md WITH explicit Genesis/Mega Drive/Sega metadata -> playable as Genesis
        c_md_tag = itch.classify_upload(
            {"id": 3, "filename": "demo.md", "storage": "hosted"},
            game={"title": "Demo", "tags": [{"name": "sega-genesis"}]},
        )
        self.assertTrue(c_md_tag["playable"], c_md_tag)
        self.assertEqual(c_md_tag["adapter"], "libretro-genesis")

        c_md_disp = itch.classify_upload(
            {"id": 30, "filename": "tanglewood.md", "display_name": "Mega Drive ROM", "storage": "hosted"},
        )
        self.assertTrue(c_md_disp["playable"], c_md_disp)
        self.assertEqual(c_md_disp["adapter"], "libretro-genesis")

        # Documentation .md files are ALWAYS rejected even if large AND tagged Genesis
        for doc_fn in ("README.md", "CHANGELOG.md", "manual.md", "guide.md", "walkthrough.md", "LICENSE.md", "CREDITS.md"):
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

    def test_godot_strict_pck_only_and_no_desktop_or_rom_hijack(self):
        # Direct .pck -> ALWAYS godot-4 (never godot-3, even with godot3 tag)
        c_pck = itch.classify_upload(
            {"id": 30, "filename": "game.pck", "storage": "hosted"},
            game={"title": "Game", "tags": [{"name": "godot3"}]},
        )
        self.assertTrue(c_pck["playable"])
        self.assertEqual((c_pck["runtime"], c_pck["adapter"], c_pck["label"], c_pck["priority"]),
                         ("couchmix-godot", "godot-4", "Godot 4", 73))
        self.assertFalse(c_pck["wrapped_zip"])

        # Compound .pck.zip -> godot-4
        c_pck_zip = itch.classify_upload({"id": 31, "filename": "game.pck.zip", "storage": "hosted"})
        self.assertTrue(c_pck_zip["playable"])
        self.assertEqual((c_pck_zip["runtime"], c_pck_zip["adapter"], c_pck_zip["wrapped_zip"], c_pck_zip["godot_extract"]),
                         ("couchmix-godot", "godot-4", True, True))
        self.assertEqual(c_pck_zip["priority"], 71)

        # Explicit godot-pck zip -> godot-4
        c_explicit_pck = itch.classify_upload(
            {"id": 310, "filename": "star-jumper-godot-pck.zip", "storage": "hosted"}
        )
        self.assertTrue(c_explicit_pck["playable"], c_explicit_pck)
        self.assertEqual((c_explicit_pck["runtime"], c_explicit_pck["adapter"], c_explicit_pck["godot_extract"]),
                         ("couchmix-godot", "godot-4", True))

        # Arbitrary Windows/Linux desktop zip mentioning Godot in filename or game text MUST be refused
        godot_game = {"title": "Horror Jam", "short_text": "A tiny horror game made with Godot", "tags": [{"name": "godot"}]}
        for up in (
            {"id": 32, "filename": "star-jumper-godot-linux.zip", "p_linux": True, "storage": "hosted"},
            {"id": 33, "filename": "platformer-win64.zip", "p_windows": True, "storage": "hosted"},
            {"id": 34, "filename": "game-godot-pck-android.zip", "p_android": True, "storage": "hosted"},
        ):
            c = itch.classify_upload(up, game=godot_game)
            self.assertFalse(c["playable"], (up["filename"], c))

        # HTML5 build MUST beat Windows desktop zip even when game description mentions Godot
        best_web, _ = itch.select_best_upload(
            [
                {"id": 35, "filename": "game-windows.zip", "p_windows": True, "storage": "hosted"},
                {"id": 36, "filename": "game-web.zip", "type": "html", "storage": "hosted"},
            ],
            game=godot_game,
            allow_web=True,
        )
        self.assertEqual(best_web["upload_id"], 36)
        self.assertEqual(best_web["adapter"], "web-html5")

        # ROM zip MUST NOT be hijacked by "godot" in game text
        c_gba = itch.classify_upload(
            {"id": 37, "filename": "mygame-gba.zip", "storage": "hosted"},
            game=godot_game,
        )
        self.assertTrue(c_gba["playable"])
        self.assertEqual(c_gba["adapter"], "libretro-gba")
        self.assertFalse(c_gba["godot_extract"])

    def test_pico8_refusal_reason(self):
        expected_reason = "Raw PICO-8 cartridge (requires an HTML5 export on Couchmix)."
        for fn in ("celeste.p8", "celeste.p8.png", "celeste.p8.zip", "celeste.p8.png.zip"):
            c = itch.classify_upload({"id": 40, "filename": fn, "storage": "hosted"})
            self.assertFalse(c["playable"], (fn, c))
            self.assertEqual(c["reason"], expected_reason)


class IdentifyAccuracyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-id-acc-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_loose_multifile_sheets_and_markers_refused(self):
        expected = "Multi-file game — drop all files together as a single .zip archive."
        for fn, data in (
            ("Crash Bandicoot (USA).cue", b'FILE "Crash.bin" BINARY\n  TRACK 01 MODE2/2352\n'),
            ("Shenmue.gdi", b"3\n1 0 4 2352 track01.bin 0\n"),
            ("Final Fantasy VII.m3u", b"disc1.chd\ndisc2.chd\n"),
            ("sky.scummvm", b"sky\n"),
            ("dosbox.conf", b"[autoexec]\nDOOM.EXE\n"),
        ):
            with self.subTest(fn=fn):
                res = identify.identify_file(self._write(fn, data))
                self.assertFalse(res["supported"], res)
                self.assertEqual(res["reason"], expected)

    def test_chd_v4_v5_dreamcast_ps1_and_unsupported_system_detection(self):
        # Dreamcast CHD v5 with CHGD metadata (NO "dreamcast" in filename!)
        dc_chd = _make_chd_v5([(b"CHGD", b"TRACK:1 TYPE:MODE1_RAW SUBTYPE:NONE FRAMES:450")])
        res_dc = identify.identify_file(self._write("Crazy Taxi (USA).chd", dc_chd))
        self.assertTrue(res_dc["supported"], res_dc)
        self.assertEqual(res_dc["adapter"], "libretro-dreamcast")
        self.assertEqual(res_dc["label"], "Dreamcast")

        # Dreamcast CHD v4 with CHGT/GDROM tag
        dc_v4 = _make_chd_v4([(b"CHGT", b"GDROM TRACK:1")])
        res_dc4 = identify.identify_file(self._write("Jet Grind Radio.chd", dc_v4))
        self.assertTrue(res_dc4["supported"], res_dc4)
        self.assertEqual(res_dc4["adapter"], "libretro-dreamcast")

        # PS1 CHD v5 with CHT2 / CDTR metadata
        ps1_chd = _make_chd_v5([(b"CHT2", b"TRACK:1 TYPE:MODE2_RAW SUBTYPE:NONE FRAMES:12000")])
        res_ps1 = identify.identify_file(self._write("Crash Bandicoot (USA).chd", ps1_chd))
        self.assertTrue(res_ps1["supported"], res_ps1)
        self.assertEqual(res_ps1["adapter"], "libretro-ps1")

        # Refused CHD systems: DVD/PS2 tag, Saturn uncompressed header, Sega CD & PSP filename hints
        ps2_dvd_chd = _make_chd_v5([(b"DVD ", b"PS2 DVD")])
        res_ps2 = identify.identify_file(self._write("God of War.chd", ps2_dvd_chd))
        self.assertFalse(res_ps2["supported"], res_ps2)

        saturn_body = bytearray(0x200)
        saturn_body[0x10:0x1F] = b"SEGA SEGASATURN"
        saturn_chd = _make_chd_v5(
            [(b"CHT2", b"TRACK:1 TYPE:MODE1_RAW")],
            compressors=b"\x00" * 16,
            uncompressed_body=bytes(saturn_body),
        )
        res_sat = identify.identify_file(self._write("Panzer Dragoon.chd", saturn_chd))
        self.assertFalse(res_sat["supported"], res_sat)
        self.assertIn("Saturn", res_sat["reason"])

        for bad_name in ("Sonic CD (Sega CD).chd", "Persona 3 (PSP).chd", "Shadow of the Colossus (PS2).chd"):
            res_bad = identify.identify_file(self._write(bad_name, ps1_chd))
            self.assertFalse(res_bad["supported"], (bad_name, res_bad))

    def test_iso_pvd_and_magic_detection_ps1_dc_vs_unsupported(self):
        # PS1 cooked 2048-byte ISO (PVD at 0x8000)
        ps1_iso = _make_iso_pvd("PLAYSTATION", raw_2352=False)
        r_ps1 = identify.identify_file(self._write("wipeout.iso", ps1_iso))
        self.assertTrue(r_ps1["supported"], r_ps1)
        self.assertEqual(r_ps1["adapter"], "libretro-ps1")

        # PS1 raw 2352-byte ISO (PVD at 0x9318)
        ps1_raw = _make_iso_pvd("PLAYSTATION", raw_2352=True)
        r_ps1_raw = identify.identify_file(self._write("tekken3.iso", ps1_raw))
        self.assertTrue(r_ps1_raw["supported"], r_ps1_raw)
        self.assertEqual(r_ps1_raw["adapter"], "libretro-ps1")

        # Dreamcast ISO with SEGA SEGAKATANA
        dc_iso = _make_iso_pvd("SEGA", sec0=b"SEGA SEGAKATANA SEGA ENTERPRISES")
        r_dc = identify.identify_file(self._write("soulcalibur.iso", dc_iso))
        self.assertTrue(r_dc["supported"], r_dc)
        self.assertEqual(r_dc["adapter"], "libretro-dreamcast")

        # PS2 ISO (PLAYSTATION 2) -> refused
        ps2_iso = _make_iso_pvd("PLAYSTATION 2")
        r_ps2 = identify.identify_file(self._write("god_of_war.iso", ps2_iso))
        self.assertFalse(r_ps2["supported"], r_ps2)
        self.assertIn("PlayStation 2", r_ps2["reason"])

        # PS2 ISO (PLAYSTATION + UDF BEA01) -> refused
        ps2_udf = _make_iso_pvd("PLAYSTATION", udf=True)
        r_ps2_udf = identify.identify_file(self._write("ffx.iso", ps2_udf))
        self.assertFalse(r_ps2_udf["supported"], r_ps2_udf)

        # PSP ISO (PSP GAME) -> refused
        psp_iso = _make_iso_pvd("PSP GAME")
        r_psp = identify.identify_file(self._write("lumines.iso", psp_iso))
        self.assertFalse(r_psp["supported"], r_psp)
        self.assertIn("PSP", r_psp["reason"])

        # GameCube ISO (0x1C == \xc2\x33\x9f\x3d) -> refused
        gc_buf = bytearray(0x200)
        gc_buf[0x1C:0x20] = b"\xc2\x33\x9f\x3d"
        r_gc = identify.identify_file(self._write("melee.iso", bytes(gc_buf)))
        self.assertFalse(r_gc["supported"], r_gc)
        self.assertIn("GameCube", r_gc["reason"])

        # Wii ISO (0x18 == \x5d\x1c\x9e\xa3) -> refused
        wii_buf = bytearray(0x200)
        wii_buf[0x18:0x1C] = b"\x5d\x1c\x9e\xa3"
        r_wii = identify.identify_file(self._write("galaxy.iso", bytes(wii_buf)))
        self.assertFalse(r_wii["supported"], r_wii)
        self.assertIn("Wii", r_wii["reason"])

        # Saturn & Sega CD ISOs -> refused
        sat_iso = _make_iso_pvd("SEGA", sec0=b"SEGA SEGASATURN ")
        r_sat = identify.identify_file(self._write("nights.iso", sat_iso))
        self.assertFalse(r_sat["supported"], r_sat)
        self.assertIn("Saturn", r_sat["reason"])

        scd_iso = _make_iso_pvd("SEGA", sec0=b"SEGADISCSYSTEM  ")
        r_scd = identify.identify_file(self._write("sonic_cd.iso", scd_iso))
        self.assertFalse(r_scd["supported"], r_scd)
        self.assertIn("Sega CD", r_scd["reason"])

    def test_sega_32x_refused_cleanly(self):
        rom_32x = _make_genesis_rom(magic=b"SEGA 32X        ", title="KNUCKLES CHAOTIX")
        for fn in ("chaotix.32x", "chaotix.bin", "chaotix.md"):
            res = identify.identify_file(self._write(fn, rom_32x))
            self.assertFalse(res["supported"], (fn, res))
            self.assertEqual(res["reason"], "Sega 32X is not supported on Couchmix.")

        zip_32x = _zip_bytes({"chaotix.32x": rom_32x})
        res_z = identify.identify_file(self._write("chaotix.zip", zip_32x))
        self.assertFalse(res_z["supported"], res_z)
        self.assertEqual(res_z["reason"], "Sega 32X is not supported on Couchmix.")

    def test_arcade_zip_heuristic_real_sets_vs_false_positives(self):
        # Real MAME/FBNeo romsets: Pac-Man, Galaga, Street Fighter II
        for zip_name, members in (
            ("pacman.zip", {"pacman.6e": b"\x00" * 64, "pacman.6f": b"\x00" * 64, "82s123.7f": b"\x00" * 32}),
            ("galaga.zip", {"gg1_1b.3p": b"\x00" * 64, "gg1_2b.3m": b"\x00" * 64, "prom-5.5n": b"\x00" * 32}),
            ("sf2.zip", {"sf2e_30g.11e": b"\x00" * 64, "sf2e_37g.11f": b"\x00" * 64, "sf2_09.12a": b"\x00" * 64}),
        ):
            res = identify.identify_file(self._write(zip_name, _zip_bytes(members)))
            self.assertTrue(res["supported"], (zip_name, res))
            self.assertEqual(res["adapter"], "libretro-arcade")
            self.assertFalse(res["wrapped_zip"])

        # Single Genesis .bin in zip -> Genesis (NOT Arcade!)
        gen_zip = _zip_bytes({"Sonic.bin": _make_genesis_rom(title="SONIC THE HEDGEHOG")})
        r_gen = identify.identify_file(self._write("Sonic.zip", gen_zip))
        self.assertTrue(r_gen["supported"], r_gen)
        self.assertEqual(r_gen["adapter"], "libretro-genesis")
        self.assertTrue(r_gen["wrapped_zip"])

        # ScummVM data without .scummvm marker -> NOT Arcade
        scumm_raw = _zip_bytes({"MONKEY.000": b"\x00" * 64, "MONKEY.001": b"\x00" * 64})
        r_scumm = identify.identify_file(self._write("Monkey Island.zip", scumm_raw))
        self.assertFalse(r_scumm["supported"], r_scumm)

        # Atari 2600 .a26 in zip -> NOT Arcade
        a26_zip = _zip_bytes({"pitfall.a26": b"\x00" * 64, "pitfall2.a26": b"\x00" * 64})
        r_a26 = identify.identify_file(self._write("atari.zip", a26_zip))
        self.assertFalse(r_a26["supported"], r_a26)

    def test_dos_mz_zip_accepted_vs_windows_pe_zip_rejected(self):
        # Pure DOS MZ executable zip -> libretro-dosbox
        dos_zip = _zip_bytes({
            "DOOM.EXE": _make_dos_mz_exe(),
            "DOOM.WAD": b"IWAD" + b"\x00" * 128,
            "DEFAULT.CFG": b"sfx_volume 8\n",
        })
        r_dos = identify.identify_file(self._write("Doom.zip", dos_zip))
        self.assertTrue(r_dos["supported"], r_dos)
        self.assertEqual(r_dos["runtime"], "couchmix-libretro")
        self.assertEqual(r_dos["adapter"], "libretro-dosbox")
        self.assertEqual(r_dos["label"], "DOS")

        # .com / .bat DOS zip without .exe -> libretro-dosbox
        com_zip = _zip_bytes({"DIGGER.COM": b"\xb8\x00\x4c\xcd\x21" * 16, "PLAY.BAT": b"DIGGER.COM\r\n"})
        r_com = identify.identify_file(self._write("Digger.zip", com_zip))
        self.assertTrue(r_com["supported"], r_com)
        self.assertEqual(r_com["adapter"], "libretro-dosbox")

        # Windows PE executable zip -> rejected cleanly
        win_pe_zip = _zip_bytes({"Game.exe": _make_windows_pe_exe(), "data.pak": b"\x00" * 64})
        r_win = identify.identify_file(self._write("WindowsGame.zip", win_pe_zip))
        self.assertFalse(r_win["supported"], r_win)
        self.assertIn(".exe", r_win["reason"])

    def test_zipped_disc_validation_and_dreamcast_cue_gdi_routing(self):
        # Zip containing ONLY a .cue without its .bin track -> refused
        orphan_cue_zip = _zip_bytes({"Crash.cue": b'FILE "Crash.bin" BINARY\n  TRACK 01 MODE2/2352\n'})
        r_orphan = identify.identify_file(self._write("MissingTrack.zip", orphan_cue_zip))
        self.assertFalse(r_orphan["supported"], r_orphan)

        # Zip where .cue references missing track name (zip only has wrong file) -> refused
        mismatch_zip = _zip_bytes({
            "Crash.cue": b'FILE "Crash.bin" BINARY\n  TRACK 01 MODE2/2352\n',
            "OtherTrack.bin": b"\x00" * 64,
        })
        r_mis = identify.identify_file(self._write("Mismatch.zip", mismatch_zip))
        self.assertFalse(r_mis["supported"], r_mis)

        # Valid PS1 .cue + .bin zip -> libretro-ps1
        ps1_cue_zip = _zip_bytes({
            "Crash.cue": b'FILE "Crash.bin" BINARY\n  TRACK 01 MODE2/2352\n',
            "Crash.bin": _make_iso_pvd("PLAYSTATION", raw_2352=True),
        })
        r_ps1_z = identify.identify_file(self._write("Crash.zip", ps1_cue_zip))
        self.assertTrue(r_ps1_z["supported"], r_ps1_z)
        self.assertEqual(r_ps1_z["adapter"], "libretro-ps1")

        # Dreamcast Redump .cue + .bin zip (HIGH-DENSITY AREA) -> libretro-dreamcast (NOT PS1!)
        dc_cue_zip = _zip_bytes({
            "Crazy Taxi (USA).cue": (
                b"REM SINGLE-DENSITY AREA\n"
                b'FILE "Crazy Taxi (USA) (Track 1).bin" BINARY\n'
                b"  TRACK 01 MODE1/2352\n"
                b"REM HIGH-DENSITY AREA\n"
            ),
            "Crazy Taxi (USA) (Track 1).bin": b"\x00" * 256,
        })
        r_dc_cue = identify.identify_file(self._write("CrazyTaxi.zip", dc_cue_zip))
        self.assertTrue(r_dc_cue["supported"], r_dc_cue)
        self.assertEqual(r_dc_cue["adapter"], "libretro-dreamcast")

        # Dreamcast .gdi + track zip -> libretro-dreamcast
        dc_gdi_zip = _zip_bytes({
            "Shenmue.gdi": b"3\n1 0 4 2352 track01.bin 0\n",
            "track01.bin": b"\x00" * 256,
        })
        r_dc_gdi = identify.identify_file(self._write("Shenmue.zip", dc_gdi_zip))
        self.assertTrue(r_dc_gdi["supported"], r_dc_gdi)
        self.assertEqual(r_dc_gdi["adapter"], "libretro-dreamcast")

        # Sega CD .cue + .bin zip -> refused (NOT PS1!)
        scd_cue_zip = _zip_bytes({
            "Sonic CD.cue": b'FILE "Track 01.bin" BINARY\n  TRACK 01 MODE1/2352\n',
            "Track 01.bin": _make_iso_pvd("SEGA", raw_2352=True, sec0=b"SEGADISCSYSTEM  "),
        })
        r_scd_z = identify.identify_file(self._write("SonicCD.zip", scd_cue_zip))
        self.assertFalse(r_scd_z["supported"], r_scd_z)
        self.assertIn("Sega CD", r_scd_z["reason"])


if __name__ == "__main__":
    unittest.main()
