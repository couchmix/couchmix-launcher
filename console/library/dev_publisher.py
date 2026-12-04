"""A paired SSH peer, or a process on the console itself (the soak), may serve one project.

The session owns an abstract Unix listener until EOF or a missed heartbeat.
Fetch workers verify its uid and a live response without sharing mutable files.
"""
import hashlib
import ipaddress
import os
import re
import select
import socket
import struct
import sys
import time
import urllib.parse


NETWORKS = tuple(ipaddress.ip_network(v) for v in
                 ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))
TOKEN = re.compile(r"/cmx/([0-9a-f]{32})/(.+)")
HEARTBEAT_TIMEOUT = 25


def scope(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        match = TOKEN.fullmatch(parsed.path)
        if (parsed.scheme != "http" or not match or parsed.username is not None
                or parsed.query or parsed.fragment or parsed.port == 0):
            return None
        for raw in match[2].split("/"):
            part = urllib.parse.unquote(raw, errors="strict")
            if (part in ("", ".", "..") or "/" in part or "\\" in part or ":" in part
                    or any(ord(c) < 32 or ord(c) == 127 for c in part)):
                return None
        ip = ipaddress.IPv4Address(parsed.hostname)
        authority = str(ip) if parsed.port is None else f"{ip}:{parsed.port}"
        if parsed.netloc != authority or not (str(ip) == "127.0.0.1" or any(ip in net for net in NETWORKS)):
            return None
        return str(ip), parsed.port or 80, match[1]
    except (TypeError, ValueError):
        return None


def for_request(source, url):
    grant = scope(source)
    return grant if grant and scope(url) == grant else None


def _address(grant):
    key = "%s:%d/%s" % grant
    return "\0couchmix-publisher.%d.%s" % (os.getuid(), hashlib.sha256(key.encode()).hexdigest())


def allowed(grant, host, port, peer, peer_port):
    if (not grant or (host, port) != grant[:2] or (peer, peer_port) != grant[:2]
            or not sys.platform.startswith("linux")):
        return False
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(.5)
        try:
            conn.connect(_address(grant))
            credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _, uid, _ = struct.unpack("3i", credentials)
            return uid == os.getuid() and conn.recv(1) == b"Y"
        except OSError:
            return False


def hold(url):
    grant = scope(url)
    peer = os.environ.get("SSH_CONNECTION", "").split()
    if not grant or grant[0] == "127.0.0.1" or len(peer) != 4 or peer[0] != grant[0]:
        sys.exit("local publisher must be the private IPv4 peer of this SSH connection")
    _hold(grant, "ready")


def _hold(grant, ready_message):
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(_address(grant))
        server.listen(16)
        print(ready_message, flush=True)
        deadline = time.monotonic() + HEARTBEAT_TIMEOUT
        while time.monotonic() < deadline:
            ready, _, _ = select.select([server, sys.stdin], [], [], max(0, deadline - time.monotonic()))
            if sys.stdin in ready:
                data = os.read(sys.stdin.fileno(), 128)
                if not data or data.strip(b"."):
                    return
                deadline = time.monotonic() + HEARTBEAT_TIMEOUT
            if server in ready:
                conn, _ = server.accept()
                with conn:
                    try:
                        conn.sendall(b"Y")
                    except OSError:
                        pass


def serve_local(token, port):
    """Serve files received on stdin on 127.0.0.1: a cart server on the
    console itself, such as the soak's."""
    import functools
    import http.server
    import json
    from pathlib import Path
    import tempfile
    import threading

    if not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("invalid project token")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def list_directory(self, path):
            self.send_error(404)

        def log_message(self, *args):
            pass

    with tempfile.TemporaryDirectory(dir=Path.home() / "couchmix", prefix=".publisher-") as tmp:
        root = Path(tmp) / "cmx" / token
        root.mkdir(parents=True)
        handler = functools.partial(Handler, directory=tmp)
        with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as httpd:
            print("upload", flush=True)
            stream = sys.stdin.buffer
            while True:
                entry = json.loads(stream.readline(8192))
                if entry is None:
                    break
                name, size = entry
                dest = root / name
                if dest.resolve() != dest or root not in dest.parents or size < 0:
                    raise ValueError("invalid staged file")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as output:
                    while size:
                        chunk = stream.read(min(size, 1 << 20))
                        if not chunk:
                            raise EOFError("incomplete staged file")
                        output.write(chunk)
                        size -= len(chunk)

            threading.Thread(target=httpd.serve_forever, args=(0.1,), daemon=True).start()
            try:
                _hold(("127.0.0.1", httpd.server_port, token), str(httpd.server_port))
            finally:
                httpd.shutdown()
