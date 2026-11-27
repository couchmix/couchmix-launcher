"""Standalone self-hosted HTTP server for the Couchmix SQLite Game Catalog."""

import collections
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONSOLE_DIR = os.path.join(REPO_ROOT, "console")
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from library import device_key, validate  # noqa: E402
from catalog.db import CatalogDB, network_of  # noqa: E402

RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))
DEFAULT_MAX_CART_BYTES = 25 * 1024 * 1024   # 25 MiB
DEFAULT_MAX_COVER_BYTES = 4 * 1024 * 1024   # 4 MiB
MAX_JSON_BODY = 64 * 1024
# A client that sends nothing for this long is dropped. The request line
# and headers must arrive whole within HEADER_DEADLINE_S (a byte now and
# then doesn't keep a connection open), and a body within BODY_DEADLINE_S
# (a slow upload of the biggest cart on a 2 Mbit/s uplink is about two
# minutes) and never slower on average than MIN_BODY_RATE after the first
# BODY_GRACE_S.
SOCKET_TIMEOUT_S = 30.0
HEADER_DEADLINE_S = 20.0
BODY_DEADLINE_S = 180.0
MIN_BODY_RATE = 16 * 1024          # bytes/s
BODY_GRACE_S = 10.0
# Open connections: in all, per client host (an IPv4 address or an IPv6
# /64, which one host can have all of), and per network (IPv4 /24). Behind
# a reverse proxy (trust_forwarded_for) every connection comes from the
# proxy, so only the total applies: the proxy limits each client.
MAX_CONNECTIONS = 64
MAX_CONNECTIONS_PER_IP = 8
MAX_CONNECTIONS_PER_NET = 16
# Upload bodies being received (spooled to disk, not RAM): in all, and per
# client network, so one client trickling bodies can't hold everyone's.
MAX_BODY_READERS = 16
MAX_BODY_READERS_PER_NET = 2
# Publishes parse and validate a received cart of up to ~29 MiB in RAM at
# once: a few. The slot is taken after the body has arrived.
MAX_CONCURRENT_UPLOADS = 2
UPLOAD_WAIT_S = 15.0
MAX_SKEW_S = 300
_GAME_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_BOUNDARY_RE = re.compile(r'(?:^|;)\s*boundary=(?:"([^"]+)"|([^\s;]+))', re.I)
_NAME_RE = re.compile(r'(?:^|;)\s*name="([^"]+)"', re.I)
_FILENAME_RE = re.compile(r'(?:^|;)\s*filename="([^"]*)"', re.I)
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _parse_multipart(body, content_type):
    m = _BOUNDARY_RE.search(content_type or "")
    if not m:
        raise ValueError("missing multipart boundary")
    boundary = (m.group(1) or m.group(2)).encode("latin-1")
    delim = b"--" + boundary
    parts = body.split(delim)
    fields = {}
    files = {}
    for part in parts[1:]:
        if part.startswith(b"--"):
            break
        if part.startswith(b"\r\n"):
            part = part[2:]
        if part.endswith(b"\r\n"):
            part = part[:-2]
        sep = part.find(b"\r\n\r\n")
        if sep < 0:
            continue
        hdr_raw = part[:sep].decode("latin-1", errors="replace")
        data = part[sep + 4:]
        disp = ""
        ctype = ""
        for line in hdr_raw.split("\r\n"):
            k, _, v = line.partition(":")
            kl = k.strip().lower()
            if kl == "content-disposition":
                disp = v.strip()
            elif kl == "content-type":
                ctype = v.strip()
        nm = _NAME_RE.search(disp)
        if not nm:
            continue
        name = nm.group(1)
        fnm = _FILENAME_RE.search(disp)
        if fnm is not None:
            files[name] = (fnm.group(1), ctype, data)
        else:
            fields[name] = data.decode("utf-8", errors="replace")
    return fields, files


