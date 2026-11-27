"""A small client for the T3 Code server's WebSocket RPC (stdlib only).

It talks to one server: the studio's own jailed `t3 serve` on 127.0.0.1.
The wire format is T3's (Effect RPC over a WebSocket, JSON serialization),
as T3 Code 0.1.11 speaks it:

  - The socket is `ws://127.0.0.1:<port>/ws?orchestrationProtocol=2`, with
    `Authorization: Bearer <token>`; the token is a scoped session from
    `t3 auth session issue` (T3ServerBridge.issue_token).
  - Each text frame is one JSON message, or a JSON array of them.
  - Client -> server: {"_tag": "Request", "id": "<n>", "tag": "<method>",
    "payload": {...}, "headers": []}; {"_tag": "Ack", "requestId"} after
    each stream chunk (the server sends the next only after it);
    {"_tag": "Interrupt", "requestId", "interruptors": []} to end a stream;
    {"_tag": "Ping"} / {"_tag": "Pong"}.
  - Server -> client: {"_tag": "Chunk", "requestId", "values": [...]} for a
    stream; {"_tag": "Exit", "requestId", "exit": {"_tag": "Success",
    "value"} | {"_tag": "Failure", "cause": [{"_tag": "Fail", "error"} |
    {"_tag": "Die", "defect"} | {"_tag": "Interrupt"}]}}; "Defect",
    "ClientProtocolError", "Ping", "Pong".

Nothing here logs or repeats the token: errors carry T3's own messages.
"""

import base64
import hashlib
import json
import os
import queue
import socket
import struct
import threading
import time

WS_PATH = "/ws?orchestrationProtocol=2"
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE_BYTES = 32 << 20
MAX_HEADER_BYTES = 16 << 10
# A send that can't go out in this long (the server stopped reading) fails
# the connection instead of blocking a caller forever.
SEND_TIMEOUT_S = 30.0

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class T3RpcError(RuntimeError):
    """A failed call. `code` is T3's error tag (or ours), `detail` its message."""

    def __init__(self, detail, *, code="rpc_error", method=None, error=None):
        super().__init__(detail)
        self.detail = str(detail)
        self.code = code
        self.method = method
        self.error = error if isinstance(error, dict) else None


class T3RpcTimeout(T3RpcError):
    def __init__(self, detail, *, method=None):
        super().__init__(detail, code="timeout", method=method)


class T3RpcClosed(T3RpcError):
    def __init__(self, detail="The T3 server closed the connection.", *, method=None):
        super().__init__(detail, code="closed", method=method)


# ---------------------------------------------------------------------------
# WebSocket (RFC 6455), client side
# ---------------------------------------------------------------------------

def _recv_exact(sock, n):
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(min(n - len(out), 1 << 20))
        if not chunk:
            raise T3RpcClosed()
        out += chunk
    return bytes(out)


