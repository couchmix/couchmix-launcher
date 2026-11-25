"""Offline unit tests for Milestone 024 Wave 4 Streaming Unification.

Covers:
  - Pure-stdlib FIPS-197 AES-128 & CFB-128 verification (NIST Appendix B test vector).
  - Wake-on-LAN magic packet construction, broadcast send, and MAC validation.
  - Real PlayStation DDP `WAKEUP * HTTP/1.1` packet construction & UDP send to 9302 (PS5) / 987 (PS4).
  - PlayStationHostStore & CloudAccountStore 0700/0600 permissions, atomic
    writes, profile traversal rejection, and secret redaction.
  - ChiakiManager PS4/PS5 UDP discovery parsing, real TCP 9295 AES-128-CFB RP-Regist
    handshake (succeeding against mock console, failing honestly with `pair_failed` when
    unreachable or PIN rejected — zero fake local key fallback), single-source-of-truth
    separation of non-secret `build_stream_descriptor()` vs transient `build_launch_credentials()`,
    and Home tile metadata.
  - CloudGamingManager honest xCloud & GeForce NOW entry URLs (no fake `?code=` QR URLs,
    no fabricated GFN slugs), per-profile `0700` browser session directory (`profile_dir`)
    genuinely wiped on `sign_out()`, strict HTTPS origin validation, and remote catalog caching.
"""

import base64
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