def _meta_text(v, limit):
    """A meta value as text: a string, or a number written out; else ""."""
    if isinstance(v, str):
        return v.strip()[:limit]
    if isinstance(v, bool) or v is None:
        return ""
    if isinstance(v, int) or (isinstance(v, float) and math.isfinite(v)):
        return str(v)[:limit]
    return ""


def _meta_players(*vals):
    for v in vals:
        if isinstance(v, bool) or v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(f):
            return max(1, min(4, int(f)))
    return 1


def _meta_game_id(*vals):
    for v in vals:
        if isinstance(v, str) and _GAME_ID_RE.match(v.strip()):
            return v.strip()
    return None


class _ReplayCache:
    """Signatures seen inside the timestamp window: a signed request sent
    twice (replayed by whoever saw it) is refused the second time."""

    def __init__(self, ttl_s=2 * MAX_SKEW_S + 60, max_entries=200_000):
        self.ttl_s = ttl_s
        self.max_entries = max_entries
        self._seen = collections.OrderedDict()
        self._lock = threading.Lock()

    def first_time(self, key, now=None):
        ts = time.monotonic() if now is None else now
        with self._lock:
            while self._seen:
                k, exp = next(iter(self._seen.items()))
                if exp > ts and len(self._seen) < self.max_entries:
                    break
                self._seen.popitem(last=False)
            if key in self._seen:
                return False
            self._seen[key] = ts + self.ttl_s
            return True


def _host_key(ip):
    """The per-host connection key: an IPv4 address itself, an IPv6
    address's /64 (one host may hold the whole /64)."""
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return str(ip or "")[:64]
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return network_of(ip)
    return str(addr)


class _BoundedServer(ThreadingHTTPServer):
    """ThreadingHTTPServer with a cap on open connections, in all, per
    client host and per client network: past any, a new connection is
    closed at once. A watchdog shuts a connection whose armed deadline
    passed (headers, a body), however its bytes trickle in."""

    daemon_threads = True

    def __init__(self, addr, handler, *, max_connections=MAX_CONNECTIONS,
                 max_per_ip=MAX_CONNECTIONS_PER_IP, max_per_net=MAX_CONNECTIONS_PER_NET,
                 per_client_caps=True):
        self.max_connections = max_connections
        self.max_per_ip = max_per_ip
        self.max_per_net = max_per_net
        self.per_client_caps = per_client_caps
        self._active = {}
        self._active_total = 0
        self._active_lock = threading.Lock()
        self._deadlines = {}
        self._deadline_lock = threading.Lock()
        self._watch_stop = threading.Event()
        super().__init__(addr, handler)
        self._watchdog = threading.Thread(target=self._watch, name="catalog-deadlines", daemon=True)
        self._watchdog.start()

    def _keys(self, client_address):
        if not self.per_client_caps:
            return ()
        ip = client_address[0] if client_address else ""
        return ((("host", _host_key(ip)), self.max_per_ip), (("net", network_of(ip)), self.max_per_net))

    def process_request(self, request, client_address):
        keys = self._keys(client_address)
        with self._active_lock:
            admitted = self._active_total < self.max_connections and all(
                self._active.get(k, 0) < cap for k, cap in keys)
            if admitted:
                self._active_total += 1
                for k, _ in keys:
                    self._active[k] = self._active.get(k, 0) + 1
        if not admitted:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._release(keys)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.disarm(request)
            self._release(self._keys(client_address))

    def _release(self, keys):
        with self._active_lock:
            self._active_total = max(0, self._active_total - 1)
            for k, _ in keys:
                n = self._active.get(k, 0) - 1
                if n > 0:
                    self._active[k] = n
                else:
                    self._active.pop(k, None)

    # ─── deadlines ────────────────────────────────────────────────────────

    def arm(self, sock, deadline):
        """Shut sock (unblocking its reader) if still armed at deadline."""
        with self._deadline_lock:
            self._deadlines[sock] = deadline

    def disarm(self, sock):
        with self._deadline_lock:
            self._deadlines.pop(sock, None)

    def _watch(self):
        while not self._watch_stop.wait(0.2):
            now = time.monotonic()
            with self._deadline_lock:
                for sock, dl in list(self._deadlines.items()):
                    if dl <= now:
                        del self._deadlines[sock]
                        # Under the lock: its handler can't finish (disarm)
                        # and close it meanwhile.
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

    def server_close(self):
        self._watch_stop.set()
        super().server_close()


