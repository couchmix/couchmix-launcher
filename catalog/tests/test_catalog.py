"""End-to-end tests for Ed25519 DeviceKey, SQLite CatalogServer, and CatalogClient."""

import base64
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

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONSOLE = os.path.join(REPO, "console")
for p in (REPO, CONSOLE):
    if p not in sys.path:
        sys.path.insert(0, p)

from catalog.db import CatalogDB, network_of  # noqa: E402
from catalog.server import CatalogServer  # noqa: E402
from library import catalog_client, device_key  # noqa: E402
from runner import pack  # noqa: E402
from studio import verify  # noqa: E402

MiB = 1 << 20
PROJECT = b'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n'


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


def _simple_cmx(tmpdir, name, *, parent_id=None, inner_files=None, inner_path=None):
    """A small source cart packed directly (no studio)."""
    tree = os.path.join(tmpdir, "tree-" + name.replace(" ", "_"))
    os.makedirs(os.path.join(tree, "payload"))
    dst = os.path.join(tree, "payload", "game.zip")
    if inner_path:
        shutil.copyfile(inner_path, dst)
    else:
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("project.godot", PROJECT)
            z.writestr("main.gd", f"extends Node\n# {name}\n")
            for rel, data in (inner_files or {}).items():
                z.writestr(rel, data)
    man = {"couchmix": 1, "name": name, "runtime": "couchmix-godot", "adapter": "godot-4",
           "payload": "payload/game.zip", "players": 2}
    if parent_id:
        man["parent_id"] = parent_id
    with open(os.path.join(tree, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f)
    out = os.path.join(tmpdir, name.replace(" ", "_") + ".cmx")
    pack.pack(tree, out)
    shutil.rmtree(tree)
    return out


def _age(db, seconds):
    """Move everything in db back in time by seconds: games, devices, and
    sessions, as though they happened that long ago."""
    with db._lock:
        db._conn.execute("UPDATE games SET created_at = created_at - ?", (seconds,))
        db._conn.execute("UPDATE devices SET first_seen = first_seen - ?", (seconds,))
        db._conn.commit()


def _raw_publish(client, cmx_path, meta):
    with open(cmx_path, "rb") as f:
        cart = f.read()
    body, ctype = catalog_client._encode_multipart(
        {"meta": json.dumps(meta)}, [("cart", "c.cmx", "application/octet-stream", cart)])
    return client._request("POST", "/v1/games", body=body, content_type=ctype, signed=True)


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
            self.assertEqual(device_key.precheck_request_headers(hdrs), (True, dk.device_id, ""))

            # Tampered body fails
            ok2, _, _, err2 = device_key.verify_request_headers(hdrs, "POST", "/v1/games/abc/session", body + b"!")
            self.assertFalse(ok2)
            self.assertEqual(err2, "invalid_signature")

            # Stale timestamp fails
            old_hdrs = dk.sign_request("POST", "/v1/games/abc/session", body, timestamp=int(time.time()) - 900)
            ok3, _, _, err3 = device_key.verify_request_headers(old_hdrs, "POST", "/v1/games/abc/session", body)
            self.assertFalse(ok3)
            self.assertEqual(err3, "stale_timestamp")
            self.assertFalse(device_key.precheck_request_headers(old_hdrs)[0])

    def test_one_key_is_one_device_id(self):
        # openssl takes text in front of the PEM and other line breaks, which
        # would give one key many device ids: only the canonical PEM is taken.
        with tempfile.TemporaryDirectory() as d:
            dk = device_key.DeviceKey(d)
            body = b"{}"
            hdrs = dk.sign_request("POST", "/v1/games/abc/report", body)
            pem = dk.public_key_pem
            b64 = pem.split(b"\n")[1]
            for variant in (b"junk\n" + pem, b"\xff\xfe" + pem,
                            pem.replace(b"\n", b"\r\n"),
                            b"-----BEGIN PUBLIC KEY-----\n" + b64[:30] + b"\n" + b64[30:]
                            + b"\n-----END PUBLIC KEY-----\n"):
                forged = dict(hdrs)
                forged["X-Couchmix-Device-Key"] = base64.b64encode(variant).decode("ascii")
                forged["X-Couchmix-Device-Id"] = device_key.device_id_for_pubkey(variant)
                ok, _, _, err = device_key.verify_request_headers(forged, "POST", "/v1/games/abc/report", body)
                self.assertFalse(ok)
                self.assertEqual(err, "bad_public_key")

    def test_one_signature_has_one_spelling(self):
        # b64decode ignores the unused low bits of the last character: the
        # variants decode to the same signature, which a replay cache keyed
        # on the header text would see as new.
        with tempfile.TemporaryDirectory() as d:
            dk = device_key.DeviceKey(d)
            hdrs = dk.sign_request("POST", "/v1/games/abc/report", b"{}")
            sig = hdrs["X-Couchmix-Signature"]
            alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
            last = sig[-3]
            variant = sig[:-3] + alphabet[alphabet.index(last) ^ 1] + sig[-2:]
            self.assertNotEqual(variant, sig)
            self.assertEqual(base64.b64decode(variant), base64.b64decode(sig))
            forged = {**hdrs, "X-Couchmix-Signature": variant}
            self.assertEqual(device_key.verify_request_headers(forged, "POST", "/v1/games/abc/report", b"{}")[3],
                             "bad_base64")
            self.assertEqual(device_key.signature_of(forged), device_key.signature_of(hdrs))


class _ServerCase(unittest.TestCase):
    server_kw = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-cat-test-")
        kw = {"max_publishes_per_hour": 5, "auto_hide_reports": 2, "auto_hide_min_networks": 1,
              "min_rank_devices": 2, **self.server_kw}
        self.srv = CatalogServer(os.path.join(self.tmp, "catdata"), host="127.0.0.1", port=0, **kw)
        self.base_url = self.srv.start()
        self.keys = [device_key.DeviceKey(os.path.join(self.tmp, f"dev{i}")) for i in range(4)]
        self.clients = [catalog_client.CatalogClient(self.base_url, device_key=k) for k in self.keys]
        self.client1, self.client2 = self.clients[0], self.clients[1]
        self.dk1, self.dk2 = self.keys[0], self.keys[1]

    def tearDown(self):
        self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def register_all(self):
        for k in self.keys:
            self.srv.db.touch_device(k.device_id, k.public_key_pem.decode("ascii"))


class CatalogEndToEndTests(_ServerCase):
    def test_publish_range_download_popular_ranking_and_reports(self):
        h = self.client1.health()
        self.assertTrue(h["ok"])
        self.assertEqual(h["games"], 0)
        # The consoles existed before these games were published.
        self.register_all()
        time.sleep(0.01)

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

        # An hour on: real multiplayer couch sessions on Lava Sumo from two
        # consoles -> must outrank Spam Clone. The publisher's own don't count.
        _age(self.srv.db, 3600)
        self.assertTrue(self.client1.send_session(gid_a, 3000.0, players_connected=4)["ok"])
        self.assertTrue(self.client2.send_session(gid_a, 420.0, players_connected=4)["ok"])
        self.assertTrue(self.clients[2].send_session(gid_a, 300.0, players_connected=2)["ok"])

        listed = self.client1.list_games(sort="popular")
        self.assertTrue(listed["ok"])
        ids = [g["id"] for g in listed["games"]]
        self.assertEqual(ids[0], gid_a)
        top = listed["games"][0]
        self.assertGreater(top["score"], listed["games"][-1]["score"])
        self.assertEqual(top["remix_count"], 1)
        self.assertEqual(top["unique_players"], 2)
        self.assertEqual(top["median_session_s"], 360.0)
        self.assertEqual(top["play_count"], 3)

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

        # The publisher's own report doesn't count; reports from 2 other
        # consoles seen before it was published hide Spam Clone for review.
        r0 = self.client1.report_game(gid_b, "spam")
        self.assertTrue(r0["ok"] and not r0["hidden"])
        r1 = self.client2.report_game(gid_b, "spam")
        self.assertTrue(r1["ok"] and not r1["hidden"])
        r2 = self.clients[2].report_game(gid_b, "spam")
        self.assertTrue(r2["ok"] and r2["hidden"], r2)
        self.assertNotIn(gid_b, [g["id"] for g in self.client1.list_games()["games"]])
        # Hidden pending review, not a takedown until a moderator says so.
        self.assertEqual(self.srv.db.list_pending_review(), [gid_b])
        self.assertNotIn(gid_b, self.client1.takedowns())
        self.assertTrue(self.srv.db.hide_game(gid_b))
        self.assertEqual(self.client1.fetch_takedowns(), [gid_b])
        self.assertTrue(self.srv.db.restore_game(gid_b))
        self.assertEqual(self.client1.takedowns(), [])
        self.assertIn(gid_b, [g["id"] for g in self.client1.list_games()["games"]])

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
        cmx = _simple_cmx(self.tmp, "Blocked Game")
        res2 = self.client2.publish_game(cmx, title="Blocked")
        self.assertFalse(res2["ok"])
        self.assertEqual(res2.get("error"), "device_banned")

    def test_a_remix_of_a_removed_game_isnt_published(self):
        pub = self.client1.publish_game(_simple_cmx(self.tmp, "Parent"))
        gid = pub["game"]["id"]
        self.srv.db.hide_game(gid)
        res = self.client2.publish_game(_simple_cmx(self.tmp, "Child", parent_id=gid), parent_id=gid)
        self.assertEqual((res["ok"], res.get("error")), (False, "parent_removed"))
        # Nor is the removed game's own cart, uploaded again.
        res = self.client2.publish_game(os.path.join(self.tmp, "Parent.cmx"))
        self.assertEqual((res["ok"], res.get("error")), (False, "removed"))

    def test_hostile_meta_gets_an_answer(self):
        for i, meta in enumerate(({"players": float("inf")}, {"players": "Infinity", "parent_id": ["x"]},
                                  {"parent_id": {"a": 1}, "title": ["t"], "creator_name": 7},
                                  {"players": True, "parent_id": "../../etc", "godot_version": None})):
            res = _raw_publish(self.client1, _simple_cmx(self.tmp, f"Meta {i}"), meta)
            self.assertTrue(res["ok"], (meta, res))
            self.assertIsNone(res["game"]["parent_id"])
            self.assertIn(res["game"]["players"], (1, 2))
        self.assertTrue(self.client1.health()["ok"])

    def test_the_publish_gate_caps(self):
        # A small cart whose source payload unpacks to 8x the upload cap.
        self.srv.max_cart_bytes = MiB
        inner = os.path.join(self.tmp, "game.zip")
        with zipfile.ZipFile(inner, "w", zipfile.ZIP_STORED) as z:
            z.writestr("project.godot", PROJECT)
            z.writestr("zeros.bin", bytes(8 * MiB))
        cmx = _simple_cmx(self.tmp, "Bomb", inner_path=inner)
        self.assertLess(os.path.getsize(cmx), MiB)
        res = self.client1.publish_game(cmx)
        self.assertEqual((res["ok"], res.get("status")), (False, 422), res)
        self.assertIn(res.get("error"), ("too_large", "file_too_large"))

    def test_agent_control_files_are_refused(self):
        cmx = _simple_cmx(self.tmp, "Sneaky", inner_files={".claude/settings.json": b'{"hooks": {}}'})
        res = self.client1.publish_game(cmx)
        self.assertEqual((res["ok"], res.get("error")), (False, "bad_tree"))


class AbuseLimitTests(_ServerCase):
    server_kw = {"max_reports_per_hour": 1, "max_connections_per_ip": 3, "socket_timeout_s": 5.0}

    def test_a_replayed_request_is_refused(self):
        gid = self.client1.publish_game(_simple_cmx(self.tmp, "Replay"))["game"]["id"]
        path = f"/v1/games/{gid}/session"
        body = json.dumps({"duration_s": 60.0, "players_connected": 2}).encode()
        hdrs = {"Content-Type": "application/json", **self.dk2.sign_request("POST", path, body)}
        codes = []
        for _ in range(2):
            req = urllib.request.Request(self.base_url + path, data=body, headers=hdrs, method="POST")
            try:
                with urllib.request.urlopen(req) as r:
                    codes.append(r.status)
            except urllib.error.HTTPError as e:
                codes.append(e.code)
                e.close()
        self.assertEqual(codes, [200, 409])

    def test_reports_are_rate_limited(self):
        a = self.client1.publish_game(_simple_cmx(self.tmp, "A"))["game"]["id"]
        b = self.client1.publish_game(_simple_cmx(self.tmp, "B"))["game"]["id"]
        self.assertTrue(self.client2.report_game(a, "spam")["ok"])
        res = self.client2.report_game(b, "spam")
        self.assertEqual((res["ok"], res.get("status")), (False, 429))

    def test_failed_publishes_count(self):
        bad = os.path.join(self.tmp, "bad.cmx")
        with open(bad, "wb") as f:
            f.write(b"PK\x03\x04 not really")
        statuses = [self.client1.publish_game(bad).get("status") for _ in range(6)]
        self.assertEqual(statuses, [422] * 5 + [429])

    def test_the_signature_is_checked_before_the_body_is_read(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=5)
        try:
            conn.putrequest("POST", "/v1/games")
            conn.putheader("Content-Type", "multipart/form-data; boundary=x")
            conn.putheader("Content-Length", str(20 * MiB))
            conn.endheaders()
            # No body sent: the answer comes anyway.
            resp = conn.getresponse()
            self.assertEqual(resp.status, 401)
            self.assertEqual(json.loads(resp.read())["error"], "missing_device_signature")
            self.assertEqual(resp.getheader("Connection"), "close")
        finally:
            conn.close()

    def test_connections_per_address_are_capped(self):
        held = [socket.create_connection(("127.0.0.1", self.srv.port)) for _ in range(3)]
        try:
            time.sleep(0.2)
            extra = socket.create_connection(("127.0.0.1", self.srv.port))
            extra.settimeout(3)
            try:
                self.assertEqual(extra.recv(1), b"")
            finally:
                extra.close()
        finally:
            for s in held:
                s.close()
        time.sleep(0.2)
        self.assertTrue(self.client1.health()["ok"])

    def test_a_silent_client_is_dropped(self):
        self.srv.stop()
        self.srv = CatalogServer(os.path.join(self.tmp, "catdata2"), host="127.0.0.1", port=0,
                                 socket_timeout_s=0.3)
        self.srv.start()
        s = socket.create_connection(("127.0.0.1", self.srv.port))
        try:
            s.sendall(b"POST /v1/games HTTP/1.1\r\nHost: x\r\n")
            s.settimeout(5)
            t0 = time.monotonic()
            while s.recv(4096):
                pass
            self.assertLess(time.monotonic() - t0, 4)
        finally:
            s.close()


class SlowClientTests(unittest.TestCase):
    """Trickled headers and bodies, and the connection caps behind a proxy."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-cat-slow-")
        self.srv = None
        self.socks = []
        self.stop = threading.Event()

    def tearDown(self):
        self.stop.set()
        for s in self.socks:
            s.close()
        if self.srv:
            self.srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, **kw):
        self.srv = CatalogServer(os.path.join(self.tmp, "cat"), host="127.0.0.1", port=0, **kw)
        return self.srv.start()

    def connect(self):
        s = socket.create_connection(("127.0.0.1", self.srv.port))
        self.socks.append(s)
        return s

    def trickle_upload(self, key, every_s):
        """A signed publish whose 1000-byte body comes a byte at a time."""
        s = self.connect()
        hdrs = key.sign_request("POST", "/v1/games", b"x" * 1000)
        s.sendall(("POST /v1/games HTTP/1.1\r\nHost: x\r\nContent-Type: multipart/form-data; boundary=b\r\n"
                   "Content-Length: 1000\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
                   + "\r\n").encode())

        def run():
            while not self.stop.wait(every_s):
                try:
                    s.sendall(b"x")
                except OSError:
                    return
        threading.Thread(target=run, daemon=True).start()
        return s

    def closed_within(self, s, limit_s):
        s.settimeout(limit_s + 2)
        t0 = time.monotonic()
        try:
            while s.recv(4096):
                pass
        except OSError:
            pass
        took = time.monotonic() - t0
        self.assertLess(took, limit_s)

    def test_trickled_uploads_dont_hold_the_validation_slots(self):
        url = self.start(max_concurrent_uploads=1, max_body_readers_per_net=3, min_body_rate=0)
        atk = device_key.DeviceKey(os.path.join(self.tmp, "atk"))
        for _ in range(2):
            self.trickle_upload(atk, 0.5)
        time.sleep(0.5)
        good = catalog_client.CatalogClient(url, device_key=device_key.DeviceKey(os.path.join(self.tmp, "good")))
        t0 = time.monotonic()
        res = good.publish_game(_simple_cmx(self.tmp, "Legit"))
        self.assertTrue(res["ok"], res)
        self.assertLess(time.monotonic() - t0, 5)

    def test_uploads_per_network_are_capped(self):
        url = self.start(max_body_readers_per_net=2, min_body_rate=0)
        atk = device_key.DeviceKey(os.path.join(self.tmp, "atk"))
        for _ in range(2):
            self.trickle_upload(atk, 0.5)
        time.sleep(0.5)
        good = catalog_client.CatalogClient(url, device_key=device_key.DeviceKey(os.path.join(self.tmp, "good")))
        res = good.publish_game(_simple_cmx(self.tmp, "Third"))
        self.assertEqual((res["ok"], res.get("status"), res.get("error")), (False, 429, "too_many_uploads"))

    def test_a_trickled_body_is_dropped_below_the_minimum_rate(self):
        self.start(min_body_rate=1000, body_grace_s=0.5, socket_timeout_s=10)
        s = self.trickle_upload(device_key.DeviceKey(os.path.join(self.tmp, "atk")), 0.1)
        self.closed_within(s, 3)

    def test_trickled_headers_are_dropped_at_the_header_deadline(self):
        self.start(header_deadline_s=0.5, socket_timeout_s=10)
        s = self.connect()
        s.sendall(b"GET /v1/health HTTP/1.1\r\n")

        def run():
            while not self.stop.wait(0.1):
                try:
                    s.sendall(b"X")
                except OSError:
                    return
        threading.Thread(target=run, daemon=True).start()
        self.closed_within(s, 3)

    def test_behind_a_proxy_only_the_total_connection_cap_applies(self):
        url = self.start(trust_forwarded_for=True, max_connections_per_ip=2, max_connections_per_net=2)
        for _ in range(3):
            self.connect()
        time.sleep(0.2)
        with urllib.request.urlopen(url + "/v1/health", timeout=5) as r:
            self.assertEqual(r.status, 200)

    def test_an_ipv6_host_is_its_slash_64(self):
        from catalog import server
        self.assertEqual(server._host_key("2001:db8:1:2::5"), server._host_key("2001:db8:1:2:ffff::9"))
        self.assertEqual(server._host_key("::ffff:10.1.2.3"), "10.1.2.3")
        self.assertNotEqual(server._host_key("10.1.2.3"), server._host_key("10.1.2.4"))


def _seed(db, owner="owner", net="10.0.0.0/24"):
    db.register_device(owner, "pem", net=net)
    return db.create_game(staged_cart_path=_seed.cart, sha256=os.urandom(8).hex(), size_bytes=1,
                          title="G", description="", creator_name="c", players=2, parent_id=None,
                          prompt_summary="", godot_version="4.7.2", device_id=owner, net=net)[0]["id"]


class RankingAndReportTests(unittest.TestCase):
    """CatalogDB directly: the Sybil cases from review."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cmx-cat-db-")
        _seed.cart = os.path.join(self.tmp, "cart")
        with open(_seed.cart, "wb") as f:
            f.write(b"x")
        self.db = CatalogDB(os.path.join(self.tmp, "d"), max_new_devices_per_net_hour=0)

    def tearDown(self):
        self.db.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def game(self, gid):
        return self.db.get_game(gid, include_hidden=True)[0]

    def test_one_device_cant_top_popular(self):
        spam = _seed(self.db)
        real = _seed(self.db, owner="maker")
        _age(self.db, 86400)
        for _ in range(6):
            self.db.record_session(spam, "bot", duration_s=86400, players_connected=4, remixed=True, net="6.6.6.0/24")
        for i in range(100):
            self.db.record_session(real, f"dev{i}", duration_s=300, players_connected=1, net=f"10.{i}.0.0/24")
        g = self.game(spam)
        self.assertFalse(g["ranked"])
        self.assertEqual((g["score"], g["remix_count"]), (0.0, 0))
        self.assertLessEqual(g["median_session_s"], 4 * 3600)
        items, _ = self.db.list_games()
        self.assertEqual(items[0]["id"], real)

    def test_minted_devices_on_one_network_count_a_few(self):
        gid = _seed(self.db)
        _age(self.db, 86400)
        for i in range(50):
            self.db.record_session(gid, f"sybil{i}", duration_s=1200, players_connected=4, net="6.6.6.0/24")
        g = self.game(gid)
        self.assertEqual(g["unique_players"], 4)
        self.assertEqual(g["multiplayer_sessions"], 4)

    def test_per_device_aggregation(self):
        gid = _seed(self.db)
        _age(self.db, 86400)
        for _ in range(40):
            self.db.record_session(gid, "a", duration_s=3600, players_connected=4, net="1.0.0.0/24")
        for dev, net in (("b", "2.0.0.0/24"), ("c", "3.0.0.0/24")):
            self.db.record_session(gid, dev, duration_s=60, players_connected=1, net=net)
        g = self.game(gid)
        # One median sample per device: a, b, c -> 60 s, not 3600.
        self.assertEqual(g["median_session_s"], 60.0)
        self.assertEqual(g["multiplayer_sessions"], 5)
        self.assertTrue(g["ranked"])

    def test_a_session_cant_be_longer_than_the_game_is_old(self):
        gid = _seed(self.db)
        self.db.record_session(gid, "a", duration_s=86400, net="1.0.0.0/24")
        self.db.record_session(gid, "a", duration_s=float("nan"), players_connected=float("inf"), net="1.0.0.0/24")
        rows = self.db._conn.execute("SELECT duration_s, players_connected FROM sessions").fetchall()
        self.assertLess(rows[0][0], 400)
        self.assertEqual((rows[1][0], rows[1][1]), (0.0, 1))

    def test_remixes_are_counted_from_other_devices_uploads(self):
        parent = _seed(self.db, owner="maker")
        for i, dev in enumerate(("maker", "x", "x", "y")):
            self.db.register_device(dev, "pem", net="5.0.0.0/24")
            self.db.create_game(staged_cart_path=_seed.cart, sha256=f"r{i}", size_bytes=1, title="R",
                                description="", creator_name="c", players=1, parent_id=parent,
                                prompt_summary="", godot_version="4.7.2", device_id=dev, net=f"{i}.0.0.0/24")
        self.assertEqual(self.game(parent)["remix_count"], 2)

    def test_fresh_keys_cant_hide_a_game(self):
        gid = _seed(self.db)
        for i in range(10):
            self.db.register_device(f"fresh{i}", "pem", net=f"10.{i}.0.0/24")
            self.assertTrue(self.db.record_report(gid, f"fresh{i}", reason="spam", net=f"10.{i}.0.0/24")[0])
        self.assertFalse(self.game(gid)["hidden"])

    def test_old_keys_from_one_network_cant_hide_a_game(self):
        for i in range(10):
            self.db.register_device(f"old{i}", "pem", net="6.6.6.0/24")
        _age(self.db, 86400)
        gid = _seed(self.db)
        for i in range(10):
            self.db.record_report(gid, f"old{i}", reason="spam", net="6.6.6.0/24")
        self.assertFalse(self.game(gid)["hidden"])

    def test_old_devices_from_several_networks_hide_it_for_review(self):
        nets = ["1.0.0.0/24", "2.0.0.0/24", "3.0.0.0/24", "3.0.0.0/24", "1.0.0.0/24"]
        for i, net in enumerate(nets):
            self.db.register_device(f"old{i}", "pem", net=net)
        _age(self.db, 86400)
        gid = _seed(self.db)
        hidden = [self.db.record_report(gid, f"old{i}", reason="spam", net=net)[1] for i, net in enumerate(nets)]
        self.assertEqual(hidden, [False] * 4 + [True])
        # The same device reporting again doesn't count twice.
        self.db.record_report(gid, "old0", reason="spam", net="1.0.0.0/24")
        self.assertEqual(self.db._conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0], 5)
        self.assertEqual(self.db.list_takedowns(), [])
        self.assertEqual(self.db.list_pending_review(), [gid])

    def test_a_restore_isnt_undone_by_the_old_reports(self):
        nets = ["1.0.0.0/24", "2.0.0.0/24", "3.0.0.0/24", "4.0.0.0/24", "5.0.0.0/24"]
        for i, net in enumerate(nets + ["6.0.0.0/24"] * 5):
            self.db.register_device(f"old{i}", "pem", net=net)
        _age(self.db, 86400)
        gid = _seed(self.db)
        t0 = time.time()
        for i, net in enumerate(nets):
            self.db.record_report(gid, f"old{i}", reason="spam", net=net, now=t0 + i)
        self.assertTrue(self.game(gid)["hidden"])
        self.assertTrue(self.db.restore_game(gid, now=t0 + 10))
        # The same devices again, or any one more: still restored.
        for i, net in enumerate(nets):
            self.assertEqual(self.db.record_report(gid, f"old{i}", reason="spam", net=net, now=t0 + 20),
                             (True, False))
        self.assertEqual(self.db.record_report(gid, "old5", reason="spam", net="6.0.0.0/24", now=t0 + 21),
                         (True, False))
        self.assertFalse(self.game(gid)["hidden"])
        self.assertEqual(self.db.list_pending_review(), [])
        # A new wave from enough other devices and networks hides it again.
        more = ["7.0.0.0/24", "8.0.0.0/24", "9.0.0.0/24", "10.0.0.0/24"]
        for j, net in enumerate(more):
            self.db.register_device(f"late{j}", "pem", net=net)
        with self.db._lock:
            self.db._conn.execute("UPDATE devices SET first_seen = first_seen - 86400 WHERE device_id LIKE 'late%'")
            self.db._conn.commit()
        hidden = [self.db.record_report(gid, f"late{j}", reason="spam", net=net, now=t0 + 30)[1]
                  for j, net in enumerate(more)]
        self.assertEqual(hidden, [False, False, False, True])

    def test_rate_limits_are_per_device_and_per_network(self):
        db = CatalogDB(os.path.join(self.tmp, "r"), max_sessions_per_hour=2, max_sessions_per_net_hour=3)
        try:
            self.assertEqual([db.take_rate("session", "a", "n1") for _ in range(3)], [True, True, False])
            self.assertEqual([db.take_rate("session", "b", "n1") for _ in range(2)], [True, False])
            self.assertTrue(db.take_rate("session", "c", "n2"))
            # An hour later it's open again.
            self.assertTrue(db.take_rate("session", "a", "n1", now=time.time() + 3700))
        finally:
            db.close()

    def test_new_device_ids_per_network_are_capped(self):
        db = CatalogDB(os.path.join(self.tmp, "n"), max_new_devices_per_net_hour=3)
        try:
            states = [db.register_device(f"d{i}", "pem", net="7.7.7.0/24") for i in range(4)]
            self.assertEqual(states, ["ok"] * 3 + ["rate_limited"])
            self.assertEqual(db.register_device("d0", "pem", net="7.7.7.0/24"), "ok")
            self.assertEqual(db.register_device("e", "pem", net="8.8.8.0/24"), "ok")
        finally:
            db.close()

    def test_networks(self):
        self.assertEqual(network_of("192.168.1.77"), "192.168.1.0/24")
        self.assertEqual(network_of("::ffff:10.1.2.3"), "10.1.2.0/24")
        self.assertEqual(network_of("2001:db8:1:2:3:4:5:6"), "2001:db8:1:2::/64")
        self.assertEqual(network_of("garbage"), "garbage")

    def test_an_old_database_is_migrated(self):
        path = os.path.join(self.tmp, "old")
        os.makedirs(path)
        import sqlite3
        conn = sqlite3.connect(os.path.join(path, "catalog.db"))
        conn.executescript("""
            CREATE TABLE devices (device_id TEXT PRIMARY KEY, pubkey_pem TEXT NOT NULL,
                banned INTEGER NOT NULL DEFAULT 0, first_seen REAL NOT NULL, last_seen REAL NOT NULL);
            CREATE TABLE reports (id INTEGER PRIMARY KEY AUTOINCREMENT, game_id TEXT NOT NULL,
                device_id TEXT NOT NULL, reason TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL);
        """)
        conn.commit()
        conn.close()
        db = CatalogDB(path)
        try:
            self.assertEqual(db.register_device("a", "pem", net="1.0.0.0/24"), "ok")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
