"""Unit and live loopback HTTP tests for QR LAN Drop & Auto-Identification.

Covers Milestone 023 Wave 1.2:
  - `console/library/identify.py`: GB, GBC, GBA, NES, SNES (LoROM, HiROM,
    512-byte copier header), Genesis (`.md`/`.gen`/`.smd`, overseas/domestic
    titles, `README.md` rejection), Arcade (`.fba` & ROMset `.zip`), `.tic`,
    `.love` (`conf.lua` title), `.swf` (`FWS`/`CWS`/`ZWS`), `.pck` (Godot 3 &
    Godot 4), Godot desktop `.zip`, HTML5 `.zip`, compound ROM/cart `.zip`,
    `.cmx`, unsupported `.exe`/`.dmg`/`.p8`, hashing, and `lookup_cover_url`.
  - `console/library/lan_drop.py`: `LanDropServer` start/stop lifecycle,
    reserved port refusal, idle timeout auto-stop, 403 on bad/missing token
    with zero token leakage, 413 on oversized upload, streaming multipart &
    raw `X-Filename` uploads, path-traversal sanitization, general `on_drop`,
    and targeted PortMaster BYOD `on_byod_drop`.
"""

import hashlib
import http.client
import io
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zipfile
import zlib

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import identify, lan_drop  # noqa: E402


# ─── synthetic fixture builders ───────────────────────────────────────────

def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _make_gb_rom(title, cgb_flag=0x00):
    buf = bytearray(0x200)
    raw = title.encode("ascii")[:15]
    buf[0x0134: 0x0134 + len(raw)] = raw
    buf[0x0143] = cgb_flag
    return bytes(buf)


def _make_gba_rom(title, game_code="BPEE"):
    buf = bytearray(0x200)
    raw = title.encode("ascii")[:12]
    buf[0x00A0: 0x00A0 + len(raw)] = raw
    buf[0x00AC: 0x00B0] = game_code.encode("ascii")[:4]
    return bytes(buf)


def _make_nes_rom(size=256):
    return b"NES\x1a" + b"\x02\x01\x00\x00" + b"\x00" * (size - 8)


def _make_snes_rom(title, *, hirom=False, copier_header=False):
    base = 512 if copier_header else 0
    hdr_off = base + (0xFFC0 if hirom else 0x7FC0)
    buf = bytearray(hdr_off + 0x40)
    raw = title.encode("ascii")[:21].ljust(21, b" ")
    buf[hdr_off: hdr_off + 21] = raw
    buf[hdr_off + 21] = 0x21 if hirom else 0x20
    checksum = 0x1234
    complement = checksum ^ 0xFFFF
    struct.pack_into("<HH", buf, hdr_off + 28, complement, checksum)
    return bytes(buf)


def _make_genesis_rom(overseas="", domestic="DOMESTIC TITLE"):
    buf = bytearray(0x200)
    buf[0x100: 0x110] = b"SEGA MEGA DRIVE "
    dom = domestic.encode("ascii")[:48].ljust(48, b" ")
    ovs = overseas.encode("ascii")[:48].ljust(48, b" ")
    buf[0x120: 0x150] = dom
    buf[0x150: 0x180] = ovs
    return bytes(buf)


def _make_godot_pck(major, minor, patch, fmt_ver=2):
    return b"GDPC" + struct.pack("<IIII", fmt_ver, major, minor, patch) + b"\x00" * 64


def _make_swf(magic=b"CWS"):
    return magic + b"\x0a" + struct.pack("<I", 64) + b"\x00" * 56


def _make_cmx(name="Couch Dash", creator="Couch Studio", players=2, cover="cover.png"):
    manifest = {
        "couchmix": 1,
        "name": name,
        "creator": creator,
        "players": players,
        "cover": cover,
        "exec": ["bin/game"],
    }
    entries = {"manifest.json": json.dumps(manifest).encode("utf-8")}
    if cover:
        entries[cover] = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    return _zip_bytes(entries)


