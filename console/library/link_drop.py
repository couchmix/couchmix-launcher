"""Session-scoped temporary Wi-Fi HTTP server for entering game links via QR code.

  - Pure Python standard library only.
  - Serves a mobile-friendly HTML page with a text input box so players can
    paste an http(s) link to a .cmx.json or .cmx file from their phone instead
    of typing it on the TV on-screen keyboard.
  - Hard concurrent connection cap (`MAX_CONCURRENT_CONNECTIONS = 8`) with
    immediate HTTP 503 overflow rejection, short pre-auth header deadline
    (`PRE_AUTH_TIMEOUT_S = 5.0`), strict body cap (`MAX_BODY_BYTES = 8 KiB`),
    and tracked client sockets closed on `stop()`.
  - Random per-session URL-safe token (`secrets.token_urlsafe(16)`), verified
    in constant time on UTF-8 bytes; wrong/missing/non-ASCII tokens receive
    opaque HTTP 403 with zero token leakage.
  - Auto-stops after `idle_timeout_s` (default 15 minutes) of inactivity.
"""

import hmac
import io
import ipaddress
import json
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_IDLE_TIMEOUT_S = 900.0  # 15 minutes
PRE_AUTH_TIMEOUT_S = 5.0
DEFAULT_SOCKET_TIMEOUT_S = 15.0
MAX_CONCURRENT_CONNECTIONS = 8
MAX_BODY_BYTES = 8 * 1024
MAX_LINKS_HISTORY = 32

_OVERFLOW_503_BODY = json.dumps(
    {"ok": False, "error": "server_busy", "detail": "Too many concurrent connections"}
).encode("utf-8")
_OVERFLOW_503_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: application/json; charset=utf-8\r\n"
    + f"Content-Length: {len(_OVERFLOW_503_BODY)}\r\n".encode("ascii")
    + b"Cache-Control: no-store\r\n"
    b"X-Content-Type-Options: nosniff\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    + _OVERFLOW_503_BODY
)

_STOPPING_503_BODY = json.dumps(
    {"ok": False, "error": "server_stopping", "detail": "Link session is stopping"}
).encode("utf-8")
_STOPPING_503_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: application/json; charset=utf-8\r\n"
    + f"Content-Length: {len(_STOPPING_503_BODY)}\r\n".encode("ascii")
    + b"Cache-Control: no-store\r\n"
    b"X-Content-Type-Options: nosniff\r\n"
    b"Connection: close\r\n"
    b"\r\n"
    + _STOPPING_503_BODY
)


def detect_lan_host():
    """Find the console's non-loopback LAN IPv4 address.

    Uses a zero-packet UDP connect to query the kernel routing table, falling
    back to hostname IPv4 lookup, then `couchmix.local`, then `127.0.0.1`.
    """
    for probe in (("192.0.2.1", 80), ("10.255.255.255", 1), ("8.8.8.8", 80)):
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(0.2)
            sock.connect(probe)
            cand = sock.getsockname()[0]
            ip = ipaddress.IPv4Address(cand)
            if not ip.is_loopback and not ip.is_unspecified:
                return str(ip)
        except (OSError, ValueError):
            pass
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            cand = info[4][0]
            try:
                ip = ipaddress.IPv4Address(cand)
                if not ip.is_loopback and not ip.is_unspecified:
                    return str(ip)
            except ValueError:
                continue
        if hostname:
            return "couchmix.local"
    except OSError:
        pass
    return "127.0.0.1"


class _DeadlineRawIO(io.RawIOBase):
    """RawIOBase wrapper that enforces a total wall-clock pre-auth header deadline."""

    def __init__(self, raw_io, sock, deadline, auth_state):
        self._raw = raw_io
        self._sock = sock
        self._deadline = deadline
        self._auth_state = auth_state

    def readable(self):
        return True

    def readinto(self, b):
        if not self._auth_state["authenticated"]:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Pre-auth header timeout exceeded")
            try:
                self._sock.settimeout(remaining)
            except OSError:
                pass
        return self._raw.readinto(b)

    def close(self):
        if not self.closed:
            try:
                self._raw.close()
            finally:
                super().close()


# ─── mobile-first HTML5 page (Graphite + Signal Orange) ───────────────────

_PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Add a game or catalog · Couchmix</title>
<style>
  :root {
    --ground: #121316;
    --raised: #1B1D22;
    --raised2: #252830;
    --border: #313540;
    --text: #F5F6F8;
    --muted: #9FA4B0;
    --accent: #FF6B2C;
    --accent-hover: #FF7F47;
    --on-accent: #121316;
    --ok: #3AD28B;
    --bad: #FF6E6E;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    min-height: 100vh;
    background: var(--ground);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    padding: 20px 16px 40px;
  }
  .wrap { max-width: 560px; margin: 0 auto; }
  header {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 18px;
  }
  .mark {
    width: 12px; height: 28px; border-radius: 6px;
    background: var(--accent);
  }
  h1 { font-size: 1.35rem; margin: 0; letter-spacing: -0.01em; }
  .card {
    background: var(--raised);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 18px;
    margin-bottom: 14px;
  }
  .card-label {
    font-size: 0.78rem; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.08em; color: var(--muted); margin-bottom: 10px;
  }
  .sub { font-size: 0.9rem; color: var(--muted); margin: 0 0 14px; line-height: 1.4; }
  input[name=url] {
    width: 100%;
    padding: 14px 14px;
    font-size: 1rem;
    color: var(--text);
    background: var(--raised2);
    border: 1.5px solid var(--border);
    border-radius: 12px;
    outline: none;
    margin-bottom: 12px;
  }
  input[name=url]:focus { border-color: var(--accent); }
  .catalog-choice { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
  .catalog-choice input { margin: 0; accent-color: var(--accent); }
  .btn {
    width: 100%;
    background: var(--accent);
    color: var(--on-accent);
    font-weight: 700;
    font-size: 1rem;
    padding: 14px 20px;
    border: 0;
    border-radius: 12px;
    cursor: pointer;
  }
  .btn:hover { background: var(--accent-hover); }
  .btn:disabled { opacity: 0.6; cursor: default; }
  .msg {
    margin-top: 12px;
    font-size: 0.9rem;
    font-weight: 600;
    min-height: 1.2em;
  }
  .msg.ok { color: var(--ok); }
  .msg.bad { color: var(--bad); }
  .links { display: grid; gap: 8px; }
  .link-row {
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
    padding: 10px 12px; border-radius: 12px; background: var(--raised2);
  }
  .link-name { font-weight: 600; font-size: 0.92rem; word-break: break-word; }
  .link-url { font-size: 0.78rem; color: var(--muted); word-break: break-all; margin-top: 2px; }
  .tag {
    font-size: 0.74rem; font-weight: 700; padding: 4px 8px; border-radius: 8px;
    white-space: nowrap;
  }
  .tag.ok { background: rgba(58,210,139,0.16); color: var(--ok); }
  .tag.bad { background: rgba(255,110,110,0.16); color: var(--bad); }
  .empty { font-size: 0.86rem; color: var(--muted); margin: 0; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="mark"></div>
    <h1>Add a game or catalog</h1>
  </header>

  <section class="card">
    <p class="sub">Paste a <strong>.cmx.json</strong> or <strong>.cmx</strong> game link, a <strong>catalog.json</strong> link, or a GitHub <strong>owner/repo</strong>.</p>
    <form id="link-form" autocomplete="off">
      <input id="url-input" name="url" type="text" inputmode="url"
             placeholder="https://example.com/game.cmx.json"
             autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
             required autofocus>
      <label class="catalog-choice"><input type="checkbox" id="follow-catalog"> Follow as a catalog</label>
      <button id="send-btn" class="btn" type="submit">Add to Couchmix</button>
      <div id="msg" class="msg" role="status" aria-live="polite"></div>
    </form>
  </section>

  <section class="card">
    <div class="card-label">Sent This Session</div>
    <div id="links" class="links"><p class="empty">No links sent yet.</p></div>
  </section>
</div>
<script>
(function() {
  var base = window.location.pathname.replace(/\\/+$/, "");
  var form = document.getElementById("link-form");
  var input = document.getElementById("url-input");
  var btn = document.getElementById("send-btn");
  var msg = document.getElementById("msg");
  var linksEl = document.getElementById("links");

  function renderLinks(items) {
    linksEl.textContent = "";
    if (!items || !items.length) {
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = "No links sent yet.";
      linksEl.appendChild(p);
      return;
    }
    items.slice().reverse().forEach(function(item) {
      var row = document.createElement("div");
      row.className = "link-row";
      var left = document.createElement("div");
      var nm = document.createElement("div");
      nm.className = "link-name";
      nm.textContent = item.title || item.url || "Link";
      var meta = document.createElement("div");
      meta.className = "link-url";
      meta.textContent = item.url || "";
      left.appendChild(nm);
      left.appendChild(meta);
      var tag = document.createElement("span");
      var ok = item.tone !== "bad";
      tag.className = "tag " + (ok ? "ok" : "bad");
      tag.textContent = item.status || (ok ? "Added" : "Error");
      row.appendChild(left);
      row.appendChild(tag);
      linksEl.appendChild(row);
    });
  }

  function refreshStatus() {
    fetch(base + "/status", { cache: "no-store" })
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(data) {
        if (data) renderLinks(data.links || []);
      })
      .catch(function() {});
  }

  form.addEventListener("submit", function(ev) {
    ev.preventDefault();
    var val = (input.value || "").trim();
    if (!val) return;
    btn.disabled = true;
    msg.className = "msg";
    msg.textContent = "Sending to Couchmix...";
    fetch(base + "/submit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: val, kind: document.getElementById("follow-catalog").checked ? "catalog" : "auto" }),
      cache: "no-store"
    })
      .then(function(r) { return r.json().catch(function() { return { ok: false, detail: "Unexpected response" }; }); })
      .then(function(res) {
        if (res.ok) {
          msg.className = "msg ok";
          msg.textContent = res.catalog
            ? (res.duplicate ? "Already following this catalog." : "Catalog sent to Couchmix.")
            : (res.duplicate ? "Already in your library!" : "Sent to Couchmix!");
          input.value = "";
          document.getElementById("follow-catalog").checked = false;
        } else {
          msg.className = "msg bad";
          msg.textContent = res.detail || res.error || "Could not add that link.";
        }
        refreshStatus();
      })
      .catch(function() {
        msg.className = "msg bad";
        msg.textContent = "Could not reach Couchmix. Check Wi-Fi.";
      })
      .finally(function() {
        btn.disabled = false;
      });
  });

  refreshStatus();
  setInterval(refreshStatus, 4000);
})();
</script>
</body>
</html>
"""


class _TrackedThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, handler_cls, owner):
        self._owner = owner
        super().__init__(server_address, handler_cls)

    def process_request(self, request, client_address):
        owner = self._owner
        with owner._lock:
            if owner._stopping or not owner._active:
                self._send_quick_and_close(request, _STOPPING_503_RESPONSE)
                return
            if len(owner._active_sockets) >= owner.max_connections:
                self._send_quick_and_close(request, _OVERFLOW_503_RESPONSE)
                return
            owner._active_sockets.add(request)
        t = threading.Thread(
            target=self.process_request_thread,
            args=(request, client_address),
            name="couchmix-linkdrop-req",
            daemon=True,
        )
        t.start()

    @staticmethod
    def _send_quick_and_close(request, payload):
        try:
            request.settimeout(1.0)
            request.sendall(payload)
        except OSError:
            pass
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            request.close()
        except OSError:
            pass

    def shutdown_request(self, request):
        self._owner._untrack_socket(request)
        super().shutdown_request(request)


class LinkDropServer:
    """Ephemeral session-scoped Wi-Fi HTTP server for pasting game URLs."""

    def __init__(
        self,
        *,
        bind_host="0.0.0.0",
        port=0,
        advertise_host=None,
        idle_timeout_s=DEFAULT_IDLE_TIMEOUT_S,
        socket_timeout_s=DEFAULT_SOCKET_TIMEOUT_S,
        max_connections=MAX_CONCURRENT_CONNECTIONS,
        on_link=None,
        on_change=None,
    ):
        self.bind_host = bind_host
        self.requested_port = int(port)
        self.advertise_host = advertise_host
        self.idle_timeout_s = float(idle_timeout_s)
        self.socket_timeout_s = float(socket_timeout_s)
        self.max_connections = int(max_connections)
        self.on_link = on_link
        self.on_change = on_change

        self._lock = threading.Lock()
        self._active = False
        self._stopping = False
        self._token = None
        self._token_bytes = None
        self._port = None
        self._url = ""
        self._links = []
        self._last_activity = 0.0
        self._active_sockets = set()
        self._httpd = None
        self._serve_thread = None
        self._watchdog_thread = None
        self._stop_event = threading.Event()

    @property
    def active(self):
        with self._lock:
            return self._active

    @property
    def token(self):
        with self._lock:
            return self._token

    @property
    def port(self):
        with self._lock:
            return self._port

    @property
    def url(self):
        with self._lock:
            return self._url

    def _untrack_socket(self, sock):
        with self._lock:
            self._active_sockets.discard(sock)

    def _touch(self):
        with self._lock:
            self._last_activity = time.monotonic()

    def _status_locked(self):
        return {
            "active": self._active,
            "url": self._url if self._active else "",
            "port": self._port if self._active else None,
            "links": [dict(item) for item in self._links],
        }

    def status(self):
        with self._lock:
            return self._status_locked()

    def _emit_change(self):
        cb = self.on_change
        if cb is not None:
            try:
                cb(self.status())
            except Exception:  # noqa: BLE001
                pass

    def _verify_token(self, candidate):
        with self._lock:
            expected = self._token_bytes
        if not expected or not isinstance(candidate, str) or not candidate:
            return False
        try:
            cand_bytes = candidate.encode("utf-8")
        except UnicodeEncodeError:
            return False
        if not candidate.isascii():
            return False
        return hmac.compare_digest(cand_bytes, expected)

    def _record_link(self, entry):
        with self._lock:
            self._links.append(entry)
            if len(self._links) > MAX_LINKS_HISTORY:
                self._links = self._links[-MAX_LINKS_HISTORY:]
            self._last_activity = time.monotonic()
        self._emit_change()

    def _make_handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = PRE_AUTH_TIMEOUT_S

            def log_message(self, format, *args):  # noqa: A002
                pass

            def setup(self):
                self._auth_state = {"authenticated": False}
                self.connection = self.request
                self.connection.settimeout(PRE_AUTH_TIMEOUT_S)
                deadline = time.monotonic() + PRE_AUTH_TIMEOUT_S
                raw_io = self.connection.makefile("rb", buffering=0)
                self.rfile = io.BufferedReader(_DeadlineRawIO(raw_io, self.connection, deadline, self._auth_state))
                self.wfile = self.connection.makefile("wb", buffering=0)

            def _send_bytes(self, status, content_type, body):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def _send_json(self, status, obj):
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, "application/json; charset=utf-8", raw)

            def _send_forbidden(self):
                self._send_json(403, {"ok": False, "error": "forbidden", "detail": "Invalid or expired session"})

            def _route(self):
                parsed = urllib.parse.urlsplit(self.path)
                segs = [s for s in parsed.path.split("/") if s]
                if not segs or not owner._verify_token(segs[0]):
                    return None
                self._auth_state["authenticated"] = True
                try:
                    self.connection.settimeout(owner.socket_timeout_s)
                except OSError:
                    pass
                owner._touch()
                return "/" + "/".join(segs[1:])

            def do_GET(self):
                sub = self._route()
                if sub is None:
                    self._send_forbidden()
                    return
                if sub == "/":
                    self._send_bytes(200, "text/html; charset=utf-8", _PAGE_HTML.encode("utf-8"))
                    return
                if sub == "/status":
                    st = owner.status()
                    self._send_json(200, {"ok": True, "active": st["active"], "links": st["links"]})
                    return
                self._send_json(404, {"ok": False, "error": "not_found", "detail": "Not found"})

            def do_POST(self):
                sub = self._route()
                if sub is None:
                    self._send_forbidden()
                    return
                if sub != "/submit":
                    self._send_json(404, {"ok": False, "error": "not_found", "detail": "Not found"})
                    return
                cl_raw = self.headers.get("Content-Length")
                if cl_raw is None or not cl_raw.strip().isdigit():
                    self._send_json(411, {"ok": False, "error": "length_required", "detail": "Content-Length required"})
                    return
                cl = int(cl_raw.strip())
                if cl > MAX_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error": "payload_too_large", "detail": "Link is too long"})
                    return
                body = self.rfile.read(cl)
                if len(body) < cl:
                    self._send_json(400, {"ok": False, "error": "bad_request", "detail": "Incomplete request body"})
                    return

                ctype = (self.headers.get("Content-Type") or "").lower()
                raw_url = None
                kind = None
                if "application/json" in ctype:
                    try:
                        obj = json.loads(body.decode("utf-8"))
                        if isinstance(obj, dict) and isinstance(obj.get("url"), str):
                            raw_url = obj["url"]
                            kind = obj.get("kind")
                    except (UnicodeDecodeError, ValueError):
                        self._send_json(400, {"ok": False, "error": "bad_json", "detail": "Invalid JSON"})
                        return
                elif "application/x-www-form-urlencoded" in ctype:
                    try:
                        qs = urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True)
                        vals = qs.get("url")
                        if vals:
                            raw_url = vals[0]
                            kind = (qs.get("kind") or [None])[0]
                    except UnicodeDecodeError:
                        self._send_json(400, {"ok": False, "error": "bad_form", "detail": "Invalid form data"})
                        return
                else:
                    # Fallback: try JSON first
                    try:
                        obj = json.loads(body.decode("utf-8"))
                        if isinstance(obj, dict) and isinstance(obj.get("url"), str):
                            raw_url = obj["url"]
                            kind = obj.get("kind")
                    except (UnicodeDecodeError, ValueError):
                        pass

                if not isinstance(raw_url, str) or not raw_url.strip():
                    self._send_json(400, {"ok": False, "error": "empty", "detail": "Enter a game or catalog link first."})
                    return

                cleaned = raw_url.strip()
                if owner.on_link is None:
                    res = {"ok": True, "url": cleaned, "duplicate": False}
                else:
                    try:
                        if kind == "catalog":
                            res = owner.on_link(cleaned, kind="catalog")
                        else:
                            res = owner.on_link(cleaned)
                    except Exception as e:  # noqa: BLE001
                        res = {"ok": False, "error": "internal_error", "detail": str(e)}

                if res.get("ok"):
                    if res.get("catalog"):
                        status_label = "Already following" if res.get("duplicate") else "Following catalog"
                        title = res["catalog"].get("name")
                    else:
                        status_label = "Already in library" if res.get("duplicate") else "Added"
                        title = res.get("name")
                    owner._record_link({
                        "url": cleaned,
                        "title": title or cleaned,
                        "status": status_label,
                        "tone": "ok",
                        "id": res.get("id"),
                    })
                    self._send_json(200, res)
                else:
                    detail = res.get("detail") or res.get("error") or "Invalid link"
                    owner._record_link({
                        "url": cleaned,
                        "title": cleaned,
                        "status": detail,
                        "tone": "bad",
                    })
                    self._send_json(400, res)

        return Handler

    def start(self):
        with self._lock:
            if self._active:
                return self._status_locked()
            self._stopping = False
            self._stop_event.clear()
            token = secrets.token_urlsafe(16)
            httpd = _TrackedThreadingHTTPServer(
                (self.bind_host, self.requested_port),
                self._make_handler(),
                self,
            )
            port = httpd.server_address[1]
            host = self.advertise_host or (
                self.bind_host if self.bind_host not in ("0.0.0.0", "::", "") else detect_lan_host()
            )
            self._token = token
            self._token_bytes = token.encode("utf-8")
            self._port = port
            self._url = f"http://{host}:{port}/{token}"
            self._links = []
            self._last_activity = time.monotonic()
            self._httpd = httpd
            self._active = True
            self._serve_thread = threading.Thread(
                target=self._serve, name="couchmix-linkdrop", daemon=True
            )
            self._serve_thread.start()
            if self.idle_timeout_s > 0:
                self._watchdog_thread = threading.Thread(
                    target=self._watchdog, name="couchmix-linkdrop-watchdog", daemon=True
                )
                self._watchdog_thread.start()
            st = self._status_locked()
        self._emit_change()
        return st

    def _serve(self):
        httpd = self._httpd
        if httpd is not None:
            try:
                httpd.serve_forever(poll_interval=0.1)
            except OSError:
                pass

    def _watchdog(self):
        while not self._stop_event.wait(0.5):
            with self._lock:
                if not self._active:
                    return
                idle = time.monotonic() - self._last_activity
                if idle < self.idle_timeout_s:
                    continue
            self.stop()
            return

    def stop(self):
        with self._lock:
            if not self._active and self._httpd is None:
                return False
            self._stopping = True
            self._active = False
            self._stop_event.set()
            httpd = self._httpd
            self._httpd = None
            socks = list(self._active_sockets)
            self._active_sockets.clear()
            serve_thread = self._serve_thread
            self._serve_thread = None
            watchdog_thread = self._watchdog_thread
            self._watchdog_thread = None

        for sock in socks:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass

        cur = threading.current_thread()
        for t in (serve_thread, watchdog_thread):
            if t is not None and t is not cur and t.is_alive():
                t.join(timeout=2.0)

        with self._lock:
            self._token = None
            self._token_bytes = None
            self._port = None
            self._url = ""
            self._stopping = False
        self._emit_change()
        return True
