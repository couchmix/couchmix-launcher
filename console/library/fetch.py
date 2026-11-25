#!/usr/bin/env python3
"""couchmix_fetch: download one cart, validate it, install it.

The supervisor runs one of these per download, in a systemd scope with a low
CPU weight and a memory cap, and reads its stdout: one JSON object per line.

  {"state": "connecting"}
  {"state": "downloading", "got": N, "total": N|null, "rate": bytes/s}   <= ~4/s
  {"state": "verifying", "got": N, "total": N, "checked": N, "to_check": N}   <= ~4/s
  {"state": "installed", "size", "sha256", "etag", "last_modified", "final_url", "redirects",
   "insecure" (any hop was plain http), "validation"}
  {"state": "failed"|"interrupted", "error": {"kind", "retryable", "detail", ...}, "got", "total"}
  {"state": "cancelled", "got", "total"}

The last line is the outcome; the exit code says the same thing (0
installed, 1 failed, 2 interrupted, 3 cancelled), for when the supervisor
only gets the exit code.

Files: downloads/<id>.part is the download so far and downloads/<id>.json
what's needed to resume it (the URL, the validator, the total). The part is
validated where it is, then unpacked (validate.extract) to
library/<id>/root.part, fsynced, and renamed to library/<id>/root. Then
library/<id>/installed.json says what the tree is (the archive's size and
SHA-256, where it came from, its validation), and the part and its sidecar
are deleted. So the library never holds a tree that's half written or
wasn't validated: root with installed.json is an install; a root.part, or
a root without installed.json, is a worker that died part way, which the
next worker or the supervisor deletes. A supervisor that adopts an install
after a crash reads installed.json, not the tree. library/<id>/ must
already exist: the supervisor makes it when the game is added, and a game
removed mid-download has no directory to install into.

A big cart (--precheck-from) from a server that takes Range requests is
checked before its body comes: validate's quick check, reading only the
archive's directory, its manifest and the program's ELF header, program
headers and dynamic section from the server (precheck). A refusal on the
cart's own rules (an x86 or static program, a runtime this console
doesn't have, a file over its cap, ...) then comes before hours of
downloading, not after. Damage is left to verify, which reads the real
file.

Verifying is a pass over the whole file (two for a resumed download, whose
hash starts there), then the unpacking, counted as one more: on the Pi's
SD card ~90 MiB/s a pass, so minutes for a big cart. It reports how far
it's got as checked of to_check (bytes of the archive), and the stall
deadline doesn't apply to it. Unpacking needs the tree's size (and a
block a file) plus --reserve free on the library's disk, or it's
no_space, the part kept to resume from once there's room. --caps are the validator's caps
(validate.CAPS, with the supervisor's --max-cart-bytes as cart_bytes).
While a game is in front (--front-flag exists: the supervisor keeps it
in its runtime directory) its reads are paced to --slow-rate: at full
speed it made a game's own small reads from the card ~6x slower, enough to
miss the heartbeat on a level's assets.

Every hop is http or https, at most 5 redirects. Resume always asks the
original URL again, with Range and If-Range (a strong ETag, else
Last-Modified, else no resume). A whole-download stall deadline is kept by
a watchdog thread, which also covers DNS lookups, where socket timeouts
don't apply. Cancel is SIGTERM; the part is left where it is, to resume
from (Discard download, the supervisor's discard_download, gives the space
back).

Free space: the size still to come plus --reserve must be free once the
server says the size, and the reserve all along. Short of that it's
no_space, with need and free in the error. A part already there stays when
the server's answer is what didn't fit (making room and resuming is
cheaper than starting over); a disk that filled up mid-download loses it.

  fetch.py --url URL --id ID --library DIR --downloads DIR [options]
"""

import argparse
import collections
import errno
import fcntl
import hashlib
import http.client
import io
import ipaddress
import json
import os
import posixpath
import re
import shlex
import shutil
import signal
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import itch_archive, urls, validate  # noqa: E402

_CANONICAL_URI_RE = re.compile(
    r"^(?:(?:hh|tic80|portmaster|landrop|gog)://[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
    r"|chiaki://[A-Za-z0-9][A-Za-z0-9._-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,63})?"
    r"|cloud://(?:xcloud|gfn)/[A-Za-z0-9][A-Za-z0-9._-]{0,127})$"
)
_MD_DOC_NAME_RE = re.compile(
    r"(^|[^a-z0-9])(readme|changelog|changes|license|licence|manual|credits|notes|guide|faq|todo|contributing|history|notice)([^a-z0-9]|$)",
    re.I,
)
_DREAMCAST_HINT_RE = re.compile(r"(^|[^a-z0-9])(dreamcast|dc|gdi)([^a-z0-9]|$)", re.I)
_SWF_MAGICS = (b"FWS", b"CWS", b"ZWS")
_CATALOG_SOURCE_KINDS = frozenset(("homebrew_hub", "tic80_surf", "portmaster", "gog"))


def is_canonical_uri(value):
    """Return True if value is a canonical non-HTTP identity URI."""
    if not isinstance(value, str) or ".." in value:
        return False
    return urls.is_itch_uri(value) or _CANONICAL_URI_RE.fullmatch(value) is not None

MiB = 1 << 20
USER_AGENT = "Couchmix-console/0.3 (+couchmix_fetch)"
MAX_REDIRECTS = 5
CHUNK = 64 * 1024
# Every 4 MiB: check free space, and push what's written to the disk. On
# the Pi's SD card (ext4, data=ordered), a save's fsync waits for every
# dirty page of the download; unsynced, saves took up to 25 s while a
# download wrote, and at most 0.4 s with a sync every 4 MiB.
SPACE_CHECK_EVERY = 4 * MiB
SYNC_EVERY = 4 * MiB
BLOCK = 4096  # the card's block: what an unpacked file takes at least
fdatasync = getattr(os, "fdatasync", os.fsync)  # macOS has no fdatasync

EXIT = {"installed": 0, "bridged_ready": 0, "failed": 1, "interrupted": 2, "cancelled": 3}

# Whether pressing Retry might help. The launcher offers Retry for every
# error; this decides the wording.
RETRYABLE = {
    "offline": True, "host_not_found": True, "publisher_unavailable": True,
    "not_found": False, "access_denied": False, "secure_connection_failed": False,
    "too_many_redirects": False, "not_a_cart": False, "too_large": False,
    "no_space": True, "interrupted": True, "invalid_cart": False,
}

# Errors after which the part is worthless or in the way.
DISCARD_PART = {"not_a_cart", "too_large", "invalid_cart", "no_space"}

# The precheck (Fetch.precheck): carts from this size on, when the server
# takes Range requests. It reads at most PRECHECK_MAX in PRECHECK_REQUESTS
# requests (the directory is at most validate.CAPS' 64 MiB; a cart's is a
# few MiB), else the cart is just downloaded.
PRECHECK_FROM = 32 * MiB
PRECHECK_MAX = 96 * MiB
PRECHECK_REQUESTS = 64
PRECHECK_BLOCK = 256 * 1024
# What the precheck refuses a cart for: its own rules. Not damage
# (zip_damaged, manifest_damaged, which also means a manifest that isn't
# JSON): a server whose ranges and whole body differ is the one way to see
# that before the download, and verify decides it on the file itself.
PRECHECK_REFUSES = {
    "too_large", "file_too_large", "zip_ambiguous", "zip_unsupported", "bad_tree", "format_unsupported",
    "runtime_unsupported", "bad_exec", "bad_env", "save_too_large", "bad_elf", "static_binary", "no_present",
}

# Verifying's pace while a game is in front (--slow-rate's default): see
# docs/MILESTONE_003.md, measured on the Pi. Whether one is, is looked at
# this often (seconds).
SLOW_RATE = 8 * MiB
PACE_LOOK = 0.25


class Fail(Exception):
    def __init__(self, kind, detail, keep_part=False, **extra):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.keep_part = keep_part  # a kind in DISCARD_PART, but this part stays
        self.extra = extra


class Cancelled(BaseException):
    """Raised by the SIGTERM handler, wherever the main thread is. Not an
    Exception, so no "except Exception" on the way out swallows it: the
    validator's would turn a cancel during verifying into a damaged cart."""


class Restart(Exception):
    """The server's copy changed or it ignored our Range: start over."""


class PrecheckSkipped(BaseException):
    """The precheck can't go on (the server didn't answer a range as asked,
    a network error, more to read than it's worth): the download goes ahead
    and verify does the checking. Not an Exception, so validate() doesn't
    take it for a damaged cart."""


class RedirectRefused(urllib.error.URLError):
    pass


def _private_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _private_ip(ip.ipv4_mapped)
    return (
        not ip.is_global
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


def check_peer_ip(addr, host, allow_private=False):
    if allow_private:
        return
    try:
        ip = ipaddress.ip_address(str(addr).split("%", 1)[0])
    except ValueError:
        raise Fail("access_denied", f"refused invalid address {addr!r} for {host}") from None
    if _private_ip(ip):
        raise Fail("access_denied", f"refused non-public address {addr} for {host}")


def _connect_checked(host, port, timeout, source_address=None, allow_private=False):
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError("getaddrinfo returned an empty result")
    for _, _, _, _, sockaddr in infos:
        check_peer_ip(sockaddr[0], host, allow_private=allow_private)
    err = None
    for af, socktype, proto, _, sockaddr in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as e:
            err = e
            if sock is not None:
                sock.close()
    if err is not None:
        raise err
    raise OSError("unable to connect")


class SafeHTTPConnection(http.client.HTTPConnection):
    allow_private = False

    def connect(self):
        self.sock = _connect_checked(self.host, self.port, self.timeout,
                                     self.source_address, self.allow_private)
        if self._tunnel_host:
            self._tunnel()


class SafeHTTPSConnection(http.client.HTTPSConnection):
    allow_private = False

    def connect(self):
        sock = _connect_checked(self.host, self.port, self.timeout,
                                self.source_address, self.allow_private)
        try:
            if self._tunnel_host:
                self.sock = sock
                self._tunnel()
                server_hostname = self._tunnel_host
            else:
                server_hostname = self.host
            self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)
        except BaseException:
            sock.close()
            raise


class SafeHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, allow_private=False):
        super().__init__()
        self.allow_private = allow_private

    def http_open(self, req):
        return self.do_open(self._conn, req)

    def _conn(self, host, **kwargs):
        c = SafeHTTPConnection(host, **kwargs)
        c.allow_private = self.allow_private
        return c


class SafeHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context, allow_private=False):
        super().__init__(context=context)
        self.allow_private = allow_private

    def https_open(self, req):
        kw = {"context": self._context}
        if hasattr(self, "_check_hostname"):
            kw["check_hostname"] = self._check_hostname
        return self.do_open(self._conn, req, **kw)

    def _conn(self, host, **kwargs):
        c = SafeHTTPSConnection(host, **kwargs)
        c.allow_private = self.allow_private
        return c


class Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, log):
        super().__init__()
        self.log = log

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise RedirectRefused(f"redirected to a {scheme}: address ({newurl}); only http and https are followed")
        try:
            urls.normalize(newurl)
        except urls.BadURL as e:
            raise Fail("access_denied", f"refused redirect to {newurl}: {e.detail}") from None
        self.log.append(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # Strip Authorization and Cookie headers on cross-host/scheme/port
            # redirects (verified live: itch.io 302 -> Cloudflare R2 returns
            # 400 Missing x-amz-content-sha256 if Bearer auth is forwarded).
            old_u = urllib.parse.urlsplit(req.full_url)
            new_u = urllib.parse.urlsplit(new.full_url)
            if (old_u.scheme.lower(), (old_u.hostname or "").lower(), old_u.port) != (
                new_u.scheme.lower(), (new_u.hostname or "").lower(), new_u.port
            ):
                for hdr in list(new.headers):
                    if hdr.lower() in ("authorization", "cookie"):
                        new.remove_header(hdr)
                for hdr in list(new.unredirected_hdrs):
                    if hdr.lower() in ("authorization", "cookie"):
                        new.unredirected_hdrs.pop(hdr, None)
            # urllib reads the whole redirect body (fp.read()) before it
            # follows the redirect: a 302 with an endless body would be read
            # into memory until the cap killed us. Closed, it reads as empty.
            fp.close()
        return new


def build_opener(hops, allow_private=False):
    """http and https only (urlopen's default opener also reads file:// and
    ftp://), no proxies, our own redirect limit."""
    o = urllib.request.OpenerDirector()
    for h in (urllib.request.UnknownHandler(), SafeHTTPHandler(allow_private=allow_private),
              SafeHTTPSHandler(context=ssl.create_default_context(), allow_private=allow_private),
              Redirects(hops), urllib.request.HTTPDefaultErrorHandler(),
              urllib.request.HTTPErrorProcessor()):
        o.add_handler(h)
    return o


# ─── output ───────────────────────────────────────────────────────────────

_out_lock = threading.Lock()
_finished = False


def _write(line):
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except OSError:
        pass  # the supervisor went away; the next one cleans up after us


def emit(**msg):
    with _out_lock:
        if not _finished:
            _write(json.dumps(msg) + "\n")


def finish(state, **msg):
    """Print the outcome line, once, whichever thread gets here first."""
    global _finished
    with _out_lock:
        if _finished:
            return False
        _write(json.dumps({"state": state, **msg}) + "\n")
        _finished = True
        return True


def error_dict(kind, detail, **extra):
    return {"kind": kind, "retryable": RETRYABLE[kind], "detail": detail, **extra}


# ─── classification ───────────────────────────────────────────────────────

def classify_http(code, headers, host, hops=0):
    if code in (401, 403, 451):
        return Fail("access_denied", f"{host} refused access (HTTP {code})")
    if code in (404, 410):
        return Fail("not_found", f"nothing at this address on {host} (HTTP {code})")
    if code == 429 or code >= 500:
        extra = {}
        ra = headers.get("Retry-After") if headers else None
        if ra and ra.strip().isdigit():
            extra["retry_after"] = int(ra.strip())
        what = "is rate limiting downloads" if code == 429 else "had an error"
        return Fail("publisher_unavailable", f"{host} {what} (HTTP {code})", **extra)
    if 300 <= code < 400:
        if hops >= MAX_REDIRECTS:
            return Fail("too_many_redirects", f"more than {MAX_REDIRECTS} redirects, the last from {host}")
        return Fail("too_many_redirects", f"{host} sent a redirect that can't be followed (HTTP {code})")
    return Fail("not_found", f"{host} didn't serve the file (HTTP {code})")


def classify_os(e, host, in_body):
    """A network-level error. Mid-body, everything but a full disk is just
    an interrupted download that can be resumed."""
    if isinstance(e, OSError) and e.errno == errno.ENOSPC:
        return Fail("no_space", "the disk filled up during the download")
    if in_body:
        if isinstance(e, (TimeoutError, socket.timeout)):
            return Fail("interrupted", f"{host} stopped sending data")
        return Fail("interrupted", f"the connection to {host} broke ({describe(e)})")
    if isinstance(e, socket.gaierror):
        if e.errno in (socket.EAI_NONAME, getattr(socket, "EAI_NODATA", -5)):
            return Fail("host_not_found", f"there's no host called {host}")
        return Fail("offline", f"couldn't look up {host} ({describe(e)})")
    if isinstance(e, ssl.SSLCertVerificationError):
        extra = {}
        if e.verify_code in (9, 10):  # not yet valid, expired
            extra["hint"] = "check_clock"
        return Fail("secure_connection_failed", f"{host}'s certificate isn't valid ({e.verify_message})", **extra)
    if isinstance(e, ssl.SSLError):
        return Fail("secure_connection_failed", f"the secure connection to {host} failed ({e.reason or e})")
    if isinstance(e, RedirectRefused):
        return Fail("too_many_redirects", str(e.reason))
    if isinstance(e, OSError) and e.errno in (errno.ENETUNREACH, errno.ENETDOWN):
        return Fail("offline", f"no network route to {host}")
    if isinstance(e, (TimeoutError, socket.timeout)):
        return Fail("publisher_unavailable", f"{host} didn't answer in time")
    if isinstance(e, ConnectionRefusedError):
        return Fail("publisher_unavailable", f"{host} refused the connection")
    if isinstance(e, (http.client.HTTPException, ConnectionError, OSError)):
        return Fail("publisher_unavailable", f"{host} closed the connection ({describe(e)})")
    return Fail("publisher_unavailable", f"{host}: {describe(e)}")


def describe(e):
    s = str(e) or type(e).__name__
    return s if len(s) < 200 else s[:200] + "..."


# ─── disk ─────────────────────────────────────────────────────────────────

def free_bytes(path):
    st = os.statvfs(path)
    return st.f_bavail * st.f_frsize


def fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path, obj, sync=False):
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(obj, f)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp, path)


def unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


# ─── the cart on its server, for the precheck ─────────────────────────────

class RangeSource:
    """What validate() reads a cart from (as validate._File): here, the
    server, a range at a time, each kept. Reads start at PRECHECK_BLOCK
    and double, so a directory of many MiB is a few requests."""

    def __init__(self, fx, size, validator):
        self.fx, self.size, self.validator = fx, size, validator
        self.spans = []  # (start, bytes), as fetched
        self.fetched = 0
        self.requests = 0
        self.ahead = PRECHECK_BLOCK

    def open(self):
        return RangeFile(self)

    def for_zipfile(self):
        return RangeFile(self)

    def read_at(self, pos, n):
        out = bytearray()
        while n > 0 and pos < self.size:
            span = next(((s, d) for s, d in self.spans if s <= pos < s + len(d)), None)
            if span is None:
                later = min((s for s, _ in self.spans if s > pos), default=self.size)
                end = min(self.size, pos + max(n, self.ahead), later)
                self.ahead = min(self.ahead * 2, 16 * MiB)
                span = (pos, self.fetch(pos, end))
                self.spans.append(span)
            s, d = span
            k = min(n, s + len(d) - pos)
            out += d[pos - s:pos - s + k]
            pos += k
            n -= k
        return bytes(out)

    def fetch(self, start, end):
        self.requests += 1
        if self.requests > PRECHECK_REQUESTS or self.fetched + end - start > PRECHECK_MAX:
            raise PrecheckSkipped(f"it would take more than {PRECHECK_REQUESTS} requests "
                                  f"or {validate.mib(PRECHECK_MAX)}")
        data = self.fx.fetch_range(start, end, self.validator, self.size)
        self.fetched += len(data)
        return data


class RangeFile(io.RawIOBase):
    """A seekable file over a RangeSource, for zipfile."""

    def __init__(self, src):
        super().__init__()
        self.src = src
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.src.size}[whence]
        if base + off < 0:
            raise OSError(errno.EINVAL, "a seek before the start")
        self.pos = base + off
        return self.pos

    def readinto(self, b):
        data = self.src.read_at(self.pos, len(b))
        b[:len(data)] = data
        self.pos += len(data)
        return len(data)


def content_range(value):
    """(start, end, total) from a Content-Range header, or None."""
    try:
        unit, _, rng = (value or "").strip().partition(" ")
        span, _, tot = rng.partition("/")
        a, _, b = span.partition("-")
        return (int(a), int(b), int(tot)) if unit == "bytes" else None
    except ValueError:
        return None


# ─── the download ─────────────────────────────────────────────────────────