class WebSocket:
    """One client WebSocket: text messages, pings answered, frames masked."""

    def __init__(self, sock):
        self.sock = sock
        self._send_lock = threading.Lock()
        self.closed = False

    @classmethod
    def connect(cls, host, port, path, *, headers=None, timeout=10.0):
        if host != "127.0.0.1":
            raise ValueError("the T3 RPC client only talks to 127.0.0.1")
        try:
            sock = socket.create_connection((host, int(port)), timeout=timeout)
        except OSError as e:
            raise T3RpcClosed(f"Could not reach the studio's T3 server: {e.strerror or e}") from None
        try:
            sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            lines = [f"GET {path} HTTP/1.1", f"Host: {host}:{int(port)}", "Upgrade: websocket",
                     "Connection: Upgrade", f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13"]
            for k, v in (headers or {}).items():
                if any(c in f"{k}{v}" for c in "\r\n\0"):
                    raise ValueError("header values can't hold line breaks")
                lines.append(f"{k}: {v}")
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                if len(buf) > MAX_HEADER_BYTES:
                    raise T3RpcError("The T3 server sent an oversized handshake.", code="handshake")
                chunk = sock.recv(4096)
                if not chunk:
                    raise T3RpcClosed("The T3 server closed the connection during the handshake.")
                buf += chunk
            head, rest = buf.split(b"\r\n\r\n", 1)
            status_line, *hdr_lines = head.decode("latin-1").split("\r\n")
            parts = status_line.split(" ", 2)
            got = {}
            for line in hdr_lines:
                if ":" in line:
                    k, v = line.split(":", 1)
                    got[k.strip().lower()] = v.strip()
            if len(parts) < 2 or parts[1] != "101":
                code = parts[1] if len(parts) > 1 else "?"
                body = rest[:400].decode("utf-8", "replace")
                detail = f"The T3 server refused the connection (HTTP {code})"
                try:
                    msg = json.loads(body).get("message")
                    if msg:
                        detail += f": {msg}"
                except (ValueError, AttributeError):
                    pass
                raise T3RpcError(detail, code="auth" if code in ("401", "403") else "handshake")
            want = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            if got.get("sec-websocket-accept") != want or got.get("upgrade", "").lower() != "websocket":
                raise T3RpcError("The T3 server's WebSocket handshake didn't check out.", code="handshake")
            ws = cls(sock)
            ws._pending = rest
            return ws
        except BaseException:
            sock.close()
            raise

    _pending = b""

    def _read(self, n):
        if self._pending:
            take, self._pending = self._pending[:n], self._pending[n:]
            if len(take) == n:
                return take
            return take + _recv_exact(self.sock, n - len(take))
        return _recv_exact(self.sock, n)

    def send_frame(self, opcode, data):
        data = bytes(data)
        n = len(data)
        head = bytearray([0x80 | opcode])
        if n < 126:
            head.append(0x80 | n)
        elif n < 1 << 16:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        masked = _mask_fast(data, mask)
        with self._send_lock:
            if self.closed:
                raise T3RpcClosed()
            try:
                self.sock.sendall(bytes(head) + masked)
            except OSError as e:
                self.closed = True
                raise T3RpcClosed(f"Lost the T3 server connection: {e.strerror or e}") from None

    def send_text(self, text):
        self.send_frame(OP_TEXT, text.encode("utf-8"))

    def recv_message(self):
        """The next text or binary message (bytes); pings are answered. Raises T3RpcClosed."""
        parts = []
        size = 0
        while True:
            b0, b1 = self._read(2)
            fin, op = b0 & 0x80, b0 & 0x0F
            if b0 & 0x70:
                raise T3RpcError("The T3 server sent a WebSocket frame this client can't read.", code="protocol")
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            mask = self._read(4) if b1 & 0x80 else None
            if op >= 0x8 and (n > 125 or not fin):
                raise T3RpcError("The T3 server sent a bad control frame.", code="protocol")
            if size + n > MAX_MESSAGE_BYTES:
                raise T3RpcError("The T3 server sent an oversized message.", code="protocol")
            data = self._read(n) if n else b""
            if mask:
                data = _mask_fast(data, mask)
            if op == OP_PING:
                self.send_frame(OP_PONG, data)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                self.closed = True
                try:
                    with self._send_lock:
                        self.sock.sendall(bytes([0x80 | OP_CLOSE, 0x80]) + os.urandom(4))
                except OSError:
                    pass
                raise T3RpcClosed()
            if op == OP_CONT and not parts:
                raise T3RpcError("The T3 server sent a stray continuation frame.", code="protocol")
            if op not in (OP_CONT, OP_TEXT, OP_BINARY):
                raise T3RpcError("The T3 server sent an unknown WebSocket opcode.", code="protocol")
            if op != OP_CONT and parts:
                raise T3RpcError("The T3 server started a new message inside a fragmented one.",
                                 code="protocol")
            parts.append(data)
            size += n
            if fin:
                return b"".join(parts)

    def close(self):
        with self._send_lock:
            if not self.closed:
                self.closed = True
                mask = os.urandom(4)
                try:
                    # Close, status 1000 (normal).
                    self.sock.sendall(bytes([0x80 | OP_CLOSE, 0x82]) + mask + _mask_fast(struct.pack(">H", 1000), mask))
                except OSError:
                    pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def _set_send_timeout(sock, seconds):
    """SO_SNDTIMEO on a blocking socket: a stuck send raises (EAGAIN) after `seconds`."""
    try:
        sec = int(seconds)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO,
                        struct.pack("ll", sec, int((seconds - sec) * 1e6)))
        return True
    except (OSError, AttributeError, struct.error):
        return False


