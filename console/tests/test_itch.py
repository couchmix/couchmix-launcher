"""Offline unit & integration tests for Milestone 022 itch.io backend.

Runs against a local fake itch.io API + separate-port fake Cloudflare R2 CDN
server (so cross-host redirect Authorization stripping and GET-only Range
quirks are exercised for real with zero internet access).
"""

import base64
import io
import json
import os
import shutil
import socket
import stat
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
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
for _p in (CONSOLE, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from test_library_kit import cart as make_cmx  # noqa: E402
from library import curation, fetch, itch, store, urls, validate  # noqa: E402

PNG_TINY = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _zip_bytes(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


class FakeR2Server:
    """Simulates Cloudflare R2 signed download host on a distinct loopback port.

    Enforces the exact live-verified quirks from docs/MILESTONE_022.md:
      - Rejects Authorization header with HTTP 400 Missing x-amz-content-sha256.
      - Rejects HEAD requests with HTTP 403.
      - Requires ?X-Amz-Signature=valid-sig query parameter.
      - Supports GET and GET Range requests.
    """

    def __init__(self, blobs):
        self.blobs = blobs  # key -> (bytes, etag)
        self.seen_requests = []

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_HEAD(self):
                parent.seen_requests.append(("HEAD", self.path, dict(self.headers)))
                self.send_response(403)
                self.end_headers()

            def do_GET(self):
                parent.seen_requests.append(("GET", self.path, dict(self.headers)))
                if any(k.lower() == "authorization" for k in self.headers):
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Missing x-amz-content-sha256")
                    return
                u = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(u.query)
                if qs.get("X-Amz-Signature") != ["valid-sig"]:
                    self.send_response(403)
                    self.end_headers()
                    return
                key = u.path.lstrip("/")
                if key not in parent.blobs:
                    self.send_response(404)
                    self.end_headers()
                    return
                data, etag = parent.blobs[key]
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    span = rng[6:].split("-", 1)
                    if span[0]:
                        start = int(span[0])
                        end = int(span[1]) if span[1] else len(data) - 1
                    else:
                        start = max(0, len(data) - int(span[1]))
                        end = len(data) - 1
                    chunk = data[start:end + 1]
                    self.send_response(206)
                    self.send_header("ETag", etag)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("ETag", etag)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, fmt, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FakeItchServer:
    """Fake itch.io API + /data.json server on 127.0.0.1."""

    def __init__(self, r2):
        self.r2 = r2
        self.device_polls = []  # sequence of (http_status, body) to return on /oauth/device/poll
        self.valid_token = "tok_secret_itch_999"
        self.owned_paid = False
        self.forbid_collection_view = False
        self.empty_owned_dict = False
        self.ignore_game_ids_and_paginate = False
        self.games = {
            101: {
                "id": 101,
                "title": "Pocket Quest GBA",
                "url": "https://indiedev.itch.io/pocket-quest",
                "short_text": "Homebrew GBA RPG",
                "min_price": 0,
                "user": {"id": 7, "username": "indiedev", "display_name": "Indie Dev"},
            },
            102: {
                "id": 102,
                "title": "TIC Racer",
                "url": "https://ticmaker.itch.io/tic-racer",
                "short_text": "Tiny 60fps arcade racer",
                "min_price": 0,
                "user": {"id": 8, "username": "ticmaker", "display_name": "TIC Maker"},
            },
            103: {
                "id": 103,
                "title": "Love Jumper",
                "url": "https://lovemaker.itch.io/love-jumper",
                "short_text": "2D platformer in LOVE",
                "min_price": 0,
                "user": {"id": 9, "username": "lovemaker", "display_name": "Love Maker"},
            },
            104: {
                "id": 104,
                "title": "Web Jam",
                "url": "https://webdev.itch.io/web-jam",
                "short_text": "HTML5 gamepad jam entry",
                "min_price": 0,
                "tags": [{"name": "gamepad"}],
                "user": {"id": 10, "username": "webdev", "display_name": "Web Dev"},
            },
            415749: {
                "id": 415749,
                "title": "Micro Mages",
                "url": "https://morphcat.itch.io/micromages",
                "short_text": "4-player NES dungeon crawler",
                "min_price": 999,
                "user": {"id": 11, "username": "morphcat", "display_name": "Morphcat Games"},
            },
        }
        self.uploads = {
            101: [
                {"id": 1001, "filename": "pocket-quest.gba", "size": 4096, "storage": "hosted",
                 "updated_at": "2026-10-01T00:00:00Z", "build_id": 10, "md5_hash": "aaa1"},
            ],
            102: [
                {"id": 1002, "filename": "tic-racer.tic.zip", "size": 512, "storage": "hosted",
                 "updated_at": "2026-10-01T00:00:00Z"},
            ],
            103: [
                {"id": 1003, "filename": "love-jumper.love", "size": 512, "storage": "hosted",
                 "updated_at": "2026-10-01T00:00:00Z"},
            ],
            104: [
                {"id": 1004, "filename": "web-jam.zip", "type": "html", "size": 512, "storage": "hosted",
                 "updated_at": "2026-10-01T00:00:00Z"},
            ],
            415749: [
                {"id": 2001, "filename": "micromages-nes.zip", "size": 2048, "storage": "hosted",
                 "updated_at": "2026-10-01T00:00:00Z"},
            ],
        }
        self.upload_blob_key = {
            1001: "pocket-quest.gba",
            1002: "tic-racer.tic.zip",
            1003: "love-jumper.love",
            1004: "web-jam.zip",
            2001: "micromages-nes.zip",
        }
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, code, obj, etag=None):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if etag:
                    self.send_header("ETag", etag)
                self.end_headers()
                self.wfile.write(raw)

            def _authed(self):
                return self.headers.get("Authorization") == f"Bearer {parent.valid_token}"

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8"))
                u = urllib.parse.urlsplit(self.path)
                if u.path == "/oauth/device":
                    return self._json(200, {
                        "device_code": "dev_secret_code_123",
                        "user_code": "ABCD-1234",
                        "verification_uri": f"{parent.base}/user/oauth/device",
                        "verification_uri_complete": f"{parent.base}/user/oauth/device?code=ABCD-1234",
                        "expires_in": 600,
                        "interval": 1,
                    })
                if u.path == "/oauth/device/poll":
                    if parent.device_polls:
                        code, payload = parent.device_polls.pop(0)
                        return self._json(code, payload)
                    return self._json(200, {"status": "pending"})
                if u.path == "/oauth/token":
                    if body.get("code") == ["auth_code_ok"]:
                        return self._json(200, {"access_token": parent.valid_token, "token_type": "Bearer"})
                    return self._json(400, {"errors": ["invalid code"]})
                return self._json(404, {"errors": ["not found"]})

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(u.query)
                if u.path.startswith("/cover/"):
                    gif = u.path.endswith(".gif")
                    data = (base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==")
                            if gif else PNG_TINY)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/gif" if gif else "image/png")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if u.path.endswith("/data.json"):
                    for g in parent.games.values():
                        gu = urllib.parse.urlsplit(g["url"])
                        if u.path == f"/{gu.hostname}{gu.path}/data.json":
                            return self._json(200, {
                                "id": g["id"], "title": g["title"], "url": g["url"],
                                "cover_image": f"{parent.base}/cover/{g['id']}.png",
                                "min_price": g["min_price"], "user": g["user"],
                            })
                    return self._json(404, {"errors": ["not found"]})
                if u.path == "/profile":
                    if not self._authed():
                        return self._json(401, {"errors": ["invalid key"]})
                    return self._json(200, {"user": {"id": 42, "username": "couchplayer", "display_name": "Couch Player"}})
                if u.path == "/profile/owned-keys":
                    if not self._authed():
                        return self._json(401, {"errors": ["invalid key"]})
                    if parent.empty_owned_dict:
                        return self._json(200, {"per_page": 50, "owned_keys": {}, "page": 1})
                    if parent.ignore_game_ids_and_paginate:
                        # Simulate real itch.io ignoring game_ids= with >100 owned keys (target on page 2)
                        page = int((qs.get("page") or ["1"])[0])
                        per_page = int((qs.get("per_page") or ["100"])[0])
                        all_keys = [{"id": 8000 + i, "game_id": 90000 + i, "game": {"id": 90000 + i, "title": f"Filler {i}"}}
                                    for i in range(105)]
                        if parent.owned_paid:
                            all_keys.append({"id": 7415, "game_id": 415749, "game": parent._with_cover(415749)})
                        start = (page - 1) * per_page
                        return self._json(200, {"owned_keys": all_keys[start:start + per_page], "page": page, "per_page": per_page})
                    keys = [{"id": 7001, "game_id": 101, "game": parent._with_cover(101)}]
                    if parent.owned_paid:
                        keys.append({"id": 7415, "game_id": 415749, "game": parent._with_cover(415749)})
                    if "game_ids" in qs:
                        wanted = {int(x) for x in qs["game_ids"][0].split(",") if x.isdigit()}
                        keys = [k for k in keys if k["game_id"] in wanted]
                    return self._json(200, {"owned_keys": keys})
                if u.path == "/profile/collections":
                    if not self._authed():
                        return self._json(401, {"errors": ["invalid key"]})
                    return self._json(200, {"collections": [{"id": 8552871, "title": "Couchmix Test Picks", "games_count": 5}]})
                if u.path == "/collections/8552871/collection-games":
                    if parent.forbid_collection_view:
                        return self._json(403, {"errors": ["api key does not permit `collection:view`"]})
                    entries = [{"game": parent._with_cover(gid)} for gid in (101, 102, 103, 104, 415749)]
                    return self._json(200, {"collection_games": entries}, etag='"coll-v1"')
                if u.path.startswith("/games/") and u.path.endswith("/uploads"):
                    gid = int(u.path.split("/")[2])
                    if not self._authed():
                        return self._json(401, {"errors": ["invalid key"]})
                    return self._json(200, {"uploads": parent.uploads.get(gid, [])})
                if u.path.startswith("/games/"):
                    gid = int(u.path.split("/")[2])
                    if gid in parent.games:
                        return self._json(200, {"game": parent._with_cover(gid)})
                    return self._json(404, {"errors": ["not found"]})
                if u.path.startswith("/uploads/") and u.path.endswith("/download"):
                    if not self._authed():
                        return self._json(401, {"errors": ["invalid key"]})
                    uid = int(u.path.split("/")[2])
                    if uid == 2001 and not (parent.owned_paid and qs.get("download_key_id") == ["7415"]):
                        return self._json(403, {"errors": ["invalid download key"]})
                    key = parent.upload_blob_key.get(uid)
                    if not key:
                        return self._json(404, {"errors": ["upload unavailable"]})
                    # 302 redirect to separate host/port R2 with signed query params
                    self.send_response(302)
                    self.send_header("Location", f"{parent.r2.base}/{key}?X-Amz-Signature=valid-sig")
                    self.end_headers()
                    return
                return self._json(404, {"errors": ["not found"]})

            def log_message(self, fmt, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _with_cover(self, gid):
        g = dict(self.games[gid])
        g["cover_url"] = f"{self.base}/cover/{gid}.png"
        return g

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class DummyEvents:
    def __init__(self):
        self.lines = []

    def write(self, event, **fields):
        self.lines.append(json.dumps({"event": event, **fields}))


class DummySupervisor:
    def __init__(self, tmp, api_base, allow_web=False):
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
            itch_client_id="couchmix-test-client",
            itch_allow_web=allow_web,
        )
        os.makedirs(self.args.runtime_dir, exist_ok=True)
        os.makedirs(self.args.results, exist_ok=True)

    def broadcast(self, msg, droppable=False):
        self.broadcasts.append(msg)

    def running_game_id(self):
        return None


class ItchUnitAndIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-itch-test-")
        self.r2 = FakeR2Server({
            "pocket-quest.gba": (b"GBA_ROM_V1" + b"\x00" * 4086, '"gba-v1"'),
            "pocket-quest-v2.gba": (b"GBA_ROM_V2" + b"\x00" * 4086, '"gba-v2"'),
            "tic-racer.tic.zip": (_zip_bytes({"racer.tic": b"TIC_CART_DATA" * 16}), '"tic-v1"'),
            "love-jumper.love": (_zip_bytes({"main.lua": b"function love.draw() end"}), '"love-v1"'),
            "web-jam.zip": (_zip_bytes({"game/index.html": b"<!doctype html><html></html>",
                                        "game/main.js": b"console.log(1);"}), '"web-v1"'),
            "micromages-nes.zip": (_zip_bytes({"micromages.nes": b"NES\x1a" + b"\x00" * 1024}), '"nes-v1"'),
        })
        self.fake_itch = FakeItchServer(self.r2)
        read_seeds = itch.seed_games_for_collection

        def local_covers(collection_id):
            games = read_seeds(collection_id)
            for game in games:
                ext = os.path.splitext(game["cover_url"])[1]
                game["cover_url"] = f"{self.fake_itch.base}/cover/{game['id']}{ext}"
            return games

        covers = patch.object(itch, "seed_games_for_collection", local_covers)
        covers.start()
        self.addCleanup(covers.stop)
        self._old_env = {k: os.environ.get(k) for k in ("COUCHMIX_ITCH_API_BASE", "COUCHMIX_ITCH_WEB_BASE")}
        os.environ["COUCHMIX_ITCH_API_BASE"] = self.fake_itch.base
        os.environ["COUCHMIX_ITCH_WEB_BASE"] = self.fake_itch.base

    def tearDown(self):
        self.fake_itch.close()
        self.r2.close()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stable_itch_identity_and_page_url_parsing(self):
        u1 = urls.itch_uri(123456)
        self.assertEqual(u1, "itch://123456")
        self.assertTrue(urls.is_itch_uri(u1))
        # Same game_id always hashes to same 16-hex gid regardless of CDN/filename changes
        self.assertEqual(urls.game_id(u1), urls.game_id("itch://123456"))
        self.assertEqual(urls.parse_itch_page_url("https://morphcat.itch.io/micromages"),
                         ("morphcat", "micromages", "https://morphcat.itch.io/micromages"))
        self.assertEqual(urls.parse_itch_page_url("https://morphcat.itch.io/micromages/data.json"),
                         ("morphcat", "micromages", "https://morphcat.itch.io/micromages"))
        self.assertIsNone(urls.parse_itch_page_url("https://example.com/game.cmx"))

    def test_upload_classifier_and_paid_gating(self):
        samples = [
            {"id": 1, "filename": "game.cmx", "storage": "hosted"},
            {"id": 2, "filename": "game.gba", "storage": "hosted"},
            {"id": 3, "filename": "game.gb", "storage": "hosted"},
            {"id": 4, "filename": "game.nes", "storage": "hosted"},
            {"id": 5, "filename": "game.tic.zip", "storage": "hosted"},
            {"id": 6, "filename": "game.love", "storage": "hosted"},
            {"id": 7, "filename": "web.zip", "type": "html", "storage": "hosted"},
            {"id": 8, "filename": "win-setup.exe", "p_windows": True, "storage": "hosted"},
            {"id": 9, "filename": "mac-app.dmg", "p_osx": True, "storage": "hosted"},
            {"id": 10, "filename": "README.md", "storage": "hosted"},
        ]
        by_id = {u["id"]: itch.classify_upload(u, allow_web=False) for u in samples}
        self.assertEqual((by_id[1]["playable"], by_id[1]["runtime"]), (True, "couchmix-1"))
        self.assertEqual((by_id[2]["playable"], by_id[2]["adapter"]), (True, "libretro-gba"))
        self.assertEqual((by_id[3]["playable"], by_id[3]["adapter"]), (True, "libretro-gb"))
        self.assertEqual((by_id[4]["playable"], by_id[4]["adapter"]), (True, "libretro-nes"))
        self.assertEqual((by_id[5]["playable"], by_id[5]["adapter"], by_id[5]["wrapped_zip"]),
                         (True, "tic80", True))
        self.assertEqual((by_id[6]["playable"], by_id[6]["adapter"]), (True, "love"))
        self.assertFalse(by_id[7]["playable"])  # Phase 1 default allow_web=False
        self.assertFalse(by_id[8]["playable"])
        self.assertFalse(by_id[9]["playable"])
        self.assertFalse(by_id[10]["playable"])  # README.md not mistaken for Genesis ROM

        # Phase 2 allow_web=True enables HTML5 and checks gamepad tags
        web_warn = itch.classify_upload(samples[6], game={"title": "Jam"}, allow_web=True)
        self.assertTrue(web_warn["playable"])
        self.assertEqual(web_warn["adapter"], "web-html5")
        self.assertTrue(web_warn["needs_gamepad_warning"])
        web_pad = itch.classify_upload(samples[6], game={"title": "Jam", "tags": [{"name": "gamepad"}]}, allow_web=True)
        self.assertFalse(web_pad["needs_gamepad_warning"])

        # Paid gating: min_price > 0 without download_key_id cannot download
        paid = itch.game_purchase_info({"min_price": 999}, download_key_id=None)
        self.assertTrue(paid["purchase_required"])
        self.assertFalse(paid["can_download"])
        owned_paid = itch.game_purchase_info({"min_price": 999}, download_key_id=7415)
        self.assertFalse(owned_paid["purchase_required"])
        self.assertTrue(owned_paid["can_download"])

    def test_device_grant_state_machine_and_0600_storage(self):
        client = itch.ItchClient(api_base=self.fake_itch.base, web_base=self.fake_itch.base,
                                 client_id="cm-client", allow_private=True)
        acct = itch.AccountStore(os.path.join(self.tmp, "accounts"))
        events = []
        auth = itch.AuthManager(client, acct, on_event=events.append)

        # Simulate pending -> 429 slow_down -> approved
        self.fake_itch.device_polls = [
            (200, {"status": "pending"}),
            (429, {"errors": ["rate limited"]}),
            (200, {"status": "approved", "code": "auth_code_ok"}),
        ]
        # Avoid 10s sleep on 429 inside test by testing poll_device_auth directly & via AuthManager
        sess = client.start_device_auth()
        self.assertEqual(sess["user_code"], "ABCD-1234")
        self.assertEqual(client.poll_device_auth(sess)["status"], "pending")
        self.assertEqual(client.poll_device_auth(sess)["status"], "slow_down")
        client._rate_until = 0.0
        approved = client.poll_device_auth(sess)
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["code"], "auth_code_ok")

        # Full AuthManager background poll -> authorized + 0600 file permissions
        self.fake_itch.device_polls = [(200, {"status": "approved", "code": "auth_code_ok"})]
        pub = auth.start_device("default")
        self.assertEqual(pub["state"], "pending")
        self.assertNotIn("device_code", pub)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not acct.load("default"):
            time.sleep(0.05)
        rec = acct.load("default")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["user"]["username"], "couchplayer")
        token_path = os.path.join(self.tmp, "accounts", "default", "itch.json")
        self.assertEqual(stat.S_IMODE(os.stat(token_path).st_mode), 0o600)
        # Public status never leaks token
        self.assertNotIn("access_token", json.dumps(acct.public_status("default")))

        # Denied state
        self.fake_itch.device_polls = [(200, {"status": "denied"})]
        auth.start_device("default")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not any(e.get("state") == "denied" for e in events):
            time.sleep(0.05)
        self.assertTrue(any(e.get("state") == "denied" for e in events))

    def test_archive_version_selection_and_updates(self):
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])
        game_id = 98760
        self.fake_itch.games[game_id] = {"id": game_id, "title": "Puzzle", "min_price": 100}
        self.fake_itch.uploads[game_id] = [
            {"id": 3010, "filename": "bundle.zip", "type": "html"},
            {"id": 3011, "filename": "release.zip"},
        ]
        key = "release.zip"
        self.fake_itch.upload_blob_key[3011] = key
        self.r2.blobs[key] = (_zip_bytes({"one.nes": b"a", "two.nes": b"b"}), '"v1"')
        lib.cmd_itch_game_info({"game_id": game_id, "game": {"min_price": 0}})
        self.assertFalse(self.r2.seen_requests)

        self.fake_itch.games[game_id]["min_price"] = 0
        page = lib.cmd_itch_game_info({"game_id": game_id})
        versions = page["game"]["versions"]
        self.assertEqual([o["filename"] for o in versions], ["one.nes", "two.nes", "bundle.zip"])
        self.assertTrue(versions[-1]["needs_gamepad_warning"])
        self.assertFalse(page["game"]["needs_gamepad_warning"])
        prompt = lib.cmd_itch_add({"game_id": game_id})
        self.assertEqual(prompt["versions"], versions)
        self.assertFalse(lib.games)
        invalid = {**versions[1], "member": "missing.nes"}
        self.assertEqual(lib.cmd_itch_add({"game_id": game_id, "version": invalid})["error"], "choose_version")

        gid = prompt["id"]
        def installed(result, path, contents):
            self.assertTrue(result.get("started"), result)
            deadline = time.monotonic() + 10
            while lib.dl and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertIsNone(lib.dl)
            self.assertEqual(lib.games[gid]["state"], "installed", lib.games[gid].get("error"))
            with open(os.path.join(lib.cart(gid), "payload", path), "rb") as f:
                self.assertEqual(f.read(), contents)

        installed(lib.cmd_itch_add({"game_id": game_id, "version": versions[1]}), "two.nes", b"b")
        self.assertEqual(lib.games[gid]["source"]["version"]["member"], "two.nes")

        # The chosen file survives both reordering and the appearance of a new default.
        self.fake_itch.uploads[game_id][1]["build_id"] = 2
        self.r2.blobs[key] = (_zip_bytes({"two.nes": b"new", "release.nes": b"default"}), '"v2"')
        installed(lib.cmd_update_game({"id": gid}), "two.nes", b"new")

        self.fake_itch.uploads[game_id][1]["build_id"] = 3
        self.r2.blobs[key] = (_zip_bytes({"folder/other.nes": b"rom"}), '"v3"')
        prompt = lib.cmd_update_game({"id": gid})
        self.assertEqual(prompt["error"], "choose_version")
        self.assertEqual([o["filename"] for o in prompt["versions"]], ["folder/other.nes", "bundle.zip"])
        self.assertEqual(lib.games[gid]["source"]["version"]["member"], "two.nes")
        self.assertTrue(os.path.isfile(os.path.join(lib.cart(gid), "payload", "two.nes")))
        self.fake_itch.upload_blob_key[3010] = "web-jam.zip"
        installed(lib.cmd_update_game({"id": gid, "version": prompt["versions"][-1]}),
                  "index.html", b"<!doctype html><html></html>")
        self.assertEqual(lib.games[gid]["source"]["version"], {"upload_id": 3010, "adapter": "web-html5"})

    def test_end_to_end_download_wrap_paid_gate_update_and_redaction(self):
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()

        # Link default profile via API key
        r_link = lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})
        self.assertTrue(r_link["ok"], r_link)
        self.assertTrue(lib.cmd_itch_status({})["linked"])

        # Add second profile -> unlinked independently (per-profile login)
        p2 = lib.cmd_add_profile({"name": "Player 2"})
        self.assertTrue(p2["ok"])
        self.assertFalse(lib.cmd_itch_status({"profile": p2["id"]})["linked"])

        # Browse curated picks
        picks = lib.cmd_itch_picks({})
        self.assertTrue(picks["ok"])
        games = picks["collections"][0]["games"]
        ids = [g["itch_id"] for g in games]
        live_ids = [101, 102, 103, 104, 415749]
        bundled = itch.seed_games_for_collection(8552871)
        self.assertEqual(ids, live_ids + [g["id"] for g in bundled if g["id"] not in live_ids])
        self.assertIn(4071829, ids)  # A 20 Second Metroidvania is a bundled pick.
        self.assertEqual(games[4]["page_url"], self.fake_itch.games[415749]["url"])

        # Paid game is gated until owned
        r_paid = lib.cmd_itch_add({"game_id": 415749})
        self.assertFalse(r_paid["ok"])
        self.assertEqual(r_paid["error"], "purchase_required")
        self.assertFalse(lib.cmd_itch_check_ownership({"game_id": 415749})["owned"])

        # Install GBA, TIC-80 (.tic.zip), LOVE (.love), and HTML5 (.zip) games
        def wait_dl(gid):
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                with sup.lock:
                    if lib.dl is None and lib.games[gid]["state"] != "downloading":
                        return dict(lib.games[gid])
                time.sleep(0.05)
            self.fail(f"download timed out for {gid}")

        # No catalog entry, platform hint, or shared name between the game and its upload.
        racer = 98765
        self.fake_itch.games[racer] = {"id": racer, "title": "Moon Race", "min_price": 0}
        archive = _zip_bytes({"release_slow.gba": b"slow", "release.gba": os.urandom(160 * 1024)})
        self.r2.blobs["release.zip"] = (archive, '"racer-v1"')
        self.fake_itch.uploads[racer] = [
            {"id": 2010, "filename": "template.zip", "type": "html"},
            {"id": 2011, "filename": "release.zip", "size": len(archive)},
        ]
        self.fake_itch.upload_blob_key[2011] = "release.zip"
        self.assertNotIn(racer, lib.itch_curation)
        preview = lib.cmd_itch_game_info({"game_id": racer})["game"]
        self.assertEqual((preview["upload_id"], preview["adapter"]), (2011, "libretro-gba"))
        self.assertFalse(preview["needs_gamepad_warning"])
        self.assertFalse(preview["versions"])

        self.assertEqual(self.r2.seen_requests[-1][2]["Range"], "bytes=-131072")
        requests = len(self.r2.seen_requests)
        lib.cmd_itch_game_info({"game_id": racer})
        self.assertEqual(len(self.r2.seen_requests), requests)

        expected = [
            (racer, "couchmix-libretro", "libretro-gba", "payload/release.gba"),
            (101, "couchmix-libretro", "libretro-gba", "payload/pocket-quest.gba"),
            (102, "couchmix-tic80", "tic80", "payload/racer.tic"),
            (103, "couchmix-love", "love", "payload/love-jumper.love"),
            (104, "couchmix-web", "web-html5", "payload/index.html"),
        ]
        for igid, rt, ad, payload in expected:
            with self.subTest(itch_id=igid, runtime=rt):
                res = lib.cmd_itch_add({"game_id": igid})
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["started"], res)
                rec = wait_dl(res["id"])
                self.assertEqual(rec["state"], "installed", rec)
                self.assertEqual(rec["runtime"], rt)
                self.assertEqual(rec["adapter"], ad)
                self.assertTrue(os.path.isfile(os.path.join(lib.cart(res["id"]), *payload.split("/"))))
                self.assertIsNone(lib.check_installed(res["id"]))

        # Verify R2 received NO Authorization headers and NO HEAD requests
        self.assertTrue(self.r2.seen_requests)
        for method, _path, hdrs in self.r2.seen_requests:
            self.assertEqual(method, "GET")
            self.assertFalse(any(k.lower() == "authorization" for k in hdrs))

        # Now flip paid ownership -> check_ownership returns True -> install succeeds!
        self.fake_itch.owned_paid = True
        self.assertTrue(lib.cmd_itch_check_ownership({"game_id": 415749})["owned"])
        r_nes = lib.cmd_itch_add({"game_id": 415749})
        self.assertTrue(r_nes["ok"], r_nes)
        rec_nes = wait_dl(r_nes["id"])
        self.assertEqual(rec_nes["state"], "installed", rec_nes)
        self.assertEqual(rec_nes["adapter"], "libretro-nes")

        # Write a save for game 101, bump upstream build_id, check_updates -> update_game preserves save!
        gba_id = urls.game_id(urls.itch_uri(101))
        save_dir = lib.save_dir(gba_id)
        os.makedirs(save_dir, exist_ok=True)
        save_file = os.path.join(save_dir, "sram.bin")
        with open(save_file, "wb") as f:
            f.write(b"MY_PRECIOUS_SAVE")

        self.fake_itch.uploads[101][0] = {
            "id": 1001, "filename": "pocket-quest.gba", "size": 4096, "storage": "hosted",
            "updated_at": "2026-11-01T00:00:00Z", "build_id": 11, "md5_hash": "aaa2",
        }
        self.fake_itch.upload_blob_key[1001] = "pocket-quest-v2.gba"
        upd = lib.cmd_itch_check_updates({"id": gba_id})
        self.assertTrue(upd["ok"])
        self.assertEqual(len(upd["updates"]), 1)
        r_upd = lib.cmd_update_game({"id": gba_id})
        self.assertTrue(r_upd["ok"], r_upd)
        rec_after = wait_dl(gba_id)
        self.assertEqual(rec_after["state"], "installed", rec_after)
        with open(os.path.join(lib.cart(gba_id), "payload", "pocket-quest.gba"), "rb") as f:
            self.assertTrue(f.read(10).startswith(b"GBA_ROM_V2"))
        # Save untouched!
        with open(save_file, "rb") as f:
            self.assertEqual(f.read(), b"MY_PRECIOUS_SAVE")

        # Direct itch.io page URL in cmd_add resolves via /data.json!
        r_url = lib.cmd_add({"url": "https://indiedev.itch.io/pocket-quest"})
        self.assertTrue(r_url["ok"], r_url)
        self.assertTrue(r_url["duplicate"])
        self.assertEqual(r_url["id"], gba_id)

        # Redaction check: zero tokens, download_key_id, or signed R2 signatures in logs or game.json
        lib.writer.flush(timeout=5.0)
        secrets_to_forbid = (self.fake_itch.valid_token, "X-Amz-Signature=valid-sig", "download_key_id=7415")
        all_text = "\n".join(sup.events.lines)
        for root_dir, _, files in os.walk(sup.args.library):
            for fn in files:
                if fn.endswith(".json"):
                    with open(os.path.join(root_dir, fn), "r", encoding="utf-8", errors="replace") as f:
                        all_text += "\n" + f.read()
        for root_dir, _, files in os.walk(sup.args.results):
            for fn in files:
                with open(os.path.join(root_dir, fn), "r", encoding="utf-8", errors="replace") as f:
                    all_text += "\n" + f.read()
        for secret in secrets_to_forbid:
            self.assertNotIn(secret, all_text, f"secret leaked: {secret}")

        # Sign out leaves installed games playable offline!
        r_out = lib.cmd_itch_sign_out({})
        self.assertTrue(r_out["ok"])
        self.assertFalse(lib.cmd_itch_status({})["linked"])
        self.assertIsNone(lib.check_installed(gba_id))

    def test_published_catalog_and_offline_cache(self):
        with open(curation.BUNDLED_INDEX, "rb") as src:
            raw = src.read()
        published = curation.PublishedIndex(self.tmp, curation.PUBLIC_KEY)
        with patch.object(fetch, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(raw)
            entries = published.refresh()
            self.assertGreaterEqual(len(entries), 25)
            seeds = itch.seed_games_for_collection(8552871)
            self.assertTrue(set(entries).issubset({game["id"] for game in seeds}))
            for entry in entries.values():
                classified = itch.classify_upload({"filename": entry["upload_match"]})
                self.assertEqual(classified["adapter"], entry["adapter"])
            preferred = next(iter(entries.values()))
            name = preferred["upload_match"]
            uploads = [{"id": 1, "filename": name}, {"id": 2, "filename": "other.gba"}]
            best, _ = itch.select_best_upload(uploads, curated=preferred)
            self.assertEqual(best["filename"], name)
            self.assertFalse(curation.entry_matches_upload(preferred, filename="old-" + name))
            self.assertEqual(published.cached(), entries)
            self.assertIsNone(published.refresh())
            published.next_check = 0
            doc = json.loads(raw)
            doc["payload"]["games"].clear()
            opener.return_value.open.return_value = io.BytesIO(json.dumps(doc).encode())
            with self.assertRaises(curation.CurationError):
                published.refresh()
            self.assertEqual(published.cached(), entries)

    def test_reconcile_keeps_the_cached_published_index(self):
        # The last verified copy of the published index is what an offline
        # boot uses, so the cache sweep must leave it alone.
        with open(curation.BUNDLED_INDEX, "rb") as src:
            raw = src.read()
        sup = DummySupervisor(self.tmp, self.fake_itch.base)
        sup.args.itch_curation_index = curation.BUNDLED_INDEX
        sup.args.itch_curation_pubkey = curation.PUBLIC_KEY
        lib = store.Library(sup)
        os.makedirs(lib.caches_root, exist_ok=True)
        cached = os.path.join(lib.caches_root, "itch-curation-v1.json")
        with open(cached, "wb") as dest:
            dest.write(raw)
        entries = lib.published_index.cached()
        self.assertIsNotNone(entries)
        notes = lib.reconcile()
        lib.close()
        self.assertTrue(os.path.exists(cached))
        self.assertNotIn(("cache_removed", "itch-curation-v1.json"), notes)
        lib2 = store.Library(sup)
        self.assertEqual(lib2.published_index.cached(), entries)
        self.assertEqual(lib2.itch_curation, entries)
        lib2.close()

    def test_curation_ed25519_verify_and_store_integration(self):
        seed = bytes(range(32))
        pub = curation.ed25519_public_from_seed(seed)
        wrong_pub = curation.ed25519_public_from_seed(bytes([99] * 32))

        payload = {
            "updated_at": "2026-11-23T00:00:00Z",
            "games": {
                "104": {
                    "adapter": "web-html5",
                    "keymap": "arrows-zx",
                    "players": 2,
                    "boards": ["pi5", "rock5c"],
                    "verified": True,
                }
            },
        }
        signed = curation.sign_index(payload, seed)
        raw = json.dumps(signed).encode("utf-8")

        entries = curation.verify_and_parse_index(raw, [pub])
        self.assertIn(104, entries)
        self.assertEqual(entries[104]["keymap"], "arrows-zx")
        self.assertEqual(entries[104]["players"], 2)

        # Applying curation clears needs_gamepad_warning
        enriched = curation.apply_curation(
            {"itch_id": 104, "title": "Web Jam", "needs_gamepad_warning": True},
            entries[104],
        )
        self.assertTrue(enriched["verified"])
        self.assertFalse(enriched["needs_gamepad_warning"])
        self.assertEqual(enriched["keymap"], "arrows-zx")

        # Tampered payload rejected
        tampered = dict(signed, payload={**payload, "updated_at": "tampered"})
        with self.assertRaises(curation.CurationError) as ctx:
            curation.verify_and_parse_index(json.dumps(tampered).encode("utf-8"), [pub])
        self.assertEqual(ctx.exception.code, "bad_signature")

        # Wrong public key rejected
        with self.assertRaises(curation.CurationError) as ctx:
            curation.verify_and_parse_index(raw, [wrong_pub])
        self.assertEqual(ctx.exception.code, "bad_signature")

        # Oversized index rejected
        with self.assertRaises(curation.CurationError) as ctx:
            curation.verify_and_parse_index(b"x" * (curation.INDEX_MAX_BYTES + 1), [pub])
        self.assertEqual(ctx.exception.code, "too_large")

        # Forbidden download_url field rejected even with valid signature
        bad_payload = {"games": {"104": {"download_url": "https://evil.example/a.zip"}}}
        bad_raw = json.dumps(curation.sign_index(bad_payload, seed)).encode("utf-8")
        with self.assertRaises(curation.CurationError) as ctx:
            curation.verify_and_parse_index(bad_raw, [pub])
        self.assertEqual(ctx.exception.code, "forbidden_field")

        # Store loads verified curation index and enriches cmd_itch_picks
        idx_path = os.path.join(self.tmp, "curation.json")
        with open(idx_path, "wb") as f:
            f.write(raw)
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        sup.args.itch_curation_index = idx_path
        sup.args.itch_curation_pubkey = base64.b64encode(pub).decode("ascii")
        lib = store.Library(sup)
        lib.reconcile()
        picks = lib.cmd_itch_picks({})
        self.assertTrue(picks["ok"])
        by_id = {g["itch_id"]: g for g in picks["collections"][0]["games"]}
        self.assertTrue(by_id[104]["verified"])
        self.assertEqual(by_id[104]["keymap"], "arrows-zx")

    def test_html5_zip_symlink_rejected_in_fetch_wrapper(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("index.html", b"<html></html>")
            zi = zipfile.ZipInfo("secret.txt")
            zi.create_system = 3
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(zi, "/etc/passwd")
        self.r2.blobs["evil-web.zip"] = (buf.getvalue(), '"evil-v1"')
        self.fake_itch.games[105] = {
            "id": 105, "title": "Evil Web", "url": "https://evil.itch.io/web",
            "short_text": "Symlink test", "min_price": 0,
            "user": {"id": 99, "username": "evil", "display_name": "Evil"},
        }
        self.fake_itch.uploads[105] = [
            {"id": 1005, "filename": "evil-web.zip", "type": "html", "size": len(buf.getvalue()), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[1005] = "evil-web.zip"

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])
        res = lib.cmd_itch_add({"game_id": 105, "allow_web": True})
        self.assertTrue(res["ok"], res)
        deadline = time.monotonic() + 15.0
        rec = None
        while time.monotonic() < deadline:
            with sup.lock:
                if lib.dl is None and lib.games[res["id"]]["state"] != "downloading":
                    rec = dict(lib.games[res["id"]])
                    break
            time.sleep(0.05)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["state"], "unplayable", rec)
        self.assertEqual((rec.get("unplayable") or {}).get("reason"), "bad_tree")

    def test_couchmix_web_loopback_http_server(self):
        src = os.path.join(CONSOLE, "runner", "runtimes", "couchmix_web.c")
        bin_path = os.path.join(self.tmp, "couchmix-web-test")
        comp = subprocess.run(
            ["gcc", "-O2", "-Wall", "-Wextra", "-pthread", src, "-o", bin_path],
            capture_output=True, text=True,
        )
        self.assertEqual(comp.returncode, 0, comp.stderr)

        web_root = os.path.join(self.tmp, "webroot")
        os.makedirs(web_root)
        with open(os.path.join(web_root, "index.html"), "wb") as f:
            f.write(b"<!doctype html><h1>ok</h1>")
        os.symlink("/etc/hostname", os.path.join(web_root, "escape.html"))

        proc = subprocess.Popen(
            [bin_path, "--root", web_root, "--serve-once"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            line = proc.stdout.readline().strip()
            self.assertTrue(line.startswith("PORT="), line)
            port = int(line.split("=", 1)[1])

            # 1) Valid index.html gets COOP/COEP/CSP headers
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Cross-Origin-Opener-Policy"), "same-origin")
                self.assertEqual(resp.headers.get("Cross-Origin-Embedder-Policy"), "require-corp")
                self.assertIn("default-src 'self'", resp.headers.get("Content-Security-Policy", ""))
                self.assertEqual(resp.read(), b"<!doctype html><h1>ok</h1>")

            # 2) Traversal ../ rejected with 403
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET /../etc/passwd HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                raw = s.recv(512)
                self.assertTrue(raw.startswith(b"HTTP/1.1 403 "), raw)

            # 3) Symlink rejected with 404 (O_NOFOLLOW)
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET /escape.html HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                raw = s.recv(512)
                self.assertTrue(raw.startswith(b"HTTP/1.1 404 "), raw)
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_collection_view_403_fallback_and_lua_empty_owned_keys(self):
        self.fake_itch.forbid_collection_view = True
        self.fake_itch.empty_owned_dict = True
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        # Empty Lua {} owned_keys returns [] cleanly
        my_lib = lib.cmd_itch_library({})
        self.assertTrue(my_lib["ok"], my_lib)
        self.assertEqual(my_lib["games"], [])

        # HTTP 403 collection:view falls back to verified seed metadata for collection 8552871
        picks = lib.cmd_itch_picks({})
        self.assertTrue(picks["ok"], picks)
        ids = {g["itch_id"] for g in picks["collections"][0]["games"]}
        self.assertIn(1110109, ids)  # Varooom 3D
        self.assertIn(415749, ids)   # Micro Mages
        for game in picks["collections"][0]["games"]:
            path = game["cover_path"]
            self.assertTrue(os.path.isfile(path), game["title"])
            self.assertEqual(path, lib._existing_itch_cover(game["itch_id"]))
            if game["cover_url"].endswith(".gif"):
                self.assertTrue(path.endswith(".gif"))

    def test_owned_keys_pagination_and_no_download_key_on_disk(self):
        self.fake_itch.ignore_game_ids_and_paginate = True
        self.fake_itch.owned_paid = True
        cache_path = os.path.join(self.tmp, "itch-meta.json")
        client = itch.ItchClient(api_base=self.fake_itch.base, web_base=self.fake_itch.base,
                                 allow_private=True, cache_path=cache_path)
        dkey = client.find_download_key(self.fake_itch.valid_token, 415749)
        self.assertEqual(dkey, 7415)
        # Upload metadata cache hashes download_key_id and writes 0600
        uploads = client.list_game_uploads(415749, token=self.fake_itch.valid_token, download_key_id=dkey)
        self.assertEqual(len(uploads), 1)
        self.assertEqual(stat.S_IMODE(os.stat(cache_path).st_mode), 0o600)
        with open(cache_path, "r", encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn("7415", raw)

    def test_classifier_platform_precedence_and_zip_multi_file_handling(self):
        # Windows/macOS/Linux builds with misleading substrings must be rejected
        for up in (
            {"id": 1, "filename": "Spiderweb_win64.zip", "p_windows": True, "storage": "hosted"},
            {"id": 2, "filename": "I-Love-You-win.zip", "p_windows": True, "storage": "hosted"},
            {"id": 3, "filename": "mygame-linux-x86_64.zip", "p_linux": True, "storage": "hosted"},
            {"id": 4, "filename": "genesis-game.md", "storage": "hosted"},
        ):
            with self.subTest(fn=up["filename"]):
                c = itch.classify_upload(up, allow_web=True)
                self.assertFalse(c["playable"], c)

        # Dual .gb + .gbc zip + README/CHANGELOG.md installs cleanly (prefers .gbc, ignores .md)
        dual_zip = _zip_bytes({
            "CHANGELOG.md": b"# changes",
            "game.gb": b"DMG_ROM" * 64,
            "game.gbc": b"CGB_ROM" * 64,
        })
        self.r2.blobs["dual-gb.zip"] = (dual_zip, '"dual-v1"')
        self.fake_itch.games[106] = {
            "id": 106, "title": "Dual GB", "url": "https://gbdev.itch.io/dual-gb",
            "short_text": "DMG + CGB", "min_price": 0,
            "user": {"id": 12, "username": "gbdev", "display_name": "GB Dev"},
        }
        self.fake_itch.uploads[106] = [
            {"id": 1006, "filename": "dual-gb-gbc.zip", "size": len(dual_zip), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[1006] = "dual-gb.zip"
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])
        res = lib.cmd_itch_add({"game_id": 106})
        self.assertTrue(res["ok"], res)
        deadline = time.monotonic() + 15.0
        rec = None
        while time.monotonic() < deadline:
            with sup.lock:
                if lib.dl is None and lib.games[res["id"]]["state"] != "downloading":
                    rec = dict(lib.games[res["id"]])
                    break
            time.sleep(0.05)
        self.assertEqual(rec["state"], "installed", rec)
        self.assertEqual(rec["adapter"], "libretro-gbc")

    def test_reconcile_preserves_itch_caches_and_recovers_interrupted_update(self):
        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        # Populate itch covers and metadata cache
        picks = lib.cmd_itch_picks({})
        self.assertTrue(picks["ok"])
        cover_file = os.path.join(lib.itch_covers_dir, "itch-101.png")
        meta_cache = os.path.join(lib.caches_root, "itch-meta.json")
        self.assertTrue(os.path.isfile(cover_file))
        self.assertTrue(os.path.isfile(meta_cache))

        # Spoofed client hint min_price=0 must NOT bypass paid game 415749
        spoof = lib.cmd_itch_add({
            "game_id": 415749,
            "game": {"id": 415749, "title": "Spoof", "url": "https://morphcat.itch.io/micromages", "min_price": 0},
        })
        self.assertFalse(spoof["ok"])
        self.assertEqual(spoof["error"], "purchase_required")

        # Install game 101
        r1 = lib.cmd_itch_add({"game_id": 101})
        self.assertTrue(r1["ok"], r1)
        gid = r1["id"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            with sup.lock:
                if lib.dl is None and lib.games[gid]["state"] == "installed":
                    break
            time.sleep(0.05)
        self.assertEqual(lib.games[gid]["state"], "installed")

        # Running game cannot be updated, and record source/update_available remain untouched
        lib.games[gid]["update_available"] = {"upload_id": 1001, "build_id": 99}
        old_src = dict(lib.games[gid]["source"])
        sup.running_game_id = lambda: gid
        r_run = lib.cmd_update_game({"id": gid})
        self.assertFalse(r_run["ok"])
        self.assertEqual(r_run["error"], "running")
        r_add_upd = lib.cmd_itch_add({"game_id": 101, "update": True})
        self.assertTrue(r_add_upd["ok"])
        self.assertFalse(r_add_upd["started"])
        self.assertEqual(r_add_upd["not_started"], "running")
        self.assertEqual(lib.games[gid]["source"], old_src)
        self.assertEqual(lib.games[gid]["update_available"]["build_id"], 99)
        sup.running_game_id = lambda: None

        # Simulate crash between os.rename(root, .root-old-*) and os.rename(root.part, root)
        backup = os.path.join(lib.dir(gid), ".root-old-12345")
        os.rename(lib.cart(gid), backup)
        lib.reconcile()
        # Old tree restored AND itch-covers + itch-meta.json survived reconcile_caches!
        self.assertTrue(os.path.isdir(lib.cart(gid)))
        self.assertFalse(os.path.exists(backup))
        self.assertEqual(lib.games[gid]["state"], "installed")
        self.assertTrue(os.path.isfile(cover_file))
        self.assertTrue(os.path.isfile(meta_cache))

    def test_auth_manager_cancel_prevents_token_save(self):
        client = itch.ItchClient(api_base=self.fake_itch.base, web_base=self.fake_itch.base,
                                 client_id="cid_test", allow_private=True)
        acct_store = itch.AccountStore(os.path.join(self.tmp, "accounts-cancel"))
        events = []
        auth = itch.AuthManager(client, acct_store, on_event=events.append)
        # Slow poll that approves while cancelled
        orig_poll = client.poll_device_auth
        entered = threading.Event()
        release = threading.Event()

        def slow_poll(sess):
            entered.set()
            release.wait(2.0)
            return {"status": "approved", "code": "auth_code_ok"}

        client.poll_device_auth = slow_poll
        try:
            auth.start_device("default")
            self.assertTrue(entered.wait(3.0))
            auth.cancel()
            release.set()
            time.sleep(0.2)
            self.assertFalse(acct_store.public_status("default")["linked"])
            self.assertFalse(any(e.get("state") == "authorized" for e in events))
        finally:
            client.poll_device_auth = orig_poll

    def test_couchmix_web_percent_decoding_sigpipe_and_concurrency(self):
        src = os.path.join(CONSOLE, "runner", "runtimes", "couchmix_web.c")
        bin_path = os.path.join(self.tmp, "couchmix-web-conc")
        comp = subprocess.run(
            ["gcc", "-O2", "-Wall", "-Wextra", "-pthread", src, "-o", bin_path],
            capture_output=True, text=True,
        )
        self.assertEqual(comp.returncode, 0, comp.stderr)

        web_root = os.path.join(self.tmp, "webroot-conc")
        os.makedirs(os.path.join(web_root, "sub"))
        with open(os.path.join(web_root, "sub", "index.html"), "wb") as f:
            f.write(b"<!doctype html><h1>sub</h1>")
        with open(os.path.join(web_root, "My Level.txt"), "wb") as f:
            f.write(b"level-data")
        with open(os.path.join(web_root, "big.bin"), "wb") as f:
            f.write(b"X" * (2 * 1024 * 1024))

        proc = subprocess.Popen(
            [bin_path, "--root", web_root, "--entry", "sub/index.html", "--serve-once"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            line = proc.stdout.readline().strip()
            self.assertTrue(line.startswith("PORT="), line)
            port = int(line.split("=", 1)[1])

            # 1) Percent-encoded spaces work (%20) and %2e%2e traversal is rejected
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/My%20Level.txt", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read(), b"level-data")
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET /%2e%2e/etc/passwd HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                self.assertTrue(s.recv(64).startswith(b"HTTP/1.1 403 "))

            # 2) Idle socket does NOT block a second concurrent request
            idle = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/sub/index.html", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.read(), b"<!doctype html><h1>sub</h1>")
            finally:
                idle.close()

            # 3) Abrupt client disconnect during a 2 MiB response does NOT kill server with SIGPIPE
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET /big.bin HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                s.recv(64)
            # Server must still answer cleanly afterwards
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/My%20Level.txt", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read(), b"level-data")
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_astra_review_regressions_caches_pagination_auth_and_wrapping(self):
        # 1) Legacy v1 itch-meta.json (0644, raw download_key_id) is discarded & recreated as v2 0600
        legacy_path = os.path.join(self.tmp, "legacy-meta.json")
        with open(legacy_path, "w", encoding="utf-8") as f:
            json.dump({"owned:abc": {"at": time.time(), "value": [{"id": 7415}]},
                       "uploads:1:7415": {"at": time.time(), "value": []}}, f)
        os.chmod(legacy_path, 0o644)
        mc = itch.MetadataCache(legacy_path)
        self.assertIsNone(mc.get("owned:abc", 9999)[0])
        self.assertEqual(stat.S_IMODE(os.stat(legacy_path).st_mode), 0o600)
        with open(legacy_path, "r", encoding="utf-8") as f:
            rebuilt = json.load(f)
        self.assertEqual(rebuilt.get("version"), 2)
        self.assertEqual(rebuilt.get("entries"), {})

        # 2) list_all_owned_keys continues past short non-empty pages (per itch.io API docs)
        client = itch.ItchClient(api_base=self.fake_itch.base, web_base=self.fake_itch.base,
                                 allow_private=True, cache_path=legacy_path)
        pages = {
            1: [{"id": 1, "game_id": 10}, {"id": 2, "game_id": 20}],
            2: [{"id": 3, "game_id": 30}],
            3: [],
        }
        orig_list = client.list_owned_keys
        client.list_owned_keys = lambda tok, *, page=1, per_page=100, force=False, **kw: list(pages.get(page, []))
        try:
            all_k = client.list_all_owned_keys("tok_a", per_page=100, force=True)
            self.assertEqual([k["id"] for k in all_k], [1, 2, 3])
        finally:
            client.list_owned_keys = orig_list

        # 3) Cancelling during device startup (before _active exists) aborts startup cleanly
        acct_store = itch.AccountStore(os.path.join(self.tmp, "accounts-starting"))
        events = []
        auth = itch.AuthManager(client, acct_store, on_event=events.append)
        entered = threading.Event()
        release = threading.Event()
        orig_start = client.start_device_auth

        def slow_start(**kw):
            entered.set()
            release.wait(3.0)
            return orig_start(**kw)

        client.start_device_auth = slow_start
        err_box = []
        try:
            t = threading.Thread(target=lambda: err_box.append(
                self._capture_err(lambda: auth.start_device("default", client_id="cid"))))
            t.start()
            self.assertTrue(entered.wait(3.0))
            c_res = auth.cancel()
            self.assertTrue(c_res["cancelled"])
            release.set()
            t.join(timeout=3.0)
            self.assertEqual(err_box[0], "cancelled")
            self.assertEqual(auth.state("default")["state"], "idle")
        finally:
            client.start_device_auth = orig_start

        # 4) Curation entry for libretro-gba must NOT mark a web-html5 upload as verified
        entry = {"adapter": "libretro-gba", "verified": True, "keymap": "arrows-zx"}
        web_summary = {"itch_id": 104, "adapter": "web-html5", "upload_filename": "game-html.zip",
                       "needs_gamepad_warning": True}
        res_cur = curation.apply_curation(web_summary, entry)
        self.assertFalse(res_cur.get("verified"))
        self.assertTrue(res_cur["needs_gamepad_warning"])

        # 5) HTML5 zip with a PWA manifest.json installs as couchmix-web (not misrouted to .cmx),
        #    and a ZIP-wrapped .love without main.lua is rejected!
        pwa_zip = _zip_bytes({
            "index.html": b"<!doctype html><h1>pwa</h1>",
            "manifest.json": b'{"name":"My PWA","display":"standalone"}',
        })
        bad_love_inner = _zip_bytes({"readme.txt": b"no main lua"})
        wrapped_bad_love = _zip_bytes({"broken.love": bad_love_inner})
        self.r2.blobs["pwa-web.zip"] = (pwa_zip, '"pwa-v1"')
        self.r2.blobs["wrapped-bad-love.zip"] = (wrapped_bad_love, '"badlove-v1"')
        self.fake_itch.games[107] = {
            "id": 107, "title": "PWA Web Game", "url": "https://pwadev.itch.io/pwa-game",
            "short_text": "Has PWA manifest.json", "min_price": 0,
            "user": {"id": 17, "username": "pwadev", "display_name": "PWA Dev"},
        }
        self.fake_itch.uploads[107] = [
            {"id": 1007, "filename": "pwa-web.zip", "type": "html", "size": len(pwa_zip), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[1007] = "pwa-web.zip"
        self.fake_itch.games[108] = {
            "id": 108, "title": "Broken Wrapped Love", "url": "https://lovedev.itch.io/bad-love",
            "short_text": "Wrapped .love missing main.lua", "min_price": 0,
            "user": {"id": 18, "username": "lovedev", "display_name": "Love Dev"},
        }
        self.fake_itch.uploads[108] = [
            {"id": 1008, "filename": "bad-love.zip", "size": len(wrapped_bad_love), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[1008] = "wrapped-bad-love.zip"

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        def wait_done(gid):
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                with sup.lock:
                    if lib.dl is None and lib.games[gid]["state"] != "downloading":
                        return dict(lib.games[gid])
                time.sleep(0.05)
            self.fail(f"timed out waiting for {gid}")

        r_pwa = lib.cmd_itch_add({"game_id": 107, "allow_web": True})
        self.assertTrue(r_pwa["ok"], r_pwa)
        rec_pwa = wait_done(r_pwa["id"])
        self.assertEqual(rec_pwa["state"], "installed", rec_pwa)
        self.assertEqual(rec_pwa["runtime"], "couchmix-web")

        r_bad_love = lib.cmd_itch_add({"game_id": 108})
        self.assertTrue(r_bad_love["ok"], r_bad_love)
        rec_bad = wait_done(r_bad_love["id"])
        self.assertEqual(rec_bad["state"], "unplayable", rec_bad)

        # 6) Uninstalled itch game no longer shows as installed in _installed_itch_ids,
        #    and delayed update for a removed game returns no_such_game instead of recreating it.
        pwa_gid = r_pwa["id"]
        self.assertIn(107, lib._installed_itch_ids())
        lib.cmd_uninstall({"id": pwa_gid})
        self.assertNotIn(107, lib._installed_itch_ids())
        lib.cmd_remove({"id": pwa_gid})
        r_ghost = lib.cmd_itch_add({"game_id": 107, "update": True, "allow_web": True})
        self.assertFalse(r_ghost["ok"])
        self.assertEqual(r_ghost["error"], "no_such_game")
        self.assertNotIn(pwa_gid, lib.games)

        # 7) Recovery after post-swap crash (root has new tree, installed.json.new + .root-old-* exist)
        r_gba = lib.cmd_itch_add({"game_id": 101})
        gba_gid = r_gba["id"]
        rec_gba = wait_done(gba_gid)
        self.assertEqual(rec_gba["state"], "installed")
        with open(lib.installed_path(gba_gid), "r", encoding="utf-8") as f:
            inst_data = json.load(f)
        inst_new_data = {**inst_data, "sha256": "b" * 64}
        with open(lib.installed_path(gba_gid) + ".new", "w", encoding="utf-8") as f:
            json.dump(inst_new_data, f)
        os.makedirs(os.path.join(lib.dir(gba_gid), ".root-old-999"), exist_ok=True)
        lib.reconcile()
        self.assertEqual(lib.installed_info(gba_gid)["sha256"], "b" * 64)
        self.assertFalse(os.path.exists(lib.installed_path(gba_gid) + ".new"))
        self.assertFalse(os.path.exists(os.path.join(lib.dir(gba_gid), ".root-old-999")))

    def test_direct_and_zip_wrapped_cmx_uploads_install_cleanly(self):
        cmx_bytes = make_cmx()
        wrapped_cmx = _zip_bytes({"inner-game.cmx": cmx_bytes})
        self.r2.blobs["direct-game.cmx"] = (cmx_bytes, '"cmx-direct-v1"')
        self.r2.blobs["wrapped-game.cmx.zip"] = (wrapped_cmx, '"cmx-wrap-v1"')
        self.r2.blobs["release-cmx.zip"] = (wrapped_cmx, '"cmx-generic-v1"')

        cases = [
            (201, 2101, "direct-game.cmx", "direct-game.cmx"),
            (202, 2102, "wrapped-game.cmx.zip", "wrapped-game.cmx.zip"),
            (203, 2103, "release-cmx.zip", "release-cmx.zip"),
        ]
        for game_id, upload_id, filename, blob_key in cases:
            self.fake_itch.games[game_id] = {
                "id": game_id, "title": f"CMX {game_id}", "url": f"https://dev.itch.io/cmx-{game_id}",
                "short_text": "Native Couchmix cart", "min_price": 0,
                "user": {"id": 20, "username": "cmxdev", "display_name": "CMX Dev"},
            }
            self.fake_itch.uploads[game_id] = [
                {"id": upload_id, "filename": filename, "size": len(self.r2.blobs[blob_key][0]), "storage": "hosted"},
            ]
            self.fake_itch.upload_blob_key[upload_id] = blob_key

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        for game_id, _upload_id, filename, _blob_key in cases:
            with self.subTest(game_id=game_id, filename=filename):
                res = lib.cmd_itch_add({"game_id": game_id})
                self.assertTrue(res["ok"], res)
                self.assertTrue(res["started"], res)
                deadline = time.monotonic() + 15.0
                rec = None
                while time.monotonic() < deadline:
                    with sup.lock:
                        if lib.dl is None and lib.games[res["id"]]["state"] != "downloading":
                            rec = dict(lib.games[res["id"]])
                            break
                    time.sleep(0.05)
                self.assertIsNotNone(rec)
                self.assertEqual(rec["state"], "installed", rec)
                self.assertEqual(rec["runtime"], "couchmix-1")
                self.assertTrue(os.path.isfile(os.path.join(lib.cart(res["id"]), "bin", "game")))
                self.assertIsNone(lib.check_installed(res["id"]))

    def test_inspection_pending_ambiguous_zip_returns_retryable_network_error(self):
        game_id = 204
        ambig_zip = _zip_bytes({"one.nes": b"NES\x1a" + b"\x00" * 64, "two.nes": b"NES\x1a" + b"\x01" * 64})
        self.r2.blobs["ambiguous.zip"] = (ambig_zip, '"ambig-v1"')
        self.fake_itch.games[game_id] = {
            "id": game_id, "title": "Ambiguous Pack", "url": "https://dev.itch.io/ambiguous-pack",
            "short_text": "Two ROMs in one ZIP", "min_price": 0,
            "user": {"id": 21, "username": "dev", "display_name": "Dev"},
        }
        self.fake_itch.uploads[game_id] = [
            {"id": 2104, "filename": "ambiguous.zip", "size": len(ambig_zip), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[2104] = "ambiguous.zip"

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        class _FailingOpener:
            def open(self, *_a, **_kw):
                raise OSError("temporary network outage")

        # Simulate transient network failure during archive inspection only.
        orig_opener = lib.itch_client._opener
        real_inspector = lib.itch_client.archive_inspector

        def failing_inspector(token, download_key_id=None):
            inner = real_inspector(token, download_key_id)
            def wrapped(item):
                with patch.object(lib.itch_client, "_opener", return_value=_FailingOpener()):
                    return inner(item)
            return wrapped

        with patch.object(lib.itch_client, "archive_inspector", side_effect=failing_inspector):
            res = lib.cmd_itch_add({"game_id": game_id})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "network_error")
        gid = urls.game_id(urls.itch_uri(game_id))
        self.assertNotIn(gid, lib.games)

        # Once connectivity returns, retry inspects cleanly and offers version selection instead of failing.
        retry = lib.cmd_itch_add({"game_id": game_id})
        self.assertFalse(retry["ok"])
        self.assertEqual(retry["error"], "choose_version")
        self.assertEqual([v["filename"] for v in retry["versions"]], ["one.nes", "two.nes"])
        self.assertEqual(lib.itch_client._opener, orig_opener)

    def test_archive_inspector_caches_refused_and_full_bad_zip_but_not_truncated_range(self):
        # 1) Symlink-poisoned ZIP triggers validate.Refused and is cached as unsupported without re-fetching.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("game.nes", b"NES\x1a" + b"\x00" * 64)
            zi = zipfile.ZipInfo("escape.txt")
            zi.create_system = 3
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(zi, "/etc/passwd")
        symlink_zip = buf.getvalue()
        self.r2.blobs["symlink-rom.zip"] = (symlink_zip, '"sym-v1"')
        self.fake_itch.upload_blob_key[2105] = "symlink-rom.zip"

        client = itch.ItchClient(api_base=self.fake_itch.base, web_base=self.fake_itch.base,
                                 allow_private=True, cache_path=os.path.join(self.tmp, "inspect-cache.json"))
        upload = {"id": 2105, "filename": "symlink-rom.zip", "size": len(symlink_zip), "storage": "hosted"}
        item = itch.classify_upload(upload, allow_web=True)
        before = len(self.r2.seen_requests)
        inspector = client.archive_inspector(self.fake_itch.valid_token, None)
        first = inspector(item)
        self.assertEqual(first, {"format": "unsupported", "members": [], "web": False})
        after_first = len(self.r2.seen_requests)
        self.assertEqual(after_first, before + 1)

        second = client.archive_inspector(self.fake_itch.valid_token, None)(item)
        self.assertEqual(second, {"format": "unsupported", "members": [], "web": False})
        self.assertEqual(len(self.r2.seen_requests), after_first)

        best, classified = itch.select_best_upload(
            [upload], allow_web=True, inspect_archive=client.archive_inspector(self.fake_itch.valid_token, None))
        self.assertIsNone(best)
        self.assertFalse(classified[0]["playable"])
        self.assertFalse(classified[0].get("inspection_pending"))
        self.assertEqual(len(self.r2.seen_requests), after_first)

        # 2) Non-ZIP response with HTTP 200 full body is cached as unsupported; truncated 206 returns uncached None.
        class _FakeResp:
            def __init__(self, status, body, headers=None):
                self.status = status
                self._body = body
                self.headers = headers or {}

            def read(self, n=-1):
                return self._body if n < 0 else self._body[:n]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        calls = {"200": 0, "206": 0}
        bad_200_item = itch.classify_upload({"id": 2106, "filename": "not-a-zip.zip", "size": 16}, allow_web=True)
        trunc_206_item = itch.classify_upload({"id": 2107, "filename": "huge-cd.zip", "size": 300000}, allow_web=True)

        class _Opener200:
            def open(self, *_a, **_kw):
                calls["200"] += 1
                return _FakeResp(200, b"not actually a zip")

        with patch.object(client, "_opener", return_value=_Opener200()):
            self.assertEqual(client.archive_inspector(self.fake_itch.valid_token, None)(bad_200_item),
                             {"format": "unsupported", "members": [], "web": False})
            self.assertEqual(client.archive_inspector(self.fake_itch.valid_token, None)(bad_200_item),
                             {"format": "unsupported", "members": [], "web": False})
        self.assertEqual(calls["200"], 1)

        total = 300000
        limit = 128 * 1024
        start = total - limit

        class _OpenerTrunc206:
            def open(self, *_a, **_kw):
                calls["206"] += 1
                return _FakeResp(206, b"X" * limit, {"Content-Range": f"bytes {start}-{total - 1}/{total}"})

        with patch.object(client, "_opener", return_value=_OpenerTrunc206()):
            self.assertIsNone(client.archive_inspector(self.fake_itch.valid_token, None)(trunc_206_item))
            self.assertIsNone(client.archive_inspector(self.fake_itch.valid_token, None)(trunc_206_item))
        self.assertEqual(calls["206"], 2)

    def test_check_updates_inspects_replaced_system_named_wrapped_zip(self):
        game_id = 208
        v1_zip = _zip_bytes({"game.nes": b"NES\x1a" + b"\x00" * 64})
        broken_v2_zip = _zip_bytes({"README.txt": b"Oops, no ROM inside!"})
        good_v2_zip = _zip_bytes({"game_v2.nes": b"NES\x1a" + b"\x02" * 64})
        self.r2.blobs["game-v1-nes.zip"] = (v1_zip, '"gn-v1"')
        self.r2.blobs["game-nes.zip"] = (broken_v2_zip, '"gn-bad"')
        self.r2.blobs["game-v2-nes.zip"] = (good_v2_zip, '"gn-v2"')

        self.fake_itch.games[game_id] = {
            "id": game_id, "title": "NES Quest", "url": "https://dev.itch.io/nes-quest",
            "short_text": "NES homebrew", "min_price": 0,
            "user": {"id": 22, "username": "nesdev", "display_name": "NES Dev"},
        }
        self.fake_itch.uploads[game_id] = [
            {"id": 2108, "filename": "game-v1-nes.zip", "size": len(v1_zip), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[2108] = "game-v1-nes.zip"
        self.fake_itch.upload_blob_key[2109] = "game-nes.zip"
        self.fake_itch.upload_blob_key[2110] = "game-v2-nes.zip"

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        res = lib.cmd_itch_add({"game_id": game_id})
        self.assertTrue(res["ok"], res)
        gid = res["id"]
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            with sup.lock:
                if lib.dl is None and lib.games[gid]["state"] == "installed":
                    break
            time.sleep(0.05)
        self.assertEqual(lib.games[gid]["state"], "installed")

        # Replace installed upload with a system-named wrapped_zip (`game-nes.zip`) that lacks a ROM.
        self.fake_itch.uploads[game_id] = [
            {"id": 2109, "filename": "game-nes.zip", "size": len(broken_v2_zip), "storage": "hosted"},
        ]
        before_r2 = len(self.r2.seen_requests)
        upd_bad = lib.cmd_itch_check_updates({"id": gid})
        self.assertTrue(upd_bad["ok"], upd_bad)
        self.assertEqual(upd_bad["updates"], [])
        self.assertIsNone(lib.games[gid]["update_available"])
        self.assertTrue(any("/game-nes.zip" in path for _, path, _ in self.r2.seen_requests[before_r2:]))

        # Add a real playable system-named wrapped_zip alongside the broken one -> picks the real one.
        self.fake_itch.uploads[game_id] = [
            {"id": 2109, "filename": "game-nes.zip", "size": len(broken_v2_zip), "storage": "hosted"},
            {"id": 2110, "filename": "game-v2-nes.zip", "size": len(good_v2_zip), "storage": "hosted"},
        ]
        upd_good = lib.cmd_itch_check_updates({"id": gid})
        self.assertTrue(upd_good["ok"], upd_good)
        self.assertEqual(len(upd_good["updates"]), 1)
        self.assertEqual(upd_good["updates"][0]["upload_id"], 2110)

    def test_curated_browser_version_option_clears_gamepad_warning(self):
        game_id = 209
        multi_zip = _zip_bytes({
            "one.nes": b"NES\x1a" + b"\x00" * 32,
            "two.nes": b"NES\x1a" + b"\x01" * 32,
            "index.html": b"<!doctype html><html></html>",
        })
        self.r2.blobs["multi-curated.zip"] = (multi_zip, '"mc-v1"')
        self.fake_itch.games[game_id] = {
            "id": game_id, "title": "Curated Hybrid", "url": "https://dev.itch.io/curated-hybrid",
            "short_text": "Plain archive without input metadata", "min_price": 0,
            "user": {"id": 23, "username": "dev", "display_name": "Dev"},
        }
        self.fake_itch.uploads[game_id] = [
            {"id": 2112, "filename": "multi-curated.zip", "size": len(multi_zip), "storage": "hosted"},
        ]
        self.fake_itch.upload_blob_key[2112] = "multi-curated.zip"

        sup = DummySupervisor(self.tmp, self.fake_itch.base, allow_web=True)
        lib = store.Library(sup)
        lib.reconcile()
        self.assertTrue(lib.cmd_itch_auth_start({"method": "api_key", "api_key": self.fake_itch.valid_token})["ok"])

        # Without curation, browser option warns about gamepad support.
        info_plain = lib.cmd_itch_game_info({"game_id": game_id})
        self.assertEqual([v["filename"] for v in info_plain["game"]["versions"]],
                         ["one.nes", "two.nes", "multi-curated.zip"])
        self.assertTrue(info_plain["game"]["versions"][-1]["needs_gamepad_warning"])

        # Non-matching adapter, non-matching filename, or unverified entry keeps the warning.
        for non_match in (
            {"adapter": "libretro-nes", "verified": True},
            {"adapter": "web-html5", "upload_match": "other.zip", "verified": True},
            {"adapter": "web-html5", "upload_match": "multi-curated.zip", "verified": False},
        ):
            opts = itch.version_options(info_plain["uploads"], curated=non_match)
            self.assertTrue(opts[-1]["needs_gamepad_warning"], non_match)

        # Direct standalone web-html5 upload also clears warning in version_options when curated matches.
        web_classified = [itch.classify_upload({"id": 2111, "filename": "bundle.zip", "type": "html"}, allow_web=True)]
        self.assertTrue(itch.version_options(web_classified)[0]["needs_gamepad_warning"])
        self.assertFalse(itch.version_options(
            web_classified, curated={"adapter": "web-html5", "upload_match": "bundle.zip", "verified": True}
        )[0]["needs_gamepad_warning"])

        # Matching verified web-html5 curation clears the warning on both game_info and choose_version prompt.
        lib.itch_curation[game_id] = {
            "itch_id": game_id, "adapter": "web-html5", "upload_match": "multi-curated.zip",
            "keymap": "arrows-zx", "verified": True,
        }
        info_curated = lib.cmd_itch_game_info({"game_id": game_id})
        self.assertEqual(info_curated["game"]["versions"][-1]["filename"], "multi-curated.zip")
        self.assertFalse(info_curated["game"]["versions"][-1]["needs_gamepad_warning"])
        prompt = lib.cmd_itch_add({"game_id": game_id})
        self.assertEqual(prompt["error"], "choose_version")
        self.assertFalse(prompt["versions"][-1]["needs_gamepad_warning"])

    @staticmethod
    def _capture_err(fn):
        try:
            fn()
            return None
        except itch.ItchError as e:
            return e.code


if __name__ == "__main__":
    unittest.main()