class Fetch:
    def __init__(self, a, job=None):
        self.a = a
        self.job = job if isinstance(job, dict) else {}
        self.identity_url = self.job.get("identity_url") or a.url
        self.url = self.job.get("download_url") or a.url
        self.extra_headers = dict(self.job.get("headers") or {})
        self.source = dict(self.job.get("source") or {})
        self.game_meta = dict(self.job.get("game_meta") or {})
        self.source_kind = str(self.source.get("kind") or "url")
        self.is_itch = self.source_kind == "itch"
        self.is_catalog_job = self.source_kind in _CATALOG_SOURCE_KINDS
        self.is_gog_bridge = bool(self.job.get("gog_bridge"))
        self.is_wrapped_job = (not self.is_gog_bridge) and (
            self.is_itch or self.is_catalog_job or bool(self.job.get("wrap"))
        )
        self.allow_web = bool(self.job.get("allow_web", False))
        self.update = bool(self.job.get("update", False))
        self.host = urllib.parse.urlsplit(self.url).hostname or "?"
        self.part = os.path.join(a.downloads, a.id + ".part")
        self.side = os.path.join(a.downloads, a.id + ".json")
        self.dest_dir = os.path.join(a.library, a.id)
        self.root = os.path.join(self.dest_dir, "root")
        self.root_part = os.path.join(self.dest_dir, "root.part")
        self.installed = os.path.join(self.dest_dir, "installed.json")
        self.caps = {**validate.CAPS, **(getattr(a, "caps", None) or {})}
        if getattr(a, "max_bytes", None) is not None:
            self.caps["cart_bytes"] = a.max_bytes
        self.max_bytes = self.caps["cart_bytes"]
        self.got = 0
        self.total = None
        self.last_check = 0.0
        # resolving, connecting, body, verifying, committing: what the
        # watchdog blames a stall on, and whether it should watch at all.
        self.phase = "resolving"
        self.committing = False
        self.reporting = False
        self.last_progress = time.monotonic()
        self.samples = collections.deque()
        self.last_emit = 0.0
        self.etag = self.last_modified = None
        self.final_url = self.url
        self.hops = []
        self.prior_hops = []
        self.prior_insecure = False
        self.allow_private = bool(getattr(a, "allow_private", False))
        self.prechecked = False
        # Verifying's pace: whether a game is in front (--front-flag), looked
        # at every PACE_LOOK s, and pace_mark (when, bytes read) as pacing began.
        self.slow = False
        self.slow_seen = None
        self.pace_mark = None

    def _safe_url(self, u):
        return urls.redact_url(u) if self.source_kind in ("itch", "gog") else u

    def _safe_hops(self):
        return [self._safe_url(u) for u in self.hops]

    # progress, the stall clock and the rate all hang off this
    def progress(self, force=False):
        now = time.monotonic()
        self.last_progress = now
        self.samples.append((now, self.got))
        while self.samples and now - self.samples[0][0] > 3.0:
            self.samples.popleft()
        if force or now - self.last_emit >= self.a.progress_every:
            self.last_emit = now
            t0, g0 = self.samples[0]
            rate = int((self.got - g0) / (now - t0)) if now > t0 else 0
            emit(state="downloading", got=self.got, total=self.total, rate=rate)

    def load_sidecar(self):
        try:
            with open(self.side) as f:
                sc = json.load(f)
            return sc if isinstance(sc, dict) else None
        except (OSError, ValueError, RecursionError):
            return None

    def discard(self):
        unlink(self.part)
        unlink(self.side)

    def check_space(self, more=None):
        """Room for `more` bytes plus the reserve (the reserve alone while
        the size isn't known), or no_space. Nothing new has been written
        yet, so a part from before stays: room can be made and the download
        resumed."""
        free = free_bytes(self.a.downloads)
        mib = validate.mib
        if more is None:
            if free < self.a.reserve:
                raise Fail("no_space", f"{mib(free)} is free, under the {mib(self.a.reserve)} kept free",
                           keep_part=True, free=free)
        elif free < more + self.a.reserve:
            raise Fail("no_space", f"needs {mib(more)} more and {mib(self.a.reserve)} kept free; {mib(free)} is free",
                       keep_part=True, free=free, need=more + self.a.reserve)

    def current_host(self):
        return urllib.parse.urlsplit(self.hops[-1]).hostname if self.hops else self.host

    def resolve(self):
        """Look the host up before urllib does, so a failure or a hung DNS
        server is reported as what it is. The watchdog covers the hang."""
        self.phase = "resolving"
        u = urllib.parse.urlsplit(self.url)
        try:
            infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80),
                                       0, socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise classify_os(e, self.host, False) from None
        for _, _, _, _, sockaddr in infos:
            check_peer_ip(sockaddr[0], self.host, allow_private=self.allow_private)

    def request(self, have, sc):
        self.phase = "connecting"
        self.last_progress = time.monotonic()
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Accept": "*/*"}
        headers.update(self.extra_headers)
        if have:
            headers["Range"] = f"bytes={have}-"
            headers["If-Range"] = sc.get("etag") or sc["last_modified"]
        req = urllib.request.Request(self.url, headers=headers)
        self.hops.clear()
        try:
            return build_opener(self.hops, allow_private=self.allow_private).open(req, timeout=self.a.stall)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                return e
            if self.is_itch and e.code in (400, 403, 404, 410, 451):
                try:
                    raw = e.read(1024).decode("utf-8", "replace")
                except OSError:
                    raw = ""
                low = raw.lower()
                if "suspend" in low or "quarantine" in low or "unavailable" in low:
                    raise Fail("not_found", "this upload is currently unavailable on itch.io") from None
            raise classify_http(e.code, e.headers, self.current_host(), len(self.hops)) from None
        except RedirectRefused as e:
            raise classify_os(e, self.current_host(), False) from None
        except urllib.error.URLError as e:
            reason = e.reason if isinstance(e.reason, BaseException) else e
            raise classify_os(reason, self.current_host(), False) from None
        except (OSError, http.client.HTTPException) as e:
            raise classify_os(e, self.current_host(), False) from None

    def fetch_range(self, start, end, validator, size):
        """Bytes start to end of the cart, for the precheck: a 206 with
        exactly that range of a file of size, or PrecheckSkipped. Always the
        original URL (as a resume asks), with If-Range, so a file changed
        meanwhile answers 200 and isn't mixed in."""
        self.last_progress = time.monotonic()
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Accept": "*/*",
                   "Range": f"bytes={start}-{end - 1}", "If-Range": validator}
        headers.update(self.extra_headers)
        req = urllib.request.Request(self.url, headers=headers)
        try:
            resp = build_opener([], allow_private=self.allow_private).open(req, timeout=self.a.stall)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            raise PrecheckSkipped(f"a range request failed ({describe(e)})") from None
        data = bytearray()
        try:
            code = getattr(resp, "status", None) or resp.getcode()
            cr = resp.headers.get("Content-Range")
            if code != 206 or content_range(cr) != (start, end - 1, size):
                raise PrecheckSkipped(f"asked for bytes {start}-{end - 1}/{size}, got HTTP {code} ({cr})")
            while len(data) < end - start:
                chunk = resp.read1(min(CHUNK, end - start - len(data)))
                if not chunk:
                    break
                data += chunk
                self.last_progress = time.monotonic()
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise PrecheckSkipped(f"a range broke off ({describe(e)})") from None
        finally:
            resp.close()
        if len(data) != end - start:
            raise PrecheckSkipped(f"bytes {start}-{end - 1} came {len(data)} long")
        return bytes(data)

    def precheck(self):
        """validate's quick check of the cart before its body comes, read
        from the server a range at a time (RangeSource): the directory, the
        manifest and the program up to its dynamic section, a few requests
        (a deflated program is inflated from its start). A refusal
        on the cart's own rules (PRECHECK_REFUSES) fails the download now,
        not after hours of it. Anything else, the server not answering a
        range as asked included, and the download goes ahead."""
        src = RangeSource(self, self.total, self.etag or self.last_modified)
        t0 = time.monotonic()
        try:
            res = validate.validate(None, url=self.url, caps=self.caps, full=False, source=src)
        except PrecheckSkipped as e:
            print(f"precheck skipped after {src.requests} requests: {e}", file=sys.stderr, flush=True)
            return
        print(f"precheck: {res['reason'] or 'ok'} in {time.monotonic() - t0:.2f} s, {src.requests} requests, "
              f"{src.fetched} bytes", file=sys.stderr, flush=True)
        if not res["ok"] and res["reason"] in PRECHECK_REFUSES:
            raise Fail("invalid_cart", res["detail"], reason=res["reason"], validation=res)

    def run(self):
        os.makedirs(self.a.downloads, exist_ok=True)
        if not os.path.isdir(self.dest_dir):
            raise Fail("interrupted", "the game was removed from the library during the download")
        # One worker per game, whatever the supervisor thinks: a worker
        # orphaned by a supervisor crash and not reaped would otherwise write
        # the same part. The lock is on the game's directory, so there's no
        # lock file to clean up, and the kernel drops it when we die.
        self.lock_fd = os.open(self.dest_dir, os.O_RDONLY)
        try:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fail("interrupted", "another download of this game is still running; "
                                          "try again in a moment") from None
            # A worker killed while writing the sidecar leaves its temp file,
            # and one killed while unpacking or installing its tree.
            for f in os.listdir(self.a.downloads):
                if f.startswith(self.a.id + ".json.tmp-"):
                    unlink(os.path.join(self.a.downloads, f))
            for f in os.listdir(self.dest_dir):
                if f.startswith("installed.json.tmp-"):
                    unlink(os.path.join(self.dest_dir, f))
            if os.path.lexists(self.root_part):
                shutil.rmtree(self.root_part)
            emit(state="connecting")
            self.check_space()
            self.resolve()

            sc = self.load_sidecar()
            have = os.path.getsize(self.part) if os.path.exists(self.part) else 0
            expected_side_url = self.identity_url if self.is_wrapped_job else self.url
            if have and not (sc and sc.get("url") == expected_side_url and (sc.get("etag") or sc.get("last_modified"))):
                self.discard()  # can't resume safely without a validator
                have, sc = 0, None
            if have and self.is_itch and sc.get("upload_id") != self.source.get("upload_id"):
                self.discard()  # a different upload of the same game has a different byte stream
                have, sc = 0, None
            if have and sc.get("total") is not None and have > sc["total"]:
                self.discard()
                have, sc = 0, None

            for attempt in range(2):
                try:
                    return self.transfer(have, sc)
                except Restart:
                    if attempt:
                        raise Fail("interrupted", f"{self.host} keeps changing the file; try again") from None
                    self.discard()
                    self.prior_hops = []
                    self.prior_insecure = False
                    have, sc = 0, None
        finally:
            os.close(self.lock_fd)

    def restore_sidecar_hops(self, sc):
        prior = sc.get("redirects")
        prior_hops = [u for u in prior if isinstance(u, str)] if isinstance(prior, list) else []
        self.prior_insecure = bool(sc.get("insecure"))
        self.prior_hops = list(prior_hops)
        if not self.hops:
            self.hops = list(prior_hops)
        else:
            cur_safe = {self._safe_url(u) for u in self.hops}
            self.hops = [u for u in prior_hops if self._safe_url(u) not in cur_safe] + list(self.hops)
        if self.final_url == self.url and isinstance(sc.get("final_url"), str) and sc["final_url"]:
            self.final_url = sc["final_url"]

    def write_sidecar(self, started=None):
        write_json_atomic(self.side, {
            "url": self.identity_url if self.is_wrapped_job else self.url,
            **({"upload_id": self.source.get("upload_id")} if self.is_itch else {}),
            "etag": self.etag,
            "last_modified": self.last_modified,
            "total": self.total,
            "final_url": self._safe_url(self.final_url),
            "redirects": self._safe_hops(),
            "insecure": self.insecure(),
            "started": started if isinstance(started, (int, float)) else time.time(),
        })

    def transfer(self, have, sc):
        resp = self.request(have, sc)
        self.final_url = getattr(resp, "url", None) or resp.geturl() or self.url
        host = urllib.parse.urlsplit(self.final_url).hostname or self.host
        code = getattr(resp, "status", None) or resp.getcode()
        h = resp.headers
        etag = h.get("ETag")
        strong = etag if etag and not etag.startswith("W/") else None
        last_mod = h.get("Last-Modified")

        if code == 416:
            resp.close()
            # Asked for bytes past the end: either we already have it all or
            # the file shrank. The sidecar's total says which.
            if have and sc and sc.get("total") == have:
                self.total, self.got = have, have
                self.etag, self.last_modified = sc.get("etag"), sc.get("last_modified")
                self.restore_sidecar_hops(sc)
                return self.verify(None)
            raise Restart()

        if code == 206:
            if not have:
                resp.close()
                raise Restart()  # a range we didn't ask for
            cr = h.get("Content-Range", "")
            try:
                unit, _, rng = cr.partition(" ")
                span, _, tot = rng.partition("/")
                start = int(span.split("-")[0])
                total = int(tot)
            except ValueError:
                resp.close()
                raise Restart() from None
            # A server that ignores If-Range would splice two versions of the
            # file together: check the validator on the 206 as well.
            if (unit != "bytes" or start != have or (sc.get("total") is not None and total != sc["total"])
                    or (sc.get("etag") and strong and strong != sc["etag"])
                    or (not sc.get("etag") and last_mod and last_mod != sc.get("last_modified"))):
                resp.close()
                raise Restart()
            self.total = total
            self.etag, self.last_modified = sc.get("etag"), sc.get("last_modified")
            self.restore_sidecar_hops(sc)
        elif code == 200:
            if have:
                self.discard()  # the server sent it all again (If-Range said it changed)
                self.prior_hops = []
                self.prior_insecure = False
                have = 0
            cl = h.get("Content-Length")
            self.total = int(cl) if cl and cl.strip().isdigit() else None
            self.etag, self.last_modified = strong, last_mod
        else:
            resp.close()
            raise classify_http(code, h, host)

        if self.total is not None and self.total > self.max_bytes:
            resp.close()
            raise Fail("too_large", f"the cartridge is {validate.mib(self.total)}; the limit is {validate.mib(self.max_bytes)}",
                       size=self.total)
        self.check_space((self.total - have) if self.total is not None else None)

        if (code == 200 and not self.prechecked and not self.is_wrapped_job and not self.is_gog_bridge
                and self.total is not None and self.total >= self.a.precheck_from
                and (self.etag or self.last_modified)
                and "bytes" in (h.get("Accept-Ranges") or "").lower()):
            # A big cart: checked from the server before its body comes,
            # then asked for again (this answer's body is left unread).
            resp.close()
            self.prechecked = True
            self.precheck()
            return self.transfer(0, None)

        if not have:
            self.write_sidecar()
        elif sc and (self._safe_hops() != sc.get("redirects") or self.insecure() != bool(sc.get("insecure"))
                     or self._safe_url(self.final_url) != sc.get("final_url")):
            self.write_sidecar(started=sc.get("started"))
        # A resumed download is hashed whole at verify instead: hashing the
        # part here, with the server's answer waiting and nothing for the
        # stall deadline to see, took longer than the deadline from ~2.7 GiB
        # on the Pi, and every retry started over.
        hasher = None if have else hashlib.sha256()
        ctype = (h.get("Content-Type") or "").lower()
        return self.body(resp, have, hasher, ctype)

    def body(self, resp, have, hasher, ctype):
        self.got = have
        self.phase = "body"
        self.progress(force=True)
        sniff = b"" if not have else None
        since_space = since_sync = 0
        # Unbuffered: if the watchdog has to exit the process, what's on
        # disk is exactly what was written, a clean prefix to resume from.
        with open(self.part, "ab" if have else "wb", buffering=0) as f:
            try:
                while True:
                    chunk = resp.read1(CHUNK)  # whatever has arrived: a stall loses nothing
                    if not chunk:
                        break
                    if sniff is not None:
                        sniff += chunk
                        if len(sniff) >= 4:
                            self.sniff(sniff, ctype)
                            sniff = None
                    if self.got + len(chunk) > self.max_bytes:
                        raise Fail("too_large", f"the cartridge is over the {validate.mib(self.max_bytes)} limit")
                    if self.total is not None and self.got + len(chunk) > self.total:
                        # More than the Content-Range total said (a chunked
                        # 206): whatever this is, it isn't that file.
                        raise Restart()
                    f.write(chunk)
                    if hasher:
                        hasher.update(chunk)
                    self.got += len(chunk)
                    since_space += len(chunk)
                    since_sync += len(chunk)
                    if since_sync >= SYNC_EVERY:
                        since_sync = 0
                        fdatasync(f.fileno())
                    if since_space >= SPACE_CHECK_EVERY:
                        since_space = 0
                        free = free_bytes(self.a.downloads)
                        if free < self.a.reserve:
                            extra = {"need": self.total - self.got + self.a.reserve} if self.total else {}
                            raise Fail("no_space", f"the disk filled up: {validate.mib(free)} is free, and "
                                                   f"{validate.mib(self.a.reserve)} is kept free", free=free, **extra)
                    self.progress()
            except (Fail, Cancelled):
                raise
            except (OSError, http.client.HTTPException, ValueError) as e:
                raise classify_os(e, self.host, True) from None
            finally:
                resp.close()
            if sniff is not None:
                self.sniff(sniff, ctype)  # fewer than 4 bytes in all
            if self.total is not None and self.got < self.total:
                raise Fail("interrupted", f"the connection closed after {self.got} of {self.total} bytes")
            self.progress(force=True)
            os.fsync(f.fileno())
        if self.total is None:
            self.total = self.got
        return self.verify(hasher.hexdigest() if hasher else None)

    def sniff(self, head, ctype):
        if self.is_wrapped_job or self.is_gog_bridge:
            # Non-.cmx uploads (raw ROMs, .tic, .swf, .pck, PortMaster zips, GOG installers) don't always
            # start with PK\x03\x04; still reject HTML error pages immediately.
            if "html" in ctype or head.lstrip()[:1] == b"<":
                raise Fail("not_a_cart", "this address is a web page, not a game upload", hint="web_page")
            return
        if head[:4] == validate.ZIP_MAGIC:
            return
        if "html" in ctype or head.lstrip()[:1] == b"<":
            raise Fail("not_a_cart", "this address is a web page, not a cartridge", hint="web_page")
        if head[:4] == validate.ELF_MAGIC:
            raise Fail("not_a_cart", "this is a program on its own, not a .cmx cartridge")
        raise Fail("not_a_cart", "this address isn't a cartridge")

    def check_progress(self, checked, to_check, force=False):
        self.pace(checked)
        now = time.monotonic()
        if force or now - self.last_check >= self.a.progress_every:
            self.last_check = now
            emit(state="verifying", got=self.got, total=self.total, checked=checked, to_check=to_check)

    def pace(self, done):
        """Verifying's reads, done bytes so far: at most --slow-rate a
        second while a game is in front, full speed otherwise. Called at
        each MiB read."""
        now = time.monotonic()
        flag = getattr(self.a, "front_flag", None)
        if flag and (self.slow_seen is None or now - self.slow_seen >= PACE_LOOK):
            self.slow_seen = now
            self.slow = os.path.exists(flag)
        if not self.slow:
            self.pace_mark = None
            return
        if self.pace_mark is None or done < self.pace_mark[1]:
            self.pace_mark = (now, done)
            return
        t0, d0 = self.pace_mark
        ahead = (done - d0) / self.a.slow_rate - (now - t0)
        if ahead > 0:
            time.sleep(min(ahead, 1.0))

    @staticmethod
    def _safe_payload_name(filename, fallback):
        base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
        cleaned = "".join(c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in base)
        cleaned = cleaned.lstrip(".")
        return cleaned[:120] if cleaned else fallback

    def _validate_love_archive(self, path):
        """Validate a .love archive (direct or extracted from a zip) for zip
        safety, symlink rules, zip-bomb caps, and a top-level main.lua."""
        src = validate._File(path)
        try:
            z, _, _total = validate._check_zip(src, self.caps)
            try:
                zfiles, _ = validate._check_tree(z.infolist())
                if not any(k.lower() == "main.lua" for k in zfiles):
                    raise validate.Refused("invalid_cart", "this .love archive has no main.lua")
                validate._inflate_all(z)
            finally:
                z.close()
        except validate.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None

    def _commit_root(self, res, size, sha):
        """Atomically publish root.part -> root (supporting crash-safe in-place
        updates) and write installed.json, then clean up downloads/<id>.part."""
        self.committing = True
        self.phase = "committing"
        old_backup = None
        swapped = False
        receipt_replaced = False
        installed_new = self.installed + ".new"
        installed_payload = {
            "version": 1,
            "url": self.identity_url if self.is_wrapped_job else self.url,
            "size": size,
            "sha256": sha,
            "etag": self.etag,
            "last_modified": self.last_modified,
            "final_url": self._safe_url(self.final_url),
            "redirects": self._safe_hops(),
            "insecure": self.insecure(),
            "installed_at": time.time(),
            "source": self.source if self.is_wrapped_job else {"kind": "url"},
            "validation": res,
        }

        def rollback_if_safe():
            if receipt_replaced:
                return
            if not swapped:
                if old_backup and os.path.lexists(old_backup) and not os.path.lexists(self.root):
                    try:
                        os.rename(old_backup, self.root)
                        fsync_dir(self.dest_dir)
                    except OSError:
                        return  # keep evidence for recovery
                unlink(installed_new)
                return
            # root_part was already renamed to root, but installed.json was NOT
            # replaced yet. Only unlink installed_new if we successfully roll back
            # root -> root_part and old_backup -> root; otherwise preserve BOTH
            # installed_new and old_backup so store.clear_half_install() can
            # deterministically complete or roll back the pair!
            if old_backup and os.path.lexists(old_backup):
                try:
                    os.rename(self.root, self.root_part)
                    os.rename(old_backup, self.root)
                    fsync_dir(self.dest_dir)
                    unlink(installed_new)
                except OSError:
                    pass

        try:
            # Stage installed.json.new before touching the live tree so ENOSPC
            # or serialization errors never leave self.root swapped without metadata.
            write_json_atomic(installed_new, installed_payload, sync=True)
            if os.path.lexists(self.root):
                if self.update:
                    old_backup = os.path.join(self.dest_dir, f".root-old-{time.time_ns()}")
                    os.rename(self.root, old_backup)
                elif os.path.exists(self.installed):
                    raise Fail("interrupted", "the game is installed already")
                else:
                    shutil.rmtree(self.root)
            os.rename(self.root_part, self.root)
            swapped = True
            fsync_dir(self.dest_dir)
            os.replace(installed_new, self.installed)
            receipt_replaced = True
            fsync_dir(self.dest_dir)
            if old_backup and os.path.lexists(old_backup):
                shutil.rmtree(old_backup, ignore_errors=True)
            unlink(self.part)
            unlink(self.side)
            fsync_dir(self.a.downloads)
        except FileNotFoundError:
            rollback_if_safe()
            raise Fail("interrupted", "the game was removed from the library during the download") from None
        except OSError as e:
            rollback_if_safe()
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk filled up while installing", keep_part=True) from None
            raise
        except Exception:
            rollback_if_safe()
            raise

    def _wrap_payload(self, size, sha, base, to_check):
        """Locally wrap an itch.io / catalog ROM, .tic, .love, .swf, .pck,
        Godot desktop zip, HTML5 zip, or PortMaster zip into library/<id>/root.part/
        with a console-generated manifest.json."""
        span = max(1, to_check - base)

        def wrapping(done, total):
            step = (done * span // total) if total else span
            self.check_progress(min(to_check, base + step), to_check)

        res = wrap_local_payload(
            self.part,
            self.root_part,
            identity_url=self.identity_url,
            filename=str(self.source.get("filename") or ""),
            source=self.source,
            game_meta=self.game_meta,
            caps=self.caps,
            reserve_bytes=self.a.reserve,
            allow_web=self.allow_web,
            scratch_dir=self.a.downloads,
            scratch_id=self.a.id,
            progress=wrapping,
        )
        # Keep source adapter aligned with auto-detected Godot version
        detected_adapter = (res.get("meta") or {}).get("adapter")
        if detected_adapter and self.source.get("adapter") != detected_adapter:
            self.source["adapter"] = detected_adapter
        self.check_progress(to_check, to_check, force=True)
        self._commit_root(res, size, sha)
        return res

    # Backward-compatible alias for Milestone 022 callers/tests.
    _wrap_itch_payload = _wrap_payload

    def verify(self, sha):
        """sha is None when the download didn't hash it as it came (a
        resume, or a part that was already whole): a pass to hash it, then
        the validator's, then the unpacking (install)."""
        self.phase = "verifying"
        size = os.path.getsize(self.part)
        hashed = size if sha is None else 0
        to_check = hashed + 2 * size
        self.check_progress(0, to_check, force=True)
        if sha is None:
            sha = validate.sha256_file(self.part, progress=lambda done, _: self.check_progress(done, to_check))

        def checked(done, total):
            self.check_progress(hashed + (done * size // total if total else size), to_check)

        if self.is_gog_bridge:
            from runner import manifest as mf
            max_cap = mf.max_payload_bytes("couchmix-portmaster", "portmaster")
            if size <= 0:
                raise Fail("invalid_cart", "the downloaded GOG bridge archive is empty", reason="bad_exec")
            if size > max_cap:
                raise Fail(
                    "too_large",
                    f"the GOG archive is {validate.mib(size)}; the limit is {validate.mib(max_cap)}",
                )
            self.check_progress(to_check, to_check, force=True)
            finish("bridged_ready", archive_path=self.part, size=self.got, sha256=sha, etag=self.etag,
                   last_modified=self.last_modified, final_url=self._safe_url(self.final_url),
                   redirects=self._safe_hops(), insecure=self.insecure())
            return 0

        is_direct_cmx = (
            self.source.get("adapter") in ("couchmix-1", "cmx")
            and str(self.source.get("filename") or "").lower().endswith(".cmx")
        )
        if self.is_wrapped_job and not is_direct_cmx:
            res = self._wrap_payload(size, sha, hashed, to_check)
            extra = {}
            if "byod_missing" in res:
                extra["byod_missing"] = res["byod_missing"]
            finish("installed", size=self.got, sha256=sha, etag=self.etag, last_modified=self.last_modified,
                   final_url=self._safe_url(self.final_url), redirects=self._safe_hops(),
                   insecure=self.insecure(), validation=res, **extra)
            return 0

        res = validate.validate(self.part, url=self.identity_url if self.is_wrapped_job else self.url,
                                caps=self.caps, progress=checked)
        if not res["ok"]:
            raise Fail("invalid_cart", res["detail"], reason=res["reason"], validation=res)
        self.check_progress(hashed + size, to_check, force=True)
        self.install(res, size, sha, hashed + size, to_check)
        finish("installed", size=self.got, sha256=sha, etag=self.etag, last_modified=self.last_modified,
               final_url=self._safe_url(self.final_url), redirects=self._safe_hops(),
               insecure=self.insecure(), validation=res)
        return 0

    def install(self, res, size, sha, base, to_check):
        """The validated part, unpacked into library/<id>/root.part, then
        renamed to root, installed.json written, the part and its sidecar
        deleted, each step durable before the next. A cancel while it
        unpacks leaves the part to resume from; from the rename on, a
        SIGTERM is noted and ignored, so "cancelled" never describes an
        installed cart."""
        if os.path.lexists(self.root) and not self.update:
            if os.path.exists(self.installed):
                raise Fail("interrupted", "the game is installed already")
            shutil.rmtree(self.root)  # a worker's, cut off before its installed.json
        # What the tree takes on the card: its bytes, and up to a 4 KiB
        # block more for each file (ext4's), which for a cart of many small
        # files is most of it. Short of that, unpacking would fill the card
        # and leave a game's save no room.
        unpacked = (res["unpacked_total"] or 0) + (res["files"] or 0) * BLOCK
        mib = validate.mib
        try:
            free = free_bytes(self.dest_dir)
        except FileNotFoundError:
            raise Fail("interrupted", "the game was removed from the library during the download") from None
        if free < unpacked + self.a.reserve:
            raise Fail("no_space", f"the game unpacks to {mib(unpacked)} and {mib(self.a.reserve)} is kept free; "
                                   f"{mib(free)} is free", keep_part=True, free=free, need=unpacked + self.a.reserve)

        def unpacking(done, total):
            self.check_progress(base + (done * size // total if total else size), to_check)

        try:
            validate.extract(self.part, self.root_part, progress=unpacking)
        except validate.Refused as r:
            # What the check passed and the unpacking didn't: the file
            # changed under us, or a rule the check doesn't share.
            raise Fail("invalid_cart", r.detail, reason=r.reason,
                       validation={**res, "ok": False, "reason": r.reason, "detail": r.detail}) from None
        except FileNotFoundError:
            raise Fail("interrupted", "the game was removed from the library during the download") from None
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk filled up while unpacking the game", keep_part=True) from None
            raise
        self.check_progress(to_check, to_check, force=True)
        self._commit_root(res, size, sha)

    def insecure(self):
        """Whether any hop was plain http. urllib follows https -> http
        without a word, so a game added as https can arrive over http."""
        return bool(getattr(self, "prior_insecure", False)) or any(
            urllib.parse.urlsplit(u).scheme.lower() == "http"
            for u in [self.url, *getattr(self, "prior_hops", ()), *self.hops]
        )


def _validate_love_archive_file(path, caps):
    """Validate a .love archive (direct or extracted from a zip) for zip
    safety, symlink rules, zip-bomb caps, and a top-level main.lua."""
    src = validate._File(path)
    try:
        z, _, _total = validate._check_zip(src, caps)
        try:
            zfiles, _ = validate._check_tree(z.infolist())
            if not any(k.lower() == "main.lua" for k in zfiles):
                raise validate.Refused("invalid_cart", "this .love archive has no main.lua")
            validate._inflate_all(z)
        finally:
            z.close()
    except validate.Refused as r:
        raise Fail("invalid_cart", r.detail, reason=r.reason) from None


def _safe_payload_name(filename, fallback):
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    cleaned = "".join(c if (c.isascii() and (c.isalnum() or c in "._-")) else "_" for c in base)
    cleaned = cleaned.lstrip(".")
    return cleaned[:120] if cleaned else fallback


def _validate_dosz_archive_file(path, caps, max_bytes):
    """Validate a .dosz archive (direct or extracted from a zip) for zip safety,
    symlink/traversal rejection, encryption rejection, and per-adapter byte cap."""
    dosz_caps = dict(caps)
    dosz_caps["entry_bytes"] = max(dosz_caps.get("entry_bytes", 0), max_bytes)
    src = validate._File(path)
    try:
        z, _, unpacked_total = validate._check_zip(src, dosz_caps)
        try:
            validate._check_tree(z.infolist())
            if unpacked_total > max_bytes:
                raise Fail("too_large", f"DOSBox archive unpacks to {validate.mib(unpacked_total)}; the limit is {validate.mib(max_bytes)}")
            validate._inflate_all(z)
        finally:
            z.close()
    except validate.Refused as r:
        raise Fail("invalid_cart", r.detail, reason=r.reason) from None


def _resolve_chd_adapter(fname, wanted_adapter):
    if wanted_adapter in ("libretro-ps1", "libretro-dreamcast"):
        return wanted_adapter
    if _DREAMCAST_HINT_RE.search(os.path.basename(str(fname or ""))):
        return "libretro-dreamcast"
    return "libretro-ps1"


def _copy_file_with_progress(src_f, dst_f, *, total=0, done_base=0, progress=None):
    """Stream src_f -> dst_f in MiB chunks while invoking progress(done, total)."""
    copied = 0
    while True:
        chunk = src_f.read(MiB)
        if not chunk:
            break
        dst_f.write(chunk)
        copied += len(chunk)
        if progress:
            progress(done_base + copied, total)
    return copied


def _move_or_copy_file(src_path, dst_path, *, move_src=False, total=0, progress=None):
    """Move src_path to dst_path atomically when move_src=True (EXDEV fallback to copy)."""
    if move_src:
        try:
            os.replace(src_path, dst_path)
            os.chmod(dst_path, 0o644)
            validate._fsync_path(dst_path)
            if progress:
                progress(total, total)
            return
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
    with open(src_path, "rb") as src_f, open(dst_path, "wb") as dst_f:
        _copy_file_with_progress(src_f, dst_f, total=total, progress=progress)
        dst_f.flush()
        os.fsync(dst_f.fileno())
    os.chmod(dst_path, 0o644)
    if move_src:
        unlink(src_path)


_CUE_FILE_REF_RE = re.compile(r'(?im)^\s*FILE\s+(?:"([^"]+)"|(\S+))')


def _validate_disc_sheet_references(payload_dir, sheet_rel, _seen=None):
    """Validate that every track/disc referenced by a .cue, .gdi, or .m3u sheet
    exists as a regular non-symlink file inside payload_dir (no path traversal)."""
    from runner import manifest as mf

    seen = set() if _seen is None else _seen
    norm_sheet = posixpath.normpath(sheet_rel.replace("\\", "/"))
    if norm_sheet in seen:
        return
    seen.add(norm_sheet)

    payload_real = os.path.realpath(payload_dir)
    sheet_abs = os.path.abspath(os.path.join(payload_real, *norm_sheet.split("/")))
    if os.path.commonpath([payload_real, sheet_abs]) != payload_real or os.path.islink(sheet_abs) or not os.path.isfile(sheet_abs):
        raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} is missing or invalid", reason="bad_exec")

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(sheet_abs, flags)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(256 * 1024)
    except OSError as e:
        raise Fail("invalid_cart", f"cannot read disc sheet {sheet_rel!r}: {e.strerror}", reason="bad_exec") from None
    text = raw.decode("utf-8", errors="replace")
    sheet_dir = posixpath.dirname(norm_sheet)
    low = norm_sheet.lower()
    refs = []

    if low.endswith(".cue"):
        for m in _CUE_FILE_REF_RE.finditer(text):
            ref = (m.group(1) or m.group(2) or "").strip()
            if ref:
                refs.append(ref)
        if not refs:
            raise Fail("invalid_cart", f".cue sheet {sheet_rel!r} has no FILE entries", reason="bad_exec")
    elif low.endswith(".gdi"):
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2:
            raise Fail("invalid_cart", f".gdi sheet {sheet_rel!r} has no track entries", reason="bad_exec")
        try:
            track_count = int(lines[0])
        except ValueError:
            raise Fail("invalid_cart", f".gdi sheet {sheet_rel!r} has invalid track count header", reason="bad_exec") from None
        if track_count <= 0:
            raise Fail("invalid_cart", f".gdi sheet {sheet_rel!r} declares zero tracks", reason="bad_exec")
        for ln in lines[1:]:
            try:
                toks = shlex.split(ln)
            except ValueError:
                toks = ln.split()
            if len(toks) < 6:
                raise Fail("invalid_cart", f".gdi sheet {sheet_rel!r} has malformed track line", reason="bad_exec")
            refs.append(toks[4])
        if not refs:
            raise Fail("invalid_cart", f".gdi sheet {sheet_rel!r} has no track entries", reason="bad_exec")
    elif low.endswith(".m3u"):
        for ln in text.splitlines():
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            refs.append(s)
        if not refs:
            raise Fail("invalid_cart", f".m3u playlist {sheet_rel!r} has no disc entries", reason="bad_exec")

    for ref in refs:
        if "\0" in ref or ref.startswith(("/", "\\")) or (len(ref) >= 2 and ref[1] == ":"):
            raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} has unsafe track reference {ref!r}", reason="bad_exec")
        ref_posix = ref.replace("\\", "/")
        if any(part == ".." for part in ref_posix.split("/")):
            raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} track reference {ref!r} escapes payload", reason="bad_exec")
        cand_rel = posixpath.normpath(posixpath.join(sheet_dir, ref_posix) if sheet_dir else ref_posix)
        if not mf.path_inside(cand_rel):
            raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} track reference {ref!r} escapes payload", reason="bad_exec")
        cand_abs = os.path.abspath(os.path.join(payload_real, *cand_rel.split("/")))
        if os.path.commonpath([payload_real, os.path.realpath(cand_abs)]) != payload_real:
            raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} track reference {ref!r} escapes payload", reason="bad_exec")
        if os.path.islink(cand_abs) or not os.path.isfile(cand_abs):
            raise Fail("invalid_cart", f"disc sheet {sheet_rel!r} references missing track {ref!r}", reason="bad_exec")
        if low.endswith(".m3u") and cand_rel.lower().endswith((".cue", ".gdi", ".m3u")):
            _validate_disc_sheet_references(payload_dir, cand_rel, _seen=seen)