def _mask_fast(data, mask):
    """data XOR the repeating 4-byte mask, done as one big integer."""
    n = len(data)
    if not n:
        return b""
    reps = (n + 3) // 4
    key = int.from_bytes(mask * reps, "little")
    val = int.from_bytes(data + b"\0" * (reps * 4 - n), "little")
    return (val ^ key).to_bytes(reps * 4, "little")[:n]


# ---------------------------------------------------------------------------
# RPC
# ---------------------------------------------------------------------------

def _failure_detail(cause):
    """(code, detail, error) for an Exit's failure cause."""
    items = cause if isinstance(cause, list) else [cause]
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("_tag") == "Fail":
            err = it.get("error") if isinstance(it.get("error"), dict) else {}
            detail = err.get("detail") or err.get("message") or err.get("_tag") or "T3 refused the request."
            return err.get("_tag") or "Fail", str(detail), err
    for it in items:
        if isinstance(it, dict) and it.get("_tag") == "Die":
            d = it.get("defect")
            msg = d.get("message") if isinstance(d, dict) else d
            return "defect", f"T3 hit an internal error: {str(msg)[:300]}", None
    for it in items:
        if isinstance(it, dict) and it.get("_tag") == "Interrupt":
            return "interrupted", "T3 interrupted the request.", None
    return "rpc_error", "T3 refused the request.", None


class _Call:
    def __init__(self, method, stream):
        self.method = method
        self.stream = stream
        self.q = queue.Queue()


class Subscription:
    """A server stream. Iterate, or call next(timeout); close() interrupts it."""

    def __init__(self, client, rid, call):
        self._client = client
        self._rid = rid
        self._call = call
        self._buffer = []
        self.done = False

    def next(self, timeout=None):
        """The next value. Raises T3RpcTimeout, StopIteration at its end, T3RpcError when it fails."""
        if self._buffer:
            return self._buffer.pop(0)
        if self.done:
            raise StopIteration
        try:
            kind, data = self._call.q.get(timeout=timeout)
        except queue.Empty:
            raise T3RpcTimeout(f"No update from T3 ({self._call.method}) in {timeout:g}s.",
                               method=self._call.method) from None
        if kind == "chunk":
            self._buffer.extend(data[1:])
            return data[0]
        self.done = True
        self._client._forget(self._rid)
        if kind == "exit_ok":
            raise StopIteration
        raise data

    def __iter__(self):
        return self

    def __next__(self):
        return self.next()

    def close(self):
        if not self.done:
            self.done = True
            self._client._interrupt(self._rid)


