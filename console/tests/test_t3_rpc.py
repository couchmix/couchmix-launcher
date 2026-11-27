"""studio.t3_rpc against a fake T3 WebSocket server: the handshake and its
bearer token, framing (masking, 16/64-bit lengths, fragments, pings),
Effect RPC calls, failures, streams with acks and interrupts, timeouts and
a server that goes away."""

import base64
import hashlib
import json
import os
import socket
import struct
import sys
import threading
import time
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import t3_rpc  # noqa: E402

TOKEN = "tok-" + "A1b2C3d4" * 6
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class FakeT3:
    """One-connection-at-a-time WebSocket server speaking T3's RPC subset."""

    def __init__(self, *, handler=None, status=101, bad_accept=False):
        self.handler = handler or (lambda conn, msg: None)
        self.status = status
        self.bad_accept = bad_accept
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.requests = []      # handshake request heads
        self.received = []      # client messages (decoded JSON)
        self.client_masked = []
        self.conns = []
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        for c in self.conns:
            c.close()
        self.thread.join(2)

    def _serve(self):
        while not self._stop:
            try:
                s, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            s.settimeout(None)
            conn = _Conn(self, s)
            self.conns.append(conn)
            threading.Thread(target=conn.run, daemon=True).start()


class _Conn:
    def __init__(self, srv, s):
        self.srv = srv
        self.s = s
        self.buf = b""
        self.lock = threading.Lock()
        self.acks = threading.Semaphore(0)
        self.closed = False

    def close(self):
        self.closed = True
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()

    def _read(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise EOFError
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_frame(self, op, data, fin=True):
        n = len(data)
        head = bytes([(0x80 if fin else 0) | op])
        if n < 126:
            head += bytes([n])
        elif n < 65536:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        with self.lock:
            self.s.sendall(head + data)

    def send(self, obj):
        self.send_frame(0x1, json.dumps(obj).encode())

    def run(self):
        try:
            while b"\r\n\r\n" not in self.buf:
                d = self.s.recv(4096)
                if not d:
                    return
                self.buf += d
            head, self.buf = self.buf.split(b"\r\n\r\n", 1)
            text = head.decode()
            self.srv.requests.append(text)
            hdrs = {}
            for line in text.split("\r\n")[1:]:
                k, v = line.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
            if self.srv.status != 101 or hdrs.get("authorization") != f"Bearer {TOKEN}":
                code = 401 if self.srv.status == 101 else self.srv.status
                body = json.dumps({"code": "invalid_credential", "message": "Server authentication credential is invalid."})
                self.s.sendall(f"HTTP/1.1 {code} No\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
                return self.close()
            accept = base64.b64encode(hashlib.sha1((hdrs["sec-websocket-key"] + GUID).encode()).digest()).decode()
            if self.srv.bad_accept:
                accept = "nope"
            self.s.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
            while not self.closed:
                b0, b1 = self._read(2)
                op = b0 & 0x0F
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                self.srv.client_masked.append(bool(b1 & 0x80))
                mask = self._read(4) if b1 & 0x80 else b"\0\0\0\0"
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(self._read(n)))
                if op == 0x8:
                    return self.close()
                if op == 0xA:
                    self.srv.received.append({"_tag": "_pong", "data": data.decode()})
                    continue
                msg = json.loads(data)
                self.srv.received.append(msg)
                if msg.get("_tag") == "Ack":
                    self.acks.release()
                    continue
                threading.Thread(target=self.srv.handler, args=(self, msg), daemon=True).start()
        except (EOFError, OSError, ValueError):
            pass


def ok(conn, msg, value):
    conn.send({"_tag": "Exit", "requestId": msg["id"], "exit": {"_tag": "Success", "value": value}})


def fail(conn, msg, tag, detail):
    conn.send({"_tag": "Exit", "requestId": msg["id"], "exit": {"_tag": "Failure", "cause": [
        {"_tag": "Fail", "error": {"_tag": tag, "detail": detail, "message": detail}}]}})


class T3RpcTests(unittest.TestCase):
    def serve(self, handler=None, **kw):
        srv = FakeT3(handler=handler, **kw)
        self.addCleanup(srv.close)
        return srv

    def client(self, srv, **kw):
        c = t3_rpc.T3RpcClient(srv.port, TOKEN, **kw)
        self.addCleanup(c.close)
        return c

    def test_handshake_sends_bearer_and_protocol_and_masks_frames(self):
        def h(conn, msg):
            if msg.get("_tag") == "Request":
                ok(conn, msg, {"echo": msg["payload"], "tag": msg["tag"]})

        srv = self.serve(h)
        c = self.client(srv)
        self.assertEqual(c.call("server.getSettings", {"a": 1}), {"echo": {"a": 1}, "tag": "server.getSettings"})
        head = srv.requests[0]
        self.assertTrue(head.startswith("GET /ws?orchestrationProtocol=2 HTTP/1.1\r\n"), head)
        self.assertIn(f"Authorization: Bearer {TOKEN}", head)
        self.assertIn("Sec-WebSocket-Version: 13", head)
        req = next(m for m in srv.received if m.get("_tag") == "Request")
        self.assertEqual((req["id"], req["headers"]), ("1", []))
        self.assertTrue(all(srv.client_masked), "every client frame is masked")

    def test_refused_token_is_an_auth_error_without_the_token(self):
        srv = self.serve()
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            t3_rpc.T3RpcClient(srv.port, "wrong-" + TOKEN)
        self.assertEqual(cm.exception.code, "auth")
        self.assertIn("HTTP 401", cm.exception.detail)
        self.assertIn("credential is invalid", cm.exception.detail)
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_bad_accept_and_non_loopback_and_bad_token(self):
        srv = self.serve(bad_accept=True)
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            t3_rpc.T3RpcClient(srv.port, TOKEN)
        self.assertEqual(cm.exception.code, "handshake")
        with self.assertRaises(ValueError):
            t3_rpc.T3RpcClient(srv.port, TOKEN, host="0.0.0.0")
        for bad in ("", "a b", "x\r\nHost: evil"):
            with self.assertRaises(ValueError):
                t3_rpc.T3RpcClient(srv.port, bad)

    def test_unreachable_server_is_closed_error(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(t3_rpc.T3RpcClosed):
            t3_rpc.T3RpcClient(port, TOKEN, timeout=2)

    def test_failure_cause_becomes_rpc_error(self):
        def h(conn, msg):
            if msg.get("tag") == "provider.auth.respond":
                fail(conn, msg, "ProviderSetupError", "Paste the code from the Antigravity page, or that page's full URL.")
            elif msg.get("tag") == "boom":
                conn.send({"_tag": "Exit", "requestId": msg["id"], "exit": {"_tag": "Failure", "cause": [
                    {"_tag": "Die", "defect": {"message": "kaput"}}]}})

        srv = self.serve(h)
        c = self.client(srv)
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            c.call("provider.auth.respond", {})
        self.assertEqual((cm.exception.code, cm.exception.method), ("ProviderSetupError", "provider.auth.respond"))
        self.assertIn("Paste the code", cm.exception.detail)
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            c.call("boom", {})
        self.assertEqual(cm.exception.code, "defect")
        self.assertIn("kaput", cm.exception.detail)

    def test_call_timeout_and_the_connection_still_works(self):
        def h(conn, msg):
            if msg.get("tag") == "slow":
                time.sleep(1.0)
                ok(conn, msg, "late")
            elif msg.get("tag") == "fast":
                ok(conn, msg, "quick")

        srv = self.serve(h)
        c = self.client(srv)
        t0 = time.monotonic()
        with self.assertRaises(t3_rpc.T3RpcTimeout):
            c.call("slow", {}, timeout=0.2)
        self.assertLess(time.monotonic() - t0, 0.9)
        self.assertEqual(c.call("fast", {}), "quick")
        time.sleep(1.0)  # the late reply for the forgotten call is dropped
        self.assertEqual(c.call("fast", {}), "quick")

    def test_stream_acks_each_chunk_and_interrupts(self):
        def h(conn, msg):
            if msg.get("tag") == "provider.install.subscribe":
                for i in range(3):
                    conn.send({"_tag": "Chunk", "requestId": msg["id"], "values": [{"n": i}]})
                    # The next chunk only after the client's Ack, as Effect RPC does.
                    self.assertTrue(conn.acks.acquire(timeout=2), "client acked chunk %d" % i)
                conn.send({"_tag": "Chunk", "requestId": msg["id"], "values": [{"n": 3}, {"n": 4}]})

        srv = self.serve(h)
        c = self.client(srv)
        sub = c.subscribe("provider.install.subscribe", {"instanceId": "antigravity"})
        got = [sub.next(timeout=2)["n"] for _ in range(5)]
        self.assertEqual(got, [0, 1, 2, 3, 4])
        with self.assertRaises(t3_rpc.T3RpcTimeout):
            sub.next(timeout=0.1)
        sub.close()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(m.get("_tag") == "Interrupt" for m in srv.received):
            time.sleep(0.02)
        intr = [m for m in srv.received if m.get("_tag") == "Interrupt"]
        self.assertEqual(intr[0]["requestId"], "1")

    def test_stream_end_and_failure(self):
        def h(conn, msg):
            if msg.get("tag") == "a":
                conn.send([{"_tag": "Chunk", "requestId": msg["id"], "values": [1]},
                           {"_tag": "Exit", "requestId": msg["id"], "exit": {"_tag": "Success", "value": None}}])
            elif msg.get("tag") == "b":
                fail(conn, msg, "ProviderSetupError", "nope")

        srv = self.serve(h)
        c = self.client(srv)
        self.assertEqual(list(c.subscribe("a")), [1])
        sub = c.subscribe("b")
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            sub.next(timeout=2)
        self.assertEqual(cm.exception.detail, "nope")

    def test_pings_fragments_and_big_messages(self):
        big = "x" * 200000

        def h(conn, msg):
            if msg.get("tag") == "big":
                conn.send_frame(0x9, b"hi")  # a ping between replies
                data = json.dumps({"_tag": "Exit", "requestId": msg["id"],
                                   "exit": {"_tag": "Success", "value": big}}).encode()
                conn.send_frame(0x1, data[:10], fin=False)
                conn.send_frame(0x0, data[10:70000], fin=False)
                conn.send_frame(0x0, data[70000:], fin=True)
            elif msg.get("tag") == "rpcping":
                conn.send({"_tag": "Ping"})
                ok(conn, msg, msg["payload"]["v"])

        srv = self.serve(h)
        c = self.client(srv)
        self.assertEqual(c.call("big", {}), big)
        self.assertIn({"_tag": "_pong", "data": "hi"}, srv.received)
        self.assertEqual(c.call("rpcping", {"v": big}), big)  # 64-bit length out, too
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and {"_tag": "Pong"} not in srv.received:
            time.sleep(0.02)
        self.assertIn({"_tag": "Pong"}, srv.received)

    def test_server_going_away_fails_pending_calls(self):
        def h(conn, msg):
            if msg.get("tag") == "hang":
                time.sleep(0.2)
                conn.close()

        srv = self.serve(h)
        c = self.client(srv)
        with self.assertRaises(t3_rpc.T3RpcClosed):
            c.call("hang", {}, timeout=5)
        self.assertTrue(c.closed)
        with self.assertRaises(t3_rpc.T3RpcError):
            c.call("again", {}, timeout=1)

    def test_timed_out_call_is_interrupted_in_t3(self):
        def h(conn, msg):
            if msg.get("tag") == "slow":
                time.sleep(1.0)

        srv = self.serve(h)
        c = self.client(srv)
        with self.assertRaises(t3_rpc.T3RpcTimeout):
            c.call("slow", {}, timeout=0.2)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(m.get("_tag") == "Interrupt" for m in srv.received):
            time.sleep(0.02)
        intr = [m for m in srv.received if m.get("_tag") == "Interrupt"]
        self.assertEqual([m["requestId"] for m in intr], ["1"], "T3 is told to drop the abandoned request")

    def test_new_message_inside_a_fragmented_one_is_a_protocol_error(self):
        def h(conn, msg):
            if msg.get("tag") == "mixed":
                data = json.dumps({"_tag": "Exit", "requestId": msg["id"],
                                   "exit": {"_tag": "Success", "value": 1}}).encode()
                conn.send_frame(0x1, data[:5], fin=False)
                conn.send_frame(0x1, data[5:], fin=True)  # TEXT, not a continuation

        srv = self.serve(h)
        c = self.client(srv)
        with self.assertRaises(t3_rpc.T3RpcError) as cm:
            c.call("mixed", {}, timeout=3)
        self.assertEqual(cm.exception.code, "protocol")
        self.assertTrue(c.closed)

    def test_close_runs_on_close_once_and_sends_have_a_timeout(self):
        srv = self.serve()
        c = self.client(srv)
        raw = c._ws.sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.calcsize("ll"))
        self.assertGreater(struct.unpack("ll", raw)[0], 0, "a stuck send fails instead of blocking")
        calls = []
        c.on_close = lambda: calls.append(1)
        c.close()
        c.close()
        self.assertEqual(calls, [1])

    def test_mask_helper(self):
        for n in (0, 1, 3, 4, 5, 1000):
            data = os.urandom(n)
            mask = os.urandom(4)
            want = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            self.assertEqual(t3_rpc._mask_fast(data, mask), want)


if __name__ == "__main__":
    unittest.main()
