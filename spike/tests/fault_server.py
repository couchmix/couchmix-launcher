#!/usr/bin/env python3
"""A cart server that breaks on purpose, for the download tests.

Python's http.server has no Range or ETag support, so this is its own small
server. It serves carts from memory (or a directory) with strong ETags,
Last-Modified, Range and If-Range, and applies faults:

  delay        wait `seconds` before answering
  drop         close the connection without an answer
  status       answer with `code` (404, 403, 500, 429, ...), `retry_after`
  html         a web page instead of the cart
  redirect     302 to `to`
  redirect_chain   `hops` redirects in a row, then the cart
  redirect_loop    a redirect to itself, forever
  redirect_ftp     a redirect to ftp://
  redirect_body    a redirect to `to` whose own body never ends
  stall        send `after` bytes of the body, then nothing for `seconds`
  short        send `after` bytes of a body that's longer, then close
  wrong_length Content-Length off by `delta`; the real body follows
  chunked      no Content-Length, chunked encoding

and modifiers that combine with any of them: `rate` (bytes/s), `no_range`
(ignore Range), `ignore_if_range` (honor Range even when the validator
changed, as a broken server would), `etag` (override; null for none),
`no_last_modified`, `content_type`, `extra` (that many junk bytes after
the body, which only a chunked answer can carry).

Faults come from a script, one per request, per path:

  srv.script("/game.wasc", {"kind": "short", "after": 1000}, {"kind": "status", "code": 500})
  srv.always("/loop.wasc", {"kind": "redirect_loop"})

or, out of process, POST /_script {"path": ..., "faults": [...]}, or a
query string on a single request: /game.wasc?kind=stall&after=1000.
GET /_log returns every request seen (path, Range, If-Range, fault).

It also carries a tiny DNS server for the tests, since getaddrinfo can't be
pointed anywhere else: names under .invalid get NXDOMAIN, names starting
with "stall." get no answer at all, names under .test resolve to 127.0.0.1,
and everything else gets SERVFAIL (what an offline resolver says).

  fault_server.py serve --dir CARTS [--port 8000] [--cert C --key K]
  fault_server.py dns [--port 53]                     (root, in a container)
"""

import argparse
import hashlib
import http.server
import json
import os
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.parse
from email.utils import formatdate

LAST_MODIFIED = formatdate(1700000000, usegmt=True)
HTML_PAGE = (b"<!doctype html>\n<html><head><title>Releases</title></head>"
             b"<body><h1>Download the game</h1><a href='game.wasc'>game.wasc</a></body></html>\n")


def etag_of(data):
    return '"' + hashlib.sha256(data).hexdigest()[:20] + '"'


