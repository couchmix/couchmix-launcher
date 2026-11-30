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
archive directory and manifest. Unsupported carts can be refused before the full download.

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
import re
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import bundle, urls, validate  # noqa: E402

_CANONICAL_URI_RE = re.compile(
    r"^landrop://[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
)


def is_canonical_uri(value):
    """Return True if value is a canonical non-HTTP identity URI."""
    if not isinstance(value, str) or ".." in value:
        return False
    return _CANONICAL_URI_RE.fullmatch(value) is not None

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

EXIT = {
    "installed": 0,
    "up_to_date": 0,
    "checked": 0,
    "failed": 1,
    "interrupted": 2,
    "cancelled": 3,
}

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
    "runtime_unsupported", "bad_exec", "bad_env", "save_too_large",
}

# Throttle disk reads while a game is in front. PACE_LOOK is in seconds.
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

    def __init__(self, log, cond_for_url=None):
        super().__init__()
        self.log = log
        self.cond_for_url = None
        if isinstance(cond_for_url, str) and cond_for_url:
            try:
                self.cond_for_url = urls.normalize(cond_for_url)
            except urls.BadURL:
                self.cond_for_url = cond_for_url

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_u = urllib.parse.urlsplit(req.full_url)
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise RedirectRefused(f"redirected to a {scheme}: address ({newurl}); only http and https are followed")
        try:
            norm_new = urls.normalize(newurl)
        except urls.BadURL as e:
            raise Fail("access_denied", f"refused redirect to {newurl}: {e.detail}") from None
        if old_u.scheme.lower() == "https" and scheme == "http":
            raise Fail("secure_connection_failed", f"refused redirect from https to plain http ({newurl})")
        self.log.append(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            # Do not send validators from an old destination to a different redirect target.
            if not self.cond_for_url or norm_new != self.cond_for_url:
                for hdr in list(new.headers):
                    if hdr.lower() in ("if-none-match", "if-modified-since"):
                        new.remove_header(hdr)
                for hdr in list(new.unredirected_hdrs):
                    if hdr.lower() in ("if-none-match", "if-modified-since"):
                        new.unredirected_hdrs.pop(hdr, None)
            # urllib reads the whole redirect body (fp.read()) before it
            # follows the redirect: a 302 with an endless body would be read
            # into memory until the cap killed us. Closed, it reads as empty.
            fp.close()
        return new


def build_opener(hops, allow_private=False, cond_for_url=None):
    """http and https only (urlopen's default opener also reads file:// and
    ftp://), no proxies, our own redirect limit."""
    o = urllib.request.OpenerDirector()
    for h in (urllib.request.UnknownHandler(), SafeHTTPHandler(allow_private=allow_private),
              SafeHTTPSHandler(context=ssl.create_default_context(), allow_private=allow_private),
              Redirects(hops, cond_for_url=cond_for_url), urllib.request.HTTPDefaultErrorHandler(),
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
    def __init__(self, a):
        self.a = a
        self.url = a.url
        self.target_url = self.url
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
        self.etag = self.weak_etag = self.last_modified = None
        self.final_url = self.url
        self.hops = []
        self.prior_hops = []
        self.prior_insecure = False
        self.bundle = None
        self.expected_sha256 = None
        self.expected_size = None
        self.bundle_insecure = False
        self.updating = bool(getattr(a, "replace", False))
        self.allow_private = bool(getattr(a, "allow_private", False))
        self.prechecked = False
        # Verifying's pace: whether a game is in front (--front-flag), looked
        # at every PACE_LOOK s, and pace_mark (when, bytes read) as pacing began.
        self.slow = False
        self.slow_seen = None
        self.pace_mark = None

    @property
    def host(self):
        return urllib.parse.urlsplit(self.target_url).hostname or "?"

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

    def resolve(self, url=None):
        """Look the host up before urllib does, so a failure or a hung DNS
        server is reported as what it is. The watchdog covers the hang."""
        self.phase = "resolving"
        u = urllib.parse.urlsplit(url or self.target_url)
        host = u.hostname or "?"
        try:
            infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80),
                                       0, socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise classify_os(e, host, False) from None
        for _, _, _, _, sockaddr in infos:
            check_peer_ip(sockaddr[0], host, allow_private=self.allow_private)

    def request(self, have, sc):
        self.phase = "connecting"
        self.last_progress = time.monotonic()
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Accept": "*/*"}
        if have:
            headers["Range"] = f"bytes={have}-"
            headers["If-Range"] = sc.get("etag") or sc["last_modified"]
        req = urllib.request.Request(self.target_url, headers=headers)
        self.hops.clear()
        try:
            return build_opener(self.hops, allow_private=self.allow_private).open(req, timeout=self.a.stall)
        except urllib.error.HTTPError as e:
            if e.code == 416:
                return e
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
        req = urllib.request.Request(self.target_url, headers=headers)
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

    def _recover_dir(self):
        """Safely reconcile half-finished install/replace state in dest_dir."""
        backups = []
        root_parts = []
        try:
            names = sorted(os.listdir(self.dest_dir))
        except OSError:
            names = []
        for name in names:
            if name.startswith(".root-old-"):
                backups.append(os.path.join(self.dest_dir, name))
            elif name == "root.part" or name.startswith("root.part-"):
                root_parts.append(os.path.join(self.dest_dir, name))
        installed_new = self.installed + ".new"
        if backups and os.path.isfile(installed_new) and os.path.lexists(self.root) and not root_parts:
            try:
                os.replace(installed_new, self.installed)
                fsync_dir(self.dest_dir)
            except OSError as e:
                # Preserve installed.json.new and .root-old-* so recovery can be retried
                # without pairing the new root tree with the old receipt.
                raise Fail(
                    "interrupted",
                    f"couldn't finish previous install recovery: {e}",
                    keep_part=True,
                ) from None
        unlink(installed_new)
        for rp in root_parts:
            shutil.rmtree(rp, ignore_errors=True)
        if backups and not os.path.lexists(self.root) and os.path.isfile(self.installed):
            try:
                os.rename(backups[-1], self.root)
                backups.pop()
                fsync_dir(self.dest_dir)
            except OSError as e:
                raise Fail(
                    "interrupted",
                    f"couldn't restore previous install backup: {e}",
                    keep_part=True,
                ) from None
        for b in backups:
            shutil.rmtree(b, ignore_errors=True)

    def run(self):
        if getattr(self.a, "check_update", False):
            return self.check_update()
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
            self._recover_dir()
            emit(state="connecting")
            self.check_space()

            sc = self.load_sidecar()
            have = os.path.getsize(self.part) if os.path.exists(self.part) else 0
            if have and not (
                sc
                and sc.get("url") == self.url
                and bool(sc.get("updating")) == self.updating
                and (sc.get("etag") or sc.get("last_modified"))
            ):
                self.discard()  # can't resume safely without a validator
                have, sc = 0, None
            if have and sc.get("total") is not None and have > sc["total"]:
                self.discard()
                have, sc = 0, None
            if have and sc.get("cart_url"):
                resumed = self._revalidate_bundle_resume(have, sc)
                if resumed is None:
                    return 0  # up_to_date short-circuit already reported
                have, sc = resumed

            self.resolve()

            for attempt in range(2):
                try:
                    return self.transfer(have, sc, allow_bundle=not bool(self.bundle))
                except Restart:
                    if attempt:
                        raise Fail("interrupted", f"{self.host} keeps changing the file; try again") from None
                    self.discard()
                    self.prior_hops = []
                    self.prior_insecure = False
                    self.target_url = self.url
                    self.final_url = self.url
                    self.hops = []
                    self.bundle = None
                    self.expected_sha256 = None
                    self.expected_size = None
                    self.bundle_insecure = False
                    self.prechecked = False
                    have, sc = 0, None
                    self.resolve()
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
            cur_safe = set(self.hops)
            self.hops = [u for u in prior_hops if u not in cur_safe] + list(self.hops)
        if self.final_url == self.target_url and isinstance(sc.get("final_url"), str) and sc["final_url"]:
            self.final_url = sc["final_url"]

    def write_sidecar(self, started=None):
        write_json_atomic(self.side, {
            "url": self.url,
            "cart_url": self.target_url if self.bundle else None,
            "expected_sha256": self.expected_sha256,
            "expected_size": self.expected_size,
            "bundle": self.bundle,
            "bundle_insecure": self.bundle_insecure,
            "updating": self.updating,
            "etag": self.etag,
            "weak_etag": self.weak_etag,
            "last_modified": self.last_modified,
            "total": self.total,
            "final_url": self.final_url,
            "redirects": list(self.hops),
            "insecure": self.insecure(),
            "started": started if isinstance(started, (int, float)) else time.time(),
        })

    def _revalidate_bundle_resume(self, have, sc):
        """Re-check the bundle index before resuming a paused bundle cartridge so
        resume always follows the latest release and never loops on a removed cart."""
        cart_url = sc.get("cart_url")
        binfo = sc.get("bundle") if isinstance(sc.get("bundle"), dict) else None
        if not isinstance(cart_url, str):
            self.discard()
            return 0, None
        try:
            norm_cart = urls.normalize(cart_url)
        except urls.BadURL:
            self.discard()
            return 0, None
        if norm_cart != cart_url:
            self.discard()
            return 0, None

        self.target_url = self.url
        self.final_url = self.url
        self.resolve()

        cond = {}
        cond_for_url = None
        if binfo and binfo.get("base_url"):
            b_etag = binfo.get("etag") or binfo.get("weak_etag")
            b_lm = binfo.get("last_modified")
            if b_etag:
                cond["If-None-Match"] = b_etag
            elif b_lm:
                cond["If-Modified-Since"] = b_lm
            cond_for_url = binfo.get("final_url")

        code, h, self.final_url, resp = self._open_check(
            self.url,
            method="GET",
            headers=cond,
            cond_for_url=cond_for_url,
        )
        if (code == 304 and cond and self.final_url == cond_for_url
                and self._bundle_base_url() == binfo["base_url"]):
            rel = binfo.get("release")
            cur_rel = getattr(self.a, "current_release", None)
            if self.updating and cur_rel is not None and rel is not None and rel < cur_rel:
                raise Fail(
                    "invalid_cart",
                    f"bundle release {rel} is older than installed release {cur_rel}",
                    reason="rollback",
                )
            self.target_url = cart_url
            self.bundle = {**binfo, "redirects": list(self.hops)}
            self.expected_sha256 = sc.get("expected_sha256")
            self.expected_size = sc.get("expected_size")
            self.bundle_insecure = bool(sc.get("bundle_insecure"))
            self.final_url = self.target_url
            self.hops = []
            return have, sc

        if code == 304:
            # The index bytes can stay the same while a redirect moves the
            # base for its relative cart URL. Resolve the index again.
            code, h, self.final_url, resp = self._open_check(self.url)
            if code == 304:
                raise Fail("publisher_unavailable", "the server returned HTTP 304 for an unconditional bundle request",
                           keep_part=True)

        raw_etag = h.get("ETag")
        strong = raw_etag if raw_etag and not raw_etag.startswith("W/") else None
        weak = raw_etag if raw_etag and raw_etag.startswith("W/") else None
        lm = h.get("Last-Modified")
        ctype = (h.get("Content-Type") or "").lower()
        cl = h.get("Content-Length")
        total = int(cl) if cl and cl.strip().isdigit() else None
        if total is not None and total > bundle.BUNDLE_MAX and "json" not in ctype:
            resp.close()
            self.discard()
            self.hops = []
            self.target_url = self.url
            self.final_url = self.url
            return 0, None
        raw = self._read_bounded_bundle(resp, expected_total=total)
        if not bundle.looks_like_json(raw[:64], ctype):
            if raw[:4] == validate.ZIP_MAGIC:
                self.discard()
                self.hops = []
                self.target_url = self.url
                self.final_url = self.url
                return 0, None
            self.sniff(raw[:64], ctype)

        b = self._parse_bundle_bytes(raw)
        new_bundle = {
            "format": b["format"],
            "base_url": b["base_url"],
            "release": b["release"],
            "name": b["name"],
            "version": b["version"],
            "creator": b["creator"],
            "description": b["description"],
            "cart_url": b["cart"]["url"],
            "cart_sha256": b["cart"]["sha256"],
            "cart_size": b["cart"]["size"],
            "etag": strong,
            "weak_etag": weak,
            "last_modified": lm,
            "final_url": self.final_url,
            "redirects": list(self.hops),
            "insecure": self.insecure(),
        }
        if self.updating:
            cmp = bundle.compare_update(
                getattr(self.a, "current_sha256", None),
                getattr(self.a, "current_release", None),
                b,
            )
            if cmp == "rollback":
                raise Fail(
                    "invalid_cart",
                    f"bundle release {b['release']} is older than installed release {self.a.current_release}",
                    reason="rollback",
                )
            if cmp == "up_to_date":
                self.discard()
                finish(
                    "up_to_date",
                    size=new_bundle["cart_size"],
                    sha256=self.a.current_sha256,
                    etag=strong,
                    weak_etag=weak,
                    last_modified=lm,
                    final_url=self.final_url,
                    redirects=list(self.hops),
                    insecure=self.insecure(),
                    bundle=new_bundle,
                )
                return None

        self.bundle = new_bundle
        self.bundle_insecure = self.insecure()
        self.hops = []
        self.expected_sha256 = b["cart"]["sha256"]
        self.expected_size = b["cart"]["size"]
        if b["cart"]["url"] == cart_url and b["cart"]["sha256"] == sc.get("expected_sha256"):
            self.target_url = cart_url
            self.final_url = self.target_url
            return have, sc

        # Index now points at a newer/different cartridge: discard old partial and start fresh.
        self.discard()
        self.target_url = b["cart"]["url"]
        self.final_url = self.target_url
        self.etag = self.weak_etag = self.last_modified = None
        self.prior_hops = []
        self.prior_insecure = False
        self.prechecked = False
        if self.expected_size is not None:
            if self.expected_size > self.max_bytes:
                raise Fail(
                    "too_large",
                    f"the cartridge is {validate.mib(self.expected_size)}; the limit is {validate.mib(self.max_bytes)}",
                    size=self.expected_size,
                )
            self.check_space(self.expected_size)
        return 0, None

    def _open_check(self, url, method="GET", headers=None, cond_for_url=None):
        self.phase = "connecting"
        self.last_progress = time.monotonic()
        hdrs = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Accept": "*/*"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, headers=hdrs, method=method)
        self.hops.clear()
        try:
            resp = build_opener(
                self.hops,
                allow_private=self.allow_private,
                cond_for_url=cond_for_url,
            ).open(req, timeout=self.a.stall)
            final_url = getattr(resp, "url", None) or resp.geturl() or url
            code = getattr(resp, "status", None) or resp.getcode()
            return code, resp.headers, final_url, resp
        except urllib.error.HTTPError as e:
            final_url = getattr(e, "url", None) or e.geturl() or url
            if e.code == 304 or (method == "HEAD" and e.code in (405, 501)):
                hdr_out = e.headers
                e.close()
                return e.code, hdr_out, final_url, None
            raise classify_http(e.code, e.headers, self.current_host(), len(self.hops)) from None
        except RedirectRefused as e:
            raise classify_os(e, self.current_host(), False) from None
        except urllib.error.URLError as e:
            reason = e.reason if isinstance(e.reason, BaseException) else e
            raise classify_os(reason, self.current_host(), False) from None
        except (OSError, http.client.HTTPException) as e:
            raise classify_os(e, self.current_host(), False) from None

    def _read_bounded_bundle(self, resp, expected_total=None):
        if expected_total is not None and expected_total > bundle.BUNDLE_MAX:
            resp.close()
            raise Fail(
                "invalid_cart",
                f"bundle index is over {bundle.BUNDLE_MAX >> 10} KiB",
                reason="bundle_damaged",
            )
        buf = bytearray()
        try:
            while len(buf) <= bundle.BUNDLE_MAX:
                chunk = resp.read1(min(CHUNK, bundle.BUNDLE_MAX + 1 - len(buf)))
                if not chunk:
                    break
                self.last_progress = time.monotonic()
                buf += chunk
                if expected_total is not None and len(buf) > expected_total:
                    raise Fail("interrupted", f"{self.current_host()} sent more bytes than Content-Length")
        except (Fail, Cancelled):
            raise
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise classify_os(e, self.current_host(), True) from None
        finally:
            resp.close()
        if expected_total is not None and len(buf) < expected_total:
            raise Fail("interrupted", f"the connection closed after {len(buf)} of {expected_total} bytes")
        return bytes(buf)

    def _bundle_base_url(self):
        return bundle.resolve_base_url([self.url, *self.hops], fallback=self.final_url)

    def _parse_bundle_bytes(self, raw):
        orig_is_http = urllib.parse.urlsplit(self.url).scheme.lower() == "http"
        if not orig_is_http and self.insecure():
            raise Fail("secure_connection_failed", "an https bundle redirected to plain http")
        try:
            return bundle.parse(
                raw,
                base_url=self._bundle_base_url(),
                allow_http=orig_is_http,
                max_cart_bytes=self.max_bytes,
            )
        except bundle.NotABundle:
            raise Fail("not_a_cart", "this address is JSON, not a cartridge or bundle") from None
        except validate.Refused as r:
            if r.reason == "too_large":
                raise Fail("too_large", r.detail) from None
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None

    def _finish_bundle_check(self, raw, strong, weak, lm):
        b = self._parse_bundle_bytes(raw)
        b_meta = {
            "format": b["format"],
            "base_url": b["base_url"],
            "release": b["release"],
            "name": b["name"],
            "version": b["version"],
            "creator": b["creator"],
            "description": b["description"],
            "cart_url": b["cart"]["url"],
            "cart_sha256": b["cart"]["sha256"],
            "cart_size": b["cart"]["size"],
            "etag": strong,
            "weak_etag": weak,
            "last_modified": lm,
            "final_url": self.final_url,
            "redirects": list(self.hops),
            "insecure": self.insecure(),
        }
        cmp = bundle.compare_update(
            getattr(self.a, "current_sha256", None),
            getattr(self.a, "current_release", None),
            b,
        )
        if cmp == "up_to_date":
            finish(
                "checked",
                status="up_to_date",
                bundle_etag=strong,
                bundle_weak_etag=weak,
                bundle_last_modified=lm,
                final_url=self.final_url,
                insecure=self.insecure(),
                bundle=b_meta,
            )
            return 0
        if cmp == "rollback":
            finish(
                "checked",
                status="up_to_date",
                rollback_ignored=True,
                remote_release=b["release"],
                bundle_etag=strong,
                bundle_weak_etag=weak,
                bundle_last_modified=lm,
                final_url=self.final_url,
                insecure=self.insecure(),
            )
            return 0
        finish(
            "checked",
            status="update_available",
            release=b["release"],
            version=b["version"],
            name=b["name"],
            size=b["cart"]["size"],
            sha256=b["cart"]["sha256"],
            cart_url=b["cart"]["url"],
            bundle_etag=strong,
            bundle_weak_etag=weak,
            bundle_last_modified=lm,
            final_url=self.final_url,
            insecure=self.insecure(),
        )
        return 0

    def check_update(self):
        emit(state="connecting")
        self.resolve()
        cond = {}
        cur_etag = getattr(self.a, "current_etag", None)
        cur_lm = getattr(self.a, "current_last_modified", None)
        cur_size = getattr(self.a, "current_size", None)
        cur_final_url = getattr(self.a, "current_final_url", None)
        if cur_final_url:
            try:
                cur_final_url = urls.normalize(cur_final_url)
            except urls.BadURL:
                pass
        if cur_etag:
            cond["If-None-Match"] = cur_etag
        elif cur_lm:
            cond["If-Modified-Since"] = cur_lm

        source_kind = getattr(self.a, "source_kind", "url")
        if source_kind == "bundle":
            code, h, final_url, resp = self._open_check(
                self.url, method="GET", headers=cond, cond_for_url=cur_final_url
            )
            self.final_url = final_url
            if code == 304:
                finish("checked", status="up_to_date", final_url=self.final_url, insecure=self.insecure())
                return 0
            raw_etag = h.get("ETag")
            strong = raw_etag if raw_etag and not raw_etag.startswith("W/") else None
            weak = raw_etag if raw_etag and raw_etag.startswith("W/") else None
            lm = h.get("Last-Modified")
            ctype = (h.get("Content-Type") or "").lower()
            cl = h.get("Content-Length")
            total = int(cl) if cl and cl.strip().isdigit() else None
            if total is not None and total > bundle.BUNDLE_MAX and "json" not in ctype:
                try:
                    head = self._read_sniff(resp)
                except (OSError, http.client.HTTPException, ValueError) as e:
                    raise classify_os(e, self.current_host(), True) from None
                finally:
                    resp.close()
                if head[:4] != validate.ZIP_MAGIC:
                    self.sniff(head, ctype)
                if total > self.max_bytes:
                    raise Fail(
                        "too_large",
                        f"the cartridge is {validate.mib(total)}; the limit is {validate.mib(self.max_bytes)}",
                        size=total,
                    )
                finish(
                    "checked",
                    status="update_available",
                    size=total,
                    etag=strong,
                    weak_etag=weak,
                    last_modified=lm,
                    final_url=self.final_url,
                    insecure=self.insecure(),
                )
                return 0
            raw = self._read_bounded_bundle(resp, expected_total=total)
            if not bundle.looks_like_json(raw[:64], ctype):
                if raw[:4] == validate.ZIP_MAGIC:
                    size_val = total if total is not None else len(raw)
                    if size_val > self.max_bytes:
                        raise Fail(
                            "too_large",
                            f"the cartridge is {validate.mib(size_val)}; the limit is {validate.mib(self.max_bytes)}",
                            size=size_val,
                        )
                    finish(
                        "checked",
                        status="update_available",
                        size=size_val,
                        etag=strong,
                        weak_etag=weak,
                        last_modified=lm,
                        final_url=self.final_url,
                        insecure=self.insecure(),
                    )
                    return 0
                self.sniff(raw[:64], ctype)
            return self._finish_bundle_check(raw, strong, weak, lm)

        code, h, final_url, resp = self._open_check(
            self.url, method="HEAD", headers=cond, cond_for_url=cur_final_url
        )
        if resp is not None:
            resp.close()
        if code in (405, 501):
            code, h, final_url, resp = self._open_check(
                self.url,
                method="GET",
                headers={**cond, "Range": "bytes=0-0"},
                cond_for_url=cur_final_url,
            )
            if resp is not None:
                resp.close()
        self.final_url = final_url
        if code == 304:
            finish("checked", status="up_to_date", final_url=self.final_url, insecure=self.insecure())
            return 0
        if code not in (200, 206):
            raise classify_http(code, h, self.current_host(), len(self.hops))
        ctype = (h.get("Content-Type") or "").lower()
        if "html" in ctype:
            raise Fail("not_a_cart", "this address is a web page, not a cartridge", hint="web_page")
        if "json" in ctype:
            code, h, final_url, resp = self._open_check(
                self.url, method="GET", headers=cond, cond_for_url=cur_final_url
            )
            self.final_url = final_url
            if code == 304:
                finish("checked", status="up_to_date", final_url=self.final_url, insecure=self.insecure())
                return 0
            raw_etag = h.get("ETag")
            strong = raw_etag if raw_etag and not raw_etag.startswith("W/") else None
            weak = raw_etag if raw_etag and raw_etag.startswith("W/") else None
            lm = h.get("Last-Modified")
            cl = h.get("Content-Length")
            total = int(cl) if cl and cl.strip().isdigit() else None
            raw = self._read_bounded_bundle(resp, expected_total=total)
            if bundle.looks_like_json(raw[:64], ctype):
                return self._finish_bundle_check(raw, strong, weak, lm)
        raw_etag = h.get("ETag")
        strong = raw_etag if raw_etag and not raw_etag.startswith("W/") else None
        weak = raw_etag if raw_etag and raw_etag.startswith("W/") else None
        lm = h.get("Last-Modified")
        remote_size = None
        if code == 206:
            cr = content_range(h.get("Content-Range"))
            if cr is not None:
                remote_size = cr[2]
        else:
            cl = h.get("Content-Length")
            if cl and cl.strip().isdigit():
                remote_size = int(cl)
        if remote_size is not None and remote_size > self.max_bytes:
            raise Fail(
                "too_large",
                f"the cartridge is {validate.mib(remote_size)}; the limit is {validate.mib(self.max_bytes)}",
                size=remote_size,
            )
        norm_final = self.final_url
        try:
            norm_final = urls.normalize(self.final_url)
        except urls.BadURL:
            pass
        if cur_final_url and norm_final != cur_final_url:
            status = "update_available"
        elif cur_etag and raw_etag:
            status = "up_to_date" if raw_etag == cur_etag else "update_available"
        elif cur_lm and lm:
            if lm != cur_lm:
                status = "update_available"
            elif cur_size is not None and remote_size is not None and remote_size != cur_size:
                status = "update_available"
            else:
                status = "up_to_date"
        elif cur_size is not None and remote_size is not None and remote_size != cur_size:
            status = "update_available"
        else:
            status = "unknown"
        finish(
            "checked",
            status=status,
            size=remote_size,
            etag=strong,
            weak_etag=weak,
            last_modified=lm,
            final_url=self.final_url,
            insecure=self.insecure(),
        )
        return 0

    def _read_sniff(self, resp):
        head = bytearray()
        while len(head) < 4:
            chunk = resp.read1(CHUNK)
            if not chunk:
                break
            self.last_progress = time.monotonic()
            head += chunk
            if len(head) >= 4 and head[:4] in (validate.ZIP_MAGIC, validate.ELF_MAGIC):
                return bytes(head)
        stripped = bytes(head).removeprefix(b"\xef\xbb\xbf").lstrip()
        while not stripped and len(head) < 1024:
            chunk = resp.read1(CHUNK)
            if not chunk:
                break
            self.last_progress = time.monotonic()
            head += chunk
            stripped = bytes(head).removeprefix(b"\xef\xbb\xbf").lstrip()
        return bytes(head)

    def transfer(self, have, sc, allow_bundle=True):
        resp = self.request(have, sc)
        self.final_url = getattr(resp, "url", None) or resp.geturl() or self.target_url
        host = urllib.parse.urlsplit(self.final_url).hostname or self.host
        code = getattr(resp, "status", None) or resp.getcode()
        h = resp.headers
        etag = h.get("ETag")
        strong = etag if etag and not etag.startswith("W/") else None
        weak = etag if etag and etag.startswith("W/") else None
        last_mod = h.get("Last-Modified")

        if code == 416:
            resp.close()
            # Asked for bytes past the end: either we already have it all or
            # the file shrank. The sidecar's total says which.
            if have and sc and sc.get("total") == have:
                self.total, self.got = have, have
                self.etag, self.last_modified = sc.get("etag"), sc.get("last_modified")
                self.weak_etag = sc.get("weak_etag")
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
            self.weak_etag = sc.get("weak_etag") or weak
            self.restore_sidecar_hops(sc)
        elif code == 200:
            if have:
                if self.bundle:
                    resp.close()
                    raise Restart()
                self.discard()  # the server sent it all again (If-Range said it changed)
                self.prior_hops = []
                self.prior_insecure = False
                have = 0
            cl = h.get("Content-Length")
            self.total = int(cl) if cl and cl.strip().isdigit() else None
            self.etag, self.weak_etag, self.last_modified = strong, weak, last_mod
        else:
            resp.close()
            raise classify_http(code, h, host)

        if not allow_bundle and self.expected_size is not None and self.total is not None and self.total != self.expected_size:
            resp.close()
            raise Fail(
                "invalid_cart",
                f"cartridge size ({self.total}) doesn't match bundle index ({self.expected_size})",
                reason="hash_mismatch",
            )
        if self.total is not None and self.total > self.max_bytes:
            resp.close()
            raise Fail("too_large", f"the cartridge is {validate.mib(self.total)}; the limit is {validate.mib(self.max_bytes)}",
                       size=self.total)
        self.check_space((self.total - have) if self.total is not None else None)

        ctype = (h.get("Content-Type") or "").lower()
        initial = b""
        if code == 200 and not have:
            can_precheck_now = (
                not self.prechecked
                and self.total is not None
                and self.total >= self.a.precheck_from
                and (self.etag or self.last_modified)
                and "bytes" in (h.get("Accept-Ranges") or "").lower()
                and (not allow_bundle or (self.total > bundle.BUNDLE_MAX and "json" not in ctype))
            )
            if can_precheck_now:
                resp.close()
                self.prechecked = True
                self.precheck()
                return self.transfer(0, None, allow_bundle=False)

            try:
                initial = self._read_sniff(resp)
            except (OSError, http.client.HTTPException, ValueError) as e:
                resp.close()
                raise classify_os(e, self.current_host(), True) from None

            if allow_bundle and bundle.looks_like_json(initial, ctype):
                if self.total is not None and self.total > bundle.BUNDLE_MAX:
                    resp.close()
                    raise Fail(
                        "invalid_cart",
                        f"bundle index is over {bundle.BUNDLE_MAX >> 10} KiB",
                        reason="bundle_damaged",
                    )
                buf = bytearray(initial)
                try:
                    while len(buf) <= bundle.BUNDLE_MAX:
                        chunk = resp.read1(min(CHUNK, bundle.BUNDLE_MAX + 1 - len(buf)))
                        if not chunk:
                            break
                        self.last_progress = time.monotonic()
                        buf += chunk
                        if self.total is not None and len(buf) > self.total:
                            raise Restart()
                except (Fail, Cancelled, Restart):
                    resp.close()
                    raise
                except (OSError, http.client.HTTPException, ValueError) as e:
                    raise classify_os(e, self.current_host(), True) from None
                finally:
                    resp.close()
                if self.total is not None and len(buf) < self.total:
                    raise Fail("interrupted", f"the connection closed after {len(buf)} of {self.total} bytes")
                b = self._parse_bundle_bytes(bytes(buf))
                self.bundle = {
                    "format": b["format"],
                    "base_url": b["base_url"],
                    "release": b["release"],
                    "name": b["name"],
                    "version": b["version"],
                    "creator": b["creator"],
                    "description": b["description"],
                    "cart_url": b["cart"]["url"],
                    "cart_sha256": b["cart"]["sha256"],
                    "cart_size": b["cart"]["size"],
                    "etag": self.etag,
                    "weak_etag": self.weak_etag,
                    "last_modified": self.last_modified,
                    "final_url": self.final_url,
                    "redirects": list(self.hops),
                    "insecure": self.insecure(),
                }
                if self.updating:
                    cmp = bundle.compare_update(
                        getattr(self.a, "current_sha256", None),
                        getattr(self.a, "current_release", None),
                        b,
                    )
                    if cmp == "rollback":
                        raise Fail(
                            "invalid_cart",
                            f"bundle release {b['release']} is older than installed release {self.a.current_release}",
                            reason="rollback",
                        )
                    if cmp == "up_to_date":
                        self.discard()
                        finish(
                            "up_to_date",
                            size=self.bundle["cart_size"],
                            sha256=self.a.current_sha256,
                            etag=self.etag,
                            weak_etag=self.weak_etag,
                            last_modified=self.last_modified,
                            final_url=self.final_url,
                            redirects=list(self.hops),
                            insecure=self.insecure(),
                            bundle=self.bundle,
                        )
                        return 0
                self.bundle_insecure = self.insecure()
                self.target_url = b["cart"]["url"]
                self.expected_sha256 = b["cart"]["sha256"]
                self.expected_size = b["cart"]["size"]
                self.etag = self.weak_etag = self.last_modified = None
                self.hops = []
                self.prior_hops = []
                self.prior_insecure = False
                self.final_url = self.target_url
                self.prechecked = False
                if self.expected_size is not None:
                    if self.expected_size > self.max_bytes:
                        raise Fail(
                            "too_large",
                            f"the cartridge is {validate.mib(self.expected_size)}; the limit is {validate.mib(self.max_bytes)}",
                            size=self.expected_size,
                        )
                    self.check_space(self.expected_size)
                self.resolve()
                return self.transfer(0, None, allow_bundle=False)

            if initial[:4] != validate.ZIP_MAGIC:
                resp.close()
                self.sniff(initial, ctype)

            if (not self.prechecked
                    and self.total is not None
                    and self.total >= self.a.precheck_from
                    and (self.etag or self.last_modified)
                    and "bytes" in (h.get("Accept-Ranges") or "").lower()):
                resp.close()
                self.prechecked = True
                self.precheck()
                return self.transfer(0, None, allow_bundle=False)

        if not have:
            self.write_sidecar()
        elif sc and (list(self.hops) != sc.get("redirects") or self.insecure() != bool(sc.get("insecure"))
                     or self.final_url != sc.get("final_url") or self.bundle != sc.get("bundle")):
            self.write_sidecar(started=sc.get("started"))
        # A resumed download is hashed whole at verify instead: hashing the
        # part here, with the server's answer waiting and nothing for the
        # stall deadline to see, took longer than the deadline from ~2.7 GiB
        # on the Pi, and every retry started over.
        hasher = None if have else hashlib.sha256()
        return self.body(resp, have, hasher, ctype, initial=initial)

    def body(self, resp, have, hasher, ctype, initial=b""):
        self.got = have
        self.phase = "body"
        self.progress(force=True)
        sniff = b"" if not have and not initial else None
        since_space = since_sync = 0
        # Unbuffered: if the watchdog has to exit the process, what's on
        # disk is exactly what was written, a clean prefix to resume from.
        with open(self.part, "ab" if have else "wb", buffering=0) as f:
            try:
                pending_first = initial
                while True:
                    if pending_first:
                        chunk = pending_first
                        pending_first = b""
                    else:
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
                    if self.expected_size is not None and self.got + len(chunk) > self.expected_size:
                        raise Fail(
                            "invalid_cart",
                            f"cartridge exceeded bundle index size ({self.expected_size} bytes)",
                            reason="hash_mismatch",
                        )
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

    def _commit_root(self, res, size, sha):
        """Publish the tree and its installation receipt before discarding the download."""
        self.committing = True
        self.phase = "committing"
        installed_new = self.installed + ".new"
        installed_payload = {
            "version": 1,
            "url": self.url,
            "cart_url": self.target_url if self.bundle else None,
            "bundle": self.bundle,
            "size": size,
            "sha256": sha,
            "etag": self.etag,
            "weak_etag": self.weak_etag,
            "last_modified": self.last_modified,
            "final_url": self.final_url,
            "redirects": list(self.hops),
            "insecure": self.insecure(),
            "installed_at": time.time(),
            "source": {"kind": "bundle" if self.bundle else "url"},
            "validation": res,
        }

        old_backup = None
        try:
            # Stage installed.json.new before touching the live tree so ENOSPC
            # or serialization errors never leave self.root swapped without metadata.
            write_json_atomic(installed_new, installed_payload, sync=True)
            fsync_dir(self.dest_dir)
            if os.path.lexists(self.root):
                if os.path.exists(self.installed):
                    if not self.updating:
                        raise Fail("interrupted", "the game is installed already")
                    old_backup = os.path.join(self.dest_dir, f".root-old-{time.time_ns()}")
                    os.rename(self.root, old_backup)
                else:
                    shutil.rmtree(self.root)
            os.rename(self.root_part, self.root)
            fsync_dir(self.dest_dir)
            os.replace(installed_new, self.installed)
            fsync_dir(self.dest_dir)
            if old_backup and os.path.lexists(old_backup):
                shutil.rmtree(old_backup, ignore_errors=True)
                fsync_dir(self.dest_dir)
            unlink(self.part)
            unlink(self.side)
            fsync_dir(self.a.downloads)
        except FileNotFoundError:
            if old_backup and os.path.lexists(old_backup) and not os.path.lexists(self.root):
                try:
                    os.rename(old_backup, self.root)
                except OSError:
                    pass
            raise Fail("interrupted", "the game was removed from the library during the download") from None
        except OSError as e:
            if old_backup and os.path.lexists(old_backup) and not os.path.lexists(self.root):
                try:
                    os.rename(old_backup, self.root)
                except OSError:
                    pass
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk filled up while installing", keep_part=True) from None
            raise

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
        if self.expected_size is not None and size != self.expected_size:
            raise Fail(
                "invalid_cart",
                f"cartridge size ({size}) doesn't match bundle index ({self.expected_size})",
                reason="hash_mismatch",
            )
        if self.expected_sha256 is not None and sha != self.expected_sha256:
            raise Fail(
                "invalid_cart",
                "cartridge checksum doesn't match bundle index",
                reason="hash_mismatch",
            )
        cur_sha = getattr(self.a, "current_sha256", None)
        if self.updating and cur_sha and sha == cur_sha.lower():
            unlink(self.part)
            unlink(self.side)
            fsync_dir(self.a.downloads)
            finish(
                "up_to_date",
                size=size,
                sha256=sha,
                etag=self.etag,
                weak_etag=self.weak_etag,
                last_modified=self.last_modified,
                final_url=self.final_url,
                redirects=list(self.hops),
                insecure=self.insecure(),
                cart_url=self.target_url if self.bundle else None,
                bundle=self.bundle,
            )
            return 0

        def checked(done, total):
            self.check_progress(hashed + (done * size // total if total else size), to_check)

        res = validate.validate(self.part, url=self.url,
                                caps=self.caps, progress=checked)
        if not res["ok"]:
            raise Fail("invalid_cart", res["detail"], reason=res["reason"], validation=res)
        self.check_progress(hashed + size, to_check, force=True)
        self.install(res, size, sha, hashed + size, to_check)
        finish("installed", size=self.got, sha256=sha, etag=self.etag, weak_etag=self.weak_etag,
               last_modified=self.last_modified, final_url=self.final_url, redirects=list(self.hops),
               insecure=self.insecure(), validation=res,
               cart_url=self.target_url if self.bundle else None, bundle=self.bundle)
        return 0

    def install(self, res, size, sha, base, to_check):
        """The validated part, unpacked into library/<id>/root.part, then
        renamed to root, installed.json written, the part and its sidecar
        deleted, each step durable before the next. A cancel while it
        unpacks leaves the part to resume from; from the rename on, a
        SIGTERM is noted and ignored, so "cancelled" never describes an
        installed cart."""
        if os.path.lexists(self.root):
            if os.path.exists(self.installed):
                if not self.updating:
                    raise Fail("interrupted", "the game is installed already")
            else:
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
        return bool(getattr(self, "prior_insecure", False)) or bool(getattr(self, "bundle_insecure", False)) or any(
            urllib.parse.urlsplit(u).scheme.lower() == "http"
            for u in [self.url, self.target_url, *getattr(self, "prior_hops", ()), *self.hops]
        )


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
    p.add_argument("--url", required=True, help="the game's normalized URL")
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
    p.add_argument("--replace", action="store_true",
                   help="replace an already-installed cart atomically in place")
    p.add_argument("--check-update", action="store_true",
                   help="check the source URL for updates without modifying disk")
    p.add_argument("--current-sha256", default=None)
    p.add_argument("--current-etag", default=None)
    p.add_argument("--current-last-modified", default=None)
    p.add_argument("--current-size", type=int, default=None)
    p.add_argument("--current-release", type=int, default=None)
    p.add_argument("--current-final-url", default=None)
    p.add_argument("--source-kind", choices=("url", "bundle"), default="url")
    a = p.parse_args()
    if urls.normalize(a.url) != a.url or urls.game_id(a.url) != a.id:
        p.error("--url must be normalized and --id must be its id")

    fx = Fetch(a)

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
        if not a.check_update and f.kind in DISCARD_PART and not f.keep_part:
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
