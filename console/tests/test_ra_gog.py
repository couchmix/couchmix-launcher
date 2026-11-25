"""Unit and loopback HTTP tests for RetroAchievements, GOG Curated Recipes, and Wave 3 Identification.

Covers Milestone 024 (`docs/MILESTONE_024.md`):
  - `console/library/retroachievements.py`: 0600 credential storage & traversal rejection,
    deep secret redaction, rcheevos-compatible ROM & disc hashing (NES iNES strip, SNES 8 KiB+512
    copier strip, N64 .z64/.v64/.n64 normalization, Arcade filename stem hash, PS1 ISO9660
    `SYSTEM.CNF` boot executable hash in 2048-byte `.iso` & 2352-byte `.bin`/`.cue`, Dreamcast
    `IP.BIN` + boot binary hash, `.chd` fallback), full `evaluate_mem_condition` (8/16/24/32-bit,
    Bit0..Bit7 `M`..`T`, `L`/`U`, Delta `d`, `ResetIf` `R:`, `AddSource` `A:`, `SubSource` `B:`,
    hit counts `.N.`/`(N)`, Alt Groups `S`), mock RA Connect API login/identify/patch/unlocks/award,
    offline queue + reconnect flush, and multi-frame RAM snapshot evaluation.
  - `console/library/gog.py`: 0600 credential storage & redaction, 14 live-verified native ARM64
    `GOG_RECIPES` (no Wine/Box64, no Celeste, no fabricated cover URLs), OAuth PKCE with mandatory
    `state` check, pasted GOG redirect URL code extraction, automatic `refresh_token` rotation on
    expiry and 401 retry, strict `list_ready_games` filtering, and real installer extraction for
    plain `.zip`, Linux makeself/MojoSetup `.sh` (`data/noarch/game/` strip), and Windows Inno Setup
    `.exe` (via `innoextract`, refusing missing `innoextract` and raw `.exe` binaries).
  - `console/library/identify.py`: Wave 3 formats and regression checks.
"""

import hashlib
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
import unittest
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import gog, identify, retroachievements as ra, urls  # noqa: E402


# ─── synthetic fixture builders ───────────────────────────────────────────

