"""Session-scoped QR LAN Drop HTTP server for game and PortMaster BYOD uploads.

Implements Milestone 023 Wave 1.2 (`docs/MILESTONE_023.md`, Section 4):
  - Pure Python standard library only (no `cgi` module; streaming multipart parser).
  - Never binds reserved host/dev ports (`22, 2222, 3773, 8188, 13305`).
  - Random per-session URL-safe token (`secrets.token_urlsafe(16)`), verified in
    constant time; wrong/missing tokens receive HTTP 403 with zero token leakage.
  - Enforces strict `max_upload_bytes` cap (default 1 GiB -> HTTP 413) and strict
    filename sanitization (rejects `..`, path separators, null bytes, controls).
  - Idle timeout watchdog auto-stops the server cleanly (default 15 minutes).
  - Supports general game drop (`identify.identify_file` + `on_drop`) and
    targeted PortMaster BYOD asset drop (`on_byod_drop` + required-file checklist).
"""

import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from library import identify

RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))
DEFAULT_MAX_UPLOAD_BYTES = 1 << 30  # 1 GiB
DEFAULT_IDLE_TIMEOUT_S = 900.0      # 15 minutes
DEFAULT_SOCKET_TIMEOUT_S = 30
STREAM_CHUNK = 64 * 1024
MAX_PART_HEADER_BYTES = 16 * 1024
MAX_FILENAME_BYTES = 200

_BOUNDARY_RE = re.compile(r'(?:^|;)\s*boundary=(?:"([^"]+)"|([^\s;]+))', re.I)
_FILENAME_STAR_RE = re.compile(r"""(?:^|;)\s*filename\*\s*=\s*([^';\s]*)'[^']*'\s*([^;\r\n]+)""", re.I)
_FILENAME_RE = re.compile(r'(?:^|;)\s*filename=(?:"([^"]*)"|([^\s;]+))', re.I)


class UploadError(Exception):
    """Structured HTTP upload rejection."""

    def __init__(self, status, code, detail):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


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


def sanitize_filename(raw_name):
    """Validate and sanitize an uploaded filename.

    Rejects empty names, null bytes, control characters, path separators
    (`/` or `\\`), traversal segments (`..`), dotfiles (`.` / `..` / leading `.`),
    and overly long filenames. Raises `UploadError(400, ...)` on violation.
    """
    if not isinstance(raw_name, str):
        raise UploadError(400, "bad_filename", "Missing filename")
    name = raw_name.strip()
    if not name:
        raise UploadError(400, "bad_filename", "Empty filename")
    if "\x00" in name or any(ord(c) < 0x20 or ord(c) == 0x7F for c in name):
        raise UploadError(400, "bad_filename", "Filename contains invalid control characters")
    if "/" in name or "\\" in name:
        raise UploadError(400, "bad_filename", "Filename must not contain path separators")
    if name in (".", "..") or ".." in name or name.startswith("."):
        raise UploadError(400, "bad_filename", "Filename contains disallowed path traversal")
    if len(name.encode("utf-8")) > MAX_FILENAME_BYTES:
        raise UploadError(400, "bad_filename", "Filename is too long")
    return name


def _extract_boundary(content_type):
    if not isinstance(content_type, str):
        return None
    m = _BOUNDARY_RE.search(content_type)
    if not m:
        return None
    boundary = (m.group(1) or m.group(2) or "").strip()
    if not boundary or len(boundary) > 200 or not boundary.isascii():
        return None
    return boundary.encode("ascii")


def _extract_disposition_filename(header_val):
    m_star = _FILENAME_STAR_RE.search(header_val)
    if m_star:
        charset = (m_star.group(1) or "utf-8").strip() or "utf-8"
        raw_enc = m_star.group(2).strip().strip('"')
        try:
            return urllib.parse.unquote(raw_enc, encoding=charset, errors="strict")
        except (LookupError, UnicodeDecodeError):
            raise UploadError(400, "bad_filename", "Invalid encoded filename") from None
    m = _FILENAME_RE.search(header_val)
    if m:
        return m.group(1) if m.group(1) is not None else (m.group(2) or "")
    return None


def _parse_part_headers(raw_header_bytes):
    headers = {}
    for line in raw_header_bytes.split(b"\r\n"):
        if b":" not in line:
            continue
        k, v = line.split(b":", 1)
        headers[k.strip().lower().decode("latin-1")] = v.strip().decode("utf-8", "replace")
    return headers


