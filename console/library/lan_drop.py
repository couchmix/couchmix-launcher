"""Session-scoped QR LAN Drop HTTP server for Godot cartridges.

  - Pure Python standard library only (no `cgi` module; streaming multipart &
    HTTP/1.1 `Transfer-Encoding: chunked` parsers).
  - Never binds reserved host/dev ports (`22, 2222, 3773, 8188, 13305`).
  - Hard concurrent connection cap (`MAX_CONCURRENT_CONNECTIONS = 8`) with
    immediate HTTP 503 overflow rejection, short pre-auth header deadline
    (`PRE_AUTH_TIMEOUT_S = 5.0`), and tracked client sockets closed on `stop()`.
  - Random per-session URL-safe token (`secrets.token_urlsafe(16)`), verified
    in constant time on UTF-8 bytes; wrong/missing/non-ASCII tokens receive
    opaque HTTP 403 with zero token leakage.
  - Enforces strict `max_upload_bytes` cap (default 1 GiB -> HTTP 413),
    free-space reserve check (`reserve_bytes`, default 256 MiB -> HTTP 507),
    strict filename sanitization, and race-free per-upload staging subdirectories.
  - Tracks in-flight uploads and refreshes activity on every chunk received so
    slow uploads are never killed by idle timeout, while `stop()` aborts
    in-flight transfers immediately without leaking or recreating `staging_dir`.
"""

import hashlib
import hmac
import html
import io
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
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))
DEFAULT_MAX_UPLOAD_BYTES = 1 << 30         # 1 GiB
DEFAULT_RESERVE_BYTES = 256 * 1024 * 1024  # 256 MiB
FREE_SPACE_CHECK_INTERVAL_BYTES = 4 * 1024 * 1024  # 4 MiB
DEFAULT_IDLE_TIMEOUT_S = 900.0             # 15 minutes
PRE_AUTH_TIMEOUT_S = 5.0
DEFAULT_SOCKET_TIMEOUT_S = 30.0
MAX_CONCURRENT_CONNECTIONS = 8
STREAM_CHUNK = 64 * 1024
MAX_PART_HEADER_BYTES = 16 * 1024
MAX_FILENAME_BYTES = 200

_BOUNDARY_RE = re.compile(r'(?:^|;)\s*boundary=(?:"([^"]+)"|([^\s;]+))', re.I)
_FILENAME_STAR_RE = re.compile(r"""(?:^|;)\s*filename\*\s*=\s*([^';\s]*)'[^']*'\s*([^;\r\n]+)""", re.I)
_FILENAME_RE = re.compile(r'(?:^|;)\s*filename=(?:"([^"]*)"|([^\s;]+))', re.I)
_SECRET_KV_RE = re.compile(
    r"(?i)(\b(?:code|token|api_key|apikey|password|passwd|secret|access_token|refresh_token)\s*[=:]\s*)([^\s&;,\"']+)"
)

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
    {"ok": False, "error": "server_stopping", "detail": "LAN Drop session is stopping"}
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


class UploadError(Exception):
    """Structured HTTP upload or companion-auth rejection."""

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


def _cleanup_staged_path(path, staging_dir=None):
    """Remove a staged file and its unique per-upload subdirectory if empty."""
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass
    if staging_dir:
        try:
            real_stage = os.path.realpath(staging_dir)
            parent_dir = os.path.dirname(os.path.realpath(path))
            if parent_dir != real_stage and os.path.dirname(parent_dir) == real_stage:
                os.rmdir(parent_dir)
        except OSError:
            pass


def _stage_temp_file(staging_dir, *, abort_event=None):
    if abort_event is not None and abort_event.is_set():
        raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped")
    if abort_event is None and not os.path.isdir(staging_dir):
        os.makedirs(staging_dir, exist_ok=True)
    tmp_name = f".part-{os.getpid()}-{uuid.uuid4().hex}"
    tmp_path = os.path.join(staging_dir, tmp_name)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(tmp_path, flags, 0o600)
    except FileNotFoundError:
        if abort_event is not None and abort_event.is_set():
            raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped") from None
        raise
    return tmp_path, os.fdopen(fd, "wb")


