"""Unit and loopback HTTP tests for RetroAchievements, GOG Curated Recipes, and Wave 3 Identification.

Covers Milestone 024 (`docs/MILESTONE_024.md`):
  - `console/library/retroachievements.py`: 0600 credential storage & traversal rejection,
    deep secret redaction, ROM hashing (NES header strip, SNES copier strip, N64 .z64/.v64/.n64
    byte-swap normalization, GB/GBC/GBA/Genesis/Arcade, bounded PS1/Dreamcast), safe
    `evaluate_mem_condition` (8/16/32-bit, AND chains, bounds safety), mock RA Connect API
    login/identify/patch/unlocks/award, offline queue + reconnect flush, and live RAM snapshot
    evaluation.
  - `console/library/gog.py`: 0600 credential storage & redaction, curated native-only ARM64
    `GOG_RECIPES` (no Wine/Box64), OAuth PKCE & code exchange, strict `list_ready_games`
    filtering (never surfaces Windows-only GOG games), `get_download_info`, and safe
    `extract_gog_recipe_payload` for ScummVM (`.scummvm` + symlink/traversal/zip-bomb rejection),
    DOSBox (`.dosz`), and PortMaster BYOD bridge (*Stardew Valley* / *Celeste*).
  - `console/library/identify.py`: Wave 3 formats (`.z64`/`.v64`/`.n64`, `.chd` PS1 & Dreamcast,
    `.pbp`, `.cue`, `.m3u`, `.cdi`, `.gdi`, `.scummvm`, `.dosz`) and `lookup_cover_url`, plus
    regression sanity checks for existing formats.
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
    """Mock GOG auth + embed API server on 127.0.0.1."""

    def __init__(self):
        self.valid_code = "gog_auth_code_ok"
        self.access_token = "gog_access_secret_111"
        self.refresh_token = "gog_refresh_secret_222"
        self.owned_ids = [
            1207658695,  # Beneath a Steel Sky (ScummVM, supported)
            1435827232,  # DOOM Classic (DOSBox, supported)
            1453375253,  # Stardew Valley (PortMaster Bridge, supported)
            999000111,   # Unsupported Windows-only AAA game
            999000222,   # Another unsupported Windows-only game
        ]
        self.last_token_form = None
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
                return self.headers.get("Authorization") == f"Bearer {parent.access_token}"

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
                    if form.get("code") == [parent.valid_code]:
                        return self._send_json(200, {
                            "access_token": parent.access_token,
                            "refresh_token": parent.refresh_token,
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
                                            "manualUrl": f"/downloads/{pid}/win.zip?token=signed_win",
                                            "name": f"game_{pid}_win.zip",
                                            "size": "120 MB",
                                        }
                                    ],
                                    "linux": [
                                        {
                                            "manualUrl": f"/downloads/{pid}/linux.zip?token=signed_lin",
                                            "name": f"game_{pid}_linux.zip",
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
        # Pre-existing accounts_root with looser mode (0o755) is tightened to 0o700 on save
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

        # Public status never leaks token
        pub = store.public_status("default")
        self.assertTrue(pub["linked"])
        self.assertEqual(pub["username"], "alice")
        self.assertNotIn("ra_secret_tok", json.dumps(pub))
        self.assertNotIn("token", pub)

        # Profile isolation
        self.assertFalse(store.public_status("player2")["linked"])

        # Bad / traversal profile IDs rejected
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

    def test_hash_rom_for_ra_all_adapters(self):
        # 1. NES strips 16-byte iNES header
        nes_body = b"\xAA\xBB\xCC\xDD" * 64
        nes_with_hdr = self._write("game.nes", b"NES\x1a" + (b"\x01" * 12) + nes_body)
        self.assertEqual(ra.hash_rom_for_ra(nes_with_hdr, "libretro-nes"), hashlib.md5(nes_body).hexdigest())

        # NES without iNES header hashes full file
        nes_raw = self._write("raw.nes", nes_body)
        self.assertEqual(ra.hash_rom_for_ra(nes_raw, "libretro-nes"), hashlib.md5(nes_body).hexdigest())

        # 2. SNES strips 512-byte copier header when size % 1024 == 512
        snes_clean = b"\x55" * 4096
        snes_copier = (b"\x00" * 512) + snes_clean
        p_clean = self._write("clean.sfc", snes_clean)
        p_copier = self._write("copier.smc", snes_copier)
        self.assertEqual(ra.hash_rom_for_ra(p_clean, "libretro-snes"), hashlib.md5(snes_clean).hexdigest())
        self.assertEqual(ra.hash_rom_for_ra(p_copier, "libretro-snes"), hashlib.md5(snes_clean).hexdigest())

        # 3. N64 .z64 / .v64 / .n64 all normalize to identical big-endian .z64 MD5!
        z64_data = _make_n64_z64("MARIO KART 64", extra_len=256)
        p_z64 = self._write("mk64.z64", z64_data)
        p_v64 = self._write("mk64.v64", _to_v64(z64_data))
        p_n64 = self._write("mk64.n64", _to_n64(z64_data))
        expected_n64 = hashlib.md5(z64_data).hexdigest()
        self.assertEqual(ra.hash_rom_for_ra(p_z64, "libretro-n64"), expected_n64)
        self.assertEqual(ra.hash_rom_for_ra(p_v64, "libretro-n64"), expected_n64)
        self.assertEqual(ra.hash_rom_for_ra(p_n64, "libretro-n64"), expected_n64)

        # 4. Full-file MD5 for GBA / GB / GBC / Genesis / Arcade
        gba_data = b"GBA_DATA_1234567" * 32
        p_gba = self._write("game.gba", gba_data)
        expected_gba = hashlib.md5(gba_data).hexdigest()
        for ad in ("libretro-gb", "libretro-gbc", "libretro-gba", "libretro-genesis", "libretro-arcade"):
            self.assertEqual(ra.hash_rom_for_ra(p_gba, ad), expected_gba)

        # 5. PS1 & Dreamcast bounded MD5
        disc_data = b"MComprHD" + (b"\x42" * 2048)
        p_chd = self._write("disc.chd", disc_data)
        self.assertEqual(ra.hash_rom_for_ra(p_chd, "libretro-ps1"), hashlib.md5(disc_data).hexdigest())
        self.assertEqual(ra.hash_rom_for_ra(p_chd, "libretro-dreamcast"), hashlib.md5(disc_data).hexdigest())

        # Unknown adapter returns None
        self.assertIsNone(ra.hash_rom_for_ra(p_gba, "tic80"))

    def test_evaluate_mem_condition(self):
        mem = bytearray(64)
        mem[0x10] = 5
        mem[0x11] = 5
        struct.pack_into("<H", mem, 0x20, 512)
        struct.pack_into("<I", mem, 0x30, 0x11223344)
        buf = bytes(mem)

        # 8-bit, 16-bit LE, 32-bit LE, hex & decimal literals, ops
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=5"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010==0x05"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010!=4"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=6"))

        self.assertTrue(ra.evaluate_mem_condition(buf, "0x 0020>=500"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0x 0020==512"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0x 0020<600"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0x0020<=512"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0x 0020>512"))

        self.assertTrue(ra.evaluate_mem_condition(buf, "0xX0030=0x11223344"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xX0030>0x10000000"))

        # AND chains & memory-to-memory comparison
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=5_0x 0020>=500_0xX0030==0x11223344"))
        self.assertTrue(ra.evaluate_mem_condition(buf, "0xH0010=0xH0011"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=5_0x 0020>=999"))

        # Out-of-bounds and malformed expressions return False safely
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0100=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0x 003F=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xX003E=0"))
        self.assertFalse(ra.evaluate_mem_condition(buf, ""))
        self.assertFalse(ra.evaluate_mem_condition(buf, "not_a_valid_trigger"))
        self.assertFalse(ra.evaluate_mem_condition(buf, "0xH0010=5_"))

    def test_client_login_identify_patch_award_offline_queue_and_ram_eval(self):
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

        # Bad password fails cleanly
        with self.assertRaises(ra.RetroAchievementsError) as ctx:
            client.login("player2", self.server.valid_user, "wrong_pw")
        self.assertEqual(ctx.exception.code, "auth_failed")

        # Direct token login (`r=ping`) works too
        st_tok = client.login("player2", self.server.valid_user, token=self.server.valid_token)
        self.assertTrue(st_tok["linked"])
        client.sign_out("player2")
        self.assertFalse(client.status("player2")["linked"])

        # 2. Identify game by ROM hash (and verify cache works offline)
        rom_hash = hashlib.md5(b"super-test-world-rom").hexdigest()
        self.server.hash_to_game[rom_hash] = 4200
        self.assertEqual(client.identify_game(rom_hash), 4200)
        self.server.offline = True
        self.assertEqual(client.identify_game(rom_hash), 4200)  # cached
        self.server.offline = False

        # 3. Fetch game data (filters out unofficial Flags=5 achievement)
        gdata = client.fetch_game_data("default", 4200)
        self.assertEqual(gdata["ra_game_id"], 4200)
        self.assertEqual(gdata["total_count"], 2)
        self.assertEqual(gdata["total_points"], 35)
        self.assertEqual(gdata["unlocked_count"], 0)
        self.assertEqual(gdata["achievements"][0]["badge_url"], f"{ra.BADGE_BASE_URL}/11001.png")

        # Offline fallback serves cached game data
        self.server.offline = True
        cached_gdata = client.fetch_game_data("default", 4200, force=True)
        self.assertTrue(cached_gdata["offline"])
        self.assertEqual(cached_gdata["total_count"], 2)
        self.server.offline = False

        # 4. Evaluate RAM snapshot -> unlocks achievement #101 online
        ram = bytearray(64)
        ram[0x10] = 5
        events1 = client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram))
        self.assertEqual(len(events1), 1)
        self.assertEqual(events1[0]["event"], "achievement_unlocked")
        self.assertEqual(events1[0]["achievement"]["id"], 101)
        self.assertEqual(events1[0]["achievement"]["points"], 10)
        self.assertFalse(events1[0]["queued"])

        # Re-evaluating same RAM does not duplicate unlock
        self.assertEqual(client.evaluate_ram_snapshot("default", "local-gid-1", 4200, bytes(ram)), [])

        # Progress reflects #101 unlocked
        prog1 = client.get_profile_progress("default", "local-gid-1")
        self.assertEqual(prog1["ra_game_id"], 4200)
        self.assertEqual(prog1["unlocked_count"], 1)
        self.assertEqual(prog1["total_count"], 2)
        self.assertEqual(prog1["unlocked_points"], 10)
        self.assertEqual(prog1["total_points"], 35)

        # 5. Simulate offline -> #102 unlocks locally and queues for replay!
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
        self.assertEqual(prog2["unlocked_count"], 2)
        self.assertEqual(prog2["unlocked_points"], 35)

        # 6. Reconnect -> flush_pending replays queued unlock #102!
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
        # Pre-existing accounts_root with looser mode (0o755) is tightened to 0o700 on save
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

    def test_curated_native_recipes_count_and_no_wine_box64(self):
        self.assertEqual(len(gog.GOG_RECIPES), 16)
        kinds = {}
        for rec in gog.GOG_RECIPES.values():
            kinds[rec["recipe_kind"]] = kinds.get(rec["recipe_kind"], 0) + 1
            text = json.dumps(rec).lower()
            self.assertNotIn("wine", text)
            self.assertNotIn("box64", text)
            self.assertIn(rec["runtime"], ("couchmix-libretro", "couchmix-portmaster"))
        self.assertEqual(kinds, {"scummvm": 7, "dosbox": 5, "portmaster_bridge": 4})

    def test_oauth_pkce_strict_filtering_and_download_info(self):
        store = gog.GogAccountStore(self.accounts)
        client = gog.GogClient(
            auth_base=self.server.base,
            api_base=self.server.base,
            cache_dir=self.cache,
            account_store=store,
        )

        # Unlinked: returns curated freeware classics only
        unlinked_games = client.list_ready_games("default")
        self.assertEqual({g["product_id"] for g in unlinked_games}, {1207658695, 1207658719, 1207658924})
        for g in unlinked_games:
            self.assertTrue(g["free"])
            self.assertFalse(g["owned"])
            self.assertEqual(g["id"], urls.game_id(f"gog://{g['product_id']}"))

        # Start PKCE OAuth auth
        auth_sess = client.start_auth("default")
        self.assertEqual(auth_sess["state"], "pending")
        self.assertIn("code_challenge=", auth_sess["auth_url"])
        self.assertNotIn("code_verifier", auth_sess)
        self.assertTrue(client.status("default")["auth_pending"])

        # Mismatched OAuth state rejected
        with self.assertRaises(gog.GogError) as ctx:
            client.complete_auth("default", self.server.valid_code, state="wrong_state")
        self.assertEqual(ctx.exception.code, "state_mismatch")

        # Complete OAuth exchange with valid code + state
        linked = client.complete_auth("default", self.server.valid_code, state=auth_sess["oauth_state"])
        self.assertTrue(linked["linked"])
        self.assertEqual(linked["username"], "gogplayer")
        self.assertIn("code_verifier", self.server.last_token_form)
        self.assertFalse(client.status("default")["auth_pending"])

        # Linked list_ready_games STRICTLY filters out Windows-only games (999000111, 999000222)!
        ready = client.list_ready_games("default")
        ready_ids = {g["product_id"] for g in ready}
        self.assertEqual(ready_ids, {1207658695, 1435827232, 1453375253})
        self.assertNotIn(999000111, ready_ids)
        self.assertNotIn(999000222, ready_ids)
        by_pid = {g["product_id"]: g for g in ready}
        self.assertEqual(by_pid[1453375253]["recipe_kind"], "portmaster_bridge")
        self.assertEqual(by_pid[1453375253]["target_port_slug"], "stardewvalley")
        self.assertEqual(by_pid[1453375253]["id"], urls.game_id("gog://1453375253"))
        self.assertTrue(by_pid[1453375253]["owned"])

        # Download info prefers Linux archive for PortMaster bridge
        dl = client.get_download_info("default", 1453375253)
        self.assertTrue(dl["linked"])
        self.assertIn("/downloads/1453375253/linux.zip", dl["download_url"])

        # Unsupported product_id refused cleanly
        with self.assertRaises(gog.GogError) as ctx2:
            client.get_download_info("default", 999000111)
        self.assertEqual(ctx2.exception.code, "unsupported_game")

        # Sign out cleans credentials
        client.sign_out("default")
        self.assertFalse(client.status("default")["linked"])

    def test_extract_scummvm_dosbox_portmaster_bridge_and_security(self):
        # 1. ScummVM extraction (.scummvm marker + data files)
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

        # ScummVM rejects symlinks, .. traversal, and zip bombs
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

        # 2. DOSBox-Pure extraction (.dosz staging)
        tyrian_zip = self._write("tyrian.zip", _zip_bytes({"TYRIAN.EXE": b"MZ_DOS", "TYRIAN.DAT": b"DATA"}))
        dos_dest = os.path.join(self.tmp, "dos_payload")
        dos_res = gog.extract_gog_recipe_payload(tyrian_zip, gog.GOG_RECIPES[1207658924], dos_dest)
        self.assertTrue(dos_res["ok"])
        self.assertEqual(dos_res["payload"], "payload/tyrian-2000.dosz")
        dosz_file = os.path.join(dos_dest, "tyrian-2000.dosz")
        self.assertTrue(os.path.isfile(dosz_file))
        with zipfile.ZipFile(dosz_file, "r") as z:
            self.assertEqual(set(z.namelist()), {"TYRIAN.EXE", "TYRIAN.DAT"})

        # 3. PortMaster bridge: Stardew Valley (GOG Linux data/noarch/game/ layout)
        sv_zip = self._write("stardew_gog.zip", _zip_bytes({
            "data/noarch/game/Stardew Valley.dll": b"SV_DLL",
            "data/noarch/game/Content/XACT/Wave Bank.xwb": b"SV_XWB",
        }))
        sv_dest = os.path.join(self.tmp, "sv_payload")
        sv_res = gog.extract_gog_recipe_payload(sv_zip, gog.GOG_RECIPES[1453375253], sv_dest)
        self.assertTrue(sv_res["ready"])
        self.assertEqual(sv_res["missing_files"], [])
        self.assertEqual(sv_res["target_port_slug"], "stardewvalley")
        self.assertTrue(os.path.isfile(os.path.join(sv_dest, "gamedata", "Stardew Valley.dll")))

        # 4. PortMaster bridge: Celeste (partial vs complete assets)
        cel_partial_zip = self._write("celeste_partial.zip", _zip_bytes({"Celeste.exe": b"CEL_EXE"}))
        cel_dest = os.path.join(self.tmp, "celeste_payload")
        cel_partial = gog.extract_gog_recipe_payload(cel_partial_zip, gog.GOG_RECIPES[1349000904], cel_dest)
        self.assertFalse(cel_partial["ready"])
        self.assertEqual(cel_partial["missing_files"], ["gamedata/Content/Graphics/Atlases/Gameplay.meta"])

        cel_full_zip = self._write("celeste_full.zip", _zip_bytes({
            "gamedata/Celeste.exe": b"CEL_EXE",
            "gamedata/Content/Graphics/Atlases/Gameplay.meta": b"CEL_META",
        }))
        cel_full = gog.extract_gog_recipe_payload(cel_full_zip, gog.GOG_RECIPES[1349000904], cel_dest)
        self.assertTrue(cel_full["ready"])
        self.assertEqual(cel_full["missing_files"], [])

        # 5. Reject symlink archive_path upfront and symlink destinations (O_NOFOLLOW)
        sym_arch = os.path.join(self.tmp, "link_sky.zip")
        os.symlink(sky_zip, sym_arch)
        for pid in (1207658695, 1207658924, 1453375253):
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

        # 6. DOSBox streaming .dosz repack handles multi-chunk members and enforces max_bytes without tmp leftovers
        big_member = bytes(range(256)) * 1024  # 256 KiB (4 x 64 KiB EXTRACT_CHUNK)
        big_dos_zip = self._write("big_dos.zip", _zip_bytes({"BIG.DAT": big_member, "RUN.BAT": b"@echo off\n"}))
        big_dos_dest = os.path.join(self.tmp, "big_dos_payload")
        big_dos_res = gog.extract_gog_recipe_payload(big_dos_zip, gog.GOG_RECIPES[1207658924], big_dos_dest)
        self.assertTrue(big_dos_res["ok"])
        with zipfile.ZipFile(os.path.join(big_dos_dest, "tyrian-2000.dosz"), "r") as z:
            self.assertEqual(z.read("BIG.DAT"), big_member)
            self.assertEqual(z.read("RUN.BAT"), b"@echo off\n")

        over_dos_dest = os.path.join(self.tmp, "over_dos_payload")
        with self.assertRaises(gog.GogError) as ctx_over:
            gog.extract_gog_recipe_payload(big_dos_zip, gog.GOG_RECIPES[1207658924], over_dos_dest, max_bytes=1024)
        self.assertEqual(ctx_over.exception.code, "archive_too_large")
        self.assertEqual(os.listdir(over_dos_dest), [])

        # 7. _inspect_zip_safe bounds entry count via central directory pre-check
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
        # PS1 .chd
        ps1_chd = identify.identify_file(self._write("Castlevania_SOTN.chd", b"MComprHD" + b"\x00" * 64))
        self.assertTrue(ps1_chd["supported"])
        self.assertEqual(ps1_chd["adapter"], "libretro-ps1")
        self.assertEqual(ps1_chd["label"], "PS1")
        self.assertIn("Sony%20-%20PlayStation/Named_Boxarts/", ps1_chd["cover_url"])

        # Dreamcast .chd (filename hint)
        dc_chd = identify.identify_file(self._write("Crazy_Taxi_Dreamcast.chd", b"MComprHD" + b"\x00" * 64))
        self.assertTrue(dc_chd["supported"])
        self.assertEqual(dc_chd["adapter"], "libretro-dreamcast")
        self.assertEqual(dc_chd["label"], "Dreamcast")
        self.assertIn("Sega%20-%20Dreamcast/Named_Boxarts/", dc_chd["cover_url"])

        # Invalid .chd rejected
        bad_chd = identify.identify_file(self._write("fake.chd", b"NOT_A_CHD_FILE"))
        self.assertFalse(bad_chd["supported"])

        # .pbp valid & invalid
        pbp = identify.identify_file(self._write("Metal_Gear_Solid.pbp", b"\x00PBP" + b"\x00" * 64))
        self.assertTrue(pbp["supported"])
        self.assertEqual(pbp["adapter"], "libretro-ps1")
        self.assertFalse(identify.identify_file(self._write("fake.pbp", b"BAD_PBP"))["supported"])

        # .cue & .m3u -> PS1
        cue = identify.identify_file(self._write("disc1.cue", b'FILE "disc1.bin" BINARY\n'))
        self.assertTrue(cue["supported"])
        self.assertEqual(cue["adapter"], "libretro-ps1")
        m3u = identify.identify_file(self._write("ff7.m3u", b"disc1.chd\ndisc2.chd\n"))
        self.assertTrue(m3u["supported"])
        self.assertEqual(m3u["adapter"], "libretro-ps1")

        # .cdi & .gdi -> Dreamcast
        cdi = identify.identify_file(self._write("jet_set.cdi", b"\x00" * 64))
        self.assertTrue(cdi["supported"])
        self.assertEqual(cdi["adapter"], "libretro-dreamcast")
        gdi = identify.identify_file(self._write("shenmue.gdi", b"3\n1 0 4 2352 track01.bin 0\n"))
        self.assertTrue(gdi["supported"])
        self.assertEqual(gdi["adapter"], "libretro-dreamcast")

        # .scummvm -> ScummVM
        scumm = identify.identify_file(self._write("beneath_a_steel_sky.scummvm", b"sky\n"))
        self.assertTrue(scumm["supported"])
        self.assertEqual(scumm["adapter"], "libretro-scummvm")
        self.assertEqual(scumm["label"], "ScummVM")

        # .dosz valid ZIP & invalid non-ZIP
        dosz = identify.identify_file(self._write("tyrian.dosz", _zip_bytes({"TYRIAN.EXE": b"MZ"})))
        self.assertTrue(dosz["supported"])
        self.assertEqual(dosz["adapter"], "libretro-dosbox")
        self.assertEqual(dosz["label"], "DOS")

        bad_dosz = identify.identify_file(self._write("fake.dosz", b"NOT_A_ZIP"))
        self.assertFalse(bad_dosz["supported"])

        # Direct .iso (PS1) & .conf (DOSBox)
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

        # Invalid nested .dosz inside .zip is rejected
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