def _stage_temp_file(staging_dir):
    os.makedirs(staging_dir, exist_ok=True)
    tmp_name = f".part-{os.getpid()}-{secrets.token_hex(8)}"
    tmp_path = os.path.join(staging_dir, tmp_name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(tmp_path, flags, 0o600)
    return tmp_path, os.fdopen(fd, "wb")


def _finalize_staged_file(tmp_path, staging_dir, filename):
    clean = sanitize_filename(filename)
    real_stage = os.path.realpath(staging_dir)
    dest = os.path.join(real_stage, clean)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(clean)
        dest = os.path.join(real_stage, f"{stem}-{secrets.token_hex(4)}{ext}")
    if os.path.dirname(os.path.abspath(dest)) != real_stage:
        raise UploadError(400, "bad_filename", "Filename escapes staging directory")
    os.replace(tmp_path, dest)
    return dest


class _LimitedReader:
    """Reads up to `limit` bytes from a stream, raising HTTP 413 if exceeded."""

    def __init__(self, rfile, content_length, max_bytes):
        self.rfile = rfile
        self.remaining = content_length  # int or None
        self.max_bytes = max_bytes
        self.read_total = 0

    def read(self, n=STREAM_CHUNK):
        if self.remaining is not None:
            if self.remaining <= 0:
                return b""
            n = min(n, self.remaining)
        data = self.rfile.read(n)
        if not data:
            return b""
        self.read_total += len(data)
        if self.remaining is not None:
            self.remaining -= len(data)
        if self.read_total > self.max_bytes:
            raise UploadError(
                413,
                "payload_too_large",
                f"Upload exceeds maximum allowed size of {self.max_bytes} bytes",
            )
        return data


def _stream_multipart(rfile, content_length, boundary, staging_dir, max_upload_bytes):
    """Stream-parse `multipart/form-data` directly to disk without `cgi`.

    Returns a list of `(filename, staged_path, byte_size, sha256_hex)` tuples.
    Cleans up any partial temp files on error.
    """
    reader = _LimitedReader(rfile, content_length, max_upload_bytes)
    first_delim = b"--" + boundary
    next_delim = b"\r\n--" + boundary
    keep_tail = len(next_delim) + 4

    buf = b""
    eof = False

    def fill(min_bytes=STREAM_CHUNK):
        nonlocal buf, eof
        while not eof and len(buf) < min_bytes:
            chunk = reader.read(STREAM_CHUNK)
            if not chunk:
                eof = True
                break
            buf += chunk

    staged = []
    open_tmp_path = None
    open_fp = None
    try:
        # Advance to initial boundary
        fill(len(first_delim) + 4)
        idx = buf.find(first_delim)
        if idx < 0:
            raise UploadError(400, "bad_multipart", "Malformed multipart body (missing boundary)")
        buf = buf[idx + len(first_delim):]

        while True:
            fill(4)
            if buf.startswith(b"--"):
                break  # final boundary
            if buf.startswith(b"\r\n"):
                buf = buf[2:]
            elif buf.startswith(b"\n"):
                buf = buf[1:]
            else:
                raise UploadError(400, "bad_multipart", "Malformed multipart boundary delimiter")

            # Read part headers up to \r\n\r\n
            while b"\r\n\r\n" not in buf:
                if len(buf) > MAX_PART_HEADER_BYTES:
                    raise UploadError(400, "bad_multipart", "Multipart part headers too large")
                if eof:
                    raise UploadError(400, "bad_multipart", "Unexpected EOF in multipart headers")
                chunk = reader.read(STREAM_CHUNK)
                if not chunk:
                    eof = True
                else:
                    buf += chunk

            hdr_end = buf.index(b"\r\n\r\n")
            part_headers = _parse_part_headers(buf[:hdr_end])
            buf = buf[hdr_end + 4:]

            disp = part_headers.get("content-disposition", "")
            raw_fn = _extract_disposition_filename(disp)
            is_file = raw_fn is not None
            clean_fn = sanitize_filename(raw_fn) if is_file else None

            h_sha = hashlib.sha256()
            part_size = 0
            if is_file:
                open_tmp_path, open_fp = _stage_temp_file(staging_dir)

            # Stream part body until next_delim
            found = False
            while True:
                pos = buf.find(next_delim)
                if pos != -1:
                    data = buf[:pos]
                    if is_file and data:
                        open_fp.write(data)
                        h_sha.update(data)
                        part_size += len(data)
                    buf = buf[pos + len(next_delim):]
                    found = True
                    break
                if len(buf) > keep_tail:
                    emit = buf[:-keep_tail]
                    buf = buf[-keep_tail:]
                    if is_file:
                        open_fp.write(emit)
                        h_sha.update(emit)
                        part_size += len(emit)
                if eof:
                    break
                chunk = reader.read(STREAM_CHUNK)
                if not chunk:
                    eof = True
                else:
                    buf += chunk

            if not found:
                raise UploadError(400, "bad_multipart", "Unexpected EOF before multipart closing boundary")

            if is_file:
                open_fp.flush()
                os.fsync(open_fp.fileno())
                open_fp.close()
                open_fp = None
                dest = _finalize_staged_file(open_tmp_path, staging_dir, clean_fn)
                open_tmp_path = None
                staged.append((clean_fn, dest, part_size, h_sha.hexdigest()))

        if not staged:
            raise UploadError(400, "no_file", "No file part found in multipart upload")
        return staged
    except BaseException:
        if open_fp is not None:
            try:
                open_fp.close()
            except OSError:
                pass
        if open_tmp_path is not None:
            try:
                os.unlink(open_tmp_path)
            except OSError:
                pass
        for _, path, _, _ in staged:
            try:
                os.unlink(path)
            except OSError:
                pass
        raise


def _stream_raw_upload(rfile, content_length, raw_filename, staging_dir, max_upload_bytes):
    """Stream-write a raw request body with X-Filename header atomically."""
    if not isinstance(raw_filename, str) or not raw_filename.strip():
        raise UploadError(400, "bad_filename", "Missing X-Filename header")
    # Unquote percent-encoding before traversal checks so %2e%2e%2f is caught
    decoded_name = urllib.parse.unquote(raw_filename)
    clean_fn = sanitize_filename(decoded_name)

    reader = _LimitedReader(rfile, content_length, max_upload_bytes)
    tmp_path, fp = _stage_temp_file(staging_dir)
    h_sha = hashlib.sha256()
    total = 0
    try:
        while True:
            chunk = reader.read(STREAM_CHUNK)
            if not chunk:
                break
            fp.write(chunk)
            h_sha.update(chunk)
            total += len(chunk)
        fp.flush()
        os.fsync(fp.fileno())
        fp.close()
        fp = None
        dest = _finalize_staged_file(tmp_path, staging_dir, clean_fn)
        tmp_path = None
        return [(clean_fn, dest, total, h_sha.hexdigest())]
    except BaseException:
        if fp is not None:
            try:
                fp.close()
            except OSError:
                pass
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise


def _collect_byod_names(staged_paths):
    """Collect lowercase relative filenames from staged files and zip archives."""
    found = set()
    for p in staged_paths:
        base = os.path.basename(p).lower()
        found.add(base)
        if base.endswith(".zip"):
            try:
                z, infos = identify._safe_open_zip(p)
                try:
                    for info in infos:
                        if info.filename.endswith("/"):
                            continue
                        norm = info.filename.replace("\\", "/").lstrip("/").lower()
                        found.add(norm)
                        found.add(os.path.basename(norm))
                finally:
                    z.close()
            except ValueError:
                pass
    return found


def _check_byod_required(staged_paths, required_files, staging_dir=None):
    """Check which required PortMaster BYOD filenames have been supplied."""
    if not required_files:
        return {"ready": True, "present": [], "missing": []}
    seen = _collect_byod_names(staged_paths)
    # Also incorporate sibling portmaster.check_byod_assets for unpacked files on disk
    if staging_dir:
        try:
            from library import portmaster  # type: ignore
            if hasattr(portmaster, "check_byod_assets"):
                res = portmaster.check_byod_assets(staging_dir, required_files)
                if isinstance(res, dict) and isinstance(res.get("present"), list):
                    for item in res["present"]:
                        norm = str(item).replace("\\", "/").lstrip("/").lower()
                        seen.add(norm)
                        seen.add(os.path.basename(norm))
        except ImportError:
            pass
    present, missing = [], []
    for req in required_files:
        req_low = req.replace("\\", "/").lstrip("/").lower()
        req_base = os.path.basename(req_low)
        if req_low in seen or req_base in seen:
            present.append(req)
        else:
            missing.append(req)
    return {"ready": len(missing) == 0, "present": present, "missing": missing}


def _public_drop(drop):
    """Strip internal filesystem paths before returning drop dicts over HTTP."""
    return {k: v for k, v in drop.items() if k != "staged_path"}


# ─── mobile-first HTML5 drop page (Graphite + Signal Orange) ──────────────

def _render_drop_page(target_game_id, target_name, required_files, byod_instructions, max_upload_bytes):
    is_byod = bool(target_game_id)
    title_text = f"Drop Files for {target_name or target_game_id}" if is_byod else "Couchmix LAN Drop"
    badge_text = "PORTMASTER DATA DROP" if is_byod else "GAME DROP"
    max_mib = max(1, max_upload_bytes // (1 << 20))
    limit_label = f"{max_upload_bytes / (1 << 30):.1f} GiB" if max_upload_bytes >= (1 << 30) else f"{max_mib} MiB"

    if is_byod:
        instr_html = (
            f'<p class="instructions">{html.escape(byod_instructions)}</p>'
            if byod_instructions
            else '<p class="instructions">Upload the required game data files (or a .zip containing them) from your device.</p>'
        )
        req_items = "".join(
            f'<li data-req="{html.escape(f.lower(), quote=True)}"><span class="dot"></span><code>{html.escape(f)}</code></li>'
            for f in (required_files or [])
        )
        mode_panel = (
            f'<section class="card byod-card">'
            f'<div class="card-label">Required Files for {html.escape(target_name or str(target_game_id))}</div>'
            f'{instr_html}'
            f'<ul id="req-list" class="req-list">{req_items}</ul>'
            f'</section>'
        )
        drop_hint = "Drop required game files or a .zip bundle here"
    else:
        formats = (
            ".cmx", ".gb / .gbc / .gba", ".nes", ".sfc / .smc",
            ".md / .gen / .smd", ".fba / Arcade .zip", ".tic",
            ".love", ".swf", ".pck / Godot .zip", "HTML5 .zip",
        )
        chips = "".join(f'<span class="chip">{html.escape(fmt)}</span>' for fmt in formats)
        mode_panel = (
            f'<section class="card">'
            f'<div class="card-label">Supported Formats</div>'
            f'<div class="chips">{chips}</div>'
            f'</section>'
        )
        drop_hint = "Drop a cartridge, ROM, .love, .swf, .pck, or .zip here"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>{html.escape(title_text)}</title>
<style>
  :root {{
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
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    min-height: 100vh;
    background: var(--ground);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    padding: 20px 16px 40px;
  }}
  .wrap {{ max-width: 620px; margin: 0 auto; }}
  header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 18px;
  }}
  .brand {{ display: flex; align-items: center; gap: 10px; }}
  .mark {{
    width: 12px; height: 28px; border-radius: 6px;
    background: var(--accent);
  }}
  h1 {{ font-size: 1.35rem; margin: 0; letter-spacing: -0.01em; }}
  .pill {{
    font-size: 0.72rem; font-weight: 700; letter-spacing: 0.08em;
    padding: 5px 10px; border-radius: 999px;
    background: rgba(255,107,44,0.16); color: var(--accent);
    border: 1px solid rgba(255,107,44,0.4);
    white-space: nowrap;
  }}
  .card {{
    background: var(--raised);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    margin-bottom: 14px;
  }}
  .card-label {{
    font-size: 0.78rem; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.08em; color: var(--muted); margin-bottom: 10px;
  }}
  .dropzone {{
    border: 2px dashed var(--border);
    border-radius: 16px;
    background: var(--raised);
    padding: 34px 20px;
    text-align: center;
    transition: border-color 140ms ease, background 140ms ease;
    cursor: pointer;
    margin-bottom: 14px;
  }}
  .dropzone.over {{
    border-color: var(--accent);
    background: #231B18;
  }}
  .drop-title {{ font-size: 1.05rem; font-weight: 600; margin: 0 0 6px; }}
  .drop-sub {{ font-size: 0.86rem; color: var(--muted); margin: 0 0 18px; }}
  .btn {{
    display: inline-block;
    background: var(--accent);
    color: var(--on-accent);
    font-weight: 700;
    font-size: 0.95rem;
    padding: 12px 22px;
    border: 0;
    border-radius: 12px;
    cursor: pointer;
  }}
  .btn:hover {{ background: var(--accent-hover); }}
  input[type=file] {{ display: none; }}
  .progress-wrap {{ display: none; margin-top: 14px; text-align: left; }}
  .progress-wrap.show {{ display: block; }}
  .bar-bg {{
    height: 10px; border-radius: 999px; background: var(--raised2); overflow: hidden;
  }}
  .bar-fill {{
    height: 100%; width: 0%; background: var(--accent);
    transition: width 100ms linear;
  }}
  .prog-label {{ font-size: 0.82rem; color: var(--muted); margin-top: 6px; }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .chip {{
    font-size: 0.78rem; color: var(--text);
    background: var(--raised2); border: 1px solid var(--border);
    padding: 4px 9px; border-radius: 8px;
  }}
  .instructions {{ margin: 0 0 10px; font-size: 0.92rem; line-height: 1.45; color: var(--text); }}
  .req-list {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 6px; }}
  .req-list li {{
    display: flex; align-items: center; gap: 8px;
    font-size: 0.88rem; padding: 7px 10px;
    border-radius: 10px; background: var(--raised2);
  }}
  .req-list li .dot {{
    width: 9px; height: 9px; border-radius: 50%; background: var(--muted); flex: none;
  }}
  .req-list li.done .dot {{ background: var(--ok); }}
  .drops {{ display: grid; gap: 8px; }}
  .drop-row {{
    display: flex; justify-content: space-between; align-items: center; gap: 10px;
    padding: 10px 12px; border-radius: 12px; background: var(--raised2);
  }}
  .drop-name {{ font-weight: 600; font-size: 0.92rem; word-break: break-word; }}
  .drop-meta {{ font-size: 0.78rem; color: var(--muted); margin-top: 2px; }}
  .tag {{
    font-size: 0.74rem; font-weight: 700; padding: 4px 8px; border-radius: 8px;
    white-space: nowrap;
  }}
  .tag.ok {{ background: rgba(58,210,139,0.16); color: var(--ok); }}
  .tag.bad {{ background: rgba(255,110,110,0.16); color: var(--bad); }}
  .empty {{ font-size: 0.86rem; color: var(--muted); margin: 0; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="mark"></div>
      <h1>{html.escape(title_text)}</h1>
    </div>
    <span class="pill">{badge_text}</span>
  </header>

  <div id="dropzone" class="dropzone" tabindex="0" role="button" aria-label="Select files to upload">
    <p class="drop-title">{html.escape(drop_hint)}</p>
    <p class="drop-sub">Local Wi-Fi transfer only &middot; Up to {html.escape(limit_label)} per upload</p>
    <button id="pick-btn" class="btn" type="button">Choose Files</button>
    <input id="file-input" type="file" multiple>
    <div id="progress-wrap" class="progress-wrap">
      <div class="bar-bg"><div id="bar-fill" class="bar-fill"></div></div>
      <div id="prog-label" class="prog-label">Uploading...</div>
    </div>
  </div>

  {mode_panel}

  <section class="card">
    <div class="card-label">Dropped This Session</div>
    <div id="drops" class="drops"><p class="empty">No files dropped yet.</p></div>
  </section>
</div>
<script>
(function() {{
  var base = window.location.pathname.replace(/\\/+$/, "");
  var dz = document.getElementById("dropzone");
  var input = document.getElementById("file-input");
  var pick = document.getElementById("pick-btn");
  var pWrap = document.getElementById("progress-wrap");
  var bar = document.getElementById("bar-fill");
  var pLbl = document.getElementById("prog-label");
  var dropsEl = document.getElementById("drops");

  function fmtSize(n) {{
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MiB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KiB";
    return n + " B";
  }}

  function renderDrops(items) {{
    dropsEl.textContent = "";
    if (!items || !items.length) {{
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = "No files dropped yet.";
      dropsEl.appendChild(p);
      return;
    }}
    items.slice().reverse().forEach(function(d) {{
      var row = document.createElement("div");
      row.className = "drop-row";
      var left = document.createElement("div");
      var nm = document.createElement("div");
      nm.className = "drop-name";
      nm.textContent = d.title || d.filename || "File";
      var meta = document.createElement("div");
      meta.className = "drop-meta";
      var parts = [];
      if (d.filename && d.filename !== d.title) parts.push(d.filename);
      if (d.label) parts.push(d.label);
      if (typeof d.size === "number") parts.push(fmtSize(d.size));
      if (d.reason) parts.push(d.reason);
      meta.textContent = parts.join(" \u00b7 ");
      left.appendChild(nm);
      left.appendChild(meta);
      var tag = document.createElement("span");
      var ok = d.status !== "unsupported" && d.status !== "error" && d.supported !== false;
      tag.className = "tag " + (ok ? "ok" : "bad");
      tag.textContent = ok ? (d.label || d.status || "Received") : "Unsupported";
      row.appendChild(left);
      row.appendChild(tag);
      dropsEl.appendChild(row);
    }});
  }}

  function refreshStatus() {{
    fetch(base + "/status", {{ cache: "no-store" }})
      .then(function(r) {{ return r.ok ? r.json() : null; }})
      .then(function(data) {{
        if (!data) return;
        renderDrops(data.drops || []);
        var reqList = document.getElementById("req-list");
        if (reqList && data.present_files) {{
          var have = new Set(data.present_files.map(function(x) {{ return x.toLowerCase(); }}));
          reqList.querySelectorAll("li").forEach(function(li) {{
            if (have.has(li.getAttribute("data-req"))) li.classList.add("done");
          }});
        }}
      }})
      .catch(function() {{}});
  }}

  function uploadFiles(fileList) {{
    if (!fileList || !fileList.length) return;
    var fd = new FormData();
    for (var i = 0; i < fileList.length; i++) fd.append("file", fileList[i], fileList[i].name);
    pWrap.classList.add("show");
    bar.style.width = "0%";
    pLbl.textContent = "Uploading " + fileList.length + " file(s)...";
    var xhr = new XMLHttpRequest();
    xhr.open("POST", base + "/upload");
    xhr.upload.onprogress = function(ev) {{
      if (ev.lengthComputable) {{
        var pct = Math.round((ev.loaded / ev.total) * 100);
        bar.style.width = pct + "%";
        pLbl.textContent = "Uploading " + pct + "% (" + fmtSize(ev.loaded) + " / " + fmtSize(ev.total) + ")";
      }}
    }};
    xhr.onload = function() {{
      bar.style.width = "100%";
      try {{
        var res = JSON.parse(xhr.responseText);
        if (res.ok) {{
          pLbl.textContent = "Sent to Couchmix!";
        }} else {{
          pLbl.textContent = res.error || res.detail || "Upload rejected";
        }}
      }} catch (e) {{
        pLbl.textContent = xhr.status === 413 ? "File too large" : "Upload finished (" + xhr.status + ")";
      }}
      refreshStatus();
    }};
    xhr.onerror = function() {{
      pLbl.textContent = "Connection lost — check Wi-Fi and try again.";
    }};
    xhr.send(fd);
  }}

  pick.addEventListener("click", function(e) {{ e.stopPropagation(); input.click(); }});
  dz.addEventListener("click", function() {{ input.click(); }});
  input.addEventListener("change", function() {{ uploadFiles(input.files); input.value = ""; }});
  ["dragenter", "dragover"].forEach(function(ev) {{
    dz.addEventListener(ev, function(e) {{ e.preventDefault(); dz.classList.add("over"); }});
  }});
  ["dragleave", "drop"].forEach(function(ev) {{
    dz.addEventListener(ev, function(e) {{ e.preventDefault(); dz.classList.remove("over"); }});
  }});
  dz.addEventListener("drop", function(e) {{
    if (e.dataTransfer && e.dataTransfer.files) uploadFiles(e.dataTransfer.files);
  }});

  refreshStatus();
  setInterval(refreshStatus, 4000);
}})();
</script>
</body>
</html>
"""


# ─── server ───────────────────────────────────────────────────────────────

class _LanDropHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class LanDropServer:
    """Session-scoped local HTTP upload server for Couchmix QR LAN Drop."""

    def __init__(
        self,
        staging_dir=None,
        *,
        bind_host="0.0.0.0",
        advertised_host=None,
        port=0,
        max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
        idle_timeout_s=DEFAULT_IDLE_TIMEOUT_S,
        on_drop=None,
        on_byod_drop=None,
        on_change=None,
        target_game_id=None,
        target_name=None,
        port_title=None,
        required_files=None,
        present_files=None,
        missing_files=None,
        byod_instructions="",
    ):
        self.staging_dir = staging_dir
        self._owns_staging = staging_dir is None
        self.bind_host = bind_host
        self.advertised_host = advertised_host
        self.requested_port = port
        self.max_upload_bytes = int(max_upload_bytes)
        self.idle_timeout_s = float(idle_timeout_s) if idle_timeout_s is not None else 0.0
        self.on_drop = on_drop
        self.on_byod_drop = on_byod_drop
        self.on_change = on_change
        self.target_game_id = target_game_id
        self.target_name = target_name or port_title
        self.required_files = list(required_files) if required_files else []
        self.byod_instructions = str(byod_instructions or "")

        self._lock = threading.RLock()
        self._active = False
        self._stopping = False
        self._httpd = None
        self._server_thread = None
        self._watchdog_thread = None
        self._stop_event = threading.Event()
        self._stopped_event = threading.Event()
        self._stopped_event.set()
        self._token = None
        self._port = None
        self._url = None
        self._last_activity = 0.0
        self._drops = []
        self._byod_staged = []
        self._byod_present = list(present_files) if present_files is not None else []
        self._byod_missing = list(missing_files) if missing_files is not None else list(self.required_files)

    @property
    def active(self):
        with self._lock:
            return self._active

    @property
    def port(self):
        with self._lock:
            return self._port

    @property
    def url(self):
        with self._lock:
            return self._url

    @property
    def token(self):
        with self._lock:
            return self._token

    def start(self):
        """Bind and start the HTTP server. Raises ValueError on reserved/invalid port."""
        if (
            isinstance(self.requested_port, bool)
            or not isinstance(self.requested_port, int)
            or not (0 <= self.requested_port <= 65535)
        ):
            raise ValueError(f"invalid port: {self.requested_port!r}")
        if self.requested_port in RESERVED_PORTS:
            raise ValueError(f"port {self.requested_port} is reserved and cannot be used by LAN Drop")

        with self._lock:
            if self._active:
                return self.status()
            if self.staging_dir is None:
                self.staging_dir = tempfile.mkdtemp(prefix="couchmix-landrop-")
            else:
                os.makedirs(self.staging_dir, exist_ok=True)

            self._token = secrets.token_urlsafe(16)
            self._stopping = False
            self._stop_event.clear()
            self._stopped_event.clear()
            handler_cls = self._make_handler()

            httpd = None
            attempts = 10 if self.requested_port == 0 else 1
            for _ in range(attempts):
                cand = _LanDropHTTPServer((self.bind_host, self.requested_port), handler_cls)
                bound_port = cand.server_address[1]
                if bound_port in RESERVED_PORTS:
                    cand.server_close()
                    continue
                httpd = cand
                break
            if httpd is None:
                raise RuntimeError("Could not bind a non-reserved ephemeral port for LAN Drop")

            self._httpd = httpd
            self._port = httpd.server_address[1]
            if self.advertised_host:
                host = self.advertised_host
            elif self.bind_host in ("127.0.0.1", "localhost", "::1"):
                host = self.bind_host
            else:
                host = detect_lan_host()
            self._url = f"http://{host}:{self._port}/drop/{self._token}"
            self._last_activity = time.monotonic()
            self._active = True

            self._server_thread = threading.Thread(
                target=self._serve, name="couchmix-landrop", daemon=True
            )
            self._server_thread.start()

            if self.idle_timeout_s > 0:
                self._watchdog_thread = threading.Thread(
                    target=self._watchdog, name="couchmix-landrop-watchdog", daemon=True
                )
                self._watchdog_thread.start()

            st = self.status()
        self._notify_change(st)
        return st

    def _serve(self):
        httpd = self._httpd
        if httpd is not None:
            try:
                httpd.serve_forever(poll_interval=0.1)
            except OSError:
                pass

    def _watchdog(self):
        while not self._stop_event.is_set():
            with self._lock:
                if not self._active or self._stopping:
                    return
                elapsed = time.monotonic() - self._last_activity
                remaining = self.idle_timeout_s - elapsed
            if remaining <= 0:
                self.stop()
                return
            self._stop_event.wait(min(remaining, 0.5))

    def _touch(self):
        with self._lock:
            self._last_activity = time.monotonic()

    def stop(self):
        """Stop the server cleanly. Idempotent and safe from any thread."""
        wait_ev = None
        with self._lock:
            if not self._active and self._httpd is None and not self._stopping:
                return self.status()
            if self._stopping:
                wait_ev = self._stopped_event
            else:
                self._stopping = True
                self._stop_event.set()
                httpd = self._httpd
                srv_thread = self._server_thread
                staging_to_clean = self.staging_dir
                self._httpd = None
                self._server_thread = None

        if wait_ev is not None:
            wait_ev.wait(timeout=3.0)
            return self.status()

        try:
            if httpd is not None:
                try:
                    httpd.shutdown()
                except OSError:
                    pass
                try:
                    httpd.server_close()
                except OSError:
                    pass
            if srv_thread is not None and srv_thread is not threading.current_thread():
                srv_thread.join(timeout=2.0)
            if staging_to_clean:
                shutil.rmtree(staging_to_clean, ignore_errors=True)
        finally:
            with self._lock:
                self._active = False
                self._stopping = False
                self._url = None
                self._port = None
                st = self.status()
            self._stopped_event.set()

        self._notify_change(st)
        return st

    def status(self):
        """Return session status dict suitable for supervisor & TV launcher."""
        with self._lock:
            return {
                "active": self._active,
                "url": self._url,
                "port": self._port,
                "target_game_id": self.target_game_id,
                "target_name": self.target_name,
                "required_files": list(self.required_files),
                "present_files": list(self._byod_present),
                "missing_files": list(self._byod_missing),
                "byod_instructions": self.byod_instructions,
                "drops": [_public_drop(d) for d in self._drops],
            }

    def _notify_change(self, st):
        if self.on_change is not None:
            try:
                self.on_change(st)
            except Exception:
                pass

    def _verify_token(self, provided):
        with self._lock:
            expected = self._token
            active = self._active and not self._stopping
        if not active or not expected or not isinstance(provided, str):
            return False
        return secrets.compare_digest(provided, expected)

    def _handle_staged_files(self, staged_items):
        """Process staged uploads in either general mode or BYOD mode."""
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        if self.target_game_id is not None:
            staged_paths = [dest for _, dest, _, _ in staged_items]
            with self._lock:
                candidate_staged = list(self._byod_staged) + staged_paths
            check = _check_byod_required(candidate_staged, self.required_files, self.staging_dir)
            cb_error = None
            cb_res = None
            if self.on_byod_drop is not None:
                try:
                    cb_res = self.on_byod_drop(self.target_game_id, staged_paths)
                    if isinstance(cb_res, dict):
                        if cb_res.get("ok") is False:
                            cb_error = str(cb_res.get("detail") or cb_res.get("error") or "Failed to install PortMaster data")
                        elif "missing" in cb_res or "missing_files" in cb_res:
                            cb_missing = cb_res["missing"] if "missing" in cb_res else cb_res["missing_files"]
                            cb_present = (
                                cb_res["present"] if "present" in cb_res
                                else cb_res.get("present_files", check["present"])
                            )
                            check = {
                                "ready": bool(cb_res.get("ready", len(cb_missing) == 0)),
                                "present": list(cb_present),
                                "missing": list(cb_missing),
                            }
                except Exception as e:  # noqa: BLE001
                    cb_error = str(e)

            if cb_error is not None:
                with self._lock:
                    check = {
                        "ready": len(self._byod_missing) == 0 if self.required_files else False,
                        "present": list(self._byod_present),
                        "missing": list(self._byod_missing),
                    }

            batch = []
            for filename, dest, size, sha256 in staged_items:
                drop = {
                    "filename": filename,
                    "staged_path": dest,
                    "size": size,
                    "sha256": sha256,
                    "supported": cb_error is None,
                    "reason": cb_error,
                    "runtime": "couchmix-portmaster",
                    "adapter": "portmaster",
                    "label": "PortMaster",
                    "title": filename,
                    "target_game_id": self.target_game_id,
                    "status": "error" if cb_error else ("installed" if check["ready"] else "received"),
                    "ready": check["ready"],
                    "missing_files": list(check["missing"]),
                    "dropped_at": now_iso,
                }
                batch.append(drop)

            with self._lock:
                self._drops.extend(batch)
                if cb_error is None:
                    self._byod_staged.extend(staged_paths)
                    self._byod_present = list(check["present"])
                    self._byod_missing = list(check["missing"])
                st = self.status()
            self._notify_change(st)
            pub_batch = [_public_drop(d) for d in batch]
            return {
                "ok": cb_error is None,
                "error": cb_error,
                "drop": pub_batch[-1],
                "drops": pub_batch,
                "target_game_id": self.target_game_id,
                "ready": check["ready"],
                "present_files": list(check["present"]),
                "missing_files": list(check["missing"]),
            }

        # General game drop mode
        batch = []
        any_ok = False
        for filename, dest, _size, _sha256 in staged_items:
            ident = identify.identify_file(dest, original_name=filename)
            drop = {
                "filename": filename,
                "staged_path": dest,
                "size": ident["size"],
                "sha256": ident["sha256"],
                "crc32": ident["crc32"],
                "md5": ident["md5"],
                "supported": ident["supported"],
                "reason": ident["reason"],
                "runtime": ident["runtime"],
                "adapter": ident["adapter"],
                "label": ident["label"],
                "title": ident["title"],
                "creator": ident["creator"],
                "players": ident["players"],
                "cover_url": ident["cover_url"],
                "wrapped_zip": ident["wrapped_zip"],
                "godot_version": ident["godot_version"],
                "status": "accepted" if ident["supported"] else "unsupported",
                "dropped_at": now_iso,
            }
            if ident["supported"]:
                any_ok = True
                if self.on_drop is not None:
                    try:
                        cb_res = self.on_drop(dest, ident)
                        if isinstance(cb_res, dict):
                            for k in ("status", "game_id", "id", "duplicate"):
                                if k in cb_res:
                                    drop[k] = cb_res[k]
                            if cb_res.get("ok") is False:
                                drop["status"] = "error"
                                drop["reason"] = str(cb_res.get("error") or cb_res.get("detail") or "Install failed")
                                any_ok = False
                    except Exception as e:  # noqa: BLE001
                        drop["status"] = "error"
                        drop["reason"] = str(e)
                        any_ok = False
            batch.append(drop)

        with self._lock:
            self._drops.extend(batch)
            st = self.status()
        self._notify_change(st)
        pub_batch = [_public_drop(d) for d in batch]
        last = pub_batch[-1]
        out = {"ok": any_ok, "drop": last, "drops": pub_batch}
        if not any_ok:
            out["error"] = last.get("reason") or "Unsupported file"
        return out

    def _make_handler(self):
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = DEFAULT_SOCKET_TIMEOUT_S

            def setup(self):
                self.request.settimeout(self.timeout)
                super().setup()

            def log_message(self, fmt, *args):
                # Never log paths or tokens to stderr/stdout.
                return

            def _send_json(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _send_html(self, status, body_str):
                raw = body_str.encode("utf-8")
                self.close_connection = True
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(raw)

            def _send_forbidden(self):
                # Deliberately opaque response; never echoes requested path or token.
                self._send_json(403, {"ok": False, "error": "forbidden"})

            def _parse_route(self):
                path = urllib.parse.urlsplit(self.path).path
                parts = [p for p in path.split("/") if p]
                if len(parts) < 2 or parts[0] != "drop":
                    return None, None
                token = parts[1]
                if not parent._verify_token(token):
                    return None, None
                sub = "/".join(parts[2:])
                return token, sub

            def do_GET(self):
                token, sub = self._parse_route()
                if token is None:
                    return self._send_forbidden()
                parent._touch()
                if sub == "":
                    page = _render_drop_page(
                        parent.target_game_id,
                        parent.target_name,
                        parent.required_files,
                        parent.byod_instructions,
                        parent.max_upload_bytes,
                    )
                    return self._send_html(200, page)
                if sub == "status":
                    with parent._lock:
                        payload = {
                            "ok": True,
                            "active": parent._active,
                            "target_game_id": parent.target_game_id,
                            "target_name": parent.target_name,
                            "required_files": list(parent.required_files),
                            "byod_instructions": parent.byod_instructions,
                            "present_files": list(parent._byod_present),
                            "missing_files": list(parent._byod_missing),
                            "drops": [_public_drop(d) for d in parent._drops],
                        }
                    return self._send_json(200, payload)
                return self._send_json(404, {"ok": False, "error": "not_found"})

            def do_POST(self):
                token, sub = self._parse_route()
                if token is None:
                    return self._send_forbidden()
                parent._touch()
                if sub != "upload":
                    return self._send_json(404, {"ok": False, "error": "not_found"})

                raw_cl = self.headers.get("Content-Length")
                content_length = None
                if raw_cl is not None:
                    try:
                        content_length = int(raw_cl)
                    except ValueError:
                        return self._send_json(400, {"ok": False, "error": "bad_content_length"})
                    if content_length < 0:
                        return self._send_json(400, {"ok": False, "error": "bad_content_length"})
                    if content_length > parent.max_upload_bytes:
                        return self._send_json(
                            413,
                            {
                                "ok": False,
                                "error": "payload_too_large",
                                "detail": f"Upload exceeds {parent.max_upload_bytes} bytes limit",
                            },
                        )

                ctype = self.headers.get("Content-Type", "")
                try:
                    if ctype.lower().startswith("multipart/form-data"):
                        boundary = _extract_boundary(ctype)
                        if not boundary:
                            raise UploadError(400, "bad_multipart", "Missing multipart boundary")
                        staged = _stream_multipart(
                            self.rfile,
                            content_length,
                            boundary,
                            parent.staging_dir,
                            parent.max_upload_bytes,
                        )
                    else:
                        x_filename = self.headers.get("X-Filename")
                        staged = _stream_raw_upload(
                            self.rfile,
                            content_length,
                            x_filename,
                            parent.staging_dir,
                            parent.max_upload_bytes,
                        )
                except UploadError as e:
                    return self._send_json(e.status, {"ok": False, "error": e.code, "detail": e.detail})
                except (socket.timeout, TimeoutError):
                    try:
                        return self._send_json(408, {"ok": False, "error": "timeout", "detail": "Upload timed out"})
                    except OSError:
                        return
                except OSError as e:
                    return self._send_json(500, {"ok": False, "error": "io_error", "detail": str(e)})

                result = parent._handle_staged_files(staged)
                return self._send_json(200, result)

        return Handler
