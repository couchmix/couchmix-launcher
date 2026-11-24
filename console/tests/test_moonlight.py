"""Offline unit & integration tests for Milestone 023 Moonlight core, store, and supervisor IPC.

Runs against a real in-process fake Sunshine HTTP + HTTPS/mTLS server using
OpenSSL-generated X.509 certificates and completely independent server-side
crypto helpers (zero internet access, zero third-party deps).
"""

import hashlib
import http.server
import json
import os
import re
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


# ─── Independent server-side crypto helpers (NEVER importing moonlight.* crypto) ──

def _srv_openssl(args, *, stdin_bytes=None):
    proc = subprocess.run(
        ["openssl", *args],
        input=stdin_bytes,
        capture_output=True,
        check=True,
        timeout=15.0,
    )
    return proc.stdout


def _srv_cert_sha256(pem_text):
    der = ssl.PEM_cert_to_DER_cert(pem_text)
    return hashlib.sha256(der).hexdigest().lower()


def _srv_extract_cert_signature(pem_text):
    """Extract X.509 signatureValue BIT STRING bytes independently via `openssl asn1parse`."""
    der = ssl.PEM_cert_to_DER_cert(pem_text)
    parsed = _srv_openssl(["asn1parse", "-inform", "DER"], stdin_bytes=der).decode("ascii", "replace")
    sig_match = None
    for line in parsed.splitlines():
        m = re.match(r"^\s*(\d+):d=1\s+hl=(\d+)\s+l=\s*(\d+)\s+prim:\s+BIT STRING", line)
        if m:
            sig_match = m
    if sig_match is None:
        raise AssertionError(f"asn1parse did not find depth-1 BIT STRING signature:\n{parsed}")
    offset, hl, length = int(sig_match.group(1)), int(sig_match.group(2)), int(sig_match.group(3))
    # Skip 1-byte unused-bits octet at start of BIT STRING value.
    return der[offset + hl + 1:offset + hl + length]


def _srv_aes_128_ecb_encrypt(key_bytes, plaintext):
    return _srv_openssl(
        ["enc", "-aes-128-ecb", "-nopad", "-e", "-K", key_bytes.hex()],
        stdin_bytes=plaintext,
    )


def _srv_aes_128_ecb_decrypt(key_bytes, ciphertext):
    return _srv_openssl(
        ["enc", "-aes-128-ecb", "-nopad", "-d", "-K", key_bytes.hex()],
        stdin_bytes=ciphertext,
    )


def _srv_rsa_sign_sha256(key_path, data):
    return _srv_openssl(["dgst", "-sha256", "-sign", key_path], stdin_bytes=data)


def _srv_rsa_verify_sha256(cert_pem, data, signature):
    with tempfile.TemporaryDirectory(prefix="cm-srv-ver-") as td:
        cert_file = os.path.join(td, "cert.pem")
        pub_file = os.path.join(td, "pub.pem")
        sig_file = os.path.join(td, "sig.bin")
        with open(cert_file, "w", encoding="ascii") as f:
            f.write(cert_pem)
        with open(sig_file, "wb") as f:
            f.write(signature)
        pub_pem = _srv_openssl(["x509", "-in", cert_file, "-pubkey", "-noout"])
        with open(pub_file, "wb") as f:
            f.write(pub_pem)
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", pub_file, "-signature", sig_file],
            input=data,
            capture_output=True,
            timeout=10.0,
        )
        return proc.returncode == 0


def _qsettings_unescape_ini_string(raw):
    """Independent Qt6 QSettings::IniFormat unescaper (mirroring
    QSettingsPrivate::iniUnescapedString) for round-trip verification."""
    s = raw
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    simple = {
        "0": "\0",
        "a": "\a",
        "b": "\b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
        '"': '"',
    }
    code_units = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt in simple:
                code_units.append(ord(simple[nxt]))
                i += 2
            elif nxt == "x":
                i += 2
                j = i
                while j < n and j - i < 4 and s[j] in "0123456789abcdefABCDEF":
                    j += 1
                code_units.append(int(s[i:j], 16))
                i = j
            else:
                code_units.append(ord(nxt))
                i += 2
        else:
            code_units.append(ord(ch))
            i += 1
    raw_utf16 = b"".join(u.to_bytes(2, "big") for u in code_units)
    return raw_utf16.decode("utf-16-be")