def _extract_zip_tree_safe(
    z,
    zfiles,
    real_files,
    payload_dir,
    strip_prefix="",
    *,
    allow_exec=False,
    progress=None,
    done_base=0,
    total_bytes=None,
):
    """Safely extract validated ZIP members into payload_dir with O_NOFOLLOW and fsync."""
    from runner import manifest as mf

    os.makedirs(payload_dir, mode=0o755, exist_ok=True)
    extracted_rels = []
    created_dirs = set()
    written = 0
    report_total = total_bytes if total_bytes is not None else max(1, sum(zfiles[p].file_size for p in real_files))
    for p in sorted(real_files):
        rel = p[len(strip_prefix):] if strip_prefix and p.startswith(strip_prefix) else p
        if not mf.path_inside(rel):
            raise Fail("invalid_cart", f"bad path {p!r} inside archive", reason="bad_tree")
        dst = os.path.join(payload_dir, *rel.split("/"))
        parent_dir = os.path.dirname(dst)
        os.makedirs(parent_dir, mode=0o755, exist_ok=True)
        if parent_dir != payload_dir:
            created_dirs.add(parent_dir)
        info = zfiles[p]
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(dst, flags, 0o600)
        with os.fdopen(fd, "wb") as wf, z.open(info) as rf:
            _copy_file_with_progress(
                rf,
                wf,
                total=report_total,
                done_base=done_base + written,
                progress=progress,
            )
            wf.flush()
            os.fsync(wf.fileno())
        mode = 0o755 if (allow_exec and (rel.lower().endswith(".sh") or ((info.external_attr >> 16) & 0o111))) else 0o644
        os.chmod(dst, mode)
        extracted_rels.append(rel)
        written += info.file_size
    for d in sorted(created_dirs, reverse=True):
        validate._fsync_path(d)
    return extracted_rels, written