class FakePSRegistServer:
    """Loopback TCP server implementing the PlayStation RP-Regist AES-128-CFB endpoint."""

    def __init__(self, *, host_type="ps5", expected_pin="12345678",
                 regist_key="a1b2c3d4e5f60718", rp_key="00112233445566778899aabbccddeeff",
                 mac="AA:BB:CC:DD:EE:FF", nickname="Living Room PS5"):
        self.host_type = host_type
        self.expected_pin = expected_pin
        self.regist_key = regist_key
        self.rp_key = rp_key
        self.mac = mac
        self.nickname = nickname
        self.received_requests = []
        self._stop = threading.Event()

        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _handle(self, conn):
        try:
            conn.settimeout(2.0)
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
            sep = buf.find(b"\r\n\r\n")
            if sep < 0:
                return
            head = buf[:sep].decode("ascii", "replace")
            body = buf[sep + 4:]
            hdrs = streaming._parse_regist_kv_headers(head)
            cl = int(hdrs.get("content-length") or 0)
            while len(body) < cl:
                chunk = conn.recv(cl - len(body))
                if not chunk:
                    break
                body += chunk

            req_line = head.splitlines()[0]
            self.received_requests.append((req_line, hdrs, body))
            if len(body) < 16:
                conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                return

            bright = body[:16]
            enc_inner = body[16:]
            key, iv = streaming._derive_regist_cipher_key_iv(self.host_type, self.expected_pin, bright)
            dec = streaming._aes128_cfb_decrypt(key, iv, enc_inner).decode("ascii", "replace")
            if "Client-Type: vr" not in dec or "Np-AccountId:" not in dec:
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return

            mac_hdr = "PS5-Mac" if self.host_type == "ps5" else "PS4-Mac"
            nick_hdr = "PS5-Nickname" if self.host_type == "ps5" else "PS4-Nickname"
            resp_inner = (
                f"RP-RegistKey: {self.regist_key}\r\n"
                f"RP-Key: {self.rp_key}\r\n"
                f"{mac_hdr}: {self.mac}\r\n"
                f"{nick_hdr}: {self.nickname}\r\n"
            ).encode("ascii")
            enc_resp = streaming._aes128_cfb_encrypt(key, iv, resp_inner)
            http_resp = (
                "HTTP/1.1 200 OK\r\n"
                f"Content-Length: {len(enc_resp)}\r\n"
                "Connection: close\r\n"
                "\r\n"
            ).encode("ascii") + enc_resp
            conn.sendall(http_resp)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self._handle(conn)

    def close(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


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


class AesAndWolAndRedactionTests(unittest.TestCase):
    def test_pure_stdlib_aes128_nist_fips197_vector_and_cfb(self):
        # Official NIST FIPS-197 Appendix B test vector
        key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
        pt = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
        expected_ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")
        self.assertEqual(streaming._aes128_encrypt_block(key, pt), expected_ct)

        iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        msg = b"Client-Type: vr\r\nNp-AccountId: AAAAAAAAAAA=\r\n"
        ct = streaming._aes128_cfb_encrypt(key, iv, msg)
        self.assertNotEqual(ct, msg)
        self.assertEqual(streaming._aes128_cfb_decrypt(key, iv, ct), msg)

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
            "morning": "secret_morning_b64==",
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
            "secret_morning_b64==",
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

        self.assertNotIn("regist_key", pub)
        self.assertNotIn("rp_key", pub)
        self.assertEqual(pub["host_id"], "aabbccddeeff")
        self.assertEqual(pub["host_name"], "Living Room PS5")

        expected_dir = os.path.join(self.accounts, "streaming")
        expected_file = os.path.join(expected_dir, "consoles.json")
        self.assertEqual(store.path, expected_file)
        self.assertTrue(os.path.isfile(expected_file))
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(expected_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(expected_file).st_mode), 0o600)

        leftovers = [fn for fn in os.listdir(expected_dir) if ".tmp-" in fn]
        self.assertEqual(leftovers, [])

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

    def test_cloud_account_store_0700_0600_and_browser_profile_dir(self):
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

        prof_dir = os.path.join(self.accounts, "default")
        cloud_file = os.path.join(prof_dir, "cloud.json")
        self.assertTrue(os.path.isfile(cloud_file))
        self.assertEqual(stat.S_IMODE(os.stat(self.accounts).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(prof_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(cloud_file).st_mode), 0o600)

        # Browser session profile dir created at 0700 under <accounts>/<profile>/cloud-profile/<provider>
        browser_dir = store.profile_dir("default", "xcloud", create=True)
        self.assertEqual(browser_dir, os.path.join(self.accounts, "default", "cloud-profile", "xcloud"))
        self.assertEqual(stat.S_IMODE(os.stat(browser_dir).st_mode), 0o700)
        self.assertFalse(store.has_browser_session("default", "xcloud"))
        cookie_file = os.path.join(browser_dir, "Cookies")
        with open(cookie_file, "wb") as f:
            f.write(b"MS_SESSION_COOKIE")
        self.assertTrue(store.has_browser_session("default", "xcloud"))

        pub_default = store.public_status("default")
        dumped = json.dumps(pub_default)
        self.assertNotIn("xcloud_secret_access_999", dumped)
        self.assertTrue(pub_default["xcloud"]["linked"])
        self.assertTrue(pub_default["xcloud"]["has_browser_session"])
        self.assertEqual(pub_default["xcloud"]["profile_dir"], browser_dir)
        self.assertFalse(pub_default["gfn"]["linked"])

        pub_p2 = store.public_status("player2")
        self.assertFalse(pub_p2["xcloud"]["linked"])
        self.assertFalse(pub_p2["xcloud"]["has_browser_session"])

        for bad_pid in ("../escape", "a/b", "", ".hidden", "bad space"):
            with self.subTest(bad_pid=bad_pid):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    store.public_status(bad_pid)
                self.assertEqual(ctx.exception.code, "invalid_profile")

        # Removing provider removes cloud.json AND wipes browser profile directory!
        self.assertTrue(store.remove_provider("default", "xcloud"))
        self.assertFalse(os.path.exists(cloud_file))
        self.assertFalse(os.path.exists(browser_dir))
        self.assertFalse(os.path.exists(cookie_file))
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

        self.assertEqual(len(seen_probes), 2)
        self.assertEqual(seen_probes[0][1], 9302)
        self.assertIn(b"device-discovery-protocol-version:00030010", seen_probes[0][0])
        self.assertEqual(seen_probes[1][1], 987)
        self.assertIn(b"device-discovery-protocol-version:00020020", seen_probes[1][0])

        self.assertEqual(len(found), 2)
        ps5, ps4 = found[0], found[1]
        self.assertEqual(ps5["host_id"], "a1b2c3d4e5f6")
        self.assertEqual(ps5["host_name"], "Living Room PS5")
        self.assertEqual(ps5["host_type"], "ps5")
        self.assertEqual(ps5["host_ip"], "192.168.1.50")
        self.assertEqual(ps5["status"], "Ready")
        self.assertEqual(ps5["mac"], "A1:B2:C3:D4:E5:F6")

        self.assertEqual(ps4["host_id"], "112233445566")
        self.assertEqual(ps4["host_type"], "ps4")
        self.assertEqual(ps4["status"], "Standby")

        def failing_probe(payload, port, timeout_s):
            raise OSError("network down")

        mgr_fail = streaming.ChiakiManager(self.accounts, udp_probe=failing_probe)
        self.assertEqual(mgr_fail.discover(), [])

    def test_real_tcp_rp_regist_handshake_and_honest_pair_failed_without_fake_fallback(self):
        # 1. No fake local key derivation exists anymore!
        self.assertFalse(hasattr(streaming, "derive_chiaki_keys"))

        # 2. Unreachable console fails honestly with pair_failed (zero fake keys persisted)
        class RefusedSocket:
            def settimeout(self, t):
                pass

            def connect(self, addr):
                raise ConnectionRefusedError("connection refused")

            def close(self):
                pass

        mgr_unreach = streaming.ChiakiManager(
            self.accounts,
            regist_timeout=1.0,
            regist_sock_factory=RefusedSocket,
        )
        with self.assertRaises(streaming.StreamingError) as ctx_ref:
            mgr_unreach.pair_host("127.0.0.1", "ps5", "12345678", "AAAAAAAAAAA=")
        self.assertEqual(ctx_ref.exception.code, "pair_failed")
        self.assertEqual(mgr_unreach.list_hosts(), [])

        # 3. Real TCP AES-128-CFB handshake against mock PS5 registration server
        ps5_srv = FakePSRegistServer(host_type="ps5", expected_pin="24681357")
        try:
            mgr_ps5 = streaming.ChiakiManager(self.accounts, regist_port=ps5_srv.port, regist_timeout=3.0)

            # Wrong PIN -> server returns 403 -> pair_failed!
            with self.assertRaises(streaming.StreamingError) as ctx_bad_pin:
                mgr_ps5.pair_host("127.0.0.1", "ps5", "99999999", "AAAAAAAAAAA=")
            self.assertEqual(ctx_bad_pin.exception.code, "pair_failed")
            self.assertEqual(mgr_ps5.list_hosts(), [])

            # Correct PIN -> server returns encrypted RP-RegistKey + RP-Key -> persisted at 0600!
            pub = mgr_ps5.pair_host("127.0.0.1", "ps5", "24681357", "AAAAAAAAAAA=")
            self.assertEqual(pub["host_type"], "ps5")
            self.assertEqual(pub["host_name"], "Living Room PS5")
            self.assertEqual(pub["mac"], "AA:BB:CC:DD:EE:FF")
            self.assertNotIn("regist_key", pub)
            self.assertNotIn("rp_key", pub)
            self.assertTrue(ps5_srv.received_requests[-1][0].startswith("POST /sie/ps5/rp/sess/rgst "))

            stored = mgr_ps5.get_host(pub["host_id"], include_secrets=True)
            self.assertEqual(stored["regist_key"], ps5_srv.regist_key)
            self.assertEqual(stored["rp_key"], ps5_srv.rp_key)
        finally:
            ps5_srv.close()

        # 4. Real TCP handshake for PS4 uses `/sce/rp/regist`
        ps4_srv = FakePSRegistServer(
            host_type="ps4",
            expected_pin="87654321",
            regist_key="1122334455667788",
            rp_key="ffeeddccbbaa99887766554433221100",
            mac="11:22:33:44:55:66",
            nickname="Bedroom PS4",
        )
        try:
            mgr_ps4 = streaming.ChiakiManager(self.accounts, regist_port=ps4_srv.port, regist_timeout=3.0)
            pub4 = mgr_ps4.pair_host("127.0.0.1", "ps4", "87654321", "psn-acct-4==")
            self.assertEqual(pub4["host_type"], "ps4")
            self.assertEqual(pub4["host_name"], "Bedroom PS4")
            self.assertTrue(ps4_srv.received_requests[-1][0].startswith("POST /sce/rp/regist "))
        finally:
            ps4_srv.close()

    def test_pair_validation_ps_ddp_wakeup_single_source_of_truth_and_home_tile(self):
        captured = {}

        def fake_register(*, host_ip, host_type, pin, psn_account_id):
            captured["args"] = (host_ip, host_type, pin, psn_account_id)
            return {
                "host_id": "A1B2C3D4E5F6" if host_type == "ps5" else "112233445566",
                "regist_key": "0000000012345678",
                "rp_key": "0123456789abcdef0123456789abcdef",
            }

        mgr = streaming.ChiakiManager(self.accounts, register_fn=fake_register)

        # Invalid PINs strictly rejected
        for bad_pin in ("", "1234567", "123456789", "1234abcd", 12345678, "1234 5678", "\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668"):
            with self.subTest(bad_pin=bad_pin):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    mgr.pair_host("192.168.1.50", "ps5", bad_pin, "AAAAAAAAAAA=")
                self.assertEqual(ctx.exception.code, "invalid_pin")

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

        # Pair PS5 & PS4 via injectable register_fn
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
        self.assertNotIn("regist_key", pub)
        self.assertNotIn("rp_key", pub)
        self.assertNotIn("01234567", json.dumps(pub))

        ps4_pub = mgr.pair_host("192.168.1.60", "ps4", "87654321", "psn-user-4", host_name="Bedroom PS4")

        # Real PS5 DDP WAKEUP UDP packet sent to (host_ip, 9302) + optional WoL fallback
        fake_sock_ps5 = FakeUDPSocket()
        self.assertTrue(mgr.wake_host("a1b2c3d4e5f6", sock_factory=lambda: fake_sock_ps5))
        self.assertEqual(len(fake_sock_ps5.sent), 2)
        ddp_pkt, ddp_addr = fake_sock_ps5.sent[0]
        self.assertEqual(ddp_addr, ("192.168.1.50", 9302))
        ddp_text = ddp_pkt.decode("ascii")
        self.assertTrue(ddp_text.startswith("WAKEUP * HTTP/1.1\n"))
        self.assertIn("client-type:vr\n", ddp_text)
        self.assertIn("auth-type:R\n", ddp_text)
        self.assertIn("model:m\n", ddp_text)
        self.assertIn("app-type:r\n", ddp_text)
        self.assertIn(f"user-credential:{int('0000000012345678', 16)}\n", ddp_text)
        self.assertIn("device-discovery-protocol-version:00030010\n", ddp_text)
        # Second packet is optional WoL magic packet fallback
        self.assertEqual(fake_sock_ps5.sent[1][0], b"\xff" * 6 + bytes.fromhex("a1b2c3d4e5f6") * 16)

        # Real PS4 DDP WAKEUP UDP packet sent to (host_ip, 987) with protocol 00020020
        fake_sock_ps4 = FakeUDPSocket()
        self.assertTrue(mgr.wake_host(ps4_pub["host_id"], sock_factory=lambda: fake_sock_ps4, send_wol_fallback=False))
        self.assertEqual(len(fake_sock_ps4.sent), 1)
        ps4_pkt, ps4_addr = fake_sock_ps4.sent[0]
        self.assertEqual(ps4_addr, ("192.168.1.60", 987))
        self.assertIn(b"device-discovery-protocol-version:00020020\n", ps4_pkt)

        # Single source of truth: build_stream_descriptor() has ZERO secrets!
        desc_ps5 = mgr.build_stream_descriptor("a1b2c3d4e5f6", preset="1080p60")
        self.assertEqual(desc_ps5["host_id"], "a1b2c3d4e5f6")
        self.assertEqual(desc_ps5["host_type"], "ps5")
        self.assertEqual(desc_ps5["preset"], "1080p60")
        self.assertEqual(desc_ps5["resolution"], "1080p")
        self.assertEqual(desc_ps5["fps"], 60)
        self.assertEqual(desc_ps5["bitrate"], 15000)
        self.assertEqual(desc_ps5["codec"], "h265")
        self.assertNotIn("regist_key", desc_ps5)
        self.assertNotIn("rp_key", desc_ps5)
        self.assertNotIn("0000000012345678", json.dumps(desc_ps5))
        self.assertNotIn("0123456789abcdef0123456789abcdef", json.dumps(desc_ps5))

        # Transient launch credentials carry host IP + keys + base64 morning for tmpfs launch
        creds_ps5 = mgr.build_launch_credentials("a1b2c3d4e5f6", preset="1080p60")
        self.assertEqual(creds_ps5["host"], "192.168.1.50")
        self.assertEqual(creds_ps5["host_type"], "ps5")
        self.assertEqual(creds_ps5["regist_key"], "0000000012345678")
        self.assertEqual(creds_ps5["rp_key"], "0123456789abcdef0123456789abcdef")
        self.assertEqual(
            creds_ps5["morning"],
            base64.b64encode(bytes.fromhex("0123456789abcdef0123456789abcdef")).decode("ascii"),
        )
        self.assertEqual(creds_ps5["codec"], "h265")

        creds_ps4 = mgr.build_launch_credentials(ps4_pub["host_id"], preset="1080p60")
        self.assertEqual(creds_ps4["codec"], "h264")
        self.assertEqual(creds_ps4["resolution"], "1080p")
        self.assertEqual(creds_ps4["fps"], 60)

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_stream_descriptor("a1b2c3d4e5f6", preset="4k120")
        self.assertEqual(ctx.exception.code, "invalid_preset")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.build_launch_credentials("nonexistent-ps5")
        self.assertEqual(ctx.exception.code, "host_not_found")

        # Home tile metadata has zero secrets
        tile = mgr.make_home_tile_metadata("a1b2c3d4e5f6", preset="720p60")
        self.assertEqual(tile["canonical_id"], "chiaki://a1b2c3d4e5f6")
        self.assertEqual(tile["id"], urls.game_id("chiaki://a1b2c3d4e5f6"))
        self.assertEqual(tile["runtime"], "couchmix-chiaki")
        self.assertEqual(tile["adapter"], "chiaki-ps")
        self.assertTrue(tile["source"]["stream_only"])
        self.assertNotIn("0000000012345678", json.dumps(tile))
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
        self.assertEqual(
            streaming.validate_cloud_url("xcloud", "https://www.xbox.com/en-US/play/games/halo-infinite/9PP5G1F0C2B6"),
            "https://www.xbox.com/en-US/play/games/halo-infinite/9PP5G1F0C2B6",
        )
        self.assertEqual(
            streaming.validate_cloud_url("gfn", "https://play.geforcenow.com/mall/"),
            "https://play.geforcenow.com/mall/",
        )

        bad_cases = (
            ("xcloud", "http://www.xbox.com/en-US/play/games/halo-infinite/1"),
            ("xcloud", "https://evil.com/play"),
            ("xcloud", "https://www.xbox.com.evil.com/play"),
            ("xcloud", "https://play.geforcenow.com/mall/"),
            ("xcloud", "https://user:pass@www.xbox.com/play"),
            ("xcloud", "https://www.xbox.com@evil.com/play"),
            ("xcloud", "https://www.xbox.com/play?foo=bar@baz"),
            ("xcloud", "https://www.xbox.com:443/play"),
            ("xcloud", "https://www.xbox.com/play with space"),
            ("xcloud", "https://www.xbox.com/play\r\nX-Inject: 1"),
            ("xcloud", "https://www.xbox.com/play\x00evil"),
            ("xcloud", "https://www.xbox.com/play/../escape"),
            ("xcloud", "https://www.xbox.com\\@evil.com/play"),
            ("gfn", "http://play.geforcenow.com/mall/"),
            ("gfn", "https://www.xbox.com/en-US/play"),
            ("gfn", "https://play.geforcenow.com.attacker.tld/mall/"),
            ("gfn", "https://play.geforcenow.com/mall/\tbad"),
        )
        for prov, bad_url in bad_cases:
            with self.subTest(provider=prov, url=bad_url):
                with self.assertRaises(streaming.StreamingError) as ctx:
                    streaming.validate_cloud_url(prov, bad_url)
                self.assertEqual(ctx.exception.code, "disallowed_url")

    def test_curated_seed_catalogs_real_urls_and_remote_catalog_filtering(self):
        mgr = streaming.CloudGamingManager(self.accounts, cache_dir=self.caches)

        xcloud_games = mgr.list_games("xcloud")
        gfn_games = mgr.list_games("gfn")
        self.assertEqual(len(xcloud_games), 12)
        self.assertEqual(len(gfn_games), 10)

        for g in xcloud_games:
            streaming.validate_cloud_url("xcloud", g["launch_url"])
            self.assertTrue(g["launch_url"].startswith("https://www.xbox.com/en-US/play"))
            self.assertEqual(g["adapter"], "cloud-xcloud")
            self.assertTrue(g["stream_only"])

        # GFN seeds use the real verified portal URL (NO fabricated `?game-id=<slug>` deep-links!)
        for g in gfn_games:
            streaming.validate_cloud_url("gfn", g["launch_url"])
            self.assertEqual(g["launch_url"], "https://play.geforcenow.com/mall/")
            self.assertNotIn("game-id=", g["launch_url"])
            self.assertEqual(g["adapter"], "cloud-gfn")
            self.assertTrue(g["stream_only"])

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

            cached = remote_mgr.list_games("xcloud")
            self.assertEqual([g["game_id"] for g in cached], ["remote-halo"])
            self.assertEqual(srv.requests.count("/xcloud.json"), 1)

            refreshed = remote_mgr.list_games("xcloud", force=True)
            self.assertEqual([g["game_id"] for g in refreshed], ["remote-halo"])
            self.assertEqual(srv.requests.count("/xcloud.json"), 2)

            fallback_gfn = remote_mgr.list_games("gfn")
            self.assertEqual(len(fallback_gfn), 10)
        finally:
            srv.close()

    def test_honest_cloud_auth_browser_profile_dir_and_sign_out_wipe(self):
        mgr = streaming.CloudGamingManager(self.accounts, cache_dir=self.caches)

        # Start auth returns real verified entry URL with ZERO fake `?code=` query string
        sess_x = mgr.start_auth("default", "xcloud")
        self.assertEqual(sess_x["provider"], "xcloud")
        self.assertEqual(sess_x["state"], "pending")
        self.assertEqual(sess_x["auth_mode"], "browser_session")
        self.assertEqual(sess_x["verification_uri"], "https://www.xbox.com/en-US/play")
        self.assertEqual(sess_x["qr_url"], "https://www.xbox.com/en-US/play")
        self.assertNotIn("?code=", sess_x["qr_url"])
        self.assertNotIn("device_code", sess_x)
        self.assertEqual(sess_x["user_code"], "")

        x_pdir = mgr.profile_dir("default", "xcloud")
        self.assertEqual(sess_x["profile_dir"], x_pdir)
        self.assertTrue(os.path.isdir(x_pdir))
        self.assertEqual(stat.S_IMODE(os.stat(x_pdir).st_mode), 0o700)

        st_pending = mgr.status("default")
        self.assertFalse(st_pending["xcloud"]["linked"])
        self.assertTrue(st_pending["xcloud"]["auth_pending"])
        self.assertFalse(st_pending["gfn"]["auth_pending"])

        cancelled = mgr.cancel_auth("default", "xcloud")
        self.assertTrue(cancelled["cancelled"])
        self.assertFalse(mgr.status("default")["xcloud"]["auth_pending"])

        # GFN auth uses real verified portal URL `https://play.geforcenow.com/mall/`
        sess_g = mgr.start_auth("default", "gfn")
        self.assertEqual(sess_g["verification_uri"], "https://play.geforcenow.com/mall/")
        self.assertEqual(sess_g["qr_url"], "https://play.geforcenow.com/mall/")
        self.assertNotIn("?code=", sess_g["qr_url"])

        # Simulate browser cookies stored in per-profile GFN directory + linked record
        g_pdir = mgr.profile_dir("default", "gfn", create=True)
        g_cookie = os.path.join(g_pdir, "Cookies.sqlite")
        with open(g_cookie, "wb") as f:
            f.write(b"NVIDIA_SESSION_COOKIE_DATA")
        self.assertTrue(mgr.has_browser_session("default", "gfn"))

        linked = mgr.complete_auth("default", "gfn", "GeForcePlayer", "gfn_secret_token_abc")
        self.assertTrue(linked["linked"])
        self.assertEqual(linked["username"], "GeForcePlayer")
        self.assertNotIn("gfn_secret_token_abc", json.dumps(linked))

        st = mgr.status("default")
        self.assertTrue(st["gfn"]["linked"])
        self.assertTrue(st["gfn"]["has_browser_session"])
        self.assertEqual(st["gfn"]["username"], "GeForcePlayer")
        self.assertFalse(st["gfn"]["auth_pending"])
        self.assertNotIn("gfn_secret_token_abc", json.dumps(st))

        # Stream descriptors & Home tiles for both providers
        x_desc = mgr.build_stream_descriptor("xcloud", "halo-infinite", preset="1080p60")
        self.assertEqual(x_desc["provider"], "xcloud")
        self.assertTrue(x_desc["url"].startswith("https://www.xbox.com/en-US/play/"))

        g_desc = mgr.build_stream_descriptor("gfn", "cyberpunk-2077", preset="720p60")
        self.assertEqual(g_desc["provider"], "gfn")
        self.assertEqual(g_desc["url"], "https://play.geforcenow.com/mall/")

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
        self.assertTrue(x_tile["source"]["stream_only"])

        g_tile = mgr.make_home_tile_metadata("gfn", "elden-ring", preset="1080p60")
        self.assertEqual(g_tile["canonical_id"], "cloud://gfn/elden-ring")
        self.assertEqual(g_tile["source"]["launch_url"], "https://play.geforcenow.com/mall/")

        with self.assertRaises(streaming.StreamingError) as ctx:
            mgr.make_home_tile_metadata(
                "gfn",
                "elden-ring",
                game_hint={"launch_url": "https://evil.example/elden-ring"},
            )
        self.assertEqual(ctx.exception.code, "disallowed_url")

        # Sign out wipes BOTH cloud.json record AND browser profile directory (cookies revoked!)
        out = mgr.sign_out("default", "gfn")
        self.assertFalse(out["linked"])
        self.assertTrue(out["profile_wiped"])
        self.assertFalse(os.path.exists(g_pdir))
        self.assertFalse(os.path.exists(g_cookie))
        self.assertFalse(mgr.has_browser_session("default", "gfn"))
        self.assertFalse(mgr.status("default")["gfn"]["linked"])
        # Other provider's profile dir (xcloud) remains untouched
        self.assertTrue(os.path.isdir(x_pdir))


if __name__ == "__main__":
    unittest.main()