def _multipart_body(boundary, parts):
    """Build a multipart/form-data payload.

    parts: list of (field_name, filename_or_None, content_bytes, content_type)
    """
    out = bytearray()
    b_bytes = boundary.encode("ascii")
    for field, filename, data, ctype in parts:
        out += b"--" + b_bytes + b"\r\n"
        if filename is not None:
            out += (
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            ).encode("utf-8")
            out += f"Content-Type: {ctype}\r\n\r\n".encode("ascii")
        else:
            out += f'Content-Disposition: form-data; name="{field}"\r\n\r\n'.encode("utf-8")
        out += data + b"\r\n"
    out += b"--" + b_bytes + b"--\r\n"
    return bytes(out)


def _http_request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


# ─── identify.py tests ────────────────────────────────────────────────────

class IdentifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-identify-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_hashes_and_size(self):
        data = _make_nes_rom(128)
        path = self._write("micro_mages.nes", data)
        info = identify.identify_file(path)
        self.assertEqual(info["size"], len(data))
        self.assertEqual(info["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(info["md5"], hashlib.md5(data).hexdigest())
        self.assertEqual(info["crc32"], f"{zlib.crc32(data) & 0xFFFFFFFF:08X}")
        self.assertEqual(len(info["crc32"]), 8)
        self.assertEqual(info["crc32"], info["crc32"].upper())

    def test_cmx_cartridge(self):
        path = self._write("dash.cmx", _make_cmx(name="Couch Dash", creator="Indie Devs", players=4))
        info = identify.identify_file(path)
        self.assertTrue(info["supported"])
        self.assertEqual(info["runtime"], "couchmix-1")
        self.assertIsNone(info["adapter"])
        self.assertEqual(info["label"], "Cartridge")
        self.assertEqual(info["title"], "Couch Dash")
        self.assertEqual(info["creator"], "Indie Devs")
        self.assertEqual(info["players"], 4)
        self.assertFalse(info["wrapped_zip"])

    def test_gb_and_gbc_headers(self):
        gb_path = self._write("tobu.gb", _make_gb_rom("TOBU TOBU GIRL", cgb_flag=0x00))
        gb = identify.identify_file(gb_path)
        self.assertTrue(gb["supported"])
        self.assertEqual(gb["runtime"], "couchmix-libretro")
        self.assertEqual(gb["adapter"], "libretro-gb")
        self.assertEqual(gb["label"], "GB")
        self.assertEqual(gb["title"], "TOBU TOBU GIRL")
        self.assertIn("Nintendo%20-%20Game%20Boy/Named_Boxarts/", gb["cover_url"])

        # .gb with CGB flag 0x80 -> GBC
        gbc_flag_path = self._write("deluxe.gb", _make_gb_rom("TOBU DX", cgb_flag=0x80))
        gbc_flag = identify.identify_file(gbc_flag_path)
        self.assertEqual(gbc_flag["adapter"], "libretro-gbc")
        self.assertEqual(gbc_flag["label"], "GBC")
        self.assertEqual(gbc_flag["title"], "TOBU DX")

        # .gbc with 0xC0 -> GBC
        gbc_path = self._write("color.gbc", _make_gb_rom("DEADEUS", cgb_flag=0xC0))
        gbc = identify.identify_file(gbc_path)
        self.assertEqual(gbc["adapter"], "libretro-gbc")
        self.assertEqual(gbc["title"], "DEADEUS")

    def test_gba_header_and_game_code(self):
        path = self._write("apotris.gba", _make_gba_rom("APOTRIS", game_code="APTR"))
        info = identify.identify_file(path)
        self.assertTrue(info["supported"])
        self.assertEqual(info["runtime"], "couchmix-libretro")
        self.assertEqual(info["adapter"], "libretro-gba")
        self.assertEqual(info["label"], "GBA")
        self.assertEqual(info["title"], "APOTRIS")
        self.assertEqual(info["game_code"], "APTR")
        self.assertIn("Nintendo%20-%20Game%20Boy%20Advance/Named_Boxarts/APOTRIS.png", info["cover_url"])

    def test_nes_valid_and_invalid(self):
        ok_path = self._write("Micro_Mages.nes", _make_nes_rom())
        ok = identify.identify_file(ok_path)
        self.assertTrue(ok["supported"])
        self.assertEqual(ok["adapter"], "libretro-nes")
        self.assertEqual(ok["label"], "NES")
        self.assertEqual(ok["title"], "Micro Mages")

        bad_path = self._write("broken.nes", b"NOT_INES_DATA" * 8)
        bad = identify.identify_file(bad_path)
        self.assertFalse(bad["supported"])
        self.assertIn("iNES", bad["reason"])

    def test_snes_lorom_hirom_and_copier_header(self):
        lo = identify.identify_file(self._write("lo.sfc", _make_snes_rom("SUPER METROID", hirom=False)))
        self.assertTrue(lo["supported"])
        self.assertEqual(lo["adapter"], "libretro-snes")
        self.assertEqual(lo["label"], "SNES")
        self.assertEqual(lo["title"], "SUPER METROID")

        hi = identify.identify_file(self._write("hi.sfc", _make_snes_rom("CHRONO TRIGGER", hirom=True)))
        self.assertTrue(hi["supported"])
        self.assertEqual(hi["title"], "CHRONO TRIGGER")

        smc = identify.identify_file(
            self._write("copier.smc", _make_snes_rom("EARTHBOUND", hirom=True, copier_header=True))
        )
        self.assertTrue(smc["supported"])
        self.assertEqual(smc["title"], "EARTHBOUND")

    def test_genesis_and_markdown_rejection(self):
        ovs = identify.identify_file(
            self._write("sonic.md", _make_genesis_rom(overseas="SONIC THE HEDGEHOG", domestic="SONIC JP"))
        )
        self.assertTrue(ovs["supported"])
        self.assertEqual(ovs["adapter"], "libretro-genesis")
        self.assertEqual(ovs["label"], "Genesis")
        self.assertEqual(ovs["title"], "SONIC THE HEDGEHOG")

        dom = identify.identify_file(
            self._write("bare.gen", _make_genesis_rom(overseas="", domestic="BARE KNUCKLE"))
        )
        self.assertTrue(dom["supported"])
        self.assertEqual(dom["title"], "BARE KNUCKLE")

        readme = identify.identify_file(self._write("README.md", b"# Hello World\n\nThis is markdown.\n"))
        self.assertFalse(readme["supported"])
        self.assertIn("Markdown", readme["reason"])

    def test_arcade_fba_and_romset_zip(self):
        fba = identify.identify_file(self._write("metal_slug.fba", b"\x01\x02\x03\x04" * 16))
        self.assertTrue(fba["supported"])
        self.assertEqual(fba["adapter"], "libretro-arcade")
        self.assertEqual(fba["label"], "Arcade")

        arc_zip = identify.identify_file(
            self._write("mslug.zip", _zip_bytes({"201-p1.p1": b"\x00" * 64, "201-s1.s1": b"\x00" * 64}))
        )
        self.assertTrue(arc_zip["supported"])
        self.assertEqual(arc_zip["adapter"], "libretro-arcade")
        self.assertFalse(arc_zip["wrapped_zip"])

    def test_tic80_and_love_with_conf_lua(self):
        tic = identify.identify_file(self._write("neon_drift.tic", b"\x04\x10\x00\x00hello tic"))
        self.assertTrue(tic["supported"])
        self.assertEqual(tic["runtime"], "couchmix-tic80")
        self.assertEqual(tic["adapter"], "tic80")
        self.assertEqual(tic["label"], "TIC-80")
        self.assertEqual(tic["title"], "neon drift")

        love_data = _zip_bytes({
            "main.lua": b"function love.draw() end",
            "conf.lua": b'function love.conf(t)\n  t.title = "Starlight Hop"\nend\n',
        })
        love = identify.identify_file(self._write("hop.love", love_data))
        self.assertTrue(love["supported"])
        self.assertEqual(love["runtime"], "couchmix-love")
        self.assertEqual(love["adapter"], "love")
        self.assertEqual(love["title"], "Starlight Hop")

        bad_love = identify.identify_file(self._write("bad.love", _zip_bytes({"readme.txt": b"no lua"})))
        self.assertFalse(bad_love["supported"])
        self.assertIn("main.lua", bad_love["reason"])

    def test_swf_and_godot_pck_versions(self):
        for magic in (b"FWS", b"CWS", b"ZWS"):
            swf = identify.identify_file(self._write(f"flash_{magic.decode()}.swf", _make_swf(magic)))
            self.assertTrue(swf["supported"])
            self.assertEqual(swf["runtime"], "couchmix-ruffle")
            self.assertEqual(swf["adapter"], "ruffle-swf")
            self.assertEqual(swf["label"], "Flash")
            self.assertEqual(swf["keymap"], "arrows-space")

        bad_swf = identify.identify_file(self._write("fake.swf", b"NOTSWF123456"))
        self.assertFalse(bad_swf["supported"])

        g4 = identify.identify_file(self._write("demo4.pck", _make_godot_pck(4, 3, 1)))
        self.assertTrue(g4["supported"])
        self.assertEqual(g4["runtime"], "couchmix-godot")
        self.assertEqual(g4["adapter"], "godot-4")
        self.assertEqual(g4["label"], "Godot 4")
        self.assertEqual(g4["godot_version"], [4, 3, 1])

        g3 = identify.identify_file(self._write("demo3.pck", _make_godot_pck(3, 5, 3, fmt_ver=1)))
        self.assertTrue(g3["supported"])
        self.assertEqual(g3["runtime"], "couchmix-godot")
        self.assertEqual(g3["adapter"], "godot-3")
        self.assertEqual(g3["label"], "Godot 3")
        self.assertEqual(g3["godot_version"], [3, 5, 3])

        g2 = identify.identify_file(self._write("old2.pck", _make_godot_pck(2, 1, 6, fmt_ver=0)))
        self.assertFalse(g2["supported"])
        self.assertEqual(g2["godot_version"], [2, 1, 6])

    def test_zip_godot_desktop_html5_and_compound_roms(self):
        # Godot desktop zip containing BOTH .exe and .pck must detect Godot!
        godot_zip = _zip_bytes({
            "ForestQuest.exe": b"MZ" + b"\x00" * 64,
            "ForestQuest.pck": _make_godot_pck(4, 2, 2),
        })
        gz = identify.identify_file(self._write("ForestQuest_win64.zip", godot_zip))
        self.assertTrue(gz["supported"])
        self.assertEqual(gz["runtime"], "couchmix-godot")
        self.assertEqual(gz["adapter"], "godot-4")
        self.assertEqual(gz["godot_version"], [4, 2, 2])
        self.assertTrue(gz["wrapped_zip"])

        # HTML5 web zip (including a README.md which must not confuse Genesis detector)
        web_zip = _zip_bytes({
            "README.md": b"# Jam Game",
            "game/index.html": b"<!doctype html><html></html>",
            "game/app.js": b"console.log('hi');",
        })
        wz = identify.identify_file(self._write("jam_web.zip", web_zip))
        self.assertTrue(wz["supported"])
        self.assertEqual(wz["runtime"], "couchmix-web")
        self.assertEqual(wz["adapter"], "web-html5")
        self.assertEqual(wz["label"], "HTML5")
        self.assertTrue(wz["wrapped_zip"])

        # Compound zips: .gba.zip, .tic.zip, .love.zip, .swf.zip
        gba_z = identify.identify_file(
            self._write("quest.gba.zip", _zip_bytes({"quest.gba": _make_gba_rom("QUEST GBA")}))
        )
        self.assertTrue(gba_z["supported"])
        self.assertEqual(gba_z["adapter"], "libretro-gba")
        self.assertEqual(gba_z["title"], "QUEST GBA")
        self.assertTrue(gba_z["wrapped_zip"])

        tic_z = identify.identify_file(self._write("race.tic.zip", _zip_bytes({"race.tic": b"TICDATA"})))
        self.assertTrue(tic_z["supported"])
        self.assertEqual(tic_z["adapter"], "tic80")
        self.assertTrue(tic_z["wrapped_zip"])

        love_inner = _zip_bytes({"main.lua": b"print(1)", "conf.lua": b"t.window.title = 'Moon Jump'"})
        love_z = identify.identify_file(self._write("moon.love.zip", _zip_bytes({"moon.love": love_inner})))
        self.assertTrue(love_z["supported"])
        self.assertEqual(love_z["adapter"], "love")
        self.assertEqual(love_z["title"], "Moon Jump")
        self.assertTrue(love_z["wrapped_zip"])

        swf_z = identify.identify_file(self._write("flash.swf.zip", _zip_bytes({"flash.swf": _make_swf(b"FWS")})))
        self.assertTrue(swf_z["supported"])
        self.assertEqual(swf_z["adapter"], "ruffle-swf")
        self.assertTrue(swf_z["wrapped_zip"])

        # Compound .cmx.zip (valid and invalid nested .cmx)
        cmx_inner = _make_cmx(name="Couch Dash", creator="Indie Devs", players=4)
        cmx_z = identify.identify_file(self._write("dash.cmx.zip", _zip_bytes({"dash.cmx": cmx_inner})))
        self.assertTrue(cmx_z["supported"])
        self.assertEqual(cmx_z["runtime"], "couchmix-1")
        self.assertIsNone(cmx_z["adapter"])
        self.assertEqual(cmx_z["label"], "Cartridge")
        self.assertEqual(cmx_z["title"], "Couch Dash")
        self.assertEqual(cmx_z["creator"], "Indie Devs")
        self.assertEqual(cmx_z["players"], 4)
        self.assertTrue(cmx_z["wrapped_zip"])

        bad_cmx_inner = _zip_bytes({"readme.txt": b"missing manifest"})
        bad_cmx_z = identify.identify_file(self._write("bad.cmx.zip", _zip_bytes({"bad.cmx": bad_cmx_inner})))
        self.assertFalse(bad_cmx_z["supported"])
        self.assertTrue(bad_cmx_z["wrapped_zip"])
        self.assertIn("manifest.json", bad_cmx_z["reason"])

    def test_unsupported_formats_rejected(self):
        exe = identify.identify_file(self._write("setup.exe", b"MZ\x90\x00" + b"\x00" * 64))
        self.assertFalse(exe["supported"])
        self.assertIn(".exe", exe["reason"])

        dmg = identify.identify_file(self._write("game.dmg", b"koly" + b"\x00" * 64))
        self.assertFalse(dmg["supported"])
        self.assertIn(".dmg", dmg["reason"])

        p8 = identify.identify_file(self._write("celeste.p8", b"pico-8 cartridge // http://www.pico-8.com\n"))
        self.assertFalse(p8["supported"])
        self.assertIn("PICO-8", p8["reason"])

        win_zip = identify.identify_file(self._write("win.zip", _zip_bytes({"game.exe": b"MZ1234"})))
        self.assertFalse(win_zip["supported"])
        self.assertIn(".exe", win_zip["reason"])

        doc_zip = identify.identify_file(self._write("docs.zip", _zip_bytes({"notes.txt": b"hello"})))
        self.assertFalse(doc_zip["supported"])

    def test_lookup_cover_url(self):
        url = identify.lookup_cover_url("libretro-snes", "Super Mario World: Yoshi's Island & More")
        self.assertEqual(
            url,
            "https://thumbnails.libretro.com/Nintendo%20-%20Super%20Nintendo%20Entertainment%20System"
            "/Named_Boxarts/Super%20Mario%20World_%20Yoshi%27s%20Island%20_%20More.png",
        )
        self.assertIsNone(identify.lookup_cover_url("libretro-gba", ""))
        self.assertIsNone(identify.lookup_cover_url("libretro-gba", "Untitled game"))
        self.assertIsNone(identify.lookup_cover_url("godot-4", "My Game"))


# ─── lan_drop.py tests ────────────────────────────────────────────────────

class LanDropServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-landrop-test-")
        self.staging = os.path.join(self.tmp, "staging")
        self.servers = []

    def tearDown(self):
        for srv in self.servers:
            srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_server(self, **kwargs):
        defaults = dict(
            staging_dir=self.staging,
            bind_host="127.0.0.1",
            advertised_host="127.0.0.1",
            port=0,
            idle_timeout_s=60.0,
        )
        defaults.update(kwargs)
        srv = lan_drop.LanDropServer(**defaults)
        self.servers.append(srv)
        srv.start()
        return srv

    def test_detect_lan_host_returns_string(self):
        host = lan_drop.detect_lan_host()
        self.assertIsInstance(host, str)
        self.assertTrue(len(host) > 0)

    def test_reserved_ports_refused(self):
        for bad_port in lan_drop.RESERVED_PORTS:
            srv = lan_drop.LanDropServer(self.staging, bind_host="127.0.0.1", port=bad_port)
            with self.assertRaises(ValueError):
                srv.start()
            self.assertFalse(srv.active)

    def test_lifecycle_and_idle_timeout(self):
        srv = self._start_server(idle_timeout_s=0.3)
        st = srv.status()
        self.assertTrue(st["active"])
        self.assertGreater(st["port"], 0)
        self.assertNotIn(st["port"], lan_drop.RESERVED_PORTS)
        self.assertEqual(st["url"], f"http://127.0.0.1:{st['port']}/drop/{srv.token}")
        self.assertEqual(st["drops"], [])

        # Wait for idle watchdog to auto-stop
        deadline = time.monotonic() + 3.0
        while srv.active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(srv.active)
        self.assertIsNone(srv.status()["url"])
        # Staging dir is cleaned up on idle-watchdog stop
        self.assertFalse(os.path.exists(self.staging))
        # Handler enforces socket timeout (30s)
        self.assertEqual(srv._make_handler().timeout, 30)
        # stop() is idempotent
        self.assertFalse(srv.stop()["active"])

    def test_bad_or_missing_token_returns_403_without_leakage(self):
        srv = self._start_server()
        bad_token = "totally-wrong-token"
        for method, path in (
            ("GET", "/"),
            ("GET", f"/drop/{bad_token}"),
            ("GET", f"/drop/{bad_token}/status"),
            ("POST", f"/drop/{bad_token}/upload"),
            ("GET", "/drop/"),
        ):
            status, _hdrs, raw = _http_request(srv.port, method, path)
            self.assertEqual(status, 403, f"{method} {path}")
            text = raw.decode("utf-8")
            self.assertNotIn(srv.token, text)
            self.assertNotIn(bad_token, text)

    def test_oversized_upload_returns_413(self):
        srv = self._start_server(max_upload_bytes=1024)
        big = b"A" * 2048
        status, _hdrs, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=big,
            headers={"X-Filename": "huge.gba", "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw)["error"], "payload_too_large")

        # Multipart oversized also returns 413
        boundary = "----CouchmixTest413"
        mp = _multipart_body(boundary, [("file", "huge.gba", big, "application/octet-stream")])
        status2, _hdrs2, raw2 = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status2, 413)
        self.assertEqual(json.loads(raw2)["error"], "payload_too_large")
        # No stray files left in staging_dir
        self.assertEqual(os.listdir(self.staging), [])

    def test_path_traversal_and_bad_filenames_rejected(self):
        srv = self._start_server()
        payload = _make_gba_rom("SAFE")
        evil_names = (
            "../escape.gba",
            "../../etc/passwd",
            "/etc/passwd",
            "sub/dir.gba",
            "sub\\dir.gba",
            ".hidden.gba",
            "..",
            "%2e%2e%2fescape.gba",
            "null%00byte.gba",
        )
        for bad_name in evil_names:
            with self.subTest(raw_name=bad_name):
                status, _hdrs, raw = _http_request(
                    srv.port,
                    "POST",
                    f"/drop/{srv.token}/upload",
                    body=payload,
                    headers={"X-Filename": bad_name},
                )
                self.assertEqual(status, 400, f"{bad_name} -> {status} {raw}")
                self.assertEqual(json.loads(raw)["error"], "bad_filename")

        # Multipart traversal filename rejected too
        boundary = "----CouchmixTraversal"
        mp = _multipart_body(boundary, [("file", "../evil.gba", payload, "application/octet-stream")])
        status, _hdrs, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"], "bad_filename")
        self.assertEqual(os.listdir(self.staging), [])

    def test_general_mode_multipart_and_raw_upload_end_to_end(self):
        received = []

        def on_drop(staged_path, ident):
            received.append((staged_path, ident))
            return {"status": "installed", "id": "abc123"}

        srv = self._start_server(on_drop=on_drop)

        # GET drop page renders HTML5 UI
        st_html, hdrs, raw_html = _http_request(srv.port, "GET", f"/drop/{srv.token}")
        self.assertEqual(st_html, 200)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))
        page = raw_html.decode("utf-8")
        self.assertIn("Couchmix LAN Drop", page)
        self.assertIn("#FF6B2C", page)

        # 1. Multipart upload (with extra non-file form field + GBA ROM larger than chunk)
        gba_data = _make_gba_rom("POCKET QUEST", game_code="PKTQ") + (b"\xAB" * 80_000)
        boundary = "----CouchmixBoundary999"
        mp = _multipart_body(boundary, [
            ("note", None, b"ignored field", "text/plain"),
            ("file", "pocket_quest.gba", gba_data, "application/octet-stream"),
        ])
        st_mp, _h, raw_mp = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(st_mp, 200, raw_mp)
        res_mp = json.loads(raw_mp)
        self.assertTrue(res_mp["ok"])
        self.assertEqual(res_mp["drop"]["adapter"], "libretro-gba")
        self.assertEqual(res_mp["drop"]["title"], "POCKET QUEST")
        self.assertEqual(res_mp["drop"]["status"], "installed")
        self.assertNotIn("staged_path", res_mp["drop"])  # no local path leaked over HTTP
        self.assertEqual(len(received), 1)
        with open(received[0][0], "rb") as f:
            self.assertEqual(f.read(), gba_data)

        # 2. Raw body upload with X-Filename (Godot 4 .pck)
        pck_data = _make_godot_pck(4, 3, 0)
        st_raw, _h, raw_resp = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=pck_data,
            headers={"X-Filename": "crystal_cave.pck", "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st_raw, 200, raw_resp)
        res_raw = json.loads(raw_resp)
        self.assertTrue(res_raw["ok"])
        self.assertEqual(res_raw["drop"]["runtime"], "couchmix-godot")
        self.assertEqual(res_raw["drop"]["adapter"], "godot-4")
        self.assertEqual(res_raw["drop"]["godot_version"], [4, 3, 0])
        self.assertEqual(len(received), 2)

        # 3. Unsupported .exe drop is recorded but rejected cleanly (on_drop not called)
        st_exe, _h, raw_exe = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=b"MZ\x90\x00" + b"\x00" * 32,
            headers={"X-Filename": "installer.exe"},
        )
        self.assertEqual(st_exe, 200)
        res_exe = json.loads(raw_exe)
        self.assertFalse(res_exe["ok"])
        self.assertFalse(res_exe["drop"]["supported"])
        self.assertEqual(len(received), 2)

        # GET /status shows all 3 drops and never leaks staged_path or token
        st_s, _h, raw_s = _http_request(srv.port, "GET", f"/drop/{srv.token}/status")
        self.assertEqual(st_s, 200)
        status_obj = json.loads(raw_s)
        self.assertTrue(status_obj["ok"])
        self.assertEqual(len(status_obj["drops"]), 3)
        self.assertNotIn(srv.token, raw_s.decode("utf-8"))
        self.assertNotIn(self.staging, raw_s.decode("utf-8"))

    def test_targeted_portmaster_byod_mode(self):
        byod_calls = []

        def on_byod_drop(gid, staged_paths):
            byod_calls.append((gid, list(staged_paths)))

        srv = self._start_server(
            target_game_id="pm-celeste-1234",
            target_name="Celeste <BYOD>",
            required_files=["Celeste.exe", "Content/Graphics/Atlases/Gameplay.meta"],
            byod_instructions="Copy your Steam Celeste data files and drop them here.",
            on_byod_drop=on_byod_drop,
        )

        # GET drop page shows escaped target name, instructions, and required files
        st_html, _h, raw_html = _http_request(srv.port, "GET", f"/drop/{srv.token}")
        self.assertEqual(st_html, 200)
        page = raw_html.decode("utf-8")
        self.assertIn("PORTMASTER DATA DROP", page)
        self.assertIn("Celeste &lt;BYOD&gt;", page)
        self.assertIn("Copy your Steam Celeste data files", page)
        self.assertIn("Celeste.exe", page)
        self.assertIn("Content/Graphics/Atlases/Gameplay.meta", page)

        # Initial status() includes present_files and missing_files
        st0 = srv.status()
        self.assertEqual(st0["present_files"], [])
        self.assertEqual(st0["missing_files"], ["Celeste.exe", "Content/Graphics/Atlases/Gameplay.meta"])

        # First upload: single file Celeste.exe -> partial (still missing Gameplay.meta)
        st1, _h, raw1 = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=b"BYOD_DATA_1",
            headers={"X-Filename": "Celeste.exe"},
        )
        self.assertEqual(st1, 200, raw1)
        res1 = json.loads(raw1)
        self.assertTrue(res1["ok"])
        self.assertFalse(res1["ready"])
        self.assertEqual(res1["missing_files"], ["Content/Graphics/Atlases/Gameplay.meta"])
        self.assertEqual(len(byod_calls), 1)
        self.assertEqual(byod_calls[0][0], "pm-celeste-1234")
        st_mid = srv.status()
        self.assertEqual(st_mid["present_files"], ["Celeste.exe"])
        self.assertEqual(st_mid["missing_files"], ["Content/Graphics/Atlases/Gameplay.meta"])

        # Second upload: .zip bundle containing the missing nested file -> ready=True!
        bundle = _zip_bytes({"Content/Graphics/Atlases/Gameplay.meta": b"META_BYTES"})
        boundary = "----CouchmixByodZip"
        mp = _multipart_body(boundary, [("file", "celeste_assets.zip", bundle, "application/zip")])
        st2, _h, raw2 = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(st2, 200, raw2)
        res2 = json.loads(raw2)
        self.assertTrue(res2["ok"])
        self.assertTrue(res2["ready"])
        self.assertEqual(res2["missing_files"], [])
        self.assertEqual(len(byod_calls), 2)

        # Verify server status() reflects targeted BYOD metadata and updated present/missing lists
        st = srv.status()
        self.assertEqual(st["target_game_id"], "pm-celeste-1234")
        self.assertEqual(st["target_name"], "Celeste <BYOD>")
        self.assertEqual(st["present_files"], ["Celeste.exe", "Content/Graphics/Atlases/Gameplay.meta"])
        self.assertEqual(st["missing_files"], [])
        self.assertEqual(len(st["drops"]), 2)

    def test_byod_rejected_drop_does_not_mark_missing_file_present(self):
        def failing_byod(_gid, _paths):
            raise RuntimeError("refused protected file")

        srv = self._start_server(
            target_game_id="pm-balatro",
            target_name="Balatro",
            required_files=["gamedata/Balatro.exe"],
            on_byod_drop=failing_byod,
        )
        st_code, _h, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=b"BAD",
            headers={"X-Filename": "Balatro.exe"},
        )
        self.assertEqual(st_code, 200, raw)
        body = json.loads(raw)
        self.assertFalse(body["ok"])
        self.assertIn("refused protected file", body["error"])
        st = srv.status()
        self.assertEqual(st["present_files"], [])
        self.assertEqual(st["missing_files"], ["gamedata/Balatro.exe"])


if __name__ == "__main__":
    unittest.main()