class FaultServer:
    def __init__(self, host="127.0.0.1", port=0, certfile=None, keyfile=None):
        self.files = {}      # path -> {"data", "etag", "last_modified"}
        self.scripts = {}    # path -> [fault, ...], one consumed per request
        self.standing = {}   # path -> fault applied when the script is empty
        self.log = []
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.httpd = http.server.ThreadingHTTPServer((host, port), _Handler)
        self.httpd.daemon_threads = True
        self.httpd.fault = self
        self.scheme = "http"
        if certfile:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile, keyfile)
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
            self.scheme = "https"
        self.host = host
        self.port = self.httpd.server_address[1]
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.1},
                                       daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()

    def url(self, path, host=None):
        return f"{self.scheme}://{host or self.host}:{self.port}{path}"

    def put(self, path, data, etag=..., last_modified=LAST_MODIFIED):
        """Serve data at path. A new put is a new version: a new ETag."""
        with self.lock:
            self.files[path] = {"data": data, "etag": etag_of(data) if etag is ... else etag,
                                "last_modified": last_modified}

    def load_dir(self, d):
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    self.put("/" + name, f.read())

    def script(self, path, *faults):
        with self.lock:
            self.scripts.setdefault(path, []).extend(faults)

    def always(self, path, fault):
        """Apply fault to every request for path until cleared (None)."""
        with self.lock:
            if fault is None:
                self.standing.pop(path, None)
            else:
                self.standing[path] = fault

    def clear(self):
        with self.lock:
            self.scripts.clear()
            self.standing.clear()
            self.log.clear()

    def take(self, path, query):
        with self.lock:
            queue = self.scripts.get(path)
            if queue:
                return dict(queue.pop(0))
            if path in self.standing:
                return dict(self.standing[path])
        if query:
            f = {}
            for k, v in query.items():
                v = v[-1]
                try:
                    f[k] = json.loads(v)
                except ValueError:
                    f[k] = v
            return f
        return {}

    def requests(self, path=None):
        with self.lock:
            return [r for r in self.log if path is None or r["path"] == path]

    def sleep(self, seconds):
        """A sleep that ends when the server stops, so stalled handlers
        don't outlive a test."""
        self.stopping.wait(seconds)


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "fault-server/1"

    def log_message(self, *args):
        pass

    @property
    def fs(self):
        return self.server.fault

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        if urllib.parse.urlsplit(self.path).path == "/_script":
            msg = json.loads(body)
            self.fs.script(msg["path"], *msg.get("faults", []))
            return self.simple(200, b"ok\n")
        return self.simple(404, b"no\n")

    def do_HEAD(self):
        self.serve(head=True)

    def do_GET(self):
        self.serve(head=False)

    def simple(self, code, body, ctype="text/plain", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def serve(self, head):
        u = urllib.parse.urlsplit(self.path)
        path, query = u.path, urllib.parse.parse_qs(u.query)
        if path == "/_log":
            return self.simple(200, json.dumps(self.fs.requests()).encode(), "application/json")

        # /_hop/<k>/<path>: what redirect_chain sends the client through.
        if path.startswith("/_hop/"):
            _, _, k, rest = path.split("/", 3)
            rest = "/" + rest
            if int(k) > 0:
                return self.redirect(f"/_hop/{int(k) - 1}{rest}")
            path, fault = rest, {}
        else:
            fault = self.fs.take(path, query)

        rec = {"path": path, "t": time.monotonic(), "range": self.headers.get("Range"),
               "if_range": self.headers.get("If-Range"), "fault": fault}
        with self.fs.lock:
            self.fs.log.append(rec)
        try:
            self.apply(path, fault, head)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            self.close_connection = True

    def apply(self, path, fault, head):
        if fault.get("delay"):
            self.fs.sleep(float(fault["delay"]))
        kind = fault.get("kind", "ok")
        if kind == "drop":
            self.close_connection = True
            return
        if kind == "status":
            extra = [("Retry-After", str(fault["retry_after"]))] if "retry_after" in fault else []
            return self.simple(int(fault.get("code", 500)), b"fault\n", extra=extra)
        if kind == "html":
            return self.simple(200, HTML_PAGE, "text/html; charset=utf-8")
        if kind == "redirect":
            return self.redirect(fault["to"])
        if kind == "redirect_chain":
            hops = int(fault.get("hops", 3))
            return self.redirect(f"/_hop/{hops - 1}{path}")
        if kind == "redirect_loop":
            return self.redirect(path)
        if kind == "redirect_ftp":
            return self.redirect(f"ftp://{self.fs.host}{path}")
        if kind == "redirect_body":
            # urllib's redirect handler reads a redirect's body to the end
            # before following it: this one has no end.
            self.send_response(302)
            self.send_header("Location", fault["to"])
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            chunk = b"%x\r\n" % (64 * 1024) + b"z" * (64 * 1024) + b"\r\n"
            sent = 0
            while not self.fs.stopping.is_set() and sent < (4 << 30):
                self.wfile.write(chunk)
                sent += len(chunk)
            self.close_connection = True
            return

        with self.fs.lock:
            content = self.fs.files.get(path)
        if content is None:
            return self.simple(404, b"not found\n")
        self.send_content(content, fault, head)

    def send_content(self, content, fault, head):
        data = content["data"]
        etag = fault.get("etag", content["etag"])
        lm = None if fault.get("no_last_modified") else content["last_modified"]
        size = len(data)
        start, end, status = 0, size - 1, 200

        rng = None if fault.get("no_range") else self.headers.get("Range")
        if rng and rng.startswith("bytes=") and "," not in rng:
            if_range = self.headers.get("If-Range")
            current = if_range in (etag, lm) if if_range else True
            if current or fault.get("ignore_if_range"):
                a, _, b = rng[6:].partition("-")
                if a.isdigit():
                    if int(a) >= size:
                        return self.simple(416, b"", extra=[("Content-Range", f"bytes */{size}")])
                    start = int(a)
                    end = min(int(b), size - 1) if b.isdigit() else size - 1
                    status = 206

        body = data[start:end + 1] + b"\0" * int(fault.get("extra", 0))
        kind = fault.get("kind", "ok")
        self.send_response(status)
        self.send_header("Content-Type", fault.get("content_type", "application/octet-stream"))
        if etag:
            self.send_header("ETag", etag)
        if lm:
            self.send_header("Last-Modified", lm)
        if not fault.get("no_range"):
            self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if kind == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
        else:
            length = len(body) + int(fault.get("delta", 0)) if kind == "wrong_length" else len(body)
            self.send_header("Content-Length", str(length))
        self.end_headers()
        if head:
            return

        rate = float(fault.get("rate", 0))
        after = int(fault.get("after", len(body)))
        sent, t0 = 0, time.monotonic()
        step = 16 * 1024 if rate else 256 * 1024
        while sent < len(body):
            if kind in ("stall", "short") and sent >= after:
                break
            n = min(step, len(body) - sent)
            if kind in ("stall", "short"):
                n = min(n, after - sent)
            chunk = body[sent:sent + n]
            if kind == "chunked":
                self.wfile.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
            else:
                self.wfile.write(chunk)
            sent += n
            if rate:
                ahead = sent / rate - (time.monotonic() - t0)
                if ahead > 0:
                    self.fs.sleep(ahead)
            if self.fs.stopping.is_set():
                break
        self.wfile.flush()
        if kind == "stall":
            self.fs.sleep(float(fault.get("seconds", 3600)))
            self.close_connection = True
        elif kind == "short" or (kind == "wrong_length" and int(fault.get("delta", 0)) > 0):
            self.close_connection = True
        elif kind == "chunked":
            self.wfile.write(b"0\r\n\r\n")


# ─── DNS ──────────────────────────────────────────────────────────────────

class FakeDNS:
    """Answers A/AAAA queries on UDP by the rules in the module docstring."""

    def __init__(self, host="127.0.0.1", port=53, answer="127.0.0.1"):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, port))
        self.answer = socket.inet_aton(answer)
        self.queries = []

    def serve_forever(self):
        while True:
            try:
                msg, addr = self.sock.recvfrom(4096)
            except OSError:
                return
            reply = self.reply(msg)
            if reply:
                self.sock.sendto(reply, addr)

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def reply(self, msg):
        if len(msg) < 12:
            return None
        qid, flags, qd = struct.unpack(">HHH", msg[:6])
        pos, labels = 12, []
        while pos < len(msg) and msg[pos]:
            n = msg[pos]
            labels.append(msg[pos + 1:pos + 1 + n].decode("ascii", "replace").lower())
            pos += 1 + n
        pos += 1
        qtype = struct.unpack(">H", msg[pos:pos + 2])[0]
        question = msg[12:pos + 4]
        name = ".".join(labels)
        self.queries.append((name, qtype))
        answers = b""
        if name.startswith("stall."):
            return None
        if name.endswith(".invalid") or name == "invalid":
            rcode, count = 3, 0
        elif name.endswith(".test"):
            rcode, count = 0, 0
            if qtype == 1:
                answers = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + self.answer
                count = 1
        else:
            rcode, count = 2, 0
        rflags = 0x8000 | (flags & 0x0100) | 0x0080 | rcode
        return struct.pack(">HHHHHH", qid, rflags, 1, count, 0, 0) + question + answers


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="what", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--dir", required=True)
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--cert")
    s.add_argument("--key")
    d = sub.add_parser("dns")
    d.add_argument("--host", default="127.0.0.1")
    d.add_argument("--port", type=int, default=53)
    a = p.parse_args()
    if a.what == "dns":
        dns = FakeDNS(a.host, a.port)
        print(f"fake dns on {a.host}:{a.port}", flush=True)
        dns.serve_forever()
        return
    srv = FaultServer(a.host, a.port, a.cert, a.key)
    srv.load_dir(a.dir)
    print(f"serving {len(srv.files)} files from {a.dir} on {srv.url('/')}", flush=True)
    try:
        srv.httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