def _zip_bytes(entries, *, symlinks=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
        for link_name, link_target in (symlinks or {}).items():
            zi = zipfile.ZipInfo(link_name)
            zi.create_system = 3
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(zi, link_target)
    return buf.getvalue()


def _make_n64_z64(title="SUPER MARIO 64", extra_len=128):
    buf = bytearray(0x40 + extra_len)
    buf[0:4] = b"\x80\x37\x12\x40"
    raw = title.encode("ascii")[:20].ljust(20, b" ")
    buf[0x20:0x34] = raw
    for i in range(0x40, len(buf)):
        buf[i] = i & 0xFF
    return bytes(buf)


def _to_v64(z64_bytes):
    out = bytearray(z64_bytes)
    n = len(out) & ~1
    out[0:n:2] = z64_bytes[1:n:2]
    out[1:n:2] = z64_bytes[0:n:2]
    return bytes(out)


def _to_n64(z64_bytes):
    out = bytearray(z64_bytes)
    n = len(out) & ~3
    out[0:n:4] = z64_bytes[3:n:4]
    out[1:n:4] = z64_bytes[2:n:4]
    out[2:n:4] = z64_bytes[1:n:4]
    out[3:n:4] = z64_bytes[0:n:4]
    return bytes(out)


def _build_iso9660(files_dict, *, sector0_prefix=b""):
    """Build a minimal, standards-compliant 2048-byte-sector ISO9660 disc image."""
    sectors = [bytearray(2048) for _ in range(19)]
    if sector0_prefix:
        sectors[0][:len(sector0_prefix)] = sector0_prefix[:2048]

    # Sector 16: Primary Volume Descriptor
    pvd = sectors[16]
    pvd[0] = 1
    pvd[1:6] = b"CD001"
    pvd[6] = 1
    # Root directory record at offset 156..190 (pointing to LBA 18)
    pvd[156] = 34
    struct.pack_into("<I", pvd, 156 + 2, 18)
    struct.pack_into("<I", pvd, 156 + 10, 2048)
    pvd[156 + 25] = 0x02
    pvd[156 + 32] = 1
    pvd[156 + 33] = 0

    # Sector 17: Volume Descriptor Set Terminator
    sectors[17][0] = 255
    sectors[17][1:6] = b"CD001"
    sectors[17][6] = 1

    # Sector 18: Root directory entries; file extents start at LBA 19
    root_dir = sectors[18]
    dir_pos = 0
    next_lba = 19
    for fname, content in files_dict.items():
        name_bytes = f"{fname};1".encode("ascii")
        rec_len = 33 + len(name_bytes)
        if rec_len % 2 == 1:
            rec_len += 1
        rec = bytearray(rec_len)
        rec[0] = rec_len
        struct.pack_into("<I", rec, 2, next_lba)
        struct.pack_into("<I", rec, 10, len(content))
        rec[25] = 0x00
        rec[32] = len(name_bytes)
        rec[33:33 + len(name_bytes)] = name_bytes
        root_dir[dir_pos:dir_pos + rec_len] = rec
        dir_pos += rec_len

        n_secs = max(1, (len(content) + 2047) // 2048)
        for s_idx in range(n_secs):
            sec = bytearray(2048)
            chunk = content[s_idx * 2048:(s_idx + 1) * 2048]
            sec[:len(chunk)] = chunk
            sectors.append(sec)
        next_lba += n_secs

    return b"".join(bytes(s) for s in sectors)


def _iso_to_raw2352_mode2(iso_bytes):
    """Wrap 2048-byte ISO9660 sectors into raw 2352-byte Mode 2 XA Form 1 CD sectors."""
    sync_hdr = b"\x00" + (b"\xff" * 10) + b"\x00" + (b"\x00" * 12)  # 24 bytes
    ecc_pad = b"\x00" * 280
    out = bytearray()
    for off in range(0, len(iso_bytes), 2048):
        sec = iso_bytes[off:off + 2048].ljust(2048, b"\x00")
        out.extend(sync_hdr)
        out.extend(sec)
        out.extend(ecc_pad)
    return bytes(out)


def _make_fake_innoextract(directory, app_files):
    """Create an executable mock `innoextract` script that writes `app_files` into `<output-dir>/app/`."""
    script_path = os.path.join(directory, "mock_innoextract.py")
    encoded_map = {k: list(v) for k, v in app_files.items()}
    code = (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"FILES = {json.dumps(encoded_map)}\n"
        "out_dir = None\n"
        "args = sys.argv[1:]\n"
        "for i, a in enumerate(args):\n"
        "    if a == '--output-dir' and i + 1 < len(args):\n"
        "        out_dir = args[i + 1]\n"
        "if not out_dir:\n"
        "    sys.stderr.write('missing --output-dir\\n')\n"
        "    sys.exit(2)\n"
        "for rel, raw in FILES.items():\n"
        "    dest = os.path.join(out_dir, 'app', *rel.split('/'))\n"
        "    os.makedirs(os.path.dirname(dest), exist_ok=True)\n"
        "    with open(dest, 'wb') as f:\n"
        "        f.write(bytes(raw))\n"
    )
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(code)
    os.chmod(script_path, 0o755)
    return script_path


# ─── mock loopback servers ────────────────────────────────────────────────

class _QuietHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass


class FakeRAServer:
    """Mock RetroAchievements Connect API (`dorequest.php`) on 127.0.0.1."""

    def __init__(self):
        self.valid_user = "retroplayer"
        self.valid_password = "super_secret_ra_password"
        self.valid_token = "ra_tok_secret_98765"
        self.hash_to_game = {}
        self.games = {
            4200: {
                "ID": 4200,
                "Title": "Super Test World",
                "ImageIcon": "/Images/004200.png",
                "Achievements": [
                    {
                        "ID": 101,
                        "Title": "First Coin",
                        "Description": "Collect 5 coins",
                        "Points": 10,
                        "MemAddr": "0xH0010=5",
                        "BadgeName": "11001",
                        "Flags": 3,
                    },
                    {
                        "ID": 102,
                        "Title": "High Score",
                        "Description": "Reach score >= 500 with 3 lives",
                        "Points": 25,
                        "MemAddr": "0xH0011=3_0x 0020>=500",
                        "BadgeName": "11002",
                        "Flags": 3,
                    },
                    {
                        "ID": 103,
                        "Title": "Unofficial Debug",
                        "Description": "Ignored unofficial achievement",
                        "Points": 5,
                        "MemAddr": "0xH0012=1",
                        "BadgeName": "11003",
                        "Flags": 5,
                    },
                ],
            }
        }
        self.unlocks = {4200: []}
        self.awarded_calls = []
        self.offline = False
        self.requests = []

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _dispatch(self, params):
                if parent.offline:
                    self.close_connection = True
                    self.connection.close()
                    return
                action = (params.get("r") or [""])[0]
                parent.requests.append((action, dict(params)))

                if action == "login2":
                    u = (params.get("u") or [""])[0]
                    p = (params.get("p") or [""])[0]
                    if u == parent.valid_user and p == parent.valid_password:
                        return self._send_json(200, {
                            "Success": True,
                            "User": parent.valid_user,
                            "Token": parent.valid_token,
                            "Score": 1250,
                        })
                    return self._send_json(200, {"Success": False, "Error": "Invalid credentials"})

                if action == "ping":
                    u = (params.get("u") or [""])[0]
                    t = (params.get("t") or [""])[0]
                    if u == parent.valid_user and t == parent.valid_token:
                        return self._send_json(200, {"Success": True})
                    return self._send_json(200, {"Success": False, "Error": "Invalid token"})

                if action == "gameid":
                    m = (params.get("m") or [""])[0].lower()
                    gid = parent.hash_to_game.get(m, 0)
                    return self._send_json(200, {"Success": True, "GameID": gid})

                # Authenticated endpoints below
                u = (params.get("u") or [""])[0]
                t = (params.get("t") or [""])[0]
                if u != parent.valid_user or t != parent.valid_token:
                    return self._send_json(401, {"Success": False, "Error": "Invalid token"})

                if action == "patch":
                    gid = int((params.get("g") or ["0"])[0])
                    if gid not in parent.games:
                        return self._send_json(200, {"Success": False, "Error": "Unknown game"})
                    return self._send_json(200, {"Success": True, "PatchData": parent.games[gid]})

                if action == "unlocks":
                    gid = int((params.get("g") or ["0"])[0])
                    return self._send_json(200, {
                        "Success": True,
                        "GameID": gid,
                        "UserUnlocks": list(parent.unlocks.get(gid, [])),
                    })

                if action == "awardachievement":
                    aid = int((params.get("a") or ["0"])[0])
                    hc = (params.get("h") or ["0"])[0] == "1"
                    parent.awarded_calls.append({"id": aid, "hardcore": hc})
                    for gid, g in parent.games.items():
                        if any(a["ID"] == aid for a in g["Achievements"]):
                            if aid not in parent.unlocks[gid]:
                                parent.unlocks[gid].append(aid)
                    return self._send_json(200, {
                        "Success": True,
                        "AchievementID": aid,
                        "Score": 1260,
                        "AchievementsRemaining": 1,
                    })

                return self._send_json(404, {"Success": False, "Error": "Unknown action"})

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                params = urllib.parse.parse_qs(u.query)
                self._dispatch(params)

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode("utf-8", "replace")
                params = urllib.parse.parse_qs(body)
                u = urllib.parse.urlsplit(self.path)
                qparams = urllib.parse.parse_qs(u.query)
                for k, v in qparams.items():
                    params.setdefault(k, v)
                self._dispatch(params)

            def log_message(self, fmt, *args):
                pass

        self.srv = _QuietHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/dorequest.php"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FakeGogServer:
    """Mock GOG auth + embed API server on 127.0.0.1 (with refresh_token support)."""

    def __init__(self):
        self.valid_code = "gog_auth_code_ok"
        self.access_token = "gog_access_secret_111"
        self.refresh_token = "gog_refresh_secret_222"
        self.refreshed_access_token = "gog_access_refreshed_333"
        self.refreshed_refresh_token = "gog_refresh_rotated_444"
        self.owned_ids = [
            1207658695,  # Beneath a Steel Sky (ScummVM, verified)
            1207658901,  # Tyrian 2000 (DOSBox, verified)
            1453375253,  # Stardew Valley (PortMaster Bridge, verified)
            999000111,   # Unsupported Windows-only AAA game
            999000222,   # Another unsupported Windows-only game
        ]
        self.last_token_form = None
        self.refresh_calls = 0
        self.require_refreshed_token = False
        self.offline = False

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _send_json(self, code, obj):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _authed(self):
                expected = parent.refreshed_access_token if parent.require_refreshed_token else parent.access_token
                return self.headers.get("Authorization") == f"Bearer {expected}"

            def do_POST(self):
                if parent.offline:
                    self.close_connection = True
                    self.connection.close()
                    return
                n = int(self.headers.get("Content-Length") or 0)
                form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
                u = urllib.parse.urlsplit(self.path)
                if u.path == "/token":
                    parent.last_token_form = form
                    grant = (form.get("grant_type") or [""])[0]
                    if grant == "authorization_code" and form.get("code") == [parent.valid_code]:
                        return self._send_json(200, {
                            "access_token": parent.access_token,
                            "refresh_token": parent.refresh_token,
                            "expires_in": 3600,
                            "user_id": "777001",
                        })
                    if grant == "refresh_token" and form.get("refresh_token") == [parent.refresh_token]:
                        parent.refresh_calls += 1
                        return self._send_json(200, {
                            "access_token": parent.refreshed_access_token,
                            "refresh_token": parent.refreshed_refresh_token,
                            "expires_in": 3600,
                            "user_id": "777001",
                        })
                    return self._send_json(401, {"error": "invalid_grant"})
                return self._send_json(404, {"error": "not_found"})

            def do_GET(self):
                if parent.offline:
                    self.close_connection = True
                    self.connection.close()
                    return
                u = urllib.parse.urlsplit(self.path)
                if not self._authed():
                    return self._send_json(401, {"error": "unauthorized"})
                if u.path == "/userData.json":
                    return self._send_json(200, {
                        "username": "gogplayer",
                        "userId": "777001",
                    })
                if u.path == "/user/data/games":
                    return self._send_json(200, {"owned": list(parent.owned_ids)})
                if u.path.startswith("/account/gameDetails/") and u.path.endswith(".json"):
                    pid_str = u.path.rsplit("/", 1)[-1][:-5]
                    pid = int(pid_str)
                    if pid not in parent.owned_ids:
                        return self._send_json(404, {"error": "not_owned"})
                    return self._send_json(200, {
                        "title": gog.GOG_RECIPES.get(pid, {}).get("title", f"Game {pid}"),
                        "downloads": [
                            [
                                "English",
                                {
                                    "windows": [
                                        {
                                            "manualUrl": f"/downloads/{pid}/setup_win.exe?token=signed_win",
                                            "name": f"setup_{pid}_win.exe",
                                            "size": "120 MB",
                                        }
                                    ],
                                    "linux": [
                                        {
                                            "manualUrl": f"/downloads/{pid}/linux.sh?token=signed_lin",
                                            "name": f"game_{pid}_linux.sh",
                                            "size": "118 MB",
                                        }
                                    ],
                                },
                            ]
                        ],
                    })
                return self._send_json(404, {"error": "not_found"})

            def log_message(self, fmt, *args):
                pass

        self.srv = _QuietHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# ─── RetroAchievements tests ──────────────────────────────────────────────

class RetroAchievementsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-ra-test-")
        self.accounts = os.path.join(self.tmp, "accounts")
        self.cache = os.path.join(self.tmp, "cache")
        self.server = FakeRAServer()

    def tearDown(self):
        self.server.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, data):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_account_store_0600_and_traversal_rejection(self):
        os.makedirs(self.accounts, exist_ok=True)
        os.chmod(self.accounts, 0o755)
        store = ra.RetroAchievementsAccountStore(self.accounts)
        store.save("default", {"username": "alice", "token": "ra_secret_tok"})
        cred_path = os.path.join(self.accounts, "default", "retroachievements.json")
        self.assertTrue(os.path.isfile(cred_path))
        self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(cred_path)).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)

        loaded = store.load("default")
        self.assertEqual(loaded["username"], "alice")
        self.assertEqual(loaded["token"], "ra_secret_tok")

        pub = store.public_status("default")
        self.assertTrue(pub["linked"])
        self.assertEqual(pub["username"], "alice")
        self.assertNotIn("ra_secret_tok", json.dumps(pub))
        self.assertNotIn("token", pub)

        self.assertFalse(store.public_status("player2")["linked"])

        for bad_id in ("../saves/default", "..", "/etc/passwd", "a/b", "", ".hidden"):
            with self.assertRaises(ValueError, msg=f"should reject {bad_id!r}"):
                store.save(bad_id, {"username": "x", "token": "y"})
            with self.assertRaises(ValueError, msg=f"should reject {bad_id!r}"):
                store.load(bad_id)

        self.assertTrue(store.delete("default"))
        self.assertFalse(store.delete("default"))
        self.assertIsNone(store.load("default"))

    def test_redact_scrubs_secrets_and_query_params(self):
        payload = {
            "username": "alice",
            "token": "tok_secret_1",
            "password": "pw_secret_2",
            "api_key": "key_secret_3",
            "authorization": "Bearer bearer_secret_4",
            "points": 50,
            "nested": [
                "https://retroachievements.org/dorequest.php?r=login2&u=alice&p=pw_secret_2&t=tok_secret_1",
                {"header": "Bearer another_secret_5"},
            ],
        }
        scrubbed = ra.redact(payload)
        dumped = json.dumps(scrubbed)
        for secret in ("tok_secret_1", "pw_secret_2", "key_secret_3", "bearer_secret_4", "another_secret_5"):
            self.assertNotIn(secret, dumped)
        self.assertEqual(scrubbed["username"], "alice")
        self.assertEqual(scrubbed["points"], 50)
        self.assertEqual(scrubbed["token"], "[REDACTED]")
        self.assertEqual(scrubbed["password"], "[REDACTED]")

    def test_hash_rom_for_ra_all_adapters_rcheevos_compliant(self):
        # 1. NES strips 16-byte iNES header
        nes_body = b"\xAA\xBB\xCC\xDD" * 64
        nes_with_hdr = self._write("game.nes", b"NES\x1a" + (b"\x01" * 12) + nes_body)
        self.assertEqual(ra.hash_rom_for_ra(nes_with_hdr, "libretro-nes"), hashlib.md5(nes_body).hexdigest())

        nes_raw = self._write("raw.nes", nes_body)
        self.assertEqual(ra.hash_rom_for_ra(nes_raw, "libretro-nes"), hashlib.md5(nes_body).hexdigest())

        # 2. SNES strips 512-byte copier header when size % 8192 == 512
        snes_clean = b"\x55" * 8192
        snes_copier = (b"\x00" * 512) + snes_clean
        p_clean = self._write("clean.sfc", snes_clean)
        p_copier = self._write("copier.smc", snes_copier)
        self.assertEqual(ra.hash_rom_for_ra(p_clean, "libretro-snes"), hashlib.md5(snes_clean).hexdigest())
        self.assertEqual(ra.hash_rom_for_ra(p_copier, "libretro-snes"), hashlib.md5(snes_clean).hexdigest())

        # 3. N64 .z64 / .v64 / .n64 all normalize to identical big-endian .z64 MD5
        z64_data = _make_n64_z64("MARIO KART 64", extra_len=256)
        p_z64 = self._write("mk64.z64", z64_data)
        p_v64 = self._write("mk64.v64", _to_v64(z64_data))
        p_n64 = self._write("mk64.n64", _to_n64(z64_data))
        expected_n64 = hashlib.md5(z64_data).hexdigest()
        self.assertEqual(ra.hash_rom_for_ra(p_z64, "libretro-n64"), expected_n64)
        self.assertEqual(ra.hash_rom_for_ra(p_v64, "libretro-n64"), expected_n64)
        self.assertEqual(ra.hash_rom_for_ra(p_n64, "libretro-n64"), expected_n64)

        # 4. Full-file MD5 for GB / GBC / GBA / Genesis
        gba_data = b"GBA_DATA_1234567" * 32
        p_gba = self._write("game.gba", gba_data)
        expected_gba = hashlib.md5(gba_data).hexdigest()
        for ad in ("libretro-gb", "libretro-gbc", "libretro-gba", "libretro-genesis"):
            self.assertEqual(ra.hash_rom_for_ra(p_gba, ad), expected_gba)

        # 5. Arcade hashes lowercase ROM filename stem (`rc_hash_arcade`)
        p_galaga = self._write("Galaga.zip", b"ARBITRARY_ROMSET_CONTENTS_12345")
        self.assertEqual(
            ra.hash_rom_for_ra(p_galaga, "libretro-arcade"),
            hashlib.md5(b"galaga").hexdigest(),
        )
        p_mslug = self._write("MSlugX.zip", b"DIFFERENT_BYTES")
        self.assertEqual(
            ra.hash_rom_for_ra(p_mslug, "libretro-arcade"),
            hashlib.md5(b"mslugx").hexdigest(),
        )

        # 6. PS1 ISO9660 SYSTEM.CNF -> BOOT = cdrom:\SLUS_001.23;1 -> hash(exe_name + exe_bytes)
        exe_header = bytearray(2048)
        exe_header[0:8] = b"PS-X EXE"
        exe_text = b"\xDE\xAD\xBE\xEF" * 256  # 1024 bytes text section
        struct.pack_into("<I", exe_header, 0x1C, len(exe_text))
        psx_exe = bytes(exe_header) + exe_text
        psx_iso = _build_iso9660({
            "SYSTEM.CNF": b"BOOT = cdrom:\\SLUS_001.23;1\r\nTCB = 4\r\nEVENT = 10\r\n",
            "SLUS_001.23": psx_exe + (b"\x00" * 512),  # trailing padding beyond t_size+2048 ignored
        })
        expected_ps1 = hashlib.md5(b"SLUS_001.23" + psx_exe).hexdigest()

        p_ps1_iso = self._write("crash.iso", psx_iso)
        self.assertEqual(ra.hash_rom_for_ra(p_ps1_iso, "libretro-ps1"), expected_ps1)

        # Same PS1 disc as raw 2352-byte Mode 2 .bin + .cue sheet produces identical hash!
        p_ps1_bin = self._write("crash_track1.bin", _iso_to_raw2352_mode2(psx_iso))
        p_ps1_cue = self._write("crash.cue", b'FILE "crash_track1.bin" BINARY\n  TRACK 01 MODE2/2352\n')
        self.assertEqual(ra.hash_rom_for_ra(p_ps1_bin, "libretro-ps1"), expected_ps1)
        self.assertEqual(ra.hash_rom_for_ra(p_ps1_cue, "libretro-ps1"), expected_ps1)

        # 7. Dreamcast IP.BIN (SEGA SEGAKATANA, boot filename at 0x60) + boot binary
        ip_bin = bytearray(256)
        ip_bin[0:16] = b"SEGA SEGAKATANA "
        ip_bin[0x60:0x70] = b"1ST_READ.BIN    "
        dc_boot = b"DREAMCAST_BOOT_ELF_PAYLOAD" * 64
        dc_iso = _build_iso9660({"1ST_READ.BIN": dc_boot}, sector0_prefix=bytes(ip_bin))
        expected_dc = hashlib.md5(bytes(ip_bin) + dc_boot).hexdigest()
        p_dc_iso = self._write("crazy_taxi.iso", dc_iso)
        self.assertEqual(ra.hash_rom_for_ra(p_dc_iso, "libretro-dreamcast"), expected_dc)

        # 8. Compressed .chd cleanly falls back to bounded streaming MD5
        disc_data = b"MComprHD" + (b"\x42" * 2048)
        p_chd = self._write("disc.chd", disc_data)
        self.assertEqual(ra.hash_rom_for_ra(p_chd, "libretro-ps1"), hashlib.md5(disc_data).hexdigest())
        self.assertEqual(ra.hash_rom_for_ra(p_chd, "libretro-dreamcast"), hashlib.md5(disc_data).hexdigest())

        # Unknown adapter returns None
        self.assertIsNone(ra.hash_rom_for_ra(p_gba, "tic80"))

    def test_evaluate_mem_condition_rcheevos_clauses(self):
        mem = bytearray(64)
        mem[0x10] = 5
        mem[0x11] = 10
        mem[0x12] = 0b10100101  # Bit0=1, Bit1=0, Bit2=1, Bit7=1, Lower4=5, Upper4=10
        mem[0x18] = 0x56
        mem[0x19] = 0x34
        mem[0x1A] = 0x12  # 24-bit LE = 0x123456
        struct.pack_into("<H", mem, 0x20, 512)
        struct.pack_into("<I", mem, 0x30, 0x11223344)
        buf = bytes(mem)

        # 8/16/24/32-bit sizes, literals & comparisons
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=5"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010==0x05"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010!=4"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=6"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0x 0020>=500"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0x0020<=512"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xW0018=0x123456"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xX0030=0x11223344"))

        # Bit0..Bit7 (M..T) and Lower4 (L) / Upper4 (U)
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xM0012=1"))   # Bit0
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xN0012=0"))   # Bit1
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xO0012=1"))   # Bit2
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xT0012=1"))   # Bit7
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xL0012=5"))   # Lower4
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xU0012=10"))  # Upper4
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xM0012=0"))

        # Delta (`d`) reads prev_mem_bytes
        prev = bytearray(buf)
        prev[0x10] = 4
        self.assertFalse(ra.evaluate_mem_condition(buf, "d0xH0010=4_0xH0010=5"))  # no prev frame
        self.assertTrue(ra.evaluate_mem_condition(buf, "d0xH0010=4_0xH0010=5", prev_mem_bytes=bytes(prev)))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010>d0xH0010", prev_mem_bytes=bytes(prev)))
        self.assertFalse(ra.evaluate_mem_condition(buf, "d0xH0010=5_0xH0010=5", prev_mem_bytes=bytes(prev)))

        # AddSource (`A:`) and SubSource (`B:`)
        self.assertTrue(ra.evaluate_mem_condition(buf, "A:0xH0010_0xH0011=15"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "A:0xH0010=0_0xH0011=15"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "A:0xH0010*2_0xH0011=20"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "B:0xH0010_0xH0011=5"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "A:0xH0010_0xH0011=99"))

        # Hit counts (.3. and (3)) + ResetIf (`R:`)
        hit_state = {}
        expr = "0xH0010=5.3._R:0xH0015=1"
        self.assertFalse(ra.evaluate_mem_condition(buf, expr, hit_state=hit_state))  # hit 1
        self.assertFalse(ra.evaluate_mem_condition(buf, expr, hit_state=hit_state))  # hit 2
        # Trigger ResetIf -> resets accumulated hits to 0
        reset_buf = bytearray(buf)
        reset_buf[0x15] = 1
        self.assertFalse(ra.evaluate_mem_condition(bytes(reset_buf), expr, hit_state=hit_state))
        self.assertEqual(hit_state, {})
        # Must accumulate 3 fresh hits now
        self.assertFalse(ra.evaluate_mem_condition(buf, expr, hit_state=hit_state))  # hit 1
        self.assertFalse(ra.evaluate_mem_condition(buf, expr, hit_state=hit_state))  # hit 2
        self.assertTrue(ra.evaluate_mem_condition(buf, expr, hit_state=hit_state))   # hit 3 -> triggers!

        # Parenthesized hit count syntax `(2)`
        hs2 = {}
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=5(2)", hit_state=hs2))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=5(2)", hit_state=hs2))

        # Alt groups (`S`)
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=5S0xH0011=99S0xH0011=10"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=5S0xH0011=99S0xH0011=98"))

        # Out-of-bounds and malformed expressions return False safely
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0100=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0x 003F=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xX003E=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, ""))
        self.assertFalse(ra.evaluate_mem_condition(buf, "not_a_valid_trigger"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=5_"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "A:0xH0010"))

    def test_client_login_identify_patch_award_offline_queue_and_ram_eval(self):
        # Add a multi-frame Delta + HitCount achievement to the fake server
        self.server.games[4200]["Achievements"].append({
            "ID": 104,
            "Title": "Combo Streak",
            "Description": "Transition coins 5->6 and hold bit0 for 2 frames",
            "Points": 15,
            "MemAddr": "d0xH0010=5_0xH0010=6_0xM0014=1.2.",
            "BadgeName": "11004",
            "Flags": 3,
        })

        store = ra.RetroAchievementsAccountStore(self.accounts)
        client = ra.RetroAchievementsClient(
            base_url=self.server.base_url,
            cache_dir=self.cache,
            account_store=store,
        )

        # 1. Login via password (`r=login2`) persists 0600 credentials
        st = client.login("default", self.server.valid_user, self.server.valid_password)
        self.assertTrue(st["linked"])
        self.assertEqual(st["username"], self.server.valid_user)
        self.assertNotIn("token", st)
        cred_path = os.path.join(self.accounts, "default", "retroachievements.json")
        self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)

        with self.assertRaises(ra.RetroAchievementsError) as ctx:
            client.login("player2", self.server.valid_user, "wrong_pw")
        self.assertEqual(ctx.exception.code, "auth_failed")

        st_tok = client.login("player2", self.server.valid_user, token=self.server.valid_token)
        self.assertTrue(st_tok["linked"])
        client.sign_out("player2")
        self.assertFalse(client.status("player2")["linked"])

        # 2. Identify game by ROM hash (and verify cache works offline)
        rom_hash = hashlib.md5(b"super-test-world-rom").hexdigest()
        self.server.hash_to_game[rom_hash] = 4200
        self.assertEqual(client.identify_game(rom_hash), 4200)
        self.server.offline = True
        self.assertEqual(client.identify_game(rom_hash), 4200)
        self.server.offline = False

        # 3. Fetch game data (filters out unofficial Flags=5 achievement)
        gdata = client.fetch_game_data("default", 4200)
        self.assertEqual(gdata["ra_game_id"], 4200)
        self.assertEqual(gdata["total_count"], 3)
        self.assertEqual(gdata["total_points"], 50)
        self.assertEqual(gdata["unlocked_count"], 0)
        self.assertEqual(gdata["achievements"][0]["badge_url"], f"{ra.BADGE_BASE_URL}/11001.png")

        self.server.offline = True
        cached_gdata = client.fetch_game_data("default", 4200, force=True)
        self.assertTrue(cached_gdata["offline"])
        self.assertEqual(cached_gdata["total_count"], 3)
        self.server.offline = False

        # 4. Evaluate RAM snapshot -> unlocks achievement #101 online & records prev_mem
        ram = bytearray(64)
        ram[0x10] = 5
        ram[0x14] = 1  # Bit0 set (hit 1 for #104, but delta 5->6 not yet met)
        events1 = client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram))
        self.assertEqual([e["achievement"]["id"] for e in events1], [101])
        self.assertFalse(events1[0]["queued"])

        # Second frame: coins transitions 5->6 while Bit0 is set (hit 2 for #104 -> unlocks!)
        ram[0x10] = 6
        events_delta = client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram))
        self.assertEqual([e["achievement"]["id"] for e in events_delta], [104])

        # Re-evaluating does not duplicate unlocks
        self.assertEqual(client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram)), [])

        # 5. Simulate offline -> #102 unlocks locally and queues for replay
        self.server.offline = True
        ram[0x11] = 3
        struct.pack_into("<H", ram, 0x20, 750)
        events2 = client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram), hardcore=True)
        self.assertEqual(len(events2), 1)
        self.assertEqual(events2[0]["achievement"]["id"], 102)
        self.assertTrue(events2[0]["achievement"]["hardcore"])
        self.assertTrue(events2[0]["queued"])
        self.assertEqual(len(client.pending_unlocks("default")), 1)

        prog2 = client.get_profile_progress("default", "local-gid-1")
        self.assertEqual(prog2["unlocked_count"], 3)
        self.assertEqual(prog2["unlocked_points"], 50)

        # 6. Reconnect -> flush_pending replays queued unlock #102
        self.server.offline = False
        flush_res = client.flush_pending("default")
        self.assertTrue(flush_res["ok"])
        self.assertEqual(flush_res["flushed"], 1)
        self.assertEqual(flush_res["remaining"], 0)
        self.assertEqual(flush_res["flushed_ids"], [102])
        self.assertEqual(client.pending_unlocks("default"), [])
        self.assertIn({"id": 102, "hardcore": True}, self.server.awarded_calls)


