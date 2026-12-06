"""Unit tests for console/library/link_drop.py (temporary Wi-Fi QR link & .cmx upload server)."""
import hashlib
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

from library import link_drop  # noqa: E402
from test_library_kit import DEFAULT_MANIFEST, cart  # noqa: E402


class LinkDropServerTests(unittest.TestCase):
    def tearDown(self):
        for srv in getattr(self, "_srvs", ()):
            srv.stop()

    def make_server(self, **kw):
        self._srvs = getattr(self, "_srvs", [])
        defaults = dict(bind_host="127.0.0.1", advertise_host="127.0.0.1", idle_timeout_s=60.0)
        defaults.update(kw)
        srv = link_drop.LinkDropServer(**defaults)
        self._srvs.append(srv)
        return srv

    def test_start_page_submit_and_stop(self):
        received = []
        changes = []

        def on_link(raw_url):
            received.append(raw_url)
            if raw_url.startswith("http"):
                return {"ok": True, "id": "abc123", "name": "Blocks", "duplicate": False}
            return {"ok": False, "error": "bad_url", "detail": "Use http:// or https://"}

        srv = self.make_server(on_link=on_link, on_change=changes.append)
        st = srv.start()
        self.assertTrue(st["active"])
        self.assertTrue(st["url"].startswith(f"http://127.0.0.1:{srv.port}/"))

        # GET mobile page
        with urllib.request.urlopen(st["url"], timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn('inputmode="url"', body)
            self.assertIn('catalog.json', body)
            self.assertIn(".cmx.json", body)
            self.assertNotIn("follow-catalog", body)

        # POST valid link via JSON
        req = urllib.request.Request(
            st["url"] + "/submit",
            data=json.dumps({"url": "https://example.com/blocks.cmx.json"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["id"], "abc123")

        # POST invalid link via JSON
        req2 = urllib.request.Request(
            st["url"] + "/submit",
            data=json.dumps({"url": "ftp://bad"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req2, timeout=3)
        self.assertEqual(cm.exception.code, 400)
        cm.exception.close()

        self.assertEqual(received, ["https://example.com/blocks.cmx.json", "ftp://bad"])

        # GET status
        with urllib.request.urlopen(st["url"] + "/status", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(data["ok"])
            self.assertEqual(len(data["links"]), 2)
            self.assertEqual(data["links"][0]["tone"], "ok")
            self.assertEqual(data["links"][1]["tone"], "bad")

        self.assertTrue(srv.stop())
        self.assertFalse(srv.active)

    def test_auth_token_required_and_opaque_403(self):
        srv = self.make_server()
        srv.start()
        for path in ("/", "/wrong-token", "/wrong-token/status", "/wrong-token/assets/room-menu.jpg"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            conn.close()
            self.assertEqual(resp.status, 403)
            self.assertNotIn(srv.token, body)

    def test_scene_theme_and_static_assets(self):
        srv = self.make_server(scene="golden-hour")
        st = srv.start()
        with urllib.request.urlopen(st["url"], timeout=3) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('data-scene="golden-hour"', html)
        self.assertIn("#F4F4F1", html)
        self.assertIn("#FFD2A8", html)
        self.assertIn(f"/{srv.token}/assets/room-menu.jpg", html)
        self.assertIn(f"/{srv.token}/assets/Figtree-Bold.ttf", html)

        with urllib.request.urlopen(st["url"] + "/status", timeout=3) as resp:
            status = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(status["scene"], "golden-hour")

        with urllib.request.urlopen(st["url"] + "/assets/room-menu.jpg", timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), "image/jpeg")
            jpg = resp.read()
        self.assertTrue(jpg.startswith(b"\xff\xd8"))

        with urllib.request.urlopen(st["url"] + "/assets/Figtree-Bold.ttf", timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), "font/ttf")
            self.assertGreater(len(resp.read()), 1024)

        for bad in ("/assets/unknown.png", "/assets/../../etc/passwd", "/assets/room-menu.jpg/extra"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", f"/{srv.token}{bad}")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 404, bad)

        srv_night = self.make_server(scene="late-night")
        st_night = srv_night.start()
        with urllib.request.urlopen(st_night["url"], timeout=3) as resp:
            night_html = resp.read().decode("utf-8")
        self.assertIn('data-scene="late-night"', night_html)
        self.assertIn("#121316", night_html)
        self.assertIn("#38F2DE", night_html)

        srv_invalid = self.make_server(scene="not-a-scene")
        self.assertIn(srv_invalid.scene, link_drop.ROOM_SCENES)

        with tempfile.TemporaryDirectory(prefix="couchmix-no-assets-") as empty_dir:
            srv_no_assets = self.make_server(scene="midday", assets_dir=empty_dir)
            st_na = srv_no_assets.start()
            with urllib.request.urlopen(st_na["url"], timeout=3) as resp:
                na_html = resp.read().decode("utf-8")
            self.assertNotIn("/assets/room-menu.jpg", na_html)
            self.assertNotIn("@font-face", na_html)
            conn = http.client.HTTPConnection("127.0.0.1", srv_no_assets.port, timeout=3)
            conn.request("GET", f"/{srv_no_assets.token}/assets/room-menu.jpg")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self.assertEqual(resp.status, 404)

    def test_accept_repo_shorthand_and_explicit_catalog(self):
        received = []

        def submit(url, *, kind=None):
            received.append((url, kind))
            return {"ok": True, "id": "abc", "catalog": {"name": "Favorites"}}

        srv = self.make_server(on_link=submit)
        base = srv.start()["url"]
        for data in [{"url": "studio/game"}, {"url": "https://studio.example/picks", "kind": "catalog"}]:
            req = urllib.request.Request(base + "/submit", data=json.dumps(data).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as response:
                self.assertTrue(json.load(response)["ok"])
        self.assertEqual(received, [("studio/game", None), ("https://studio.example/picks", "catalog")])
        self.assertEqual(srv.status()["links"][-1]["status"], "Following catalog")
        self.assertEqual(srv.status()["links"][-1]["title"], "Favorites")

        # update_link_by_gid updates matching session entries (e.g. when a link promotes to a catalog).
        self.assertTrue(srv.update_link_by_gid("abc", new_gid="cat1", title="Studio Picks",
                                               status="Following catalog", tone="ok", final=True))
        self.assertEqual(srv.status()["links"][-1]["id"], "cat1")
        self.assertEqual(srv.status()["links"][-1]["title"], "Studio Picks")

    def test_payload_size_cap_413(self):
        srv = self.make_server()
        st = srv.start()
        req = urllib.request.Request(
            st["url"] + "/submit",
            data=b"x" * (link_drop.MAX_BODY_BYTES + 100),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=3)
        self.assertEqual(cm.exception.code, 413)
        cm.exception.close()

    def test_connection_cap_returns_503(self):
        srv = self.make_server(max_connections=2)
        srv.start()
        held = []
        try:
            for _ in range(2):
                s = socket.create_connection(("127.0.0.1", srv.port), timeout=2)
                held.append(s)
            deadline = time.monotonic() + 2.0
            while len(srv._active_sockets) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(srv._active_sockets), 2)

            extra = socket.create_connection(("127.0.0.1", srv.port), timeout=2)
            extra.settimeout(2.0)
            resp = extra.recv(4096)
            extra.close()
            self.assertIn(b"503 Service Unavailable", resp)
        finally:
            for s in held:
                s.close()

    def test_idle_timeout_auto_stops(self):
        events = []
        srv = self.make_server(idle_timeout_s=0.3, on_change=events.append)
        srv.start()
        deadline = time.monotonic() + 3.0
        while (srv.active or not events or events[-1]["active"]) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(srv.active)
        self.assertFalse(events[-1]["active"])


class LinkDropUploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="couchmix-linkdrop-up-")
        self.staging = os.path.join(self.tmp, "downloads")
        os.makedirs(self.staging, exist_ok=True)
        self._srvs = []

    def tearDown(self):
        for srv in self._srvs:
            srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_server(self, **kw):
        defaults = dict(
            bind_host="127.0.0.1",
            advertise_host="127.0.0.1",
            idle_timeout_s=60.0,
            staging_dir=self.staging,
            reserve_bytes=0,
        )
        defaults.update(kw)
        srv = link_drop.LinkDropServer(**defaults)
        self._srvs.append(srv)
        return srv

    def post_upload(self, base_url, data, *, content_type="application/octet-stream", filename="game.cmx", extra=None):
        headers = {}
        if content_type is not None:
            headers["Content-Type"] = content_type
        if filename is not None:
            headers["X-Couchmix-Filename"] = filename
        if extra:
            headers.update(extra)
        req = urllib.request.Request(base_url + "/upload", data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = json.loads(e.read().decode("utf-8"))
            e.close()
            return e.code, body

    def test_page_and_status_advertise_uploads(self):
        srv = self.make_server()
        st = srv.start()
        with urllib.request.urlopen(st["url"], timeout=3) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn('id="file-input"', html)
        self.assertIn("/upload", html)
        with urllib.request.urlopen(st["url"] + "/status", timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(data["uploads_enabled"])

        srv_off = self.make_server(staging_dir=None)
        st_off = srv_off.start()
        with urllib.request.urlopen(st_off["url"] + "/status", timeout=3) as resp:
            data_off = json.loads(resp.read().decode("utf-8"))
        self.assertFalse(data_off["uploads_enabled"])
        code, body = self.post_upload(st_off["url"], cart())
        self.assertEqual(code, 503)
        self.assertEqual(body["error"], "uploads_disabled")

    def test_upload_valid_cmx_streams_and_final_status_wins(self):
        blob = cart(manifest={**DEFAULT_MANIFEST, "id": "com.example.upload", "name": "Sky Hop"})
        expected_sha = hashlib.sha256(blob).hexdigest()
        seen = {}

        def preflight(man, size):
            seen["pre"] = (man["id"], size)
            return {"ok": True, "id": "gid1234567890abc", "name": "Sky Hop", "updating": False}

        def complete(gid, staged_path, man, sha, size, entry_id):
            with open(staged_path, "rb") as f:
                seen["staged_bytes"] = f.read()
            os.unlink(staged_path)
            seen["done"] = (gid, man["id"], sha, size, entry_id)
            # Simulate a very fast worker completing before on_upload_complete returns!
            srv.update_link(entry_id, title="Sky Hop", status="Installed", tone="ok", final=True)
            return {"ok": True, "id": gid, "name": "Sky Hop", "status": "Installing..."}

        srv = self.make_server(on_upload_preflight=preflight, on_upload_complete=complete)
        st = srv.start()
        code, res = self.post_upload(st["url"], blob, filename="sky%20hop.cmx")
        self.assertEqual(code, 200, res)
        self.assertTrue(res["ok"])
        self.assertEqual(seen["pre"], ("com.example.upload", len(blob)))
        self.assertEqual(seen["done"][:4], ("gid1234567890abc", "com.example.upload", expected_sha, len(blob)))
        self.assertEqual(seen["staged_bytes"], blob)
        self.assertEqual(os.listdir(self.staging), [])
        # Final status ("Installed") must not have been overwritten by non-final "Installing...".
        links = srv.status()["links"]
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["title"], "Sky Hop")
        self.assertEqual(links[0]["url"], "sky hop.cmx")
        self.assertEqual(links[0]["status"], "Installed")
        self.assertEqual(links[0]["tone"], "ok")

    def test_upload_byte0_fail_fast_rejects_bad_files_and_cleans_up(self):
        pre_called = []
        srv = self.make_server(on_upload_preflight=lambda m, s: pre_called.append(m) or {"ok": True})
        st = srv.start()

        # Non-ZIP garbage (larger than DRAIN_MAX_BYTES to exercise early-close fail-fast too)
        code, body = self.post_upload(st["url"], b"not a zip at all" * 64, filename="photo.png")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "invalid_cart")
        self.assertEqual(pre_called, [])
        self.assertEqual(os.listdir(self.staging), [])

        # Standard ZIP whose first entry is NOT stored manifest.json
        bad_zip_path = os.path.join(self.tmp, "bad.zip")
        with zipfile.ZipFile(bad_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("hello.txt", "world")
        with open(bad_zip_path, "rb") as f:
            bad_zip = f.read()
        code, body = self.post_upload(st["url"], bad_zip, filename="regular.zip")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "invalid_cart")
        self.assertEqual(pre_called, [])
        self.assertEqual(os.listdir(self.staging), [])

    def test_upload_preflight_rejection_and_midstream_abort(self):
        blob = cart(manifest={**DEFAULT_MANIFEST, "id": "com.example.abort", "name": "Abortable"},
                    files=[("assets/big.bin", os.urandom(96 * 1024))])
        aborts = []

        def reject_preflight(man, size):
            return {"ok": False, "status": 409, "error": "rollback", "detail": "Older than installed"}

        srv = self.make_server(on_upload_preflight=reject_preflight, on_upload_abort=aborts.append)
        st = srv.start()
        code, body = self.post_upload(st["url"], blob, filename="old.cmx")
        self.assertEqual(code, 409)
        self.assertEqual(body["error"], "rollback")
        self.assertEqual(aborts, [])
        self.assertEqual(os.listdir(self.staging), [])

        # Now accept preflight, send half the file, and disconnect -> on_upload_abort + temp cleanup.
        reserved = threading.Event()
        aborted = threading.Event()

        def ok_preflight(man, size):
            reserved.set()
            return {"ok": True, "id": "gid-abort", "name": "Abortable"}

        def on_abort(gid):
            aborts.append(gid)
            aborted.set()

        srv2 = self.make_server(on_upload_preflight=ok_preflight, on_upload_abort=on_abort)
        srv2.start()
        sock = socket.create_connection(("127.0.0.1", srv2.port), timeout=3)
        req_head = (
            f"POST /{srv2.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{srv2.port}\r\n"
            f"Content-Type: application/octet-stream\r\n"
            f"Content-Length: {len(blob)}\r\n"
            f"\r\n"
        ).encode("ascii")
        sock.sendall(req_head + blob[:4096])
        self.assertTrue(reserved.wait(3.0))
        sock.close()
        self.assertTrue(aborted.wait(3.0))
        self.assertEqual(aborts, ["gid-abort"])
        self.assertEqual(os.listdir(self.staging), [])

    def test_upload_header_guards_and_expect_100_continue(self):
        blob = cart()
        srv = self.make_server(max_upload_bytes=1024)
        st = srv.start()

        # 403 wrong token
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        conn.request("POST", "/badtoken/upload", body=b"abc",
                     headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(conn.getresponse().status, 403)
        conn.close()

        # 411 missing Content-Length
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
        conn.putrequest("POST", f"/{srv.token}/upload")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 411)
        conn.close()

        # 413 exceeds max_upload_bytes
        code, body = self.post_upload(st["url"], b"x" * 2048)
        self.assertEqual(code, 413)
        self.assertEqual(body["error"], "payload_too_large")

        # 415 wrong Content-Type
        code, body = self.post_upload(st["url"], b"x" * 32, content_type="text/plain")
        self.assertEqual(code, 415)
        self.assertEqual(body["error"], "unsupported_media_type")

        # 400 empty body
        code, body = self.post_upload(st["url"], b"")
        self.assertEqual(code, 400)
        self.assertEqual(body["error"], "empty")

        # Expect: 100-continue with oversize file rejected before sending body
        s = socket.create_connection(("127.0.0.1", srv.port), timeout=3)
        s.sendall((
            f"POST /{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{srv.port}\r\n"
            f"Content-Type: application/octet-stream\r\n"
            f"Content-Length: 999999\r\n"
            f"Expect: 100-continue\r\n"
            f"\r\n"
        ).encode("ascii"))
        resp = s.recv(4096)
        s.close()
        self.assertIn(b"413", resp)
        self.assertNotIn(b"100 Continue", resp)

        # 507 insufficient free space
        srv_full = self.make_server(reserve_bytes=1 << 60)
        st_full = srv_full.start()
        code, body = self.post_upload(st_full["url"], blob)
        self.assertEqual(code, 507)
        self.assertEqual(body["error"], "no_space")

    def test_upload_keeps_watchdog_alive_and_stop_aborts_cleanly(self):
        blob = cart(manifest={**DEFAULT_MANIFEST, "id": "com.example.slow", "name": "Slow"},
                    files=[("assets/pad.bin", os.urandom(96 * 1024))])
        reserved = threading.Event()
        aborts = []

        srv = self.make_server(
            idle_timeout_s=0.25,
            on_upload_preflight=lambda m, s: (reserved.set(), {"ok": True, "id": "gid-slow", "name": "Slow"})[1],
            on_upload_abort=aborts.append,
        )
        srv.start()
        sock = socket.create_connection(("127.0.0.1", srv.port), timeout=3)
        try:
            sock.sendall((
                f"POST /{srv.token}/upload HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{srv.port}\r\n"
                f"Content-Type: application/octet-stream\r\n"
                f"Content-Length: {len(blob)}\r\n"
                f"\r\n"
            ).encode("ascii") + blob[:4096])
            self.assertTrue(reserved.wait(3.0))
            # Sleep well past idle_timeout_s: server must stay active during upload.
            time.sleep(0.55)
            self.assertTrue(srv.active)
            # Explicit stop() must abort the active upload, clean staging, and notify on_upload_abort.
            self.assertTrue(srv.stop())
            self.assertEqual(aborts, ["gid-slow"])
            self.assertEqual(os.listdir(self.staging), [])
        finally:
            sock.close()

    def test_concurrent_uploads_in_parallel(self):
        c1 = cart(manifest={**DEFAULT_MANIFEST, "id": "com.example.one", "name": "One"})
        c2 = cart(manifest={**DEFAULT_MANIFEST, "id": "com.example.two", "name": "Two"})
        done = {}
        lock = threading.Lock()

        def complete(gid, staged_path, man, sha, size, entry_id):
            with open(staged_path, "rb") as f:
                raw = f.read()
            os.unlink(staged_path)
            with lock:
                done[man["id"]] = (sha, len(raw))
            return {"ok": True, "id": man["id"], "name": man["name"], "status": "Installed"}

        srv = self.make_server(on_upload_complete=complete)
        st = srv.start()
        results = []

        def run(blob, fname):
            results.append(self.post_upload(st["url"], blob, filename=fname))

        t1 = threading.Thread(target=run, args=(c1, "one.cmx"))
        t2 = threading.Thread(target=run, args=(c2, "two.cmx"))
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
        self.assertEqual([r[0] for r in results], [200, 200])
        self.assertEqual(done["com.example.one"], (hashlib.sha256(c1).hexdigest(), len(c1)))
        self.assertEqual(done["com.example.two"], (hashlib.sha256(c2).hexdigest(), len(c2)))
        self.assertEqual(os.listdir(self.staging), [])


if __name__ == "__main__":
    unittest.main()