def _finalize_staged_file(tmp_path, staging_dir, filename, *, abort_event=None):
    """Move a temp upload file into its own unique `<staging_dir>/<uuid4_hex>/<name>` slot.

    Using a per-upload subdirectory guarantees two concurrent uploads with the
    same filename can never overwrite or race each other while preserving the
    exact sanitized basename expected by the library installer.
    """
    if abort_event is not None and abort_event.is_set():
        raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped")
    clean = sanitize_filename(filename)
    real_stage = os.path.realpath(staging_dir)
    slot_dir = None
    for _ in range(8):
        cand = os.path.join(real_stage, uuid.uuid4().hex)
        try:
            os.mkdir(cand, 0o700)
            slot_dir = cand
            break
        except FileExistsError:
            continue
        except FileNotFoundError:
            if abort_event is not None and abort_event.is_set():
                raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped") from None
            raise
    if slot_dir is None:
        raise OSError("Failed to allocate unique staging directory")

    dest = os.path.join(slot_dir, clean)
    if (
        os.path.dirname(os.path.abspath(dest)) != slot_dir
        or os.path.dirname(os.path.abspath(slot_dir)) != real_stage
    ):
        try:
            os.rmdir(slot_dir)
        except OSError:
            pass
        raise UploadError(400, "bad_filename", "Filename escapes staging directory")
    try:
        os.replace(tmp_path, dest)
    except BaseException:
        try:
            os.rmdir(slot_dir)
        except OSError:
            pass
        raise
    return dest


class _SpaceChecker:
    """Enforces free-space download reserve before staging and periodically while streaming."""

    def __init__(
        self,
        staging_dir,
        reserve_bytes,
        *,
        total_expected=None,
        interval=None,
        abort_event=None,
    ):
        self._staging_dir = staging_dir
        self._reserve_bytes = max(0, int(reserve_bytes or 0))
        self._total_expected = total_expected
        self._interval = FREE_SPACE_CHECK_INTERVAL_BYTES if interval is None else max(1, int(interval))
        self._abort_event = abort_event
        self._bytes_total = 0
        self._since_check = 0

    def check_now(self):
        if self._reserve_bytes <= 0:
            return
        if self._abort_event is not None and self._abort_event.is_set():
            raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped")
        try:
            free = shutil.disk_usage(self._staging_dir).free
        except OSError:
            if self._abort_event is not None and self._abort_event.is_set():
                raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped") from None
            return
        remaining = max(0, self._total_expected - self._bytes_total) if self._total_expected is not None else 0
        if free - remaining < self._reserve_bytes:
            raise UploadError(
                507,
                "insufficient_storage",
                "Not enough free storage space to complete upload",
            )

    def on_bytes(self, count):
        self._bytes_total += count
        self._since_check += count
        if self._since_check >= self._interval:
            self._since_check = 0
            self.check_now()


class _LimitedReader:
    """Reads up to `limit` bytes from a stream, enforcing abort, progress, and free space."""

    def __init__(
        self,
        rfile,
        content_length,
        max_bytes,
        *,
        abort_event=None,
        on_progress=None,
        space_check=None,
    ):
        self.rfile = rfile
        self.remaining = content_length  # int or None
        self.max_bytes = max_bytes
        self.read_total = 0
        self._abort_event = abort_event
        self._on_progress = on_progress
        self._space_check = space_check

    def _check_abort(self):
        if self._abort_event is not None and self._abort_event.is_set():
            raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped")

    def read(self, n=STREAM_CHUNK):
        self._check_abort()
        if self.remaining is not None:
            if self.remaining <= 0:
                return b""
            n = min(n, self.remaining)
        read_fn = getattr(self.rfile, "read1", self.rfile.read)
        try:
            data = read_fn(n)
        except OSError:
            self._check_abort()
            raise
        self._check_abort()
        if not data:
            return b""
        self.read_total += len(data)
        if self.remaining is not None:
            self.remaining -= len(data)
        if self._on_progress is not None:
            self._on_progress()
        if self.read_total > self.max_bytes:
            raise UploadError(
                413,
                "payload_too_large",
                f"Upload exceeds maximum allowed size of {self.max_bytes} bytes",
            )
        if self._space_check is not None:
            self._space_check(len(data))
        return data


