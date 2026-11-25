"""Offline end-to-end tests for Milestone 024 (Wave 3 & Wave 4) fetch wrapping,
library store (RetroAchievements, GOG native recipes + PortMaster bridge,
PlayStation Remote Play Chiaki, Cloud Gaming xCloud/GeForce NOW), and supervisor
wire protocol & streaming jail policy wiring.
"""

import io
import json
import os
import shutil
import stat
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.parse
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import fetch, gog, retroachievements, store, streaming, urls, validate  # noqa: E402
from runner import jail as cartjail, manifest as mf, network as netmod  # noqa: E402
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
            z.writestr(key, data)
    return buf.getvalue()


def _make_n64_z64(title="STAR QUEST 64", size=4096):
    buf = bytearray(size)
    buf[0:4] = b"\x80\x37\x12\x40"
    t = title.encode("ascii")[:20].ljust(20, b" ")
    buf[0x20:0x34] = t
    return bytes(buf)


def _make_chd_stub(size=2048):
    buf = bytearray(size)
    buf[0:8] = b"MComprHD"
    return bytes(buf)


def _make_pbp_stub(size=2048):
    buf = bytearray(size)
    buf[0:4] = b"\x00PBP"
    return bytes(buf)


def _make_portmaster_zip(slug, sh_name, extra_files=None):
    files = {
        sh_name: f"#!/bin/sh\necho running {slug}\n".encode("utf-8"),
        f"{slug}/port.json": json.dumps({"version": 3, "name": f"{slug}.zip", "attr": {"title": slug}}).encode("utf-8"),
    }
    if extra_files:
        files.update(extra_files)
    return _zip_bytes(files)


