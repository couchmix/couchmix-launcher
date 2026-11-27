#!/usr/bin/env python3
"""CatalogClient against a stub server: https required off this machine,
replies bounded, and the takedown list checked.

  cd console/tests && PYTHONPATH=.. python3 -m unittest test_catalog_client
"""

import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import catalog_client  # noqa: E402


class _Stub:
    """A server answering each path with (status, body bytes)."""

    def __init__(self):
        self.routes = {}
        self.posts = []
        stub = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                return

            def _answer(self):
                status, body = stub.routes.get(self.path.split("?")[0], (404, b'{"ok": false}'))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._answer()

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                stub.posts.append((self.path, self.rfile.read(n)))
                self._answer()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(2)


class _Key:
    device_id = "d" * 32

    def __init__(self):
        self.signed = []

    def sign_request(self, method, path, body, body_sha256=None):
        self.signed.append(body_sha256 or hashlib.sha256(body).hexdigest())
        return {"X-Couchmix-Device-Id": self.device_id}


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.stub = _Stub()
        self.client = catalog_client.CatalogClient(self.stub.url, device_key=_Key(), timeout_s=5)

    def tearDown(self):
        self.stub.close()

    def test_https_off_this_machine(self):
        env = {k: v for k, v in os.environ.items() if k != catalog_client.ALLOW_HTTP_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            for url, secure in (("https://catalog.example", True), ("http://127.0.0.1:8765", True),
                                ("http://localhost:8765", True), ("http://[::1]:8765", True),
                                ("http://192.168.1.20:8765", False), ("http://catalog.example", False)):
                c = catalog_client.CatalogClient(url)
                self.assertTrue(c.is_configured())
                self.assertEqual(c.is_secure(), secure, url)
            res = catalog_client.CatalogClient("http://192.168.1.20:8765").health()
            self.assertEqual(res["error"], "catalog_insecure")
            self.assertTrue(catalog_client.CatalogClient("http://192.168.1.20:8765", allow_http=True).is_secure())
        with mock.patch.dict(os.environ, {catalog_client.ALLOW_HTTP_ENV: "1"}):
            self.assertTrue(catalog_client.CatalogClient("http://192.168.1.20:8765").is_secure())

    def test_a_reply_too_large_is_refused(self):
        big = json.dumps({"ok": True, "games": ["x" * 1024] * 5000}).encode()
        self.assertGreater(len(big), catalog_client.MAX_RESPONSE_BYTES)
        self.stub.routes["/v1/games"] = (200, big)
        res = self.client.list_games()
        self.assertEqual((res["ok"], res["error"]), (False, "response_too_large"))
        self.stub.routes["/v1/health"] = (500, b"x" * (catalog_client.MAX_ERROR_BYTES + 10))
        res = self.client.health()
        self.assertEqual((res["ok"], res["status"]), (False, 500))

    def test_a_reply_that_isnt_json(self):
        self.stub.routes["/v1/health"] = (200, b"<html>")
        self.assertEqual(self.client.health()["error"], "bad_response")

    def test_takedowns(self):
        good = ["0123456789abcdef", "fedcba9876543210"]
        self.stub.routes["/v1/takedowns"] = (200, json.dumps(
            {"ok": True, "hidden_ids": good + ["0123456789abcdef", 7, "../x", "A" * 16, None]}).encode())
        self.assertEqual(self.client.fetch_takedowns(), good)
        self.assertEqual(self.client.takedowns(), good)
        # A catalog that can't say is None, not "nothing taken down".
        self.stub.routes["/v1/takedowns"] = (503, b'{"ok": false}')
        self.assertIsNone(self.client.fetch_takedowns())
        self.assertEqual(self.client.takedowns(), [])
        self.stub.routes["/v1/takedowns"] = (200, b'{"ok": true, "hidden_ids": "nope"}')
        self.assertIsNone(self.client.fetch_takedowns())
        self.assertIsNone(catalog_client.CatalogClient("").fetch_takedowns())

    def test_publish_streams_the_cart_from_disk_and_signs_what_it_sent(self):
        self.stub.routes["/v1/games"] = (201, b'{"ok": true, "game": {"id": "0123456789abcdef"}}')
        with tempfile.TemporaryDirectory() as d:
            cart = os.path.join(d, "g.cmx")
            with open(cart, "wb") as f:
                f.write(os.urandom(256 << 10) * 32)  # 8 MiB
            cover = os.path.join(d, "cover.png")
            with open(cover, "wb") as f:
                f.write(b"\x89PNG fake")
            tracemalloc.start()
            try:
                res = self.client.publish_game(cart, title="T", cover_path=cover)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            self.assertTrue(res["ok"], res)
            # The client never held the cart (the stub server, in this
            # process, reads the whole body: its 8 MiB is in the peak once).
            self.assertLess(peak, 12 << 20)
            path, body = self.stub.posts[-1]
            self.assertEqual(path, "/v1/games")
            with open(cart, "rb") as f:
                self.assertIn(f.read(), body)
            self.assertIn(b"\x89PNG fake", body)
            self.assertEqual(self.client.device_key.signed[-1], hashlib.sha256(body).hexdigest())

    def test_a_reply_that_trickles_ends_at_the_deadline(self):
        stop = threading.Event()

        class Trickle(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                while not stop.is_set():
                    try:
                        self.wfile.write(b" ")
                        self.wfile.flush()
                    except OSError:
                        return
                    time.sleep(0.05)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            c = catalog_client.CatalogClient(f"http://127.0.0.1:{httpd.server_address[1]}", timeout_s=5)
            t0 = time.monotonic()
            res = c._request("GET", "/v1/health", deadline_s=0.5)
            took = time.monotonic() - t0
            self.assertEqual((res["ok"], res["error"]), (False, "catalog_unreachable"))
            self.assertLess(took, 3)
        finally:
            stop.set()
            httpd.shutdown()
            httpd.server_close()
            t.join(2)

    def test_sessions_dont_claim_remixes(self):
        self.stub.routes["/v1/games/abc/session"] = (200, b'{"ok": true}')
        self.assertTrue(self.client.send_session("abc", 120, players_connected=2, remixed=True)["ok"])
        body = json.loads(self.stub.posts[-1][1])
        self.assertEqual(body, {"duration_s": 120.0, "players_connected": 2})


if __name__ == "__main__":
    unittest.main()
