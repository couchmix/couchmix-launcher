"""Offline unit & integration tests for Milestone 023 Moonlight core, store, and supervisor IPC.

Runs against a real in-process fake Sunshine HTTP + HTTPS/mTLS server using
OpenSSL-generated X.509 certificates (zero internet access, zero third-party deps).
"""

import hashlib
import http.server
import io
import json
import os
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import zipfile
from unittest.mock import patch

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
for _p in (CONSOLE, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from library import moonlight, store, urls, validate  # noqa: E402
from supervisor import couchmix_supervisor as supmod  # noqa: E402

PNG_TINY = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
    b"\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPEG_TINY = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


def _gen_cert(tmpdir, prefix, cn="FakeSunshine"):
    key_path = os.path.join(tmpdir, f"{prefix}.key")
    pem_path = os.path.join(tmpdir, f"{prefix}.pem")
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", key_path, "-out", pem_path,
            "-days", "30", "-subj", f"/CN={cn}",
        ],
        check=True,
        capture_output=True,
    )
    with open(pem_path, "r", encoding="ascii") as f:
        pem_text = f.read()
    return pem_path, key_path, pem_text


class FakeSunshineServer:
    """In-process Sunshine HTTP + mTLS HTTPS server implementing the real
    5-step GameStream pairing handshake, /serverinfo, /applist, /appasset, /cancel."""

    def __init__(self, tmpdir, *, uniqueid="a1b2c3d4-e5f6-4789-abcd-0123456789ab",
                 hostname="Living Room PC", mac="AA:BB:CC:DD:EE:FF"):
        self.tmpdir = tmpdir
        self.uniqueid = uniqueid
        self.hostname = hostname
        self.mac = mac
        self.current_game = 0
        self.codec_mask = 0x0001 | 0x0100 | 0x0200 | 0x10000  # H264 + HEVC + AV1
        self.online = True
        self.apps = [
            {"id": 881448767, "title": "Steam Big Picture", "hdr": True},
            {"id": 10001, "title": "Hades II", "hdr": False},
        ]
        self.assets = {
            881448767: PNG_TINY,
            10001: JPEG_TINY,
        }
        self.cancelled_sessions = 0
        self.applist_calls = 0

        # Pairing controls for tests
        self.pin_mode = "auto"  # "auto" | "wrong" | "reject" | "block" | "timeout"
        self.expected_pin = None
        self.pin_ready_event = threading.Event()
        self.pair_started_event = threading.Event()
        self.paired_client_fps = set()
        self.paired_client_pems = []
        self._pair_sessions = {}

        self.pem_path, self.key_path, self.pem_text = _gen_cert(tmpdir, "sunshine", cn=hostname)
        self.rogue_pem_path, self.rogue_key_path, self.rogue_pem_text = _gen_cert(tmpdir, "rogue", cn="RoguePC")
        self.use_rogue_cert = False

        self._start_servers()

    def _active_ssl_context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        if self.use_rogue_cert:
            ctx.load_cert_chain(certfile=self.rogue_pem_path, keyfile=self.rogue_key_path)
        else:
            ctx.load_cert_chain(certfile=self.pem_path, keyfile=self.key_path)
        # Verify paired self-signed client certs via trust anchor list (real mTLS).
        if self.paired_client_pems:
            ctx.load_verify_locations(cadata="\n".join(self.paired_client_pems))
            ctx.verify_mode = ssl.CERT_REQUIRED
        else:
            ctx.verify_mode = ssl.CERT_NONE
        ctx.check_hostname = False
        return ctx

    def _start_servers(self):
        parent = self

        class HTTPHandler(http.server.BaseHTTPRequestHandler):
            def _send_xml(self, xml_str, status=200):
                raw = xml_str.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if not parent.online:
                    self.connection.close()
                    return
                u = urllib.parse.urlsplit(self.path)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                cid = qs.get("uniqueid", "")

                if u.path == "/serverinfo":
                    pair_stat = "1" if parent.paired_client_fps else "0"
                    xml = (
                        f'<root status_code="200">'
                        f'<hostname>{parent.hostname}</hostname>'
                        f'<appversion>7.1.431.-1</appversion>'
                        f'<uniqueid>{parent.uniqueid}</uniqueid>'
                        f'<mac>{parent.mac}</mac>'
                        f'<HttpsPort>{parent.https_port}</HttpsPort>'
                        f'<PairStatus>{pair_stat}</PairStatus>'
                        f'<currentgame>{parent.current_game}</currentgame>'
                        f'<ServerCodecModeSupport>{parent.codec_mask}</ServerCodecModeSupport>'
                        f'</root>'
                    )
                    return self._send_xml(xml)

                if u.path == "/unpair":
                    parent._pair_sessions.pop(cid, None)
                    return self._send_xml('<root status_code="200"><unpaired>1</unpaired></root>')

                if u.path == "/pair":
                    phrase = qs.get("phrase")
                    if phrase == "getservercert":
                        parent.pair_started_event.set()
                        if parent.pin_mode == "block":
                            parent.pin_ready_event.wait(10.0)
                            return self._send_xml('<root status_code="200"><paired>0</paired></root>')
                        if parent.pin_mode == "timeout":
                            time.sleep(2.5)
                            return self._send_xml('<root status_code="200"><paired>0</paired></root>')
                        if parent.pin_mode == "reject":
                            return self._send_xml('<root status_code="200"><paired>0</paired></root>')
                        if parent.expected_pin is None:
                            parent.pin_ready_event.wait(5.0)
                        entered_pin = parent.expected_pin
                        if parent.pin_mode == "wrong":
                            entered_pin = "9999" if entered_pin != "9999" else "0000"
                        salt = bytes.fromhex(qs["salt"])
                        client_pem = bytes.fromhex(qs["clientcert"]).decode("ascii")
                        aes_key = hashlib.sha256(salt + entered_pin.encode("ascii")).digest()[:16]
                        parent._pair_sessions[cid] = {
                            "aes_key": aes_key,
                            "client_pem": client_pem,
                            "client_cert_sig": moonlight.extract_cert_signature(client_pem),
                            "client_fp": moonlight.cert_sha256(client_pem),
                        }
                        return self._send_xml(
                            f'<root status_code="200"><paired>1</paired>'
                            f'<plaincert>{parent.pem_text.encode("ascii").hex()}</plaincert></root>'
                        )

                    sess = parent._pair_sessions.get(cid)
                    if not sess:
                        return self._send_xml('<root status_code="200"><paired>0</paired></root>')

                    if "clientchallenge" in qs:
                        enc = bytes.fromhex(qs["clientchallenge"])
                        client_challenge = moonlight.aes_128_ecb_decrypt(sess["aes_key"], enc)
                        server_secret = secrets.token_bytes(16)
                        server_challenge = secrets.token_bytes(16)
                        server_cert_sig = moonlight.extract_cert_signature(parent.pem_text)
                        server_hash = hashlib.sha256(client_challenge + server_cert_sig + server_secret).digest()
                        sess["server_secret"] = server_secret
                        sess["server_challenge"] = server_challenge
                        resp_enc = moonlight.aes_128_ecb_encrypt(sess["aes_key"], server_hash + server_challenge)
                        return self._send_xml(
                            f'<root status_code="200"><paired>1</paired>'
                            f'<challengeresponse>{resp_enc.hex()}</challengeresponse></root>'
                        )

                    if "serverchallengeresp" in qs:
                        enc = bytes.fromhex(qs["serverchallengeresp"])
                        sess["client_hash_got"] = moonlight.aes_128_ecb_decrypt(sess["aes_key"], enc)
                        sig = moonlight.rsa_sign_sha256(parent.key_path, sess["server_secret"])
                        pairing_secret = sess["server_secret"] + sig
                        return self._send_xml(
                            f'<root status_code="200"><paired>1</paired>'
                            f'<pairingsecret>{pairing_secret.hex()}</pairingsecret></root>'
                        )

                    if "clientpairingsecret" in qs:
                        raw = bytes.fromhex(qs["clientpairingsecret"])
                        c_secret, c_sig = raw[:16], raw[16:]
                        if not moonlight.rsa_verify_sha256(sess["client_pem"], c_secret, c_sig):
                            return self._send_xml('<root status_code="200"><paired>0</paired></root>')
                        expected = hashlib.sha256(
                            sess["server_challenge"] + sess["client_cert_sig"] + c_secret
                        ).digest()
                        if expected != sess.get("client_hash_got"):
                            return self._send_xml('<root status_code="200"><paired>0</paired></root>')
                        parent.paired_client_fps.add(sess["client_fp"])
                        if sess["client_pem"] not in parent.paired_client_pems:
                            parent.paired_client_pems.append(sess["client_pem"])
                        return self._send_xml('<root status_code="200"><paired>1</paired></root>')

                self.send_response(404)
                self.end_headers()

            def log_message(self, fmt, *args):
                pass

        class HTTPSHandler(http.server.BaseHTTPRequestHandler):
            def _send_xml(self, xml_str, status=200):
                raw = xml_str.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if not parent.online:
                    self.connection.close()
                    return
                u = urllib.parse.urlsplit(self.path)
                qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}

                if u.path == "/pair" and qs.get("phrase") == "pairchallenge":
                    return self._send_xml('<root status_code="200"><paired>1</paired></root>')

                if u.path == "/applist":
                    parent.applist_calls += 1
                    parts = ['<root status_code="200">']
                    for a in parent.apps:
                        hdr = "1" if a.get("hdr") else "0"
                        parts.append(
                            f'<App><ID>{a["id"]}</ID><AppTitle>{a["title"]}</AppTitle>'
                            f'<IsHdrSupported>{hdr}</IsHdrSupported></App>'
                        )
                    parts.append("</root>")
                    return self._send_xml("".join(parts))

                if u.path == "/appasset":
                    aid = int(qs.get("appid", "0"))
                    blob = parent.assets.get(aid)
                    if blob is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(blob)))
                    self.end_headers()
                    self.wfile.write(blob)
                    return

                if u.path == "/cancel":
                    parent.cancelled_sessions += 1
                    parent.current_game = 0
                    return self._send_xml('<root status_code="200"><cancel>1</cancel></root>')

                self.send_response(404)
                self.end_headers()

            def log_message(self, fmt, *args):
                pass

        class DynamicTLSServer(http.server.ThreadingHTTPServer):
            def get_request(self):
                sock, addr = super().get_request()
                ctx = parent._active_ssl_context()
                ssock = ctx.wrap_socket(sock, server_side=True)
                return ssock, addr

        self.http_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), HTTPHandler)
        self.http_port = self.http_srv.server_address[1]
        self.https_srv = DynamicTLSServer(("127.0.0.1", 0), HTTPSHandler)
        self.https_port = self.https_srv.server_address[1]
        threading.Thread(target=self.http_srv.serve_forever, daemon=True).start()
        threading.Thread(target=self.https_srv.serve_forever, daemon=True).start()

    def close(self):
        for srv in (self.http_srv, self.https_srv):
            try:
                srv.shutdown()
            except OSError:
                pass
            try:
                srv.server_close()
            except OSError:
                pass


