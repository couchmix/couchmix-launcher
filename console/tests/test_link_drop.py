"""Unit tests for console/library/link_drop.py (temporary Wi-Fi QR link input server)."""
import http.client
import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import link_drop  # noqa: E402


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

        # POST invalid link via form encoding
        req2 = urllib.request.Request(
            st["url"] + "/submit",
            data=urllib.parse.urlencode({"url": "ftp://bad"}).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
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
        for path in ("/", "/wrong-token", "/wrong-token/status"):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
            conn.close()
            self.assertEqual(resp.status, 403)
            self.assertNotIn(srv.token, body)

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


if __name__ == "__main__":
    unittest.main()