class T3RpcClient:
    """One WebSocket connection to the studio's T3 server, with calls and streams.

    A background thread reads replies and acks stream chunks. Every call has
    a timeout. Close it when done (it's a context manager).
    """

    def __init__(self, port, token, *, host="127.0.0.1", timeout=15.0, path=WS_PATH):
        if host != "127.0.0.1":
            raise ValueError("the T3 RPC client only talks to 127.0.0.1")
        if not token or any(c in str(token) for c in "\r\n\0 "):
            raise ValueError("a T3 session token is required")
        self.timeout = float(timeout)
        self._ws = WebSocket.connect(host, port, path, timeout=self.timeout,
                                     headers={"Authorization": f"Bearer {token}"})
        # The reader blocks on recv; per-call deadlines live in the queues.
        # Sends get their own kernel timeout (SO_SNDTIMEO), which leaves
        # the blocking reads alone.
        self._ws.sock.settimeout(None)
        _set_send_timeout(self._ws.sock, SEND_TIMEOUT_S)
        # Called once after close() (the bridge revokes the T3 session).
        self.on_close = None
        self._closed_once = False
        self._lock = threading.Lock()
        self._calls = {}
        self._next_id = 0
        self._error = None
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name="t3-rpc-reader")
        self._reader.start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    @property
    def closed(self):
        return self._ws.closed or self._error is not None

    def _send(self, obj):
        self._ws.send_text(json.dumps(obj, separators=(",", ":")))

    def _start(self, method, payload, stream):
        call = _Call(method, stream)
        with self._lock:
            if self._error is not None:
                raise self._error
            self._next_id += 1
            rid = str(self._next_id)
            self._calls[rid] = call
        try:
            self._send({"_tag": "Request", "id": rid, "tag": method, "payload": payload or {}, "headers": []})
        except T3RpcError:
            self._forget(rid)
            raise
        return rid, call

    def _forget(self, rid):
        with self._lock:
            self._calls.pop(rid, None)

    def _interrupt(self, rid):
        self._forget(rid)
        try:
            self._send({"_tag": "Interrupt", "requestId": rid, "interruptors": []})
        except T3RpcError:
            pass

    def call(self, method, payload=None, *, timeout=None):
        """Run one request and return its value. Raises T3RpcError / T3RpcTimeout."""
        timeout = self.timeout if timeout is None else float(timeout)
        rid, call = self._start(method, payload, False)
        deadline = time.monotonic() + timeout
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    # Tell T3 to drop the abandoned request.
                    self._interrupt(rid)
                    raise T3RpcTimeout(f"T3 didn't answer {method} in {timeout:g}s.", method=method)
                try:
                    kind, data = call.q.get(timeout=left)
                except queue.Empty:
                    continue
                if kind == "chunk":
                    continue  # not a stream: ignore stray chunks
                if kind == "exit_ok":
                    return data
                raise data
        finally:
            self._forget(rid)

    def subscribe(self, method, payload=None):
        rid, call = self._start(method, payload, True)
        return Subscription(self, rid, call)

    def _deliver(self, msg):
        tag = msg.get("_tag")
        if tag == "Ping":
            self._send({"_tag": "Pong"})
            return
        if tag in ("Pong", "Eof"):
            return
        if tag in ("Defect", "ClientProtocolError"):
            d = msg.get("defect") if tag == "Defect" else msg.get("error")
            text = d.get("message") if isinstance(d, dict) else d
            self._fail_all(T3RpcError(f"T3 reported a protocol error: {str(text)[:300]}", code="protocol"))
            return
        rid = str(msg.get("requestId", ""))
        with self._lock:
            call = self._calls.get(rid)
        if call is None:
            return
        if tag == "Chunk":
            values = msg.get("values")
            if isinstance(values, list) and values:
                call.q.put(("chunk", values))
            try:
                self._send({"_tag": "Ack", "requestId": rid})
            except T3RpcError:
                pass
        elif tag == "Exit":
            ex = msg.get("exit") if isinstance(msg.get("exit"), dict) else {}
            if ex.get("_tag") == "Success":
                call.q.put(("exit_ok", ex.get("value")))
            else:
                code, detail, err = _failure_detail(ex.get("cause"))
                call.q.put(("exit_err", T3RpcError(detail, code=code, method=call.method, error=err)))

    def _fail_all(self, err):
        with self._lock:
            if self._error is None:
                self._error = err
            calls = list(self._calls.values())
            self._calls.clear()
        for c in calls:
            c.q.put(("exit_err", err))

    def _read_loop(self):
        try:
            while True:
                raw = self._ws.recv_message()
                try:
                    obj = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    raise T3RpcError("The T3 server sent a message that isn't JSON.", code="protocol") from None
                for m in obj if isinstance(obj, list) else [obj]:
                    if isinstance(m, dict):
                        self._deliver(m)
        except T3RpcError as e:
            self._fail_all(e)
        except (OSError, ValueError) as e:
            self._fail_all(T3RpcClosed(f"Lost the T3 server connection: {e}"))

    def close(self):
        self._fail_all(T3RpcClosed("The connection was closed."))
        self._ws.close()
        if self._reader is not threading.current_thread():
            self._reader.join(timeout=2.0)
        with self._lock:
            first, self._closed_once = not self._closed_once, True
            cb = self.on_close
        if first and cb is not None:
            try:
                cb()
            except Exception:  # noqa: BLE001
                pass