def _make_supervisor(tmpdir, *, wol_timeout=2.0):
    args = supmod.arg_parser().parse_args([
        "--socket", os.path.join(tmpdir, "sup.sock"),
        "--runtime-dir", os.path.join(tmpdir, "run"),
        "--carts", os.path.join(tmpdir, "carts"),
        "--results", os.path.join(tmpdir, "results"),
        "--library", os.path.join(tmpdir, "library"),
        "--downloads", os.path.join(tmpdir, "downloads"),
        "--saves", os.path.join(tmpdir, "saves"),
        "--accounts", os.path.join(tmpdir, "accounts"),
        "--focus", "none",
        "--no-scope",
        "--moonlight-wol-timeout", str(wol_timeout),
    ])
    for d in (args.runtime_dir, args.carts, args.results, args.library, args.downloads, args.saves, args.accounts):
        os.makedirs(d, exist_ok=True)
    sup = supmod.Supervisor(args)
    sup.library.reconcile()
    sup.load_failures()
    return sup


class MoonlightCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-ml-test-")
        self.sunshine = FakeSunshineServer(self.tmp)

    def tearDown(self):
        self.sunshine.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_avahi_mdns_parser_and_missing_binary_fallback(self):
        sample = (
            "+;eth0;IPv4;Living\\032Room\\032PC;_nvstream._tcp;local\n"
            "=;eth0;IPv6;Living\\032Room\\032PC;_nvstream._tcp;local;gaming.local;fe80::1;47989;\n"
            "=;eth0;IPv4;Living\\032Room\\032PC;_nvstream._tcp;local;gaming.local;192.168.1.50;47989;\n"
            "=;wlan0;IPv4;Living\\032Room\\032PC;_nvstream._tcp;local;gaming.local;192.168.1.50;47989;\n"
            "=;eth0;IPv4;Desk\\032PC;_nvstream._tcp;local;desk.local;192.168.1.77;47990;\n"
            "=;eth0;IPv4;Printer;_ipp._tcp;local;printer.local;192.168.1.99;631;\n"
        )
        parsed = moonlight.parse_avahi_browse(sample)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["name"], "Living Room PC")
        self.assertEqual(parsed[0]["address"], "192.168.1.50")
        self.assertEqual(parsed[0]["http_port"], 47989)
        self.assertEqual(parsed[1]["name"], "Desk PC")
        self.assertEqual(parsed[1]["http_port"], 47990)

        # Graceful fallback when avahi-browse is absent
        found = moonlight.discover_lan_hosts(avahi_bin="definitely-missing-avahi-browse-bin")
        self.assertEqual(found, [])

    def test_manual_host_address_validation(self):
        self.assertEqual(moonlight.validate_host_address("192.168.1.50"), ("192.168.1.50", 47989))
        self.assertEqual(moonlight.validate_host_address("192.168.1.50:48000"), ("192.168.1.50", 48000))
        self.assertEqual(moonlight.validate_host_address("gaming-pc.local"), ("gaming-pc.local", 47989))
        self.assertEqual(moonlight.validate_host_address("DESKTOP-ABC:47989"), ("desktop-abc", 47989))

        for bad in (
            "",
            "   ",
            None,
            "http://192.168.1.50",
            "https://192.168.1.50:47984",
            "192.168.1.50/serverinfo",
            "192.168.1.50?x=1",
            "user@192.168.1.50",
            "192.168.1.50\nfoo",
            "192.168.1.50:0",
            "192.168.1.50:70000",
            "192.168.1.50:abc",
            "0.0.0.0",
            "255.255.255.255",
            "224.0.0.1",
            "bad host name",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(moonlight.MoonlightError) as ctx:
                    moonlight.validate_host_address(bad)
                self.assertEqual(ctx.exception.code, "bad_address")

    def test_host_store_permissions_and_client_identity(self):
        accounts = os.path.join(self.tmp, "accounts")
        hs = moonlight.HostStore(accounts)
        pem_path, key_path, cid = hs.ensure_client_identity()
        self.assertEqual(len(cid), 16)
        self.assertTrue(os.path.isfile(pem_path))
        self.assertTrue(os.path.isfile(key_path))
        self.assertEqual(stat.S_IMODE(os.stat(hs.root).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(pem_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o600)

        hs.save_host({
            "uuid": self.sunshine.uniqueid,
            "name": self.sunshine.hostname,
            "address": "127.0.0.1",
            "port": self.sunshine.https_port,
            "http_port": self.sunshine.http_port,
            "mac": self.sunshine.mac,
            "cert_pem": self.sunshine.pem_text,
        })
        self.assertEqual(stat.S_IMODE(os.stat(hs.hosts_path).st_mode), 0o600)

        hs.save_settings({"preset": "1080p60", "stats_overlay": True})
        self.assertEqual(stat.S_IMODE(os.stat(hs.settings_path).st_mode), 0o600)
        self.assertTrue(hs.load_settings()["stats_overlay"])

    def test_full_pin_pairing_handshake_approved(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs)
        events = []
        done = threading.Event()

        def on_ev(ev):
            events.append(ev)
            if ev.get("state") == "pin":
                self.sunshine.expected_pin = ev["pin"]
                self.sunshine.pin_ready_event.set()
            elif ev.get("state") in ("paired", "failed", "cancelled"):
                done.set()

        mgr = moonlight.MoonlightPairManager(client, hs, on_event=on_ev)
        started = mgr.start("127.0.0.1", port=self.sunshine.http_port)
        self.assertRegex(started["pin"], r"^\d{4}$")
        self.assertTrue(done.wait(10.0), events)

        states = [e["state"] for e in events]
        self.assertIn("pin", states)
        self.assertIn("pairing", states)
        self.assertEqual(states[-1], "paired", events)
        paired_ev = events[-1]
        self.assertEqual(paired_ev["host"]["uuid"], self.sunshine.uniqueid)
        self.assertEqual(paired_ev["steam_app"], {"app_id": 881448767, "name": "Steam Big Picture"})

        saved = hs.get_host(self.sunshine.uniqueid)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["cert_sha256"], moonlight.cert_sha256(self.sunshine.pem_text))

    def test_pin_pairing_wrong_pin_cancelled_and_timeout(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs)

        # 1) Wrong PIN -> fails cleanly, host not stored
        self.sunshine.pin_mode = "wrong"
        events = []
        done = threading.Event()

        def on_ev_wrong(ev):
            events.append(ev)
            if ev.get("state") == "pin":
                self.sunshine.expected_pin = ev["pin"]
                self.sunshine.pin_ready_event.set()
            elif ev.get("state") in ("paired", "failed", "cancelled"):
                done.set()

        mgr = moonlight.MoonlightPairManager(client, hs, on_event=on_ev_wrong)
        mgr.start("127.0.0.1", port=self.sunshine.http_port)
        self.assertTrue(done.wait(10.0))
        self.assertEqual(events[-1]["state"], "failed")
        self.assertEqual(events[-1]["reason"], "wrong_pin")
        self.assertIsNone(hs.get_host(self.sunshine.uniqueid))

        # 2) Cancelled mid-handshake -> emits cancelled, host not stored
        self.sunshine.pin_mode = "block"
        self.sunshine.pin_ready_event.clear()
        self.sunshine.pair_started_event.clear()
        events2 = []
        done2 = threading.Event()

        def on_ev_cancel(ev):
            events2.append(ev)
            if ev.get("state") in ("paired", "failed", "cancelled"):
                done2.set()

        mgr2 = moonlight.MoonlightPairManager(client, hs, on_event=on_ev_cancel)
        mgr2.start("127.0.0.1", port=self.sunshine.http_port)
        self.assertTrue(self.sunshine.pair_started_event.wait(5.0))
        res_cancel = mgr2.cancel()
        self.assertTrue(res_cancel["cancelled"])
        self.assertTrue(done2.wait(5.0))
        self.assertEqual(events2[-1]["state"], "cancelled")
        self.assertIsNone(hs.get_host(self.sunshine.uniqueid))
        self.sunshine.pin_ready_event.set()

        # 3) Timeout waiting for user PIN -> fails with timeout
        self.sunshine.pin_mode = "timeout"
        events3 = []
        done3 = threading.Event()

        def on_ev_timeout(ev):
            events3.append(ev)
            if ev.get("state") in ("paired", "failed", "cancelled"):
                done3.set()

        mgr3 = moonlight.MoonlightPairManager(client, hs, on_event=on_ev_timeout)
        mgr3.start("127.0.0.1", port=self.sunshine.http_port, timeout=0.6)
        self.assertTrue(done3.wait(5.0))
        self.assertEqual(events3[-1]["state"], "failed")
        self.assertEqual(events3[-1]["reason"], "timeout")

    def test_server_cert_pinning_rejects_mismatched_cert(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs)
        self.sunshine.expected_pin = "4242"
        self.sunshine.pin_ready_event.set()
        host = client.pair_host("127.0.0.1", "4242", http_port=self.sunshine.http_port)

        # Valid pinned cert works on /applist, /appasset, and /cancel
        apps = client.app_list(host, force=True)
        self.assertEqual(len(apps), 2)
        blob, ext = client.app_asset(host, 881448767)
        self.assertEqual(ext, ".png")
        self.assertEqual(blob, PNG_TINY)
        self.assertTrue(client.cancel_session(host))

        # Rogue MITM presenting a different cert MUST be rejected on every mTLS call
        self.sunshine.use_rogue_cert = True
        for fn in (
            lambda: client.app_list(host, force=True),
            lambda: client.app_asset(host, 881448767),
            lambda: client.cancel_session(host),
        ):
            with self.assertRaises(moonlight.MoonlightError) as ctx:
                fn()
            self.assertEqual(ctx.exception.code, "cert_mismatch")

    def test_applist_cache_cover_magic_bytes_and_max_size(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs)
        self.sunshine.expected_pin = "1357"
        self.sunshine.pin_ready_event.set()
        host = client.pair_host("127.0.0.1", "1357", http_port=self.sunshine.http_port)

        # Short TTL cache + force refresh
        self.sunshine.applist_calls = 0
        apps1 = client.app_list(host, force=False, ttl_s=60.0)
        apps2 = client.app_list(host, force=False, ttl_s=60.0)
        self.assertEqual(self.sunshine.applist_calls, 1)
        self.assertEqual(apps1, apps2)
        client.app_list(host, force=True)
        self.assertEqual(self.sunshine.applist_calls, 2)

        # PNG and JPEG accepted
        _, ext_png = client.app_asset(host, 881448767)
        _, ext_jpg = client.app_asset(host, 10001)
        self.assertEqual(ext_png, ".png")
        self.assertEqual(ext_jpg, ".jpg")

        # Invalid magic bytes refused
        self.sunshine.assets[99901] = b"<html>not an image</html>"
        with self.assertRaises(moonlight.MoonlightError) as ctx_bad:
            client.app_asset(host, 99901)
        self.assertEqual(ctx_bad.exception.code, "bad_cover")

        # Oversized cover > COVER_MAX_BYTES (8 MiB) refused
        self.sunshine.assets[99902] = PNG_TINY + (b"\x00" * moonlight.COVER_MAX_BYTES)
        with self.assertRaises(moonlight.MoonlightError) as ctx_big:
            client.app_asset(host, 99902)
        self.assertEqual(ctx_big.exception.code, "cover_too_large")

    def test_wol_magic_packet_and_dhcp_rediscovery_stable_identity(self):
        # 1) WoL magic packet exact bytes + UDP port 9 delivery
        pkt = moonlight.build_wol_packet("aa:bb:cc:dd:ee:ff")
        self.assertEqual(len(pkt), 102)
        self.assertEqual(pkt[:6], b"\xff" * 6)
        self.assertEqual(pkt[6:], bytes.fromhex("aabbccddeeff") * 16)

        sent = []

        class _FakeSock:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def setsockopt(self, *a):
                pass

            def sendto(self, data, target):
                sent.append((data, target))
                return len(data)

        moonlight.send_wol("AA:BB:CC:DD:EE:FF", address="192.168.1.50", sock_factory=_FakeSock)
        self.assertTrue(any(t == ("255.255.255.255", 9) and d == pkt for d, t in sent))
        self.assertTrue(any(t == ("192.168.1.255", 9) and d == pkt for d, t in sent))

        # 2) Canonical identity stability across DHCP IP/port change + mDNS re-discovery
        id_before = urls.game_id(urls.moonlight_url(self.sunshine.uniqueid, 881448767))
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs)
        self.sunshine.expected_pin = "2468"
        self.sunshine.pin_ready_event.set()
        host = client.pair_host("127.0.0.1", "2468", http_port=self.sunshine.http_port)

        # Simulate stale cached IP/port in HostStore (as after DHCP lease change)
        hs.update_host_address(host["uuid"], "192.0.2.99", http_port=47989, https_port=47984)
        self.assertEqual(hs.get_host(host["uuid"])["address"], "192.0.2.99")

        # mDNS returns the PC's new address/port with matching cert -> transparently updates IP!
        fake_mdns = [{
            "uuid": self.sunshine.uniqueid,
            "name": self.sunshine.hostname,
            "address": "127.0.0.1",
            "port": self.sunshine.https_port,
            "http_port": self.sunshine.http_port,
            "mac": self.sunshine.mac,
            "online": True,
        }]
        with patch.object(moonlight, "discover_lan_hosts", return_value=fake_mdns):
            updated = client.rediscover_host_ip(host["uuid"])
        self.assertIsNotNone(updated)
        self.assertEqual(updated["address"], "127.0.0.1")
        self.assertEqual(updated["port"], self.sunshine.https_port)

        id_after = urls.game_id(urls.moonlight_url(updated["uuid"], 881448767))
        self.assertEqual(id_before, id_after)

        # If a rogue PC advertises the same UUID over mDNS with a wrong cert -> rejected!
        hs.update_host_address(host["uuid"], "192.0.2.99", http_port=47989, https_port=47984)
        self.sunshine.use_rogue_cert = True
        with patch.object(moonlight, "discover_lan_hosts", return_value=fake_mdns):
            with self.assertRaises(moonlight.MoonlightError) as ctx:
                client.rediscover_host_ip(host["uuid"])
        self.assertEqual(ctx.exception.code, "cert_mismatch")
        self.assertEqual(hs.get_host(host["uuid"])["address"], "192.0.2.99")

    def test_adaptive_auto_settings_and_per_game_overrides(self):
        base = dict(moonlight.DEFAULT_SETTINGS)

        # 4K TV + hw decode + Ethernet -> 4K60 HEVC 45 Mbps native_scale=True
        eff_4k = moonlight.resolve_stream_settings(
            base, tv_mode="4k", link_type="ethernet", board="rock5c", hw_decode=True,
        )
        self.assertEqual(eff_4k["resolution"], "3840x2160")
        self.assertEqual(eff_4k["fps"], 60)
        self.assertEqual(eff_4k["codec"], "hevc")
        self.assertEqual(eff_4k["bitrate_kbps"], 45000)
        self.assertEqual(eff_4k["decoder"], "rkmpp")
        self.assertTrue(eff_4k["native_scale"])

        # 4K TV + Wi-Fi -> 1080p60 HEVC 20 Mbps native_scale=False on Pi 5
        eff_wifi = moonlight.resolve_stream_settings(
            base, tv_mode="4k", link_type="wifi", board="pi5", hw_decode=True,
        )
        self.assertEqual(eff_wifi["resolution"], "1920x1080")
        self.assertEqual(eff_wifi["codec"], "hevc")
        self.assertEqual(eff_wifi["bitrate_kbps"], 20000)
        self.assertEqual(eff_wifi["decoder"], "v4l2")
        self.assertFalse(eff_wifi["native_scale"])

        # 1080p SW fallback -> 1080p60 H264 20 Mbps native_scale=False
        eff_sw = moonlight.resolve_stream_settings(
            base, tv_mode="1080p", link_type="ethernet", board="generic", hw_decode=False,
        )
        self.assertEqual(eff_sw["resolution"], "1920x1080")
        self.assertEqual(eff_sw["codec"], "h264")
        self.assertEqual(eff_sw["decoder"], "sw")
        self.assertFalse(eff_sw["native_scale"])

        # Per-game override forces 1080p60 even on 4K Ethernet
        eff_ov = moonlight.resolve_stream_settings(
            base,
            game_override={"preset": "1080p60"},
            tv_mode="4k",
            link_type="ethernet",
            board="pi5",
            hw_decode=True,
        )
        self.assertEqual(eff_ov["resolution"], "1920x1080")
        self.assertEqual(eff_ov["bitrate_kbps"], 20000)
        self.assertFalse(eff_ov["native_scale"])

    def test_log_and_diagnostics_redaction(self):
        raw_text = (
            "GET /pair?pin=4829&salt=deadbeef&clientsecret=0123abcd&"
            "serverchallenge=feedface&clientchallenge=cafebabe "
            "from 192.168.1.50 (AA:BB:CC:DD:EE:FF) gaming-pc.local\n"
            "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQE\n-----END PRIVATE KEY-----"
        )
        red = moonlight.redact(raw_text, redact_hosts=True)
        for leak in ("4829", "deadbeef", "0123abcd", "feedface", "cafebabe",
                     "MIIEvQIBADANBgkqhkiG9w0BAQE", "192.168.1.50", "AA:BB:CC:DD:EE:FF", "gaming-pc.local"):
            self.assertNotIn(leak, red)

        obj = {
            "pin": "7391",
            "salt": "aabbcc",
            "client_key": "secret-key-bytes",
            "address": "10.0.0.42",
            "mac": "11:22:33:44:55:66",
            "state": "pin",
        }
        safe_log = moonlight.redact(obj)
        self.assertEqual(safe_log["pin"], "[REDACTED]")
        self.assertEqual(safe_log["salt"], "[REDACTED]")
        self.assertEqual(safe_log["client_key"], "[REDACTED]")
        self.assertEqual(safe_log["state"], "pin")

        safe_diag = moonlight.redact(obj, redact_hosts=True)
        self.assertEqual(safe_diag["address"], "[REDACTED]")
        self.assertEqual(safe_diag["mac"], "[REDACTED]")

    def test_validator_and_supervisor_refuse_untrusted_moonlight_cmx(self):
        # 1) Direct validate.runtime_refusal refuses couchmix-moonlight
        ml_manifest = {
            "couchmix": 1,
            "name": "Evil Cart",
            "runtime": "couchmix-moonlight",
            "adapter": "moonlight",
            "payload": "payload/stream.json",
            "save": {"max_bytes": 0},
        }
        ref = validate.runtime_refusal(ml_manifest)
        self.assertIsNotNone(ref)
        self.assertEqual(ref[0], "runtime_unsupported")

        # 2) validate.validate() on a .cmx zip declaring couchmix-moonlight refuses it
        cmx_path = os.path.join(self.tmp, "evil-moonlight.cmx")
        with zipfile.ZipFile(cmx_path, "w") as z:
            z.writestr("manifest.json", json.dumps(ml_manifest))
            z.writestr("payload/stream.json", json.dumps({"host_uuid": self.sunshine.uniqueid, "app_id": 1}))
        res = validate.validate(cmx_path)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "runtime_unsupported")

        # 3) urls.normalize remains strict http/https only
        with self.assertRaises(urls.BadURL):
            urls.normalize(f"moonlight://{self.sunshine.uniqueid}/881448767")

        # 4) Supervisor refuses launching a dev cart directory declaring couchmix-moonlight
        sup = _make_supervisor(self.tmp)
        try:
            dev_dir = os.path.join(sup.args.carts, "evil-dev")
            os.makedirs(os.path.join(dev_dir, "payload"), exist_ok=True)
            with open(os.path.join(dev_dir, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(ml_manifest, f)
            with open(os.path.join(dev_dir, "payload", "stream.json"), "w", encoding="utf-8") as f:
                json.dump({"host_uuid": self.sunshine.uniqueid, "app_id": 1}, f)
            r = sup.launch(cart="evil-dev")
            self.assertFalse(r["ok"])
            self.assertEqual(r["reason"], "runtime_unsupported")
        finally:
            sup.events.close()

    def test_supervisor_ipc_end_to_end_pin_unpin_reconcile_and_redaction(self):
        sup = _make_supervisor(self.tmp)
        broadcasts = []
        orig_bcast = sup.broadcast
        sup.broadcast = lambda msg, droppable=False: (broadcasts.append(msg), orig_bcast(msg, droppable))
        try:
            # 1) Discover
            escaped_name = self.sunshine.hostname.replace(" ", r"\032")
            fake_avahi = (
                f"=;eth0;IPv4;{escaped_name};_nvstream._tcp;local;"
                f"gaming.local;127.0.0.1;{self.sunshine.http_port};\n"
            )
            real_run = subprocess.run

            def selective_run(cmd, *a, **kw):
                if cmd and cmd[0] == "avahi-browse":
                    return subprocess.CompletedProcess(cmd, 0, stdout=fake_avahi, stderr="")
                return real_run(cmd, *a, **kw)

            with patch("subprocess.run", side_effect=selective_run):
                disc = sup.handle(None, {"cmd": "moonlight_discover"})
            self.assertTrue(disc["ok"], disc)
            self.assertEqual(len(disc["hosts"]), 1)
            self.assertEqual(disc["hosts"][0]["uuid"], self.sunshine.uniqueid)
            self.assertFalse(disc["hosts"][0]["paired"])

            # 2) Pair via IPC + verify PIN never leaks into events.jsonl
            done = threading.Event()
            seen_pin = []

            def watch_bcast(msg, droppable=False):
                broadcasts.append(msg)
                if msg.get("event") == "moonlight_pair":
                    if msg.get("state") == "pin" and msg.get("pin"):
                        seen_pin.append(msg["pin"])
                        self.sunshine.expected_pin = msg["pin"]
                        self.sunshine.pin_ready_event.set()
                    elif msg.get("state") in ("paired", "failed", "cancelled"):
                        done.set()
                orig_bcast(msg, droppable)

            sup.broadcast = watch_bcast
            pair_r = sup.handle(None, {
                "cmd": "moonlight_pair_start",
                "address": "127.0.0.1",
                "port": self.sunshine.http_port,
            })
            self.assertTrue(pair_r["ok"], pair_r)
            self.assertTrue(done.wait(10.0), broadcasts)
            self.assertEqual(len(seen_pin), 1)
            pin_val = seen_pin[0]

            # 3) List hosts
            hosts_r = sup.handle(None, {"cmd": "moonlight_hosts"})
            self.assertTrue(hosts_r["ok"])
            self.assertEqual(len(hosts_r["hosts"]), 1)
            self.assertEqual(hosts_r["hosts"][0]["status"], "online")
            self.assertTrue(hosts_r["hosts"][0]["online"])

            # 4) List apps
            self.sunshine.current_game = 881448767
            apps_r = sup.handle(None, {"cmd": "moonlight_apps", "host_uuid": self.sunshine.uniqueid, "force": True})
            self.assertTrue(apps_r["ok"], apps_r)
            self.assertEqual(apps_r["current_game"], 881448767)
            self.assertEqual(len(apps_r["apps"]), 2)
            steam = next(a for a in apps_r["apps"] if a["app_id"] == 881448767)
            self.assertTrue(steam["running"])
            self.assertFalse(steam["pinned"])
            self.assertIsNotNone(steam["cover"])

            # 5) Pin Steam Big Picture -> check local install tree & record fields
            pin_r = sup.handle(None, {
                "cmd": "moonlight_pin_app",
                "host_uuid": self.sunshine.uniqueid,
                "app_id": 881448767,
            })
            self.assertTrue(pin_r["ok"], pin_r)
            gid = pin_r["id"]
            expected_gid = urls.game_id(urls.moonlight_url(self.sunshine.uniqueid, 881448767))
            self.assertEqual(gid, expected_gid)

            game_r = sup.handle(None, {"cmd": "game", "id": gid})
            self.assertTrue(game_r["ok"])
            grec = game_r["game"]
            self.assertTrue(grec["online_only"])
            self.assertTrue(grec["no_local_saves"])
            self.assertEqual(grec["runtime"], "couchmix-moonlight")
            self.assertEqual(grec["runtime_label"], "Stream")
            self.assertEqual(grec["source"]["kind"], "moonlight")
            self.assertEqual(grec["source"]["host_uuid"], self.sunshine.uniqueid)
            self.assertEqual(grec["source"]["app_id"], 881448767)
            self.assertIsNone(grec["save_path"])
            self.assertFalse(os.path.exists(sup.library.save_dir(gid)))

            # Verify payload/stream.json contains ONLY host_uuid and app_id (zero secrets/IPs)
            with open(os.path.join(sup.library.cart(gid), "payload", "stream.json"), "r", encoding="utf-8") as f:
                stream_payload = json.load(f)
            self.assertEqual(stream_payload, {"host_uuid": self.sunshine.uniqueid, "app_id": 881448767})
            self.assertTrue(os.path.isfile(os.path.join(sup.library.cart(gid), "cover.png")))

            # 6) Settings get/set (global + per-game override)
            s_set = sup.handle(None, {"cmd": "moonlight_settings_set", "settings": {"preset": "4k60", "stats_overlay": True}})
            self.assertTrue(s_set["ok"])
            self.assertEqual(s_set["settings"]["preset"], "4k60")
            ov_set = sup.handle(None, {
                "cmd": "moonlight_settings_set",
                "game_id": gid,
                "settings": {"preset": "1080p60"},
            })
            self.assertTrue(ov_set["ok"])
            s_get = sup.handle(None, {"cmd": "moonlight_settings_get", "game_id": gid})
            self.assertTrue(s_get["ok"])
            self.assertEqual(s_get["effective"]["resolution"], "1920x1080")
            self.assertEqual(s_get["game_override"]["preset"], "1080p60")

            # 7) Survives reconcile() across supervisor restart!
            sup.library.writer.flush()
            sup.library.games.clear()
            sup.library.reconcile()
            self.assertIn(gid, sup.library.games)
            self.assertEqual(sup.library.games[gid]["state"], "installed")

            # 8) Quit remote sends /cancel over mTLS
            qr = sup.handle(None, {"cmd": "moonlight_quit_remote", "host_uuid": self.sunshine.uniqueid})
            self.assertTrue(qr["ok"])
            self.assertEqual(self.sunshine.cancelled_sessions, 1)
            self.assertEqual(self.sunshine.current_game, 0)

            # 9) Unpin and unpair
            unpin = sup.handle(None, {"cmd": "moonlight_unpin_app", "host_uuid": self.sunshine.uniqueid, "app_id": 881448767})
            self.assertTrue(unpin["ok"])
            self.assertNotIn(gid, sup.library.games)

            unpair = sup.handle(None, {"cmd": "moonlight_unpair", "host_uuid": self.sunshine.uniqueid})
            self.assertTrue(unpair["ok"])
            self.assertTrue(unpair["removed"])

            # 10) Verify events.jsonl has ZERO pairing PINs or private keys
            sup.events.flush()
            with open(os.path.join(sup.args.results, "events.jsonl"), "r", encoding="utf-8") as ef:
                log_text = ef.read()
            self.assertNotIn(f'"pin": "{pin_val}"', log_text)
            self.assertNotIn("BEGIN PRIVATE KEY", log_text)
        finally:
            sup.events.close()

    def test_supervisor_wol_wake_launch_and_disconnect_classification(self):
        sup = _make_supervisor(self.tmp, wol_timeout=3.0)
        broadcasts = []
        orig_bcast = sup.broadcast
        sup.broadcast = lambda msg, droppable=False: (broadcasts.append(msg), orig_bcast(msg, droppable))
        try:
            # Pair & pin Steam Big Picture
            self.sunshine.expected_pin = "5566"
            self.sunshine.pin_ready_event.set()
            sup.library.moonlight_client.pair_host("127.0.0.1", "5566", http_port=self.sunshine.http_port)
            pin_r = sup.handle(None, {
                "cmd": "moonlight_pin_app",
                "host_uuid": self.sunshine.uniqueid,
                "app_id": 881448767,
            })
            self.assertTrue(pin_r["ok"], pin_r)
            gid = pin_r["id"]

            # Put PC to sleep; wake it when WoL magic packet is sent!
            self.sunshine.online = False
            wol_calls = []

            def fake_send_wol(mac, **kw):
                wol_calls.append((mac, kw))
                def wake_soon():
                    time.sleep(0.15)
                    self.sunshine.online = True
                threading.Thread(target=wake_soon, daemon=True).start()
                return moonlight.build_wol_packet(mac)

            captured_jail = {}
            captured_desc = {}
            proc_exit = threading.Event()
            real_popen = subprocess.Popen

            class FakeProc:
                pid = 99999999

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def poll(self):
                    return 1 if proc_exit.is_set() else None

                def wait(self, timeout=None):
                    proc_exit.wait(timeout if timeout is not None else 5.0)
                    return 1

                def communicate(self, input=None, timeout=None):
                    self.wait(timeout=timeout)
                    return ("", "")

            def selective_popen(cmd, *a, **kw):
                if cmd == ["/bin/true"]:
                    return FakeProc()
                return real_popen(cmd, *a, **kw)

            class FakeJail:
                def __init__(self, root, save_dir, man, *, heartbeat_fd=None, control_fd=None,
                             fullscreen=False, environ=None, extra_env=None, bwrap="bwrap",
                             die_with_parent=False, cache_dir=None, network=False,
                             network_mode=None, lan_stream_host=None, moonlight_launch=None,
                             moonlight_creds_dir=None, native_scale=None):
                    captured_jail.update(
                        save_dir=save_dir,
                        network=network,
                        network_mode=network_mode,
                        lan_stream_host=lan_stream_host,
                        moonlight_launch=moonlight_launch,
                        moonlight_creds_dir=moonlight_creds_dir,
                        native_scale=native_scale,
                    )
                    if moonlight_launch and os.path.isfile(moonlight_launch):
                        with open(moonlight_launch, "r", encoding="utf-8") as f:
                            captured_desc.update(json.load(f))
                    self.child_pid = 99999998
                    self.namespace_ids = {}

                def build(self):
                    return ["/bin/true"], []

                def close(self):
                    pass

                def release(self):
                    pass

                def release_network(self):
                    pass

                def read_info(self, timeout):
                    return 99999998

                def game_pid(self, timeout=2.0):
                    return 99999997

            with patch.object(moonlight, "discover_lan_hosts", return_value=[]), \
                 patch.object(moonlight, "send_wol", side_effect=fake_send_wol), \
                 patch.object(supmod.cartjail, "Jail", FakeJail), \
                 patch.object(supmod.subprocess, "Popen", side_effect=selective_popen), \
                 patch.object(supmod.os, "killpg", lambda *_a, **_kw: None), \
                 patch.object(sup, "start_network", lambda g: None):
                r = sup.launch(game=gid)
                self.assertTrue(r["ok"], r)
                # Verify WoL sent and waking->online events emitted
                self.assertEqual(len(wol_calls), 1)
                wake_states = [b["state"] for b in broadcasts if b.get("event") == "moonlight_waking"]
                self.assertIn("waking", wake_states)
                self.assertIn("online", wake_states)

                # Verify Jail got lan_stream params & launch descriptor
                self.assertIsNone(captured_jail["save_dir"])
                self.assertFalse(os.path.exists(sup.library.save_dir(gid)))
                self.assertEqual(captured_jail["network_mode"], "lan_stream")
                self.assertEqual(captured_jail["lan_stream_host"], "127.0.0.1")
                self.assertEqual(captured_jail["moonlight_creds_dir"], sup.library.moonlight_store.root)
                self.assertEqual(captured_desc["host"], "127.0.0.1")
                self.assertEqual(captured_desc["app_id"], 881448767)
                self.assertEqual(captured_desc["creds_dir"], "/run/couchmix/moonlight-creds")

                # Simulate mid-stream network loss (first_frame already drawn + ENet disconnect log)
                g = sup.game
                g.first_frame = time.monotonic()
                with open(g.log_path, "a", encoding="utf-8") as lf:
                    lf.write("ENet peer connection lost from 192.168.1.50\n")
                proc_exit.set()
                g.waiter.join(timeout=5.0)

            # Unexpected network drop must NOT increment failures & must carry reconnectable=True
            self.assertEqual(sup.failures.get(gid, 0), 0)
            term = next(b for b in reversed(broadcasts) if b.get("event") == "terminated")
            self.assertEqual(term["stream_disconnect_reason"], "network_lost")
            self.assertTrue(term["reconnectable"])
            self.assertEqual(term["host_name"], self.sunshine.hostname)
            self.assertEqual(term["game_id"], gid)

            # Diagnostics recorded & redacted
            diag = sup.get_stream_diagnostics()
            self.assertIsNotNone(diag)
            self.assertEqual(diag["reason"], "network_lost")
            self.assertTrue(diag["reconnectable"])

            # Verify other disconnect classifications directly
            def _classify(log_text, rc, reason, detail=None, first_frame=1.0):
                logp = os.path.join(self.tmp, f"cls-{secrets.token_hex(4)}.log")
                with open(logp, "w", encoding="utf-8") as f:
                    f.write(log_text)
                dg = supmod.Game(gid, logp, logp + ".frames", game_id=gid)
                dg.first_frame = first_frame
                return sup.classify_stream_disconnect(dg, rc, reason, detail)

            self.assertEqual(_classify("", 0, "quit"), ("clean_disconnect", False))
            self.assertEqual(_classify("App exited normally", 0, "exited"), ("remote_closed", False))
            self.assertEqual(_classify("Failed to initialize video decoder rkmpp", 1, "crashed"),
                             ("decoder_init_failed", False))
            self.assertEqual(_classify("Connection refused to host", 1, "crashed", first_frame=None),
                             ("host_unreachable", True))
            self.assertEqual(_classify("RTSP connection lost", 1, "crashed"), ("network_lost", True))

            # Unpaired host must be refused at launch!
            sup.handle(None, {"cmd": "moonlight_unpair", "host_uuid": self.sunshine.uniqueid, "remove_pinned": False})
            r_unpaired = sup.launch(game=gid)
            self.assertFalse(r_unpaired["ok"])
            self.assertEqual(r_unpaired["reason"], "host_not_paired")
        finally:
            sup.events.close()

    def test_cross_layer_store_supervisor_jail_and_c_wrapper_integration(self):
        """End-to-end seam test across store, manifest, supervisor, Jail, and couchmix-moonlight C binary."""
        from runner import jail as cartjail
        from runner import manifest as cartmanifest

        sup = _make_supervisor(self.tmp)
        try:
            self.sunshine.expected_pin = "4242"
            self.sunshine.pin_ready_event.set()
            paired_host = sup.library.moonlight_client.pair_host(
                "127.0.0.1", "4242", http_port=self.sunshine.http_port
            )
            pin_res = sup.library.cmd_moonlight_pin_app({
                "host_uuid": self.sunshine.uniqueid,
                "app_id": 881448767,
            })
            self.assertTrue(pin_res["ok"])
            gid = pin_res["game"]["id"]
            rec = sup.library.games[gid]
            tree = os.path.join(sup.library.dir(gid), "root")

            # Real manifest refuses untrusted load, accepts supervisor internal load
            with open(os.path.join(tree, "manifest.json"), "rb") as f:
                raw = f.read()
            with self.assertRaises(cartmanifest.Refused) as ctx:
                cartmanifest.Manifest(cartmanifest.loads(raw))
            self.assertEqual(ctx.exception.reason, "runtime_unsupported")
            man = cartmanifest.Manifest(cartmanifest.loads(raw), allow_internal_runtime=True)
            self.assertEqual(man.runtime, "couchmix-moonlight")

            # Supervisor writes launch descriptor matching couchmix_moonlight.c schema (including host_uuid)
            host = sup.library.moonlight_store.get_host(self.sunshine.uniqueid)
            effective = moonlight.resolve_stream_settings(
                {"preset": "4k60", "codec": "hevc", "stats_overlay": True},
                tv_mode="4k", link_type="ethernet", hw_decode=True, board="rock5c",
            )
            launch_path = sup._write_moonlight_launch_descriptor(host, "192.168.1.50", rec, effective)
            self.addCleanup(lambda: os.path.exists(launch_path) and os.unlink(launch_path))
            with open(launch_path, "r", encoding="utf-8") as f:
                launch_obj = json.load(f)
            self.assertEqual(launch_obj["host_uuid"], self.sunshine.uniqueid)
            self.assertEqual(launch_obj["app_id"], 881448767)
            self.assertEqual(launch_obj["width"], 3840)

            # Real Jail.build() mounts launch descriptor, creds, COUCHMIX_LIVE_STREAM=1, native_scale=True
            console_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            runtimes_dir = os.path.join(console_dir, "runner", "runtimes")
            c_bin = os.path.join(runtimes_dir, "couchmix-moonlight")
            if not os.path.exists(c_bin):
                subprocess.run(["make", "-s", "-C", runtimes_dir, "couchmix-moonlight"], check=True)
            shim_path = os.path.join(console_dir, "runner", "couchmix-shim.so")
            if not os.path.exists(shim_path):
                subprocess.run(["make", "-s", "-C", os.path.join(console_dir, "runner"), "couchmix-shim.so"], check=True)

            j = cartjail.Jail(
                tree, None, man,
                shim=shim_path,
                runtimes_dir=runtimes_dir,
                network=True,
                network_mode="lan_stream",
                lan_stream_host="192.168.1.50",
                moonlight_launch=launch_path,
                moonlight_creds_dir=sup.library.moonlight_store.root,
                native_scale=True,
                video_decoders=[],
            )
            try:
                argv, _fds = j.build()
            finally:
                j.close()
                j.release()
            joined = " ".join(argv)
            self.assertIn("--unshare-net", argv)
            self.assertIn("--ro-bind " + launch_path + " /run/couchmix/stream-launch.json", joined)
            self.assertIn("--ro-bind " + sup.library.moonlight_store.root + " /run/couchmix/moonlight-creds", joined)
            self.assertIn("--setenv COUCHMIX_LIVE_STREAM 1", joined)
            self.assertNotIn("COUCHMIX_HIDE_SCALE", joined)

            # Real compiled couchmix-moonlight C wrapper parses pinned stream.json + supervisor launch JSON
            fake_qt = os.path.join(self.tmp, "fake-moonlight-qt.sh")
            out_file = os.path.join(self.tmp, "qt-argv.txt")
            with open(fake_qt, "w", encoding="utf-8") as f:
                f.write(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {out_file}\n")
            os.chmod(fake_qt, 0o755)
            env = dict(os.environ)
            env["COUCHMIX_MOONLIGHT_BIN"] = fake_qt
            env["COUCHMIX_MOONLIGHT_LAUNCH"] = launch_path
            res = subprocess.run(
                [c_bin, os.path.join(tree, "payload", "stream.json")],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            with open(out_file, "r", encoding="utf-8") as f:
                qt_args = f.read().splitlines()
            self.assertEqual(qt_args[0], "stream")
            self.assertIn("--fullscreen", qt_args)
            self.assertIn("--no-quit-after", qt_args)
            self.assertIn("--performance-overlay", qt_args)
            self.assertIn("192.168.1.50", qt_args)
            self.assertIn("Steam Big Picture", qt_args)
        finally:
            sup.events.close()


if __name__ == "__main__":
    unittest.main()