def _public_game(game, base_url):
    out = dict(game)
    gid = out["id"]
    out["cmx_url"] = f"{base_url}/v1/games/{gid}/cart.cmx"
    out["cover_url"] = f"{base_url}/v1/games/{gid}/cover.png" if out.get("has_cover") else None
    out.pop("cover_ext", None)
    out.pop("hidden", None)
    out.pop("ranked", None)
    return out


class CatalogServer:
    """Embeddable & standalone HTTP server for the Couchmix SQLite catalog."""

    def __init__(self, data_dir, *, host="127.0.0.1", port=8765, public_url=None,
                 max_cart_bytes=DEFAULT_MAX_CART_BYTES, max_cover_bytes=DEFAULT_MAX_COVER_BYTES,
                 trust_forwarded_for=False, socket_timeout_s=SOCKET_TIMEOUT_S,
                 header_deadline_s=HEADER_DEADLINE_S, body_deadline_s=BODY_DEADLINE_S,
                 min_body_rate=MIN_BODY_RATE, body_grace_s=BODY_GRACE_S,
                 max_connections=MAX_CONNECTIONS, max_connections_per_ip=MAX_CONNECTIONS_PER_IP,
                 max_connections_per_net=MAX_CONNECTIONS_PER_NET, max_body_readers=MAX_BODY_READERS,
                 max_body_readers_per_net=MAX_BODY_READERS_PER_NET,
                 max_concurrent_uploads=MAX_CONCURRENT_UPLOADS, **db_limits):
        """db_limits: CatalogDB's rate, report and ranking limits
        (max_publishes_per_hour, auto_hide_reports, min_rank_devices...).
        trust_forwarded_for: behind a reverse proxy, take the client's
        address from the last X-Forwarded-For hop (else every client is the
        proxy, one network, for the per-network limits), and skip the
        per-host and per-network connection caps, which would count the
        proxy: give the proxy its own per-client connection limits."""
        if port in RESERVED_PORTS:
            raise ValueError(f"port {port} is reserved")
        self.host = host
        self.port = int(port)
        self.public_url = (public_url or "").rstrip("/")
        self.max_cart_bytes = int(max_cart_bytes)
        self.max_cover_bytes = int(max_cover_bytes)
        self.trust_forwarded_for = bool(trust_forwarded_for)
        self.socket_timeout_s = float(socket_timeout_s)
        self.header_deadline_s = float(header_deadline_s)
        self.body_deadline_s = float(body_deadline_s)
        self.min_body_rate = float(min_body_rate)
        self.body_grace_s = float(body_grace_s)
        self.max_connections = int(max_connections)
        self.max_connections_per_ip = int(max_connections_per_ip)
        self.max_connections_per_net = int(max_connections_per_net)
        self.max_body_readers = int(max_body_readers)
        self.max_body_readers_per_net = int(max_body_readers_per_net)
        self._readers = {}
        self._readers_total = 0
        self._readers_lock = threading.Lock()
        self._uploads = threading.BoundedSemaphore(max(1, int(max_concurrent_uploads)))
        self._replays = _ReplayCache()
        self.db = CatalogDB(data_dir, **db_limits)
        # Upload bodies spool here (the data disk, not a tmpfs in RAM).
        self.spool_dir = os.path.join(self.db.data_dir, "spool")
        os.makedirs(self.spool_dir, exist_ok=True)
        self._httpd = None
        self._thread = None

    def _take_reader(self, net):
        """A slot to receive an upload body from net: None, or the error."""
        with self._readers_lock:
            if self._readers.get(net, 0) >= self.max_body_readers_per_net:
                return (429, "too_many_uploads", "This network is already sending uploads; try again shortly.")
            if self._readers_total >= self.max_body_readers:
                return (503, "busy", "The catalog is busy; try again shortly.")
            self._readers_total += 1
            self._readers[net] = self._readers.get(net, 0) + 1
            return None

    def _release_reader(self, net):
        with self._readers_lock:
            self._readers_total = max(0, self._readers_total - 1)
            n = self._readers.get(net, 0) - 1
            if n > 0:
                self._readers[net] = n
            else:
                self._readers.pop(net, None)

    def validation_caps(self):
        """The publish gate's caps: a cart is at most max_cart_bytes on the
        wire, so nothing in it needs to unpack to more than a few times that
        (the console's own caps are GiB-scale)."""
        c = self.max_cart_bytes
        return {
            "caps": {"cart_bytes": c, "entries": 20_000, "directory_bytes": 8 << 20,
                     "source_payload_bytes": 4 * c, "source_unpacked_bytes": 8 * c},
            "max_payload_bytes": 4 * c,
            "max_entry_bytes": 4 * c,
            "max_total_uncompressed": 8 * c,
        }

    def _new_httpd(self):
        return _BoundedServer((self.host, self.port), self._make_handler(),
                              max_connections=self.max_connections,
                              max_per_ip=self.max_connections_per_ip,
                              max_per_net=self.max_connections_per_net,
                              per_client_caps=not self.trust_forwarded_for)

    @property
    def base_url(self):
        if self.public_url:
            return self.public_url
        actual_port = self._httpd.server_address[1] if self._httpd else self.port
        h = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{h}:{actual_port}"

    def start(self):
        self._httpd = self._new_httpd()
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def serve_forever(self):
        self._httpd = self._new_httpd()
        self.port = self._httpd.server_address[1]
        try:
            self._httpd.serve_forever()
        finally:
            self.stop()

    def stop(self):
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
            except OSError:
                pass
            try:
                self._httpd.server_close()
            except OSError:
                pass
            self._httpd = None
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
            self._thread = None
        self.db.close()

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            # Each read from the client; BODY_DEADLINE_S bounds a body in all.
            timeout = parent.socket_timeout_s

            def log_message(self, fmt, *args):
                return

            def setup(self):
                super().setup()
                self._body_pending = False

            def handle_one_request(self):
                # The request line and headers, within header_deadline_s
                # (also how long an idle keep-alive connection is kept).
                self.server.arm(self.connection, time.monotonic() + parent.header_deadline_s)
                try:
                    super().handle_one_request()
                finally:
                    self.server.disarm(self.connection)

            def parse_request(self):
                ok = super().parse_request()
                self.server.disarm(self.connection)
                return ok

            def _client_ip(self):
                if parent.trust_forwarded_for:
                    fwd = self.headers.get("X-Forwarded-For") or ""
                    hops = [h.strip() for h in fwd.split(",") if h.strip()]
                    if hops:
                        return hops[-1]
                return self.client_address[0] if self.client_address else ""

            def _net(self):
                return network_of(self._client_ip())

            def _base(self):
                if parent.public_url:
                    return parent.public_url
                host_hdr = self.headers.get("Host")
                if host_hdr:
                    proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
                    scheme = "https" if proto == "https" else "http"
                    return f"{scheme}://{host_hdr}"
                return parent.base_url

            def _send_json(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                if self._body_pending:
                    # The request's body wasn't read: it can't be the next
                    # request on this connection.
                    self.send_header("Connection", "close")
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(raw)

            def _fail(self, status, error, detail=None):
                body = {"ok": False, "error": error}
                if detail:
                    body["detail"] = detail
                return self._send_json(status, body)

            def _read_body(self, max_bytes, spool=None):
                """The body: bytes, or with spool (an open binary file) the
                number of bytes written to it. Within body_deadline_s, and
                after body_grace_s never slower on average than
                min_body_rate: past either the watchdog shuts the socket."""
                raw_cl = self.headers.get("Content-Length")
                if raw_cl is None:
                    return None, (411, "length_required", "Content-Length required")
                try:
                    n = int(raw_cl)
                except ValueError:
                    return None, (400, "bad_content_length", "Invalid Content-Length")
                if n < 0 or n > max_bytes:
                    return None, (413, "payload_too_large", f"Body exceeds {max_bytes} bytes")
                start = time.monotonic()
                deadline = start + parent.body_deadline_s
                rate = parent.min_body_rate

                def due(got):
                    # When got bytes falls below the minimum average rate.
                    by_rate = start + max(parent.body_grace_s, got / rate) if rate > 0 else deadline
                    return min(deadline, by_rate)

                slow = (408, "request_timeout", "The body came too slowly")
                buf = bytearray()
                got = 0
                try:
                    while got < n:
                        self.server.arm(self.connection, due(got))
                        if time.monotonic() >= due(got):
                            return None, slow
                        try:
                            chunk = self.rfile.read1(min(1 << 20, n - got))
                        except (TimeoutError, OSError):
                            return None, slow
                        if not chunk:
                            if time.monotonic() >= due(got):
                                return None, slow
                            return None, (400, "short_body", "The body ended early")
                        got += len(chunk)
                        if spool is not None:
                            spool.write(chunk)
                        else:
                            buf += chunk
                finally:
                    self.server.disarm(self.connection)
                self._body_pending = False
                return (got if spool is not None else bytes(buf)), None

            def _precheck_device(self):
                """Before the body is read: signed headers that are present,
                fresh and self-consistent, from a device that isn't banned."""
                ok, dev_id, err = device_key.precheck_request_headers(self.headers, max_skew_s=MAX_SKEW_S)
                if not ok:
                    return None, (401, err, f"Device signature check failed: {err}")
                if parent.db.is_banned(dev_id):
                    return None, (403, "device_banned", "This console is blocked from publishing.")
                return dev_id, None

            def _verify_device(self, method, path, body):
                ok, dev_id, pub_pem, err = device_key.verify_request_headers(
                    self.headers, method, path, body, max_skew_s=MAX_SKEW_S
                )
                if not ok:
                    return None, (401, err, f"Device signature check failed: {err}")
                if not parent._replays.first_time(device_key.signature_of(self.headers)):
                    return None, (409, "replayed_request", "This signed request was already received.")
                state = parent.db.register_device(dev_id, pub_pem, net=self._net())
                if state == "banned":
                    return None, (403, "device_banned", "This console is blocked from publishing.")
                if state == "rate_limited":
                    return None, (429, "rate_limited", "Too many new consoles from this network; try later.")
                return dev_id, None

            def _serve_file(self, fpath, content_type, *, sha256=None, head_only=False):
                if not os.path.isfile(fpath):
                    return self._send_json(404, {"ok": False, "error": "not_found"})
                size = os.path.getsize(fpath)
                rng = self.headers.get("Range")
                start, end = 0, size - 1
                status = 200
                if rng:
                    m = _RANGE_RE.match(rng.strip())
                    if not m:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    s_raw, e_raw = m.group(1), m.group(2)
                    if s_raw == "" and e_raw != "":
                        suffix = int(e_raw)
                        start = max(0, size - suffix)
                    else:
                        start = int(s_raw) if s_raw else 0
                        end = min(size - 1, int(e_raw)) if e_raw else size - 1
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    status = 206

                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if sha256:
                    self.send_header("ETag", f'"{sha256}"')
                    self.send_header("X-Couchmix-SHA256", sha256)
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if head_only:
                    return
                with open(fpath, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        rem -= len(chunk)

            def _guarded(self, fn):
                try:
                    return fn()
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    self.close_connection = True
                except Exception as e:  # noqa: BLE001 -- answer, don't drop the connection
                    print(f"couchmix-catalog: {self.command} {self.path[:200]}: "
                          f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
                    self.close_connection = True
                    try:
                        self._fail(500, "internal_error")
                    except OSError:
                        pass

            def do_HEAD(self):
                return self._guarded(self._head)

            def do_GET(self):
                return self._guarded(self._get)

            def do_POST(self):
                self._body_pending = True
                return self._guarded(self._post)

            def _head(self):
                parsed = urllib.parse.urlsplit(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                if len(parts) == 4 and parts[0] == "v1" and parts[1] == "games":
                    gid, leaf = parts[2], parts[3]
                    found = parent.db.get_game(gid)
                    if not found:
                        return self._send_json(404, {"ok": False, "error": "not_found"})
                    game, _ = found
                    if leaf == "cart.cmx":
                        return self._serve_file(parent.db.cart_path(gid), "application/octet-stream",
                                                sha256=game["sha256"], head_only=True)
                    if leaf == "cover.png" and game["has_cover"]:
                        ext = game.get("cover_ext", ".png")
                        ctype = "image/jpeg" if ext == ".jpg" else "image/png"
                        return self._serve_file(parent.db.cover_path(gid, ext), ctype, head_only=True)
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def _get(self):
                parsed = urllib.parse.urlsplit(self.path)
                parts = [p for p in parsed.path.split("/") if p]
                qs = urllib.parse.parse_qs(parsed.query)

                if parts == ["v1", "health"]:
                    return self._send_json(200, {"ok": True, "games": parent.db.count_games()})

                if parts == ["v1", "takedowns"]:
                    return self._send_json(200, {"ok": True, "hidden_ids": parent.db.list_takedowns()})

                if parts == ["v1", "games"]:
                    sort = (qs.get("sort") or ["popular"])[0]
                    q = (qs.get("q") or [""])[0]
                    try:
                        limit = int((qs.get("limit") or ["24"])[0])
                        offset = int((qs.get("offset") or ["0"])[0])
                    except ValueError:
                        return self._send_json(400, {"ok": False, "error": "bad_paging"})
                    items, total = parent.db.list_games(sort=sort, query=q, limit=limit, offset=offset)
                    base = self._base()
                    return self._send_json(200, {
                        "ok": True,
                        "games": [_public_game(g, base) for g in items],
                        "total": total,
                    })

                if len(parts) == 3 and parts[:2] == ["v1", "games"]:
                    found = parent.db.get_game(parts[2])
                    if not found:
                        return self._send_json(404, {"ok": False, "error": "not_found"})
                    game, remixes = found
                    base = self._base()
                    return self._send_json(200, {
                        "ok": True,
                        "game": _public_game(game, base),
                        "remixes": [_public_game(r, base) for r in remixes],
                    })

                if len(parts) == 4 and parts[:2] == ["v1", "games"]:
                    gid, leaf = parts[2], parts[3]
                    found = parent.db.get_game(gid)
                    if not found:
                        return self._send_json(404, {"ok": False, "error": "not_found"})
                    game, _ = found
                    if leaf == "cart.cmx":
                        return self._serve_file(parent.db.cart_path(gid), "application/octet-stream",
                                                sha256=game["sha256"])
                    if leaf == "cover.png" and game["has_cover"]:
                        ext = game.get("cover_ext", ".png")
                        ctype = "image/jpeg" if ext == ".jpg" else "image/png"
                        return self._serve_file(parent.db.cover_path(gid, ext), ctype)
                return self._send_json(404, {"ok": False, "error": "not_found"})

            def _post(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                parts = [p for p in path.split("/") if p]

                if parts == ["v1", "games"]:
                    return self._publish(path)

                if len(parts) == 4 and parts[:2] == ["v1", "games"] and parts[3] in ("session", "report"):
                    return self._signal(path, parts[2], parts[3])

                return self._fail(404, "not_found")

            def _publish(self, path):
                _, perr = self._precheck_device()
                if perr:
                    return self._fail(*perr)
                max_body = parent.max_cart_bytes + parent.max_cover_bytes + 128 * 1024
                net = self._net()
                rerr = parent._take_reader(net)
                if rerr:
                    return self._fail(*rerr)
                # The body is received (to disk) before a validation slot is
                # taken: a slow sender holds only its own network's reader.
                with tempfile.TemporaryFile(dir=parent.spool_dir) as spool:
                    try:
                        _, err = self._read_body(max_body, spool=spool)
                    finally:
                        parent._release_reader(net)
                    if err:
                        return self._fail(*err)
                    if not parent._uploads.acquire(timeout=UPLOAD_WAIT_S):
                        return self._fail(503, "busy", "The catalog is busy; try again shortly.")
                    try:
                        spool.seek(0)
                        body = spool.read()
                        spool.close()
                        return self._publish_locked(path, body)
                    finally:
                        parent._uploads.release()

            def _publish_locked(self, path, body):
                dev_id, derr = self._verify_device("POST", path, body)
                if derr:
                    return self._fail(*derr)
                net = self._net()
                # Taken before validation: failed and duplicate uploads count.
                if not parent.db.take_rate("publish", dev_id, net):
                    return self._fail(429, "rate_limited", "Publish rate limit exceeded; try again later.")
                try:
                    fields, files = _parse_multipart(body, self.headers.get("Content-Type", ""))
                except ValueError as e:
                    return self._fail(400, "bad_multipart", str(e))
                del body
                if "cart" not in files:
                    return self._fail(400, "missing_cart", "Missing cart file")
                _, _, cart_bytes = files["cart"]
                if not cart_bytes or len(cart_bytes) > parent.max_cart_bytes:
                    return self._fail(413, "cart_too_large", f"Cart exceeds {parent.max_cart_bytes} bytes")
                cover_bytes = None
                cover_ext = ".png"
                if "cover" in files:
                    _, _, cdata = files["cover"]
                    if len(cdata) > parent.max_cover_bytes:
                        return self._fail(413, "cover_too_large", "Cover image too large")
                    if cdata.startswith(b"\x89PNG\r\n\x1a\n"):
                        cover_bytes, cover_ext = cdata, ".png"
                    elif cdata.startswith(b"\xff\xd8\xff"):
                        cover_bytes, cover_ext = cdata, ".jpg"
                    else:
                        return self._fail(400, "bad_cover", "Cover must be PNG or JPEG")

                meta = {}
                if "meta" in fields:
                    try:
                        meta = json.loads(fields["meta"])
                        if not isinstance(meta, dict):
                            raise ValueError("meta must be JSON object")
                    except (ValueError, RecursionError) as e:
                        return self._fail(400, "bad_meta", str(e))
                for k in ("title", "description", "creator_name", "players", "parent_id",
                          "prompt_summary", "godot_version"):
                    if k in fields and k not in meta:
                        meta[k] = fields[k]

                with tempfile.TemporaryDirectory(prefix="cmx-cat-stage-") as td:
                    staged = os.path.join(td, "cart.cmx")
                    with open(staged, "wb") as f:
                        f.write(cart_bytes)
                    vres = validate.validate(staged, full=True, **parent.validation_caps())
                    if not vres.get("ok"):
                        return self._fail(422, vres.get("reason") or "invalid_cart",
                                          vres.get("detail") or "Cart failed Couchmix Godot validation")
                    vmeta = vres.get("meta") or {}
                    # Extract cover from inside the .cmx if none was uploaded separately
                    # (validate only names a cover of at most validate.COVER_MAX).
                    if cover_bytes is None and vmeta.get("cover"):
                        try:
                            with zipfile.ZipFile(staged) as zf:
                                cdata = zf.read(vmeta["cover"])
                            if len(cdata) <= parent.max_cover_bytes:
                                if cdata.startswith(b"\x89PNG\r\n\x1a\n"):
                                    cover_bytes, cover_ext = cdata, ".png"
                                elif cdata.startswith(b"\xff\xd8\xff"):
                                    cover_bytes, cover_ext = cdata, ".jpg"
                        except Exception:  # noqa: BLE001
                            pass

                    sha = hashlib.sha256(cart_bytes).hexdigest()
                    title = _meta_text(meta.get("title"), 100) or _meta_text(vmeta.get("name"), 100) \
                        or "Untitled Game"
                    desc = _meta_text(meta.get("description"), 1000) or _meta_text(vmeta.get("description"), 1000)
                    creator = _meta_text(meta.get("creator_name"), 60) or _meta_text(vmeta.get("creator"), 60) \
                        or "Anonymous"
                    players = _meta_players(meta.get("players"), vmeta.get("players"))
                    prompt_summary = _meta_text(meta.get("prompt_summary"), 500) or _meta_text(vmeta.get("prompt"), 500)
                    godot_ver = _meta_text(meta.get("godot_version"), 32) or "4.7.2"
                    # A remix of a game that's been hidden or taken down isn't
                    # published under it (or, by its parent, at all).
                    claimed = [v for v in (meta.get("parent_id"), vmeta.get("parent_id")) if v]
                    for cand in claimed:
                        gid = _meta_game_id(cand)
                        if gid and parent.db.game_state(gid) == "hidden":
                            return self._fail(409, "parent_removed",
                                              "The game this remixes was removed from the catalog.")
                    parent_id = _meta_game_id(*claimed)

                    game, duplicate = parent.db.create_game(
                        staged_cart_path=staged, sha256=sha, size_bytes=len(cart_bytes),
                        title=title, description=desc, creator_name=creator, players=players,
                        parent_id=parent_id, prompt_summary=prompt_summary, godot_version=godot_ver,
                        device_id=dev_id, cover_bytes=cover_bytes, cover_ext=cover_ext, net=net,
                    )
                if game.get("hidden"):
                    return self._fail(409, "removed", "This game was removed from the catalog.")
                return self._send_json(200 if duplicate else 201, {
                    "ok": True,
                    "duplicate": duplicate,
                    "game": _public_game(game, self._base()),
                })

            def _signal(self, path, gid, action):
                _, perr = self._precheck_device()
                if perr:
                    return self._fail(*perr)
                body, err = self._read_body(MAX_JSON_BODY)
                if err:
                    return self._fail(*err)
                dev_id, derr = self._verify_device("POST", path, body)
                if derr:
                    return self._fail(*derr)
                try:
                    payload = json.loads(body.decode("utf-8")) if body else {}
                    if not isinstance(payload, dict):
                        raise ValueError("JSON object required")
                except (ValueError, RecursionError) as e:
                    return self._fail(400, "bad_json", str(e))

                net = self._net()
                if not parent.db.take_rate(action, dev_id, net):
                    return self._fail(429, "rate_limited")
                if action == "session":
                    ok = parent.db.record_session(
                        gid, dev_id,
                        duration_s=payload.get("duration_s", 0.0),
                        players_connected=payload.get("players_connected", 1),
                        net=net,
                    )
                    if not ok:
                        return self._fail(404, "not_found")
                    return self._send_json(200, {"ok": True})

                reason = _meta_text(payload.get("reason"), 100) or "inappropriate"
                detail = _meta_text(payload.get("detail"), 500)
                ok, hidden = parent.db.record_report(gid, dev_id, reason=reason, detail=detail, net=net)
                if not ok:
                    return self._fail(404, "not_found")
                return self._send_json(200, {"ok": True, "reported": True, "hidden": hidden})

        return Handler
