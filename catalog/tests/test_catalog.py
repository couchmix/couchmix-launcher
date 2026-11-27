"""End-to-end tests for Ed25519 DeviceKey, SQLite CatalogServer, and CatalogClient."""

import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONSOLE = os.path.join(REPO, "console")
for p in (REPO, CONSOLE):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalog.server import CatalogServer  # noqa: E402
from library import catalog_client, device_key  # noqa: E402
from studio import verify  # noqa: E402


def _build_demo_cmx(tmpdir, name, *, parent_id=None):
    ws = os.path.join(tmpdir, f"ws-{name.replace(' ', '_')}")
    shutil.copytree(os.path.join(CONSOLE, "toybox", "templates", "arena_3d"), ws)
    shutil.copyfile(os.path.join(CONSOLE, "toybox", "sdk", "couchmix_sdk.gd"),
                    os.path.join(ws, "couchmix_sdk.gd"))
    # Vary script slightly so each game has a distinct SHA-256.
    with open(os.path.join(ws, "main.gd"), "a", encoding="utf-8") as f:
        f.write(f"\n# build: {name}\n")
    out = os.path.join(tmpdir, f"{name.replace(' ', '_')}.cmx")
    rep = verify.verify_workspace(ws, out, manifest_overrides={
        "name": name, "players": 4, "parent_id": parent_id,
    })
    assert rep["ok"], rep
    return out, rep["cover_path"]


class DeviceKeyTests(unittest.TestCase):
    def test_sign_verify_and_reject_tamper_or_skew(self):
        with tempfile.TemporaryDirectory() as d:
            dk = device_key.DeviceKey(d)
            self.assertEqual(len(dk.device_id), 32)
            self.assertEqual(os.stat(dk.priv_path).st_mode & 0o777, 0o600)
            body = b'{"duration_s": 120}'
            hdrs = dk.sign_request("POST", "/v1/games/abc/session", body)
            ok, did, pub, err = device_key.verify_request_headers(hdrs, "POST", "/v1/games/abc/session", body)
            self.assertTrue(ok, err)
            self.assertEqual(did, dk.device_id)
            self.assertIn("BEGIN PUBLIC KEY", pub)

            # Tampered body fails
            ok2, _, _, err2 = device_key.verify_request_headers(hdrs, "POST", "/v1/games/abc/session", body + b"!")
            self.assertFalse(ok2)
            self.assertEqual(err2, "invalid_signature")

            # Stale timestamp fails
            old_hdrs = dk.sign_request("POST", "/v1/games/abc/session", body, timestamp=int(time.time()) - 900)
            ok3, _, _, err3 = device_key.verify_request_headers(old_hdrs, "POST", "/v1/games/abc/session", body)
            self.assertFalse(ok3)
            self.assertEqual(err3, "stale_timestamp")


class CatalogEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-cat-test-")
        self.srv = CatalogServer(
            os.path.join(self.tmp, "catdata"),
            host="127.0.0.1", port=0,
            max_publishes_per_hour=5, auto_hide_reports=2,
        )
        self.base_url = self.srv.start()
        self.dk1 = device_key.DeviceKey(os.path.join(self.tmp, "dev1"))
        self.dk2 = device_key.DeviceKey(os.path.join(self.tmp, "dev2"))
        self.client1 = catalog_client.CatalogClient(self.base_url, device_key=self.dk1)
        self.client2 = catalog_client.CatalogClient(self.base_url, device_key=self.dk2)

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_publish_range_download_popular_ranking_and_reports(self):
        h = self.client1.health()
        self.assertTrue(h["ok"])
        self.assertEqual(h["games"], 0)

        cmx_a, cov_a = _build_demo_cmx(self.tmp, "Lava Sumo")
        cmx_b, cov_b = _build_demo_cmx(self.tmp, "Spam Clone")

        pub_a = self.client1.publish_game(cmx_a, title="Lava Sumo", creator_name="Chris", cover_path=cov_a)
        self.assertTrue(pub_a["ok"], pub_a)
        gid_a = pub_a["game"]["id"]
        self.assertFalse(pub_a["duplicate"])

        # Duplicate SHA-256 deduplicates cleanly
        pub_a_dup = self.client1.publish_game(cmx_a, title="Lava Sumo", creator_name="Chris")
        self.assertTrue(pub_a_dup["ok"])
        self.assertTrue(pub_a_dup["duplicate"])
        self.assertEqual(pub_a_dup["game"]["id"], gid_a)

        # Publish a second game + a remix of Lava Sumo
        pub_b = self.client1.publish_game(cmx_b, title="Spam Clone", creator_name="Bot", cover_path=cov_b)
        self.assertTrue(pub_b["ok"])
        gid_b = pub_b["game"]["id"]

        cmx_r, cov_r = _build_demo_cmx(self.tmp, "Ice Sumo Remix", parent_id=gid_a)
        pub_r = self.client2.publish_game(cmx_r, title="Ice Sumo Remix", parent_id=gid_a, cover_path=cov_r)
        self.assertTrue(pub_r["ok"])
        self.assertEqual(pub_r["game"]["parent_id"], gid_a)

        # Record real multiplayer couch sessions on Lava Sumo -> must outrank Spam Clone
        self.assertTrue(self.client1.send_session(gid_a, 420.0, players_connected=4)["ok"])
        self.assertTrue(self.client2.send_session(gid_a, 300.0, players_connected=2)["ok"])

        listed = self.client1.list_games(sort="popular")
        self.assertTrue(listed["ok"])
        ids = [g["id"] for g in listed["games"]]
        self.assertEqual(ids[0], gid_a)
        self.assertGreater(listed["games"][0]["score"], listed["games"][-1]["score"])
        self.assertEqual(listed["games"][0]["remix_count"], 1)

        # Search query filters accurately
        found = self.client1.list_games(query="lava")
        self.assertEqual([g["id"] for g in found["games"]], [gid_a])

        # Range download + HEAD work for fetch.py compatibility
        req_head = urllib.request.Request(pub_a["game"]["cmx_url"], method="HEAD")
        with urllib.request.urlopen(req_head) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Accept-Ranges"), "bytes")
            self.assertEqual(resp.headers.get("X-Couchmix-SHA256"), pub_a["game"]["sha256"])

        req_rng = urllib.request.Request(pub_a["game"]["cmx_url"], headers={"Range": "bytes=0-3"})
        with urllib.request.urlopen(req_rng) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.read(), b"PK\x03\x04")

        # Cover PNG downloads cleanly
        with urllib.request.urlopen(pub_a["game"]["cover_url"]) as resp:
            self.assertEqual(resp.status, 200)
            self.assertTrue(resp.read(8).startswith(b"\x89PNG\r\n\x1a\n"))

        # Reports from 2 unique devices auto-hide Spam Clone
        r1 = self.client1.report_game(gid_b, "spam")
        self.assertTrue(r1["ok"] and not r1["hidden"])
        r2 = self.client2.report_game(gid_b, "spam")
        self.assertTrue(r2["ok"] and r2["hidden"])
        self.assertIn(gid_b, self.client1.takedowns())
        self.assertNotIn(gid_b, [g["id"] for g in self.client1.list_games()["games"]])

    def test_rejects_corrupt_cart_and_banned_device(self):
        bad_path = os.path.join(self.tmp, "bad.cmx")
        with open(bad_path, "wb") as f:
            f.write(b"not a zip archive at all")
        res = self.client1.publish_game(bad_path, title="Bad")
        self.assertFalse(res["ok"])
        self.assertEqual(res.get("status"), 422)

        # Ban device 2 and confirm upload is refused with 403
        self.srv.db.touch_device(self.dk2.device_id, self.dk2.public_key_pem.decode("ascii"))
        self.srv.db.ban_device(self.dk2.device_id, True)
        cmx, _ = _build_demo_cmx(self.tmp, "Blocked Game")
        res2 = self.client2.publish_game(cmx, title="Blocked")
        self.assertFalse(res2["ok"])
        self.assertEqual(res2.get("error"), "device_banned")


if __name__ == "__main__":
    unittest.main()
