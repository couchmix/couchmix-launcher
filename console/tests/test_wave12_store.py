"""Offline end-to-end tests for Milestone 023 (Wave 1 & Wave 2) store, fetch,
catalog, QR LAN Drop, PortMaster BYOD, and supervisor wire protocol wiring.
"""

import io
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import fetch, store, urls, validate  # noqa: E402
from runner import manifest as mf  # noqa: E402
from supervisor import couchmix_supervisor  # noqa: E402

PNG_TINY = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for key, data in entries.items():
            if isinstance(key, zipfile.ZipInfo):
                z.writestr(key, data)
            else:
                z.writestr(key, data)
    return buf.getvalue()


def _make_gba_rom(title="POCKET QUEST", game_code="PQ01", size=4096):
    buf = bytearray(size)
    t = title.encode("ascii")[:12].ljust(12, b"\x00")
    c = game_code.encode("ascii")[:4].ljust(4, b"0")
    buf[0x00A0:0x00AC] = t
    buf[0x00AC:0x00B0] = c
    return bytes(buf)


def _make_genesis_rom(title="SONIC HOMEBREW", size=4096):
    buf = bytearray(size)
    buf[0x100:0x110] = b"SEGA MEGA DRIVE "
    t = title.encode("ascii")[:48].ljust(48, b" ")
    buf[0x120:0x150] = t
    buf[0x150:0x180] = t
    return bytes(buf)


def _make_swf(body=b"\x00" * 64):
    return b"CWS\x0a" + struct.pack("<I", 8 + len(body)) + body


def _make_godot_pck(major=4, minor=3, patch=0, fmt_ver=2):
    header = struct.pack("<4s4I", b"GDPC", fmt_ver, major, minor, patch)
    return header + b"\x00" * 128


def _make_portmaster_zip(slug, sh_name, extra_files=None):
    files = {
        sh_name: f"#!/bin/sh\necho running {slug}\n".encode("utf-8"),
        f"{slug}/port.json": json.dumps({"version": 3, "name": f"{slug}.zip", "attr": {"title": slug}}).encode("utf-8"),
    }
    if extra_files:
        files.update(extra_files)
    return _zip_bytes(files)


def _multipart_body(boundary, field_name, filename, data):
    b = boundary.encode("ascii")
    return (
        b"--" + b + b"\r\n"
        + f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode("utf-8")
        + b"Content-Type: application/octet-stream\r\n\r\n"
        + data
        + b"\r\n--" + b + b"--\r\n"
    )


