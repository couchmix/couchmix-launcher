"""Local QR upload lifecycle, transport and file handling tests."""

import collections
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
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from test_library_kit import cart
from library import lan_drop  # noqa: E402


# ─── synthetic fixture builders ───────────────────────────────────────────


def _multipart_body(boundary, parts):
    """Build a multipart/form-data payload.

    parts: list of (field_name, filename_or_None, content_bytes, content_type)
    """
    out = bytearray()
    b_bytes = boundary.encode("ascii")
    for field, filename, data, ctype in parts:
        out += b"--" + b_bytes + b"\r\n"
        if filename is not None:
            out += (
                f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            ).encode("utf-8")
            out += f"Content-Type: {ctype}\r\n\r\n".encode("ascii")
        else:
            out += f'Content-Disposition: form-data; name="{field}"\r\n\r\n'.encode("utf-8")
        out += data + b"\r\n"
    out += b"--" + b_bytes + b"--\r\n"
    return bytes(out)


def _encode_chunked(chunks, *, trailers=None, ext=""):
    out = bytearray()
    for idx, data in enumerate(chunks):
        suffix = ext if idx == 0 and ext else ""
        out += f"{len(data):x}{suffix}\r\n".encode("ascii")
        out += data + b"\r\n"
    out += b"0\r\n"
    if trailers:
        for k, v in trailers.items():
            out += f"{k}: {v}\r\n".encode("ascii")
    out += b"\r\n"
    return bytes(out)


def _http_request(port, method, path, body=None, headers=None, timeout=5.0):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, dict(resp.getheaders()), raw
    finally:
        conn.close()


