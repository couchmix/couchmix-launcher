"""Unit and live loopback HTTP tests for QR LAN Drop, Companion Auth & Auto-Identification.

Covers Milestone 023 Wave 1.2 + Waves 1-4 hardening:
  - `console/library/identify.py`: GB, GBC, GBA, NES, SNES (LoROM, HiROM,
    512-byte copier header), Genesis (`.md`/`.gen`/`.smd`, overseas/domestic
    titles, `README.md` rejection), Arcade (`.fba` & ROMset `.zip`), `.tic`,
    `.love` (`conf.lua` title), `.swf` (`FWS`/`CWS`/`ZWS`), `.pck` (Godot 3 &
    Godot 4), Godot desktop `.zip`, HTML5 `.zip`, compound ROM/cart `.zip`,
    `.cmx`, unsupported `.exe`/`.dmg`/`.p8`, hashing, and `lookup_cover_url`.
  - `console/library/lan_drop.py`: `LanDropServer` start/stop lifecycle,
    reserved port refusal, idle timeout auto-stop, 403 on bad/missing/non-ASCII
    token with zero token leakage, 413 on oversized upload, 507 on low free-space
    reserve (pre-staging and mid-stream), concurrent connection cap (503) &
    pre-auth timeout + socket cleanup on `stop()`, concurrent same-filename
    uploads without race, `stop()` aborting in-flight uploads without leaking
    `staging_dir`, slow uploads refreshing idle timer, HTTP/1.1 chunked
    transfer-encoding, corrupt archive exception handling (400), general
    `on_drop`, targeted PortMaster BYOD `on_byod_drop`, and token-gated
    companion auth mode for RetroAchievements and GOG.com.
"""

import collections
import hashlib
import http.client
import io
import json
import lzma
import os
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
import zlib
from unittest import mock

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


def _make_nes_rom(size=256, fill=b"\x00"):
    return b"NES\x1a" + b"\x02\x01\x00\x00" + (fill * (size - 8))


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


def _encode_chunked(chunks, *, trailers=None, ext=""):
    out = bytearray()
    for idx, data in enumerate(chunks):
        suffix = ext if idx == 0 and ext else ""
        out += f"{len(data):x}{suffix}\r\n".encode("ascii")
        out += data + b"\r\n"
    out += b"0\r\n"
    if trailers:
        for k, v in trailers.items():
            out += f"{k}: {v}\r\n".encode("ascii")
    out += b"\r\n"
    return bytes(out)