class FakeWave12Server:
    """Local loopback HTTP server serving Homebrew Hub, TIC-80 Surf, PortMaster,
    and Wave 1/2 wrapping fixtures with zero internet access."""

    def __init__(self):
        self.blobs = {}
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, ctype, data):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", '"test-etag-1"')
                self.end_headers()
                self.wfile.write(data)

            def _json(self, code, obj):
                self._send(code, "application/json", json.dumps(obj).encode("utf-8"))

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                path = u.path

                if path.startswith("/covers/"):
                    return self._send(200, "image/png", PNG_TINY)

                if path == "/hh/api/search":
                    return self._json(200, {
                        "entries": [
                            {
                                "slug": "apotris-test",
                                "title": "Apotris Test",
                                "developer": "akouzoukos",
                                "platform": "gba",
                                "description": "Falling-block puzzle homebrew for GBA.",
                                "filename": "apotris.gba",
                                "download_url": f"{parent.base}/files/apotris.gba",
                                "cover_url": f"{parent.base}/covers/apotris.png",
                                "tags": ["puzzle", "arcade"],
                                "updated_at": "2026-01-01",
                            }
                        ]
                    })

                if path == "/hh/api/entry/apotris-test.json":
                    return self._json(200, {
                        "entry": {
                            "slug": "apotris-test",
                            "title": "Apotris Test",
                            "developer": "akouzoukos",
                            "platform": "gba",
                            "description": "Falling-block puzzle homebrew for GBA.",
                            "filename": "apotris.gba",
                            "download_url": f"{parent.base}/files/apotris.gba",
                            "cover_url": f"{parent.base}/covers/apotris.png",
                            "tags": ["puzzle", "arcade"],
                            "updated_at": "2026-01-01",
                        }
                    })

                if path == "/tic80/play":
                    return self._json(200, {
                        "carts": [
                            {
                                "id": "9001",
                                "title": "Surf Racer 80",
                                "author": "nesbox",
                                "description": "Tiny 60fps arcade racer.",
                                "filename": "surf-racer.tic",
                                "download_url": f"{parent.base}/files/surf-racer.tic",
                                "cover_url": f"{parent.base}/covers/surf-racer.png",
                                "players": 2,
                                "tags": ["racing", "arcade"],
                                "updated_at": "2026-02-02",
                            }
                        ]
                    })

                if path == "/pm/ports.json":
                    return self._json(200, {
                        "ports": {
                            "hydracastlelabyrinth.zip": {
                                "name": "hydracastlelabyrinth.zip",
                                "attr": {
                                    "title": "Hydra Castle Labyrinth",
                                    "porter": "PortMaster Team",
                                    "desc": "Freeware action Metroidvania.",
                                    "rtr": True,
                                    "genres": ["action", "platformer"],
                                    "arch": ["aarch64"],
                                },
                                "source": {
                                    "url": f"{parent.base}/files/hydracastlelabyrinth.zip",
                                    "date_updated": "2026-01-10",
                                },
                                "cover_url": f"{parent.base}/covers/hydra.png",
                            },
                            "balatro.zip": {
                                "name": "balatro.zip",
                                "attr": {
                                    "title": "Balatro",
                                    "porter": "LocalThunk / PortMaster",
                                    "desc": "Poker roguelike deckbuilder (BYOD).",
                                    "rtr": False,
                                    "inst": "Drop Balatro.exe into gamedata/ via QR LAN Drop.",
                                    "required_files": ["gamedata/Balatro.exe"],
                                    "genres": ["roguelike", "card"],
                                    "arch": ["aarch64"],
                                },
                                "source": {
                                    "url": f"{parent.base}/files/balatro.zip",
                                    "date_updated": "2026-02-15",
                                },
                                "cover_url": f"{parent.base}/covers/balatro.png",
                            },
                        }
                    })

                if path.startswith("/files/"):
                    key = path[len("/files/"):]
                    if key in parent.blobs:
                        return self._send(200, "application/octet-stream", parent.blobs[key])
                    return self._json(404, {"error": "not_found"})

                return self._json(404, {"error": "not_found"})

            def log_message(self, fmt, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class DummyEvents:
    def __init__(self):
        self.lines = []

    def write(self, event, **fields):
        self.lines.append(json.dumps({"event": event, **fields}))


class DummySupervisor:
    def __init__(self, tmp, allow_web=True):
        self.lock = threading.RLock()
        self.events = DummyEvents()
        self.broadcasts = []
        self.game = None
        self.failures = {}
        self.caps = dict(validate.CAPS)
        self.args = types.SimpleNamespace(
            library=os.path.join(tmp, "library"),
            downloads=os.path.join(tmp, "downloads"),
            saves=os.path.join(tmp, "saves"),
            caches=os.path.join(tmp, "caches"),
            profiles=os.path.join(tmp, "profiles.json"),
            accounts=os.path.join(tmp, "accounts"),
            results=os.path.join(tmp, "results"),
            runtime_dir=os.path.join(tmp, "run"),
            profile="default",
            fetch_python=sys.executable,
            download_stall=10.0,
            download_reserve=1 << 20,
            scope=False,
            allow_private=True,
            itch_client_id="",
            itch_allow_web=allow_web,
            lan_drop_bind_host="127.0.0.1",
        )
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        os.makedirs(self.args.results, exist_ok=True)

    def broadcast(self, msg, droppable=False):
        self.broadcasts.append(msg)

    def running_game_id(self):
        return None


class Wave12StoreIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave12-test-")
        self.srv = FakeWave12Server()

        # Symlink zip for Godot desktop extraction security test
        sym_info = zipfile.ZipInfo("evil_link")
        sym_info.create_system = 3
        sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16

        self.srv.blobs.update({
            "apotris.gba": _make_gba_rom("APOTRIS", "APTR"),
            "surf-racer.tic": b"TIC80_CART_DATA" * 32,
            "hydracastlelabyrinth.zip": _make_portmaster_zip(
                "hydracastlelabyrinth",
                "Hydra Castle Labyrinth.sh",
                extra_files={"hydracastlelabyrinth/game.bin": b"FREEWARE_DATA"},
            ),
            "balatro.zip": _make_portmaster_zip(
                "balatro",
                "Balatro.sh",
                extra_files={"gamedata/README.txt": b"Drop Balatro.exe here"},
            ),
            "sonic-homebrew.md": _make_genesis_rom("SONIC HOMEBREW"),
            "arcade-romset.zip": _zip_bytes({
                "201-p1.p1": b"\x01" * 256,
                "201-s1.s1": b"\x02" * 256,
                "201-c1.c1": b"\x03" * 256,
            }),
            "flash-hero.swf": _make_swf(b"\x11" * 128),
            "flash-hero.swf.zip": _zip_bytes({"flash-hero.swf": _make_swf(b"\x22" * 128)}),
            "godot4-win64.zip": _zip_bytes({
                "SpaceGame.exe": b"MZ" + b"\x00" * 512,
                "SpaceGame.pck": _make_godot_pck(4, 3, 0),
                "README.txt": b"Windows export",
            }),
            "godot3-linux.zip": _zip_bytes({
                "RetroGame.x86_64": b"\x7fELF" + b"\x00" * 512,
                "RetroGame.pck": _make_godot_pck(3, 5, 2),
            }),
            "godot4-symlink.zip": _zip_bytes({
                "Good.pck": _make_godot_pck(4, 2, 1),
                sym_info: b"/etc/passwd",
            }),
        })

        self._env_keys = (
            "COUCHMIX_HOMEBREW_HUB_API_BASE",
            "COUCHMIX_TIC80_BASE_URL",
            "COUCHMIX_PORTMASTER_MANIFEST_URL",
        )
        self._old_env = {k: os.environ.get(k) for k in self._env_keys}
        os.environ["COUCHMIX_HOMEBREW_HUB_API_BASE"] = f"{self.srv.base}/hh/api"
        os.environ["COUCHMIX_TIC80_BASE_URL"] = f"{self.srv.base}/tic80"
        os.environ["COUCHMIX_PORTMASTER_MANIFEST_URL"] = f"{self.srv.base}/pm/ports.json"

    def tearDown(self):
        self.srv.close()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _wait_dl(self, sup, lib, gid, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with sup.lock:
                if lib.dl is None and lib.games[gid]["state"] != "downloading":
                    return dict(lib.games[gid])
            time.sleep(0.05)
        self.fail(f"download timed out for {gid}")

    def test_catalog_list_info_add_homebrew_hub_and_tic80_surf(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # Homebrew Hub list + info + add
            hh_list = lib.cmd_catalog_list({"catalog": "homebrew_hub"})
            self.assertTrue(hh_list["ok"], hh_list)
            self.assertEqual(hh_list["catalog"], "homebrew_hub")
            self.assertEqual(len(hh_list["games"]), 1)
            self.assertFalse(hh_list["games"][0]["installed"])

            hh_info = lib.cmd_catalog_game_info({"catalog": "homebrew_hub", "item_id": "apotris-test"})
            self.assertTrue(hh_info["ok"], hh_info)
            self.assertEqual(hh_info["game"]["adapter"], "libretro-gba")
            self.assertTrue(os.path.isfile(hh_info["game"]["cover_path"]))

            r_hh = lib.cmd_catalog_add({"catalog": "homebrew_hub", "item_id": "apotris-test"})
            self.assertTrue(r_hh["ok"], r_hh)
            self.assertTrue(r_hh["started"], r_hh)
            rec_hh = self._wait_dl(sup, lib, r_hh["id"])
            self.assertEqual(rec_hh["state"], "installed", rec_hh)
            self.assertEqual(rec_hh["runtime"], "couchmix-libretro")
            self.assertEqual(rec_hh["adapter"], "libretro-gba")
            self.assertEqual(rec_hh["source"]["kind"], "homebrew_hub")
            self.assertEqual(rec_hh["normalized_url"], "hh://apotris-test")
            self.assertIsNone(lib.check_installed(r_hh["id"]))

            # Annotated list now reflects installed state
            hh_list_after = lib.cmd_catalog_list({"catalog": "homebrew_hub"})
            self.assertTrue(hh_list_after["games"][0]["installed"])
            self.assertEqual(hh_list_after["games"][0]["state"], "installed")
            self.assertEqual(hh_list_after["games"][0]["game_id"], r_hh["id"])

            # TIC-80 Surf list + info + add
            t_list = lib.cmd_catalog_list({"catalog": "tic80_surf"})
            self.assertTrue(t_list["ok"], t_list)
            self.assertEqual(len(t_list["games"]), 1)

            t_info = lib.cmd_catalog_game_info({"catalog": "tic80_surf", "item_id": "9001"})
            self.assertTrue(t_info["ok"], t_info)
            self.assertEqual(t_info["game"]["adapter"], "tic80")

            r_tic = lib.cmd_catalog_add({"catalog": "tic80_surf", "item_id": "9001"})
            self.assertTrue(r_tic["ok"], r_tic)
            self.assertTrue(r_tic["started"], r_tic)
            rec_tic = self._wait_dl(sup, lib, r_tic["id"])
            self.assertEqual(rec_tic["state"], "installed", rec_tic)
            self.assertEqual(rec_tic["runtime"], "couchmix-tic80")
            self.assertEqual(rec_tic["adapter"], "tic80")
            self.assertEqual(rec_tic["source"]["kind"], "tic80_surf")
            self.assertEqual(rec_tic["normalized_url"], "tic80://9001")
            self.assertIsNone(lib.check_installed(r_tic["id"]))

            # Model a Homebrew Hub install made before tags were saved.
            del lib.games[r_hh["id"]]["source"]["tags"]
            lib.write(lib.games[r_hh["id"]])
            lib.writer.flush(timeout=5.0)
            lib2 = store.Library(sup)
            self.addCleanup(lib2.close)
            lib2.reconcile()
            self.assertEqual(lib2.games[r_hh["id"]]["state"], "installed")
            self.assertEqual(lib2.games[r_tic["id"]]["state"], "installed")
            self.assertEqual(lib2.summary(lib2.games[r_hh["id"]])["tags"], [])
            self.assertTrue(lib2.cmd_catalog_list({"catalog": "homebrew_hub"})["ok"])
            summaries = {g["id"]: g for g in lib2.cmd_library({})["games"]}
            self.assertIn("puzzle", summaries[r_hh["id"]]["tags"])
            self.assertIn("racing", summaries[r_tic["id"]]["tags"])
            self.assertEqual(summaries[r_tic["id"]]["players"], 2)
        finally:
            lib.close()

    def test_portmaster_rtr_and_byod_lifecycle_with_reconcile(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            pm_all = lib.cmd_catalog_list({"catalog": "portmaster"})
            self.assertTrue(pm_all["ok"], pm_all)
            self.assertEqual(len(pm_all["games"]), 2)

            # 1. Ready-to-Run freeware PortMaster port installs directly to "installed"
            r_rtr = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "hydracastlelabyrinth"})
            self.assertTrue(r_rtr["ok"], r_rtr)
            self.assertFalse(r_rtr["needs_data"])
            rec_rtr = self._wait_dl(sup, lib, r_rtr["id"])
            self.assertEqual(rec_rtr["state"], "installed", rec_rtr)
            self.assertEqual(rec_rtr["runtime"], "couchmix-portmaster")
            self.assertEqual(rec_rtr["adapter"], "portmaster")
            self.assertEqual(rec_rtr["byod_missing"], [])
            self.assertIsNone(lib.check_installed(r_rtr["id"]))

            # 2. Commercial BYOD port installs wrapper -> transitions to "needs_data"
            r_byod = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "balatro"})
            self.assertTrue(r_byod["ok"], r_byod)
            self.assertTrue(r_byod["needs_data"])
            gid = r_byod["id"]
            rec_byod = self._wait_dl(sup, lib, gid)
            self.assertEqual(rec_byod["state"], "needs_data", rec_byod)
            self.assertEqual(rec_byod["byod_missing"], ["gamedata/Balatro.exe"])
            self.assertIn("Balatro.exe", rec_byod["byod_instructions"])

            # Launch is refused while state == "needs_data"
            chk_refused = lib.check_installed(gid)
            self.assertIsNotNone(chk_refused)
            self.assertEqual(chk_refused[0], "needs_data")

            # Reloading via reconcile() preserves "needs_data" and byod_missing
            lib.writer.flush(timeout=5.0)
            lib2 = store.Library(sup)
            lib2.reconcile()
            self.assertEqual(lib2.games[gid]["state"], "needs_data")
            self.assertEqual(lib2.games[gid]["byod_missing"], ["gamedata/Balatro.exe"])

            # Symlink asset is rejected by cmd_portmaster_install_data
            sym_src = os.path.join(self.tmp, "Balatro.exe.link")
            os.symlink("/etc/hostname", sym_src)
            r_sym = lib2.cmd_portmaster_install_data({"id": gid, "paths": [sym_src]})
            self.assertFalse(r_sym["ok"])
            self.assertEqual(lib2.games[gid]["state"], "needs_data")

            # Supplying real Balatro.exe transitions cleanly to "installed"
            real_exe = os.path.join(self.tmp, "Balatro.exe")
            with open(real_exe, "wb") as f:
                f.write(b"BALATRO_GAME_DATA" * 64)
            r_data = lib2.cmd_portmaster_install_data({"id": gid, "paths": [real_exe]})
            self.assertTrue(r_data["ok"], r_data)
            self.assertEqual(r_data["state"], "installed")
            self.assertEqual(r_data["missing_files"], [])
            self.assertEqual(lib2.games[gid]["state"], "installed")
            self.assertEqual(lib2.games[gid]["byod_missing"], [])
            self.assertTrue(os.path.isfile(os.path.join(lib2.cart(gid), "payload", "gamedata", "Balatro.exe")))
            self.assertIsNone(lib2.check_installed(gid))
        finally:
            lib.close()

    def test_fetch_wrapping_genesis_arcade_ruffle_and_godot_pck(self):
        lib_dir = os.path.join(self.tmp, "fetch-lib")
        dl_dir = os.path.join(self.tmp, "fetch-dl")
        os.makedirs(lib_dir, exist_ok=True)
        os.makedirs(dl_dir, exist_ok=True)

        def run_catalog_job(ident, filename, adapter, runtime, game_meta=None, godot_extract=False):
            gid = urls.game_id(ident)
            os.makedirs(os.path.join(lib_dir, gid), exist_ok=True)
            job = {
                "identity_url": ident,
                "download_url": f"{self.srv.base}/files/{filename}",
                "headers": {},
                "wrap": True,
                "source": {
                    "kind": "itch",
                    "adapter": adapter,
                    "runtime": runtime,
                    "filename": filename,
                    "godot_extract": godot_extract,
                },
                "game_meta": game_meta or {"name": filename},
                "allow_web": False,
            }
            job_file = os.path.join(self.tmp, f"job-{gid}.json")
            with open(job_file, "w", encoding="utf-8") as jf:
                json.dump(job, jf)
            proc = subprocess.run(
                [
                    sys.executable,
                    store.FETCH,
                    "--catalog-job", job_file,
                    "--id", gid,
                    "--library", lib_dir,
                    "--downloads", dl_dir,
                    "--reserve", str(1 << 20),
                    "--allow-private",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
            final = lines[-1] if lines else {}
            return proc.returncode, final, os.path.join(lib_dir, gid, "root")

        # 1. Genesis .md ROM
        rc, final, root = run_catalog_job("itch://9101", "sonic-homebrew.md", "libretro-genesis", "couchmix-libretro")
        self.assertEqual(rc, 0, final)
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["runtime"], "couchmix-libretro")
        self.assertEqual(man["adapter"], "libretro-genesis")
        self.assertEqual(man["payload"], "payload/sonic-homebrew.md")
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "sonic-homebrew.md")))

        # 2. Arcade .zip pass-through
        rc, final, root = run_catalog_job("itch://9102", "arcade-romset.zip", "libretro-arcade", "couchmix-libretro")
        self.assertEqual(rc, 0, final)
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["runtime"], "couchmix-libretro")
        self.assertEqual(man["adapter"], "libretro-arcade")
        self.assertEqual(man["payload"], "payload/arcade-romset.zip")
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "arcade-romset.zip")))

        # 3. Ruffle .swf with default keymap ("arrows-space")
        rc, final, root = run_catalog_job("itch://9103", "flash-hero.swf", "ruffle-swf", "couchmix-ruffle")
        self.assertEqual(rc, 0, final)
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["runtime"], "couchmix-ruffle")
        self.assertEqual(man["adapter"], "ruffle-swf")
        self.assertEqual(man["keymap"], "arrows-space")
        self.assertEqual(man["payload"], "payload/flash-hero.swf")

        # 4. Ruffle .swf.zip with explicit keymap propagation
        rc, final, root = run_catalog_job(
            "itch://9104", "flash-hero.swf.zip", "ruffle-swf", "couchmix-ruffle",
            game_meta={"name": "Flash Hero", "keymap": "wasd-space"},
        )
        self.assertEqual(rc, 0, final)
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["keymap"], "wasd-space")
        self.assertEqual(man["payload"], "payload/flash-hero.swf")

        # 5. Godot 4 Windows desktop .zip -> extracts ONLY .pck, ignores .exe, selects godot-4
        rc, final, root = run_catalog_job(
            "itch://9105", "godot4-win64.zip", "godot-3", "couchmix-godot", godot_extract=True
        )
        self.assertEqual(rc, 0, final)
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            man = json.load(f)
        self.assertEqual(man["runtime"], "couchmix-godot")
        self.assertEqual(man["adapter"], "godot-4")
        self.assertEqual(man["payload"], "payload/SpaceGame.pck")
        self.assertTrue(os.path.isfile(os.path.join(root, "payload", "SpaceGame.pck")))
        self.assertFalse(os.path.exists(os.path.join(root, "payload", "SpaceGame.exe")))

        # 6. Godot 3 Linux desktop .zip -> rejected with runtime_unsupported (Wayland-only jail supports Godot 4 only)
        rc, final, _root = run_catalog_job(
            "itch://9106", "godot3-linux.zip", "godot-4", "couchmix-godot", godot_extract=True
        )
        self.assertNotEqual(rc, 0)
        self.assertEqual((final.get("error") or {}).get("reason"), "runtime_unsupported")

        # 7. Godot desktop .zip with symlink -> rejected with bad_tree
        rc, final, _root = run_catalog_job(
            "itch://9107", "godot4-symlink.zip", "godot-4", "couchmix-godot", godot_extract=True
        )
        self.assertNotEqual(rc, 0)
        self.assertEqual((final.get("error") or {}).get("reason"), "bad_tree")

    def test_lan_drop_http_loopback_general_gba_and_swf(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            st = lib.cmd_lan_drop_start({"bind_host": "127.0.0.1"})
            self.assertTrue(st["ok"], st)
            self.assertTrue(st["active"])
            self.assertTrue(st["url"].startswith("http://127.0.0.1:"))
            self.assertTrue(st.get("token_hint"))

            status_now = lib.cmd_lan_drop_status({})
            self.assertTrue(status_now["ok"])
            self.assertTrue(status_now["active"])

            # 1. Raw HTTP POST upload of a .gba ROM
            gba_bytes = _make_gba_rom("LAN QUEST", "LNQ1")
            req_gba = urllib.request.Request(
                st["url"] + "/upload",
                data=gba_bytes,
                headers={"X-Filename": "lan-quest.gba", "Content-Type": "application/octet-stream"},
                method="POST",
            )
            with urllib.request.urlopen(req_gba, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body_gba = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_gba["ok"], body_gba)
            gid_gba = body_gba["drop"]["id"]
            rec_gba = lib.games[gid_gba]
            self.assertEqual(rec_gba["state"], "installed")
            self.assertEqual(rec_gba["source"]["kind"], "lan_drop")
            self.assertEqual(rec_gba["runtime"], "couchmix-libretro")
            self.assertEqual(rec_gba["adapter"], "libretro-gba")
            self.assertEqual(rec_gba["name"], "LAN QUEST")
            self.assertIsNone(lib.check_installed(gid_gba))

            # 2. Multipart HTTP POST upload of a .swf Flash game
            swf_bytes = _make_swf(b"\x55" * 128)
            boundary = "----CouchmixWave12Boundary"
            mp_data = _multipart_body(boundary, "file", "tower-defense.swf", swf_bytes)
            req_swf = urllib.request.Request(
                st["url"] + "/upload",
                data=mp_data,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                method="POST",
            )
            with urllib.request.urlopen(req_swf, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body_swf = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_swf["ok"], body_swf)
            gid_swf = body_swf["drop"]["id"]
            rec_swf = lib.games[gid_swf]
            self.assertEqual(rec_swf["state"], "installed")
            self.assertEqual(rec_swf["source"]["kind"], "lan_drop")
            self.assertEqual(rec_swf["runtime"], "couchmix-ruffle")
            self.assertEqual(rec_swf["adapter"], "ruffle-swf")
            with open(os.path.join(lib.cart(gid_swf), "manifest.json"), encoding="utf-8") as f:
                swf_man = json.load(f)
            self.assertEqual(swf_man["keymap"], "arrows-space")
            self.assertIsNone(lib.check_installed(gid_swf))

            # Stop LAN Drop and confirm broadcast + inactive status
            stop_res = lib.cmd_lan_drop_stop({})
            self.assertTrue(stop_res["ok"])
            self.assertFalse(stop_res["active"])
            self.assertFalse(lib.cmd_lan_drop_status({})["active"])
            self.assertTrue(any(ev.get("event") == "lan_drop" and ev.get("active") is False for ev in sup.broadcasts))
        finally:
            lib.close()

    def test_lan_drop_http_loopback_targeted_portmaster_byod(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            r_byod = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "balatro"})
            self.assertTrue(r_byod["ok"], r_byod)
            gid = r_byod["id"]
            rec = self._wait_dl(sup, lib, gid)
            self.assertEqual(rec["state"], "needs_data", rec)

            st = lib.cmd_lan_drop_start({"target_game_id": gid, "bind_host": "127.0.0.1"})
            self.assertTrue(st["ok"], st)
            self.assertEqual(st["target_game_id"], gid)
            self.assertEqual(st["required_files"], ["gamedata/Balatro.exe"])
            self.assertEqual(st["present_files"], [])
            self.assertEqual(st["missing_files"], ["gamedata/Balatro.exe"])

            # Upload Balatro.exe over real HTTP loopback
            req = urllib.request.Request(
                st["url"] + "/upload",
                data=b"BALATRO_PC_DATA" * 32,
                headers={"X-Filename": "Balatro.exe", "Content-Type": "application/octet-stream"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["ok"], body)
            self.assertTrue(body["ready"], body)
            self.assertEqual(body["missing_files"], [])

            st_after = lib.cmd_lan_drop_status({})
            self.assertEqual(st_after["present_files"], ["gamedata/Balatro.exe"])
            self.assertEqual(st_after["missing_files"], [])

            self.assertEqual(lib.games[gid]["state"], "installed")
            self.assertEqual(lib.games[gid]["byod_missing"], [])
            self.assertIsNone(lib.check_installed(gid))
            self.assertTrue(any(ev.get("event") == "library_changed" and ev.get("id") == gid for ev in sup.broadcasts))
            self.assertTrue(any(
                ev.get("event") == "lan_drop"
                and ev.get("present_files") == ["gamedata/Balatro.exe"]
                and ev.get("missing_files") == []
                for ev in sup.broadcasts
            ))
        finally:
            lib.close()

    def test_portmaster_byod_download_emits_needs_data_event(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            r_byod = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "balatro"})
            self.assertTrue(r_byod["ok"], r_byod)
            gid = r_byod["id"]
            rec = self._wait_dl(sup, lib, gid)
            self.assertEqual(rec["state"], "needs_data", rec)

            dl_events = [
                ev for ev in sup.broadcasts
                if ev.get("event") == "download" and ev.get("id") == gid
            ]
            self.assertTrue(dl_events, sup.broadcasts)
            self.assertEqual(dl_events[-1]["state"], "needs_data", dl_events)
            self.assertFalse(any(ev.get("state") == "installed" for ev in dl_events), dl_events)

            # Simulate killed-worker recovery where installed.json already exists on disk:
            # on_exit() -> reconcile_one() must also emit state="needs_data", not "installed".
            sup.broadcasts.clear()
            dl = store.Download(gid)
            dl.final = None
            lib.games[gid]["state"] = "downloading"
            lib.on_exit(dl, -9)
            self.assertEqual(dl.state, "needs_data")
            self.assertEqual(lib.games[gid]["state"], "needs_data")
            rec_events = [
                ev for ev in sup.broadcasts
                if ev.get("event") == "download" and ev.get("id") == gid
            ]
            self.assertEqual(rec_events[-1]["state"], "needs_data", rec_events)
        finally:
            lib.close()

    def test_fetch_accepts_cmx_adapter_for_direct_and_wrapped_cmx(self):
        cmx_bytes = _zip_bytes({
            "manifest.json": json.dumps({
                "couchmix": 1,
                "name": "Itch Cartridge",
                "runtime": "couchmix-libretro",
                "adapter": "libretro-gba",
                "payload": "payload/game.gba",
                "players": 1,
                "net": {"endpoints": []},
            }).encode("utf-8"),
            "payload/game.gba": _make_gba_rom("ITCH CMX", "ICMX"),
        })
        self.srv.blobs["itch-cart.cmx"] = cmx_bytes
        self.srv.blobs["itch-cart.cmx.zip"] = _zip_bytes({"itch-cart.cmx": cmx_bytes})

        lib_dir = os.path.join(self.tmp, "cmx-lib")
        dl_dir = os.path.join(self.tmp, "cmx-dl")
        os.makedirs(lib_dir, exist_ok=True)
        os.makedirs(dl_dir, exist_ok=True)

        for ident, filename in (
            ("itch://9201", "itch-cart.cmx"),
            ("itch://9202", "itch-cart.cmx.zip"),
        ):
            with self.subTest(filename=filename):
                gid = urls.game_id(ident)
                os.makedirs(os.path.join(lib_dir, gid), exist_ok=True)
                job = {
                    "identity_url": ident,
                    "download_url": f"{self.srv.base}/files/{filename}",
                    "headers": {},
                    "wrap": True,
                    "source": {
                        "kind": "itch",
                        "adapter": "cmx",
                        "runtime": "couchmix-1",
                        "filename": filename,
                    },
                    "game_meta": {"name": "Itch Cartridge"},
                    "allow_web": False,
                }
                job_file = os.path.join(self.tmp, f"job-{gid}.json")
                with open(job_file, "w", encoding="utf-8") as jf:
                    json.dump(job, jf)
                proc = subprocess.run(
                    [
                        sys.executable,
                        store.FETCH,
                        "--catalog-job", job_file,
                        "--id", gid,
                        "--library", lib_dir,
                        "--downloads", dl_dir,
                        "--reserve", str(1 << 20),
                        "--allow-private",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                lines = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
                final = lines[-1] if lines else {}
                self.assertEqual(proc.returncode, 0, f"{final}\nstderr={proc.stderr}")
                self.assertEqual(final.get("state"), "installed", final)
                self.assertTrue(os.path.isfile(os.path.join(lib_dir, gid, "root", "payload", "game.gba")))

    def test_byod_hardening_runtime_check_protected_files_and_cumulative_cap(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Non-PortMaster game must be refused by both portmaster_install_data and targeted lan_drop_start
            r_hh = lib.cmd_catalog_add({"catalog": "homebrew_hub", "item_id": "apotris-test"})
            self.assertTrue(r_hh["ok"], r_hh)
            gba_gid = r_hh["id"]
            self._wait_dl(sup, lib, gba_gid)

            dummy_data = os.path.join(self.tmp, "extra.bin")
            with open(dummy_data, "wb") as f:
                f.write(b"EXTRA")
            r_wrong_rt = lib.cmd_portmaster_install_data({"id": gba_gid, "paths": [dummy_data]})
            self.assertFalse(r_wrong_rt["ok"])
            self.assertEqual(r_wrong_rt["error"], "not_portmaster")

            r_wrong_ld = lib.cmd_lan_drop_start({"target_game_id": gba_gid, "bind_host": "127.0.0.1"})
            self.assertFalse(r_wrong_ld["ok"])
            self.assertEqual(r_wrong_ld["error"], "not_portmaster")

            # 2. PortMaster port refuses overwriting entrypoint (.sh), any .sh, or port.json
            r_byod = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "balatro"})
            self.assertTrue(r_byod["ok"], r_byod)
            pm_gid = r_byod["id"]
            self._wait_dl(sup, lib, pm_gid)

            payload_dir = os.path.join(lib.cart(pm_gid), "payload")
            orig_sh_path = os.path.join(payload_dir, "Balatro.sh")
            with open(orig_sh_path, "rb") as f:
                orig_sh = f.read()

            evil_sh = os.path.join(self.tmp, "Balatro.sh")
            with open(evil_sh, "wb") as f:
                f.write(b"#!/bin/sh\necho PWNED\n")
            r_sh = lib.cmd_portmaster_install_data({"id": pm_gid, "paths": [evil_sh]})
            self.assertFalse(r_sh["ok"])
            self.assertEqual(r_sh["error"], "protected_file")
            with open(orig_sh_path, "rb") as f:
                self.assertEqual(f.read(), orig_sh)

            evil_pj = os.path.join(self.tmp, "port.json")
            with open(evil_pj, "wb") as f:
                f.write(b'{"entry": "evil.sh"}')
            r_pj = lib.cmd_portmaster_install_data({"id": pm_gid, "paths": [evil_pj]})
            self.assertFalse(r_pj["ok"])
            self.assertEqual(r_pj["error"], "protected_file")

            # Zip containing protected Balatro.sh (with +x mode) + real Balatro.exe must be rejected atomically
            sh_info = zipfile.ZipInfo("Balatro.sh")
            sh_info.external_attr = (stat.S_IFREG | 0o755) << 16
            evil_zip = os.path.join(self.tmp, "evil_override.zip")
            with open(evil_zip, "wb") as f:
                f.write(_zip_bytes({
                    sh_info: b"#!/bin/sh\necho PWNED_ZIP\n",
                    "gamedata/Balatro.exe": b"VALID_EXE",
                }))
            r_zip = lib.cmd_portmaster_install_data({"id": pm_gid, "paths": [evil_zip]})
            self.assertFalse(r_zip["ok"])
            self.assertEqual(r_zip["error"], "protected_file")
            with open(orig_sh_path, "rb") as f:
                self.assertEqual(f.read(), orig_sh)
            self.assertFalse(os.path.exists(os.path.join(payload_dir, "gamedata", "Balatro.exe")))

            # 3. Cumulative max_bytes cap counts existing payload_dir bytes across repeated calls
            existing_bytes = store.du(payload_dir)
            orig_cap = mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"]
            mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"] = existing_bytes + 1000
            try:
                part1 = os.path.join(self.tmp, "chunk1.dat")
                part2 = os.path.join(self.tmp, "chunk2.dat")
                with open(part1, "wb") as f:
                    f.write(b"1" * 600)
                with open(part2, "wb") as f:
                    f.write(b"2" * 600)
                r_ok1 = lib.cmd_portmaster_install_data({"id": pm_gid, "paths": [part1]})
                self.assertTrue(r_ok1["ok"], r_ok1)
                r_over = lib.cmd_portmaster_install_data({"id": pm_gid, "paths": [part2]})
                self.assertFalse(r_over["ok"], r_over)
                self.assertIn("cap", r_over.get("detail", "").lower())
            finally:
                mf.RUNTIME_ADAPTERS["couchmix-portmaster"]["max_payload_bytes"] = orig_cap
        finally:
            lib.close()

    def test_lan_drop_cmx_zip_extensionless_magic_reconcile_and_lock_hygiene(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Stale lan-drop-staging entries are cleaned by reconcile_caches()
            stale_dir = os.path.join(lib.caches_root, "lan-drop-staging", "stale-crash-dir")
            os.makedirs(stale_dir, exist_ok=True)
            with open(os.path.join(stale_dir, "leftover.part"), "wb") as f:
                f.write(b"stale")
            notes = lib.reconcile()
            self.assertFalse(os.path.exists(stale_dir))
            self.assertIn(("lan_drop_staging_removed", "stale-crash-dir"), notes)

            # 2. LAN Drop handles .cmx.zip and magic-sniffed extensionless drops cleanly
            st = lib.cmd_lan_drop_start({"bind_host": "127.0.0.1"})
            self.assertTrue(st["ok"], st)

            cmx_inner = _zip_bytes({
                "manifest.json": json.dumps({
                    "couchmix": 1,
                    "name": "Wrapped Cart",
                    "runtime": "couchmix-libretro",
                    "adapter": "libretro-gba",
                    "payload": "payload/game.gba",
                    "players": 1,
                    "net": {"endpoints": []},
                }).encode("utf-8"),
                "payload/game.gba": _make_gba_rom("WRAPPED", "WRPD"),
            })
            cmx_zip = _zip_bytes({"wrapped.cmx": cmx_inner})
            req_cmx = urllib.request.Request(
                st["url"] + "/upload",
                data=cmx_zip,
                headers={"X-Filename": "wrapped.cmx.zip", "Content-Type": "application/octet-stream"},
                method="POST",
            )
            with urllib.request.urlopen(req_cmx, timeout=5.0) as resp:
                body_cmx = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_cmx["ok"], body_cmx)
            gid_cmx = body_cmx["drop"]["id"]
            self.assertEqual(lib.games[gid_cmx]["state"], "installed")
            self.assertEqual(lib.games[gid_cmx]["name"], "Wrapped Cart")
            self.assertIsNone(lib.check_installed(gid_cmx))

            # Magic-sniffed extensionless NES ROM and Flash SWF
            nes_bytes = b"NES\x1a\x02\x01\x00\x00" + b"\x00" * 248
            req_nes = urllib.request.Request(
                st["url"] + "/upload",
                data=nes_bytes,
                headers={"X-Filename": "mystery_nes", "Content-Type": "application/octet-stream"},
                method="POST",
            )
            with urllib.request.urlopen(req_nes, timeout=5.0) as resp:
                body_nes = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_nes["ok"], body_nes)
            gid_nes = body_nes["drop"]["id"]
            self.assertEqual(lib.games[gid_nes]["state"], "installed")
            self.assertEqual(lib.games[gid_nes]["adapter"], "libretro-nes")
            self.assertTrue(os.path.isfile(os.path.join(lib.cart(gid_nes), "payload", "mystery_nes.nes")))
            self.assertIsNone(lib.check_installed(gid_nes))

            swf_bytes = _make_swf(b"\x77" * 64)
            req_swf = urllib.request.Request(
                st["url"] + "/upload",
                data=swf_bytes,
                headers={"X-Filename": "mystery_swf", "Content-Type": "application/octet-stream"},
                method="POST",
            )
            with urllib.request.urlopen(req_swf, timeout=5.0) as resp:
                body_swf = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_swf["ok"], body_swf)
            gid_swf = body_swf["drop"]["id"]
            self.assertEqual(lib.games[gid_swf]["state"], "installed")
            self.assertEqual(lib.games[gid_swf]["adapter"], "ruffle-swf")
            self.assertTrue(os.path.isfile(os.path.join(lib.cart(gid_swf), "payload", "mystery_swf.swf")))
            self.assertIsNone(lib.check_installed(gid_swf))

            # 3. stop_lan_drop() releases sup.lock before calling srv.stop()
            srv = lib._lan_drop_server
            orig_stop = srv.stop
            lock_was_free = []

            def wrapped_stop():
                def probe():
                    got = sup.lock.acquire(blocking=False)
                    lock_was_free.append(got)
                    if got:
                        sup.lock.release()
                t = threading.Thread(target=probe)
                t.start()
                t.join(timeout=2.0)
                return orig_stop()

            srv.stop = wrapped_stop
            with sup.lock:
                res_stop = lib.cmd_lan_drop_stop({})
            self.assertTrue(res_stop["ok"])
            self.assertEqual(lock_was_free, [True])
        finally:
            lib.close()

    def test_supervisor_wire_protocol_registration_and_needs_data_refusal(self):
        expected_cmds = (
            "catalog_list", "catalog_game_info", "catalog_add",
            "lan_drop_start", "lan_drop_stop", "lan_drop_status",
            "portmaster_install_data",
        )
        for cmd in expected_cmds:
            self.assertIn(cmd, couchmix_supervisor.LIBRARY_COMMANDS)
        for cmd in ("catalog_list", "catalog_game_info", "catalog_add", "portmaster_install_data"):
            self.assertIn(cmd, couchmix_supervisor.ASYNC_LIBRARY_COMMANDS)

        # Verify Supervisor.check_library_game refuses a needs_data record cleanly
        fake_sup = types.SimpleNamespace(
            library=types.SimpleNamespace(
                games={
                    "abcd1234abcd1234": {
                        "id": "abcd1234abcd1234",
                        "state": "needs_data",
                        "byod_missing": ["gamedata/Balatro.exe"],
                        "byod_instructions": "Drop Balatro.exe via LAN Drop.",
                    }
                }
            )
        )
        rec, info, problem = couchmix_supervisor.Supervisor.check_library_game(fake_sup, "abcd1234abcd1234")
        self.assertIsNotNone(rec)
        self.assertIsNone(info)
        self.assertEqual(problem[0], "needs_data")
        self.assertIn("Balatro.exe", problem[1])

    def test_internal_runtimes_refused_in_untrusted_cmx_and_provenance_gated(self):
        """#5: untrusted .cmx cartridges must refuse couchmix-portmaster and couchmix-moonlight; runtime_refusal gates strictly on source.kind."""
        for rt, ad, payload_rel, good_kind in (
            ("couchmix-portmaster", "portmaster", "payload/run.sh", "portmaster"),
            ("couchmix-moonlight", "moonlight", "payload/stream.json", "moonlight"),
        ):
            with self.subTest(runtime=rt):
                man_obj = {
                    "couchmix": 1,
                    "name": f"Untrusted {rt}",
                    "runtime": rt,
                    "adapter": ad,
                    "payload": payload_rel,
                    "net": {"endpoints": []},
                }
                cmx_path = os.path.join(self.tmp, f"untrusted-{rt}.cmx")
                with open(cmx_path, "wb") as f:
                    f.write(_zip_bytes({
                        "manifest.json": json.dumps(man_obj).encode("utf-8"),
                        payload_rel: b"payload-data",
                    }))
                res = validate.validate(cmx_path)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], "runtime_unsupported")
                self.assertIsNotNone(validate.runtime_refusal(man_obj))
                self.assertIsNotNone(validate.runtime_refusal(man_obj, source_kind="url"))
                self.assertIsNotNone(validate.runtime_refusal(man_obj, source_kind="lan_drop"))
                self.assertIsNone(validate.runtime_refusal(man_obj, source_kind=good_kind))

    def test_fetch_zip_precedence_disc_validation_and_md_header_check(self):
        """#82, #85, #90, #93: zip-inspect precedence, version.member, SEGA header on .md,
        disc sheet track validation, and progress callback pacing."""
        work = os.path.join(self.tmp, "fetch-rem")
        os.makedirs(work, exist_ok=True)

        # 1. version.member selects the requested ROM even when multiple ROMs exist
        multi_rom = os.path.join(work, "multi.zip")
        with open(multi_rom, "wb") as f:
            f.write(_zip_bytes({
                "one.nes": b"NES\x1a" + b"\x00" * 64,
                "two.nes": b"NES\x1a" + b"\x01" * 64,
                "bonus.pck": _make_godot_pck(4),
            }))
        prog_calls = []
        res_mem = fetch.wrap_local_payload(
            multi_rom,
            os.path.join(work, "root-mem"),
            identity_url="itch://9301",
            filename="multi.zip",
            source={"kind": "itch", "adapter": "libretro-nes", "version": {"member": "two.nes"}},
            progress=lambda d, t: prog_calls.append((d, t)),
        )
        self.assertTrue(res_mem["ok"])
        self.assertEqual(res_mem["manifest"]["payload"], "payload/two.nes")
        self.assertTrue(prog_calls, "progress callback must be invoked during wrap_local_payload")

        # 2. Single ROM takes precedence over stray .pck / .conf in generic zip-inspect
        rom_plus_conf = os.path.join(work, "rom_conf.zip")
        with open(rom_plus_conf, "wb") as f:
            f.write(_zip_bytes({
                "game.gba": _make_gba_rom("PRECEDENCE", "PRC1"),
                "dosbox.conf": b"[autoexec]\n",
            }))
        res_prec = fetch.wrap_local_payload(
            rom_plus_conf,
            os.path.join(work, "root-prec"),
            identity_url="itch://9302",
            filename="rom_conf.zip",
            source={"kind": "itch", "adapter": "zip-inspect"},
        )
        self.assertEqual(res_prec["manifest"]["adapter"], "libretro-gba")

        # 3. .md filename without SEGA header is rejected (#85)
        fake_md = os.path.join(work, "not_genesis.md")
        with open(fake_md, "wb") as f:
            f.write(b"# Just some markdown text\n" * 32)
        with self.assertRaises(fetch.Fail) as ctx_md:
            fetch.wrap_local_payload(
                fake_md,
                os.path.join(work, "root-md"),
                identity_url="landrop://1111222233334444",
                filename="not_genesis.md",
            )
        self.assertEqual(ctx_md.exception.extra.get("reason"), "bad_exec")

        # 4. Disc .cue zip with missing .bin track is rejected (#90)
        bad_cue_zip = os.path.join(work, "missing_track.zip")
        with open(bad_cue_zip, "wb") as f:
            f.write(_zip_bytes({
                "game.cue": b'FILE "track01.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n',
            }))
        with self.assertRaises(fetch.Fail) as ctx_cue:
            fetch.wrap_local_payload(
                bad_cue_zip,
                os.path.join(work, "root-bad-cue"),
                identity_url="landrop://2222333344445555",
                filename="missing_track.zip",
            )
        self.assertEqual(ctx_cue.exception.extra.get("reason"), "bad_exec")

        # 5. Disc .cue zip with valid .bin track succeeds
        good_cue_zip = os.path.join(work, "good_disc.zip")
        with open(good_cue_zip, "wb") as f:
            f.write(_zip_bytes({
                "game.cue": b'FILE "track01.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n',
                "track01.bin": b"\x00" * 2352,
            }))
        res_good_cue = fetch.wrap_local_payload(
            good_cue_zip,
            os.path.join(work, "root-good-cue"),
            identity_url="landrop://3333444455556666",
            filename="good_disc.zip",
        )
        self.assertEqual(res_good_cue["manifest"]["adapter"], "libretro-ps1")
        self.assertEqual(res_good_cue["manifest"]["payload"], "payload/game.cue")

    def test_atomic_byod_swap_orphan_cleanup_and_download_guards(self):
        """#38, #39, #40, #96, #99: atomic BYOD swap preserves existing payload on error,
        reconcile cleans orphaned root.part-*, and cmd_download refuses lan_drop cleanly."""
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Install PortMaster Balatro + supply valid Balatro.exe
            r_byod = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "balatro"})
            gid = r_byod["id"]
            rec = self._wait_dl(sup, lib, gid)
            self.assertEqual(rec["state"], "needs_data")

            good_exe = os.path.join(self.tmp, "Balatro.exe")
            with open(good_exe, "wb") as f:
                f.write(b"GOOD_BALATRO_PAYLOAD")
            res_ok = lib.cmd_portmaster_install_data({"id": gid, "paths": [good_exe]})
            self.assertTrue(res_ok["ok"], res_ok)
            self.assertEqual(lib.games[gid]["state"], "installed")

            # 2. Failed re-drop (protected .sh inside zip) must leave existing good payload intact!
            evil_zip = os.path.join(self.tmp, "evil_byod.zip")
            with open(evil_zip, "wb") as f:
                f.write(_zip_bytes({"Balatro.sh": b"#!/bin/sh\necho pwned\n"}))
            res_bad = lib.cmd_portmaster_install_data({"id": gid, "paths": [evil_zip]})
            self.assertFalse(res_bad["ok"])
            self.assertEqual(res_bad["error"], "protected_file")
            with open(os.path.join(lib.cart(gid), "payload", "gamedata", "Balatro.exe"), "rb") as f:
                self.assertEqual(f.read(), b"GOOD_BALATRO_PAYLOAD")
            self.assertFalse(any(n.startswith("payload.part-") for n in os.listdir(lib.cart(gid))))

            # 3. Orphaned root.part-* cleaned during reconcile() (#96)
            orphan_part = os.path.join(lib.dir(gid), "root.part-deadbeef")
            os.makedirs(orphan_part, exist_ok=True)
            with open(os.path.join(orphan_part, "junk.txt"), "w", encoding="utf-8") as f:
                f.write("orphan")
            lib.writer.flush(timeout=5.0)
            lib2 = store.Library(sup)
            lib2.reconcile()
            self.assertFalse(os.path.exists(orphan_part))
            self.assertEqual(lib2.games[gid]["state"], "installed")

            # 4. cmd_download refuses lan_drop & stream_only cleanly (#99)
            fake_lan_gid = urls.game_id("landrop://abcdef0123456789")
            lib2.games[fake_lan_gid] = {
                **lib2.new_record("landrop://abcdef0123456789", "landrop://abcdef0123456789", fake_lan_gid),
                "source": {"kind": "lan_drop"},
            }
            dl_lan = lib2.cmd_download({"id": fake_lan_gid})
            self.assertFalse(dl_lan["ok"])
            self.assertEqual(dl_lan["error"], "local_only")
            self.assertFalse(lib2.start_download(fake_lan_gid)["ok"])
        finally:
            lib.close()


if __name__ == "__main__":
    unittest.main()