def wrap_local_payload(
    src_path,
    dest_root_part,
    *,
    identity_url,
    filename="",
    source=None,
    game_meta=None,
    caps=None,
    reserve_bytes=0,
    allow_web=False,
    scratch_dir=None,
    scratch_id="local",
    progress=None,
    move_src=False,
):
    """Safely wrap a local ROM, disc image, .tic, .love, .swf, .pck, Godot
    desktop .zip, HTML5 .zip, Arcade .zip, ScummVM/DOSBox package, GOG recipe,
    or PortMaster .zip into dest_root_part/ with a validated console-generated
    manifest.json.

    Shared by both fetch.py downloads (itch.io / Homebrew Hub / TIC-80 Surf /
    PortMaster / GOG) and store.py local QR LAN Drop installs so every security
    cap (zip bombs, symlinks, path traversal, per-adapter payload caps, manifest
    validation) is enforced in one place.
    """
    from runner import manifest as mf

    if os.path.islink(src_path):
        raise Fail("invalid_cart", "refused symlink payload file", reason="bad_tree")

    source = dict(source or {})
    game_meta = dict(game_meta or {})
    caps = {**validate.CAPS, **(caps or {})}
    size = os.path.getsize(src_path)
    fname = str(filename or source.get("filename") or os.path.basename(src_path) or "")
    low = fname.lower()
    wanted_adapter = source.get("adapter")
    wanted_runtime = source.get("runtime")
    godot_extract = bool(source.get("godot_extract"))
    version_info = source.get("version") if isinstance(source.get("version"), dict) else {}
    wanted_member = version_info.get("member") if isinstance(version_info.get("member"), str) else None
    t0 = time.monotonic()
    dest_parent = os.path.dirname(os.path.abspath(dest_root_part))

    ext_map = {
        ".gba": ("couchmix-libretro", "libretro-gba"),
        ".gbc": ("couchmix-libretro", "libretro-gbc"),
        ".gb": ("couchmix-libretro", "libretro-gb"),
        ".nes": ("couchmix-libretro", "libretro-nes"),
        ".sfc": ("couchmix-libretro", "libretro-snes"),
        ".smc": ("couchmix-libretro", "libretro-snes"),
        ".md": ("couchmix-libretro", "libretro-genesis"),
        ".gen": ("couchmix-libretro", "libretro-genesis"),
        ".smd": ("couchmix-libretro", "libretro-genesis"),
        ".bin": ("couchmix-libretro", "libretro-genesis"),
        ".fba": ("couchmix-libretro", "libretro-arcade"),
        ".chd": ("couchmix-libretro", "libretro-ps1"),
        ".pbp": ("couchmix-libretro", "libretro-ps1"),
        ".cue": ("couchmix-libretro", "libretro-ps1"),
        ".m3u": ("couchmix-libretro", "libretro-ps1"),
        ".iso": ("couchmix-libretro", "libretro-ps1"),
        ".z64": ("couchmix-libretro", "libretro-n64"),
        ".n64": ("couchmix-libretro", "libretro-n64"),
        ".v64": ("couchmix-libretro", "libretro-n64"),
        ".cdi": ("couchmix-libretro", "libretro-dreamcast"),
        ".gdi": ("couchmix-libretro", "libretro-dreamcast"),
        ".scummvm": ("couchmix-libretro", "libretro-scummvm"),
        ".dosz": ("couchmix-libretro", "libretro-dosbox"),
        ".conf": ("couchmix-libretro", "libretro-dosbox"),
        ".tic": ("couchmix-tic80", "tic80"),
        ".love": ("couchmix-love", "love"),
        ".swf": ("couchmix-ruffle", "ruffle-swf"),
        ".pck": ("couchmix-godot", "godot-4"),
    }
    adapter_direct_map = {
        "libretro-gba": (".gba", "couchmix-libretro"),
        "libretro-gbc": (".gbc", "couchmix-libretro"),
        "libretro-gb": (".gb", "couchmix-libretro"),
        "libretro-nes": (".nes", "couchmix-libretro"),
        "libretro-snes": (".sfc", "couchmix-libretro"),
        "libretro-genesis": (".md", "couchmix-libretro"),
        "libretro-ps1": (".chd", "couchmix-libretro"),
        "libretro-n64": (".z64", "couchmix-libretro"),
        "libretro-dreamcast": (".chd", "couchmix-libretro"),
        "libretro-scummvm": (".scummvm", "couchmix-libretro"),
        "libretro-dosbox": (".dosz", "couchmix-libretro"),
        "tic80": (".tic", "couchmix-tic80"),
        "love": (".love", "couchmix-love"),
        "ruffle-swf": (".swf", "couchmix-ruffle"),
        "godot-4": (".pck", "couchmix-godot"),
    }

    def check_dest_space(need_bytes):
        if reserve_bytes > 0:
            free = free_bytes(dest_parent)
            if free < need_bytes + reserve_bytes:
                raise Fail(
                    "no_space",
                    f"needs {validate.mib(need_bytes + reserve_bytes)}; {validate.mib(free)} is free",
                    keep_part=True,
                    free=free,
                    need=need_bytes + reserve_bytes,
                )

    def build_manifest(runtime, adapter, payload_rel, keymap=None):
        players = game_meta.get("players")
        if not (isinstance(players, int) and not isinstance(players, bool) and 1 <= players <= 8):
            players = 1
        obj = {
            "couchmix": mf.FORMAT,
            "name": urls.display_text(str(game_meta.get("name") or fname or "Untitled game"), 100),
            "runtime": runtime,
            "adapter": adapter,
            "payload": payload_rel,
            "players": players,
            "net": {"endpoints": []},
        }
        if game_meta.get("creator"):
            obj["creator"] = urls.display_text(str(game_meta["creator"]), 100)
        if game_meta.get("description"):
            obj["description"] = str(game_meta["description"])[:1000]
        if game_meta.get("version"):
            obj["version"] = urls.display_text(str(game_meta["version"]), 40)
        if runtime == "couchmix-ruffle":
            km = keymap if isinstance(keymap, str) and keymap in mf.WEB_KEYMAP_PRESETS else "arrows-space"
            obj["keymap"] = km
        elif runtime == "couchmix-web" and isinstance(keymap, str) and keymap in mf.WEB_KEYMAP_PRESETS:
            obj["keymap"] = keymap
        return obj

    def write_manifest_and_sync(manifest_obj, file_count, unpacked_bytes, byod_missing=None):
        allow_internal = (
            manifest_obj.get("runtime") == "couchmix-portmaster"
            and source.get("kind") == "portmaster"
        )
        man = mf.Manifest(manifest_obj, allow_internal_runtime=allow_internal)
        mpath = os.path.join(dest_root_part, "manifest.json")
        with open(mpath, "w", encoding="utf-8") as f:
            json.dump(manifest_obj, f, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        validate._fsync_path(os.path.join(dest_root_part, "payload"))
        validate._fsync_path(dest_root_part)
        page = validate.page_meta(manifest_obj, identity_url)
        page["runtime"] = man.runtime
        page["adapter"] = man.adapter
        page["save_max"] = man.save_max
        page["endpoints"] = []
        page["network_policy_hash"] = man.network_policy_hash
        out = {
            "ok": True,
            "reason": None,
            "detail": None,
            "size": size,
            "full": True,
            "took_s": round(time.monotonic() - t0, 4),
            "manifest": manifest_obj,
            "meta": page,
            "program": {
                "exec": man.exec,
                "path": man.payload,
                "bytes": unpacked_bytes,
                "compressed_bytes": size,
                "runtime": man.runtime,
                "adapter": man.adapter,
            },
            "save_max": man.save_max,
            "runtime": man.runtime,
            "files": file_count + 1,
            "unpacked_total": unpacked_bytes,
        }
        if byod_missing is not None:
            out["byod_missing"] = list(byod_missing)
        return out

    try:
        # Case 0: Curated GOG native ARM64 recipe (ScummVM / DOSBox-Pure)
        if source.get("kind") == "gog":
            from library import gog as gog_mod

            recipe = source.get("recipe")
            if not (isinstance(recipe, dict) and recipe.get("recipe_kind")):
                prod_id = source.get("product_id")
                try:
                    recipe = gog_mod.GOG_RECIPES.get(int(prod_id)) if prod_id is not None else None
                except (TypeError, ValueError):
                    recipe = None
            if not isinstance(recipe, dict):
                raise Fail("invalid_cart", "missing or unsupported GOG native recipe", reason="runtime_unsupported")
            rkind = str(recipe.get("recipe_kind") or "").strip().lower()
            if rkind == "scummvm":
                runtime, adapter = "couchmix-libretro", "libretro-scummvm"
            elif rkind == "dosbox":
                runtime, adapter = "couchmix-libretro", "libretro-dosbox"
            else:
                raise Fail(
                    "invalid_cart",
                    f"GOG recipe kind {rkind!r} cannot be wrapped as a standalone cartridge",
                    reason="bad_exec",
                )
            max_cap = mf.max_payload_bytes(runtime, adapter)
            if size <= 0:
                raise Fail("invalid_cart", "the downloaded GOG archive is empty", reason="bad_exec")
            if size > max_cap:
                raise Fail(
                    "too_large",
                    f"the game is {validate.mib(size)}; the limit is {validate.mib(max_cap)}",
                )
            check_dest_space(size)
            payload_dir = os.path.join(dest_root_part, "payload")
            os.makedirs(payload_dir, mode=0o755, exist_ok=True)
            try:
                ext_res = gog_mod.extract_gog_recipe_payload(src_path, recipe, payload_dir, max_bytes=max_cap)
            except gog_mod.GogError as e:
                if e.code == "archive_too_large":
                    raise Fail("too_large", e.detail) from None
                if e.code == "unsafe_archive":
                    raise Fail("invalid_cart", e.detail, reason="bad_tree") from None
                raise Fail("invalid_cart", e.detail, reason="bad_exec") from None

            file_count = 0
            unpacked_bytes = 0
            dirs_to_sync = []
            for dirpath, dirnames, filenames in os.walk(payload_dir, followlinks=False):
                for d in dirnames:
                    full_d = os.path.join(dirpath, d)
                    if os.path.islink(full_d):
                        raise Fail("invalid_cart", f"refused symlink directory in GOG payload: {d!r}", reason="bad_tree")
                    os.chmod(full_d, 0o755)
                    dirs_to_sync.append(full_d)
                for fn in filenames:
                    full_f = os.path.join(dirpath, fn)
                    st = os.lstat(full_f)
                    if os.path.islink(full_f):
                        raise Fail("invalid_cart", f"refused symlink file in GOG payload: {fn!r}", reason="bad_tree")
                    os.chmod(full_f, 0o644)
                    validate._fsync_path(full_f)
                    file_count += 1
                    unpacked_bytes += st.st_size
                    if progress:
                        progress(unpacked_bytes, max(unpacked_bytes, size))
            for d in sorted(dirs_to_sync, reverse=True):
                validate._fsync_path(d)
            if unpacked_bytes > max_cap:
                raise Fail(
                    "too_large",
                    f"GOG payload unpacks to {validate.mib(unpacked_bytes)}; the limit is {validate.mib(max_cap)}",
                )
            manifest_obj = build_manifest(runtime, adapter, ext_res["payload"])
            return write_manifest_and_sync(manifest_obj, file_count, unpacked_bytes)

        # Case 1: direct non-zip file (ROM, disc image, .tic, .love, .swf, .pck, .dosz),
        # including magic-sniffed extensionless drops when wanted_adapter is provided.
        direct_match = next(((ext, rt, ad) for ext, (rt, ad) in ext_map.items() if low.endswith(ext)), None)
        if (
            direct_match is None
            and wanted_adapter in adapter_direct_map
            and not low.endswith(".zip")
            and not godot_extract
        ):
            with open(src_path, "rb") as _hf:
                _magic = _hf.read(4)
            if _magic != b"PK\x03\x04" or wanted_adapter in ("love", "libretro-dosbox"):
                _ext, _rt = adapter_direct_map[wanted_adapter]
                direct_match = (_ext, _rt, wanted_adapter)
        if direct_match is not None:
            ext, runtime, adapter = direct_match
            if ext in (".cue", ".gdi", ".m3u"):
                raise Fail(
                    "invalid_cart",
                    f"bare {ext} disc sheet requires its track files packaged together in a .zip archive",
                    reason="bad_exec",
                )
            if ext == ".chd":
                adapter = _resolve_chd_adapter(fname, wanted_adapter)
            if ext == ".md":
                if low.endswith(".md") and _MD_DOC_NAME_RE.search(low):
                    raise Fail("invalid_cart", "Markdown documentation file is not a Sega Genesis ROM", reason="bad_exec")
                with open(src_path, "rb") as f:
                    head = f.read(0x120)
                if len(head) < 0x110 or b"SEGA" not in head[0x100:0x110]:
                    raise Fail("invalid_cart", "not a valid Sega Genesis ROM", reason="bad_exec")
            if ext == ".nes" and not low.endswith(".nes"):
                with open(src_path, "rb") as f:
                    head = f.read(4)
                if head != b"NES\x1a":
                    raise Fail("invalid_cart", "not a valid iNES ROM", reason="bad_exec")
            if ext == ".bin" and wanted_adapter != "libretro-genesis":
                with open(src_path, "rb") as f:
                    head = f.read(0x120)
                if len(head) < 0x110 or b"SEGA" not in head[0x100:0x110]:
                    raise Fail("invalid_cart", "not a valid Sega Genesis .bin ROM", reason="bad_exec")
            if size <= 0:
                raise Fail("invalid_cart", "the downloaded file is empty", reason="bad_exec")
            max_cap = mf.max_payload_bytes(runtime, adapter)
            if ext == ".swf":
                with open(src_path, "rb") as f:
                    head = f.read(16)
                if len(head) < 8 or head[:3] not in _SWF_MAGICS:
                    raise Fail("invalid_cart", "not a valid Flash .swf file", reason="bad_exec")
            elif ext == ".pck":
                with open(src_path, "rb") as f:
                    head = f.read(32)
                detected_adapter, _ver = mf.detect_godot_pck_version(head)
                if detected_adapter is None:
                    raise Fail(
                        "invalid_cart",
                        "unsupported or invalid Godot .pck file (only Godot 4 is supported)",
                        reason="runtime_unsupported",
                    )
                adapter = detected_adapter
                max_cap = mf.max_payload_bytes(runtime, adapter)
            elif ext == ".love":
                _validate_love_archive_file(src_path, caps)
            elif ext == ".dosz":
                _validate_dosz_archive_file(src_path, caps, max_cap)

            if size > max_cap:
                raise Fail(
                    "too_large",
                    f"the game is {validate.mib(size)}; the limit is {validate.mib(max_cap)}",
                )
            check_dest_space(size)

            safe_name = _safe_payload_name(fname, "game" + ext)
            if not safe_name.lower().endswith(ext):
                safe_name += ext
            payload_rel = f"payload/{safe_name}"
            payload_dir = os.path.join(dest_root_part, "payload")
            os.makedirs(payload_dir, mode=0o755, exist_ok=True)
            dst = os.path.join(payload_dir, safe_name)
            _move_or_copy_file(src_path, dst, move_src=move_src, total=size, progress=progress)
            manifest_obj = build_manifest(runtime, adapter, payload_rel, keymap=game_meta.get("keymap"))
            return write_manifest_and_sync(manifest_obj, 1, size)

        # Case 2: .zip archive — safely inspect and extract
        zip_caps = dict(caps)
        rt_hint = wanted_runtime
        if not rt_hint and wanted_adapter:
            for r_name, r_spec in mf.RUNTIME_ADAPTERS.items():
                if wanted_adapter in r_spec["adapters"]:
                    rt_hint = r_name
                    break
        if rt_hint:
            rt_max = mf.max_payload_bytes(rt_hint, wanted_adapter)
            if rt_max:
                zip_caps["entry_bytes"] = max(zip_caps["entry_bytes"], rt_max)
        elif godot_extract:
            rt_max = mf.max_payload_bytes("couchmix-godot", None)
            if rt_max:
                zip_caps["entry_bytes"] = max(zip_caps["entry_bytes"], rt_max)

        src = validate._File(src_path)
        try:
            z, _, unpacked_total = validate._check_zip(src, zip_caps)
        except validate.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None
        try:
            zfiles, _ = validate._check_tree(z.infolist())
            total_work = max(1, unpacked_total * 2)

            def _inflate_prog(done, _tot):
                if progress:
                    progress(min(unpacked_total, done), total_work)

            validate._inflate_all(z, progress=_inflate_prog if progress else None)

            real_files = [
                p for p in zfiles
                if not p.lower().startswith("__macosx/") and os.path.basename(p) != ".DS_Store"
            ]

            def _extract_scummvm():
                max_cap = mf.max_payload_bytes("couchmix-libretro", "libretro-scummvm")
                if not real_files:
                    raise Fail("invalid_cart", "ScummVM archive is empty", reason="bad_tree")
                if unpacked_total > max_cap:
                    raise Fail("too_large", f"ScummVM archive unpacks to {validate.mib(unpacked_total)}; the limit is {validate.mib(max_cap)}")
                check_dest_space(unpacked_total + len(real_files) * BLOCK)

                strip_prefix = ""
                top_dirs = {p.split("/", 1)[0] for p in real_files if "/" in p}
                if len(top_dirs) == 1 and all("/" in p for p in real_files):
                    strip_prefix = next(iter(top_dirs)) + "/"

                payload_dir = os.path.join(dest_root_part, "payload")
                extracted_rels, written = _extract_zip_tree_safe(
                    z, zfiles, real_files, payload_dir, strip_prefix=strip_prefix, allow_exec=False,
                    progress=progress, done_base=unpacked_total, total_bytes=total_work,
                )
                scumm_rels = [r for r in extracted_rels if r.lower().endswith(".scummvm")]
                if scumm_rels:
                    scumm_rels.sort(key=lambda r: (r.count("/"), r.casefold()))
                    entry_rel = scumm_rels[0]
                elif source.get("scummvm_id"):
                    sid = str(source["scummvm_id"]).strip()
                    if not re.fullmatch(r"[A-Za-z0-9:_-]{1,64}", sid):
                        raise Fail("invalid_cart", f"invalid scummvm_id {sid!r}", reason="bad_exec")
                    marker = _safe_payload_name(source.get("slug") or fname, "game") + ".scummvm"
                    mpath = os.path.join(payload_dir, marker)
                    with open(mpath, "w", encoding="utf-8") as mf_f:
                        mf_f.write(f"{sid}\n")
                        mf_f.flush()
                        os.fsync(mf_f.fileno())
                    os.chmod(mpath, 0o644)
                    extracted_rels.append(marker)
                    written += len(sid) + 1
                    entry_rel = marker
                else:
                    raise Fail("invalid_cart", "ScummVM archive has no .scummvm entry file", reason="bad_exec")

                manifest_obj = build_manifest("couchmix-libretro", "libretro-scummvm", f"payload/{entry_rel}")
                return write_manifest_and_sync(manifest_obj, len(extracted_rels), written)

            def _extract_dosbox(dosz_entries):
                max_cap = mf.max_payload_bytes("couchmix-libretro", "libretro-dosbox")
                if not real_files:
                    raise Fail("invalid_cart", "DOSBox archive is empty", reason="bad_tree")
                if len(dosz_entries) == 1 and len(real_files) == 1:
                    p = dosz_entries[0]
                    info = zfiles[p]
                    if info.file_size <= 0 or info.file_size > max_cap:
                        raise Fail("file_too_large", f"{p!r} exceeds the libretro-dosbox size cap")
                    check_dest_space(info.file_size)
                    safe_name = _safe_payload_name(p, "game.dosz")
                    if not safe_name.lower().endswith(".dosz"):
                        safe_name += ".dosz"
                    payload_dir = os.path.join(dest_root_part, "payload")
                    os.makedirs(payload_dir, mode=0o755, exist_ok=True)
                    dst = os.path.join(payload_dir, safe_name)
                    with z.open(info) as rf, open(dst, "wb") as wf:
                        _copy_file_with_progress(rf, wf, total=total_work, done_base=unpacked_total, progress=progress)
                        wf.flush()
                        os.fsync(wf.fileno())
                    os.chmod(dst, 0o644)
                    try:
                        _validate_dosz_archive_file(dst, caps, max_cap)
                    except Exception:
                        unlink(dst)
                        raise
                    manifest_obj = build_manifest("couchmix-libretro", "libretro-dosbox", f"payload/{safe_name}")
                    return write_manifest_and_sync(manifest_obj, 1, info.file_size)

                if size <= 0 or size > max_cap or unpacked_total > max_cap:
                    raise Fail("too_large", f"DOSBox archive exceeds the {validate.mib(max_cap)} limit")
                check_dest_space(size)
                safe_name = _safe_payload_name(fname, "game.zip")
                if not safe_name.lower().endswith((".zip", ".dosz")):
                    safe_name += ".zip"
                payload_dir = os.path.join(dest_root_part, "payload")
                os.makedirs(payload_dir, mode=0o755, exist_ok=True)
                dst = os.path.join(payload_dir, safe_name)
                _move_or_copy_file(src_path, dst, move_src=move_src, total=total_work, progress=progress)
                manifest_obj = build_manifest("couchmix-libretro", "libretro-dosbox", f"payload/{safe_name}")
                return write_manifest_and_sync(manifest_obj, 1, size)

            def _extract_disc(disc_sheets):
                has_gdi = any(p.lower().endswith(".gdi") for p in disc_sheets)
                disc_adapter = (
                    wanted_adapter
                    if wanted_adapter in ("libretro-ps1", "libretro-dreamcast")
                    else ("libretro-dreamcast" if has_gdi else "libretro-ps1")
                )
                max_cap = mf.max_payload_bytes("couchmix-libretro", disc_adapter)
                if unpacked_total > max_cap:
                    raise Fail("too_large", f"disc archive unpacks to {validate.mib(unpacked_total)}; the limit is {validate.mib(max_cap)}")
                check_dest_space(unpacked_total + len(real_files) * BLOCK)

                strip_prefix = ""
                top_dirs = {p.split("/", 1)[0] for p in real_files if "/" in p}
                if len(top_dirs) == 1 and all("/" in p for p in real_files):
                    strip_prefix = next(iter(top_dirs)) + "/"

                payload_dir = os.path.join(dest_root_part, "payload")
                extracted_rels, written = _extract_zip_tree_safe(
                    z, zfiles, real_files, payload_dir, strip_prefix=strip_prefix, allow_exec=False,
                    progress=progress, done_base=unpacked_total, total_bytes=total_work,
                )
                target_exts = (".m3u", ".gdi", ".cue") if disc_adapter == "libretro-dreamcast" else (".m3u", ".cue")
                sheets = [r for r in extracted_rels if r.lower().endswith(target_exts)]
                if not sheets:
                    raise Fail("invalid_cart", f"disc archive has no {'/'.join(target_exts)} entry", reason="bad_exec")
                sheets.sort(key=lambda r: (0 if r.lower().endswith(".m3u") else 1, r.count("/"), r.casefold()))
                _validate_disc_sheet_references(payload_dir, sheets[0])
                manifest_obj = build_manifest("couchmix-libretro", disc_adapter, f"payload/{sheets[0]}")
                return write_manifest_and_sync(manifest_obj, len(extracted_rels), written)

            def _extract_godot_pck(pck_entries):
                if not pck_entries:
                    raise Fail("invalid_cart", "no Godot .pck file found in archive", reason="bad_exec")
                p, info = max(pck_entries, key=lambda x: x[1].file_size)
                max_cap = mf.max_payload_bytes("couchmix-godot", None)
                if info.file_size <= 0 or info.file_size > max_cap:
                    raise Fail("file_too_large", f"{p!r} exceeds the couchmix-godot size cap")
                with z.open(info) as rf:
                    head = rf.read(32)
                detected_adapter, _ver = mf.detect_godot_pck_version(head)
                if detected_adapter is None:
                    raise Fail(
                        "invalid_cart",
                        "unsupported or invalid Godot .pck header (only Godot 4 is supported)",
                        reason="runtime_unsupported",
                    )
                check_dest_space(info.file_size)
                safe_name = _safe_payload_name(p, "game.pck")
                if not safe_name.lower().endswith(".pck"):
                    safe_name += ".pck"
                payload_dir = os.path.join(dest_root_part, "payload")
                os.makedirs(payload_dir, mode=0o755, exist_ok=True)
                dst = os.path.join(payload_dir, safe_name)
                with z.open(info) as rf, open(dst, "wb") as wf:
                    _copy_file_with_progress(rf, wf, total=total_work, done_base=unpacked_total, progress=progress)
                    wf.flush()
                    os.fsync(wf.fileno())
                os.chmod(dst, 0o644)
                manifest_obj = build_manifest("couchmix-godot", detected_adapter, f"payload/{safe_name}")
                return write_manifest_and_sync(manifest_obj, 1, info.file_size)

            def _extract_single_member(p, info, ext, runtime, adapter):
                max_cap = mf.max_payload_bytes(runtime, adapter)
                if info.file_size <= 0 or info.file_size > max_cap:
                    raise Fail("file_too_large", f"{p!r} exceeds the {adapter or runtime} size cap")
                if ext == ".swf":
                    with z.open(info) as rf:
                        head = rf.read(16)
                    if len(head) < 8 or head[:3] not in _SWF_MAGICS:
                        raise Fail("invalid_cart", "not a valid Flash .swf file", reason="bad_exec")
                elif ext == ".pck":
                    with z.open(info) as rf:
                        head = rf.read(32)
                    detected_adapter, _ver = mf.detect_godot_pck_version(head)
                    if detected_adapter is None:
                        raise Fail(
                            "invalid_cart",
                            "unsupported or invalid Godot .pck header (only Godot 4 is supported)",
                            reason="runtime_unsupported",
                        )
                    adapter = detected_adapter
                    max_cap = mf.max_payload_bytes(runtime, adapter)
                check_dest_space(info.file_size)
                safe_name = _safe_payload_name(p, "game" + ext)
                if not safe_name.lower().endswith(ext):
                    safe_name += ext
                payload_dir = os.path.join(dest_root_part, "payload")
                os.makedirs(payload_dir, mode=0o755, exist_ok=True)
                dst = os.path.join(payload_dir, safe_name)
                with z.open(info) as rf, open(dst, "wb") as wf:
                    _copy_file_with_progress(rf, wf, total=total_work, done_base=unpacked_total, progress=progress)
                    wf.flush()
                    os.fsync(wf.fileno())
                os.chmod(dst, 0o644)
                if ext == ".love":
                    try:
                        _validate_love_archive_file(dst, caps)
                    except Exception:
                        unlink(dst)
                        raise
                manifest_obj = build_manifest(runtime, adapter, f"payload/{safe_name}", keymap=game_meta.get("keymap"))
                return write_manifest_and_sync(manifest_obj, 1, info.file_size)

            def _try_extract_html5():
                if not allow_web:
                    return None
                web_files = [p for p in zfiles if not p.lower().startswith("__macosx/")]
                html_entry = itch_archive.web_entry(web_files)
                if html_entry is None:
                    return None
                strip_prefix = html_entry[:-len("index.html")]
                max_cap = mf.max_payload_bytes("couchmix-web", "web-html5")
                if unpacked_total > max_cap:
                    raise Fail("too_large", "HTML5 upload exceeds the web runtime size cap")
                check_dest_space(unpacked_total + len(web_files) * BLOCK)
                payload_dir = os.path.join(dest_root_part, "payload")
                extracted_rels, written = _extract_zip_tree_safe(
                    z, zfiles, web_files, payload_dir, strip_prefix=strip_prefix, allow_exec=False,
                    progress=progress, done_base=unpacked_total, total_bytes=total_work,
                )
                keymap = game_meta.get("keymap")
                manifest_obj = build_manifest("couchmix-web", "web-html5", "payload/index.html", keymap=keymap)
                return write_manifest_and_sync(manifest_obj, len(extracted_rels), written)

            # 2a. Explicit PortMaster zip archive (console-owned portmaster source only!)
            if wanted_adapter == "portmaster" or wanted_runtime == "couchmix-portmaster":
                if source.get("kind") != "portmaster":
                    raise Fail(
                        "invalid_cart",
                        "couchmix-portmaster is reserved for PortMaster catalog installs",
                        reason="runtime_unsupported",
                    )
                max_cap = mf.max_payload_bytes("couchmix-portmaster", "portmaster")
                if not real_files:
                    raise Fail("invalid_cart", "PortMaster archive is empty", reason="bad_tree")
                if unpacked_total > max_cap:
                    raise Fail("too_large", "PortMaster upload exceeds the portmaster size cap")
                check_dest_space(unpacked_total + len(real_files) * BLOCK)

                strip_prefix = ""
                top_dirs = {p.split("/", 1)[0] for p in real_files if "/" in p}
                if len(top_dirs) == 1 and all("/" in p for p in real_files):
                    cand_prefix = next(iter(top_dirs)) + "/"
                    stripped_rels = [p[len(cand_prefix):] for p in real_files]
                    if any(r.lower().endswith(".sh") or os.path.basename(r).lower() == "port.json" for r in stripped_rels):
                        strip_prefix = cand_prefix

                payload_dir = os.path.join(dest_root_part, "payload")
                extracted_rels, written = _extract_zip_tree_safe(
                    z, zfiles, real_files, payload_dir, strip_prefix=strip_prefix, allow_exec=True,
                    progress=progress, done_base=unpacked_total, total_bytes=total_work,
                )

                slug_hint = str(source.get("slug") or source.get("item_id") or "").strip().lower()
                sh_files = [r for r in extracted_rels if r.lower().endswith(".sh")]
                port_jsons = [r for r in extracted_rels if os.path.basename(r).lower() == "port.json"]
                entry_rel = None
                if sh_files:
                    sh_files.sort(
                        key=lambda r: (
                            r.count("/"),
                            0 if slug_hint and os.path.splitext(os.path.basename(r))[0].lower() == slug_hint else 1,
                            r.casefold(),
                        )
                    )
                    entry_rel = sh_files[0]
                elif port_jsons:
                    port_jsons.sort(key=lambda r: (r.count("/"), r.casefold()))
                    entry_rel = port_jsons[0]
                if entry_rel is None:
                    raise Fail("invalid_cart", "PortMaster archive has no .sh launcher or port.json", reason="bad_exec")

                req_files = list(source.get("required_files") or game_meta.get("required_files") or [])
                byod_missing = []
                if req_files:
                    from library import portmaster as pm_mod
                    chk = pm_mod.check_byod_assets(payload_dir, req_files)
                    byod_missing = list(chk["missing"])

                manifest_obj = build_manifest("couchmix-portmaster", "portmaster", f"payload/{entry_rel}")
                return write_manifest_and_sync(manifest_obj, len(extracted_rels), written, byod_missing=byod_missing)

            # 2b. Explicit version.member selection (e.g. itch.io multi-ROM version picker)
            if wanted_member:
                info = zfiles.get(wanted_member)
                if info is None:
                    raise Fail("invalid_cart", f"selected file {wanted_member!r} was not found in this archive", reason="bad_exec")
                ml = wanted_member.lower()
                mem_match = next(((ext, rt, ad) for ext, (rt, ad) in ext_map.items() if ml.endswith(ext)), None)
                if mem_match is None:
                    raise Fail("invalid_cart", f"selected file {wanted_member!r} is not a supported format", reason="bad_exec")
                ext, rt, ad = mem_match
                if ext == ".md":
                    if _MD_DOC_NAME_RE.search(ml):
                        raise Fail("invalid_cart", "Markdown documentation file is not a Sega Genesis ROM", reason="bad_exec")
                    with z.open(info) as rf:
                        head = rf.read(0x120)
                    if len(head) < 0x110 or b"SEGA" not in head[0x100:0x110]:
                        raise Fail("invalid_cart", "not a valid Sega Genesis ROM", reason="bad_exec")
                if ext == ".chd":
                    ad = _resolve_chd_adapter(wanted_member, wanted_adapter)
                return _extract_single_member(wanted_member, info, ext, rt, ad)

            # 2c. Explicit adapter requests (when caller specifically requested one)
            if wanted_adapter == "libretro-scummvm":
                return _extract_scummvm()

            dosz_entries = [p for p in real_files if p.lower().endswith(".dosz")]
            conf_entries = [p for p in real_files if p.lower().endswith(".conf")]
            if wanted_adapter == "libretro-dosbox":
                return _extract_dosbox(dosz_entries)

            disc_sheets = [p for p in real_files if p.lower().endswith((".m3u", ".cue", ".gdi"))]
            if wanted_adapter in ("libretro-ps1", "libretro-dreamcast") and disc_sheets:
                return _extract_disc(disc_sheets)

            pck_entries = [
                (p, info) for p, info in zfiles.items()
                if p.lower().endswith(".pck") and not p.lower().startswith("__macosx/")
            ]
            if godot_extract or wanted_runtime == "couchmix-godot" or wanted_adapter in ("godot-3", "godot-4"):
                return _extract_godot_pck(pck_entries)

            if wanted_adapter == "libretro-arcade":
                fba_entries = [p for p in zfiles if p.lower().endswith(".fba") and not p.lower().startswith("__macosx/")]
                if len(fba_entries) != 1:
                    max_cap = mf.max_payload_bytes("couchmix-libretro", "libretro-arcade")
                    if size <= 0 or size > max_cap:
                        raise Fail("too_large", f"arcade archive exceeds the {validate.mib(max_cap)} limit")
                    check_dest_space(size)
                    safe_name = _safe_payload_name(fname, "game.zip")
                    if not safe_name.lower().endswith(".zip"):
                        safe_name += ".zip"
                    payload_dir = os.path.join(dest_root_part, "payload")
                    os.makedirs(payload_dir, mode=0o755, exist_ok=True)
                    dst = os.path.join(payload_dir, safe_name)
                    _move_or_copy_file(src_path, dst, move_src=move_src, total=total_work, progress=progress)
                    manifest_obj = build_manifest("couchmix-libretro", "libretro-arcade", f"payload/{safe_name}")
                    return write_manifest_and_sync(manifest_obj, 1, size)

            if wanted_adapter == "web-html5":
                html_res = _try_extract_html5()
                if html_res is not None:
                    return html_res
                raise Fail("invalid_cart", "this archive doesn't contain an index.html entry", reason="bad_tree")

            # 2d. Generic zip-inspect / single-ROM precedence (matches origin/main):
            #     1) nested .cmx -> 2) single ROM/.tic/.love -> 3) HTML5 index.html ->
            #     4) new multi-file/Wave detectors (Godot .pck, Ruffle .swf, disc sheets, ScummVM, DOSBox)
            if wanted_adapter in (None, "", "zip-inspect", "couchmix-1", "cmx"):
                cmx_entries = [p for p in zfiles if p.lower().endswith(".cmx")]
                if len(cmx_entries) == 1:
                    inner = os.path.join(scratch_dir or dest_parent, f"{scratch_id}.inner.cmx")
                    try:
                        with z.open(zfiles[cmx_entries[0]]) as rf, open(inner, "wb") as wf:
                            _copy_file_with_progress(rf, wf, total=total_work, done_base=unpacked_total, progress=progress)
                        inner_res = validate.validate(inner, url=identity_url, caps=caps)
                        if not inner_res["ok"]:
                            raise Fail("invalid_cart", inner_res["detail"], reason=inner_res["reason"], validation=inner_res)
                        validate.extract(inner, dest_root_part)
                        return inner_res
                    finally:
                        unlink(inner)

            _multi_file_exts = frozenset((".pck", ".scummvm", ".dosz", ".conf", ".cue", ".m3u", ".gdi"))
            _defer_swf = wanted_adapter in (None, "", "zip-inspect")
            matches = []
            for p, info in zfiles.items():
                pl = p.lower()
                if "__macosx/" in pl:
                    continue
                for ext, (rt, ad) in ext_map.items():
                    if ext in _multi_file_exts:
                        continue
                    if _defer_swf and ext == ".swf":
                        continue
                    if not pl.endswith(ext):
                        continue
                    if ext == ".bin" and wanted_adapter != "libretro-genesis":
                        continue
                    if ext == ".md":
                        if _MD_DOC_NAME_RE.search(pl):
                            continue
                        with z.open(info) as rf:
                            head = rf.read(0x120)
                        if len(head) < 0x110 or b"SEGA" not in head[0x100:0x110]:
                            continue
                    if ext == ".chd":
                        ad = _resolve_chd_adapter(p, wanted_adapter)
                    matches.append((p, info, ext, rt, ad))
                    break
            if len(matches) > 1:
                direct_paths = [
                    m[0] for m in matches
                    if posixpath.splitext(m[0].lower())[1] in itch_archive.DIRECT_EXTENSIONS
                ]
                if direct_paths:
                    chosen = itch_archive.native_member(
                        direct_paths,
                        fname,
                        wanted_adapter=wanted_adapter if wanted_adapter not in (None, "", "zip-inspect") else None,
                    )
                    if chosen is not None:
                        matches = [m for m in matches if m[0] == chosen]
                if len(matches) > 1 and wanted_adapter not in (None, "", "zip-inspect"):
                    by_ad = [m for m in matches if m[4] == wanted_adapter]
                    if len(by_ad) == 1:
                        matches = by_ad
                if len(matches) > 1 and len({m[4] for m in matches}) == 1 and matches[0][4].startswith("libretro-"):
                    stem = posixpath.splitext(posixpath.basename(fname.lower()))[0]
                    named = [
                        m for m in matches
                        if posixpath.basename(m[0].lower()) == stem
                        or posixpath.splitext(posixpath.basename(m[0].lower()))[0] == stem
                    ]
                    if len(named) == 1:
                        matches = named
                if len(matches) > 1 and {m[2] for m in matches} <= {".gb", ".gbc"}:
                    gbc = [m for m in matches if m[2] == ".gbc"]
                    if len(gbc) == 1:
                        matches = gbc
            if len(matches) == 1:
                p, info, ext, runtime, adapter = matches[0]
                return _extract_single_member(p, info, ext, runtime, adapter)

            # 2e. HTML5 web zip (index.html at root or one top-level directory deep)
            html_res = _try_extract_html5()
            if html_res is not None:
                return html_res

            # 2f. Wave 1-4 multi-file / auxiliary auto-detectors AFTER nested .cmx / single ROM / HTML5
            if wanted_adapter in (None, "", "zip-inspect"):
                if pck_entries:
                    return _extract_godot_pck(pck_entries)
                swf_entries = [
                    (p, zfiles[p]) for p in real_files if p.lower().endswith(".swf")
                ]
                if len(swf_entries) == 1:
                    p, info = swf_entries[0]
                    return _extract_single_member(p, info, ".swf", "couchmix-ruffle", "ruffle-swf")
                if disc_sheets:
                    return _extract_disc(disc_sheets)
                scummvm_entries = [p for p in real_files if p.lower().endswith(".scummvm")]
                if scummvm_entries:
                    return _extract_scummvm()
                if dosz_entries or conf_entries:
                    return _extract_dosbox(dosz_entries)

            raise Fail("invalid_cart", "this archive doesn't contain a supported Couchmix game", reason="bad_tree")
        except validate.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None
        finally:
            z.close()
    except validate.Refused as r:
        if os.path.lexists(dest_root_part):
            shutil.rmtree(dest_root_part, ignore_errors=True)
        raise Fail("invalid_cart", r.detail, reason=r.reason) from None
    except BaseException:
        if os.path.lexists(dest_root_part):
            shutil.rmtree(dest_root_part, ignore_errors=True)
        raise


def _parse_caps(raw):
    try:
        val = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise argparse.ArgumentTypeError(f"invalid --caps JSON: {e}") from None
    if not isinstance(val, dict):
        raise argparse.ArgumentTypeError("--caps must be a JSON object")
    return val


def main():
    p = argparse.ArgumentParser(description="Download, validate and install one cart.")
    p.add_argument("--url", default=None, help="the game's normalized URL")
    p.add_argument("--job-stdin", action="store_true",
                   help="read download job JSON (including auth headers) from stdin instead of --url")
    p.add_argument("--catalog-job", default=None,
                   help="path to a JSON job file (or '-' for stdin) for catalog/wrapped downloads")
    p.add_argument("--itch-job", default=None,
                   help="alias for --catalog-job for itch.io downloads")
    p.add_argument("--id", required=True)
    p.add_argument("--library", required=True)
    p.add_argument("--downloads", required=True)
    p.add_argument("--stall", type=float, default=30.0,
                   help="give up after this many seconds without progress, DNS included")
    p.add_argument("--max-bytes", type=int, default=None,
                   help="the largest cart to download (default: --caps' cart_bytes)")
    p.add_argument("--caps", type=_parse_caps, default={},
                   help="the validator's caps, as JSON: validate.CAPS's keys, any of them")
    p.add_argument("--reserve", type=int, default=256 * MiB,
                   help="free space to leave for saves and logs")
    p.add_argument("--progress-every", type=float, default=0.25)
    p.add_argument("--precheck-from", type=int, default=PRECHECK_FROM,
                   help="check a cart this big from its server before downloading it (see precheck)")
    p.add_argument("--front-flag", help="a file that's there while a game is in front: verify at --slow-rate")
    p.add_argument("--slow-rate", type=int, default=SLOW_RATE, help="bytes a second")
    p.add_argument("--allow-private", action="store_true",
                   help="allow loopback and private peer addresses (tests only)")
    a = p.parse_args()
    job = None
    job_path = a.catalog_job or a.itch_job
    if a.job_stdin or job_path:
        try:
            if a.job_stdin or job_path == "-":
                job = json.loads(sys.stdin.read())
            else:
                with open(job_path, "r", encoding="utf-8") as jf:
                    job = json.load(jf)
        except (OSError, ValueError) as e:
            p.error(f"invalid job JSON: {e}")
        if not isinstance(job, dict) or not job.get("identity_url") or not job.get("download_url"):
            p.error("job JSON must provide identity_url and download_url")
        ident = job["identity_url"]
        if urls.game_id(ident) != a.id:
            p.error("identity_url does not match --id")
        if not is_canonical_uri(ident) and urls.normalize(ident) != ident:
            p.error("identity_url must be normalized or a canonical source URI")
        urls.normalize(job["download_url"])
    else:
        if not a.url:
            p.error("--url is required unless --job-stdin or --catalog-job is used")
        if urls.normalize(a.url) != a.url or urls.game_id(a.url) != a.id:
            p.error("--url must be normalized and --id must be its id")

    fx = Fetch(a, job=job)

    def on_term(*_):
        # Not while installing (so "cancelled" never describes an installed
        # cart), and not once the outcome is being reported.
        if fx.committing or fx.reporting:
            return
        raise Cancelled()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    def watchdog():
        """The stall deadline, from outside the code that's stalled. Socket
        timeouts catch most stalls first; this catches the rest, DNS above
        all, by printing the outcome and leaving without unwinding."""
        while True:
            time.sleep(0.2)
            if fx.phase in ("verifying", "committing"):
                continue
            idle = time.monotonic() - fx.last_progress
            if idle <= a.stall + 1.0:
                continue
            if fx.phase == "body":
                state, err = "interrupted", error_dict("interrupted", f"no data from {fx.host} for {idle:.0f}s")
            elif fx.phase == "resolving":
                state, err = "failed", error_dict("offline", f"no answer looking up {fx.host} for {idle:.0f}s")
            else:
                state, err = "failed", error_dict("publisher_unavailable",
                                                  f"no answer from {fx.current_host()} for {idle:.0f}s")
            if finish(state, error=err, got=fx.got, total=fx.total):
                os._exit(EXIT[state])
            return

    threading.Thread(target=watchdog, daemon=True).start()
    try:
        try:
            sys.exit(fx.run())
        except OSError as e:
            # A full disk can turn up anywhere a file is written (the
            # sidecar, the part, the rename); the body loop catches its own.
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk is full") from None
            raise
    except Cancelled:
        fx.reporting = True
        finish("cancelled", got=fx.got, total=fx.total)
        sys.exit(EXIT["cancelled"])
    except Fail as f:
        fx.reporting = True
        if f.kind in DISCARD_PART and not f.keep_part:
            fx.discard()
        state = "interrupted" if f.kind == "interrupted" else "failed"
        extra = dict(f.extra)
        validation = extra.pop("validation", None)
        msg = {"error": error_dict(f.kind, f.detail, **extra), "got": fx.got, "total": fx.total}
        if validation is not None:
            msg["validation"] = validation
        finish(state, **msg)
        sys.exit(EXIT[state])
    except Exception as e:  # noqa: BLE001 -- a bug here still ends in a kind
        fx.reporting = True
        traceback.print_exc()
        finish("interrupted", error=error_dict("interrupted", f"internal error: {describe(e)}"),
               got=fx.got, total=fx.total)
        sys.exit(EXIT["interrupted"])


if __name__ == "__main__":
    main()