# ─── GOG Curated Native Recipes tests ─────────────────────────────────────

class GogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-gog-test-")
        self.accounts = os.path.join(self.tmp, "accounts")
        self.cache = os.path.join(self.tmp, "cache")
        self.server = FakeGogServer()

    def tearDown(self):
        self.server.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, data):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_gog_account_store_0600_and_redact(self):
        os.makedirs(self.accounts, exist_ok=True)
        os.chmod(self.accounts, 0o755)
        store = gog.GogAccountStore(self.accounts)
        store.save("default", {
            "access_token": "gog_tok_secret",
            "refresh_token": "gog_ref_secret",
            "username": "gogplayer",
            "user_id": "777001",
        })
        path = os.path.join(self.accounts, "default", "gog.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)

        pub = store.public_status("default")
        self.assertTrue(pub["linked"])
        self.assertEqual(pub["username"], "gogplayer")
        self.assertNotIn("gog_tok_secret", json.dumps(pub))
        self.assertNotIn("gog_ref_secret", json.dumps(pub))

        with self.assertRaises(ValueError):
            store.save("../saves/default", {"access_token": "x"})

        scrubbed = gog.redact({
            "access_token": "sec_acc",
            "refresh_token": "sec_ref",
            "code": "sec_code",
            "client_secret": "sec_cli",
            "authorization": "Bearer sec_bearer",
            "download_url": "https://cdn.gog.com/file.zip?Signature=sec_sig&Expires=999",
            "note": "https://auth.gog.com/callback?code=sec_url_code",
            "title": "Stardew Valley",
        })
        dumped = json.dumps(scrubbed)
        for secret in ("sec_acc", "sec_ref", "sec_code", "sec_cli", "sec_bearer", "sec_sig", "sec_url_code"):
            self.assertNotIn(secret, dumped)
        self.assertEqual(scrubbed["title"], "Stardew Valley")

    def test_curated_native_recipes_14_live_verified_and_no_fakes(self):
        expected_ids = {
            # ScummVM (7)
            1207658695, 1207659723, 1207666253, 1456922969, 1207667183, 1207658900, 1207666303,
            # DOSBox (4)
            1207658901, 1440166133, 1207658969, 1808582759,
            # PortMaster Bridge (3)
            1453375253, 1456487183, 1207664823,
        }
        self.assertEqual(set(gog.GOG_RECIPES.keys()), expected_ids)
        self.assertEqual(len(gog.GOG_RECIPES), 14)

        kinds = {}
        for rec in gog.GOG_RECIPES.values():
            kinds[rec["recipe_kind"]] = kinds.get(rec["recipe_kind"], 0) + 1
            text = json.dumps(rec).lower()
            self.assertNotIn("wine", text)
            self.assertNotIn("box64", text)
            self.assertNotIn("celeste", text)
            self.assertNotIn("images.gog-statics.com", text)
            self.assertIsNone(rec["cover_url"])
            self.assertIn(rec["runtime"], ("couchmix-libretro", "couchmix-portmaster"))
        self.assertEqual(kinds, {"scummvm": 7, "dosbox": 4, "portmaster_bridge": 3})
        self.assertEqual(gog.GOG_RECIPES[1207664823]["target_port_slug"], "shovel.knight")

    def test_oauth_state_mandatory_redirect_url_paste_and_token_refresh(self):
        store = gog.GogAccountStore(self.accounts)
        client = gog.GogClient(
            auth_base=self.server.base,
            api_base=self.server.base,
            cache_dir=self.cache,
            account_store=store,
        )

        # Unlinked: returns 3 verified freeware classics only
        unlinked_games = client.list_ready_games("default")
        self.assertEqual({g["product_id"] for g in unlinked_games}, {1207658695, 1207659723, 1207658901})
        for g in unlinked_games:
            self.assertTrue(g["free"])
            self.assertFalse(g["owned"])
            self.assertEqual(g["id"], urls.game_id(f"gog://{g['product_id']}"))

        # Raw code without pending session is rejected
        with self.assertRaises(gog.GogError) as ctx_no_sess:
            client.complete_auth("default", self.server.valid_code)
        self.assertEqual(ctx_no_sess.exception.code, "no_pending_auth")

        # Start PKCE OAuth auth
        auth_sess = client.start_auth("default")
        self.assertEqual(auth_sess["state"], "pending")
        self.assertIn("code_challenge=", auth_sess["auth_url"])
        self.assertNotIn("code_verifier", auth_sess)
        self.assertTrue(client.status("default")["auth_pending"])

        # Missing state with raw code is rejected
        with self.assertRaises(gog.GogError) as ctx_missing:
            client.complete_auth("default", self.server.valid_code)
        self.assertEqual(ctx_missing.exception.code, "state_mismatch")

        # Mismatched OAuth state is rejected
        with self.assertRaises(gog.GogError) as ctx_wrong:
            client.complete_auth("default", self.server.valid_code, state="wrong_state")
        self.assertEqual(ctx_wrong.exception.code, "state_mismatch")

        # Complete OAuth exchange with valid code + state (and verify client_secret was sent)
        linked = client.complete_auth("default", self.server.valid_code, state=auth_sess["oauth_state"])
        self.assertTrue(linked["linked"])
        self.assertEqual(linked["username"], "gogplayer")
        self.assertIn("code_verifier", self.server.last_token_form)
        self.assertEqual(self.server.last_token_form.get("client_secret"), [gog.DEFAULT_CLIENT_SECRET])
        self.assertFalse(client.status("default")["auth_pending"])

        # Pasted full GOG redirect URL (`https://embed.gog.com/on_login_success?origin=client&code=...`)
        # works cleanly even without a separate state param!
        pasted_url = f"https://embed.gog.com/on_login_success?origin=client&code={self.server.valid_code}"
        linked_p2 = client.complete_auth("player2", pasted_url)
        self.assertTrue(linked_p2["linked"])
        self.assertEqual(linked_p2["username"], "gogplayer")
        client.sign_out("player2")

        # Linked list_ready_games STRICTLY filters out Windows-only games (999000111, 999000222)
        ready = client.list_ready_games("default")
        ready_ids = {g["product_id"] for g in ready}
        self.assertEqual(ready_ids, {1207658695, 1207658901, 1453375253})
        self.assertNotIn(999000111, ready_ids)
        self.assertNotIn(999000222, ready_ids)

        # Download info prefers Linux archive
        dl = client.get_download_info("default", 1453375253)
        self.assertTrue(dl["linked"])
        self.assertIn("/downloads/1453375253/linux.sh", dl["download_url"])

        # Unsupported product_id refused cleanly
        with self.assertRaises(gog.GogError) as ctx2:
            client.get_download_info("default", 999000111)
        self.assertEqual(ctx2.exception.code, "unsupported_game")

        # Automatic refresh_token_if_needed when expires_at is within 60s
        acct = store.load("default")
        acct["expires_at"] = time.time() + 10
        store.save("default", acct)
        refreshed = client.refresh_token_if_needed("default")
        self.assertEqual(self.server.refresh_calls, 1)
        self.assertEqual(refreshed["access_token"], self.server.refreshed_access_token)
        self.assertEqual(refreshed["refresh_token"], self.server.refreshed_refresh_token)
        cred_path = os.path.join(self.accounts, "default", "gog.json")
        self.assertEqual(stat.S_IMODE(os.stat(cred_path).st_mode), 0o600)

        # Automatic refresh-and-retry-once on HTTP 401
        store.save("default", {
            "access_token": self.server.access_token,
            "refresh_token": self.server.refresh_token,
            "expires_at": time.time() + 3600,
            "username": "gogplayer",
        })
        self.server.require_refreshed_token = True
        ready_after_401 = client.list_ready_games("default", force=True)
        self.assertEqual({g["product_id"] for g in ready_after_401}, {1207658695, 1207658901, 1453375253})
        self.assertEqual(self.server.refresh_calls, 2)
        self.assertEqual(store.load("default")["access_token"], self.server.refreshed_access_token)

        # Sign out cleans credentials
        client.sign_out("default")
        self.assertFalse(client.status("default")["linked"])

    def test_extract_zip_makeself_sh_innoextract_exe_and_security(self):
        # 1. Plain ZIP ScummVM extraction (.scummvm marker + data files)
        sky_zip = self._write("sky.zip", _zip_bytes({
            "sky.dsk": b"SKY_DISK_DATA",
            "sky.cpt": b"SKY_CPT_DATA",
        }))
        sky_dest = os.path.join(self.tmp, "sky_payload")
        sky_res = gog.extract_gog_recipe_payload(sky_zip, gog.GOG_RECIPES[1207658695], sky_dest)
        self.assertTrue(sky_res["ok"])
        self.assertEqual(sky_res["payload"], "payload/beneath-a-steel-sky.scummvm")
        with open(os.path.join(sky_dest, "beneath-a-steel-sky.scummvm"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "sky")
        self.assertTrue(os.path.isfile(os.path.join(sky_dest, "sky.dsk")))

        # 2. Real Linux makeself / MojoSetup `.sh` installer (shell stub + appended ZIP + data/noarch/game/)
        shell_stub = b"#!/bin/sh\n# Makeself / MojoSetup GOG Linux installer stub\n" + (b"# pad\n" * 64)
        mojo_scumm_zip = _zip_bytes({
            "scripts/config.lua": b"-- mojosetup script\n",
            "data/noarch/start.sh": b"#!/bin/sh\nexit 0\n",
            "data/noarch/game/sky.dsk": b"MOJO_SKY_DISK",
            "data/noarch/game/sky.cpt": b"MOJO_SKY_CPT",
        })
        mojo_sh = self._write("beneath_a_steel_sky_en_1_0.sh", shell_stub + mojo_scumm_zip)
        mojo_dest = os.path.join(self.tmp, "mojo_sky_payload")
        mojo_res = gog.extract_gog_recipe_payload(mojo_sh, gog.GOG_RECIPES[1207658695], mojo_dest)
        self.assertTrue(mojo_res["ok"])
        self.assertEqual(mojo_res["payload"], "payload/beneath-a-steel-sky.scummvm")
        self.assertEqual(set(mojo_res["files"]), {"sky.dsk", "sky.cpt"})
        self.assertTrue(os.path.isfile(os.path.join(mojo_dest, "sky.dsk")))
        self.assertFalse(os.path.exists(os.path.join(mojo_dest, "scripts")))
        self.assertFalse(os.path.exists(os.path.join(mojo_dest, "data")))

        # Makeself `.sh` for DOSBox strips `data/noarch/game/` into clean `.dosz`
        mojo_dos_sh = self._write(
            "tyrian_2000_en.sh",
            shell_stub + _zip_bytes({
                "scripts/mojosetup_init.lua": b"-- init\n",
                "data/noarch/game/TYRIAN.EXE": b"MZ_DOS_TYRIAN",
                "data/noarch/game/TYRIAN.DAT": b"TYRIAN_DATA",
            }),
        )
        mojo_dos_dest = os.path.join(self.tmp, "mojo_dos_payload")
        mojo_dos_res = gog.extract_gog_recipe_payload(mojo_dos_sh, gog.GOG_RECIPES[1207658901], mojo_dos_dest)
        self.assertTrue(mojo_dos_res["ok"])
        self.assertEqual(mojo_dos_res["payload"], "payload/tyrian-2000.dosz")
        with zipfile.ZipFile(os.path.join(mojo_dos_dest, "tyrian-2000.dosz"), "r") as z:
            self.assertEqual(set(z.namelist()), {"TYRIAN.EXE", "TYRIAN.DAT"})

        # 3. Windows Inno Setup `.exe` installer: missing innoextract fails cleanly (NEVER copies .exe!)
        inno_exe = self._write(
            "setup_quake_1.06.exe",
            b"MZ\x90\x00" + (b"\x00" * 128) + b"Inno Setup Setup Data (6.0.0)\x00" + (b"\x55" * 128),
        )
        missing_dest = os.path.join(self.tmp, "inno_missing_payload")
        with self.assertRaises(gog.GogError) as ctx_miss:
            gog.extract_gog_recipe_payload(
                inno_exe,
                gog.GOG_RECIPES[1440166133],
                missing_dest,
                innoextract_bin=os.path.join(self.tmp, "does_not_exist"),
            )
        self.assertEqual(ctx_miss.exception.code, "innoextract_missing")
        self.assertEqual(os.listdir(missing_dest), [])

        # Windows Inno Setup `.exe` with mock innoextract cleanly packs DOSBox `.dosz`
        mock_inno = _make_fake_innoextract(self.tmp, {
            "QUAKE.EXE": b"MZ_DOS_QUAKE",
            "ID1/PAK0.PAK": b"PACK_DATA_12345",
        })
        inno_dos_dest = os.path.join(self.tmp, "inno_quake_payload")
        inno_dos_res = gog.extract_gog_recipe_payload(
            inno_exe,
            gog.GOG_RECIPES[1440166133],
            inno_dos_dest,
            innoextract_bin=mock_inno,
        )
        self.assertTrue(inno_dos_res["ok"])
        self.assertEqual(inno_dos_res["payload"], "payload/quake.dosz")
        with zipfile.ZipFile(os.path.join(inno_dos_dest, "quake.dosz"), "r") as z:
            self.assertEqual(set(z.namelist()), {"QUAKE.EXE", "ID1/PAK0.PAK"})
            self.assertEqual(z.read("ID1/PAK0.PAK"), b"PACK_DATA_12345")

        # Raw non-Inno `.exe` is strictly rejected (never copied as game data)
        raw_exe = self._write("plain_win32.exe", b"MZ\x90\x00" + (b"\x00" * 256))
        raw_dest = os.path.join(self.tmp, "raw_exe_payload")
        with self.assertRaises(gog.GogError) as ctx_raw:
            gog.extract_gog_recipe_payload(raw_exe, gog.GOG_RECIPES[1207658695], raw_dest)
        self.assertEqual(ctx_raw.exception.code, "unsupported_installer")
        self.assertEqual(os.listdir(raw_dest), [])

        # 4. Security: rejects symlinks, .. traversal, and zip bombs
        sym_zip = self._write("evil_sym.zip", _zip_bytes({"sky.dsk": b"ok"}, symlinks={"evil": "/etc/passwd"}))
        with self.assertRaises(gog.GogError) as ctx_sym:
            gog.extract_gog_recipe_payload(sym_zip, gog.GOG_RECIPES[1207658695], os.path.join(self.tmp, "d1"))
        self.assertEqual(ctx_sym.exception.code, "unsafe_archive")

        trav_zip = self._write("evil_trav.zip", _zip_bytes({"../escape.txt": b"boom"}))
        with self.assertRaises(gog.GogError) as ctx_trav:
            gog.extract_gog_recipe_payload(trav_zip, gog.GOG_RECIPES[1207658695], os.path.join(self.tmp, "d2"))
        self.assertEqual(ctx_trav.exception.code, "unsafe_archive")

        bomb_zip = self._write("bomb.zip", _zip_bytes({"huge.bin": b"\x00" * 4096}))
        with self.assertRaises(gog.GogError) as ctx_bomb:
            gog.extract_gog_recipe_payload(
                bomb_zip,
                gog.GOG_RECIPES[1207658695],
                os.path.join(self.tmp, "d3"),
                max_bytes=1024,
            )
        self.assertEqual(ctx_bomb.exception.code, "archive_too_large")

        # 5. PortMaster bridge: Stardew Valley & Shovel Knight (with GOG Linux MojoSetup layout)
        sv_sh = self._write(
            "stardew_gog.sh",
            shell_stub + _zip_bytes({
                "scripts/config.lua": b"-- meta\n",
                "data/noarch/game/Stardew Valley.dll": b"SV_DLL",
                "data/noarch/game/Content/XACT/Wave Bank.xwb": b"SV_XWB",
            }),
        )
        sv_dest = os.path.join(self.tmp, "sv_payload")
        sv_res = gog.extract_gog_recipe_payload(sv_sh, gog.GOG_RECIPES[1453375253], sv_dest)
        self.assertTrue(sv_res["ready"])
        self.assertEqual(sv_res["missing_files"], [])
        self.assertEqual(sv_res["target_port_slug"], "stardewvalley")
        self.assertTrue(os.path.isfile(os.path.join(sv_dest, "gamedata", "Stardew Valley.dll")))

        sk_partial_zip = self._write("sk_partial.zip", _zip_bytes({"README.txt": b"missing pak"}))
        sk_dest = os.path.join(self.tmp, "sk_payload")
        sk_partial = gog.extract_gog_recipe_payload(sk_partial_zip, gog.GOG_RECIPES[1207664823], sk_dest)
        self.assertFalse(sk_partial["ready"])
        self.assertEqual(sk_partial["missing_files"], ["gamedata/data/pak/global.pak"])
        self.assertEqual(sk_partial["target_port_slug"], "shovel.knight")

        sk_full_zip = self._write("sk_full.zip", _zip_bytes({"gamedata/data/pak/global.pak": b"SK_PAK"}))
        sk_full = gog.extract_gog_recipe_payload(sk_full_zip, gog.GOG_RECIPES[1207664823], sk_dest)
        self.assertTrue(sk_full["ready"])
        self.assertEqual(sk_full["missing_files"], [])

        # 6. Reject symlink archive_path upfront and symlink destinations (O_NOFOLLOW)
        sym_arch = os.path.join(self.tmp, "link_sky.zip")
        os.symlink(sky_zip, sym_arch)
        for pid in (1207658695, 1207658901, 1453375253):
            with self.assertRaises(gog.GogError) as ctx_slink:
                gog.extract_gog_recipe_payload(sym_arch, gog.GOG_RECIPES[pid], os.path.join(self.tmp, f"sl_{pid}"))
            self.assertEqual(ctx_slink.exception.code, "unsafe_archive")

        sym_dest_dir = os.path.join(self.tmp, "sym_dest_payload")
        os.makedirs(sym_dest_dir)
        outside = self._write("outside_target.txt", b"ORIGINAL")
        os.symlink(outside, os.path.join(sym_dest_dir, "sky.dsk"))
        with self.assertRaises(gog.GogError) as ctx_dest_sym:
            gog.extract_gog_recipe_payload(sky_zip, gog.GOG_RECIPES[1207658695], sym_dest_dir)
        self.assertEqual(ctx_dest_sym.exception.code, "unsafe_archive")
        with open(outside, "rb") as f:
            self.assertEqual(f.read(), b"ORIGINAL")

        # 7. DOSBox streaming .dosz repack handles multi-chunk members and enforces max_bytes without tmp leftovers
        big_member = bytes(range(256)) * 1024  # 256 KiB (4 x 64 KiB EXTRACT_CHUNK)
        big_dos_zip = self._write("big_dos.zip", _zip_bytes({"BIG.DAT": big_member, "RUN.BAT": b"@echo off\n"}))
        big_dos_dest = os.path.join(self.tmp, "big_dos_payload")
        big_dos_res = gog.extract_gog_recipe_payload(big_dos_zip, gog.GOG_RECIPES[1207658901], big_dos_dest)
        self.assertTrue(big_dos_res["ok"])
        with zipfile.ZipFile(os.path.join(big_dos_dest, "tyrian-2000.dosz"), "r") as z:
            self.assertEqual(z.read("BIG.DAT"), big_member)
            self.assertEqual(z.read("RUN.BAT"), b"@echo off\n")

        over_dos_dest = os.path.join(self.tmp, "over_dos_payload")
        with self.assertRaises(gog.GogError) as ctx_over:
            gog.extract_gog_recipe_payload(big_dos_zip, gog.GOG_RECIPES[1207658901], over_dos_dest, max_bytes=1024)
        self.assertEqual(ctx_over.exception.code, "archive_too_large")
        self.assertEqual(os.listdir(over_dos_dest), [])

        # 8. _inspect_zip_safe bounds entry count via central directory pre-check
        many_zip = self._write("many_entries.zip", _zip_bytes({f"f{i}.bin": b"a" for i in range(6)}))
        with self.assertRaises(gog.GogError) as ctx_many:
            gog._inspect_zip_safe(many_zip, max_files=3)
        self.assertEqual(ctx_many.exception.code, "archive_too_large")


# ─── Wave 3 identify.py tests ─────────────────────────────────────────────

class IdentifyWave3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-idw3-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write(self, name, data):
        p = os.path.join(self.tmp, name)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_n64_z64_v64_n64_and_invalid(self):
        z64 = _make_n64_z64("SUPER MARIO 64")
        for ext, payload in ((".z64", z64), (".v64", _to_v64(z64)), (".n64", _to_n64(z64))):
            with self.subTest(ext=ext):
                info = identify.identify_file(self._write(f"mario{ext}", payload))
                self.assertTrue(info["supported"])
                self.assertEqual(info["runtime"], "couchmix-libretro")
                self.assertEqual(info["adapter"], "libretro-n64")
                self.assertEqual(info["label"], "N64")
                self.assertEqual(info["title"], "SUPER MARIO 64")
                self.assertIn("Nintendo%20-%20Nintendo%2064/Named_Boxarts/", info["cover_url"])

        bad = identify.identify_file(self._write("bad.z64", b"NOT_AN_N64_ROM_HEADER" * 4))
        self.assertFalse(bad["supported"])

    def test_chd_pbp_cue_m3u_cdi_gdi_scummvm_dosz(self):
        ps1_chd = identify.identify_file(self._write("Castlevania_SOTN.chd", b"MComprHD" + b"\x00" * 64))
        self.assertTrue(ps1_chd["supported"])
        self.assertEqual(ps1_chd["adapter"], "libretro-ps1")
        self.assertEqual(ps1_chd["label"], "PS1")
        self.assertIn("Sony%20-%20PlayStation/Named_Boxarts/", ps1_chd["cover_url"])

        dc_chd = identify.identify_file(self._write("Crazy_Taxi_Dreamcast.chd", b"MComprHD" + b"\x00" * 64))
        self.assertTrue(dc_chd["supported"])
        self.assertEqual(dc_chd["adapter"], "libretro-dreamcast")
        self.assertEqual(dc_chd["label"], "Dreamcast")
        self.assertIn("Sega%20-%20Dreamcast/Named_Boxarts/", dc_chd["cover_url"])

        bad_chd = identify.identify_file(self._write("fake.chd", b"NOT_A_CHD_FILE"))
        self.assertFalse(bad_chd["supported"])

        pbp = identify.identify_file(self._write("Metal_Gear_Solid.pbp", b"\x00PBP" + b"\x00" * 64))
        self.assertTrue(pbp["supported"])
        self.assertEqual(pbp["adapter"], "libretro-ps1")
        self.assertFalse(identify.identify_file(self._write("fake.pbp", b"BAD_PBP"))["supported"])

        cue = identify.identify_file(self._write("disc1.cue", b'FILE "disc1.bin" BINARY\n'))
        self.assertTrue(cue["supported"])
        self.assertEqual(cue["adapter"], "libretro-ps1")
        m3u = identify.identify_file(self._write("ff7.m3u", b"disc1.chd\ndisc2.chd\n"))
        self.assertTrue(m3u["supported"])
        self.assertEqual(m3u["adapter"], "libretro-ps1")

        cdi = identify.identify_file(self._write("jet_set.cdi", b"\x00" * 64))
        self.assertTrue(cdi["supported"])
        self.assertEqual(cdi["adapter"], "libretro-dreamcast")
        gdi = identify.identify_file(self._write("shenmue.gdi", b"3\n1 0 4 2352 track01.bin 0\n"))
        self.assertTrue(gdi["supported"])
        self.assertEqual(gdi["adapter"], "libretro-dreamcast")

        scumm = identify.identify_file(self._write("beneath_a_steel_sky.scummvm", b"sky\n"))
        self.assertTrue(scumm["supported"])
        self.assertEqual(scumm["adapter"], "libretro-scummvm")
        self.assertEqual(scumm["label"], "ScummVM")

        dosz = identify.identify_file(self._write("tyrian.dosz", _zip_bytes({"TYRIAN.EXE": b"MZ"})))
        self.assertTrue(dosz["supported"])
        self.assertEqual(dosz["adapter"], "libretro-dosbox")
        self.assertEqual(dosz["label"], "DOS")

        bad_dosz = identify.identify_file(self._write("fake.dosz", b"NOT_A_ZIP"))
        self.assertFalse(bad_dosz["supported"])

        iso = identify.identify_file(self._write("Crash_Bandicoot.iso", b"\x00" * 64))
        self.assertTrue(iso["supported"])
        self.assertEqual(iso["runtime"], "couchmix-libretro")
        self.assertEqual(iso["adapter"], "libretro-ps1")
        self.assertEqual(iso["label"], "PS1")
        self.assertIn("Sony%20-%20PlayStation/Named_Boxarts/", iso["cover_url"])

        conf = identify.identify_file(self._write("doom_dosbox.conf", b"[autoexec]\nDOOM.EXE\n"))
        self.assertTrue(conf["supported"])
        self.assertEqual(conf["runtime"], "couchmix-libretro")
        self.assertEqual(conf["adapter"], "libretro-dosbox")
        self.assertEqual(conf["label"], "DOS")

    def test_zipped_wave3_formats_in_generic_zip(self):
        cases = [
            (
                "monkey_scumm.zip",
                {"monkey/monkey.scummvm": b"monkey\n", "monkey/MONKEY.000": b"SCUMM"},
                "libretro-scummvm",
                "ScummVM",
            ),
            (
                "tyrian_wrapped.zip",
                {"tyrian.dosz": _zip_bytes({"TYRIAN.EXE": b"MZ"})},
                "libretro-dosbox",
                "DOS",
            ),
            (
                "doom_dos.zip",
                {"DOOM.EXE": b"MZ_DOS", "dosbox.conf": b"[autoexec]\nDOOM.EXE\n"},
                "libretro-dosbox",
                "DOS",
            ),
            (
                "wipeout_ps1.zip",
                {"wipeout.chd": b"MComprHD" + b"\x00" * 64},
                "libretro-ps1",
                "PS1",
            ),
            (
                "crazy_taxi_dreamcast.zip",
                {"disc.chd": b"MComprHD" + b"\x00" * 64},
                "libretro-dreamcast",
                "Dreamcast",
            ),
            (
                "mgs_pbp.zip",
                {"mgs.pbp": b"\x00PBP" + b"\x00" * 64},
                "libretro-ps1",
                "PS1",
            ),
            (
                "ff7_cue.zip",
                {"disc1.cue": b'FILE "disc1.bin" BINARY\n', "disc1.bin": b"\x00" * 32},
                "libretro-ps1",
                "PS1",
            ),
            (
                "ff7_m3u.zip",
                {"ff7.m3u": b"disc1.chd\n", "disc1.bin": b"\x00" * 32},
                "libretro-ps1",
                "PS1",
            ),
            (
                "crash_iso.zip",
                {"crash.iso": b"\x00" * 64},
                "libretro-ps1",
                "PS1",
            ),
            (
                "jet_set_cdi.zip",
                {"jet_set.cdi": b"\x00" * 64},
                "libretro-dreamcast",
                "Dreamcast",
            ),
            (
                "shenmue_gdi.zip",
                {"shenmue.gdi": b"3\n1 0 4 2352 track01.bin 0\n", "track01.bin": b"\x00" * 32},
                "libretro-dreamcast",
                "Dreamcast",
            ),
        ]
        for fname, entries, expected_adapter, expected_label in cases:
            with self.subTest(fname=fname):
                info = identify.identify_file(self._write(fname, _zip_bytes(entries)))
                self.assertTrue(info["supported"], info)
                self.assertTrue(info["wrapped_zip"], info)
                self.assertEqual(info["runtime"], "couchmix-libretro")
                self.assertEqual(info["adapter"], expected_adapter)
                self.assertEqual(info["label"], expected_label)

        bad_zip_dosz = identify.identify_file(self._write("bad_dosz.zip", _zip_bytes({"bad.dosz": b"NOT_A_ZIP"})))
        self.assertFalse(bad_zip_dosz["supported"])

    def test_existing_formats_and_rejections_untouched(self):
        nes = identify.identify_file(self._write("micro.nes", b"NES\x1a" + b"\x00" * 64))
        self.assertTrue(nes["supported"])
        self.assertEqual(nes["adapter"], "libretro-nes")

        readme = identify.identify_file(self._write("README.md", b"# Notes\n"))
        self.assertFalse(readme["supported"])

        exe = identify.identify_file(self._write("setup.exe", b"MZ\x90\x00" + b"\x00" * 32))
        self.assertFalse(exe["supported"])


if __name__ == "__main__":
    unittest.main()