def _http_request(port, method, path, body=None, headers=None, timeout=5.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


def _raw_http_exchange(port, raw_bytes, timeout=5.0):
    """Send raw wire bytes over TCP and parse `(status_code, raw_response_bytes)`."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(raw_bytes)
        chunks = []
        while True:
            try:
                part = sock.recv(8192)
            except OSError:
                break
            if not part:
                break
            chunks.append(part)
    full = b"".join(chunks)
    if not full:
        return None, b""
    first_line = full.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = first_line.split(" ", 2)
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    body = full.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in full else b""
    return status, body


def _make_unsupported_method_zip(filename, payload):
    """Build a valid ZIP whose entry uses unsupported compress_type 98 (triggers NotImplementedError)."""
    raw = bytearray(_zip_bytes({filename: payload}))
    # Patch local file header compression method (offset 8..10) and central directory (PK\x01\x02 + 10..12)
    struct.pack_into("<H", raw, 8, 98)
    cd_pos = raw.index(b"PK\x01\x02")
    struct.pack_into("<H", raw, cd_pos + 10, 98)
    return bytes(raw)


_DiskUsage = collections.namedtuple("_DiskUsage", ("total", "used", "free"))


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
            reserve_bytes=0,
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

        # Handler starts with short pre-auth timeout (5s) and promotes to 30s post-auth
        self.assertEqual(srv._make_handler().timeout, lan_drop.PRE_AUTH_TIMEOUT_S)
        self.assertEqual(lan_drop.PRE_AUTH_TIMEOUT_S, 5.0)
        self.assertEqual(lan_drop.DEFAULT_SOCKET_TIMEOUT_S, 30.0)
        self.assertEqual(lan_drop.MAX_CONCURRENT_CONNECTIONS, 8)
        self.assertEqual(lan_drop.DEFAULT_RESERVE_BYTES, 256 * 1024 * 1024)

        # Wait for idle watchdog to auto-stop
        deadline = time.monotonic() + 3.0
        while srv.active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(srv.active)
        self.assertIsNone(srv.status()["url"])
        # Staging dir is cleaned up on idle-watchdog stop
        self.assertFalse(os.path.exists(self.staging))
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
            ("POST", f"/drop/{bad_token}/auth"),
            ("GET", "/drop/"),
        ):
            status, _hdrs, raw = _http_request(srv.port, method, path)
            self.assertEqual(status, 403, f"{method} {path}")
            text = raw.decode("utf-8")
            self.assertNotIn(srv.token, text)
            self.assertNotIn(bad_token, text)

    def test_non_ascii_token_returns_clean_403(self):
        srv = self._start_server()
        # Direct unit check on _verify_token with non-ASCII & surrogate strings
        self.assertFalse(srv._verify_token("bad-\u00e9-token"))
        self.assertFalse(srv._verify_token("\ud800surrogate"))
        self.assertFalse(srv._verify_token(None))

        # Live wire request containing raw 0xe9 byte in path (decoded as latin-1 by stdlib)
        for wire in (
            b"GET /drop/\xe9/ HTTP/1.1\r\nHost: localhost\r\n\r\n",
            b"POST /drop/\xe9/upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n",
            b"POST /drop/\xff\xfe/auth HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n",
        ):
            status, body = _raw_http_exchange(srv.port, wire)
            self.assertEqual(status, 403, f"expected 403 for {wire!r}, got {status} {body!r}")
            obj = json.loads(body)
            self.assertFalse(obj["ok"])
            self.assertEqual(obj["error"], "forbidden")
            self.assertNotIn(srv.token, body.decode("utf-8", "replace"))

    def test_concurrent_connection_cap_503_and_stop_closes_held_sockets(self):
        srv = self._start_server()
        held = []
        try:
            # Fill all MAX_CONCURRENT_CONNECTIONS (8) slots with unauthenticated idle sockets
            for _ in range(lan_drop.MAX_CONCURRENT_CONNECTIONS):
                s = socket.create_connection(("127.0.0.1", srv.port), timeout=2.0)
                s.sendall(b"G")  # partial request line, never completes headers
                held.append(s)

            # Wait briefly until server has accepted and registered all 8 sockets
            deadline = time.monotonic() + 2.0
            while len(srv._active_sockets) < lan_drop.MAX_CONCURRENT_CONNECTIONS and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(srv._active_sockets), lan_drop.MAX_CONCURRENT_CONNECTIONS)

            # 9th concurrent connection MUST be immediately rejected with HTTP 503
            status, body = _raw_http_exchange(
                srv.port,
                f"GET /drop/{srv.token} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("ascii"),
                timeout=2.0,
            )
            self.assertEqual(status, 503, body)
            obj = json.loads(body)
            self.assertFalse(obj["ok"])
            self.assertEqual(obj["error"], "server_busy")

            # Calling stop() must immediately shut down & close all held client sockets
            srv.stop()
            self.assertEqual(len(srv._active_sockets), 0)
            for s in held:
                s.settimeout(1.0)
                try:
                    data = s.recv(1024)
                    self.assertEqual(data, b"")
                except (ConnectionResetError, BrokenPipeError, OSError):
                    pass
        finally:
            for s in held:
                try:
                    s.close()
                except OSError:
                    pass

    def test_pre_auth_slowloris_header_deadline_closes_connection(self):
        srv = self._start_server(pre_auth_timeout_s=0.35)
        with socket.create_connection(("127.0.0.1", srv.port), timeout=2.0) as sock:
            sock.settimeout(1.5)
            # Trickle 1 byte every 0.1s; total exceeds 0.35s pre-auth budget
            start = time.monotonic()
            closed = False
            for ch in b"GET /drop/nope HTTP/1.1\r\nHost: x\r\n\r\n":
                try:
                    sock.sendall(bytes([ch]))
                except OSError:
                    closed = True
                    break
                time.sleep(0.1)
                if time.monotonic() - start > 1.2:
                    break
            if not closed:
                try:
                    data = sock.recv(1024)
                    closed = (data == b"")
                except OSError:
                    closed = True
            self.assertTrue(closed, "Slowloris pre-auth socket should have been terminated")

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

    def test_concurrent_same_filename_uploads_never_race_or_overwrite(self):
        n_clients = 4
        barrier = threading.Barrier(n_clients, timeout=5.0)
        seen_lock = threading.Lock()
        seen_payloads = []

        def on_drop(staged_path, ident):
            # Synchronize all 4 handlers while files are live on disk to catch any collision
            barrier.wait()
            with open(staged_path, "rb") as f:
                data = f.read()
            with seen_lock:
                seen_payloads.append((staged_path, os.path.basename(staged_path), data, ident["sha256"]))
            os.unlink(staged_path)
            return {"status": "installed", "id": ident["sha256"][:16]}

        srv = self._start_server(on_drop=on_drop)
        roms = [_make_nes_rom(4096, fill=bytes([0x10 + i])) for i in range(n_clients)]
        expected_shas = {hashlib.sha256(r).hexdigest() for r in roms}
        results = [None] * n_clients
        errors = []

        def worker(idx):
            try:
                st, _h, raw = _http_request(
                    srv.port,
                    "POST",
                    f"/drop/{srv.token}/upload",
                    body=roms[idx],
                    headers={"X-Filename": "game.nes", "Content-Type": "application/octet-stream"},
                    timeout=8.0,
                )
                results[idx] = (st, json.loads(raw))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(seen_payloads), n_clients)
        # Every staged path was unique, preserved exact basename "game.nes", and matched its ROM bytes
        staged_paths = {p for p, _, _, _ in seen_payloads}
        self.assertEqual(len(staged_paths), n_clients)
        for _p, base, data, sha in seen_payloads:
            self.assertEqual(base, "game.nes")
            self.assertEqual(hashlib.sha256(data).hexdigest(), sha)
        self.assertEqual({sha for _, _, _, sha in seen_payloads}, expected_shas)

        for idx, (st, obj) in enumerate(results):
            self.assertEqual(st, 200, obj)
            self.assertTrue(obj["ok"], obj)
            self.assertEqual(obj["drop"]["sha256"], hashlib.sha256(roms[idx]).hexdigest())

    def test_stop_aborts_inflight_upload_and_never_leaks_staging_dir(self):
        drop_calls = []

        def on_drop(staged_path, ident):
            drop_calls.append((staged_path, ident))
            return {"status": "installed"}

        srv = self._start_server(on_drop=on_drop)
        with socket.create_connection(("127.0.0.1", srv.port), timeout=2.0) as sock:
            sock.settimeout(2.0)
            hdr = (
                f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
                f"Host: 127.0.0.1\r\n"
                f"X-Filename: slow.nes\r\n"
                f"Content-Length: 200000\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(hdr + _make_nes_rom(1024))

            # Wait until handler has entered the in-flight upload state
            deadline = time.monotonic() + 2.0
            while srv._inflight_uploads < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertGreaterEqual(srv._inflight_uploads, 1)

            # Stop the server mid-upload
            srv.stop()

            # Try writing more bytes — socket must be closed or aborted
            try:
                sock.sendall(b"\x00" * 4096)
            except OSError:
                pass
            time.sleep(0.1)

        self.assertFalse(srv.active)
        self.assertEqual(srv._inflight_uploads, 0)
        self.assertEqual(drop_calls, [], "on_drop must never run after stop() begins")
        self.assertFalse(os.path.exists(self.staging), "staging_dir must not be recreated or leaked")

    def test_slow_upload_refreshes_idle_timeout_activity(self):
        received = []

        def on_drop(staged_path, ident):
            with open(staged_path, "rb") as f:
                received.append((f.read(), ident["sha256"]))
            return {"status": "installed"}

        srv = self._start_server(idle_timeout_s=0.35, on_drop=on_drop)
        rom = _make_nes_rom(6144, fill=b"\x42")
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5.0) as sock:
            sock.settimeout(5.0)
            hdr = (
                f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
                f"Host: 127.0.0.1\r\n"
                f"X-Filename: slow_legit.nes\r\n"
                f"Content-Length: {len(rom)}\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(hdr)
            # Send 6 chunks spaced 0.12s apart (~0.72s total > 0.35s idle_timeout_s)
            for off in range(0, len(rom), 1024):
                sock.sendall(rom[off: off + 1024])
                time.sleep(0.12)
            chunks = []
            while True:
                part = sock.recv(4096)
                if not part:
                    break
                chunks.append(part)
        resp_raw = b"".join(chunks)
        first_line = resp_raw.split(b"\r\n", 1)[0].decode("latin-1")
        body = json.loads(resp_raw.split(b"\r\n\r\n", 1)[1])
        self.assertIn(" 200 ", first_line, resp_raw)
        self.assertTrue(body["ok"], body)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], rom)

    def test_corrupt_archive_exceptions_return_clean_400(self):
        srv = self._start_server()

        # 1. ZIP entry with unsupported compression method 98 (raises NotImplementedError in zipfile)
        evil_zip = _make_unsupported_method_zip("game.gba", _make_gba_rom("BADCOMP"))
        status, _hdrs, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=evil_zip,
            headers={"X-Filename": "evil.zip", "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 400, raw)
        obj = json.loads(raw)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"], "invalid_archive")
        self.assertNotIn(self.staging, raw.decode("utf-8"))
        self.assertEqual(os.listdir(self.staging), [])

        # 2. lzma.LZMAError raised inside identify.identify_file
        with mock.patch.object(identify, "identify_file", side_effect=lzma.LZMAError("corrupt lzma")):
            status2, _h2, raw2 = _http_request(
                srv.port,
                "POST",
                f"/drop/{srv.token}/upload",
                body=_make_nes_rom(),
                headers={"X-Filename": "corrupt.zip", "Content-Type": "application/octet-stream"},
            )
        self.assertEqual(status2, 400, raw2)
        self.assertEqual(json.loads(raw2)["error"], "invalid_archive")
        self.assertEqual(os.listdir(self.staging), [])

    def test_chunked_transfer_encoding_raw_multipart_and_limits(self):
        received = []

        def on_drop(staged_path, ident):
            with open(staged_path, "rb") as f:
                received.append((os.path.basename(staged_path), f.read(), ident["sha256"]))
            return {"status": "installed"}

        srv = self._start_server(max_upload_bytes=128 * 1024, on_drop=on_drop)

        # 1. Raw X-Filename chunked upload across multiple chunks + extension + trailer
        rom = _make_gba_rom("CHUNKED GBA", game_code="CHNK") + (b"\x5A" * 70_000)
        chunked_raw = _encode_chunked(
            [rom[:512], rom[512:30_000], rom[30_000:]],
            ext=";ext=1",
            trailers={"X-Checksum": "ok"},
        )
        wire = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: chunked_game.gba\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"Content-Type: application/octet-stream\r\n"
            f"\r\n"
        ).encode("ascii") + chunked_raw
        st, body = _raw_http_exchange(srv.port, wire)
        self.assertEqual(st, 200, body)
        res = json.loads(body)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["drop"]["adapter"], "libretro-gba")
        self.assertEqual(res["drop"]["title"], "CHUNKED GBA")
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], "chunked_game.gba")
        self.assertEqual(received[0][1], rom)
        self.assertEqual(received[0][2], hashlib.sha256(rom).hexdigest())

        # 2. Multipart chunked upload
        nes_rom = _make_nes_rom(4096, fill=b"\x33")
        boundary = "----ChunkedMP"
        mp = _multipart_body(boundary, [("file", "chunked_mp.nes", nes_rom, "application/octet-stream")])
        chunked_mp = _encode_chunked([mp[:77], mp[77:512], mp[512:]])
        wire_mp = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
            f"\r\n"
        ).encode("ascii") + chunked_mp
        st_mp, body_mp = _raw_http_exchange(srv.port, wire_mp)
        self.assertEqual(st_mp, 200, body_mp)
        res_mp = json.loads(body_mp)
        self.assertTrue(res_mp["ok"], res_mp)
        self.assertEqual(len(received), 2)
        self.assertEqual(received[1][1], nes_rom)

        # 3. Chunked exceeding max_upload_bytes -> 413
        too_big = _encode_chunked([b"X" * (70 * 1024), b"Y" * (70 * 1024)])
        wire_413 = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: huge.gba\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
        ).encode("ascii") + too_big
        st_413, body_413 = _raw_http_exchange(srv.port, wire_413)
        self.assertEqual(st_413, 413, body_413)
        self.assertEqual(json.loads(body_413)["error"], "payload_too_large")

        # 4. Malformed hex chunk size -> 400
        wire_bad = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: broken.gba\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
            f"ZZZZ\r\nhello\r\n0\r\n\r\n"
        ).encode("ascii")
        st_bad, body_bad = _raw_http_exchange(srv.port, wire_bad)
        self.assertEqual(st_bad, 400, body_bad)
        self.assertEqual(json.loads(body_bad)["error"], "bad_chunked")

    def test_low_disk_reserve_rejects_pre_staging_and_mid_stream_with_507(self):
        reserve = 256 * 1024 * 1024
        srv = self._start_server(reserve_bytes=reserve)

        # 1. Pre-staging Content-Length check: free - content_length < reserve -> 507
        with mock.patch.object(
            shutil, "disk_usage", return_value=_DiskUsage(total=1 << 30, used=1 << 30, free=reserve + 100)
        ):
            st, _h, raw = _http_request(
                srv.port,
                "POST",
                f"/drop/{srv.token}/upload",
                body=_make_nes_rom(512),
                headers={"X-Filename": "no_space.nes", "Content-Type": "application/octet-stream"},
            )
        self.assertEqual(st, 507, raw)
        obj = json.loads(raw)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"], "insufficient_storage")
        self.assertEqual(os.listdir(self.staging), [])

        # 2. Mid-stream periodic check during chunked transfer -> aborts with 507 & deletes partial temp file
        calls = {"n": 0}

        def shrinking_disk(_path):
            calls["n"] += 1
            if calls["n"] <= 2:
                return _DiskUsage(total=1 << 31, used=0, free=reserve + (64 << 20))
            return _DiskUsage(total=1 << 31, used=1 << 31, free=reserve - 1)

        # Patch check interval to 32 KiB so test runs fast without allocating 8 MiB
        payload_chunks = [b"\xAA" * (24 * 1024) for _ in range(4)]
        chunked_wire = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: mid_drop.gba\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
        ).encode("ascii") + _encode_chunked(payload_chunks)

        with mock.patch.object(shutil, "disk_usage", side_effect=shrinking_disk), \
             mock.patch.object(lan_drop, "FREE_SPACE_CHECK_INTERVAL_BYTES", 32 * 1024):
            st2, body2 = _raw_http_exchange(srv.port, chunked_wire)
        self.assertEqual(st2, 507, body2)
        self.assertGreaterEqual(calls["n"], 3)
        self.assertEqual(json.loads(body2)["error"], "insufficient_storage")
        self.assertEqual(os.listdir(self.staging), [])

    def test_companion_auth_mode_retroachievements_and_redaction(self):
        submissions = []

        def on_auth(mode, payload):
            submissions.append((mode, dict(payload)))
            if payload.get("token") == "TRIGGER_ERR_SECRET_999":
                raise RuntimeError(f"upstream rejected token={payload['token']}")
            return {"ok": True, "username": payload["username"]}

        srv = self._start_server(auth_mode="retroachievements", on_auth_submit=on_auth)
        self.assertEqual(srv.status()["auth_mode"], "retroachievements")
        self.assertFalse(srv.status()["auth_completed"])

        # GET /drop/<token> serves mobile RA form with settings link
        st_page, _h, raw_page = _http_request(srv.port, "GET", f"/drop/{srv.token}")
        self.assertEqual(st_page, 200)
        page = raw_page.decode("utf-8")
        self.assertIn("Link RetroAchievements", page)
        self.assertIn("https://retroachievements.org/settings", page)
        self.assertIn('name="username"', page)
        self.assertIn('name="token"', page)

        # File uploads are disabled while in companion auth mode
        st_up, _h, _raw_up = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=b"1234",
            headers={"X-Filename": "nope.nes"},
        )
        self.assertEqual(st_up, 404)

        # Missing credentials rejected with 400
        st_bad, _h, raw_bad = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=json.dumps({"username": "Player1", "token": ""}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad, 400)
        self.assertEqual(json.loads(raw_bad)["error"], "bad_credentials")

        # Callback error redacts submitted secret token completely
        st_err, _h, raw_err = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=json.dumps({"username": "Player1", "token": "TRIGGER_ERR_SECRET_999"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_err, 400)
        self.assertNotIn("TRIGGER_ERR_SECRET_999", raw_err.decode("utf-8"))
        self.assertIn("[REDACTED]", raw_err.decode("utf-8"))

        # Valid submission succeeds, calls on_auth_submit, and never echoes secret
        secret_key = "RA_WEB_API_SECRET_KEY_XYZ"
        st_ok, _h, raw_ok = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=json.dumps({"username": "RetroHero", "token": secret_key}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_ok, 200, raw_ok)
        res_ok = json.loads(raw_ok)
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["linked"])
        self.assertEqual(res_ok["username"], "RetroHero")
        self.assertNotIn(secret_key, raw_ok.decode("utf-8"))
        self.assertEqual(submissions[-1], ("retroachievements", {"username": "RetroHero", "token": secret_key}))

        # status() reflects completion without leaking secrets
        st_now = srv.status()
        self.assertTrue(st_now["auth_completed"])
        self.assertEqual(st_now["auth_username"], "RetroHero")
        self.assertNotIn(secret_key, json.dumps(st_now))

    def test_companion_auth_mode_gog_code_extraction_and_security(self):
        submissions = []

        def on_auth(mode, payload):
            submissions.append((mode, dict(payload)))
            return {"ok": True, "username": "GogPlayer"}

        gog_auth_url = "https://auth.gog.com/auth?client_id=46899977096215655&response_type=code&state=ST99"
        srv = self._start_server(
            auth_mode="gog",
            auth_url=gog_auth_url,
            on_auth_submit=on_auth,
        )

        # GET /drop/<token> serves 1-tap GOG sign-in button + redirect paste form
        st_page, _h, raw_page = _http_request(srv.port, "GET", f"/drop/{srv.token}")
        self.assertEqual(st_page, 200)
        page = raw_page.decode("utf-8")
        self.assertIn("Sign in on GOG.com", page)
        self.assertIn("https://auth.gog.com/auth?client_id=46899977096215655&amp;response_type=code&amp;state=ST99", page)

        # Unsafe javascript: auth_url is never rendered as an href
        unsafe_page = lan_drop._render_auth_page("gog", "javascript:alert(1)")
        self.assertNotIn("javascript:alert", unsafe_page)

        # 1. Full redirect URL pasted -> extracts ?code=... and ?state=... automatically
        secret_code = "GOG_AUTH_CODE_SECRET_555"
        redir = f"https://embed.gog.com/on_login_success?origin=client&code={secret_code}&state=ST99"
        st_ok, _h, raw_ok = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=json.dumps({"redirect_url": redir}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_ok, 200, raw_ok)
        res = json.loads(raw_ok)
        self.assertTrue(res["ok"])
        self.assertEqual(res["auth_mode"], "gog")
        self.assertEqual(res["username"], "GogPlayer")
        self.assertNotIn(secret_code, raw_ok.decode("utf-8"))
        self.assertEqual(
            submissions[0],
            ("gog", {"code": secret_code, "redirect_url": redir, "state": "ST99"}),
        )

        # 2. Raw authorization code submitted via HTML form-urlencoded also works
        raw_code = "DIRECT_GOG_CODE_888"
        form_body = urllib.parse.urlencode({"redirect_url": raw_code}).encode("utf-8")
        st_form, _h, raw_form = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=form_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        self.assertEqual(st_form, 200, raw_form)
        self.assertEqual(submissions[1], ("gog", {"code": raw_code, "redirect_url": ""}))
        self.assertNotIn(raw_code, raw_form.decode("utf-8"))

        # 3. Redirect URL missing ?code= is cleanly rejected with 400
        st_miss, _h, raw_miss = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/auth",
            body=json.dumps({"redirect_url": "https://embed.gog.com/on_login_success?origin=client"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_miss, 400, raw_miss)
        self.assertEqual(json.loads(raw_miss)["error"], "bad_code")

        # 4. Invalid auth_mode raises ValueError
        with self.assertRaises(ValueError):
            lan_drop.LanDropServer(self.staging, auth_mode="invalid_provider")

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