class FakeWave34Server:
    """Loopback HTTP server emulating RetroAchievements Connect API, GOG OAuth + API,
    PortMaster manifest, and binary download payloads with zero internet access."""

    def __init__(self):
        self.blobs = {}
        self.ra_hash_to_id = {}
        self.ra_unlocked = set()
        self.ra_awarded_calls = []
        self.gog_owned = [1207658695, 1207658901, 1456487183, 9999999999]
        self.gog_valid_token = "gog-access-secret-999"
        self.ra_valid_token = "ra-session-secret-xyz"
        self.ra_valid_password = "ra-super-secret-password"
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code, ctype, data):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", '"wave34-etag-1"')
                self.end_headers()
                self.wfile.write(data)

            def _json(self, code, obj):
                self._send(code, "application/json", json.dumps(obj).encode("utf-8"))

            def _read_form(self):
                cl = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(cl).decode("utf-8", "replace")
                return {k: v[0] for k, v in urllib.parse.parse_qs(body).items()}

            def do_POST(self):
                u = urllib.parse.urlsplit(self.path)
                path = u.path
                form = self._read_form()

                if path == "/ra/dorequest.php":
                    if form.get("r") == "login2":
                        if form.get("u") == "retroplayer" and form.get("p") == parent.ra_valid_password:
                            return self._json(200, {
                                "Success": True,
                                "User": "retroplayer",
                                "Token": parent.ra_valid_token,
                            })
                        return self._json(200, {"Success": False, "Error": "Invalid credentials"})
                    return self._json(400, {"Success": False, "Error": "Unsupported POST"})

                if path == "/gog/auth/token":
                    if form.get("code") == "valid-gog-code":
                        return self._json(200, {
                            "access_token": parent.gog_valid_token,
                            "refresh_token": "gog-refresh-secret-888",
                            "expires_in": 3600,
                            "user_id": 777,
                            "username": "GogHero",
                        })
                    return self._json(401, {"error": "invalid_grant"})

                return self._json(404, {"error": "not_found"})

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                path = u.path
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

                if path.startswith("/covers/"):
                    return self._send(200, "image/png", PNG_TINY)

                if path == "/ra/dorequest.php":
                    r = qs.get("r")
                    if r == "ping":
                        if qs.get("u") == "retroplayer" and qs.get("t") == parent.ra_valid_token:
                            return self._json(200, {"Success": True})
                        return self._json(200, {"Success": False, "Error": "Invalid token"})
                    if r == "gameid":
                        gid = parent.ra_hash_to_id.get(qs.get("m"), 0)
                        return self._json(200, {"Success": True, "GameID": gid})
                    if r == "patch":
                        if qs.get("t") != parent.ra_valid_token:
                            return self._json(401, {"Success": False, "Error": "Unauthorized"})
                        return self._json(200, {
                            "Success": True,
                            "PatchData": {
                                "ID": int(qs.get("g") or 0),
                                "Title": "Star Quest 64",
                                "ImageIcon": "/Images/00001.png",
                                "Achievements": [
                                    {
                                        "ID": 101,
                                        "Title": "First Coin",
                                        "Description": "Collect your first star coin.",
                                        "Points": 10,
                                        "Flags": 3,
                                        "MemAddr": "0xH0010==0x01",
                                        "BadgeName": "10101",
                                    },
                                    {
                                        "ID": 102,
                                        "Title": "Boss Cleared",
                                        "Description": "Defeat the nebula boss with 100+ score.",
                                        "Points": 25,
                                        "Flags": 3,
                                        "MemAddr": "0xH0010==0x01_0x0020>=100",
                                        "BadgeName": "10202",
                                    },
                                ],
                            },
                        })
                    if r == "unlocks":
                        if qs.get("t") != parent.ra_valid_token:
                            return self._json(401, {"Success": False, "Error": "Unauthorized"})
                        return self._json(200, {"Success": True, "UserUnlocks": sorted(parent.ra_unlocked)})
                    if r == "awardachievement":
                        if qs.get("t") != parent.ra_valid_token:
                            return self._json(401, {"Success": False, "Error": "Unauthorized"})
                        aid = int(qs.get("a") or 0)
                        parent.ra_unlocked.add(aid)
                        parent.ra_awarded_calls.append(aid)
                        return self._json(200, {
                            "Success": True,
                            "Score": 100,
                            "AchievementsRemaining": max(0, 2 - len(parent.ra_unlocked)),
                        })
                    return self._json(400, {"Success": False, "Error": "Unknown r"})

                if path == "/gog/api/user/data/games":
                    if self.headers.get("Authorization") != f"Bearer {parent.gog_valid_token}":
                        return self._json(401, {"error": "unauthorized"})
                    return self._json(200, {"owned": list(parent.gog_owned)})

                if path.startswith("/gog/api/account/gameDetails/") and path.endswith(".json"):
                    if self.headers.get("Authorization") != f"Bearer {parent.gog_valid_token}":
                        return self._json(401, {"error": "unauthorized"})
                    prod_id = path.rsplit("/", 1)[-1].replace(".json", "")
                    return self._json(200, {
                        "downloads": [[
                            "English",
                            {
                                "linux": [{
                                    "name": f"gog-{prod_id}.zip",
                                    "downlink": f"{parent.base}/files/gog-{prod_id}.zip?signature=SECRET_SIG_TOKEN",
                                    "size": len(parent.blobs.get(f"gog-{prod_id}.zip", b"")),
                                }],
                            },
                        ]],
                    })

                if path == "/pm/ports.json":
                    return self._json(200, {
                        "ports": {
                            "undertale.zip": {
                                "name": "undertale.zip",
                                "attr": {
                                    "title": "Undertale",
                                    "porter": "PortMaster Team",
                                    "desc": "Iconic indie RPG (BYOD).",
                                    "rtr": False,
                                    "inst": "Drop game.unx into assets/ or bridge from GOG.",
                                    "required_files": ["assets/game.unx"],
                                    "genres": ["rpg"],
                                    "arch": ["aarch64"],
                                },
                                "source": {
                                    "url": f"{parent.base}/files/undertale.zip",
                                    "date_updated": "2026-03-01",
                                },
                                "cover_url": f"{parent.base}/covers/undertale.png",
                            },
                        },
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


class Wave34StoreIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave34-test-")
        self.srv = FakeWave34Server()

        self.srv.blobs.update({
            # Beneath a Steel Sky (ScummVM, product_id=1207658695)
            "gog-1207658695.zip": _zip_bytes({
                "sky.dnr": b"SKY_DNR_DATA" * 32,
                "sky.dsk": b"SKY_DSK_DATA" * 32,
            }),
            # Tyrian 2000 (DOSBox-Pure, product_id=1207658901)
            "gog-1207658901.zip": _zip_bytes({
                "TYRIAN.EXE": b"MZ_DOS_TYRIAN" * 16,
                "TYRIAN.LVL": b"LVL_DATA" * 32,
            }),
            # Undertale GOG Linux archive (PortMaster bridge, product_id=1456487183)
            "gog-1456487183.zip": _zip_bytes({
                "data/noarch/game/game.unx": b"FORM_UNDERTALE_DATA" * 64,
                "data/noarch/game/mus_menu0.ogg": b"OggS_MENU" * 16,
            }),
            # PortMaster wrapper for Undertale (BYOD needs assets/game.unx)
            "undertale.zip": _make_portmaster_zip(
                "undertale",
                "Undertale.sh",
                extra_files={"assets/README.txt": b"Drop game.unx here"},
            ),
        })

        self._env_keys = (
            "COUCHMIX_RA_BASE_URL",
            "COUCHMIX_GOG_AUTH_BASE",
            "COUCHMIX_GOG_API_BASE",
            "COUCHMIX_PORTMASTER_MANIFEST_URL",
        )
        self._old_env = {k: os.environ.get(k) for k in self._env_keys}
        os.environ["COUCHMIX_RA_BASE_URL"] = f"{self.srv.base}/ra/dorequest.php"
        os.environ["COUCHMIX_GOG_AUTH_BASE"] = f"{self.srv.base}/gog/auth"
        os.environ["COUCHMIX_GOG_API_BASE"] = f"{self.srv.base}/gog/api"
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

    def test_canonical_uris_and_wave3_fetch_wrapping_and_security(self):
        # Canonical URI validation
        for ok_uri in (
            "gog://1207658695",
            "chiaki://aabbccddeeff",
            "chiaki://ps5-123456789abc/main",
            "cloud://xcloud/halo-infinite",
            "cloud://gfn/cyberpunk-2077",
        ):
            self.assertTrue(fetch.is_canonical_uri(ok_uri), ok_uri)
        for bad_uri in (
            "gog://../escape",
            "chiaki://host/a/b",
            "cloud://evil/game",
            "cloud://xcloud/bad..id",
            "file:///etc/passwd",
        ):
            self.assertFalse(fetch.is_canonical_uri(bad_uri), bad_uri)

        work = os.path.join(self.tmp, "wrap-work")
        os.makedirs(work, exist_ok=True)

        # 1. Direct N64 .z64 ROM
        n64_src = os.path.join(work, "starquest.z64")
        with open(n64_src, "wb") as f:
            f.write(_make_n64_z64("STAR QUEST 64"))
        n64_dest = os.path.join(work, "root-n64")
        res_n64 = fetch.wrap_local_payload(
            n64_src, n64_dest, identity_url="landrop://aaaa1111bbbb2222", filename="starquest.z64",
        )
        self.assertTrue(res_n64["ok"])
        self.assertEqual(res_n64["manifest"]["runtime"], "couchmix-libretro")
        self.assertEqual(res_n64["manifest"]["adapter"], "libretro-n64")
        self.assertEqual(res_n64["manifest"]["payload"], "payload/starquest.z64")

        # 2. Direct PS1 .chd and Dreamcast .chd (via hint)
        ps1_src = os.path.join(work, "wipeout.chd")
        dc_src = os.path.join(work, "crazy_taxi_dreamcast.chd")
        with open(ps1_src, "wb") as f:
            f.write(_make_chd_stub())
        with open(dc_src, "wb") as f:
            f.write(_make_chd_stub())
        res_ps1 = fetch.wrap_local_payload(
            ps1_src, os.path.join(work, "root-ps1"), identity_url="landrop://bbbb1111cccc2222", filename="wipeout.chd",
        )
        self.assertEqual(res_ps1["manifest"]["adapter"], "libretro-ps1")
        res_dc = fetch.wrap_local_payload(
            dc_src, os.path.join(work, "root-dc"), identity_url="landrop://cccc1111dddd2222",
            filename="crazy_taxi_dreamcast.chd",
        )
        self.assertEqual(res_dc["manifest"]["adapter"], "libretro-dreamcast")

        # 3. Multi-file ScummVM .zip
        scumm_zip = os.path.join(work, "monkey.zip")
        with open(scumm_zip, "wb") as f:
            f.write(_zip_bytes({
                "monkey/monkey.scummvm": b"monkey\n",
                "monkey/MONKEY.000": b"SCUMM_DATA" * 16,
            }))
        scumm_dest = os.path.join(work, "root-scumm")
        res_scumm = fetch.wrap_local_payload(
            scumm_zip, scumm_dest, identity_url="landrop://dddd1111eeee2222", filename="monkey.zip",
        )
        self.assertEqual(res_scumm["manifest"]["adapter"], "libretro-scummvm")
        self.assertEqual(res_scumm["manifest"]["payload"], "payload/monkey.scummvm")
        self.assertTrue(os.path.isfile(os.path.join(scumm_dest, "payload", "MONKEY.000")))

        # 4. Multi-file DOSBox .zip and direct .dosz
        dos_zip = os.path.join(work, "doom_dos.zip")
        with open(dos_zip, "wb") as f:
            f.write(_zip_bytes({
                "dosbox.conf": b"[autoexec]\nDOOM.EXE\n",
                "DOOM.EXE": b"MZ_DOOM" * 16,
            }))
        dos_dest = os.path.join(work, "root-dos")
        res_dos = fetch.wrap_local_payload(
            dos_zip, dos_dest, identity_url="landrop://eeee1111ffff2222", filename="doom_dos.zip",
            source={"adapter": "libretro-dosbox"},
        )
        self.assertEqual(res_dos["manifest"]["adapter"], "libretro-dosbox")
        self.assertEqual(res_dos["manifest"]["payload"], "payload/doom_dos.zip")

        dosz_src = os.path.join(work, "quake.dosz")
        with open(dosz_src, "wb") as f:
            f.write(_zip_bytes({"QUAKE.EXE": b"MZ_QUAKE" * 16}))
        res_dosz = fetch.wrap_local_payload(
            dosz_src, os.path.join(work, "root-dosz"), identity_url="landrop://ffff111100002222",
            filename="quake.dosz",
        )
        self.assertEqual(res_dosz["manifest"]["adapter"], "libretro-dosbox")
        self.assertEqual(res_dosz["manifest"]["payload"], "payload/quake.dosz")

        # 5. Security: reject symlink in ScummVM zip and path traversal in DOSBox zip
        sym_info = zipfile.ZipInfo("evil_link")
        sym_info.create_system = 3
        sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        sym_zip = os.path.join(work, "sym_scumm.zip")
        with open(sym_zip, "wb") as f:
            f.write(_zip_bytes({"game.scummvm": b"sky\n", sym_info: b"/etc/passwd"}))
        with self.assertRaises(fetch.Fail) as ctx_sym:
            fetch.wrap_local_payload(
                sym_zip, os.path.join(work, "root-sym"), identity_url="landrop://1111222233334444",
                filename="sym_scumm.zip", source={"adapter": "libretro-scummvm"},
            )
        self.assertEqual(ctx_sym.exception.extra.get("reason"), "bad_tree")

        trav_zip = os.path.join(work, "trav_dos.zip")
        with open(trav_zip, "wb") as f:
            f.write(_zip_bytes({"../escape.txt": b"pwned", "dosbox.conf": b"[dos]\n"}))
        with self.assertRaises(fetch.Fail) as ctx_trav:
            fetch.wrap_local_payload(
                trav_zip, os.path.join(work, "root-trav"), identity_url="landrop://2222333344445555",
                filename="trav_dos.zip", source={"adapter": "libretro-dosbox"},
            )
        self.assertEqual(ctx_trav.exception.extra.get("reason"), "bad_tree")

        # 6. Per-adapter max_payload_bytes enforcement
        n64_ad = mf.RUNTIME_ADAPTERS["couchmix-libretro"]["adapters"]["libretro-n64"]
        orig_cap = n64_ad["max_payload_bytes"]
        n64_ad["max_payload_bytes"] = 1024
        try:
            with self.assertRaises(fetch.Fail) as ctx_cap:
                fetch.wrap_local_payload(
                    n64_src, os.path.join(work, "root-n64-over"), identity_url="landrop://3333444455556666",
                    filename="starquest.z64",
                )
            self.assertEqual(ctx_cap.exception.kind, "too_large")
        finally:
            n64_ad["max_payload_bytes"] = orig_cap

    def test_retroachievements_end_to_end_login_progress_unlock_and_signout(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Status unlinked -> login -> 0600 cred file outside saves/
            st0 = lib.cmd_ra_status({})
            self.assertTrue(st0["ok"])
            self.assertFalse(st0["linked"])
            self.assertIsNone(st0["username"])

            bad_login = lib.cmd_ra_login({"username": "retroplayer", "password": "wrong-password"})
            self.assertFalse(bad_login["ok"])
            self.assertEqual(bad_login["error"], "auth_failed")

            ok_login = lib.cmd_ra_login({"username": "retroplayer", "password": self.srv.ra_valid_password})
            self.assertTrue(ok_login["ok"], ok_login)
            self.assertTrue(ok_login["linked"])
            self.assertEqual(ok_login["username"], "retroplayer")
            self.assertNotIn("token", ok_login)
            self.assertNotIn("password", ok_login)

            # Verify 0600 credential file strictly outside saves/
            cred_path = os.path.join(sup.args.accounts, "default", "retroachievements.json")
            self.assertTrue(os.path.isfile(cred_path))
            self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)
            self.assertFalse(os.path.abspath(cred_path).startswith(os.path.abspath(sup.args.saves)))

            # Verify zero secret leakage in event log
            all_events = "\n".join(sup.events.lines)
            self.assertNotIn(self.srv.ra_valid_password, all_events)
            self.assertNotIn(self.srv.ra_valid_token, all_events)

            # 2. Install an N64 ROM via LAN Drop callback so store owns a real installed libretro cart
            n64_bytes = _make_n64_z64("STAR QUEST 64")
            rom_path = os.path.join(self.tmp, "star_quest.z64")
            with open(rom_path, "wb") as f:
                f.write(n64_bytes)
            ra_hash = retroachievements.hash_rom_for_ra(rom_path, "libretro-n64")
            self.assertIsNotNone(ra_hash)
            self.srv.ra_hash_to_id[ra_hash] = 4242

            from library import identify
            ident = identify.identify_file(rom_path, "star_quest.z64")
            self.assertTrue(ident["supported"], ident)
            drop_res = lib._on_lan_drop_file(rom_path, ident)
            self.assertTrue(drop_res["ok"], drop_res)
            gid = drop_res["id"]

            # 3. Fetch game progress via ROM hash -> RA game ID 4242
            prog0 = lib.cmd_ra_game_progress({"id": gid})
            self.assertTrue(prog0["ok"], prog0)
            self.assertEqual(prog0["id"], gid)
            self.assertEqual(prog0["ra_game_id"], 4242)
            self.assertEqual(prog0["total_count"], 2)
            self.assertEqual(prog0["unlocked_count"], 0)
            self.assertEqual(prog0["total_points"], 35)
            self.assertEqual(prog0["unlocked_points"], 0)

            # 4. Evaluate RAM snapshot triggering achievement 101 -> broadcasts achievement_unlocked
            sup.broadcasts.clear()
            ram = bytearray(64)
            ram[0x10] = 1
            unlocked1 = lib.evaluate_ra_snapshot(gid, bytes(ram))
            self.assertEqual(len(unlocked1), 1)
            self.assertEqual(unlocked1[0]["event"], "achievement_unlocked")
            self.assertEqual(unlocked1[0]["profile"], "default")
            self.assertEqual(unlocked1[0]["game_id"], gid)
            self.assertEqual(unlocked1[0]["achievement"]["id"], 101)
            self.assertEqual(unlocked1[0]["achievement"]["title"], "First Coin")
            self.assertEqual(unlocked1[0]["achievement"]["points"], 10)
            self.assertTrue(any(
                ev.get("event") == "achievement_unlocked"
                and ev.get("game_id") == gid
                and ev.get("achievement", {}).get("id") == 101
                for ev in sup.broadcasts
            ))

            prog1 = lib.cmd_ra_game_progress({"id": gid})
            self.assertEqual(prog1["unlocked_count"], 1)
            self.assertEqual(prog1["unlocked_points"], 10)

            # Second RAM snapshot triggers achievement 102 without re-triggering 101
            struct.pack_into("<H", ram, 0x20, 150)
            unlocked2 = lib.evaluate_ra_snapshot(gid, bytes(ram))
            self.assertEqual([e["achievement"]["id"] for e in unlocked2], [102])
            self.assertEqual(self.srv.ra_awarded_calls, [101, 102])

            prog2 = lib.cmd_ra_game_progress({"id": gid})
            self.assertEqual(prog2["unlocked_count"], 2)
            self.assertEqual(prog2["unlocked_points"], 35)

            # 5. Sign out clears credentials
            so = lib.cmd_ra_sign_out({})
            self.assertTrue(so["ok"])
            self.assertFalse(so["linked"])
            self.assertFalse(os.path.exists(cred_path))
            self.assertFalse(lib.cmd_ra_status({})["linked"])
        finally:
            lib.close()

    def test_gog_auth_strict_filtering_scummvm_dosbox_and_portmaster_bridge(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. GOG auth lifecycle (start -> cancel -> start -> complete)
            st0 = lib.cmd_gog_status({})
            self.assertTrue(st0["ok"])
            self.assertFalse(st0["linked"])

            start1 = lib.cmd_gog_auth_start({})
            self.assertTrue(start1["ok"], start1)
            self.assertIn("auth_url", start1)
            self.assertEqual(start1["verification_uri"], start1["auth_url"])
            self.assertEqual(start1["verification_uri_complete"], start1["auth_url"])
            gog_pending = [m for m in sup.broadcasts if m.get("event") == "gog_auth" and m.get("state") == "pending"]
            self.assertTrue(gog_pending)
            self.assertEqual(gog_pending[-1]["auth_url"], start1["auth_url"])
            self.assertEqual(gog_pending[-1]["verification_uri"], start1["auth_url"])
            self.assertEqual(gog_pending[-1]["verification_uri_complete"], start1["auth_url"])
            self.assertTrue(lib.cmd_gog_status({})["auth_pending"])

            cancel1 = lib.cmd_gog_auth_cancel({})
            self.assertTrue(cancel1["ok"])
            self.assertTrue(cancel1["cancelled"])
            self.assertFalse(lib.cmd_gog_status({})["auth_pending"])

            start2 = lib.cmd_gog_auth_start({})
            self.assertTrue(start2["ok"], start2)
            sup.broadcasts.clear()
            done = lib.cmd_gog_auth_start({"code": "valid-gog-code", "state": start2["oauth_state"]})
            self.assertTrue(done["ok"], done)
            self.assertTrue(done["linked"])
            self.assertEqual(done["username"], "GogHero")
            self.assertNotIn("access_token", done)
            gog_done_bcast = [m for m in sup.broadcasts if m.get("event") == "gog_auth"]
            self.assertTrue(gog_done_bcast)
            self.assertEqual(gog_done_bcast[-1]["state"], "authorized")

            cred_path = os.path.join(sup.args.accounts, "default", "gog.json")
            self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)
            self.assertFalse(os.path.abspath(cred_path).startswith(os.path.abspath(sup.args.saves)))

            # 2. gog_library filters STRICTLY to verified native ARM64 recipes
            glib = lib.cmd_gog_library({"force": True})
            self.assertTrue(glib["ok"], glib)
            self.assertTrue(glib["linked"])
            pids = {g["product_id"] for g in glib["games"]}
            self.assertEqual(pids, {1207658695, 1207658901, 1456487183})
            self.assertNotIn(9999999999, pids)

            # 3. gog_add ScummVM recipe (Beneath a Steel Sky)
            r_scumm = lib.cmd_gog_add({"product_id": 1207658695})
            self.assertTrue(r_scumm["ok"], r_scumm)
            self.assertTrue(r_scumm["started"], r_scumm)
            self.assertFalse(r_scumm["bridged_portmaster"])
            rec_scumm = self._wait_dl(sup, lib, r_scumm["id"])
            self.assertEqual(rec_scumm["state"], "installed", rec_scumm)
            self.assertEqual(rec_scumm["runtime"], "couchmix-libretro")
            self.assertEqual(rec_scumm["adapter"], "libretro-scummvm")
            self.assertEqual(rec_scumm["source"]["kind"], "gog")
            self.assertEqual(rec_scumm["normalized_url"], "gog://1207658695")
            marker_path = os.path.join(lib.cart(r_scumm["id"]), "payload", "beneath-a-steel-sky.scummvm")
            self.assertTrue(os.path.isfile(marker_path))
            with open(marker_path, encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), "sky")
            self.assertIsNone(lib.check_installed(r_scumm["id"]))
            # Verify signed URL secret was redacted from installed.json and game.json
            with open(lib.installed_path(r_scumm["id"]), encoding="utf-8") as f:
                inst_raw = f.read()
            self.assertNotIn("SECRET_SIG_TOKEN", inst_raw)
            self.assertNotIn(self.srv.gog_valid_token, inst_raw)

            # 4. gog_add DOSBox recipe (Tyrian 2000)
            r_dos = lib.cmd_gog_add({"product_id": 1207658901})
            self.assertTrue(r_dos["ok"], r_dos)
            self.assertTrue(r_dos["started"], r_dos)
            rec_dos = self._wait_dl(sup, lib, r_dos["id"])
            self.assertEqual(rec_dos["state"], "installed", rec_dos)
            self.assertEqual(rec_dos["runtime"], "couchmix-libretro")
            self.assertEqual(rec_dos["adapter"], "libretro-dosbox")
            dosz_path = os.path.join(lib.cart(r_dos["id"]), "payload", "tyrian-2000.dosz")
            self.assertTrue(zipfile.is_zipfile(dosz_path))
            self.assertIsNone(lib.check_installed(r_dos["id"]))

            # 5. gog_add PortMaster BYOD bridge recipe (Undertale)
            r_no_pm = lib.cmd_gog_add({"product_id": 1456487183})
            self.assertFalse(r_no_pm["ok"])
            self.assertEqual(r_no_pm["error"], "portmaster_required")

            # Install PortMaster Undertale wrapper -> transitions to needs_data
            r_pm = lib.cmd_catalog_add({"catalog": "portmaster", "item_id": "undertale"})
            self.assertTrue(r_pm["ok"], r_pm)
            pm_gid = r_pm["id"]
            rec_pm = self._wait_dl(sup, lib, pm_gid)
            self.assertEqual(rec_pm["state"], "needs_data", rec_pm)
            self.assertEqual(rec_pm["byod_missing"], ["assets/game.unx"])

            # gog_library annotates the PortMaster bridge target state
            glib2 = lib.cmd_gog_library({})
            ut_entry = next(g for g in glib2["games"] if g["product_id"] == 1456487183)
            self.assertEqual(ut_entry["bridge_target_id"], pm_gid)
            self.assertEqual(ut_entry["bridge_target_state"], "needs_data")

            # Bridge GOG archive via managed fetch.py download pipeline -> transitions needs_data -> installed!
            r_bridge = lib.cmd_gog_add({"product_id": 1456487183})
            self.assertTrue(r_bridge["ok"], r_bridge)
            self.assertTrue(r_bridge["bridged_portmaster"])
            self.assertTrue(r_bridge["started"])
            self.assertEqual(r_bridge["id"], pm_gid)
            rec_bridged = self._wait_dl(sup, lib, pm_gid)
            self.assertEqual(rec_bridged["state"], "installed", rec_bridged)
            self.assertEqual(rec_bridged["byod_missing"], [])
            self.assertTrue(os.path.isfile(os.path.join(lib.cart(pm_gid), "payload", "assets", "game.unx")))
            self.assertIsNone(lib.check_installed(pm_gid))

            # 5b. _bridge_gog_to_portmaster bounds untrusted zips via gog._inspect_zip_safe first
            # and atomic staging preserves the good payload on rejected attempts.
            ut_recipe = gog.GOG_RECIPES[1456487183]
            sym_info = zipfile.ZipInfo("evil_link")
            sym_info.create_system = 3
            sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
            sym_bridge_zip = os.path.join(self.tmp, "bridge_sym.zip")
            with open(sym_bridge_zip, "wb") as f:
                f.write(_zip_bytes({"data/noarch/game/game.unx": b"ok", sym_info: b"/etc/passwd"}))
            r_sym = lib._bridge_gog_to_portmaster(pm_gid, 1456487183, ut_recipe, sym_bridge_zip)
            self.assertFalse(r_sym["ok"])
            self.assertEqual(r_sym["error"], "unsafe_archive")

            prot_bridge_zip = os.path.join(self.tmp, "bridge_prot.zip")
            with open(prot_bridge_zip, "wb") as f:
                f.write(_zip_bytes({"Undertale.sh": b"#!/bin/sh\necho evil\n"}))
            r_prot = lib._bridge_gog_to_portmaster(pm_gid, 1456487183, ut_recipe, prot_bridge_zip)
            self.assertFalse(r_prot["ok"])
            self.assertEqual(r_prot["error"], "protected_file")

            orig_max_files = gog.MAX_EXTRACT_FILES
            try:
                gog.MAX_EXTRACT_FILES = 2
                many_zip = os.path.join(self.tmp, "bridge_many.zip")
                with open(many_zip, "wb") as f:
                    f.write(_zip_bytes({f"a{i}.dat": b"x" for i in range(5)}))
                r_many = lib._bridge_gog_to_portmaster(pm_gid, 1456487183, ut_recipe, many_zip)
                self.assertFalse(r_many["ok"])
                self.assertEqual(r_many["error"], "archive_too_large")
            finally:
                gog.MAX_EXTRACT_FILES = orig_max_files
            # Existing bridged game.unx survived all rejected attempts intact
            self.assertTrue(os.path.isfile(os.path.join(lib.cart(pm_gid), "payload", "assets", "game.unx")))

            # 6. Reconcile round-trip preserves GOG & bridged PortMaster installs
            lib.writer.flush(timeout=5.0)
            lib2 = store.Library(sup)
            lib2.reconcile()
            self.assertEqual(lib2.games[r_scumm["id"]]["state"], "installed")
            self.assertEqual(lib2.games[r_dos["id"]]["state"], "installed")
            self.assertEqual(lib2.games[pm_gid]["state"], "installed")

            # 7. Sign out clears GOG credentials & zero secrets leaked in events
            so = lib2.cmd_gog_sign_out({})
            self.assertTrue(so["ok"])
            self.assertFalse(so["linked"])
            all_events = "\n".join(sup.events.lines)
            self.assertNotIn(self.srv.gog_valid_token, all_events)
            self.assertNotIn("valid-gog-code", all_events)
            self.assertNotIn("SECRET_SIG_TOKEN", all_events)
        finally:
            lib.close()

    def test_chiaki_discover_pair_wake_pin_reconcile_and_unpair_zero_leaks(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Mock UDP discovery returning a PS5
            ps5_resp = (
                b"HTTP/1.1 200 Ok\r\n"
                b"host-id:AABBCCDDEEFF\r\n"
                b"host-type:PS5\r\n"
                b"host-name:Living Room PS5\r\n"
                b"host-request-port:997\r\n"
                b"device-discovery-protocol-version:00030010\r\n"
            )
            lib.chiaki._udp_probe = lambda payload, port, timeout: (
                [(ps5_resp, ("192.168.1.50", port))] if port == streaming.PS5_DISCOVERY_PORT else []
            )
            disc = lib.cmd_chiaki_discover({"timeout_s": 0.1})
            self.assertTrue(disc["ok"], disc)
            self.assertEqual(len(disc["discovered"]), 1)
            self.assertEqual(disc["discovered"][0]["host_id"], "aabbccddeeff")
            self.assertEqual(disc["discovered"][0]["host_type"], "ps5")

            # 2. Pair rejects bad PIN, accepts valid 8-digit PIN
            bad_pair = lib.cmd_chiaki_pair({
                "host_ip": "192.168.1.50",
                "host_type": "ps5",
                "pin": "1234",
                "psn_account_id": "PSN_ACCT_123==",
            })
            self.assertFalse(bad_pair["ok"])
            self.assertEqual(bad_pair["error"], "invalid_pin")

            # Mock real RP-Regist transport so pair_host exercises store without live PS5 hardware
            lib.chiaki._register_fn = lambda *args, **kwargs: {
                "regist_key": "1122334455667788",
                "rp_key": "aabbccddeeff00112233445566778899",
            }
            pair = lib.cmd_chiaki_pair({
                "host_ip": "192.168.1.50",
                "host_type": "ps5",
                "pin": "12345678",
                "psn_account_id": "PSN_ACCT_123==",
                "host_name": "Living Room PS5",
                "mac": "AA:BB:CC:DD:EE:FF",
            })
            self.assertTrue(pair["ok"], pair)
            host = pair["host"]
            host_id = host["host_id"]
            self.assertEqual(host_id, "aabbccddeeff")
            self.assertNotIn("regist_key", host)
            self.assertNotIn("rp_key", host)
            self.assertNotIn("pin", host)

            # Pull secret keys directly from store to assert zero leakage everywhere else
            secret_rec = lib.chiaki.get_host(host_id, include_secrets=True)
            reg_key = secret_rec["regist_key"]
            rp_key = secret_rec["rp_key"]
            consoles_path = os.path.join(sup.args.accounts, "streaming", "consoles.json")
            self.assertEqual(stat.S_IMODE(os.stat(consoles_path).st_mode), 0o600)
            self.assertFalse(os.path.abspath(consoles_path).startswith(os.path.abspath(sup.args.saves)))

            # 3. streaming_status exposes public host with zero secrets
            sst = lib.cmd_streaming_status({})
            self.assertTrue(sst["ok"])
            self.assertEqual(len(sst["consoles"]), 1)
            sst_blob = json.dumps(sst)
            self.assertNotIn(reg_key, sst_blob)
            self.assertNotIn(rp_key, sst_blob)
            self.assertNotIn("12345678", sst_blob)

            # 4. Wake-on-LAN sends 102-byte magic packet
            sent_packets = []

            class FakeSock:
                def setsockopt(self, *args):
                    pass

                def sendto(self, data, addr):
                    sent_packets.append((data, addr))
                    return len(data)

                def close(self):
                    pass

            orig_wake = lib.chiaki.wake_host
            lib.chiaki.wake_host = lambda hid: orig_wake(hid, sock_factory=FakeSock)
            wake_res = lib.cmd_chiaki_wake({"host_id": host_id})
            self.assertTrue(wake_res["ok"], wake_res)
            self.assertTrue(wake_res["sent"])
            self.assertEqual(len(sent_packets), 2)
            ddp_pkts = [p for p in sent_packets if p[0].startswith(b"WAKEUP * HTTP/1.1")]
            wol_pkts = [p for p in sent_packets if len(p[0]) == 102 and p[0].startswith(b"\xff" * 6)]
            self.assertEqual(len(ddp_pkts), 1, sent_packets)
            self.assertEqual(ddp_pkts[0][1], ("192.168.1.50", 9302))
            self.assertEqual(len(wol_pkts), 1, sent_packets)

            # 5. chiaki_pin builds valid couchmix-chiaki cart tree with NON-SECRET stream.json & zero local saves (#46)
            pin_res = lib.cmd_chiaki_pin({"host_id": host_id, "preset": "1080p60"})
            self.assertTrue(pin_res["ok"], pin_res)
            gid = pin_res["id"]
            rec = lib.games[gid]
            self.assertEqual(rec["state"], "installed")
            self.assertEqual(rec["runtime"], "couchmix-chiaki")
            self.assertEqual(rec["adapter"], "chiaki-ps")
            self.assertTrue(rec["source"]["stream_only"])
            self.assertTrue(rec["no_local_saves"])
            self.assertEqual(rec["normalized_url"], f"chiaki://{host_id}")
            self.assertIsNone(lib.check_installed(gid))

            stream_json_path = os.path.join(lib.cart(gid), "payload", "stream.json")
            self.assertTrue(os.path.isfile(stream_json_path))
            with open(stream_json_path, encoding="utf-8") as sf:
                stream_json_text = sf.read()
            # Secrets MUST NEVER be stored in payload/stream.json (#46)
            self.assertNotIn(reg_key, stream_json_text)
            self.assertNotIn(rp_key, stream_json_text)
            self.assertNotIn("regist_key", stream_json_text)
            self.assertNotIn("rp_key", stream_json_text)

            with open(os.path.join(lib.cart(gid), "manifest.json"), encoding="utf-8") as f:
                man_obj = json.load(f)
            with self.assertRaises(mf.Refused):
                mf.Manifest(man_obj)
            man = mf.Manifest(man_obj, allow_internal_runtime=True)
            self.assertEqual(man.runtime, "couchmix-chiaki")
            self.assertEqual(man.adapter, "chiaki-ps")
            self.assertEqual(man.save_max, 0)
            self.assertEqual(man.network_mode, "lan_stream")
            # Zero local save directory created for stream_only tile
            self.assertFalse(os.path.exists(lib.save_dir(gid)))
            # Retry/download on stream_only tile refused cleanly (#99)
            dl_res = lib.cmd_download({"id": gid})
            self.assertFalse(dl_res["ok"])
            self.assertEqual(dl_res["error"], "stream_only")

            # Zero secret leakage in game.json, installed.json, events, broadcasts, or replies
            lib.writer.flush(timeout=5.0)
            with open(lib.record_path(gid), encoding="utf-8") as rf:
                rec_disk = rf.read()
            with open(lib.installed_path(gid), encoding="utf-8") as inf:
                inst_disk = inf.read()
            for leak_blob in (
                json.dumps(rec),
                rec_disk,
                inst_disk,
                "\n".join(sup.events.lines),
                json.dumps(sup.broadcasts),
                json.dumps(pin_res),
            ):
                self.assertNotIn(reg_key, leak_blob)
                self.assertNotIn(rp_key, leak_blob)
                self.assertNotIn("12345678", leak_blob)

            # Reconcile round-trip preserves stream_only tile
            lib2 = store.Library(sup)
            lib2.reconcile()
            self.assertEqual(lib2.games[gid]["state"], "installed")
            self.assertIsNone(lib2.check_installed(gid))

            # 6. chiaki_unpair refuses while that host's tile is actively streaming (prevents stranding stream.json)
            orig_running = sup.running_game_id
            sup.running_game_id = lambda: gid
            try:
                blocked = lib2.cmd_chiaki_unpair({"host_id": host_id})
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["error"], "running")
                self.assertIn("Disconnect", blocked["detail"])
                # Host and pinned stream.json remain intact until stream disconnects
                self.assertEqual(len(lib2.cmd_streaming_status({})["consoles"]), 1)
                self.assertTrue(os.path.isfile(stream_json_path))
                self.assertEqual(lib2.games[gid]["state"], "installed")
            finally:
                sup.running_game_id = orig_running

            # Once disconnected, chiaki_unpair removes host and scrubs stream.json from pinned tile
            unpair = lib2.cmd_chiaki_unpair({"host_id": host_id})
            self.assertTrue(unpair["ok"], unpair)
            self.assertEqual(lib2.cmd_streaming_status({})["consoles"], [])
            self.assertFalse(os.path.exists(stream_json_path))
            self.assertEqual(lib2.games[gid]["state"], "not_installed")
        finally:
            lib.close()

    def test_cloud_auth_catalog_pin_and_malicious_url_rejection(self):
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Honest on-console browser cloud auth status (no fake QR OAuth!)
            auth1 = lib.cmd_cloud_auth_start({"provider": "xcloud"})
            self.assertTrue(auth1["ok"], auth1)
            self.assertEqual(auth1["mode"], "on_console_browser")
            self.assertEqual(auth1["provider"], "xcloud")
            self.assertIn("browser", auth1["message"].lower())
            self.assertNotIn("qr_url", auth1)
            self.assertNotIn("device_code", auth1)
            self.assertTrue(os.path.isdir(auth1["profile_dir"]))

            cloud_secret = "xcloud-secret-oauth-token-123"
            sup.broadcasts.clear()
            done = lib.cmd_cloud_auth_start({
                "provider": "xcloud",
                "username": "XboxPlayer",
                "token": cloud_secret,
            })
            self.assertTrue(done["ok"], done)
            self.assertTrue(done["linked"])
            self.assertNotIn("token", done)
            self.assertNotIn("access_token", done)
            cloud_done_bcast = [m for m in sup.broadcasts if m.get("event") == "cloud_auth"]
            self.assertTrue(cloud_done_bcast)
            self.assertEqual(cloud_done_bcast[-1]["state"], "authorized")

            sst = lib.cmd_streaming_status({})
            self.assertTrue(sst["cloud_accounts"]["xcloud"]["linked"])
            self.assertEqual(sst["cloud_accounts"]["xcloud"]["username"], "XboxPlayer")
            self.assertFalse(sst["cloud_accounts"]["gfn"]["linked"])
            self.assertNotIn(cloud_secret, json.dumps(sst))
            self.assertNotIn(cloud_secret, "\n".join(sup.events.lines))

            # 2. Cloud catalog (xCloud + GeForce NOW)
            xc_cat = lib.cmd_cloud_catalog({"provider": "xcloud"})
            self.assertTrue(xc_cat["ok"], xc_cat)
            self.assertEqual(xc_cat["provider"], "xcloud")
            self.assertTrue(xc_cat["linked"])
            self.assertGreaterEqual(len(xc_cat["games"]), 12)
            self.assertFalse(xc_cat["games"][0]["pinned"])

            gfn_cat = lib.cmd_cloud_catalog({"provider": "gfn"})
            self.assertTrue(gfn_cat["ok"], gfn_cat)
            self.assertEqual(gfn_cat["provider"], "gfn")
            self.assertFalse(gfn_cat["linked"])
            self.assertGreaterEqual(len(gfn_cat["games"]), 10)

            # 3. Pin xCloud and GeForce NOW tiles -> valid couchmix-cloud cart trees
            pin_xc = lib.cmd_cloud_pin({"provider": "xcloud", "game_id": "halo-infinite", "preset": "1080p60"})
            self.assertTrue(pin_xc["ok"], pin_xc)
            xc_gid = pin_xc["id"]
            rec_xc = lib.games[xc_gid]
            self.assertEqual(rec_xc["state"], "installed")
            self.assertEqual(rec_xc["runtime"], "couchmix-cloud")
            self.assertEqual(rec_xc["adapter"], "cloud-xcloud")
            self.assertTrue(rec_xc["source"]["stream_only"])
            self.assertEqual(rec_xc["normalized_url"], "cloud://xcloud/halo-infinite")
            self.assertIsNone(lib.check_installed(xc_gid))

            with open(os.path.join(lib.cart(xc_gid), "payload", "cloud.json"), encoding="utf-8") as f:
                xc_desc = json.load(f)
            self.assertTrue(xc_desc["url"].startswith("https://www.xbox.com/"))
            self.assertEqual(xc_desc["adapter"], "cloud-xcloud")

            pin_gfn = lib.cmd_cloud_pin({"provider": "gfn", "game_id": "cyberpunk-2077", "preset": "720p60"})
            self.assertTrue(pin_gfn["ok"], pin_gfn)
            gfn_gid = pin_gfn["id"]
            self.assertEqual(lib.games[gfn_gid]["adapter"], "cloud-gfn")
            self.assertIsNone(lib.check_installed(gfn_gid))

            # Catalog now annotates pinned=True
            xc_cat_after = lib.cmd_cloud_catalog({"provider": "xcloud"})
            halo = next(g for g in xc_cat_after["games"] if g["game_id"] == "halo-infinite")
            self.assertTrue(halo["pinned"])
            self.assertEqual(halo["state"], "installed")

            # 4. Malicious / non-allowlisted URLs strictly rejected
            for bad_url in (
                "https://evil.example/play/game",
                "http://www.xbox.com/en-US/play/games/halo-infinite",
                "https://www.xbox.com@evil.example/play",
                "https://www.xbox.com/../../etc/passwd",
                "https://play.geforcenow.com/games?game-id=cross-provider",
            ):
                bad_pin = lib.cmd_cloud_pin({
                    "provider": "xcloud",
                    "game_id": "evil-game",
                    "game": {"title": "Evil", "launch_url": bad_url},
                })
                self.assertFalse(bad_pin["ok"], bad_url)
                self.assertEqual(bad_pin["error"], "disallowed_url", bad_pin)
            self.assertNotIn(urls.game_id("cloud://xcloud/evil-game"), lib.games)

            # 5. Reconcile round-trip preserves cloud tiles + sign out wipes browser profile dir
            pdir = lib.cloud.profile_dir("default", "xcloud", create=True)
            cookie_file = os.path.join(pdir, "Cookies")
            with open(cookie_file, "wb") as cf:
                cf.write(b"fake-cookie-data")
            lib.writer.flush(timeout=5.0)
            lib2 = store.Library(sup)
            lib2.reconcile()
            self.assertEqual(lib2.games[xc_gid]["state"], "installed")
            self.assertEqual(lib2.games[gfn_gid]["state"], "installed")

            so = lib2.cmd_cloud_sign_out({"provider": "xcloud"})
            self.assertTrue(so["ok"])
            self.assertFalse(so["linked"])
            self.assertFalse(os.path.exists(cookie_file))
            self.assertFalse(lib2.cmd_streaming_status({})["cloud_accounts"]["xcloud"]["linked"])
        finally:
            lib.close()

    def test_supervisor_wire_protocol_jail_stream_network_and_stream_only_saves(self):
        # 1. Verify all 21 Milestone 024 commands are registered in LIBRARY_COMMANDS
        expected_all = (
            "ra_status", "ra_login", "ra_sign_out", "ra_game_progress",
            "gog_status", "gog_auth_start", "gog_auth_cancel", "gog_sign_out",
            "gog_library", "gog_add",
            "streaming_status", "chiaki_discover", "chiaki_pair", "chiaki_unpair",
            "chiaki_pin", "chiaki_wake",
            "cloud_auth_start", "cloud_auth_cancel", "cloud_sign_out",
            "cloud_catalog", "cloud_pin",
        )
        for cmd in expected_all:
            self.assertIn(cmd, couchmix_supervisor.LIBRARY_COMMANDS, cmd)
            self.assertTrue(hasattr(store.Library, "cmd_" + cmd), f"missing store.Library.cmd_{cmd}")

        expected_async = (
            "ra_login", "ra_sign_out", "ra_game_progress",
            "gog_auth_start", "gog_sign_out", "gog_library", "gog_add",
            "chiaki_discover", "chiaki_pair", "chiaki_unpair", "chiaki_pin", "chiaki_wake",
            "cloud_auth_start", "cloud_sign_out", "cloud_catalog", "cloud_pin",
        )
        for cmd in expected_async:
            self.assertIn(cmd, couchmix_supervisor.ASYNC_LIBRARY_COMMANDS, cmd)

        # 2. Verify Supervisor._stream_network_allowed & real NetworkSession Jail guardrails
        rt_dir = os.path.join(self.tmp, "runtimes")
        os.makedirs(rt_dir, exist_ok=True)
        app_dir = os.path.join(self.tmp, "app")
        save_dir = os.path.join(self.tmp, "save")
        chiaki_creds = os.path.join(self.tmp, "chiaki-creds")
        cloud_prof = os.path.join(self.tmp, "cloud-prof")
        os.makedirs(app_dir, exist_ok=True)
        os.makedirs(save_dir, exist_ok=True)
        os.makedirs(chiaki_creds, mode=0o700, exist_ok=True)
        os.makedirs(cloud_prof, mode=0o700, exist_ok=True)
        creds_file = os.path.join(chiaki_creds, "creds.json")
        with open(creds_file, "w", encoding="utf-8") as cf:
            json.dump({"host_id": "aabbccddeeff", "regist_key": "k", "rp_key": "r"}, cf)
        os.chmod(creds_file, 0o600)

        chiaki_man = mf.Manifest({
            "couchmix": 1,
            "name": "PS5",
            "runtime": "couchmix-chiaki",
            "adapter": "chiaki-ps",
            "payload": "payload/stream.json",
            "save": {"max_bytes": 0},
        }, allow_internal_runtime=True)
        cloud_man = mf.Manifest({
            "couchmix": 1,
            "name": "Halo",
            "runtime": "couchmix-cloud",
            "adapter": "cloud-xcloud",
            "payload": "payload/cloud.json",
            "save": {"max_bytes": 0},
        }, allow_internal_runtime=True)
        untrusted_man = mf.Manifest({
            "couchmix": 1,
            "name": "Untrusted Native Cart",
            "runtime": "couchmix-1",
            "exec": ["bin/game"],
        })
        offline_man = mf.Manifest({
            "couchmix": 1,
            "name": "N64 ROM",
            "runtime": "couchmix-libretro",
            "adapter": "libretro-n64",
            "payload": "payload/game.z64",
        })

        # Dev carts (rec=None) and untrusted/mismatched provenance NEVER get stream_network
        self.assertFalse(couchmix_supervisor.Supervisor._stream_network_allowed(chiaki_man))
        self.assertFalse(couchmix_supervisor.Supervisor._stream_network_allowed(cloud_man))
        self.assertFalse(couchmix_supervisor.Supervisor._stream_network_allowed(chiaki_man, None))
        self.assertFalse(couchmix_supervisor.Supervisor._stream_network_allowed(cloud_man, None))
        for bad_src in ("url", "lan_drop", "itch", "gog", "portmaster"):
            self.assertFalse(
                couchmix_supervisor.Supervisor._stream_network_allowed(chiaki_man, {"source": {"kind": bad_src}})
            )
            self.assertFalse(
                couchmix_supervisor.Supervisor._stream_network_allowed(cloud_man, {"source": {"kind": bad_src}})
            )
        # Cross-provider mismatch rejected
        self.assertFalse(
            couchmix_supervisor.Supervisor._stream_network_allowed(chiaki_man, {"source": {"kind": "cloud"}})
        )
        self.assertFalse(
            couchmix_supervisor.Supervisor._stream_network_allowed(cloud_man, {"source": {"kind": "chiaki"}})
        )
        # Verified provenance enables stream_network ONLY for matching streaming runtime
        self.assertTrue(
            couchmix_supervisor.Supervisor._stream_network_allowed(chiaki_man, {"source": {"kind": "chiaki"}})
        )
        self.assertTrue(
            couchmix_supervisor.Supervisor._stream_network_allowed(cloud_man, {"source": {"kind": "cloud"}})
        )
        self.assertFalse(
            couchmix_supervisor.Supervisor._stream_network_allowed(untrusted_man, {"source": {"kind": "chiaki"}})
        )
        self.assertFalse(
            couchmix_supervisor.Supervisor._stream_network_allowed(offline_man, {"source": {"kind": "cloud"}})
        )

        # Chiaki jail ALWAYS keeps --unshare-net, uses lan_stream/chiaki, and mounts /run/chiaki-creds RO
        j_chiaki = cartjail.Jail(
            app_dir, None, chiaki_man, environ={}, dri=[], require_shim=False,
            runtimes_dir=rt_dir, network=True, network_mode="lan_stream",
            lan_stream_profile="chiaki", lan_stream_host="192.168.1.50",
            chiaki_creds_dir=chiaki_creds,
        )
        self.assertTrue(j_chiaki.network)
        self.assertEqual(j_chiaki.network_mode, "lan_stream")
        self.assertEqual(j_chiaki.lan_stream_profile, "chiaki")
        argv_chiaki = j_chiaki.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_chiaki)
        self.assertIn(cartjail.JAIL_CHIAKI_CREDS, argv_chiaki)

        # Cloud jail ALWAYS keeps --unshare-net, uses public-internet, and mounts /run/cloud-profile (never /save)
        j_cloud = cartjail.Jail(
            app_dir, None, cloud_man, environ={}, dri=[], require_shim=False,
            runtimes_dir=rt_dir, network=True, network_mode="public-internet",
            cloud_profile_dir=cloud_prof,
        )
        self.assertTrue(j_cloud.network)
        self.assertEqual(j_cloud.network_mode, "public-internet")
        self.assertFalse(j_cloud.has_writable_save)
        argv_cloud = j_cloud.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_cloud)
        self.assertIn(cartjail.JAIL_CLOUD_PROFILE, argv_cloud)

        # Offline built-in runtimes NEVER get network even if forced!
        j_offline = cartjail.Jail(
            app_dir, save_dir, offline_man, environ={}, dri=[], require_shim=False,
            runtimes_dir=rt_dir, network=True,
        )
        self.assertFalse(j_offline.network)
        self.assertIsNone(j_offline.network_mode)
        self.assertIn("--unshare-net", j_offline.argv(10, 11, 12, 13))

        # 3. Verify Supervisor.handle() redacts Milestone 024 secrets from command event logs
        ev_log = DummyEvents()
        fake_sup = types.SimpleNamespace(
            events=ev_log,
            library=types.SimpleNamespace(
                cmd_chiaki_pair=lambda msg: {"ok": True},
                cmd_ra_login=lambda msg: {"ok": True},
            ),
        )
        couchmix_supervisor.Supervisor.handle(
            fake_sup,
            None,
            {"cmd": "chiaki_pair", "host_ip": "192.168.1.50", "pin": "87654321", "psn_account_id": "ACCT=="},
        )
        couchmix_supervisor.Supervisor.handle(
            fake_sup,
            None,
            {"cmd": "ra_login", "username": "u1", "password": "top-secret-ra-password", "token": "tok-secret"},
        )
        logged = "\n".join(ev_log.lines)
        self.assertNotIn("87654321", logged)
        self.assertNotIn("top-secret-ra-password", logged)
        self.assertNotIn("tok-secret", logged)

        # 4. Verify Supervisor.sync_saves() skips save-sync errors for stream_only games with save_max == 0
        sync_events = DummyEvents()
        fake_sync_sup = types.SimpleNamespace(events=sync_events)

        class ExplodingSaves:
            def sync(self, observer=None):
                raise FileNotFoundError("no save dir")

            def sync_progress(self):
                return {}

        g_stream = couchmix_supervisor.Game("chiaki-tile", "/tmp/l.log", "/tmp/l.frames", game_id="abcd1234abcd1234", man=chiaki_man)
        g_stream.stream_only = True
        g_stream.save_dir = os.path.join(self.tmp, "nonexistent-save-dir")
        g_stream.saves = ExplodingSaves()
        couchmix_supervisor.Supervisor.sync_saves(fake_sync_sup, g_stream)
        self.assertEqual(sync_events.lines, [])

    def test_lan_companion_auth_mode_ra_and_gog(self):
        """#29, #36, #37, #43, #49, #50, #68, #70: token-gated LAN companion auth for RA & GOG."""
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. RA companion auth via lan_drop_start(auth_mode="retroachievements")
            st_ra = lib.cmd_lan_drop_start({"auth_mode": "retroachievements", "bind_host": "127.0.0.1"})
            self.assertTrue(st_ra["ok"], st_ra)
            self.assertEqual(st_ra["auth_mode"], "retroachievements")
            self.assertTrue(st_ra["companion_url"].startswith("http://127.0.0.1:"))

            req_ra = urllib.request.Request(
                st_ra["companion_url"] + "/auth",
                data=json.dumps({"username": "retroplayer", "token": self.srv.ra_valid_token}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ra, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body_ra = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_ra["ok"], body_ra)
            self.assertTrue(lib.cmd_ra_status({})["linked"])
            self.assertEqual(lib.cmd_ra_status({})["username"], "retroplayer")
            self.assertTrue(any(
                ev.get("event") == "ra_auth" and ev.get("linked") is True and ev.get("username") == "retroplayer"
                for ev in sup.broadcasts
            ))
            self.assertTrue(any(
                ev.get("event") == "lan_drop_auth" and ev.get("auth_mode") == "retroachievements" and ev.get("ok") is True
                for ev in sup.broadcasts
            ))

            # 2. gog_auth_start spins up GOG companion server (companion_url + lan_url) & stops on cancel/complete
            sup.broadcasts.clear()
            st_gog = lib.cmd_gog_auth_start({"bind_host": "127.0.0.1"})
            self.assertTrue(st_gog["ok"], st_gog)
            self.assertTrue(st_gog.get("companion_url", "").startswith("http://127.0.0.1:"))
            self.assertEqual(st_gog.get("lan_url"), st_gog["companion_url"])
            self.assertTrue(lib.cmd_lan_drop_status({})["active"])

            # Cancel stops companion cleanly
            can = lib.cmd_gog_auth_cancel({})
            self.assertTrue(can["ok"])
            self.assertFalse(lib.cmd_lan_drop_status({})["active"])

            # Start again and submit redirect URL over companion HTTP endpoint
            st_gog2 = lib.cmd_gog_auth_start({"bind_host": "127.0.0.1"})
            self.assertTrue(st_gog2["ok"], st_gog2)
            state_tok = st_gog2["oauth_state"]
            req_gog = urllib.request.Request(
                st_gog2["companion_url"] + "/auth",
                data=json.dumps({
                    "redirect_url": f"https://embed.gog.com/on_login_success?origin=client&code=valid-gog-code&state={state_tok}",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_gog, timeout=5.0) as resp:
                self.assertEqual(resp.status, 200)
                body_gog = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body_gog["ok"], body_gog)
            self.assertTrue(lib.cmd_gog_status({})["linked"])
            self.assertEqual(lib.cmd_gog_status({})["username"], "GogHero")
            self.assertTrue(any(
                ev.get("event") == "gog_auth" and ev.get("linked") is True and ev.get("username") == "GogHero"
                for ev in sup.broadcasts
            ))
            # Wait briefly for companion auto-shutdown timer
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and lib.cmd_lan_drop_status({})["active"]:
                time.sleep(0.05)
            self.assertFalse(lib.cmd_lan_drop_status({})["active"])
        finally:
            lib.close()

    def test_supervisor_chiaki_cloud_and_live_ra_launch_wiring(self):
        """#1, #3, #4, #17, #32, #46, #77, #81: Chiaki creds dir + NetworkSession,
        Cloud public-internet endpoints + cloud_profile_dir, live RA ram.bin arg & polling."""
        sup = DummySupervisor(self.tmp)
        lib = store.Library(sup)
        lib.reconcile()
        try:
            # 1. Verify live RA --ra-ram-out injection & watch_ra_ram polling -> achievement_unlocked
            rom_path = os.path.join(self.tmp, "star.z64")
            with open(rom_path, "wb") as f:
                f.write(_make_n64_z64("STAR QUEST 64"))
            rom_hash = retroachievements.hash_rom_for_ra(rom_path, "libretro-n64")
            self.srv.ra_hash_to_id[rom_hash] = 4242

            ra_gid = urls.game_id("landrop://1234567890abcdef")
            os.makedirs(lib.dir(ra_gid), exist_ok=True)
            res_wrap = fetch.wrap_local_payload(
                rom_path, lib.cart(ra_gid), identity_url="landrop://1234567890abcdef", filename="star.z64",
            )
            rec = lib.new_record("landrop://1234567890abcdef", "landrop://1234567890abcdef", ra_gid)
            lib.apply_validation(rec, res_wrap)
            rec["state"] = "installed"
            lib.games[ra_gid] = rec
            self.assertTrue(lib.cmd_ra_login({"username": "retroplayer", "token": self.srv.ra_valid_token})["ok"])

            ra_dir = tempfile.mkdtemp(prefix="cm-ra-test-", dir=self.tmp)
            os.chmod(ra_dir, 0o700)
            ram_path = os.path.join(ra_dir, "ram.bin")
            ram = bytearray(0x40)
            ram[0x10] = 0x01  # unlocks Achievement 101 ("First Coin")
            with open(ram_path, "wb") as f:
                f.write(ram)

            fake_sup = types.SimpleNamespace(
                args=types.SimpleNamespace(
                    video_driver=None, game_env=[], heartbeat_deadline=0.5,
                    runner_arg=[], bwrap="/fake-bwrap", scope=False,
                ),
                events=sup.events,
                library=lib,
                abandon=mock.Mock(return_value={"ok": False}),
            )
            libretro_man = mf.Manifest({
                "couchmix": 1,
                "name": "Star Quest 64",
                "runtime": "couchmix-libretro",
                "adapter": "libretro-n64",
                "payload": "payload/star.z64",
            })
            g_ra = couchmix_supervisor.Game("star", "/tmp/l.log", "/tmp/l.frames", game_id=ra_gid, profile="default", man=libretro_man)
            g_ra.tree = lib.cart(ra_gid)
            g_ra.save_path = os.path.join(self.tmp, "ra-save")
            g_ra.cache_path = None
            g_ra.ra_ram_dir = ra_dir
            g_ra.ra_ram_temp = True
            g_ra.exited.set()

            # Poll once via watch_ra_ram and confirm achievement_unlocked broadcast
            sup.broadcasts.clear()
            couchmix_supervisor.Supervisor.watch_ra_ram(fake_sup, g_ra)
            unlock_events = [m for m in sup.broadcasts if m.get("event") == "achievement_unlocked"]
            self.assertEqual(len(unlock_events), 1, sup.broadcasts)
            self.assertEqual(unlock_events[0]["achievement"]["id"], 101)

            # Verify spawn_game passes ra_ram_dir to Jail & injects --ra-ram-out /run/couchmix-ra/ram.bin
            jailed = mock.Mock()
            jailed.build.return_value = (
                ["/fake-bwrap", "--", "/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", "libretro-n64", "/app/payload/star.z64"],
                [],
            )
            fake_sup.cgroup_of = mock.Mock(return_value="/sys/fs/cgroup/fake")
            fake_sup.tasks_fallback = mock.Mock(return_value=None)
            g_ra.log_path = os.path.join(self.tmp, "ra.log")
            with (mock.patch.object(couchmix_supervisor.cartjail, "Jail", return_value=jailed) as j_fac,
                  mock.patch.object(couchmix_supervisor.subprocess, "Popen", side_effect=OSError("stop-after-cmd")) as popen_mock):
                couchmix_supervisor.Supervisor.spawn_game(fake_sup, g_ra)
            self.assertEqual(j_fac.call_args.kwargs["ra_ram_dir"], ra_dir)
            cmd_passed = popen_mock.call_args.args[0]
            self.assertIn("--ra-ram-out", cmd_passed)
            self.assertIn("/run/couchmix-ra/ram.bin", cmd_passed)
            # Cleanup removed ra_ram_dir on launch failure
            self.assertFalse(os.path.exists(ra_dir))

            # 2. Verify Chiaki _write_chiaki_creds_dir writes ONLY 0600 creds.json (no consoles.json) & cleans up
            lib.chiaki._register_fn = lambda *args, **kwargs: {
                "regist_key": "1122334455667788",
                "rp_key": "aabbccddeeff00112233445566778899",
            }
            p_res = lib.cmd_chiaki_pair({
                "host_ip": "192.168.1.50",
                "host_type": "ps5",
                "pin": "12345678",
                "psn_account_id": "PSN_ACCT_123==",
                "host_name": "PS5",
            })
            hid = p_res["host"]["host_id"]
            sup_helper = types.SimpleNamespace(
                args=sup.args,
                library=lib,
                launch_seq=1,
            )
            cdir = couchmix_supervisor.Supervisor._write_chiaki_creds_dir(sup_helper, hid, "1080p60")
            self.assertEqual(stat.S_IMODE(os.stat(cdir).st_mode), 0o700)
            self.assertEqual(os.listdir(cdir), ["creds.json"])
            self.assertEqual(stat.S_IMODE(os.stat(os.path.join(cdir, "creds.json")).st_mode), 0o600)
            self.assertFalse(os.path.exists(os.path.join(cdir, "consoles.json")))

            # Verify start_network wires Chiaki with lan_stream_profile="chiaki" (no https/http ports)
            g_chiaki = couchmix_supervisor.Game("ps5", "/tmp/l.log", "/tmp/l.frames", game_id="chiaki1", profile="default")
            g_chiaki.network_mode = "lan_stream"
            g_chiaki.lan_stream_profile = "chiaki"
            g_chiaki.lan_stream_host = "192.168.1.50"
            g_chiaki.chiaki_creds_dir = cdir
            g_chiaki.chiaki_creds_temp = True
            g_chiaki.jail = mock.Mock(namespace_ids={"net": 1})
            g_chiaki.jail.read_info.return_value = 9999
            g_chiaki.proc = mock.Mock()
            g_chiaki.proc.poll.return_value = None
            fake_net_sess = mock.Mock()
            fake_net_sess.alive.return_value = False
            net_sup = types.SimpleNamespace(
                args=types.SimpleNamespace(scope=False),
                lock=threading.RLock(),
                game=None,
                events=sup.events,
                watch_network=mock.Mock(),
                find_game=mock.Mock(),
            )
            with mock.patch.object(netmod, "NetworkSession", return_value=fake_net_sess) as ns_mock:
                couchmix_supervisor.Supervisor.start_network(net_sup, g_chiaki)
            ns_kwargs = ns_mock.call_args.kwargs
            self.assertEqual(ns_kwargs["mode"], "lan_stream")
            self.assertEqual(ns_kwargs["lan_stream_profile"], "chiaki")
            self.assertEqual(ns_kwargs["lan_stream_host"], "192.168.1.50")
            self.assertNotIn("lan_stream_https_port", ns_kwargs)
            self.assertNotIn("lan_stream_http_port", ns_kwargs)

            couchmix_supervisor.Supervisor._cleanup_moonlight_launch(g_chiaki)
            self.assertFalse(os.path.exists(cdir))

            # 3. Verify Cloud endpoints use netmod.cloud_stream_endpoints & public-internet NetworkSession
            xc_eps = netmod.cloud_stream_endpoints("cloud-xcloud")
            self.assertTrue(xc_eps)
            g_cloud = couchmix_supervisor.Game("halo", "/tmp/l.log", "/tmp/l.frames", game_id="cloud1", profile="default")
            g_cloud.network_mode = "public-internet"
            g_cloud.network_endpoints = list(xc_eps)
            g_cloud.jail = mock.Mock(namespace_ids={"net": 2})
            g_cloud.jail.read_info.return_value = 9998
            g_cloud.proc = mock.Mock()
            g_cloud.proc.poll.return_value = None
            with mock.patch.object(netmod, "NetworkSession", return_value=fake_net_sess) as ns_mock2:
                couchmix_supervisor.Supervisor.start_network(net_sup, g_cloud)
            self.assertEqual(ns_mock2.call_args.kwargs.get("mode", "public-internet"), "public-internet")
            self.assertEqual(ns_mock2.call_args.args[1], xc_eps)
        finally:
            lib.close()


if __name__ == "__main__":
    unittest.main()
