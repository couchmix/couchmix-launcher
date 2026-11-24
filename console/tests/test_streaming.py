"""Offline unit tests for Milestone 024 Wave 4 Streaming Unification.

Covers:
  - Wake-on-LAN magic packet construction, broadcast send, and MAC validation.
  - PlayStationHostStore & CloudAccountStore 0700/0600 permissions, atomic
    writes, profile traversal rejection, and secret redaction.
  - ChiakiManager PS4/PS5 UDP discovery parsing, 8-digit PIN validation and
    pairing, unpair, wake, stream descriptor generation, and Home tile metadata.
  - CloudGamingManager xCloud & GeForce NOW catalogs (curated seeds + loopback
    remote catalog refresh + fallback), strict HTTPS origin validation,
    per-profile QR auth lifecycle, stream descriptors, and Home tile metadata.
"""

import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import streaming, urls  # noqa: E402


class FakeUDPSocket:
    """Deterministic fake UDP socket capturing options and sent datagrams."""

    def __init__(self, *, fail_send=False):
        self.fail_send = fail_send
        self.options = []
        self.sent = []
        self.closed = False

    def setsockopt(self, level, optname, value):
        self.options.append((level, optname, value))

    def sendto(self, data, addr):
        if self.fail_send:
            raise OSError("network unreachable")
        self.sent.append((data, addr))
        return len(data)

    def close(self):
        self.closed = True


class FakeCatalogServer:
    """Loopback HTTP server serving mock cloud gaming JSON catalogs."""

    def __init__(self, routes):
        self.routes = routes  # path -> (status_code, body_obj_or_bytes, content_type)
        self.requests = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parent.requests.append(self.path)
                entry = parent.routes.get(self.path)
                if not entry:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, body, ctype = entry
                raw = json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class WolAndRedactionTests(unittest.TestCase):
    def test_send_wol_colon_and_dash_mac_magic_packet(self):
        for mac in ("aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF"):
            with self.subTest(mac=mac):
                fake = FakeUDPSocket()
                ok = streaming.send_wol(mac, broadcast="192.168.1.255", port=9, sock_factory=lambda f=fake: f)
                self.assertTrue(ok)
                self.assertTrue(fake.closed)
                self.assertIn((socket.SOL_SOCKET, socket.SO_BROADCAST, 1), fake.options)
                self.assertEqual(len(fake.sent), 1)
                packet, addr = fake.sent[0]
                self.assertEqual(addr, ("192.168.1.255", 9))
                self.assertEqual(len(packet), 102)
                expected = b"\xff" * 6 + bytes.fromhex("aabbccddeeff") * 16
                self.assertEqual(packet, expected)

    def test_send_wol_rejects_invalid_mac_port_and_broadcast(self):
        bad_macs = (
            "",
            None,
            12345,
            "AA:BB:CC:DD:EE",
            "AA:BB:CC:DD:EE:FF:00",
            "AA:BB-CC:DD:EE:FF",
            "GG:BB:CC:DD:EE:FF",
            "AABBCCDDEEFF",
            "AA:BB:CC:DD:EE:FF\n",
        )
        for bad in bad_macs:
            with self.subTest(bad_mac=bad):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    streaming.send_wol(bad, sock_factory=FakeUDPSocket)
                self.assertEqual(ctx.exception.code, "invalid_mac")

        with self.assertRaises(streaming.StreamingError) as ctx:
            streaming.send_wol("AA:BB:CC:DD:EE:FF", port=0, sock_factory=FakeUDPSocket)
        self.assertEqual(ctx.exception.code, "invalid_port")

        with self.assertRaises(streaming.StreamingError) as ctx:
            streaming.send_wol("AA:BB:CC:DD:EE:FF", port=True, sock_factory=FakeUDPSocket)
        self.assertEqual(ctx.exception.code, "invalid_port")

        with self.assertRaises(streaming.StreamingError) as ctx:
            streaming.send_wol("AA:BB:CC:DD:EE:FF", broadcast="not-an-ip", sock_factory=FakeUDPSocket)
        self.assertEqual(ctx.exception.code, "invalid_broadcast")

    def test_send_wol_socket_oserror_returns_false(self):
        fake = FakeUDPSocket(fail_send=True)
        self.assertFalse(streaming.send_wol("AA:BB:CC:DD:EE:FF", sock_factory=lambda: fake))
        self.assertTrue(fake.closed)

    def test_redact_deep_scrubs_all_sensitive_fields_and_preserves_safe_keys(self):
        payload = {
            "host_id": "aabbccddeeff",
            "pinned": True,
            "regist_key": "0123456789abcdef",
            "rp_key": "fedcba98765432100123456789abcdef",
            "psn_token": "psn_super_secret",
            "pin": "87654321",
            "nested": {
                "access_token": "tok_access_1",
                "refresh_token": "tok_refresh_2",
                "session_token": "tok_sess_3",
                "Authorization": "Bearer secret_bearer_xyz",
                "client_secret": "shh_secret",
                "safe_title": "Halo Infinite",
            },
            "list_vals": [
                "Bearer inline_tok_999",
                "https://example.com/auth?access_token=leak123&ok=1",
                "regist_key=deadbeef00112233",
            ],
            "tuple_val": ("ok", {"secret": "top_secret"}),
        }
        cleaned = streaming.redact(payload)
        dumped = json.dumps(cleaned)

        for leaked in (
            "0123456789abcdef",
            "fedcba98765432100123456789abcdef",
            "psn_super_secret",
            "87654321",
            "tok_access_1",
            "tok_refresh_2",
            "tok_sess_3",
            "secret_bearer_xyz",
            "shh_secret",
            "inline_tok_999",
            "leak123",
            "deadbeef00112233",
            "top_secret",
        ):
            self.assertNotIn(leaked, dumped)

        self.assertEqual(cleaned["host_id"], "aabbccddeeff")
        self.assertIs(cleaned["pinned"], True)
        self.assertEqual(cleaned["nested"]["safe_title"], "Halo Infinite")
        self.assertEqual(cleaned["regist_key"], "[REDACTED]")
        self.assertEqual(cleaned["rp_key"], "[REDACTED]")
        self.assertEqual(cleaned["pin"], "[REDACTED]")
        self.assertIsInstance(cleaned["tuple_val"], tuple)
        self.assertEqual(cleaned["tuple_val"][1]["secret"], "[REDACTED]")


class StorePermissionsAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-stream-store-")
        self.accounts = os.path.join(self.tmp, "accounts")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_playstation_host_store_0700_0600_atomic_and_public_projection(self):
        store = streaming.PlayStationHostStore(self.accounts)
        pub = store.upsert({
            "host_id": "aabbccddeeff",
            "host_name": "Living Room PS5",
            "host_type": "ps5",
            "host_ip": "192.168.1.42",
            "mac": "AA:BB:CC:DD:EE:FF",
            "psn_account_id": "AAAAAAAAAAA=",
            "regist_key": "1122334455667788",
            "rp_key": "00112233445566778899aabbccddeeff",
            "paired_at": "2026-11-24T00:00:00Z",
        })

        # Public view strips regist_key and rp_key
        self.assertNotIn("regist_key", pub)
        self.assertNotIn("rp_key", pub)
        self.assertEqual(pub["host_id"], "aabbccddeeff")
        self.assertEqual(pub["host_name"], "Living Room PS5")

        # Stored outside saves/ at <accounts_root>/streaming/consoles.json with 0700/0600
        expected_dir = os.path.join(self.accounts, "streaming")
        expected_file = os.path.join(expected_dir, "consoles.json")
        self.assertEqual(store.path, expected_file)
        self.assertTrue(os.path.isfile(expected_file))
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(expected_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(expected_file).st_mode), 0o600)

        # No leftover .tmp files
        leftovers = [fn for fn in os.listdir(expected_dir) if ".tmp-" in fn]
        self.assertEqual(leftovers, [])

        # list_hosts and get default to public view; include_secrets exposes keys internally
        listed = store.list_hosts()
        self.assertEqual(len(listed), 1)
        self.assertNotIn("regist_key", listed[0])
        self.assertNotIn("rp_key", listed[0])

        secret_rec = store.get("aabbccddeeff", include_secrets=True)
        self.assertEqual(secret_rec["regist_key"], "1122334455667788")
        self.assertEqual(secret_rec["rp_key"], "00112233445566778899aabbccddeeff")

        self.assertTrue(store.remove("aabbccddeeff"))
        self.assertFalse(store.remove("aabbccddeeff"))
        self.assertEqual(store.list_hosts(), [])

    def test_cloud_account_store_0700_0600_per_profile_and_redaction(self):
        store = streaming.CloudAccountStore(self.accounts)
        res = store.save_provider(
            "default",
            "xcloud",
            username="MasterChief",
            access_token="xcloud_secret_access_999",
            refresh_token="xcloud_secret_refresh_888",
            session_token="xcloud_secret_session_777",
        )
        self.assertTrue(res["linked"])
        self.assertEqual(res["username"], "MasterChief")
        self.assertNotIn("access_token", res)
        self.assertNotIn("refresh_token", res)
        self.assertNotIn("session_token", res)

        prof_dir = os.path.join(self.accounts, "default")
        cloud_file = os.path.join(prof_dir, "cloud.json")
        self.assertTrue(os.path.isfile(cloud_file))
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(prof_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(cloud_file).st_mode), 0o600)

        # Public status never leaks tokens and separates profiles cleanly
        pub_default = store.public_status("default")
        dumped = json.dumps(pub_default)
        self.assertNotIn("xcloud_secret_access_999", dumped)
        self.assertNotIn("xcloud_secret_refresh_888", dumped)
        self.assertNotIn("xcloud_secret_session_777", dumped)
        self.assertTrue(pub_default["xcloud"]["linked"])
        self.assertEqual(pub_default["xcloud"]["username"], "MasterChief")
        self.assertFalse(pub_default["gfn"]["linked"])
        self.assertIsNone(pub_default["gfn"]["username"])

        pub_p2 = store.public_status("player2")
        self.assertFalse(pub_p2["xcloud"]["linked"])
        self.assertFalse(pub_p2["gfn"]["linked"])

        # Profile traversal rejected
        for bad_pid in ("../escape", "a/b", "", ".hidden", "bad space"):
            with self.subTest(bad_pid=bad_pid):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    store.public_status(bad_pid)
                self.assertEqual(ctx.exception.code, "invalid_profile")

        # Removing last provider cleans up cloud.json
        self.assertTrue(store.remove_provider("default", "xcloud"))
        self.assertFalse(os.path.exists(cloud_file))
        self.assertFalse(store.remove_provider("default", "xcloud"))


class ChiakiManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-chiaki-test-")
        self.accounts = os.path.join(self.tmp, "accounts")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_discover_parses_ps5_and_ps4_udp_responses_and_handles_errors(self):
        seen_probes = []

        def fake_probe(payload, port, timeout_s):
            seen_probes.append((payload, port, timeout_s))
            if port == streaming.PS5_DISCOVERY_PORT:
                return [
                    (
                        (
                            b"HTTP/1.1 200 Ok\r\n"
                            b"host-id:A1B2C3D4E5F6\r\n"
                            b"host-type:PS5\r\n"
                            b"host-name:Living Room PS5\r\n"
                            b"host-request-port:997\r\n"
                            b"device-discovery-protocol-version:00030010\r\n"
                            b"running-app-name:Astro Bot\r\n"
                        ),
                        ("192.168.1.50", 9302),
                    ),
                ]
            if port == streaming.PS4_DISCOVERY_PORT:
                return [
                    (
                        (
                            b"HTTP/1.1 620 Server Standby\n"
                            b"host-id:112233445566\n"
                            b"host-type:PS4\n"
                            b"host-name:Bedroom PS4\n"
                            b"host-request-port:997\n"
                            b"device-discovery-protocol-version:00020020\n"
                        ),
                        ("192.168.1.60", 987),
                    ),
                ]
            return []

        mgr = streaming.ChiakiManager(self.accounts, udp_probe=fake_probe)
        found = mgr.discover(timeout_s=0.5)

        # Both PS5 (9302) and PS4 (987) probes sent with proper protocol versions
        self.assertEqual(len(seen_probes), 2)
        self.assertEqual(seen_probes[0][1], 9302)
        self.assertIn(b"device-discovery-protocol-version:00030010", seen_probes[0][0])
        self.assertEqual(seen_probes[1][1], 987)
        self.assertIn(b"device-discovery-protocol-version:00020020", seen_probes[1][0])

        self.assertEqual(len(found), 2)
        # Ready consoles sort ahead of Standby consoles
        ps5, ps4 = found[0], found[1]
        self.assertEqual(ps5["host_id"], "a1b2c3d4e5f6")
        self.assertEqual(ps5["host_name"], "Living Room PS5")
        self.assertEqual(ps5["host_type"], "ps5")
        self.assertEqual(ps5["host_ip"], "192.168.1.50")
        self.assertEqual(ps5["host_request_port"], 997)
        self.assertEqual(ps5["running_app_name"], "Astro Bot")
        self.assertEqual(ps5["status"], "Ready")
        self.assertEqual(ps5["mac"], "A1:B2:C3:D4:E5:F6")
        self.assertFalse(ps5["paired"])

        self.assertEqual(ps4["host_id"], "112233445566")
        self.assertEqual(ps4["host_type"], "ps4")
        self.assertEqual(ps4["status"], "Standby")
        self.assertIsNone(ps4["running_app_name"])
        self.assertEqual(ps4["mac"], "11:22:33:44:55:66")

        # Graceful [] when UDP raises OSError
        def failing_probe(payload, port, timeout_s):
            raise OSError("network down")

        mgr_fail = streaming.ChiakiManager(self.accounts, udp_probe=failing_probe)
        self.assertEqual(mgr_fail.discover(), [])

    def test_pair_pin_validation_wake_descriptor_and_home_tile(self):
        captured = {}

        def fake_register(*, host_ip, host_type, pin, psn_account_id):
            captured["args"] = (host_ip, host_type, pin, psn_account_id)
            return {
                "host_id": "A1B2C3D4E5F6",
                "regist_key": "deadbeef12345678",
                "rp_key": "0123456789abcdef0123456789abcdef",
            }

        mgr = streaming.ChiakiManager(self.accounts, register_fn=fake_register)

        # Invalid PINs strictly rejected (including non-ASCII digits, wrong length, int)
        for bad_pin in ("", "1234567", "123456789", "1234abcd", 12345678, "1234 5678", "\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668"):
            with self.subTest(bad_pin=bad_pin):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    mgr.pair_host("192.168.1.50", "ps5", bad_pin, "AAAAAAAAAAA=")
                self.assertEqual(ctx.exception.code, "invalid_pin")

        # Invalid host_ip / host_type / psn_account_id rejected
        for bad_host in ("http://192.168.1.50", "192.168.1.999", "ps5 host", ""):
            with self.subTest(bad_host=bad_host):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    mgr.pair_host(bad_host, "ps5", "12345678", "AAAAAAAAAAA=")
                self.assertEqual(ctx.exception.code, "invalid_host")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.pair_host("192.168.1.50", "ps3", "12345678", "AAAAAAAAAAA=")
        self.assertEqual(ctx.exception.code, "invalid_host_type")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.pair_host("192.168.1.50", "ps5", "12345678", "bad id with spaces")
        self.assertEqual(ctx.exception.code, "invalid_psn_account_id")

        # Valid pairing persists 0600 secrets and returns redacted public dict
        pub = mgr.pair_host(
            "192.168.1.50",
            "ps5",
            "01234567",
            "AAAAAAAAAAA=",
            host_name="Living Room PS5",
            mac="a1:b2:c3:d4:e5:f6",
        )
        self.assertEqual(captured["args"], ("192.168.1.50", "ps5", "01234567", "AAAAAAAAAAA="))
        self.assertEqual(pub["host_id"], "a1b2c3d4e5f6")
        self.assertEqual(pub["host_name"], "Living Room PS5")
        self.assertEqual(pub["mac"], "A1:B2:C3:D4:E5:F6")
        self.assertNotIn("regist_key", pub)
        self.assertNotIn("rp_key", pub)
        self.assertNotIn("pin", pub)
        self.assertNotIn("01234567", json.dumps(pub))
        self.assertNotIn("deadbeef12345678", json.dumps(pub))

        # Default offline pairing (register_fn=None) also works cleanly
        mgr_default = streaming.ChiakiManager(self.accounts)
        ps4_pub = mgr_default.pair_host("192.168.1.60", "ps4", "87654321", "psn-user-4", host_name="Bedroom PS4")
        self.assertEqual(ps4_pub["host_type"], "ps4")
        self.assertNotIn("regist_key", ps4_pub)
        self.assertNotIn("rp_key", ps4_pub)

        # Wake sends WoL magic packet for paired console
        fake_sock = FakeUDPSocket()
        self.assertTrue(mgr.wake_host("a1b2c3d4e5f6", sock_factory=lambda: fake_sock))
        self.assertEqual(len(fake_sock.sent), 1)
        self.assertEqual(fake_sock.sent[0][0], b"\xff" * 6 + bytes.fromhex("a1b2c3d4e5f6") * 16)

        # Stream descriptor for PS5 1080p60 uses h265; PS4 1080p60 falls back to h264
        desc_ps5 = mgr.build_stream_descriptor("a1b2c3d4e5f6", preset="1080p60")
        self.assertEqual(desc_ps5["host"], "192.168.1.50")
        self.assertEqual(desc_ps5["host_type"], "ps5")
        self.assertEqual(desc_ps5["resolution"], "1080p")
        self.assertEqual(desc_ps5["fps"], 60)
        self.assertEqual(desc_ps5["bitrate"], 15000)
        self.assertEqual(desc_ps5["codec"], "h265")
        self.assertEqual(desc_ps5["regist_key"], "deadbeef12345678")
        self.assertEqual(desc_ps5["rp_key"], "0123456789abcdef0123456789abcdef")

        desc_ps4 = mgr_default.build_stream_descriptor(ps4_pub["host_id"], preset="1080p60")
        self.assertEqual(desc_ps4["codec"], "h264")
        self.assertEqual(desc_ps4["resolution"], "1080p")
        self.assertEqual(desc_ps4["fps"], 60)

        # Invalid preset / missing host raises StreamingError
        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_stream_descriptor("a1b2c3d4e5f6", preset="4k120")
        self.assertEqual(ctx.exception.code, "invalid_preset")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_stream_descriptor("nonexistent-ps5")
        self.assertEqual(ctx.exception.code, "host_not_found")

        # Home tile metadata
        tile = mgr.make_home_tile_metadata("a1b2c3d4e5f6", preset="720p60")
        self.assertEqual(tile["canonical_id"], "chiaki://a1b2c3d4e5f6")
        self.assertEqual(tile["id"], urls.game_id("chiaki://a1b2c3d4e5f6"))
        self.assertEqual(tile["runtime"], "couchmix-chiaki")
        self.assertEqual(tile["adapter"], "chiaki-ps")
        self.assertTrue(tile["source"]["stream_only"])
        self.assertEqual(tile["source"]["kind"], "chiaki")
        self.assertEqual(tile["source"]["host_id"], "a1b2c3d4e5f6")
        self.assertEqual(tile["source"]["host_name"], "Living Room PS5")
        self.assertEqual(tile["source"]["host_type"], "ps5")
        self.assertEqual(tile["source"]["host_ip"], "192.168.1.50")
        self.assertNotIn("deadbeef12345678", json.dumps(tile))
        self.assertNotIn("0123456789abcdef0123456789abcdef", json.dumps(tile))

        # Unpair removes host
        self.assertTrue(mgr.remove_host("a1b2c3d4e5f6"))
        self.assertIsNone(mgr.get_host("a1b2c3d4e5f6"))
        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.wake_host("a1b2c3d4e5f6", sock_factory=FakeUDPSocket)
        self.assertEqual(ctx.exception.code, "host_not_found")

    def test_pair_host_propagates_register_fn_failure(self):
        def reject_pin(**kwargs):
            raise streaming.StreamingError("pair_failed", "PlayStation rejected PIN")

        mgr = streaming.ChiakiManager(self.accounts, register_fn=reject_pin)
        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.pair_host("192.168.1.50", "ps5", "99999999", "AAAAAAAAAAA=")
        self.assertEqual(ctx.exception.code, "pair_failed")
        self.assertEqual(mgr.list_hosts(), [])


class CloudGamingManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-cloud-test-")
        self.accounts = os.path.join(self.tmp, "accounts")
        self.caches = os.path.join(self.tmp, "caches")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_validate_cloud_url_strict_origin_allowlist(self):
        # Valid origins pass
        self.assertEqual(
            streaming.validate_cloud_url("xcloud", "https://www.xbox.com/en-US/play/games/halo-infinite/9PP5G1F0C2B6"),
            "https://www.xbox.com/en-US/play/games/halo-infinite/9PP5G1F0C2B6",
        )
        self.assertEqual(
            streaming.validate_cloud_url("gfn", "https://play.geforcenow.com/games?game-id=cyberpunk-2077"),
            "https://play.geforcenow.com/games?game-id=cyberpunk-2077",
        )

        # Malicious / non-allowlisted URLs rejected
        bad_cases = (
            ("xcloud", "http://www.xbox.com/en-US/play/games/halo-infinite/1"),
            ("xcloud", "https://evil.com/play"),
            ("xcloud", "https://www.xbox.com.evil.com/play"),
            ("xcloud", "https://play.geforcenow.com/games?game-id=1"),
            ("xcloud", "https://user:pass@www.xbox.com/play"),
            ("xcloud", "https://www.xbox.com@evil.com/play"),
            ("xcloud", "https://www.xbox.com/play?foo=bar@baz"),
            ("xcloud", "https://www.xbox.com:443/play"),
            ("xcloud", "https://www.xbox.com/play with space"),
            ("xcloud", "https://www.xbox.com/play\r\nX-Inject: 1"),
            ("xcloud", "https://www.xbox.com/play\x00evil"),
            ("xcloud", "https://www.xbox.com/play/../escape"),
            ("xcloud", "https://www.xbox.com\\@evil.com/play"),
            ("gfn", "http://play.geforcenow.com/games?game-id=1"),
            ("gfn", "https://www.xbox.com/en-US/play"),
            ("gfn", "https://play.geforcenow.com.attacker.tld/games"),
            ("gfn", "https://play.geforcenow.com/games\tbad"),
        )
        for prov, bad_url in bad_cases:
            with self.subTest(provider=prov, url=bad_url):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    streaming.validate_cloud_url(prov, bad_url)
                self.assertEqual(ctx.exception.code, "disallowed_url")

    def test_curated_seed_catalogs_and_remote_catalog_filtering_and_cache(self):
        mgr = streaming.CloudGamingManager(self.accounts, cache_dir=self.caches)

        xcloud_games = mgr.list_games("xcloud")
        gfn_games = mgr.list_games("gfn")
        self.assertEqual(len(xcloud_games), 12)
        self.assertEqual(len(gfn_games), 10)

        xcloud_titles = {g["title"] for g in xcloud_games}
        for expected in (
            "Halo Infinite", "Forza Horizon 5", "Hades", "Hollow Knight: Voidheart Edition",
            "Hi-Fi RUSH", "Ori and the Will of the Wisps", "Pentiment", "Vampire Survivors",
            "Dead Cells", "Sea of Thieves", "Grounded", "Stardew Valley",
        ):
            self.assertIn(expected, xcloud_titles)

        gfn_titles = {g["title"] for g in gfn_games}
        for expected in (
            "Cyberpunk 2077", "Baldur's Gate 3", "Elden Ring", "Witcher 3: Wild Hunt",
            "Control", "Rocket League", "Apex Legends", "Destiny 2", "Hades II", "No Man's Sky",
        ):
            self.assertIn(expected, gfn_titles)

        # Every seed launch URL passes strict validation
        for g in xcloud_games:
            streaming.validate_cloud_url("xcloud", g["launch_url"])
            self.assertEqual(g["adapter"], "cloud-xcloud")
            self.assertTrue(g["stream_only"])
        for g in gfn_games:
            streaming.validate_cloud_url("gfn", g["launch_url"])
            self.assertEqual(g["adapter"], "cloud-gfn")
            self.assertTrue(g["stream_only"])

        # Remote catalog fetch + malicious entry filtering + TTL caching + fallback
        srv = FakeCatalogServer({
            "/xcloud.json": (
                200,
                {
                    "games": [
                        {
                            "game_id": "remote-halo",
                            "title": "Halo Remote",
                            "launch_url": "https://www.xbox.com/en-US/play/games/halo-remote/123",
                        },
                        {
                            "game_id": "evil-game",
                            "title": "Phishing Game",
                            "launch_url": "https://evil.example/steal",
                        },
                    ]
                },
                "application/json",
            ),
            "/broken.json": (500, b"server error", "text/plain"),
        })
        try:
            remote_mgr = streaming.CloudGamingManager(
                self.accounts,
                cache_dir=self.caches,
                catalog_urls={
                    "xcloud": f"{srv.base}/xcloud.json",
                    "gfn": f"{srv.base}/broken.json",
                },
                allow_private=True,
                ttl_s=60.0,
            )
            fetched = remote_mgr.list_games("xcloud")
            self.assertEqual([g["game_id"] for g in fetched], ["remote-halo"])
            self.assertEqual(srv.requests.count("/xcloud.json"), 1)

            # Second call served from TTL cache
            cached = remote_mgr.list_games("xcloud")
            self.assertEqual([g["game_id"] for g in cached], ["remote-halo"])
            self.assertEqual(srv.requests.count("/xcloud.json"), 1)

            # force=True refreshes from remote
            refreshed = remote_mgr.list_games("xcloud", force=True)
            self.assertEqual([g["game_id"] for g in refreshed], ["remote-halo"])
            self.assertEqual(srv.requests.count("/xcloud.json"), 2)

            # Broken remote catalog cleanly falls back to curated GFN seeds
            fallback_gfn = remote_mgr.list_games("gfn")
            self.assertEqual(len(fallback_gfn), 10)
        finally:
            srv.close()

    def test_qr_auth_lifecycle_descriptors_and_home_tiles(self):
        mgr = streaming.CloudGamingManager(self.accounts, cache_dir=self.caches)

        # Start QR auth
        sess = mgr.start_auth("default", "xcloud")
        self.assertEqual(sess["provider"], "xcloud")
        self.assertEqual(sess["state"], "pending")
        self.assertTrue(sess["verification_uri"].startswith("https://www.xbox.com/"))
        self.assertTrue(sess["qr_url"].startswith("https://www.xbox.com/"))
        self.assertTrue(sess["device_code"])
        self.assertRegex(sess["user_code"], r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")

        st_pending = mgr.status("default")
        self.assertFalse(st_pending["xcloud"]["linked"])
        self.assertTrue(st_pending["xcloud"]["auth_pending"])
        self.assertFalse(st_pending["gfn"]["auth_pending"])
        self.assertNotIn(sess["device_code"], json.dumps(st_pending))

        # Cancel QR auth
        cancelled = mgr.cancel_auth("default", "xcloud")
        self.assertTrue(cancelled["cancelled"])
        self.assertFalse(mgr.status("default")["xcloud"]["auth_pending"])

        # Complete QR auth -> 0600 storage + public status without tokens
        mgr.start_auth("default", "gfn")
        linked = mgr.complete_auth("default", "gfn", "GeForcePlayer", "gfn_secret_token_abc")
        self.assertTrue(linked["linked"])
        self.assertEqual(linked["username"], "GeForcePlayer")
        self.assertNotIn("gfn_secret_token_abc", json.dumps(linked))

        st = mgr.status("default")
        self.assertTrue(st["gfn"]["linked"])
        self.assertEqual(st["gfn"]["username"], "GeForcePlayer")
        self.assertFalse(st["gfn"]["auth_pending"])
        self.assertNotIn("gfn_secret_token_abc", json.dumps(st))

        # Stream descriptors & Home tiles for both providers
        x_desc = mgr.build_stream_descriptor("xcloud", "halo-infinite", preset="1080p60")
        self.assertEqual(x_desc["provider"], "xcloud")
        self.assertEqual(x_desc["game_id"], "halo-infinite")
        self.assertEqual(x_desc["preset"], "1080p60")
        self.assertTrue(x_desc["url"].startswith("https://www.xbox.com/"))

        g_desc = mgr.build_stream_descriptor("gfn", "cyberpunk-2077", preset="720p60")
        self.assertEqual(g_desc["provider"], "gfn")
        self.assertEqual(g_desc["game_id"], "cyberpunk-2077")
        self.assertEqual(g_desc["preset"], "720p60")
        self.assertTrue(g_desc["url"].startswith("https://play.geforcenow.com/"))

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_stream_descriptor("xcloud", "halo-infinite", preset="4k")
        self.assertEqual(ctx.exception.code, "invalid_preset")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_stream_descriptor("xcloud", "unknown-game")
        self.assertEqual(ctx.exception.code, "game_not_found")

        x_tile = mgr.make_home_tile_metadata("xcloud", "halo-infinite", preset="1080p60")
        self.assertEqual(x_tile["canonical_id"], "cloud://xcloud/halo-infinite")
        self.assertEqual(x_tile["id"], urls.game_id("cloud://xcloud/halo-infinite"))
        self.assertEqual(x_tile["runtime"], "couchmix-cloud")
        self.assertEqual(x_tile["adapter"], "cloud-xcloud")
        self.assertEqual(x_tile["source"]["kind"], "cloud")
        self.assertEqual(x_tile["source"]["provider"], "xcloud")
        self.assertEqual(x_tile["source"]["game_id"], "halo-infinite")
        self.assertEqual(x_tile["source"]["title"], "Halo Infinite")
        self.assertTrue(x_tile["source"]["launch_url"].startswith("https://www.xbox.com/"))
        self.assertTrue(x_tile["source"]["stream_only"])

        g_tile = mgr.make_home_tile_metadata("gfn", "elden-ring", preset="1080p60")
        self.assertEqual(g_tile["canonical_id"], "cloud://gfn/elden-ring")
        self.assertEqual(g_tile["id"], urls.game_id("cloud://gfn/elden-ring"))
        self.assertEqual(g_tile["runtime"], "couchmix-cloud")
        self.assertEqual(g_tile["adapter"], "cloud-gfn")
        self.assertEqual(g_tile["source"]["provider"], "gfn")
        self.assertTrue(g_tile["source"]["launch_url"].startswith("https://play.geforcenow.com/"))

        # Malicious game_hint launch_url is rejected even for a known game
        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.make_home_tile_metadata(
                "gfn",
                "elden-ring",
                game_hint={"launch_url": "https://evil.example/elden-ring"},
            )
        self.assertEqual(ctx.exception.code, "disallowed_url")

        # Sign out clears provider credentials
        out = mgr.sign_out("default", "gfn")
        self.assertFalse(out["linked"])
        self.assertFalse(mgr.status("default")["gfn"]["linked"])


if __name__ == "__main__":
    unittest.main()