class _ChunkedReader:
    """Streaming HTTP/1.1 `Transfer-Encoding: chunked` decoder with strict bounds."""

    _HEX_BYTES = frozenset(b"0123456789abcdefABCDEF")

    def __init__(
        self,
        rfile,
        max_bytes,
        *,
        abort_event=None,
        on_progress=None,
        space_check=None,
    ):
        self.rfile = rfile
        self.max_bytes = max_bytes
        self.read_total = 0
        self.remaining = None
        self._chunk_rem = 0
        self._eof = False
        self._abort_event = abort_event
        self._on_progress = on_progress
        self._space_check = space_check

    def _check_abort(self):
        if self._abort_event is not None and self._abort_event.is_set():
            raise UploadError(503, "server_stopping", "Upload aborted because LAN Drop stopped")

    def _readline_limited(self, max_len=4096):
        self._check_abort()
        try:
            line = self.rfile.readline(max_len + 1)
        except OSError:
            self._check_abort()
            raise
        self._check_abort()
        if not line:
            raise UploadError(400, "bad_chunked", "Unexpected EOF in chunked request body")
        if len(line) > max_len or not line.endswith(b"\n"):
            raise UploadError(400, "bad_chunked", "Malformed or overly long chunked framing line")
        if self._on_progress is not None:
            self._on_progress()
        return line

    def _read_exact(self, count):
        out = bytearray()
        read_fn = getattr(self.rfile, "read1", self.rfile.read)
        while len(out) < count:
            self._check_abort()
            try:
                part = read_fn(count - len(out))
            except OSError:
                self._check_abort()
                raise
            self._check_abort()
            if not part:
                raise UploadError(400, "bad_chunked", "Unexpected EOF in chunked request body")
            if self._on_progress is not None:
                self._on_progress()
            out.extend(part)
        return bytes(out)

    def read(self, n=STREAM_CHUNK):
        if self._eof or n <= 0:
            return b""
        self._check_abort()

        while self._chunk_rem == 0:
            line = self._readline_limited(4096)
            if not line.endswith(b"\r\n"):
                raise UploadError(400, "bad_chunked", "Chunk size line must end with CRLF")
            size_part = line[:-2].split(b";", 1)[0].strip()
            if not size_part or len(size_part) > 16 or not all(b in self._HEX_BYTES for b in size_part):
                raise UploadError(400, "bad_chunked", "Invalid hex chunk size")
            chunk_size = int(size_part, 16)

            if chunk_size == 0:
                trailer_bytes = 0
                while True:
                    tline = self._readline_limited(8192)
                    if tline == b"\r\n":
                        break
                    if not tline.endswith(b"\r\n"):
                        raise UploadError(400, "bad_chunked", "Invalid chunked trailer header")
                    trailer_bytes += len(tline)
                    if trailer_bytes > MAX_PART_HEADER_BYTES:
                        raise UploadError(400, "bad_chunked", "Chunked trailer headers too large")
                self._eof = True
                return b""

            if self.read_total + chunk_size > self.max_bytes:
                raise UploadError(
                    413,
                    "payload_too_large",
                    f"Upload exceeds maximum allowed size of {self.max_bytes} bytes",
                )
            self._chunk_rem = chunk_size

        to_read = min(n, self._chunk_rem)
        read_fn = getattr(self.rfile, "read1", self.rfile.read)
        try:
            data = read_fn(to_read)
        except OSError:
            self._check_abort()
            raise
        self._check_abort()
        if not data:
            raise UploadError(400, "bad_chunked", "Unexpected EOF inside chunk payload")

        self._chunk_rem -= len(data)
        self.read_total += len(data)
        if self._on_progress is not None:
            self._on_progress()
        if self.read_total > self.max_bytes:
            raise UploadError(
                413,
                "payload_too_large",
                f"Upload exceeds maximum allowed size of {self.max_bytes} bytes",
            )
        if self._space_check is not None:
            self._space_check(len(data))

        if self._chunk_rem == 0:
            crlf = self._read_exact(2)
            if crlf != b"\r\n":
                raise UploadError(400, "bad_chunked", "Missing CRLF after chunk payload")

        return data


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


def _stream_multipart(
    rfile,
    content_length,
    boundary,
    staging_dir,
    max_upload_bytes,
    *,
    chunked=False,
    abort_event=None,
    on_progress=None,
    space_checker=None,
):
    """Stream-parse `multipart/form-data` directly to disk without `cgi`.

    Returns a list of `(filename, staged_path, byte_size, sha256_hex)` tuples.
    Cleans up any partial temp files and staging subdirs on error.
    """
    space_cb = space_checker.on_bytes if space_checker is not None else None
    if chunked:
        reader = _ChunkedReader(
            rfile,
            max_upload_bytes,
            abort_event=abort_event,
            on_progress=on_progress,
            space_check=space_cb,
        )
    else:
        reader = _LimitedReader(
            rfile,
            content_length,
            max_upload_bytes,
            abort_event=abort_event,
            on_progress=on_progress,
            space_check=space_cb,
        )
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
                if space_checker is not None:
                    space_checker.check_now()
                open_tmp_path, open_fp = _stage_temp_file(staging_dir, abort_event=abort_event)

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
                dest = _finalize_staged_file(open_tmp_path, staging_dir, clean_fn, abort_event=abort_event)
                open_tmp_path = None
                staged.append((clean_fn, dest, part_size, h_sha.hexdigest()))

        # Drain any trailing CRLF / closing bytes for chunked transfers cleanly
        if chunked and not eof:
            while reader.read(STREAM_CHUNK):
                pass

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
            _cleanup_staged_path(path, staging_dir)
        raise