def _qsettings_parse_ini(text):
    """Parse QSettings INI text into {section: {key: unescaped_str_or_bytes}}."""
    sections = {}
    cur = "General"
    sections[cur] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            cur = line[1:-1]
            sections.setdefault(cur, {})
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            un = _qsettings_unescape_ini_string(v)
            if un.startswith("@ByteArray(") and un.endswith(")"):
                sections[cur][k] = un[len("@ByteArray("):-1].encode("latin1")
            else:
                sections[cur][k] = un
    return sections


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
    5-step GameStream pairing handshake, /serverinfo, /applist, /appasset, /cancel,
    using independent server-side OpenSSL crypto (no moonlight.* crypto imports)."""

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
        self.unpair_calls = 0
        self.seen_uniqueids = []

        # Pairing controls for tests
        self.pin_mode = "auto"  # "auto" | "wrong" | "reject" | "block" | "timeout"
        self.tamper_server_sig = False  # True -> flip signature byte / sign with rogue key
        self.step5_delay_event = None   # optional threading.Event to pause step 5 until set
        self.step5_started_event = threading.Event()
        self.expected_pin = None
        self.pin_ready_event = threading.Event()
        self.pair_started_event = threading.Event()
        self.paired_client_fps = set()
        self.paired_client_pems = []
        self._pair_sessions = {}

        tag = secrets.token_hex(3)
        self.pem_path, self.key_path, self.pem_text = _gen_cert(tmpdir, f"sunshine-{tag}", cn=hostname)
        self.rogue_pem_path, self.rogue_key_path, self.rogue_pem_text = _gen_cert(tmpdir, f"rogue-{tag}", cn="RoguePC")
        self.use_rogue_cert = False

        self._start_servers()

    def _active_ssl_context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        if self.use_rogue_cert:
            ctx.load_cert_chain(certfile=self.rogue_pem_path, keyfile=self.rogue_key_path)
        else:
            ctx.load_cert_chain(certfile=self.pem_path, keyfile=self.key_path)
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
                if cid:
                    parent.seen_uniqueids.append(cid)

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
                    parent.unpair_calls += 1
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
                            "client_cert_sig": _srv_extract_cert_signature(client_pem),
                            "client_fp": _srv_cert_sha256(client_pem),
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
                        client_challenge = _srv_aes_128_ecb_decrypt(sess["aes_key"], enc)
                        server_secret = secrets.token_bytes(16)
                        server_challenge = secrets.token_bytes(16)
                        server_cert_sig = _srv_extract_cert_signature(parent.pem_text)
                        server_hash = hashlib.sha256(client_challenge + server_cert_sig + server_secret).digest()
                        sess["server_secret"] = server_secret
                        sess["server_challenge"] = server_challenge
                        resp_enc = _srv_aes_128_ecb_encrypt(sess["aes_key"], server_hash + server_challenge)
                        return self._send_xml(
                            f'<root status_code="200"><paired>1</paired>'
                            f'<challengeresponse>{resp_enc.hex()}</challengeresponse></root>'
                        )

                    if "serverchallengeresp" in qs:
                        enc = bytes.fromhex(qs["serverchallengeresp"])
                        sess["client_hash_got"] = _srv_aes_128_ecb_decrypt(sess["aes_key"], enc)
                        sign_key = parent.rogue_key_path if parent.tamper_server_sig else parent.key_path
                        sig = _srv_rsa_sign_sha256(sign_key, sess["server_secret"])
                        pairing_secret = sess["server_secret"] + sig
                        return self._send_xml(
                            f'<root status_code="200"><paired>1</paired>'
                            f'<pairingsecret>{pairing_secret.hex()}</pairingsecret></root>'
                        )

                    if "clientpairingsecret" in qs:
                        raw = bytes.fromhex(qs["clientpairingsecret"])
                        c_secret, c_sig = raw[:16], raw[16:]
                        if not _srv_rsa_verify_sha256(sess["client_pem"], c_secret, c_sig):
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
                    parent.step5_started_event.set()
                    if parent.step5_delay_event is not None:
                        parent.step5_delay_event.wait(10.0)
                    return self._send_xml('<root status_code="200"><paired>1</paired></root>')

                if u.path == "/applist":
                    parent.applist_calls += 1
                    parts = ['<root status_code="200">']
                    for a in parent.apps:
                        hdr = "1" if a.get("hdr") else "0"
                        title_esc = (
                            str(a["title"])
                            .replace("&", "&amp;")
                            .replace("<", "&lt;")
                            .replace(">", "&gt;")
                        )
                        parts.append(
                            f'<App><ID>{a["id"]}</ID><AppTitle>{title_esc}</AppTitle>'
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


class FakeSystemServer:
    """Minimal Unix-socket couchmix-system stand-in for testing Supervisor.moonlight_env()."""

    def __init__(self, sock_path, state):
        self.sock_path = sock_path
        self.state = state
        self._stop = threading.Event()
        if os.path.exists(sock_path):
            os.unlink(sock_path)
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(sock_path)
        self._srv.listen(4)
        self._srv.settimeout(0.2)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = {"event": "system", "t": time.monotonic(), **self.state}
                conn.sendall((json.dumps(msg) + "\n").encode("utf-8"))
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def close(self):
        self._stop.set()
        try:
            self._srv.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)
        try:
            os.unlink(self.sock_path)
        except OSError:
            pass


def _make_supervisor(tmpdir, *, wol_timeout=2.0, system_socket=None, bwrap="bwrap"):
    argv = [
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
        "--allow-private",
        "--bwrap", bwrap,
        "--moonlight-wol-timeout", str(wol_timeout),
    ]
    if system_socket:
        argv.extend(["--system-socket", system_socket])
    args = supmod.arg_parser().parse_args(argv)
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

    def test_aes_128_ecb_known_answer_vector_and_cert_sig_matches_openssl(self):
        # NIST FIPS-197 Appendix B known-answer test vector
        key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
        pt = bytes.fromhex("3243f6a8885a308d313198a2e0370734")
        expected_ct = bytes.fromhex("3925841d02dc09fbdc118597196a0b32")
        self.assertEqual(moonlight.aes_128_ecb_encrypt(key, pt), expected_ct)
        self.assertEqual(moonlight.aes_128_ecb_decrypt(key, expected_ct), pt)

        # Verify moonlight.extract_cert_signature matches independent openssl asn1parse
        self.assertEqual(
            moonlight.extract_cert_signature(self.sunshine.pem_text),
            _srv_extract_cert_signature(self.sunshine.pem_text),
        )

    def test_qsettings_escaping_and_render_moonlight_conf_round_trip(self):
        # Test Qt6 QSettings::IniFormat string escaping edge cases
        for sample in (
            "Living Room PC",
            " leading and trailing ",
            "a;b,c=d",
            'quote"and\\slash\nline2\t\0end',
            "\x01a\x1fF",  # hex digits immediately after \xHH
            "Pokémon™ — Café 🎮",
        ):
            with self.subTest(sample=sample):
                escaped = moonlight.format_qsettings_ini_string(sample)
                self.assertTrue(escaped.isascii())
                self.assertNotIn("\n", escaped)
                self.assertEqual(_qsettings_unescape_ini_string(escaped), sample)

        # Tricky raw bytearrays (MAC with special bytes + PEM with '=' padding)
        for blob in (
            b"\xaa\xbb\xcc\xdd\xee\xff",
            b"\xaa\x0a\x3d\x00\x22\x30",
            b"\x01a\x02B\x7f\x80",
            self.sunshine.pem_text.encode("ascii"),
        ):
            with self.subTest(blob=blob[:16]):
                formatted = moonlight.format_qsettings_bytearray(blob)
                self.assertTrue(formatted.isascii())
                self.assertNotIn("\n", formatted)
                un = _qsettings_unescape_ini_string(formatted)
                self.assertTrue(un.startswith("@ByteArray(") and un.endswith(")"))
                self.assertEqual(un[len("@ByteArray("):-1].encode("latin1"), blob)

        # Full Moonlight.conf rendering + single-host isolation check
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        _, _, cid1 = hs.ensure_client_identity()
        _, _, cid2 = hs.ensure_client_identity()
        self.assertEqual(cid1, cid2)
        self.assertRegex(cid1, r"^[0-9a-f]{16}$")

        host1 = hs.save_host({
            "uuid": self.sunshine.uniqueid,
            "name": "Living Room PC",
            "address": "192.168.1.50",
            "port": 47984,
            "http_port": 47989,
            "mac": "AA:BB:CC:DD:EE:FF",
            "cert_pem": self.sunshine.pem_text,
        })
        # Save a second paired PC that MUST NOT appear in Moonlight.conf for host1
        hs.save_host({
            "uuid": "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb",
            "name": "Office PC",
            "address": "192.168.1.99",
            "port": 47984,
            "http_port": 47989,
            "mac": "11:22:33:44:55:66",
            "cert_pem": self.sunshine.rogue_pem_text,
        })

        conf = moonlight.render_moonlight_conf(
            hs,
            host1,
            resolved_ip="192.168.1.50",
            http_port=47989,
            app_id=881448767,
            app_name="Pokémon™ — Café",
            is_hdr=True,
        )
        self.assertNotIn("Office PC", conf)
        self.assertNotIn("bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb", conf)
        self.assertNotIn("192.168.1.99", conf)

        parsed = _qsettings_parse_ini(conf)
        self.assertEqual(parsed["General"]["uniqueid"], cid1)
        self.assertEqual(parsed["General"]["certificate"], hs.client_cert_pem().encode("ascii"))
        self.assertEqual(parsed["General"]["key"], hs.client_key_pem().encode("ascii"))
        self.assertEqual(parsed["hosts"]["size"], "1")
        self.assertEqual(parsed["hosts"]["1\\uuid"], self.sunshine.uniqueid)
        self.assertEqual(parsed["hosts"]["1\\hostname"], "Living Room PC")
        self.assertEqual(parsed["hosts"]["1\\customname"], "false")
        self.assertEqual(parsed["hosts"]["1\\mac"], bytes.fromhex("aabbccddeeff"))
        self.assertEqual(parsed["hosts"]["1\\localaddress"], "192.168.1.50")
        self.assertEqual(parsed["hosts"]["1\\localport"], "47989")
        self.assertEqual(parsed["hosts"]["1\\manualaddress"], "192.168.1.50")
        self.assertEqual(parsed["hosts"]["1\\manualport"], "47989")
        self.assertEqual(parsed["hosts"]["1\\nvidiasw"], "false")
        self.assertEqual(parsed["hosts"]["1\\srvcert"], self.sunshine.pem_text.encode("ascii"))
        self.assertEqual(parsed["hosts"]["1\\apps\\size"], "1")
        self.assertEqual(parsed["hosts"]["1\\apps\\1\\id"], "881448767")
        self.assertEqual(parsed["hosts"]["1\\apps\\1\\name"], "Pokémon™ — Café")
        self.assertEqual(parsed["hosts"]["1\\apps\\1\\hdr"], "true")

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
        self.assertEqual(moonlight.validate_host_address("127.0.0.1", allow_loopback=True), ("127.0.0.1", 47989))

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
            "0.1.2.3",
            "127.0.0.1",
            "localhost",
            "169.254.1.2",
            "10.0.2.2",
            "10.0.2.100",
            "255.255.255.255",
            "224.0.0.1",
            "240.0.0.1",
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
        self.assertRegex(cid, r"^[0-9a-f]{16}$")
        self.assertTrue(os.path.isfile(pem_path))
        self.assertTrue(os.path.isfile(key_path))
        self.assertTrue(os.path.isfile(hs.uniqueid_path))
        self.assertEqual(stat.S_IMODE(os.stat(hs.root).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(pem_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(key_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(hs.uniqueid_path).st_mode), 0o600)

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

        # update_host_address with address=None leaves address untouched
        hs.update_host_address(self.sunshine.uniqueid, address=None, name="Renamed PC")
        rec = hs.get_host(self.sunshine.uniqueid)
        self.assertEqual(rec["address"], "127.0.0.1")
        self.assertEqual(rec["name"], "Renamed PC")

        hs.save_settings({"preset": "720p60", "stats_overlay": True})
        self.assertEqual(stat.S_IMODE(os.stat(hs.settings_path).st_mode), 0o600)
        loaded = hs.load_settings()
        self.assertEqual(loaded["preset"], "720p60")
        self.assertEqual(loaded["resolution"], "1280x720")
        self.assertEqual(loaded["bitrate_kbps"], 10000)
        self.assertTrue(loaded["stats_overlay"])

    def test_full_pin_pairing_handshake_approved(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
        _, _, expected_cid = hs.ensure_client_identity()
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
        started = mgr.start("127.0.0.1", http_port=self.sunshine.http_port)
        self.assertRegex(started["pin"], r"^\d{4}$")
        self.assertTrue(done.wait(10.0), events)

        states = [e["state"] for e in events]
        self.assertIn("pin", states)
        self.assertIn("pairing", states)
        self.assertEqual(states[-1], "paired", events)
        paired_ev = events[-1]
        self.assertEqual(paired_ev["host"]["uuid"], self.sunshine.uniqueid)
        self.assertEqual(paired_ev["steam_app"], {"app_id": 881448767, "name": "Steam Big Picture"})
        self.assertIn(expected_cid, self.sunshine.seen_uniqueids)

        saved = hs.get_host(self.sunshine.uniqueid)
        self.assertIsNotNone(saved)
        self.assertEqual(saved["cert_sha256"], _srv_cert_sha256(self.sunshine.pem_text))

    def test_pairing_rejects_tampered_server_signature_anti_mitm(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
        self.sunshine.expected_pin = "4321"
        self.sunshine.pin_ready_event.set()
        self.sunshine.tamper_server_sig = True
        self.sunshine.unpair_calls = 0

        with self.assertRaises(moonlight.MoonlightError) as ctx:
            client.pair_host("127.0.0.1", "4321", http_port=self.sunshine.http_port)
        self.assertEqual(ctx.exception.code, "cert_mismatch")
        self.assertIsNone(hs.get_host(self.sunshine.uniqueid))
        self.assertGreaterEqual(self.sunshine.unpair_calls, 1)

    def test_pairing_cancel_during_step5_mtls_unpairs_and_does_not_persist(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
        self.sunshine.step5_delay_event = threading.Event()
        self.sunshine.step5_started_event.clear()
        self.sunshine.unpair_calls = 0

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
        mgr.start("127.0.0.1", http_port=self.sunshine.http_port)
        self.assertTrue(self.sunshine.step5_started_event.wait(10.0), "step 5 did not start")

        res = mgr.cancel()
        self.assertTrue(res["cancelled"])
        self.sunshine.step5_delay_event.set()
        self.assertTrue(done.wait(5.0), events)
        # Allow background thread to complete its unpair cleanup
        time.sleep(0.15)
        self.assertEqual(events[-1]["state"], "cancelled")
        self.assertIsNone(hs.get_host(self.sunshine.uniqueid))
        self.assertGreaterEqual(self.sunshine.unpair_calls, 1)

    def test_pin_pairing_wrong_pin_cancelled_and_timeout(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)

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
        mgr.start("127.0.0.1", http_port=self.sunshine.http_port)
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
        mgr2.start("127.0.0.1", http_port=self.sunshine.http_port)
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
        mgr3.start("127.0.0.1", http_port=self.sunshine.http_port, timeout=0.6)
        self.assertTrue(done3.wait(5.0))
        self.assertEqual(events3[-1]["state"], "failed")
        self.assertEqual(events3[-1]["reason"], "timeout")

    def test_server_cert_pinning_rejects_mismatched_cert(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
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

    def test_serverinfo_mismatched_uniqueid_and_multi_candidate_rediscovery(self):
        sup = _make_supervisor(self.tmp)
        other_pc = FakeSunshineServer(
            self.tmp,
            uniqueid="ffffffff-ffff-4fff-ffff-ffffffffffff",
            hostname="Rogue Neighbor PC",
            mac="66:55:44:33:22:11",
        )
        try:
            self.sunshine.expected_pin = "7788"
            self.sunshine.pin_ready_event.set()
            paired = sup.library.moonlight_client.pair_host(
                "127.0.0.1", "7788", http_port=self.sunshine.http_port
            )

            # Point the paired host's cached HTTP/HTTPS ports at `other_pc` (simulating DHCP swap)
            sup.library.moonlight_store.update_host_address(
                paired["uuid"],
                "127.0.0.1",
                http_port=other_pc.http_port,
                https_port=other_pc.https_port,
            )

            # 1) cmd_moonlight_hosts MUST NOT mark paired host online or overwrite MAC/name
            hosts_r = sup.handle(None, {"cmd": "moonlight_hosts"})
            self.assertTrue(hosts_r["ok"])
            h_pub = hosts_r["hosts"][0]
            self.assertFalse(h_pub["online"])
            self.assertEqual(h_pub["status"], "asleep")
            stored = sup.library.moonlight_store.get_host(paired["uuid"])
            self.assertEqual(stored["mac"], "AA:BB:CC:DD:EE:FF")
            self.assertEqual(stored["name"], "Living Room PC")

            # 2) Even if uniqueid matches, unauthenticated MAC/name change MUST NOT stick
            #    when verify_pinned_tls fails!
            sup.library.moonlight_store.update_host_address(
                paired["uuid"],
                "127.0.0.1",
                http_port=self.sunshine.http_port,
                https_port=self.sunshine.https_port,
            )
            orig_mac = self.sunshine.mac
            self.sunshine.mac = "DE:AD:BE:EF:00:01"
            self.sunshine.use_rogue_cert = True
            try:
                sup.handle(None, {"cmd": "moonlight_hosts"})
                self.assertEqual(
                    sup.library.moonlight_store.get_host(paired["uuid"])["mac"],
                    "AA:BB:CC:DD:EE:FF",
                )
            finally:
                self.sunshine.mac = orig_mac
                self.sunshine.use_rogue_cert = False

            # 3) _ensure_moonlight_host_online rejects mismatched uniqueid and falls through
            #    to mDNS re-discovery; rediscover_host_ip skips rogue candidate #1 and verifies real PC #2!
            sup.library.moonlight_store.update_host_address(
                paired["uuid"],
                "127.0.0.1",
                http_port=other_pc.http_port,
                https_port=other_pc.https_port,
            )
            fake_mdns = [
                {
                    "uuid": self.sunshine.uniqueid,
                    "name": "Spoofer",
                    "address": "127.0.0.1",
                    "port": other_pc.https_port,  # wrong cert!
                    "http_port": other_pc.http_port,
                    "mac": other_pc.mac,
                    "online": True,
                },
                {
                    "uuid": self.sunshine.uniqueid,
                    "name": self.sunshine.hostname,
                    "address": "127.0.0.1",
                    "port": self.sunshine.https_port,  # real pinned cert!
                    "http_port": self.sunshine.http_port,
                    "mac": self.sunshine.mac,
                    "online": True,
                },
            ]
            with patch.object(moonlight, "discover_lan_hosts", return_value=fake_mdns):
                resolved, problem = sup._ensure_moonlight_host_online(
                    "g1",
                    sup.library.moonlight_store.get_host(paired["uuid"]),
                    {"wol_enabled": False},
                    threading.Event(),
                )
            self.assertIsNone(problem)
            self.assertEqual(resolved["port"], self.sunshine.https_port)
            self.assertEqual(resolved["http_port"], self.sunshine.http_port)

            # 4) verify_pinned_tls wraps connection-refused errors into MoonlightError
            with self.assertRaises(moonlight.MoonlightError) as ctx_ref:
                sup.library.moonlight_client.verify_pinned_tls(
                    "127.0.0.1", 1, paired["cert_sha256"], timeout=0.5
                )
            self.assertIn(ctx_ref.exception.code, ("unreachable", "timeout", "tls_error"))
        finally:
            other_pc.close()
            sup.events.close()

    def test_applist_cache_cover_magic_bytes_and_max_size(self):
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
        self.sunshine.expected_pin = "1357"
        self.sunshine.pin_ready_event.set()
        host = client.pair_host("127.0.0.1", "1357", http_port=self.sunshine.http_port)

        self.sunshine.applist_calls = 0
        apps1 = client.app_list(host, force=False, ttl_s=60.0)
        apps2 = client.app_list(host, force=False, ttl_s=60.0)
        self.assertEqual(self.sunshine.applist_calls, 1)
        self.assertEqual(apps1, apps2)
        client.app_list(host, force=True)
        self.assertEqual(self.sunshine.applist_calls, 2)

        _, ext_png = client.app_asset(host, 881448767)
        _, ext_jpg = client.app_asset(host, 10001)
        self.assertEqual(ext_png, ".png")
        self.assertEqual(ext_jpg, ".jpg")

        self.sunshine.assets[99901] = b"<html>not an image</html>"
        with self.assertRaises(moonlight.MoonlightError) as ctx_bad:
            client.app_asset(host, 99901)
        self.assertEqual(ctx_bad.exception.code, "bad_cover")

        self.sunshine.assets[99902] = PNG_TINY + (b"\x00" * moonlight.COVER_MAX_BYTES)
        with self.assertRaises(moonlight.MoonlightError) as ctx_big:
            client.app_asset(host, 99902)
        self.assertEqual(ctx_big.exception.code, "cover_too_large")

    def test_wol_magic_packet_and_dhcp_rediscovery_stable_identity(self):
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

        id_before = urls.game_id(urls.moonlight_url(self.sunshine.uniqueid, 881448767))
        hs = moonlight.HostStore(os.path.join(self.tmp, "accounts"))
        client = moonlight.SunshineClient(hs, allow_loopback=True)
        self.sunshine.expected_pin = "2468"
        self.sunshine.pin_ready_event.set()
        host = client.pair_host("127.0.0.1", "2468", http_port=self.sunshine.http_port)

        hs.update_host_address(host["uuid"], "192.0.2.99", http_port=47989, https_port=47984)
        self.assertEqual(hs.get_host(host["uuid"])["address"], "192.0.2.99")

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
        self.assertEqual(id_before, urls.game_id(urls.moonlight_url(updated["uuid"], 881448767)))

        hs.update_host_address(host["uuid"], "192.0.2.99", http_port=47989, https_port=47984)
        self.sunshine.use_rogue_cert = True
        with patch.object(moonlight, "discover_lan_hosts", return_value=fake_mdns):
            with self.assertRaises(moonlight.MoonlightError) as ctx:
                client.rediscover_host_ip(host["uuid"])
        self.assertEqual(ctx.exception.code, "cert_mismatch")
        self.assertEqual(hs.get_host(host["uuid"])["address"], "192.0.2.99")

    def test_supervisor_moonlight_env_queries_couchmix_system_for_4k_and_wifi(self):
        sock_path = os.path.join("/tmp", f"cm-sys-{secrets.token_hex(6)}.sock")
        self.addCleanup(lambda: os.path.exists(sock_path) and os.unlink(sock_path))
        fake_sys = FakeSystemServer(sock_path, {
            "display": {
                "outputs": [{"name": "HDMI-A-1", "enabled": True, "mode": {"width": 3840, "height": 2160, "hz": 60}}],
            },
            "network": {
                "ethernet": {"device": "eth0", "connected": True},
                "wifi": None,
            },
        })
        sup = _make_supervisor(self.tmp, system_socket=sock_path)
        try:
            with patch.dict(os.environ, {"COUCHMIX_BOARD": "rock5c"}):
                env_4k = sup.moonlight_env()
                self.assertEqual(env_4k["tv_mode"], "4k")
                self.assertEqual(env_4k["link_type"], "ethernet")
                self.assertEqual(env_4k["board"], "rock5c")
                self.assertTrue(env_4k["hw_decode"])

                r_eth = sup.handle(None, {"cmd": "moonlight_settings_get"})
                self.assertTrue(r_eth["ok"])
                self.assertEqual(r_eth["effective"]["resolution"], "3840x2160")
                self.assertEqual(r_eth["effective"]["bitrate_kbps"], 45000)
                self.assertEqual(r_eth["effective"]["codec"], "hevc")
                self.assertTrue(r_eth["effective"]["native_scale"])

                # Switch link to Wi-Fi -> Auto drops to 1080p + native_scale=False
                fake_sys.state["network"] = {
                    "ethernet": None,
                    "wifi": {"device": "wlan0", "connected": True, "ssid": "HomeWiFi"},
                }
                env_wifi = sup.moonlight_env()
                self.assertEqual(env_wifi["tv_mode"], "4k")
                self.assertEqual(env_wifi["link_type"], "wifi")

                r_wifi = sup.handle(None, {"cmd": "moonlight_settings_get"})
                self.assertTrue(r_wifi["ok"])
                self.assertEqual(r_wifi["effective"]["resolution"], "1920x1080")
                self.assertEqual(r_wifi["effective"]["bitrate_kbps"], 20000)
                self.assertFalse(r_wifi["effective"]["native_scale"])
        finally:
            fake_sys.close()
            sup.events.close()

    def test_adaptive_auto_settings_and_per_game_overrides(self):
        base = dict(moonlight.DEFAULT_SETTINGS)

        eff_4k = moonlight.resolve_stream_settings(
            base, tv_mode="4k", link_type="ethernet", board="rock5c", hw_decode=True,
        )
        self.assertEqual(eff_4k["resolution"], "3840x2160")
        self.assertEqual(eff_4k["fps"], 60)
        self.assertEqual(eff_4k["codec"], "hevc")
        self.assertEqual(eff_4k["bitrate_kbps"], 45000)
        self.assertEqual(eff_4k["decoder"], "rkmpp")
        self.assertTrue(eff_4k["native_scale"])

        eff_wifi = moonlight.resolve_stream_settings(
            base, tv_mode="4k", link_type="wifi", board="pi5", hw_decode=True,
        )
        self.assertEqual(eff_wifi["resolution"], "1920x1080")
        self.assertEqual(eff_wifi["codec"], "hevc")
        self.assertEqual(eff_wifi["bitrate_kbps"], 20000)
        self.assertEqual(eff_wifi["decoder"], "v4l2")
        self.assertFalse(eff_wifi["native_scale"])

        eff_720 = moonlight.resolve_stream_settings(
            base, game_override={"preset": "720p60"}, tv_mode="4k", link_type="ethernet",
            board="pi5", hw_decode=True,
        )
        self.assertEqual(eff_720["resolution"], "1280x720")
        self.assertEqual(eff_720["bitrate_kbps"], 10000)
        self.assertFalse(eff_720["native_scale"])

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

    def test_validator_and_supervisor_refuse_untrusted_moonlight_cmx(self):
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

        cmx_path = os.path.join(self.tmp, "evil-moonlight.cmx")
        with zipfile.ZipFile(cmx_path, "w") as z:
            z.writestr("manifest.json", json.dumps(ml_manifest))
            z.writestr("payload/stream.json", json.dumps({"host_uuid": self.sunshine.uniqueid, "app_id": 1}))
        res = validate.validate(cmx_path)
        self.assertFalse(res["ok"])
        self.assertEqual(res["reason"], "runtime_unsupported")

        with self.assertRaises(urls.BadURL):
            urls.normalize(f"moonlight://{self.sunshine.uniqueid}/881448767")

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

    def test_supervisor_ipc_discovered_host_pair_unpin_and_settings_replies(self):
        sup = _make_supervisor(self.tmp)
        broadcasts = []
        orig_bcast = sup.broadcast
        sup.broadcast = lambda msg, droppable=False: (broadcasts.append(msg), orig_bcast(msg, droppable))
        try:
            # 1) Discover -> verify port is HTTPS port and http_port is HTTP port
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
            row = disc["hosts"][0]
            self.assertEqual(row["uuid"], self.sunshine.uniqueid)
            self.assertEqual(row["port"], self.sunshine.https_port)
            self.assertEqual(row["http_port"], self.sunshine.http_port)
            self.assertFalse(row["paired"])

            # 2) Pair using discovered row's address + http_port (even if port=https_port is also sent!)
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
                "address": row["address"],
                "port": row["port"],            # HTTPS port — must NOT be used when http_port is present!
                "http_port": row["http_port"],  # HTTP pairing port
            })
            self.assertTrue(pair_r["ok"], pair_r)
            self.assertEqual(pair_r["http_port"], self.sunshine.http_port)
            self.assertTrue(done.wait(10.0), broadcasts)
            self.assertEqual(len(seen_pin), 1)
            pin_val = seen_pin[0]

            # 3) List hosts & apps
            hosts_r = sup.handle(None, {"cmd": "moonlight_hosts"})
            self.assertTrue(hosts_r["ok"])
            self.assertEqual(hosts_r["hosts"][0]["status"], "online")

            self.sunshine.current_game = 881448767
            apps_r = sup.handle(None, {"cmd": "moonlight_apps", "host_uuid": self.sunshine.uniqueid, "force": True})
            self.assertTrue(apps_r["ok"], apps_r)
            self.assertEqual(apps_r["current_game"], 881448767)

            # 4) Pin Steam Big Picture
            pin_r = sup.handle(None, {
                "cmd": "moonlight_pin_app",
                "host_uuid": self.sunshine.uniqueid,
                "app_id": 881448767,
            })
            self.assertTrue(pin_r["ok"], pin_r)
            gid = pin_r["id"]

            # 5) Settings get/set including 720p60 + game_id echoed in per-game reply
            s_720 = sup.handle(None, {"cmd": "moonlight_settings_set", "settings": {"preset": "720p60"}})
            self.assertTrue(s_720["ok"], s_720)
            self.assertEqual(s_720["settings"]["preset"], "720p60")
            self.assertEqual(s_720["settings"]["resolution"], "1280x720")

            ov_set = sup.handle(None, {
                "cmd": "moonlight_settings_set",
                "game_id": gid,
                "settings": {"preset": "1080p60"},
            })
            self.assertTrue(ov_set["ok"], ov_set)
            self.assertEqual(ov_set["game_id"], gid)
            self.assertEqual(ov_set["game_override"]["preset"], "1080p60")

            # 6) Survives reconcile()
            sup.library.writer.flush()
            sup.library.games.clear()
            sup.library.reconcile()
            self.assertIn(gid, sup.library.games)

            # 7) Quit remote
            qr = sup.handle(None, {"cmd": "moonlight_quit_remote", "host_uuid": self.sunshine.uniqueid})
            self.assertTrue(qr["ok"])
            self.assertEqual(self.sunshine.cancelled_sessions, 1)

            # 8) Unpin reply MUST include id, game_id, host_uuid, app_id
            unpin = sup.handle(None, {"cmd": "moonlight_unpin_app", "host_uuid": self.sunshine.uniqueid, "app_id": 881448767})
            self.assertTrue(unpin["ok"], unpin)
            self.assertEqual(unpin["id"], gid)
            self.assertEqual(unpin["game_id"], gid)
            self.assertEqual(unpin["host_uuid"], self.sunshine.uniqueid)
            self.assertEqual(unpin["app_id"], 881448767)
            self.assertNotIn(gid, sup.library.games)

            # 9) Unpair + redaction check
            unpair = sup.handle(None, {"cmd": "moonlight_unpair", "host_uuid": self.sunshine.uniqueid})
            self.assertTrue(unpair["ok"])
            self.assertTrue(unpair["removed"])

            sup.events.flush()
            with open(os.path.join(sup.args.results, "events.jsonl"), "r", encoding="utf-8") as ef:
                log_text = ef.read()
            self.assertNotIn(f'"pin": "{pin_val}"', log_text)
            self.assertNotIn("BEGIN PRIVATE KEY", log_text)
        finally:
            sup.events.close()

    def test_classify_stream_disconnect_realistic_logs_and_failures(self):
        sup = _make_supervisor(self.tmp)
        try:
            startup_log = (
                "Initializing platform...done\n"
                "Resolving host name...done\n"
                "Starting RTSP handshake...done\n"
                "RTSP port: 48010\n"
                "Trying FFmpeg decoder hevc_rkmpp\n"
                "Using hardware decoder rkmpp / v4l2_dec\n"
                "ENet connected\n"
            )

            def _classify(extra_log, rc, reason, detail=None, first_frame=1.0):
                logp = os.path.join(self.tmp, f"cls-{secrets.token_hex(4)}.log")
                with open(logp, "w", encoding="utf-8") as f:
                    f.write(startup_log + extra_log)
                dg = supmod.Game("g1", logp, logp + ".frames", game_id="g1")
                dg.first_frame = first_frame
                return sup.classify_stream_disconnect(dg, rc, reason, detail)

            # 1) Clean player quit -> clean_disconnect
            self.assertEqual(_classify("", 0, "quit"), ("clean_disconnect", False))
            self.assertEqual(_classify("", None, "cancelled"), ("clean_disconnect", False))

            # 2) Real crashes / signals / supervisor kills -> (None, False) EVEN WITH RTSP/ENet/rkmpp in log!
            self.assertEqual(_classify("", -11, "crashed", "signal SIGSEGV"), (None, False))
            self.assertEqual(_classify("", 139, "crashed", "signal SIGSEGV"), (None, False))
            self.assertEqual(_classify("", 137, "oom", "killed at MemoryMax"), (None, False))
            self.assertEqual(_classify("", -9, "hang", "no frames"), (None, False))
            self.assertEqual(_classify("", 1, "tasks_max", "refused"), (None, False))
            self.assertEqual(_classify("", -9, "quit_timeout", "timed out"), (None, False))
            self.assertEqual(_classify("", -9, "launch_timeout", "timed out"), (None, False))

            # 3) Pre-first-frame unknown exit-code-1 crash (bad argv / wrapper error) -> (None, False), NOT host_unreachable!
            self.assertEqual(
                _classify("Unknown options: fullscreen\n", 1, "crashed", "exit code 1", first_frame=None),
                (None, False),
            )
            self.assertEqual(
                _classify("couchmix-moonlight: invalid stream-launch.json\n", 2, "crashed", "exit code 2", first_frame=None),
                (None, False),
            )

            # 4) Normal ROCK 5C clean exit (log has rkmpp!) -> remote_closed, NOT decoder_init_failed
            self.assertEqual(_classify("Stream ended\n", 0, "exited"), ("remote_closed", False))

            # 5) Normal ROCK 5C mid-stream network drop (log has rkmpp!) -> network_lost, NOT decoder_init_failed
            self.assertEqual(
                _classify("Connection terminated: -1\n", 1, "crashed"),
                ("network_lost", True),
            )
            self.assertEqual(
                _classify("ENET_EVENT_TYPE_DISCONNECT from peer\n", 1, "crashed"),
                ("network_lost", True),
            )

            # 6) Explicit decoder failure phrases -> decoder_init_failed
            self.assertEqual(
                _classify("Unable to initialize video decoder\n", 1, "crashed"),
                ("decoder_init_failed", False),
            )
            self.assertEqual(
                _classify("Failed to initialize video decoder\n", 1, "crashed"),
                ("decoder_init_failed", False),
            )

            # 7) Explicit host unreachable -> host_unreachable
            self.assertEqual(
                _classify("Connection refused\n", 1, "crashed", first_frame=None),
                ("host_unreachable", True),
            )
        finally:
            sup.events.close()

    def test_relaunch_does_not_block_lock_and_unpair_during_wol_rejects(self):
        sup = _make_supervisor(self.tmp, wol_timeout=3.0)
        broadcasts = []
        orig_bcast = sup.broadcast
        sup.broadcast = lambda msg, droppable=False: (broadcasts.append(msg), orig_bcast(msg, droppable))
        try:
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

            # Put PC to sleep and pause WoL until our test releases it
            self.sunshine.online = False
            wol_sent = threading.Event()
            release_wake = threading.Event()

            def fake_send_wol(mac, **kw):
                wol_sent.set()
                def wake_when_released():
                    release_wake.wait(5.0)
                    self.sunshine.online = True
                threading.Thread(target=wake_when_released, daemon=True).start()
                return moonlight.build_wol_packet(mac)

            with patch.object(moonlight, "discover_lan_hosts", return_value=[]), \
                 patch.object(moonlight, "send_wol", side_effect=fake_send_wol):
                # 1) Simulate relaunch() under self.lock -> MUST return immediately (async) and NOT hold self.lock!
                fake_prev = supmod.Game(gid, os.path.join(self.tmp, "prev.log"), os.path.join(self.tmp, "prev.frames"),
                                        game_id=gid, spec={"cart": None, "extra_args": [], "game": gid,
                                                           "profile": "default", "network_grant": None})
                with sup.lock:
                    ok = sup.relaunch(fake_prev)
                self.assertTrue(ok)
                self.assertTrue(wol_sent.wait(5.0), "WoL was not sent during async relaunch")

                # Verify sup.lock is NOT blocked while WoL polling is running!
                lock_ok = []
                def probe_lock():
                    got = sup.lock.acquire(blocking=False)
                    if got:
                        sup.lock.release()
                    lock_ok.append(got)
                t = threading.Thread(target=probe_lock)
                t.start()
                t.join(timeout=2.0)
                self.assertEqual(lock_ok, [True], "sup.lock was held during Moonlight WoL prepare!")

                # 2) Unpair the host DURING the WoL wait -> once PC wakes, second phase MUST reject with host_not_paired!
                prep_thread = sup.game.prepare_thread
                unpair_r = sup.handle(None, {
                    "cmd": "moonlight_unpair",
                    "host_uuid": self.sunshine.uniqueid,
                    "remove_pinned": False,
                })
                self.assertTrue(unpair_r["ok"])
                release_wake.set()
                prep_thread.join(timeout=5.0)

            rejected = [b for b in broadcasts if b.get("event") == "rejected"]
            self.assertTrue(any(r.get("reason") == "host_not_paired" for r in rejected), broadcasts)
            self.assertIsNone(sup.game)
        finally:
            sup.events.close()

    def test_cross_layer_store_supervisor_jail_moonlight_conf_and_c_wrapper(self):
        """End-to-end seam test driving sup.launch(game=gid) through real spawn_game,
        real Jail (with fake bwrap recorder), per-launch Moonlight.conf credential isolation,
        live /applist UTF-8 app_name resolution, and freshly compiled couchmix-moonlight."""
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            self.skipTest("C compiler (cc/gcc) not available")

        from runner import jail as cartjail
        from runner import manifest as cartmanifest

        # Compile couchmix-moonlight and couchmix-shim.so FRESH into self.tmp (never into source tree!)
        runner_dir = os.path.join(CONSOLE, "runner")
        runtimes_src_dir = os.path.join(runner_dir, "runtimes")
        tmp_runtimes_dir = os.path.join(self.tmp, "runtimes")
        os.makedirs(tmp_runtimes_dir, exist_ok=True)
        c_bin = os.path.join(tmp_runtimes_dir, "couchmix-moonlight")
        shim_path = os.path.join(self.tmp, "couchmix-shim.so")
        subprocess.run(
            [cc, "-O2", "-Wall", "-Wextra", "-Wno-unused-parameter",
             "-o", c_bin, os.path.join(runtimes_src_dir, "couchmix_moonlight.c")],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            [cc, "-O2", "-Wall", "-Wextra", "-Wno-unused-parameter",
             "-fPIC", "-fvisibility=hidden", "-shared",
             "-o", shim_path,
             os.path.join(runner_dir, "shim.c"),
             os.path.join(runner_dir, "shim_pulse.c"),
             "-ldl", "-lpthread"],
            check=True, capture_output=True, text=True,
        )

        # Fake bwrap recorder that snapshots argv, launch JSON, and creds_dir contents before exiting!
        record_json = os.path.join(self.tmp, "bwrap-record.json")
        saved_conf = os.path.join(self.tmp, "captured-Moonlight.conf")
        saved_launch = os.path.join(self.tmp, "captured-stream-launch.json")
        fake_bwrap = os.path.join(self.tmp, "fake-bwrap.py")
        with open(fake_bwrap, "w", encoding="utf-8") as f:
            f.write(
                f"#!{sys.executable}\n"
                "import json, os, shutil, sys\n"
                "argv = sys.argv[1:]\n"
                "creds_host = None\n"
                "launch_host = None\n"
                "for i in range(len(argv) - 2):\n"
                "    if argv[i] == '--ro-bind' and argv[i + 2] == '/run/couchmix/moonlight-creds':\n"
                "        creds_host = argv[i + 1]\n"
                "    if argv[i] == '--ro-bind' and argv[i + 2] == '/run/couchmix/stream-launch.json':\n"
                "        launch_host = argv[i + 1]\n"
                "creds_files = sorted(os.listdir(creds_host)) if creds_host and os.path.isdir(creds_host) else []\n"
                f"if creds_host and os.path.isfile(os.path.join(creds_host, 'Moonlight.conf')):\n"
                f"    shutil.copy2(os.path.join(creds_host, 'Moonlight.conf'), {saved_conf!r})\n"
                f"if launch_host and os.path.isfile(launch_host):\n"
                f"    shutil.copy2(launch_host, {saved_launch!r})\n"
                f"with open({record_json!r}, 'w', encoding='utf-8') as out:\n"
                "    json.dump({'argv': argv, 'creds_host': creds_host, 'launch_host': launch_host, "
                "'creds_files': creds_files}, out)\n"
                "sys.exit(0)\n"
            )
        os.chmod(fake_bwrap, 0o755)

        sup = _make_supervisor(self.tmp, bwrap=fake_bwrap)
        try:
            self.sunshine.expected_pin = "4242"
            self.sunshine.pin_ready_event.set()
            sup.library.moonlight_client.pair_host("127.0.0.1", "4242", http_port=self.sunshine.http_port)

            # Add a second paired PC to verify single-host credential isolation!
            sup.library.moonlight_store.save_host({
                "uuid": "cccccccc-cccc-4ccc-cccc-cccccccccccc",
                "name": "Other Household PC",
                "address": "192.168.1.88",
                "port": 47984,
                "http_port": 47989,
                "mac": "22:33:44:55:66:77",
                "cert_pem": self.sunshine.rogue_pem_text,
            })

            # Pin app 881448767 while its title is "Steam Big Picture"
            pin_res = sup.handle(None, {
                "cmd": "moonlight_pin_app",
                "host_uuid": self.sunshine.uniqueid,
                "app_id": 881448767,
            })
            self.assertTrue(pin_res["ok"], pin_res)
            gid = pin_res["id"]

            # Rename the app on Sunshine to a non-ASCII UTF-8 title BEFORE launch
            # to verify live /applist resolution updates launch descriptor & Moonlight.conf!
            renamed_title = "Pokémon™ — Café Deluxe"
            self.sunshine.apps[0]["title"] = renamed_title

            # Configure 4K60 + 5.1 audio + H.264 + stats overlay to test real CLI mapping
            s_res = sup.handle(None, {
                "cmd": "moonlight_settings_set",
                "settings": {"preset": "4k60", "codec": "h264", "audio_config": "5.1", "stats_overlay": True},
            })
            self.assertTrue(s_res["ok"], s_res)

            # Drive real sup.launch(game=gid) -> prepare_moonlight_launch -> spawn_game -> real cartjail.Jail!
            orig_jail_init = cartjail.Jail.__init__

            def patched_jail_init(self_j, *a, **kw):
                kw.setdefault("shim", shim_path)
                kw.setdefault("runtimes_dir", tmp_runtimes_dir)
                kw.setdefault("video_decoders", [])
                if isinstance(kw.get("environ"), dict):
                    kw["environ"] = {k: v for k, v in kw["environ"].items() if k != "WAYLAND_DISPLAY"}
                return orig_jail_init(self_j, *a, **kw)

            with patch.object(sup, "_resolve_moonlight_ipv4", return_value="192.168.1.50"), \
                 patch.object(sup, "start_network", lambda g: g.jail.release_network()), \
                 patch.object(cartjail.Jail, "__init__", patched_jail_init):
                r = sup.launch(game=gid)
                self.assertTrue(r["ok"], r)
                self.assertTrue(r.get("preparing"))
                g = sup.game
                self.assertIsNotNone(g)
                g.prepare_thread.join(timeout=10.0)
                self.assertIsNotNone(g.waiter, "spawn_game did not start fake bwrap")
                g.waiter.join(timeout=10.0)

            self.assertTrue(os.path.isfile(record_json), "fake bwrap did not execute")
            with open(record_json, "r", encoding="utf-8") as rf:
                rec = json.load(rf)

            # 1) Single-host credential isolation: creds_dir had ONLY Moonlight.conf (NO hosts.json / settings.json!)
            self.assertEqual(rec["creds_files"], ["Moonlight.conf"])
            self.assertNotEqual(rec["creds_host"], sup.library.moonlight_store.root)

            # 2) Temp launch descriptor and temp creds_dir were cleaned up after exit!
            self.assertFalse(os.path.exists(rec["launch_host"]))
            self.assertFalse(os.path.exists(rec["creds_host"]))

            # 3) Real Jail bwrap argv checks
            argv = rec["argv"]
            joined = " ".join(argv)
            self.assertIn("--unshare-net", argv)
            self.assertIn(f"--ro-bind {rec['launch_host']} /run/couchmix/stream-launch.json", joined)
            self.assertIn(f"--ro-bind {rec['creds_host']} /run/couchmix/moonlight-creds", joined)
            self.assertIn("--setenv COUCHMIX_LIVE_STREAM 1", joined)
            self.assertNotIn("COUCHMIX_HIDE_SCALE", joined)

            # 4) Launch descriptor has live UTF-8 renamed app_name (ensure_ascii=False, valid UTF-8)
            with open(saved_launch, "r", encoding="utf-8") as lf:
                raw_launch_text = lf.read()
                launch_obj = json.loads(raw_launch_text)
            self.assertIn(renamed_title, raw_launch_text)
            self.assertEqual(launch_obj["host"], "192.168.1.50")
            self.assertEqual(launch_obj["host_uuid"], self.sunshine.uniqueid)
            self.assertEqual(launch_obj["app_id"], 881448767)
            self.assertEqual(launch_obj["app_name"], renamed_title)
            self.assertEqual(launch_obj["width"], 3840)
            self.assertEqual(launch_obj["http_port"], self.sunshine.http_port)

            # 5) Generated Moonlight.conf has ONLY target host + valid Qt6 @ByteArray cert/key/srvcert/uniqueid
            with open(saved_conf, "r", encoding="utf-8") as cf:
                conf_text = cf.read()
            self.assertNotIn("Other Household PC", conf_text)
            self.assertNotIn("cccccccc-cccc-4ccc-cccc-cccccccccccc", conf_text)
            parsed_conf = _qsettings_parse_ini(conf_text)
            _, _, expected_cid = sup.library.moonlight_store.ensure_client_identity()
            self.assertEqual(parsed_conf["General"]["uniqueid"], expected_cid)
            self.assertEqual(
                parsed_conf["General"]["certificate"],
                sup.library.moonlight_store.client_cert_pem().encode("ascii"),
            )
            self.assertEqual(
                parsed_conf["General"]["key"],
                sup.library.moonlight_store.client_key_pem().encode("ascii"),
            )
            self.assertEqual(parsed_conf["hosts"]["size"], "1")
            self.assertEqual(parsed_conf["hosts"]["1\\uuid"], self.sunshine.uniqueid)
            self.assertEqual(parsed_conf["hosts"]["1\\srvcert"], self.sunshine.pem_text.encode("ascii"))
            self.assertEqual(parsed_conf["hosts"]["1\\apps\\1\\name"], renamed_title)

            # 6) Run freshly compiled couchmix-moonlight against a strict v6.1.0 option-table validator
            staged_creds = os.path.join(self.tmp, "stage-creds")
            os.makedirs(staged_creds, mode=0o700, exist_ok=True)
            shutil.copy2(saved_conf, os.path.join(staged_creds, "Moonlight.conf"))
            test_launch = dict(launch_obj)
            test_launch["creds_dir"] = staged_creds
            test_launch_path = os.path.join(self.tmp, "wrapper-launch.json")
            with open(test_launch_path, "w", encoding="utf-8") as tf:
                json.dump(test_launch, tf, ensure_ascii=False)

            qt_out = os.path.join(self.tmp, "qt-validated.json")
            fake_qt = os.path.join(self.tmp, "fake-moonlight-qt.py")
            with open(fake_qt, "w", encoding="utf-8") as qf:
                qf.write(
                    f"#!{sys.executable}\n"
                    "import json, os, sys\n"
                    "args = sys.argv[1:]\n"
                    "# Validate against upstream moonlight-qt v6.1.0 StreamCommandLineParser option table\n"
                    "VALID_VAL_OPTS = {\n"
                    "    '--display-mode': {'fullscreen', 'windowed', 'borderless'},\n"
                    "    '--video-codec': {'auto', 'h.264', 'hevc', 'av1'},\n"
                    "    '--video-decoder': {'auto', 'software', 'hardware'},\n"
                    "    '--audio-config': {'stereo', '5.1-surround', '7.1-surround'},\n"
                    "    '--bitrate': None,\n"
                    "    '--fps': None,\n"
                    "    '--resolution': None,\n"
                    "}\n"
                    "VALID_FLAGS = {'--no-quit-after', '--quit-after', '--performance-overlay', '--no-performance-overlay'}\n"
                    "if not args or args[0] != 'stream':\n"
                    "    sys.stderr.write('expected stream subcommand\\n'); sys.exit(1)\n"
                    "if '--fullscreen' in args:\n"
                    "    sys.stderr.write('Unknown options: fullscreen\\n'); sys.exit(1)\n"
                    "pos = []\n"
                    "opts = {}\n"
                    "i = 1\n"
                    "while i < len(args):\n"
                    "    a = args[i]\n"
                    "    if a in VALID_FLAGS:\n"
                    "        opts[a] = True; i += 1\n"
                    "    elif a in VALID_VAL_OPTS:\n"
                    "        if i + 1 >= len(args):\n"
                    "            sys.stderr.write(f'missing value for {a}\\n'); sys.exit(1)\n"
                    "        val = args[i + 1]\n"
                    "        allowed = VALID_VAL_OPTS[a]\n"
                    "        if allowed is not None and val.lower() not in allowed:\n"
                    "            sys.stderr.write(f'Invalid {a} choice: {val}\\n'); sys.exit(1)\n"
                    "        opts[a] = val; i += 2\n"
                    "    elif a.startswith('-'):\n"
                    "        sys.stderr.write(f'Unknown options: {a}\\n'); sys.exit(1)\n"
                    "    else:\n"
                    "        pos.append(a); i += 1\n"
                    "xdg_cfg = os.environ.get('XDG_CONFIG_HOME', '')\n"
                    "conf_p = os.path.join(xdg_cfg, 'Moonlight Game Streaming Project', 'Moonlight.conf')\n"
                    "has_conf = os.path.isfile(conf_p)\n"
                    f"with open({qt_out!r}, 'w', encoding='utf-8') as out:\n"
                    "    json.dump({'args': args, 'opts': opts, 'pos': pos, 'xdg_config_home': xdg_cfg, 'has_conf': has_conf}, out)\n"
                )
            os.chmod(fake_qt, 0o755)

            stage_tmp = os.path.join(self.tmp, "wrapper-tmp")
            os.makedirs(stage_tmp, mode=0o700, exist_ok=True)
            env = dict(os.environ)
            env["COUCHMIX_MOONLIGHT_BIN"] = fake_qt
            env["COUCHMIX_MOONLIGHT_LAUNCH"] = test_launch_path
            env["COUCHMIX_MOONLIGHT_TMPDIR"] = stage_tmp
            payload_path = os.path.join(sup.library.cart(gid), "payload", "stream.json")
            res = subprocess.run([c_bin, payload_path], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(res.returncode, 0, res.stderr)

            with open(qt_out, "r", encoding="utf-8") as qf:
                qt_info = json.load(qf)
            self.assertNotIn("--fullscreen", qt_info["args"])
            self.assertEqual(qt_info["opts"].get("--display-mode"), "fullscreen")
            self.assertEqual(qt_info["opts"].get("--video-codec"), "H.264")
            self.assertEqual(qt_info["opts"].get("--audio-config"), "5.1-surround")
            self.assertTrue(qt_info["opts"].get("--no-quit-after"))
            self.assertTrue(qt_info["opts"].get("--performance-overlay"))
            expected_host_arg = (
                "192.168.1.50"
                if self.sunshine.http_port == moonlight.DEFAULT_HTTP_PORT
                else f"192.168.1.50:{self.sunshine.http_port}"
            )
            self.assertEqual(qt_info["pos"][0], expected_host_arg)
            self.assertEqual(qt_info["pos"][1], renamed_title)
            self.assertTrue(qt_info["has_conf"], "staged Moonlight.conf missing under XDG_CONFIG_HOME")
        finally:
            sup.events.close()


if __name__ == "__main__":
    unittest.main()
