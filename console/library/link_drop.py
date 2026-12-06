"""Session-scoped temporary Wi-Fi HTTP server for adding game links and .cmx files via QR code.

  - Pure Python standard library only.
  - Serves a mobile- and desktop-friendly HTML page where players can paste an
    http(s) link to a .cmx.json / .cmx / catalog.json / GitHub owner/repo, OR
    upload one or more local .cmx cartridges directly over Wi-Fi.
  - Raw binary streaming uploads (`POST /<token>/upload`) avoid multipart parsing
    and run byte-0 prefix pre-flight (`cart_prefix.read_prefix`) on the first
    <= 64 KiB so non-.cmx files, damaged manifests, running games, rollbacks,
    and missing add-on parents fail fast before transferring gigabytes.
  - Hard concurrent connection cap (`MAX_CONCURRENT_CONNECTIONS = 8`) with
    immediate HTTP 503 overflow rejection, short pre-auth header deadline
    (`PRE_AUTH_TIMEOUT_S = 5.0`), strict JSON link body cap (`MAX_BODY_BYTES = 8 KiB`),
    configurable `.cmx` upload cap (`DEFAULT_MAX_UPLOAD_BYTES = 16 GiB`, gated by
    free storage + reserve), and tracked client sockets closed on `stop()`.
  - Random per-session URL-safe token (`secrets.token_urlsafe(16)`), verified
    in constant time on UTF-8 bytes; wrong/missing/non-ASCII tokens receive
    opaque HTTP 403 with zero token leakage.
  - Auto-stops after `idle_timeout_s` (default 15 minutes) of inactivity while
    no upload is active.
"""

import errno
import hashlib
import hmac
import io
import ipaddress
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_CONSOLE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _CONSOLE_DIR not in sys.path:
    sys.path.insert(0, _CONSOLE_DIR)

from runner import cart_prefix, manifest as mf  # noqa: E402

DEFAULT_IDLE_TIMEOUT_S = 900.0  # 15 minutes
PRE_AUTH_TIMEOUT_S = 5.0
DEFAULT_SOCKET_TIMEOUT_S = 15.0
MAX_CONCURRENT_CONNECTIONS = 8
MAX_BODY_BYTES = 8 * 1024
MAX_LINKS_HISTORY = 32

DEFAULT_MAX_UPLOAD_BYTES = 16 << 30  # 16 GiB (matches validate.CAPS["cart_bytes"])
DEFAULT_RESERVE_BYTES = 256 << 20    # 256 MiB
UPLOAD_CHUNK_BYTES = 256 * 1024      # 256 KiB
UPLOAD_SYNC_EVERY = 4 << 20          # 4 MiB
UPLOAD_PROGRESS_EVERY_S = 0.35
DRAIN_MAX_BYTES = 64 * 1024
_UPLOAD_CONTENT_TYPES = frozenset({
    "application/octet-stream",
    "application/zip",
    "application/x-couchmix",
})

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


class _UploadAborted(Exception):
    """Raised internally when the session stops while an upload is streaming."""


def _fdatasync(fd):
    if hasattr(os, "fdatasync"):
        os.fdatasync(fd)
    else:
        os.fsync(fd)