def _stream_raw_upload(
    rfile,
    content_length,
    raw_filename,
    staging_dir,
    max_upload_bytes,
    *,
    chunked=False,
    abort_event=None,
    on_progress=None,
    space_checker=None,
):
    """Stream-write a raw request body with X-Filename header atomically."""
    if not isinstance(raw_filename, str) or not raw_filename.strip():
        raise UploadError(400, "bad_filename", "Missing X-Filename header")
    # Unquote percent-encoding before traversal checks so %2e%2e%2f is caught
    decoded_name = urllib.parse.unquote(raw_filename)
    clean_fn = sanitize_filename(decoded_name)

    if space_checker is not None:
        space_checker.check_now()

    space_cb = space_checker.on_bytes if space_checker is not None else None
    if chunked:
        reader = _ChunkedReader(
            rfile,
            max_upload_bytes,
            abort_event=abort_event,
            on_progress=on_progress,
            space_check=space_cb,
        )
    else:
        reader = _LimitedReader(
            rfile,
            content_length,
            max_upload_bytes,
            abort_event=abort_event,
            on_progress=on_progress,
            space_check=space_cb,
        )
    tmp_path, fp = _stage_temp_file(staging_dir, abort_event=abort_event)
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
        if not chunked and reader.remaining is not None and reader.remaining > 0:
            raise UploadError(400, "incomplete_upload", "Upload ended before full body was received")
        fp.flush()
        os.fsync(fp.fileno())
        fp.close()
        fp = None
        dest = _finalize_staged_file(tmp_path, staging_dir, clean_fn, abort_event=abort_event)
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


def _public_drop(drop):
    """Strip internal filesystem paths before returning drop dicts over HTTP."""
    return {k: v for k, v in drop.items() if k != "staged_path"}


# ─── mobile-first HTML5 pages (Graphite + Signal Orange) ──────────────────

_SHARED_CSS = """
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
  .wrap { max-width: 620px; margin: 0 auto; }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 18px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .mark {
    width: 12px; height: 28px; border-radius: 6px;
    background: var(--accent);
  }
  h1 { font-size: 1.35rem; margin: 0; letter-spacing: -0.01em; }
  .pill {
    font-size: 0.72rem; font-weight: 700; letter-spacing: 0.08em;
    padding: 5px 10px; border-radius: 999px;
    background: rgba(255,107,44,0.16); color: var(--accent);
    border: 1px solid rgba(255,107,44,0.4);
    white-space: nowrap;
  }
  .card {
    background: var(--raised);
    border: 1px solid var(--border);
    border-radius: 16px;
    padding: 16px;
    margin-bottom: 14px;
  }
  .card-label {
    font-size: 0.78rem; font-weight: 700; text-transform: uppercase;
    letter-spacing: 0.08em; color: var(--muted); margin-bottom: 10px;
  }
  .btn {
    display: inline-block;
    background: var(--accent);
    color: var(--on-accent);
    font-weight: 700;
    font-size: 0.95rem;
    padding: 12px 22px;
    border: 0;
    border-radius: 12px;
    cursor: pointer;
    text-decoration: none;
    text-align: center;
  }
  .btn:hover { background: var(--accent-hover); }
  .btn-secondary {
    display: inline-block;
    background: var(--raised2);
    color: var(--text);
    border: 1px solid var(--border);
    font-weight: 600;
    font-size: 0.9rem;
    padding: 10px 16px;
    border-radius: 12px;
    cursor: pointer;
    text-decoration: none;
  }
  .btn-block { display: block; width: 100%; }
"""