def _raw_http_exchange(port, raw_bytes, timeout=5.0):
    """Send raw wire bytes over TCP and parse `(status_code, raw_response_bytes)`."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(raw_bytes)
        chunks = []
        while True:
            try:
                part = sock.recv(8192)
            except OSError:
                break
            if not part:
                break
            chunks.append(part)
    full = b"".join(chunks)
    if not full:
        return None, b""
    first_line = full.split(b"\r\n", 1)[0].decode("latin-1", "replace")
    parts = first_line.split(" ", 2)
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    body = full.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in full else b""
    return status, body


_DiskUsage = collections.namedtuple("_DiskUsage", ("total", "used", "free"))


# ─── identify.py tests ────────────────────────────────────────────────────


# ─── lan_drop.py tests ────────────────────────────────────────────────────

class LanDropServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-landrop-test-")
        self.staging = os.path.join(self.tmp, "staging")
        self.servers = []

    def tearDown(self):
        for srv in self.servers:
            srv.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _start_server(self, **kwargs):
        defaults = dict(
            staging_dir=self.staging,
            bind_host="127.0.0.1",
            advertised_host="127.0.0.1",
            port=0,
            idle_timeout_s=60.0,
            reserve_bytes=0,
        )
        defaults.update(kwargs)
        srv = lan_drop.LanDropServer(**defaults)
        self.servers.append(srv)
        srv.start()
        return srv

    def test_detect_lan_host_returns_string(self):
        host = lan_drop.detect_lan_host()
        self.assertIsInstance(host, str)
        self.assertTrue(len(host) > 0)

    def test_reserved_ports_refused(self):
        for bad_port in lan_drop.RESERVED_PORTS:
            srv = lan_drop.LanDropServer(self.staging, bind_host="127.0.0.1", port=bad_port)
            with self.assertRaises(ValueError):
                srv.start()
            self.assertFalse(srv.active)

    def test_lifecycle_and_idle_timeout(self):
        srv = self._start_server(idle_timeout_s=0.3)
        st = srv.status()
        self.assertTrue(st["active"])
        self.assertGreater(st["port"], 0)
        self.assertNotIn(st["port"], lan_drop.RESERVED_PORTS)
        self.assertEqual(st["url"], f"http://127.0.0.1:{st['port']}/drop/{srv.token}")
        self.assertEqual(st["drops"], [])

        # Handler starts with short pre-auth timeout (5s) and promotes to 30s post-auth
        self.assertEqual(srv._make_handler().timeout, lan_drop.PRE_AUTH_TIMEOUT_S)
        self.assertEqual(lan_drop.PRE_AUTH_TIMEOUT_S, 5.0)
        self.assertEqual(lan_drop.DEFAULT_SOCKET_TIMEOUT_S, 30.0)
        self.assertEqual(lan_drop.MAX_CONCURRENT_CONNECTIONS, 8)
        self.assertEqual(lan_drop.DEFAULT_RESERVE_BYTES, 256 * 1024 * 1024)

        # Wait for idle watchdog to auto-stop
        deadline = time.monotonic() + 3.0
        while srv.active and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(srv.active)
        self.assertIsNone(srv.status()["url"])
        # Staging dir is cleaned up on idle-watchdog stop
        self.assertFalse(os.path.exists(self.staging))
        # stop() is idempotent
        self.assertFalse(srv.stop()["active"])

    def test_bad_or_missing_token_returns_403_without_leakage(self):
        srv = self._start_server()
        bad_token = "totally-wrong-token"
        for method, path in (
            ("GET", "/"),
            ("GET", f"/drop/{bad_token}"),
            ("GET", f"/drop/{bad_token}/status"),
            ("POST", f"/drop/{bad_token}/upload"),
            ("POST", f"/drop/{bad_token}/auth"),
            ("GET", "/drop/"),
        ):
            status, _hdrs, raw = _http_request(srv.port, method, path)
            self.assertEqual(status, 403, f"{method} {path}")
            text = raw.decode("utf-8")
            self.assertNotIn(srv.token, text)
            self.assertNotIn(bad_token, text)

    def test_non_ascii_token_returns_clean_403(self):
        srv = self._start_server()
        # Direct unit check on _verify_token with non-ASCII & surrogate strings
        self.assertFalse(srv._verify_token("bad-\u00e9-token"))
        self.assertFalse(srv._verify_token("\ud800surrogate"))
        self.assertFalse(srv._verify_token(None))

        # Live wire request containing raw 0xe9 byte in path (decoded as latin-1 by stdlib)
        for wire in (
            b"GET /drop/\xe9/ HTTP/1.1\r\nHost: localhost\r\n\r\n",
            b"POST /drop/\xe9/upload HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n",
            b"POST /drop/\xff\xfe/auth HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n",
        ):
            status, body = _raw_http_exchange(srv.port, wire)
            self.assertEqual(status, 403, f"expected 403 for {wire!r}, got {status} {body!r}")
            obj = json.loads(body)
            self.assertFalse(obj["ok"])
            self.assertEqual(obj["error"], "forbidden")
            self.assertNotIn(srv.token, body.decode("utf-8", "replace"))

    def test_concurrent_connection_cap_503_and_stop_closes_held_sockets(self):
        srv = self._start_server()
        held = []
        try:
            # Fill all MAX_CONCURRENT_CONNECTIONS (8) slots with unauthenticated idle sockets
            for _ in range(lan_drop.MAX_CONCURRENT_CONNECTIONS):
                s = socket.create_connection(("127.0.0.1", srv.port), timeout=2.0)
                s.sendall(b"G")  # partial request line, never completes headers
                held.append(s)

            # Wait briefly until server has accepted and registered all 8 sockets
            deadline = time.monotonic() + 2.0
            while len(srv._active_sockets) < lan_drop.MAX_CONCURRENT_CONNECTIONS and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual(len(srv._active_sockets), lan_drop.MAX_CONCURRENT_CONNECTIONS)

            # 9th concurrent connection MUST be immediately rejected with HTTP 503
            status, body = _raw_http_exchange(
                srv.port,
                f"GET /drop/{srv.token} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("ascii"),
                timeout=2.0,
            )
            self.assertEqual(status, 503, body)
            obj = json.loads(body)
            self.assertFalse(obj["ok"])
            self.assertEqual(obj["error"], "server_busy")

            # Calling stop() must immediately shut down & close all held client sockets
            srv.stop()
            self.assertEqual(len(srv._active_sockets), 0)
            for s in held:
                s.settimeout(1.0)
                try:
                    data = s.recv(1024)
                    self.assertEqual(data, b"")
                except (ConnectionResetError, BrokenPipeError, OSError):
                    pass
        finally:
            for s in held:
                try:
                    s.close()
                except OSError:
                    pass

    def test_pre_auth_slowloris_header_deadline_closes_connection(self):
        srv = self._start_server(pre_auth_timeout_s=0.35)
        with socket.create_connection(("127.0.0.1", srv.port), timeout=2.0) as sock:
            sock.settimeout(1.5)
            # Trickle 1 byte every 0.1s; total exceeds 0.35s pre-auth budget
            start = time.monotonic()
            closed = False
            for ch in b"GET /drop/nope HTTP/1.1\r\nHost: x\r\n\r\n":
                try:
                    sock.sendall(bytes([ch]))
                except OSError:
                    closed = True
                    break
                time.sleep(0.1)
                if time.monotonic() - start > 1.2:
                    break
            if not closed:
                try:
                    data = sock.recv(1024)
                    closed = (data == b"")
                except OSError:
                    closed = True
            self.assertTrue(closed, "Slowloris pre-auth socket should have been terminated")

    def test_oversized_upload_returns_413(self):
        srv = self._start_server(max_upload_bytes=1024)
        big = b"A" * 2048
        status, _hdrs, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=big,
            headers={"X-Filename": "huge.cmx", "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(raw)["error"], "payload_too_large")

        # Multipart oversized also returns 413
        boundary = "----CouchmixTest413"
        mp = _multipart_body(boundary, [("file", "huge.cmx", big, "application/octet-stream")])
        status2, _hdrs2, raw2 = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status2, 413)
        self.assertEqual(json.loads(raw2)["error"], "payload_too_large")
        # No stray files left in staging_dir
        self.assertEqual(os.listdir(self.staging), [])

    def test_path_traversal_and_bad_filenames_rejected(self):
        srv = self._start_server()
        payload = cart()
        evil_names = (
            "../escape.cmx",
            "../../etc/passwd",
            "/etc/passwd",
            "sub/dir.cmx",
            "sub\\dir.cmx",
            ".hidden.cmx",
            "..",
            "%2e%2e%2fescape.cmx",
            "null%00byte.cmx",
        )
        for bad_name in evil_names:
            with self.subTest(raw_name=bad_name):
                status, _hdrs, raw = _http_request(
                    srv.port,
                    "POST",
                    f"/drop/{srv.token}/upload",
                    body=payload,
                    headers={"X-Filename": bad_name},
                )
                self.assertEqual(status, 400, f"{bad_name} -> {status} {raw}")
                self.assertEqual(json.loads(raw)["error"], "bad_filename")

        # Multipart traversal filename rejected too
        boundary = "----CouchmixTraversal"
        mp = _multipart_body(boundary, [("file", "../evil.cmx", payload, "application/octet-stream")])
        status, _hdrs, raw = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"], "bad_filename")
        self.assertEqual(os.listdir(self.staging), [])

    def test_concurrent_same_filename_uploads_never_race_or_overwrite(self):
        n_clients = 4
        barrier = threading.Barrier(n_clients, timeout=5.0)
        seen_lock = threading.Lock()
        seen_payloads = []

        def on_drop(staged_path, ident):
            # Synchronize all 4 handlers while files are live on disk to catch any collision
            barrier.wait()
            with open(staged_path, "rb") as f:
                data = f.read()
            with seen_lock:
                seen_payloads.append((staged_path, os.path.basename(staged_path), data, ident["sha256"]))
            os.unlink(staged_path)
            return {"status": "installed", "id": ident["sha256"][:16]}

        srv = self._start_server(on_drop=on_drop)
        uploads = [cart(files=[("payload/sample", bytes([i])*4096)]) for i in range(n_clients)]
        expected_shas = {hashlib.sha256(r).hexdigest() for r in uploads}
        results = [None] * n_clients
        errors = []

        def worker(idx):
            try:
                st, _h, raw = _http_request(
                    srv.port,
                    "POST",
                    f"/drop/{srv.token}/upload",
                    body=uploads[idx],
                    headers={"X-Filename": "game.cmx", "Content-Type": "application/octet-stream"},
                    timeout=8.0,
                )
                results[idx] = (st, json.loads(raw))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_clients)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(seen_payloads), n_clients)
        # Every staged path was unique, preserved exact basename "game.cmx", and matched its upload bytes
        staged_paths = {p for p, _, _, _ in seen_payloads}
        self.assertEqual(len(staged_paths), n_clients)
        for _p, base, data, sha in seen_payloads:
            self.assertEqual(base, "game.cmx")
            self.assertEqual(hashlib.sha256(data).hexdigest(), sha)
        self.assertEqual({sha for _, _, _, sha in seen_payloads}, expected_shas)

        for idx, (st, obj) in enumerate(results):
            self.assertEqual(st, 200, obj)
            self.assertTrue(obj["ok"], obj)
            self.assertEqual(obj["drop"]["sha256"], hashlib.sha256(uploads[idx]).hexdigest())

    def test_stop_aborts_inflight_upload_and_never_leaks_staging_dir(self):
        drop_calls = []

        def on_drop(staged_path, ident):
            drop_calls.append((staged_path, ident))
            return {"status": "installed"}

        srv = self._start_server(on_drop=on_drop)
        with socket.create_connection(("127.0.0.1", srv.port), timeout=2.0) as sock:
            sock.settimeout(2.0)
            hdr = (
                f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
                f"Host: 127.0.0.1\r\n"
                f"X-Filename: slow.cmx\r\n"
                f"Content-Length: 200000\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(hdr + bytes(1024))

            # Wait until handler has entered the in-flight upload state
            deadline = time.monotonic() + 2.0
            while srv._inflight_uploads < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertGreaterEqual(srv._inflight_uploads, 1)

            # Stop the server mid-upload
            srv.stop()

            # Try writing more bytes — socket must be closed or aborted
            try:
                sock.sendall(b"\x00" * 4096)
            except OSError:
                pass
            time.sleep(0.1)

        self.assertFalse(srv.active)
        self.assertEqual(srv._inflight_uploads, 0)
        self.assertEqual(drop_calls, [], "on_drop must never run after stop() begins")
        self.assertFalse(os.path.exists(self.staging), "staging_dir must not be recreated or leaked")

    def test_slow_upload_refreshes_idle_timeout_activity(self):
        received = []

        def on_drop(staged_path, ident):
            with open(staged_path, "rb") as f:
                received.append((f.read(), ident["sha256"]))
            return {"status": "installed"}

        srv = self._start_server(idle_timeout_s=0.35, on_drop=on_drop)
        payload = b"\x42" * 6144
        with socket.create_connection(("127.0.0.1", srv.port), timeout=5.0) as sock:
            sock.settimeout(5.0)
            hdr = (
                f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
                f"Host: 127.0.0.1\r\n"
                f"X-Filename: slow_legit.cmx\r\n"
                f"Content-Length: {len(payload)}\r\n"
                f"\r\n"
            ).encode("ascii")
            sock.sendall(hdr)
            # Send 6 chunks spaced 0.12s apart (~0.72s total > 0.35s idle_timeout_s)
            for off in range(0, len(payload), 1024):
                sock.sendall(payload[off: off + 1024])
                time.sleep(0.12)
            chunks = []
            while True:
                part = sock.recv(4096)
                if not part:
                    break
                chunks.append(part)
        resp_raw = b"".join(chunks)
        first_line = resp_raw.split(b"\r\n", 1)[0].decode("latin-1")
        body = json.loads(resp_raw.split(b"\r\n\r\n", 1)[1])
        self.assertIn(" 200 ", first_line, resp_raw)
        self.assertTrue(body["ok"], body)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], payload)


    def test_chunked_transfer_encoding_raw_multipart_and_limits(self):
        received = []

        def on_drop(staged_path, ident):
            with open(staged_path, "rb") as f:
                received.append((os.path.basename(staged_path), f.read(), ident["sha256"]))
            return {"status": "installed"}

        srv = self._start_server(max_upload_bytes=128 * 1024, on_drop=on_drop)

        # 1. Raw X-Filename chunked upload across multiple chunks + extension + trailer
        payload = cart() + (b"\x5A" * 70_000)
        chunked_raw = _encode_chunked(
            [payload[:512], payload[512:30_000], payload[30_000:]],
            ext=";ext=1",
            trailers={"X-Checksum": "ok"},
        )
        wire = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: chunked_game.cmx\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"Content-Type: application/octet-stream\r\n"
            f"\r\n"
        ).encode("ascii") + chunked_raw
        st, body = _raw_http_exchange(srv.port, wire)
        self.assertEqual(st, 200, body)
        res = json.loads(body)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0][0], "chunked_game.cmx")
        self.assertEqual(received[0][1], payload)
        self.assertEqual(received[0][2], hashlib.sha256(payload).hexdigest())

        # 2. Multipart chunked upload
        second_cart = b"\x33" * 4096
        boundary = "----ChunkedMP"
        mp = _multipart_body(boundary, [("file", "chunked_mp.cmx", second_cart, "application/octet-stream")])
        chunked_mp = _encode_chunked([mp[:77], mp[77:512], mp[512:]])
        wire_mp = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
            f"\r\n"
        ).encode("ascii") + chunked_mp
        st_mp, body_mp = _raw_http_exchange(srv.port, wire_mp)
        self.assertEqual(st_mp, 200, body_mp)
        res_mp = json.loads(body_mp)
        self.assertTrue(res_mp["ok"], res_mp)
        self.assertEqual(len(received), 2)
        self.assertEqual(received[1][1], second_cart)

        # 3. Chunked exceeding max_upload_bytes -> 413
        too_big = _encode_chunked([b"X" * (70 * 1024), b"Y" * (70 * 1024)])
        wire_413 = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: huge.cmx\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
        ).encode("ascii") + too_big
        st_413, body_413 = _raw_http_exchange(srv.port, wire_413)
        self.assertEqual(st_413, 413, body_413)
        self.assertEqual(json.loads(body_413)["error"], "payload_too_large")

        # 4. Malformed hex chunk size -> 400
        wire_bad = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: broken.cmx\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
            f"ZZZZ\r\nhello\r\n0\r\n\r\n"
        ).encode("ascii")
        st_bad, body_bad = _raw_http_exchange(srv.port, wire_bad)
        self.assertEqual(st_bad, 400, body_bad)
        self.assertEqual(json.loads(body_bad)["error"], "bad_chunked")

    def test_low_disk_reserve_rejects_pre_staging_and_mid_stream_with_507(self):
        reserve = 256 * 1024 * 1024
        srv = self._start_server(reserve_bytes=reserve)

        # 1. Pre-staging Content-Length check: free - content_length < reserve -> 507
        with mock.patch.object(
            shutil, "disk_usage", return_value=_DiskUsage(total=1 << 30, used=1 << 30, free=reserve + 100)
        ):
            st, _h, raw = _http_request(
                srv.port,
                "POST",
                f"/drop/{srv.token}/upload",
                body=bytes(512),
                headers={"X-Filename": "no_space.cmx", "Content-Type": "application/octet-stream"},
            )
        self.assertEqual(st, 507, raw)
        obj = json.loads(raw)
        self.assertFalse(obj["ok"])
        self.assertEqual(obj["error"], "insufficient_storage")
        self.assertEqual(os.listdir(self.staging), [])

        # 2. Mid-stream periodic check during chunked transfer -> aborts with 507 & deletes partial temp file
        calls = {"n": 0}

        def shrinking_disk(_path):
            calls["n"] += 1
            if calls["n"] <= 2:
                return _DiskUsage(total=1 << 31, used=0, free=reserve + (64 << 20))
            return _DiskUsage(total=1 << 31, used=1 << 31, free=reserve - 1)

        # Patch check interval to 32 KiB so test runs fast without allocating 8 MiB
        payload_chunks = [b"\xAA" * (24 * 1024) for _ in range(4)]
        chunked_wire = (
            f"POST /drop/{srv.token}/upload HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"X-Filename: mid_drop.cmx\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n"
        ).encode("ascii") + _encode_chunked(payload_chunks)

        with mock.patch.object(shutil, "disk_usage", side_effect=shrinking_disk), \
             mock.patch.object(lan_drop, "FREE_SPACE_CHECK_INTERVAL_BYTES", 32 * 1024):
            st2, body2 = _raw_http_exchange(srv.port, chunked_wire)
        self.assertEqual(st2, 507, body2)
        self.assertGreaterEqual(calls["n"], 3)
        self.assertEqual(json.loads(body2)["error"], "insufficient_storage")
        self.assertEqual(os.listdir(self.staging), [])


    def test_general_mode_multipart_and_raw_upload_end_to_end(self):
        received = []

        def on_drop(staged_path, ident):
            received.append((staged_path, ident))
            return {"status": "installed", "id": "abc123"}

        srv = self._start_server(on_drop=on_drop)

        # GET drop page renders HTML5 UI
        st_html, hdrs, raw_html = _http_request(srv.port, "GET", f"/drop/{srv.token}")
        self.assertEqual(st_html, 200)
        self.assertIn("text/html", hdrs.get("Content-Type", ""))
        page = raw_html.decode("utf-8")
        self.assertIn("Couchmix LAN Drop", page)
        self.assertIn("#FF6B2C", page)

        # 1. Multipart upload (with extra non-file form field + cartridge larger than chunk)
        cart_data = cart() + (b"\xAB" * 80_000)
        boundary = "----CouchmixBoundary999"
        mp = _multipart_body(boundary, [
            ("note", None, b"ignored field", "text/plain"),
            ("file", "pocket_quest.cmx", cart_data, "application/octet-stream"),
        ])
        st_mp, _h, raw_mp = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=mp,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(st_mp, 200, raw_mp)
        res_mp = json.loads(raw_mp)
        self.assertTrue(res_mp["ok"])
        self.assertEqual(res_mp["drop"]["status"], "installed")
        self.assertNotIn("staged_path", res_mp["drop"])  # no local path leaked over HTTP
        self.assertEqual(len(received), 1)
        with open(received[0][0], "rb") as f:
            self.assertEqual(f.read(), cart_data)

        # 2. Raw body upload with X-Filename (Godot cartridge)
        pck_data = cart()
        st_raw, _h, raw_resp = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=pck_data,
            headers={"X-Filename": "crystal_cave.cmx", "Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st_raw, 200, raw_resp)
        res_raw = json.loads(raw_resp)
        self.assertTrue(res_raw["ok"])
        self.assertEqual(len(received), 2)

        # 3. Unsupported .exe drop is recorded but rejected cleanly (on_drop not called)
        st_exe, _h, raw_exe = _http_request(
            srv.port,
            "POST",
            f"/drop/{srv.token}/upload",
            body=b"MZ\x90\x00" + b"\x00" * 32,
            headers={"X-Filename": "installer.exe"},
        )
        self.assertEqual(st_exe, 200)
        res_exe = json.loads(raw_exe)
        self.assertFalse(res_exe["ok"])
        self.assertFalse(res_exe["drop"]["supported"])
        self.assertEqual(len(received), 2)

        # GET /status shows all 3 drops and never leaks staged_path or token
        st_s, _h, raw_s = _http_request(srv.port, "GET", f"/drop/{srv.token}/status")
        self.assertEqual(st_s, 200)
        status_obj = json.loads(raw_s)
        self.assertTrue(status_obj["ok"])
        self.assertEqual(len(status_obj["drops"]), 3)
        self.assertNotIn(srv.token, raw_s.decode("utf-8"))
        self.assertNotIn(self.staging, raw_s.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