def _free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def _sanitize_filename(raw):
    """Display-only basename from X-Couchmix-Filename (never used as a path)."""
    if not isinstance(raw, str) or not raw.strip():
        return "cartridge.cmx"
    name = urllib.parse.unquote(raw.strip())
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch if ch.isprintable() else " " for ch in name)
    name = " ".join(name.split())[:100]
    return name or "cartridge.cmx"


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
  .dropzone {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    width: 100%;
    padding: 22px 16px;
    border-radius: 12px;
    background: var(--raised2);
    border: 1.5px dashed var(--border);
    cursor: pointer;
    text-align: center;
    transition: border-color 0.15s ease, background 0.15s ease;
  }
  .dropzone:hover, .dropzone.drag {
    border-color: var(--accent);
    background: rgba(255,107,44,0.08);
  }
  .dropzone input[type=file] { display: none; }
  .drop-title { font-weight: 700; font-size: 1rem; color: var(--text); }
  .drop-hint { font-size: 0.84rem; color: var(--muted); }
  .uploads { display: grid; gap: 8px; margin-top: 12px; }
  .uploads:empty { display: none; }
  .up-row {
    padding: 10px 12px; border-radius: 12px; background: var(--raised2);
  }
  .up-head {
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
    margin-bottom: 6px;
  }
  .up-name { font-weight: 600; font-size: 0.9rem; word-break: break-word; }
  .up-state { font-size: 0.8rem; color: var(--muted); white-space: nowrap; }
  .up-state.ok { color: var(--ok); font-weight: 600; }
  .up-state.bad { color: var(--bad); font-weight: 600; }
  .bar-track {
    width: 100%; height: 6px; border-radius: 999px;
    background: var(--ground); overflow: hidden;
  }
  .bar-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: var(--accent);
    transition: width 0.12s linear;
  }
  .bar-fill.ok { background: var(--ok); }
  .bar-fill.bad { background: var(--bad); }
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
    <div class="card-label">Paste a Link</div>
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

  <section id="upload-card" class="card">
    <div class="card-label">Upload a .cmx File</div>
    <p class="sub">Send a <strong>.cmx</strong> cartridge straight from your phone or computer over Wi-Fi. Re-uploading updates an existing game in place and keeps its saves.</p>
    <label id="dropzone" class="dropzone" for="file-input">
      <span class="drop-title">Choose .cmx file</span>
      <span class="drop-hint">or drag and drop here</span>
      <input id="file-input" type="file" accept=".cmx,application/octet-stream,application/zip" multiple>
    </label>
    <div id="upload-list" class="uploads"></div>
  </section>

  <section class="card">
    <div class="card-label">Sent This Session</div>
    <div id="links" class="links"><p class="empty">Nothing sent yet.</p></div>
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
  var uploadCard = document.getElementById("upload-card");
  var dropzone = document.getElementById("dropzone");
  var fileInput = document.getElementById("file-input");
  var uploadList = document.getElementById("upload-list");
  var pollTimer = null;

  function fmtBytes(n) {
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return Math.round(n / 1024) + " KB";
    return n + " B";
  }

  function renderLinks(items) {
    linksEl.textContent = "";
    if (!items || !items.length) {
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = "Nothing sent yet.";
      linksEl.appendChild(p);
      return false;
    }
    var busy = false;
    items.slice().reverse().forEach(function(item) {
      var st = item.status || "";
      if (st.indexOf("...") !== -1 || st.indexOf("Uploading") === 0) busy = true;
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
      tag.textContent = st || (ok ? "Added" : "Error");
      row.appendChild(left);
      row.appendChild(tag);
      linksEl.appendChild(row);
    });
    return busy;
  }

  function schedulePoll(fast) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshStatus, fast ? 1500 : 4000);
  }

  function refreshStatus() {
    fetch(base + "/status", { cache: "no-store" })
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(data) {
        if (!data) return schedulePoll(false);
        if (data.uploads_enabled === false && uploadCard) {
          uploadCard.style.display = "none";
        }
        var busy = renderLinks(data.links || []);
        schedulePoll(busy);
      })
      .catch(function() { schedulePoll(false); });
  }

  function uploadFile(file) {
    var row = document.createElement("div");
    row.className = "up-row";
    var head = document.createElement("div");
    head.className = "up-head";
    var nm = document.createElement("div");
    nm.className = "up-name";
    nm.textContent = file.name || "cartridge.cmx";
    var st = document.createElement("div");
    st.className = "up-state";
    st.textContent = "Starting...";
    head.appendChild(nm);
    head.appendChild(st);
    var track = document.createElement("div");
    track.className = "bar-track";
    var fill = document.createElement("div");
    fill.className = "bar-fill";
    track.appendChild(fill);
    row.appendChild(head);
    row.appendChild(track);
    uploadList.insertBefore(row, uploadList.firstChild);

    var xhr = new XMLHttpRequest();
    xhr.open("POST", base + "/upload", true);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.setRequestHeader("X-Couchmix-Filename", encodeURIComponent(file.name || "cartridge.cmx"));

    xhr.upload.onprogress = function(ev) {
      if (ev.lengthComputable && ev.total > 0) {
        var pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
        fill.style.width = pct + "%";
        st.textContent = pct < 100
          ? (pct + "% · " + fmtBytes(ev.loaded) + " / " + fmtBytes(ev.total))
          : "Verifying...";
      } else {
        st.textContent = "Uploading " + fmtBytes(ev.loaded) + "...";
      }
    };

    xhr.onload = function() {
      var res = null;
      try { res = JSON.parse(xhr.responseText); } catch (e) {}
      if (xhr.status >= 200 && xhr.status < 300 && res && res.ok) {
        fill.style.width = "100%";
        fill.className = "bar-fill ok";
        st.className = "up-state ok";
        st.textContent = res.status || "Installing...";
      } else {
        fill.style.width = "100%";
        fill.className = "bar-fill bad";
        st.className = "up-state bad";
        st.textContent = (res && (res.detail || res.error)) || ("Upload failed (" + xhr.status + ")");
      }
      refreshStatus();
    };

    xhr.onerror = function() {
      fill.className = "bar-fill bad";
      st.className = "up-state bad";
      st.textContent = "Connection lost. Check Wi-Fi.";
      refreshStatus();
    };

    xhr.send(file);
  }

  function handleFiles(files) {
    if (!files || !files.length) return;
    for (var i = 0; i < files.length; i++) {
      uploadFile(files[i]);
    }
  }

  fileInput.addEventListener("change", function() {
    handleFiles(fileInput.files);
    fileInput.value = "";
  });

  ["dragenter", "dragover"].forEach(function(evName) {
    dropzone.addEventListener(evName, function(ev) {
      ev.preventDefault();
      ev.stopPropagation();
      dropzone.classList.add("drag");
    });
  });
  ["dragleave", "drop"].forEach(function(evName) {
    dropzone.addEventListener(evName, function(ev) {
      ev.preventDefault();
      ev.stopPropagation();
      dropzone.classList.remove("drag");
    });
  });
  dropzone.addEventListener("drop", function(ev) {
    if (ev.dataTransfer && ev.dataTransfer.files) {
      handleFiles(ev.dataTransfer.files);
    }
  });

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
    """Ephemeral session-scoped Wi-Fi HTTP server for pasting game URLs and uploading .cmx files."""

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
        staging_dir=None,
        max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
        reserve_bytes=DEFAULT_RESERVE_BYTES,
        on_upload_preflight=None,
        on_upload_complete=None,
        on_upload_abort=None,
    ):
        self.bind_host = bind_host
        self.requested_port = int(port)
        self.advertise_host = advertise_host
        self.idle_timeout_s = float(idle_timeout_s)
        self.socket_timeout_s = float(socket_timeout_s)
        self.max_connections = int(max_connections)
        self.on_link = on_link
        self.on_change = on_change
        self.staging_dir = staging_dir
        self.max_upload_bytes = int(max_upload_bytes)
        self.reserve_bytes = int(reserve_bytes)
        self.on_upload_preflight = on_upload_preflight
        self.on_upload_complete = on_upload_complete
        self.on_upload_abort = on_upload_abort

        self._lock = threading.Lock()
        self._active = False
        self._stopping = False
        self._token = None
        self._token_bytes = None
        self._port = None
        self._url = ""
        self._links = []
        self._next_entry_id = 0
        self._final_entries = set()
        self._active_uploads = 0
        self._uploads_idle = threading.Event()
        self._uploads_idle.set()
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
            self._next_entry_id += 1
            entry_id = self._next_entry_id
            rec = dict(entry)
            rec["entry_id"] = entry_id
            self._links.append(rec)
            if len(self._links) > MAX_LINKS_HISTORY:
                dropped = self._links[:-MAX_LINKS_HISTORY]
                self._links = self._links[-MAX_LINKS_HISTORY:]
                for old in dropped:
                    self._final_entries.discard(old.get("entry_id"))
            self._last_activity = time.monotonic()
        self._emit_change()
        return entry_id

    def update_link(self, entry_id, *, title=None, status=None, tone=None, gid=None, final=False, emit=True):
        """Update an existing session entry by entry_id and optionally broadcast."""
        if entry_id is None:
            return False
        changed = False
        with self._lock:
            if not final and entry_id in self._final_entries:
                return False
            for item in self._links:
                if item.get("entry_id") == entry_id:
                    if title is not None and item.get("title") != title:
                        item["title"] = title
                        changed = True
                    if status is not None and item.get("status") != status:
                        item["status"] = status
                        changed = True
                    if tone is not None and item.get("tone") != tone:
                        item["tone"] = tone
                        changed = True
                    if gid is not None and item.get("id") != gid:
                        item["id"] = gid
                        changed = True
                    if final:
                        self._final_entries.add(entry_id)
                    if changed:
                        self._last_activity = time.monotonic()
                    break
        if changed and emit:
            self._emit_change()
        return changed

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
                self.close_connection = True
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _send_json(self, status, obj):
                raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self._send_bytes(status, "application/json; charset=utf-8", raw)

            def _send_forbidden(self):
                self._send_json(403, {"ok": False, "error": "forbidden", "detail": "Invalid or expired session"})

            def _drain_small(self, remaining):
                if remaining <= 0 or remaining > DRAIN_MAX_BYTES or owner._stopping:
                    return
                try:
                    self.connection.settimeout(1.0)
                    left = remaining
                    while left > 0 and not owner._stopping:
                        chunk = self.rfile.read(min(16384, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                except OSError:
                    pass

            def _send_early_error(self, status, obj, unread_bytes=0):
                self._drain_small(unread_bytes)
                self._send_json(status, obj)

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

            def _validate_upload_headers(self):
                """Return (cl, None) if upload headers pass, or (None, (status, body))."""
                if not owner.staging_dir:
                    return None, (503, {"ok": False, "error": "uploads_disabled",
                                        "detail": "File uploads aren't enabled in this session."})
                cl_raw = self.headers.get("Content-Length")
                if cl_raw is None or not cl_raw.strip().isascii() or not cl_raw.strip().isdigit():
                    return None, (411, {"ok": False, "error": "length_required",
                                        "detail": "Content-Length required"})
                cl = int(cl_raw.strip())
                if cl <= 0:
                    return None, (400, {"ok": False, "error": "empty",
                                        "detail": "The uploaded file is empty."})
                if cl > owner.max_upload_bytes:
                    return None, (413, {"ok": False, "error": "payload_too_large",
                                        "detail": "This cartridge is larger than the console's limit."})
                ct = self.headers.get_content_type()
                if not self.headers.get("Content-Type") or ct not in _UPLOAD_CONTENT_TYPES:
                    return None, (415, {"ok": False, "error": "unsupported_media_type",
                                        "detail": "Expected a binary .cmx file upload."})
                try:
                    os.makedirs(owner.staging_dir, exist_ok=True)
                    free = _free_bytes(owner.staging_dir)
                except OSError as e:
                    return None, (500, {"ok": False, "error": "storage_error",
                                        "detail": f"Could not access console storage: {e}"})
                if free < cl + owner.reserve_bytes:
                    return None, (507, {"ok": False, "error": "no_space",
                                        "detail": "Not enough free storage on the console for this cartridge."})
                return cl, None

            def handle_expect_100(self):
                sub = self._route()
                if sub is None:
                    self._send_forbidden()
                    return False
                if sub == "/upload":
                    _, err = self._validate_upload_headers()
                    if err is not None:
                        self._send_json(*err)
                        return False
                return super().handle_expect_100()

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
                    self._send_json(200, {
                        "ok": True,
                        "active": st["active"],
                        "links": st["links"],
                        "uploads_enabled": bool(owner.staging_dir),
                    })
                    return
                self._send_json(404, {"ok": False, "error": "not_found", "detail": "Not found"})

            def do_POST(self):
                sub = self._route()
                if sub is None:
                    self._send_forbidden()
                    return
                if sub == "/submit":
                    self._handle_submit()
                    return
                if sub == "/upload":
                    self._handle_upload()
                    return
                self._send_json(404, {"ok": False, "error": "not_found", "detail": "Not found"})

            def _handle_submit(self):
                cl_raw = self.headers.get("Content-Length")
                if cl_raw is None or not cl_raw.strip().isascii() or not cl_raw.strip().isdigit():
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

                if self.headers.get_content_type() != "application/json":
                    self._send_json(415, {"ok": False, "error": "unsupported_media_type", "detail": "Expected JSON"})
                    return
                try:
                    obj = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "bad_json", "detail": "Invalid JSON"})
                    return
                raw_url = obj.get("url") if isinstance(obj, dict) else None
                kind = obj.get("kind") if isinstance(obj, dict) else None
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

            def _handle_upload(self):
                cl, err = self._validate_upload_headers()
                if err is not None:
                    cl_raw = self.headers.get("Content-Length")
                    unread = int(cl_raw.strip()) if (cl_raw and cl_raw.strip().isascii() and cl_raw.strip().isdigit()) else 0
                    self._send_early_error(err[0], err[1], unread)
                    return

                filename = _sanitize_filename(self.headers.get("X-Couchmix-Filename"))
                with owner._lock:
                    if owner._stopping or not owner._active:
                        self._send_json(503, {"ok": False, "error": "server_stopping",
                                              "detail": "Link session is stopping."})
                        return
                    owner._active_uploads += 1
                    owner._uploads_idle.clear()
                    owner._last_activity = time.monotonic()

                staged_path = None
                fd = None
                reserved_gid = None
                handed_off = False
                completed = False
                entry_id = None
                received = 0

                def cleanup_staged(*, abort=True):
                    nonlocal fd, staged_path, reserved_gid
                    if fd is not None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        fd = None
                    if not handed_off and staged_path is not None:
                        try:
                            os.unlink(staged_path)
                        except OSError:
                            pass
                        staged_path = None
                    if abort and not handed_off and not completed and reserved_gid is not None:
                        gid_to_abort = reserved_gid
                        reserved_gid = None
                        if owner.on_upload_abort is not None:
                            try:
                                owner.on_upload_abort(gid_to_abort)
                            except Exception:  # noqa: BLE001
                                pass

                try:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                    if hasattr(os, "O_NOFOLLOW"):
                        flags |= os.O_NOFOLLOW
                    for _ in range(8):
                        cand = os.path.join(owner.staging_dir, f".upload-{secrets.token_hex(8)}.cmx.part")
                        try:
                            fd = os.open(cand, flags, 0o600)
                            staged_path = cand
                            break
                        except FileExistsError:
                            continue
                    if fd is None:
                        self._send_early_error(
                            500,
                            {"ok": False, "error": "staging_failed", "detail": "Could not create staging file."},
                            cl,
                        )
                        return

                    hasher = hashlib.sha256()
                    since_sync = 0

                    def write_all(data):
                        nonlocal since_sync
                        view = memoryview(data)
                        written = 0
                        while written < len(view):
                            n = os.write(fd, view[written:])
                            if n <= 0:
                                raise OSError(errno.EIO, "short write")
                            written += n
                        hasher.update(data)
                        since_sync += len(data)

                    def read_stream(n):
                        nonlocal received
                        if owner._stopping:
                            raise _UploadAborted("stopping")
                        want = min(n, cl - received)
                        if want <= 0:
                            return b""
                        chunk = self.rfile.read(want)
                        if not chunk:
                            return b""
                        received += len(chunk)
                        owner._touch()
                        write_all(chunk)
                        return chunk

                    # Phase 1: Byte-0 pre-flight (manifest.json only, <= 64 KiB).
                    try:
                        manifest_obj, _ = cart_prefix.read_prefix(read_stream, include_cover=False)
                    except mf.Refused as r:
                        cleanup_staged()
                        detail = r.detail or "This file is not a valid Couchmix .cmx cartridge."
                        owner._record_link({
                            "url": filename,
                            "title": filename,
                            "status": detail,
                            "tone": "bad",
                        })
                        self._send_early_error(
                            400,
                            {"ok": False, "error": "invalid_cart", "reason": r.reason, "detail": detail},
                            cl - received,
                        )
                        return

                    # Phase 2: Store-level pre-flight before transferring remaining gigabytes.
                    title = filename
                    if owner.on_upload_preflight is not None:
                        try:
                            pre = owner.on_upload_preflight(manifest_obj, cl)
                        except Exception as e:  # noqa: BLE001
                            pre = {"ok": False, "status": 500, "error": "internal_error", "detail": str(e)}
                        if not pre.get("ok"):
                            cleanup_staged()
                            detail = pre.get("detail") or pre.get("error") or "Upload rejected."
                            title = pre.get("name") or manifest_obj.get("name") or filename
                            owner._record_link({
                                "url": filename,
                                "title": str(title),
                                "status": detail,
                                "tone": "bad",
                            })
                            self._send_early_error(int(pre.get("status") or 400), pre, cl - received)
                            return
                        reserved_gid = pre.get("id")
                        title = pre.get("name") or title
                    elif isinstance(manifest_obj.get("name"), str) and manifest_obj["name"].strip():
                        title = manifest_obj["name"].strip()

                    pct0 = min(99, int(received * 100 // cl)) if cl > 0 else 0
                    entry_id = owner._record_link({
                        "url": filename,
                        "title": title,
                        "status": f"Uploading {pct0}%",
                        "tone": "ok",
                        "id": reserved_gid,
                    })

                    # Phase 3: Stream the remainder to staging while hashing.
                    last_progress = time.monotonic()
                    while received < cl:
                        if owner._stopping:
                            raise _UploadAborted("stopping")
                        chunk = self.rfile.read(min(UPLOAD_CHUNK_BYTES, cl - received))
                        if not chunk:
                            cleanup_staged()
                            owner.update_link(entry_id, status="Upload interrupted", tone="bad", final=True)
                            self._send_json(400, {"ok": False, "error": "incomplete",
                                                  "detail": "Upload ended before the whole file arrived."})
                            return
                        received += len(chunk)
                        owner._touch()
                        write_all(chunk)
                        if since_sync >= UPLOAD_SYNC_EVERY:
                            _fdatasync(fd)
                            since_sync = 0
                            if _free_bytes(owner.staging_dir) < (cl - received) + owner.reserve_bytes:
                                cleanup_staged()
                                owner.update_link(entry_id, status="Out of storage space", tone="bad", final=True)
                                self._send_early_error(
                                    507,
                                    {"ok": False, "error": "no_space",
                                     "detail": "Not enough free storage on the console for this cartridge."},
                                    cl - received,
                                )
                                return
                        now = time.monotonic()
                        if now - last_progress >= UPLOAD_PROGRESS_EVERY_S:
                            pct = min(99, int(received * 100 // cl))
                            owner.update_link(entry_id, status=f"Uploading {pct}%")
                            last_progress = now

                    os.fsync(fd)
                    os.close(fd)
                    fd = None
                    sha256_hex = hasher.hexdigest()

                    owner.update_link(entry_id, status="Verifying...")
                    if owner.on_upload_complete is not None:
                        handed_off = True
                        try:
                            res = owner.on_upload_complete(
                                reserved_gid, staged_path, manifest_obj, sha256_hex, cl, entry_id
                            )
                        except Exception as e:  # noqa: BLE001
                            handed_off = False
                            cleanup_staged()
                            res = {"ok": False, "status": 500, "error": "internal_error", "detail": str(e)}
                    else:
                        completed = True
                        cleanup_staged(abort=False)
                        res = {
                            "ok": True,
                            "id": reserved_gid,
                            "name": title,
                            "sha256": sha256_hex,
                            "size": cl,
                            "status": "Uploaded",
                        }

                    if res.get("ok"):
                        is_terminal = bool(res.get("duplicate")) or owner.on_upload_complete is None
                        owner.update_link(
                            entry_id,
                            title=res.get("name") or title,
                            status=res.get("status") or "Installing...",
                            tone="ok",
                            gid=res.get("id") or reserved_gid,
                            final=is_terminal,
                        )
                        self._send_json(200, res)
                    else:
                        detail = res.get("detail") or res.get("error") or "Upload failed."
                        owner.update_link(
                            entry_id,
                            title=res.get("name") or title,
                            status=detail,
                            tone="bad",
                            final=True,
                        )
                        self._send_json(int(res.get("status") or 400), res)
                except _UploadAborted:
                    cleanup_staged()
                    if entry_id is not None:
                        owner.update_link(entry_id, status="Cancelled", tone="bad", final=True)
                    try:
                        self._send_json(503, {"ok": False, "error": "server_stopping",
                                              "detail": "Link session stopped during upload."})
                    except OSError:
                        pass
                except OSError as e:
                    cleanup_staged()
                    if e.errno == errno.ENOSPC:
                        if entry_id is not None:
                            owner.update_link(entry_id, status="Out of storage space", tone="bad", final=True)
                        else:
                            owner._record_link({
                                "url": filename,
                                "title": filename,
                                "status": "Out of storage space",
                                "tone": "bad",
                            })
                        try:
                            self._send_early_error(
                                507,
                                {"ok": False, "error": "no_space",
                                 "detail": "Not enough free storage on the console for this cartridge."},
                                cl - received,
                            )
                        except OSError:
                            pass
                    else:
                        if entry_id is not None:
                            owner.update_link(entry_id, status="Upload interrupted", tone="bad", final=True)
                finally:
                    cleanup_staged()
                    with owner._lock:
                        owner._active_uploads = max(0, owner._active_uploads - 1)
                        if owner._active_uploads == 0:
                            owner._uploads_idle.set()
                        owner._last_activity = time.monotonic()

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
            self._next_entry_id = 0
            self._final_entries = set()
            self._active_uploads = 0
            self._uploads_idle.set()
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
                if self._active_uploads > 0:
                    continue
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
        self._uploads_idle.wait(timeout=2.0)

        with self._lock:
            self._token = None
            self._token_bytes = None
            self._port = None
            self._url = ""
            self._stopping = False
        self._emit_change()
        return True