def _render_drop_page(max_upload_bytes):
    max_mib = max(1, max_upload_bytes // (1 << 20))
    limit_label = f"{max_upload_bytes / (1 << 30):.1f} GiB" if max_upload_bytes >= (1 << 30) else f"{max_mib} MiB"


    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Couchmix LAN Drop</title>
<style>
{_SHARED_CSS}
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
      <h1>Couchmix LAN Drop</h1>
    </div>
  </header>

  <div id="dropzone" class="dropzone" tabindex="0" role="button" aria-label="Select files to upload">
    <p class="drop-title">Drop a Godot .cmx cartridge here</p>
    <p class="drop-sub">Local Wi-Fi transfer only &middot; Up to {html.escape(limit_label)} per upload</p>
    <button id="pick-btn" class="btn" type="button">Choose Files</button>
    <input id="file-input" type="file" multiple>
    <div id="progress-wrap" class="progress-wrap">
      <div class="bar-bg"><div id="bar-fill" class="bar-fill"></div></div>
      <div id="prog-label" class="prog-label">Uploading...</div>
    </div>
  </div>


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
          pLbl.textContent = res.detail || res.error || "Upload rejected";
        }}
      }} catch (e) {{
        if (xhr.status === 413) pLbl.textContent = "File too large";
        else if (xhr.status === 507) pLbl.textContent = "Not enough free storage on console";
        else pLbl.textContent = "Upload finished (" + xhr.status + ")";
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


class _LanDropHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, server_address, RequestHandlerClass, *, parent, max_connections=MAX_CONCURRENT_CONNECTIONS):
        self._parent = parent
        self._conn_sem = threading.BoundedSemaphore(max(1, int(max_connections)))
        super().__init__(server_address, RequestHandlerClass)

    def _reject_503(self, request, payload=_OVERFLOW_503_RESPONSE):
        try:
            # Drain any already-buffered request bytes non-blockingly so Linux
            # sends a clean FIN instead of RST before the client reads 503.
            request.setblocking(False)
            try:
                request.recv(4096)
            except (BlockingIOError, OSError):
                pass
            request.settimeout(0.5)
            request.sendall(payload)
            try:
                request.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            request.setblocking(False)
            try:
                request.recv(4096)
            except (BlockingIOError, OSError):
                pass
        except OSError:
            pass
        finally:
            self.close_request(request)

    def process_request(self, request, client_address):
        if self._parent._abort_event.is_set():
            self._reject_503(request, _STOPPING_503_RESPONSE)
            return
        if not self._conn_sem.acquire(blocking=False):
            self._reject_503(request, _OVERFLOW_503_RESPONSE)
            return
        if not self._parent._register_socket(request):
            self._conn_sem.release()
            self._reject_503(request, _STOPPING_503_RESPONSE)
            return
        self._parent._handler_enter()
        t = threading.Thread(
            target=self._run_request_thread,
            args=(request, client_address),
            name="couchmix-landrop-req",
            daemon=True,
        )
        try:
            t.start()
        except BaseException:
            self._parent._handler_exit(None)
            self._parent._unregister_socket(request)
            self._conn_sem.release()
            self.shutdown_request(request)
            raise

    def _run_request_thread(self, request, client_address):
        tid = threading.get_ident()
        self._parent._handler_register_tid(tid)
        try:
            self.finish_request(request, client_address)
        except Exception:
            self.handle_error(request, client_address)
        finally:
            self._parent._unregister_socket(request)
            self.shutdown_request(request)
            self._conn_sem.release()
            self._parent._handler_exit(tid)

    def handle_error(self, request, client_address):
        # Never print tracebacks containing request paths, tokens, or secrets.
        return


class LanDropServer:
    """Session-scoped local HTTP upload & companion-auth server for Couchmix."""

    def __init__(
        self,
        staging_dir=None,
        *,
        bind_host="0.0.0.0",
        advertised_host=None,
        port=0,
        max_upload_bytes=DEFAULT_MAX_UPLOAD_BYTES,
        reserve_bytes=DEFAULT_RESERVE_BYTES,
        idle_timeout_s=DEFAULT_IDLE_TIMEOUT_S,
        pre_auth_timeout_s=PRE_AUTH_TIMEOUT_S,
        max_connections=MAX_CONCURRENT_CONNECTIONS,
        on_drop=None,
        on_change=None,
        companion_handler=None,
        mode="drop",
        context=None,
    ):
        self.staging_dir = staging_dir
        self.bind_host = bind_host
        self.advertised_host = advertised_host
        self.requested_port = port
        self.max_upload_bytes = int(max_upload_bytes)
        self.reserve_bytes = max(0, int(reserve_bytes)) if reserve_bytes is not None else 0
        self.idle_timeout_s = float(idle_timeout_s) if idle_timeout_s is not None else 0.0
        self.pre_auth_timeout_s = max(0.05, float(pre_auth_timeout_s))
        self.max_connections = max(1, int(max_connections))
        self.on_drop = on_drop
        self.on_change = on_change
        self.companion_handler = companion_handler
        self.mode = str(mode or "drop")
        self.context = dict(context) if isinstance(context, dict) else {}
        self._lock = threading.RLock()
        self._handlers_cond = threading.Condition(self._lock)
        self._sockets_lock = threading.Lock()
        self._active_sockets = set()
        self._active_handlers = 0
        self._handler_thread_ids = set()
        self._inflight_uploads = 0
        self._upload_thread_ids = set()
        self._abort_event = threading.Event()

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

    def _companion_on(self):
        """The AI account page and its API: only for Settings' one-time AI
        account QR (mode ai_auth). A plain LAN Drop serves its upload page
        and nothing else."""
        return self.companion_handler is not None and self.mode == "ai_auth"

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

    def _register_socket(self, sock):
        with self._sockets_lock:
            if self._abort_event.is_set():
                return False
            self._active_sockets.add(sock)
            return True

    def _unregister_socket(self, sock):
        with self._sockets_lock:
            self._active_sockets.discard(sock)

    def _handler_enter(self):
        with self._lock:
            self._active_handlers += 1

    def _handler_register_tid(self, tid):
        with self._lock:
            self._handler_thread_ids.add(tid)

    def _handler_exit(self, tid):
        with self._lock:
            self._active_handlers = max(0, self._active_handlers - 1)
            if tid is not None:
                self._handler_thread_ids.discard(tid)
            self._handlers_cond.notify_all()

    def _begin_upload(self):
        tid = threading.get_ident()
        with self._lock:
            if not self._active or self._stopping or self._abort_event.is_set():
                return False
            self._inflight_uploads += 1
            self._upload_thread_ids.add(tid)
            return True

    def _end_upload(self):
        tid = threading.get_ident()
        with self._lock:
            self._inflight_uploads = max(0, self._inflight_uploads - 1)
            self._upload_thread_ids.discard(tid)
            self._handlers_cond.notify_all()

    def _is_aborting(self):
        with self._lock:
            return self._stopping or self._abort_event.is_set() or not self._active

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
            self._abort_event.clear()
            self._stop_event.clear()
            self._stopped_event.clear()
            self._active_handlers = 0
            self._handler_thread_ids.clear()
            self._inflight_uploads = 0
            self._upload_thread_ids.clear()
            with self._sockets_lock:
                self._active_sockets.clear()

            handler_cls = self._make_handler()

            httpd = None
            attempts = 10 if self.requested_port == 0 else 1
            for _ in range(attempts):
                cand = _LanDropHTTPServer(
                    (self.bind_host, self.requested_port),
                    handler_cls,
                    parent=self,
                    max_connections=self.max_connections,
                )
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
            self._stop_event.wait(min(remaining, 0.25))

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
                self._abort_event.set()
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
            # Close all tracked active client sockets immediately so idle/slow
            # connections wake and unwind instead of outlasting stop().
            with self._sockets_lock:
                active_socks = list(self._active_sockets)
                self._active_sockets.clear()
            for sock in active_socks:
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
                except OSError:
                    pass
                try:
                    httpd.server_close()
                except OSError:
                    pass
            if srv_thread is not None and srv_thread is not threading.current_thread():
                srv_thread.join(timeout=2.0)

            # Wait briefly for in-flight handlers & uploads to unwind BEFORE
            # deleting staging_dir so nothing recreates or leaks it.
            cur_tid = threading.get_ident()
            deadline = time.monotonic() + 3.0
            with self._lock:
                while True:
                    other_handlers = self._active_handlers - (1 if cur_tid in self._handler_thread_ids else 0)
                    other_uploads = self._inflight_uploads - (1 if cur_tid in self._upload_thread_ids else 0)
                    if other_handlers <= 0 and other_uploads <= 0:
                        break
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    self._handlers_cond.wait(timeout=rem)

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
                "mode": self.mode,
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
        try:
            provided_b = provided.encode("utf-8")
            expected_b = expected.encode("utf-8")
            return hmac.compare_digest(provided_b, expected_b)
        except (TypeError, UnicodeEncodeError):
            return False

    def _sanitize_error_text(self, text):
        msg = str(text or "")
        if self.staging_dir and self.staging_dir in msg:
            msg = msg.replace(self.staging_dir, "<staging>")
        return msg

    def _handle_staged_files(self, staged_items):
        """Process staged uploads in the local cartridge library."""
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        if self._is_aborting():
            for _, dest, _, _ in staged_items:
                _cleanup_staged_path(dest, self.staging_dir)
            raise UploadError(503, "server_stopping", "LAN Drop session stopped before processing upload")

        batch = []
        any_ok = False
        for idx, (filename, dest, _size, _sha256) in enumerate(staged_items):
            if self._is_aborting():
                for _, rem_dest, _, _ in staged_items[idx:]:
                    _cleanup_staged_path(rem_dest, self.staging_dir)
                raise UploadError(503, "server_stopping", "LAN Drop session stopped before install")

            supported = filename.lower().endswith(".cmx")
            ident = {"filename": filename, "size": _size, "sha256": _sha256, "title": filename}
            drop = {**ident, "supported": supported, "dropped_at": now_iso,
                    "status": "accepted" if supported else "unsupported",
                    "reason": "" if supported else "Upload a Godot .cmx cartridge"}
            if supported:
                any_ok = True
                if self.on_drop is not None:
                    if self._is_aborting():
                        for _, rem_dest, _, _ in staged_items[idx:]:
                            _cleanup_staged_path(rem_dest, self.staging_dir)
                        raise UploadError(503, "server_stopping", "LAN Drop session stopped before install")
                    try:
                        cb_res = self.on_drop(dest, ident)
                        if isinstance(cb_res, dict):
                            for k in ("status", "game_id", "id", "duplicate"):
                                if k in cb_res:
                                    drop[k] = cb_res[k]
                            if cb_res.get("ok") is False:
                                drop["status"] = "error"
                                drop["reason"] = self._sanitize_error_text(
                                    cb_res.get("error") or cb_res.get("detail") or "Install failed"
                                )
                                any_ok = False
                    except Exception as e:  # noqa: BLE001
                        drop["status"] = "error"
                        drop["reason"] = self._sanitize_error_text(e)
                        any_ok = False
                if not os.path.exists(dest):
                    _cleanup_staged_path(dest, self.staging_dir)
            else:
                _cleanup_staged_path(dest, self.staging_dir)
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
            timeout = parent.pre_auth_timeout_s

            def setup(self):
                self._auth_state = {"authenticated": False}
                self._pre_auth_deadline = time.monotonic() + parent.pre_auth_timeout_s
                super().setup()
                # Wrap rfile with a total wall-clock pre-auth deadline so slowloris
                # trickling cannot reset the header timeout indefinitely.
                old_rfile = self.rfile
                raw_sock_io = self.connection.makefile("rb", 0)
                try:
                    old_rfile.close()
                except OSError:
                    pass
                self.rfile = io.BufferedReader(
                    _DeadlineRawIO(raw_sock_io, self.connection, self._pre_auth_deadline, self._auth_state),
                    buffer_size=STREAM_CHUNK,
                )

            def finish(self):
                if hasattr(self, "wfile") and self.wfile is not None and not self.wfile.closed:
                    try:
                        self.wfile.flush()
                    except OSError:
                        pass
                    try:
                        self.wfile.close()
                    except OSError:
                        pass
                if hasattr(self, "rfile") and self.rfile is not None and not self.rfile.closed:
                    try:
                        self.rfile.close()
                    except OSError:
                        pass

            def log_message(self, fmt, *args):
                # Never log paths, tokens, or credentials to stderr/stdout.
                return

            def _send_json(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.close_connection = True
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

            def _send_html(self, status, body_str):
                raw = body_str.encode("utf-8")
                self.close_connection = True
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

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
                # Valid token verified: promote socket timeout from short pre-auth budget
                # to the normal transfer timeout.
                self._auth_state["authenticated"] = True
                try:
                    self.request.settimeout(DEFAULT_SOCKET_TIMEOUT_S)
                except OSError:
                    pass
                sub = "/".join(parts[2:])
                return token, sub

            def _parse_transfer_framing(self, max_bytes):
                """Inspect Transfer-Encoding / Content-Length headers.

                Returns `(chunked: bool, content_length: int | None)`.
                Raises `UploadError` on invalid/oversized framing headers.
                """
                raw_te = self.headers.get_all("Transfer-Encoding") or []
                te_tokens = [
                    tok.strip().lower()
                    for hdr in raw_te
                    for tok in hdr.split(",")
                    if tok.strip()
                ]
                if te_tokens:
                    if te_tokens == ["chunked"]:
                        return True, None
                    raise UploadError(
                        400,
                        "unsupported_transfer_encoding",
                        "Only chunked Transfer-Encoding is supported",
                    )

                raw_cl = self.headers.get("Content-Length")
                if raw_cl is None:
                    raise UploadError(
                        411,
                        "length_required",
                        "Content-Length or Transfer-Encoding: chunked is required",
                    )
                try:
                    content_length = int(raw_cl)
                except ValueError:
                    raise UploadError(400, "bad_content_length", "Invalid Content-Length header") from None
                if content_length < 0:
                    raise UploadError(400, "bad_content_length", "Negative Content-Length header")
                if content_length > max_bytes:
                    raise UploadError(
                        413,
                        "payload_too_large",
                        f"Upload exceeds {max_bytes} bytes limit",
                    )
                return False, content_length


            def do_GET(self):
                token, sub = self._parse_route()
                if token is None:
                    return self._send_forbidden()
                if sub == "":
                    parent._touch()
                    if parent._companion_on():
                        from library import companion as _comp
                        page = _comp.render_companion_page(
                            mode=parent.mode, context=parent.context, max_upload_bytes=parent.max_upload_bytes
                        )
                    else:
                        page = _render_drop_page(parent.max_upload_bytes)
                    return self._send_html(200, page)
                if sub == "status":
                    with parent._lock:
                        payload = {
                            "ok": True,
                            "active": parent._active,
                            "mode": parent.mode,
                            "drops": [_public_drop(d) for d in parent._drops],
                        }
                    return self._send_json(200, payload)
                if sub.startswith("api/") and parent._companion_on():
                    parent._touch()
                    status_code, payload = parent.companion_handler("GET", sub[4:], b"")
                    return self._send_json(status_code, payload)
                return self._send_json(404, {"ok": False, "error": "not_found"})

            def do_POST(self):
                token, sub = self._parse_route()
                if token is None:
                    return self._send_forbidden()
                if sub.startswith("api/") and parent._companion_on():
                    parent._touch()
                    try:
                        chunked, cl = self._parse_transfer_framing(64 * 1024)
                    except UploadError as e:
                        return self._send_json(e.status, {"ok": False, "error": e.code, "detail": e.detail})
                    if chunked:
                        return self._send_json(400, {"ok": False, "error": "chunked_not_supported"})
                    body = self.rfile.read(cl) if cl and cl > 0 else b""
                    status_code, payload = parent.companion_handler("POST", sub[4:], body)
                    return self._send_json(status_code, payload)
                if sub != "upload":
                    return self._send_json(404, {"ok": False, "error": "not_found"})

                parent._touch()
                try:
                    chunked, content_length = self._parse_transfer_framing(parent.max_upload_bytes)
                except UploadError as e:
                    return self._send_json(e.status, {"ok": False, "error": e.code, "detail": e.detail})

                if not parent._begin_upload():
                    return self._send_json(
                        503,
                        {"ok": False, "error": "server_stopping", "detail": "LAN Drop session is stopping"},
                    )

                ctype = self.headers.get("Content-Type", "")
                space_checker = _SpaceChecker(
                    parent.staging_dir,
                    parent.reserve_bytes,
                    total_expected=content_length,
                    abort_event=parent._abort_event,
                )
                try:
                    # Pre-staging free-space reserve check before allocating any temp file
                    space_checker.check_now()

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
                            chunked=chunked,
                            abort_event=parent._abort_event,
                            on_progress=parent._touch,
                            space_checker=space_checker,
                        )
                    else:
                        x_filename = self.headers.get("X-Filename")
                        staged = _stream_raw_upload(
                            self.rfile,
                            content_length,
                            x_filename,
                            parent.staging_dir,
                            parent.max_upload_bytes,
                            chunked=chunked,
                            abort_event=parent._abort_event,
                            on_progress=parent._touch,
                            space_checker=space_checker,
                        )

                    result = parent._handle_staged_files(staged)
                except UploadError as e:
                    return self._send_json(e.status, {"ok": False, "error": e.code, "detail": e.detail})
                except (socket.timeout, TimeoutError):
                    return self._send_json(408, {"ok": False, "error": "timeout", "detail": "Upload timed out"})
                except OSError:
                    if parent._abort_event.is_set():
                        return self._send_json(
                            503,
                            {"ok": False, "error": "server_stopping", "detail": "LAN Drop session stopped"},
                        )
                    return self._send_json(
                        500,
                        {"ok": False, "error": "io_error", "detail": "Upload failed due to an I/O error"},
                    )
                finally:
                    parent._end_upload()

                return self._send_json(200, result)

        return Handler
