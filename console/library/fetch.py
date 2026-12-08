#!/usr/bin/env python3
"""couchmix_fetch: resolve a cartridge URL, fetch its metadata and install the validated .cmx.

The supervisor runs one of these per download, in a systemd scope with a low
CPU weight and a memory cap, and reads its stdout: one JSON object per line.

  {"state": "connecting"}
  {"state": "metadata", "meta": {...}, "manifest": {...}, "size": N|null, "release": N|null, "cover": "cover.png"|null,
   "kind": "game"|"addon", "manifest_id": "com.example.blocks", "addon_for": id|null, "parent": gid|null}
  {"state": "downloading", "got": N, "total": N|null, "rate": bytes/s}   <= ~4/s
  {"state": "verifying", "got": N, "total": N, "checked": N, "to_check": N}   <= ~4/s
  {"state": "installed", "size", "sha256", "etag", "weak_etag", "last_modified",
   "final_url", "cart_url", "release", "cover", "redirects", "insecure", "validation",
   "parent"}   parent: an add-on's game's gid, as metadata said (null for a game, or an update)
  {"state": "failed"|"interrupted", "error": {"kind", "retryable", "detail", ...}, "got", "total"}
  {"state": "cancelled", "got", "total"}

The last line is the outcome; the exit code says the same thing (0
installed/up_to_date/checked, 1 failed, 2 interrupted, 3 cancelled).

An add-on (manifest "addon") attaches to an installed game whose manifest
"id" is its "addon"."for". The store says which games there are in
--context, a JSON file: {"games": [{"gid", "manifest_id", "name"}], the
installed games; "attached": {parent gid: [{"gid", "manifest_id", "name"}]},
the add-ons each already has; "parent": a gid or null, the game this
record is pinned to}. The worker picks the game once the manifest is in,
before the cart's download, and says it as metadata's "parent"; or fails:
addon_needs_game (no such game installed; retryable, once it is),
addon_ambiguous (more than one copy of it, and no pin), addon_id_taken
(the game has an add-on with this id already), addon_wrong_game (pinned
to a game this isn't an add-on for, or pinned and a game, not an add-on).
An update (--replace) and --check-update refuse a manifest whose kind,
"addon"."for" or "id" isn't the installed manifest.json's (an installed
one with no id may gain one): identity_changed, and the installed version
stays. A candidate that exceeds the console's hardware profile is skipped.
If a probe recovers during an update, the supervisor puts the new profile
in --context and the worker checks again before replacing the old release.

Files:
  downloads/<id>.part            the .cmx download so far
  downloads/<id>.json            resume metadata (URL, manifest cache, cart validator, total)
  library/<id>/root/             the unpacked .cmx game tree (the game's /app)
  library/<id>/manifest.json     the validated manifest beside root/
  library/<id>/installed.json    what root/ was unpacked from (size, sha256, validation)
  library/<id>/cover.{png,jpg}   optional cover image from the cart or its publisher

Every hop is http or https, at most 5 redirects, no https -> http downgrade,
private peer IPs require a live, scoped developer grant or the test-only --allow-private flag.

  fetch.py --url URL --id ID --library DIR --downloads DIR [options]
"""

import argparse
import collections
import email.utils
import errno
import fcntl
import hashlib
import http.client
import ipaddress
import json
import math
import os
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
from library import Fail, catalog, commit_install_metadata, dev_publisher, urls, validate  # noqa: E402
from runner import cart_prefix, hardware, manifest as mf  # noqa: E402

MiB = 1 << 20
USER_AGENT = "Couchmix-console/0.4 (+couchmix_fetch)"
MAX_REDIRECTS = 5
CHUNK = 64 * 1024
SPACE_CHECK_EVERY = 4 * MiB
SYNC_EVERY = 4 * MiB
BLOCK = 4096
fdatasync = getattr(os, "fdatasync", os.fsync)  # macOS has no fdatasync

EXIT = {
    "installed": 0,
    "up_to_date": 0,
    "checked": 0,
    "catalog": 0,
    "failed": 1,
    "interrupted": 2,
    "cancelled": 3,
}

RETRYABLE = {
    "offline": True, "host_not_found": True, "publisher_unavailable": True,
    "not_found": False, "access_denied": False, "secure_connection_failed": False,
    "too_many_redirects": False, "not_a_cart": False, "too_large": False,
    "no_space": True, "interrupted": True, "invalid_cart": False,
    "invalid_catalog": False,
    "addon_needs_game": True, "addon_ambiguous": False, "addon_id_taken": False,
    "addon_wrong_game": False, "identity_changed": False,
}

DISCARD_PART = {"not_a_cart", "too_large", "invalid_cart", "invalid_catalog", "no_space",
                "addon_ambiguous", "addon_id_taken", "addon_wrong_game", "identity_changed"}

SLOW_RATE = 8 * MiB
PACE_LOOK = 0.25


class Cancelled(BaseException):
    """Raised by SIGTERM handler; BaseException so except Exception never swallows it."""


class Restart(Exception):
    """The server's copy changed or it ignored our Range: start over."""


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


def _check_endpoint(grant, host, port, sockaddr, allow_private):
    if grant and not allow_private:
        if not dev_publisher.allowed(grant, host, port, sockaddr[0], sockaddr[1]):
            raise Fail("access_denied", "this private publisher has no matching active development session")
    else:
        check_peer_ip(sockaddr[0], host, allow_private=allow_private)


def _connect_checked(host, port, timeout, source_address=None, allow_private=False, grant=None):
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError("getaddrinfo returned an empty result")
    for _, _, _, _, sockaddr in infos:
        _check_endpoint(grant, host, port, sockaddr, allow_private)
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
    grant = None
    allow_private = False

    def connect(self):
        self.sock = _connect_checked(self.host, self.port, self.timeout,
                                     self.source_address, self.allow_private, self.grant)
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
    def __init__(self, allow_private=False, grant=None):
        super().__init__()
        self.grant = grant
        self.allow_private = allow_private

    def http_open(self, req):
        grant = self.grant if dev_publisher.scope(req.full_url) == self.grant else None
        return self.do_open(self._conn, req, grant=grant)

    def _conn(self, host, *, grant=None, **kwargs):
        c = SafeHTTPConnection(host, **kwargs)
        c.grant = grant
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

    def __init__(self, log, cond_for_url=None, validators=None, grant=None):
        super().__init__()
        self.grant = grant
        self.log = log
        self.validators = validators
        self.cond_for_url = None
        if isinstance(cond_for_url, str) and cond_for_url:
            try:
                self.cond_for_url = urls.normalize(cond_for_url)
            except urls.BadURL:
                self.cond_for_url = cond_for_url

    def http_request(self, req):
        # urllib calls this for the initial request and for every redirect.
        # An unredirected header belongs only to this exact resource.
        if self.validators and urls.normalize(req.full_url) == self.cond_for_url:
            for name, value in self.validators.items():
                req.add_unredirected_header(name, value)
        return req

    https_request = http_request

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
        if self.grant and dev_publisher.scope(norm_new) != self.grant:
            raise Fail("access_denied", "a LAN publisher redirected outside its authorized project")
        self.log.append(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            if not self.cond_for_url or norm_new != self.cond_for_url:
                for hdr in list(new.headers):
                    if hdr.lower() in ("if-none-match", "if-modified-since"):
                        new.remove_header(hdr)
                for hdr in list(new.unredirected_hdrs):
                    if hdr.lower() in ("if-none-match", "if-modified-since"):
                        new.unredirected_hdrs.pop(hdr, None)
            fp.close()
        return new


def build_opener(hops, allow_private=False, cond_for_url=None, *, validators=None, grant=None):
    """http and https only, no proxies, our own redirect limit."""
    o = urllib.request.OpenerDirector()
    for h in (urllib.request.UnknownHandler(), SafeHTTPHandler(allow_private=allow_private, grant=grant),
              SafeHTTPSHandler(context=ssl.create_default_context(), allow_private=allow_private),
              Redirects(hops, cond_for_url=cond_for_url, validators=validators, grant=grant), urllib.request.HTTPDefaultErrorHandler(),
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
        pass


def emit(**msg):
    with _out_lock:
        if not _finished:
            _write(json.dumps(msg) + "\n")


def finish(state, **msg):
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
        ra = (headers.get("Retry-After", "") if headers else "").strip()
        if ra and len(ra) <= 10 and ra.isascii() and ra.isdigit():
            extra["retry_after"] = int(ra)
        elif ra and len(ra) <= 64:
            try:
                when = email.utils.parsedate_to_datetime(ra)
                if when.tzinfo is not None:
                    extra["retry_after"] = max(0, math.ceil(when.timestamp() - time.time()))
            except (ValueError, OverflowError, OSError):
                pass
        what = "is rate limiting downloads" if code == 429 else "had an error"
        return Fail("publisher_unavailable", f"{host} {what} (HTTP {code})", **extra)
    if 300 <= code < 400:
        if hops >= MAX_REDIRECTS:
            return Fail("too_many_redirects", f"more than {MAX_REDIRECTS} redirects, the last from {host}")
        return Fail("too_many_redirects", f"{host} sent a redirect that can't be followed (HTTP {code})")
    return Fail("not_found", f"{host} didn't serve the file (HTTP {code})")


def classify_os(e, host, in_body):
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
        if e.verify_code in (9, 10):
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
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp, path)


def write_bytes_atomic(path, data, sync=False):
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(data)
        if sync:
            f.flush()
            os.fsync(f.fileno())
    os.replace(tmp, path)


def unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


# ─── the download ─────────────────────────────────────────────────────────

OpenCart = collections.namedtuple("OpenCart", ("headers", "final_url", "response", "hops", "prefix"))


class Fetch:
    def __init__(self, a):
        self.a = a
        self.url = a.url
        self.target_url = self.url
        self.local_cart = getattr(a, "local_cart", None)
        self.part = self.local_cart or os.path.join(a.downloads, a.id + ".part")
        self.side = os.path.join(a.downloads, a.id + ".json")
        self.catalog_path = os.path.join(a.downloads, a.id + ".catalog.json")
        self.dest_dir = os.path.join(a.library, a.id)
        self.root = os.path.join(self.dest_dir, "root")
        self.root_part = os.path.join(self.dest_dir, "root.part")
        self.manifest_file = os.path.join(self.dest_dir, "manifest.json")
        self.installed = os.path.join(self.dest_dir, "installed.json")
        self.caps = {**validate.CAPS, **(getattr(a, "caps", None) or {})}
        self.max_bytes = self.caps["cart_bytes"]
        self.got = 0
        self.total = None
        self.last_check = 0.0
        self.phase = "resolving"
        self.committing = False
        self.reporting = False
        self.last_progress = time.monotonic()
        self.samples = collections.deque()
        self.last_emit = 0.0

        # Source manifest state (sidecar or embedded)
        self.manifest_obj = None
        self.manifest_sha256 = None
        self.manifest_base_url = None
        self.manifest_etag = None
        self.manifest_weak_etag = None
        self.manifest_last_modified = None
        self.manifest_final_url = self.url
        self.manifest_hops = []
        self.manifest_insecure = False
        self.release = None
        self.expected_sha256 = None
        self.expected_size = None
        self.cover_url = None
        self.cover_name = None
        self.cover_note = None

        # Cart (.cmx) transfer state
        self.cart_etag = self.cart_weak_etag = self.cart_last_modified = None
        self.final_url = self.url
        self.open_cart = None  # fresh install: HTTP response already positioned after its metadata
        self.hops = []
        self.prior_hops = []
        self.prior_insecure = False

        self.context = load_context(getattr(a, "context", None))
        self.parent = None  # an add-on's game, once resolve_parent has picked it

        self.updating = bool(getattr(a, "replace", False))
        self.allow_catalog = bool(getattr(a, "allow_catalog", False)) and not self.updating and not self.local_cart
        self.allow_private = bool(getattr(a, "allow_private", False))
        self.slow = False
        self.slow_seen = None
        self.pace_mark = None

    @property
    def host(self):
        return urllib.parse.urlsplit(self.target_url).hostname or "?"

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
            with open(self.side, encoding="utf-8") as f:
                sc = json.load(f)
            return sc if isinstance(sc, dict) else None
        except (OSError, ValueError, RecursionError):
            return None

    def discard(self):
        unlink(self.part)
        unlink(self.side)

    def check_space(self, more=None):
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
        self.phase = "resolving"
        u = urllib.parse.urlsplit(url or self.target_url)
        host = u.hostname or "?"
        port = u.port or (443 if u.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(u.hostname, port, 0, socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise classify_os(e, host, False) from None
        grant = dev_publisher.for_request(self.url, url or self.target_url)
        for _, _, _, _, sockaddr in infos:
            _check_endpoint(grant, host, port, sockaddr, self.allow_private)

    def _open(self, url, method="GET", headers=None, cond_for_url=None, *, probe=False):
        self.phase = "connecting"
        self.last_progress = time.monotonic()
        hdrs = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", "Accept": "*/*"}
        validators = {}
        for name, value in (headers or {}).items():
            if (name.lower() in ("if-none-match", "if-modified-since")
                    or cond_for_url and name.lower() in ("range", "if-range")):
                validators[name] = value
            else:
                hdrs[name] = value
        req = urllib.request.Request(url, headers=hdrs, method=method)
        self.hops.clear()
        try:
            resp = build_opener(
                self.hops,
                allow_private=self.allow_private,
                cond_for_url=cond_for_url or url,
                validators=validators,
                grant=dev_publisher.for_request(self.url, url),
            ).open(req, timeout=self.a.stall)
            final_url = getattr(resp, "url", None) or resp.geturl() or url
            code = getattr(resp, "status", None) or resp.getcode()
            return code, resp.headers, final_url, resp
        except urllib.error.HTTPError as e:
            final_url = getattr(e, "url", None) or e.geturl() or url
            if e.code in (304, 416) or (probe and e.code in (403, 404, 410)):
                hdr_out = e.headers
                e.close()
                return e.code, hdr_out, final_url, None
            e.close()
            raise classify_http(e.code, e.headers, self.current_host(), len(self.hops)) from None
        except RedirectRefused as e:
            raise classify_os(e, self.current_host(), False) from None
        except urllib.error.URLError as e:
            reason = e.reason if isinstance(e.reason, BaseException) else e
            raise classify_os(reason, self.current_host(), False) from None
        except (OSError, http.client.HTTPException) as e:
            raise classify_os(e, self.current_host(), False) from None

    def _read_bounded(self, resp, limit, *, expected_total=None, too_large_fn=None, initial=b""):
        if expected_total is not None and expected_total > limit:
            resp.close()
            raise too_large_fn()
        buf = bytearray(initial)
        try:
            while len(buf) <= limit:
                chunk = resp.read1(min(CHUNK, limit + 1 - len(buf)))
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
        if len(buf) > limit:
            raise too_large_fn()
        if expected_total is not None and len(buf) < expected_total:
            raise Fail("interrupted", f"the connection closed after {len(buf)} of {expected_total} bytes")
        return bytes(buf)

    def _read_sniff(self, resp):
        head = bytearray()
        while len(head) < 4:
            chunk = resp.read1(4 - len(head))
            if not chunk:
                break
            self.last_progress = time.monotonic()
            head += chunk
            if len(head) >= 4 and head[:4] in (validate.ZIP_MAGIC, validate.ELF_MAGIC):
                return bytes(head)
        stripped = bytes(head).removeprefix(b"\xef\xbb\xbf").lstrip()
        while not stripped and len(head) < 1024:
            chunk = resp.read1(1024 - len(head))
            if not chunk:
                break
            self.last_progress = time.monotonic()
            head += chunk
            stripped = bytes(head).removeprefix(b"\xef\xbb\xbf").lstrip()
        return bytes(head)

    def _manifest_insecure(self, url, hops):
        return any(urllib.parse.urlsplit(u).scheme.lower() == "http" for u in [url, *hops])

    def _invalid_manifest(self, refusal, obj):
        res = {"ok": False, "reason": refusal.reason, "detail": refusal.detail,
               "manifest": obj, "meta": validate.page_meta(obj, self.url)}
        return Fail("invalid_cart", refusal.detail, reason=refusal.reason, validation=res)

    def _parse_manifest_bytes(self, raw, base_url, *, probe=False):
        try:
            obj = mf.loads(raw)
        except mf.Refused as r:
            raise self._invalid_manifest(r, None) from None
        if probe and obj.keys().isdisjoint(("couchmix", "cart", "exec", "addon")):
            return None
        try:
            return mf.parse_remote(
                obj,
                base_url=base_url,
                allow_http=self.url.startswith("http://"),
                max_cart_bytes=self.max_bytes,
            )
        except mf.Refused as r:
            if r.reason == "too_large":
                raise Fail("too_large", r.detail) from None
            raise self._invalid_manifest(r, obj) from None

    def _prefix(self, resp, initial, *, include_cover):
        """Read exactly the local entries requested, keeping the bytes for a full download."""
        buf = bytearray()

        def read(n):
            nonlocal initial
            if len(buf) + n > self.max_bytes:
                raise Fail("too_large", f"the cartridge exceeds the {validate.mib(self.max_bytes)} limit")
            if initial:
                chunk, initial = initial[:n], initial[n:]
            else:
                chunk = resp.read1(min(CHUNK, n)) if n else b""
            if chunk:
                self.last_progress = time.monotonic()
                buf.extend(chunk)
            elif n and getattr(resp, "length", 0):
                raise Fail("interrupted", "the connection closed before the cartridge metadata arrived")
            return chunk

        try:
            obj, cover = cart_prefix.read_prefix(read, min(self.caps["manifest_bytes"], mf.MANIFEST_MAX),
                                                 validate.COVER_MAX, include_cover=include_cover)
        except mf.Refused as r:
            raise self._invalid_manifest(r, r.manifest) from None
        return obj, cover, buf

    def _check_embedded(self, expected, embedded):
        try:
            cart_prefix.check_contract(expected, embedded)
        except mf.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None

    def fetch_embedded_cover(self, remote):
        """Read a sidecar cart's embedded artwork for a catalog preview."""
        _, bare, _ = self._metadata_request(remote["cart"]["url"], "cart", include_cover=True)
        self._check_embedded(remote["manifest"], bare["manifest"])
        return bare["cover_bytes"]

    def fetch_manifest(self, *, cond_headers=None, cond_for_url=None, include_cover=True, keep_cart=False,
                       prefer_bare=False):
        """Resolve the entered URL on each install or check. Validators belong to their final URL."""
        options = dict(cond_headers=cond_headers, cond_for_url=cond_for_url or self.url, include_cover=include_cover,
                       keep_cart=keep_cart)
        sibling = urls.manifest_url(self.url)
        if sibling != self.url:
            if not prefer_bare and "?" not in self.url:
                result = self._metadata_request(sibling, "probe", **options)
                if result is not None:
                    return result
            try:
                return self._metadata_request(self.url, "cart", **options)
            except Fail as exc:
                # Publishing a sidecar can move a previously bare cart to a versioned URL.
                if prefer_bare and exc.kind == "not_found" and "?" not in self.url:
                    result = self._metadata_request(sibling, "probe", include_cover=include_cover)
                    if result is not None:
                        return result
                raise
        return self._metadata_request(self.url, "source", probe_sidecar=not prefer_bare, **options)

    def _bare_remote(self, resp, initial, url, base_url, total, include_cover):
        if total is not None and total > self.max_bytes:
            raise Fail("too_large", f"the cartridge exceeds the {validate.mib(self.max_bytes)} limit", size=total)
        obj, cover, prefix = self._prefix(resp, initial, include_cover=include_cover)
        m = mf.Manifest(obj)
        cover_url = cover_note = None
        if isinstance(m.cover, str) and m.cover.lower().startswith(("http://", "https://")):
            cover_url, cover_note = mf.resolve_cover(obj, base_url, allow_http=self.url.startswith("http://"))
        return dict(bare=True, manifest=obj, manifest_sha256=mf.manifest_sha256(obj), base_url=base_url,
                    release=m.release, save_max=m.save_max, kind=m.kind, id=m.id, addon_for=m.addon_for, hardware=m.hardware,
                    cart=dict(url=url, size=total, sha256=None),
                    cover_bytes=cover, cover_url=cover_url, cover_note=cover_note), prefix

    def _metadata_request(self, url, mode, *, cond_headers=None, cond_for_url=None,
                          include_cover=True, keep_cart=False, probe_sidecar=True):
        self.target_url = url
        self.resolve(url)
        code, h, final_url, resp = self._open(url, headers=cond_headers, cond_for_url=cond_for_url,
                                             probe=mode == "probe")
        hops = list(self.hops)
        base_url = mf.resolve_base_url([url, *hops], fallback=final_url)
        info = {"final_url": final_url, "base_url": base_url, "hops": hops,
                "insecure": self._manifest_insecure(url, hops)}
        if self.url.startswith("https://") and info["insecure"]:
            if resp is not None:
                resp.close()
            raise Fail("secure_connection_failed", "an https source redirected to plain http")
        if mode == "probe" and code in (403, 404, 410):
            return None
        if code not in (200, 304):
            if resp is not None:
                resp.close()
            raise classify_http(code, h, self.current_host(), len(hops))
        etag = h.get("ETag")
        info.update(etag=etag if etag and not etag.startswith("W/") else None,
                    weak_etag=etag if etag and etag.startswith("W/") else None,
                    last_modified=h.get("Last-Modified"))
        ctype = h.get("Content-Type") or ""
        cl = h.get("Content-Length")
        total = int(cl) if cl and cl.strip().isdigit() else None
        limit = min(self.caps["manifest_bytes"], mf.MANIFEST_MAX)
        try:
            initial = self._read_sniff(resp) if code == 200 else b""
            is_zip = initial.startswith(validate.ZIP_MAGIC)
            final = urls.normalize(final_url)
            if (mode == "source" and probe_sidecar and not urls.cart_url_from_manifest(url) and (is_zip or code == 304)
                    and urls.manifest_url(final) != final and "?" not in final):
                # A vanity link led to a cart: try its sibling, retaining the original body on a miss.
                result = self._metadata_request(urls.manifest_url(final), "probe", cond_headers=cond_headers,
                                                cond_for_url=cond_for_url, include_cover=include_cover)
                if result is not None:
                    return result
                self.target_url, self.hops = url, hops
            if code == 304:
                if not cond_headers:
                    raise Fail("publisher_unavailable", "unexpected HTTP 304 for a manifest request")
                return "not_modified", None, info
            if is_zip:
                if mode == "probe":
                    return None
                if mode == "source" and urls.cart_url_from_manifest(url):
                    raise Fail("not_a_cart", "this address serves a .cmx instead of its manifest")
                remote, prefix = self._bare_remote(resp, initial, url, base_url, total, include_cover)
                if keep_cart:
                    self.open_cart = OpenCart(h, final_url, resp, list(hops), prefix)
            else:
                if mode == "probe" and not initial.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
                    return None
                if mode == "cart" or not mf.looks_like_json(initial, ctype):
                    self.sniff(initial, ctype.lower())

                def too_large():
                    return Fail("invalid_cart", f"manifest is over {limit >> 10} KiB", reason="manifest_damaged")

                can_catalog = self.allow_catalog and mode == "source" and not urls.cart_url_from_manifest(url)
                if can_catalog:
                    def too_large_catalog():
                        return Fail("too_large", "catalog is over 4 MiB")

                    raw = self._read_bounded(
                        resp,
                        catalog.CATALOG_MAX,
                        expected_total=total,
                        too_large_fn=too_large_catalog,
                        initial=initial,
                    )
                    if len(raw) > limit:
                        try:
                            doc = catalog.parse_catalog(raw, self.url)
                        except Fail:
                            if b'"couchmix_catalog"' in raw:
                                raise
                            raise too_large() from None
                        write_bytes_atomic(self.catalog_path, raw)
                        return "catalog", doc, info
                    try:
                        obj = mf.loads(raw)
                    except mf.Refused as r:
                        raise self._invalid_manifest(r, None) from None
                    if "couchmix_catalog" in obj:
                        doc = catalog.parse_catalog(raw, self.url)
                        write_bytes_atomic(self.catalog_path, raw)
                        return "catalog", doc, info
                    try:
                        remote = mf.parse_remote(
                            obj,
                            base_url=base_url,
                            allow_http=self.url.startswith("http://"),
                            max_cart_bytes=self.max_bytes,
                        )
                    except mf.Refused as r:
                        if r.reason == "too_large":
                            raise Fail("too_large", r.detail) from None
                        raise self._invalid_manifest(r, obj) from None
                else:
                    raw = self._read_bounded(resp, limit, expected_total=total, too_large_fn=too_large, initial=initial)
                    remote = self._parse_manifest_bytes(raw, base_url, probe=mode == "probe")
                    if remote is None:
                        return None
        except mf.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason) from None
        except (OSError, http.client.HTTPException) as e:
            raise classify_os(e, self.current_host(), True) from None
        finally:
            if resp is not None and (not self.open_cart or self.open_cart.response is not resp):
                resp.close()
        return "ok", remote, info

    def _fetch_cover(self, cover_url, cover_note, *, embedded=None, sync=True):
        """Fetch optional cover image from cover_url. Never fails the download;
        returns (local_filename_or_None, note_or_None)."""
        if cover_note:
            return None, cover_note
        if not cover_url and embedded is None:
            if not self.updating:
                self._remove_covers()
            return None, None
        orig_is_http = urllib.parse.urlsplit(self.url).scheme.lower() == "http"
        if cover_url and not orig_is_http and cover_url.startswith("http://"):
            return None, "the cover link uses plain http, which isn't allowed for an https game"
        prev_target = self.target_url
        try:
            data = embedded
            if data is None:
                self.target_url = cover_url
                self.resolve(cover_url)
                code, h, _, resp = self._open(cover_url, method="GET")
                if code != 200 or resp is None:
                    if resp is not None:
                        resp.close()
                    return None, f"couldn't download the cover image (HTTP {code})"
                cl = h.get("Content-Length")
                total = int(cl) if cl and cl.strip().isdigit() else None
                data = self._read_bounded(
                    resp,
                    validate.COVER_MAX,
                    expected_total=total,
                    too_large_fn=lambda: Fail(
                        "too_large",
                        f"the cover image is over {validate.mib(validate.COVER_MAX)}",
                    ),
                )
            if not data.startswith(validate.IMAGE_MAGIC):
                return None, "the cover image isn't a PNG or JPEG"
            suffix = ".png" if data.startswith(b"\x89PNG") else ".jpg"
            final_name = "cover" + suffix
            if self.updating:
                staged_name = "cover.new" + suffix
                write_bytes_atomic(os.path.join(self.dest_dir, staged_name), data, sync=sync)
                return final_name, None
            other = "cover.jpg" if suffix == ".png" else "cover.png"
            write_bytes_atomic(os.path.join(self.dest_dir, final_name), data, sync=sync)
            unlink(os.path.join(self.dest_dir, other))
            if sync:
                fsync_dir(self.dest_dir)
            return final_name, None
        except Cancelled:
            raise
        except Fail as f:
            return None, f"couldn't download the cover image ({f.detail})"
        except OSError as e:
            return None, f"couldn't save the cover image ({e})"
        finally:
            self.target_url = prev_target

    def _remove_covers(self):
        for name in ("cover.png", "cover.jpg"):
            unlink(os.path.join(self.dest_dir, name))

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
        manifest_new = self.manifest_file + ".new"
        if backups and os.path.isfile(installed_new) and os.path.lexists(self.root) and not root_parts:
            try:
                commit_install_metadata(self.dest_dir)
                fsync_dir(self.dest_dir)
            except OSError as e:
                raise Fail(
                    "interrupted",
                    f"couldn't finish previous install recovery: {e}",
                    keep_part=True,
                ) from None
        unlink(installed_new)
        unlink(manifest_new)
        for name in ("cover.new.png", "cover.new.jpg"):
            unlink(os.path.join(self.dest_dir, name))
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

    def hardware_refusal(self, remote):
        profile = getattr(self.a, "hardware_profile", None)
        if remote["kind"] == mf.GAME and profile is not None:
            result = hardware.evaluate(remote["hardware"], profile)
            if result["status"] == "refuse":
                return result
        return None

    def check_update(self):
        emit(state="connecting")
        cond = {}
        cur_etag = getattr(self.a, "current_etag", None)
        cur_lm = getattr(self.a, "current_last_modified", None)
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
        if cur_final_url and cur_final_url != self.url and "?" in cur_final_url:
            # Installed update records don't carry the old resolution base.
            # A signed blob can stay identical while its release hop changes
            # the URLs of the game's cart and other relative assets.
            cond.clear()

        status, remote, info = self.fetch_manifest(cond_headers=cond, cond_for_url=cur_final_url, include_cover=False)
        if status == "not_modified":
            if cond and urls.normalize(info["final_url"]) == (cur_final_url or self.url):
                finish("checked", status="up_to_date", final_url=info["final_url"], insecure=info["insecure"])
                return 0
            if cond:
                status, remote, info = self.fetch_manifest(include_cover=False)
            if status == "not_modified":
                raise Fail("publisher_unavailable", "the server returned HTTP 304 for an unconditional manifest request")

        self.check_identity(remote)
        if self.hardware_refusal(remote):
            # Keep the installed release and its HTTP validators. A later check
            # on another console may be able to offer this release.
            finish("checked", status="up_to_date")
            return 0
        cmp = mf.compare_update(
            getattr(self.a, "current_sha256", None),
            getattr(self.a, "current_release", None),
            remote,
            installed_manifest_sha256=self.a.current_manifest_sha256,
        )
        obj = remote["manifest"]
        meta = validate.page_meta(obj, self.url)
        if cmp == "up_to_date":
            finish(
                "checked",
                status="up_to_date",
                etag=info["etag"],
                weak_etag=info["weak_etag"],
                last_modified=info["last_modified"],
                final_url=info["final_url"],
                insecure=info["insecure"],
                release=remote["release"],
                manifest_sha256=remote["manifest_sha256"],
            )
            return 0
        if cmp == "rollback":
            finish(
                "checked",
                status="up_to_date",
                rollback_ignored=True,
                remote_release=remote["release"],
                etag=info["etag"],
                weak_etag=info["weak_etag"],
                last_modified=info["last_modified"],
                final_url=info["final_url"],
                insecure=info["insecure"],
            )
            return 0
        finish(
            "checked",
            status="update_available",
            hardware=remote["hardware"],
            release=remote["release"],
            version=meta["version"],
            name=meta["name"],
            size=remote["cart"]["size"],
            sha256=remote["cart"]["sha256"],
            manifest_sha256=remote["manifest_sha256"],
            cart_url=remote["cart"]["url"],
            etag=info["etag"],
            weak_etag=info["weak_etag"],
            last_modified=info["last_modified"],
            final_url=info["final_url"],
            insecure=info["insecure"],
        )
        return 0

    def installed_manifest(self):
        """library/<id>/manifest.json, what the update would replace, or
        None with none there (no tree: the store only updates an installed
        one). One there that can't be read can't vouch for the update:
        identity_changed."""
        if not os.path.lexists(self.manifest_file):
            return None
        try:
            obj = mf.read_file(self.manifest_file, label="installed manifest.json")
            if not isinstance(obj, dict):
                raise mf.Refused("manifest_invalid", "it isn't a JSON object")
            return obj
        except OSError as e:
            why = e.strerror or str(e)
        except mf.Refused as r:
            why = r.detail
        raise Fail("identity_changed", f"the installed manifest.json can't be read ({why}), so the update "
                                       "can't be checked against it: delete this and add it again")

    def check_identity(self, remote):
        """An update is the same game or add-on: identity_changed if not."""
        why = mf.identity_change(self.installed_manifest(), remote["manifest"])
        if why:
            raise Fail("identity_changed", why)

    def resolve_parent(self, remote):
        """The installed game an add-on attaches to, from --context: (its
        gid, None), or (None, the Fail to end with). A game has none."""
        ctx = self.context
        pinned = ctx.get("parent") if isinstance(ctx.get("parent"), str) else None
        games = [g for g in ctx.get("games") or () if isinstance(g, dict) and isinstance(g.get("gid"), str)]
        if remote["kind"] != mf.ADDON:
            if pinned:
                g = next((g for g in games if g["gid"] == pinned), {})
                return None, Fail("addon_wrong_game", "this is a game, not an add-on for "
                                  f"{_name(g, 'that game')}: Retry adds it as a game of its own")
            return None, None
        want = remote["addon_for"]
        if pinned:
            matches = [g for g in games if g["gid"] == pinned]
            if not matches:
                return None, Fail("addon_needs_game", f"this add-on is for {want}, which isn't installed")
            mid = matches[0].get("manifest_id")
            if mid is None:
                # Installed before games had ids: an update that adds one
                # says whether it's this add-on's game.
                return None, Fail("addon_needs_game", f"this add-on is for {want}, and "
                                  f"{_name(matches[0], 'that game')} doesn't say which game it is yet: "
                                  "update it, then Retry")
            if mid != want:
                return None, Fail("addon_wrong_game",
                                  f"this add-on is for {want}, not for {_name(matches[0], 'that game')}")
        else:
            matches = [g for g in games if g.get("manifest_id") == want]
            if not matches:
                old = any(g.get("manifest_id") is None for g in games)
                return None, Fail("addon_needs_game", f"this add-on is for {want}: install that game first"
                                  + (" (one installed before games had ids needs an update)" if old else ""))
            if len(matches) > 1:
                return None, Fail("addon_ambiguous", f"more than one copy of {_name(matches[0], want)} is "
                                  "installed: delete the extra copy, then Retry")
        parent = matches[0]
        attached = ctx.get("attached") if isinstance(ctx.get("attached"), dict) else {}
        for other in attached.get(parent["gid"]) or ():
            if (isinstance(other, dict) and other.get("manifest_id") == remote["id"]
                    and other.get("gid") != self.a.id):
                return None, Fail("addon_id_taken", f"{_name(parent, want)} already has "
                                  f"{_name(other, remote['id'])}, an add-on with the id {remote['id']}")
        return parent["gid"], None

    def _apply_remote_manifest(self, remote, info):
        self.manifest_obj = remote["manifest"]
        self.manifest_sha256 = remote["manifest_sha256"]
        self.manifest_base_url = remote["base_url"]
        self.manifest_etag = info.get("etag")
        self.manifest_weak_etag = info.get("weak_etag")
        self.manifest_last_modified = info.get("last_modified")
        self.manifest_final_url = info.get("final_url") or self.url
        self.manifest_hops = list(info.get("hops") or [])
        self.manifest_insecure = bool(info.get("insecure"))
        self.release = remote["release"]
        self.target_url = remote["cart"]["url"]
        self.expected_sha256 = remote["cart"]["sha256"]
        self.expected_size = remote["cart"]["size"]
        self.cover_url = remote["cover_url"]
        self.cover_note = remote["cover_note"]

    def _load_and_resolve_manifest(self, have, sc):
        """Resolve release metadata and retain a fresh bare cart response for the transfer.
        Returns (have, sc) or None if already up_to_date."""
        cond = {}
        cond_for_url = None
        if (have and sc and sc.get("expected_sha256") and isinstance(sc.get("manifest"), dict)
                and sc.get("manifest_base_url")):
            m_etag = sc.get("manifest_etag") or sc.get("manifest_weak_etag")
            m_lm = sc.get("manifest_last_modified")
            if m_etag:
                cond["If-None-Match"] = m_etag
            elif m_lm:
                cond["If-Modified-Since"] = m_lm
            cond_for_url = sc.get("manifest_final_url")

        status, remote, info = self.fetch_manifest(cond_headers=cond, cond_for_url=cond_for_url,
                                                   include_cover=not have, keep_cart=not have)
        if status == "catalog":
            self.discard()
            finish(
                "catalog",
                url=self.url,
                name=remote["name"],
                description=remote["description"],
                count=len(remote["games"]),
                snapshot=self.catalog_path,
            )
            return None
        if status == "not_modified":
            if cond and info["final_url"] == cond_for_url and info["base_url"] == sc.get("manifest_base_url"):
                orig_is_http = urllib.parse.urlsplit(self.url).scheme.lower() == "http"
                try:
                    remote = mf.parse_remote(
                        sc["manifest"],
                        base_url=sc["manifest_base_url"],
                        allow_http=orig_is_http,
                        max_cart_bytes=self.max_bytes,
                    )
                except mf.Refused as r:
                    # Kept from before today's rules (an "id" now required),
                    # and the publisher's copy is the same.
                    raise self._invalid_manifest(r, sc["manifest"]) from None
                info = {
                    "etag": sc.get("manifest_etag"),
                    "weak_etag": sc.get("manifest_weak_etag"),
                    "last_modified": sc.get("manifest_last_modified"),
                    "final_url": sc.get("manifest_final_url"),
                    "base_url": sc.get("manifest_base_url"),
                    "hops": info["hops"],
                    "insecure": bool(sc.get("manifest_insecure")) or info["insecure"],
                }
            else:
                status, remote, info = self.fetch_manifest(include_cover=not have, keep_cart=not have)
                if status == "not_modified":
                    raise Fail("publisher_unavailable",
                               "the server returned HTTP 304 for an unconditional manifest request",
                               keep_part=True)

        hardware_issue = self.hardware_refusal(remote)
        if self.updating:
            self.check_identity(remote)
            cmp = mf.compare_update(
                getattr(self.a, "current_sha256", None),
                getattr(self.a, "current_release", None),
                remote,
                installed_manifest_sha256=self.a.current_manifest_sha256,
            )
            if cmp == "rollback":
                if remote["release"] is None:
                    detail = f"manifest omitted release number (installed release is {self.a.current_release})"
                else:
                    detail = f"release {remote['release']} is older than installed release {self.a.current_release}"
                raise Fail("invalid_cart", detail, reason="rollback")
            if hardware_issue:
                self.discard()
                finish("up_to_date")
                return None
            if cmp == "up_to_date":
                self.discard()
                finish(
                    "up_to_date",
                    size=remote["cart"]["size"],
                    sha256=self.a.current_sha256,
                    manifest_sha256=remote["manifest_sha256"],
                    etag=info.get("etag"),
                    weak_etag=info.get("weak_etag"),
                    last_modified=info.get("last_modified"),
                    final_url=info.get("final_url"),
                    redirects=list(info.get("hops") or []),
                    insecure=bool(info.get("insecure")),
                    release=remote["release"],
                )
                return None

        self._apply_remote_manifest(remote, info)
        if have and not self._can_resume(sc):
            if remote.get("bare"):
                # Read the new cart's metadata and body from one response.
                raise Restart()
            self.discard()
            have, sc = 0, None
        self._publish_metadata(remote, have, hardware_issue)

        if not have and self.expected_size is not None:
            if self.expected_size > self.max_bytes:
                raise Fail(
                    "too_large",
                    f"the cartridge is {validate.mib(self.expected_size)}; the limit is {validate.mib(self.max_bytes)}",
                    size=self.expected_size,
                )
            self.check_space(self.expected_size)
        return have, sc

    def _publish_metadata(self, remote, have, hardware_issue):
        """Publish the game page even if a hardware or add-on requirement refuses installation."""
        # An add-on's game, picked before its cart is fetched. An update's
        # was picked at its install, and check_identity keeps it the same.
        refused = None
        if not self.updating:
            self.parent, refused = self.resolve_parent(remote)
        elif remote["kind"] == mf.ADDON:
            pinned = self.context.get("parent")
            self.parent = pinned if isinstance(pinned, str) and pinned else None

        # Fetch optional cover and notify supervisor of metadata right away
        cover = self.manifest_obj.get("cover")
        if (have and not self.updating and remote.get("bare")
                and isinstance(cover, str) and cover in cart_prefix.COVERS):
            # The manifest-only request skipped this entry. A matching partial
            # belongs to the same cart as the cover saved on the first request.
            self.cover_name = cover if os.path.isfile(os.path.join(self.dest_dir, cover)) else None
        else:
            self.cover_name, self.cover_note = self._fetch_cover(self.cover_url, self.cover_note,
                                                               embedded=remote.get("cover_bytes"))
        meta = validate.page_meta(self.manifest_obj, self.url)
        meta["save_max"] = remote["save_max"]
        meta["cover"] = self.cover_name
        if self.cover_note:
            meta["notes"].append(self.cover_note)
        if not self.updating:
            emit(
                state="metadata",
                meta=meta,
                manifest=self.manifest_obj,
                hardware=remote["hardware"],
                size=self.expected_size,
                release=self.release,
                cover=self.cover_name,
                kind=remote["kind"],
                manifest_id=remote["id"],
                addon_for=remote["addon_for"],
                parent=self.parent,
            )
        if hardware_issue:
            reason, detail = hardware_issue["reason"], hardware_issue["detail"]
            validation = {"ok": False, "reason": reason, "detail": detail, "manifest": self.manifest_obj,
                          "id": remote["id"], "kind": remote["kind"], "meta": meta}
            raise Fail("invalid_cart", detail, reason=reason, validation=validation)
        if refused is not None:
            raise refused

    def _can_resume(self, sc):
        if sc.get("cart_url") != self.target_url or sc.get("expected_sha256") != self.expected_sha256:
            return False
        if self.expected_sha256:
            return bool(sc.get("cart_etag") or sc.get("cart_last_modified"))
        return (self.manifest_etag is not None and sc.get("cart_etag") == self.manifest_etag
                and sc.get("final_url") == self.manifest_final_url and sc.get("manifest") == self.manifest_obj)

    def run(self):
        if getattr(self.a, "check_update", False):
            return self.check_update()
        os.makedirs(self.a.downloads, exist_ok=True)
        if not os.path.isdir(self.dest_dir):
            raise Fail("interrupted", "the game was removed from the library during the download")
        self.lock_fd = os.open(self.dest_dir, os.O_RDONLY)
        try:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Fail("interrupted", "another download of this game is still running; "
                                          "try again in a moment") from None
            for f in os.listdir(self.a.downloads):
                if f.startswith((self.a.id + ".json.tmp-", self.a.id + ".catalog.json.tmp-")):
                    unlink(os.path.join(self.a.downloads, f))
            unlink(self.catalog_path)
            for f in os.listdir(self.dest_dir):
                if f.startswith(("installed.json.tmp-", "manifest.json.tmp-", "cover.")):
                    if ".tmp-" in f:
                        unlink(os.path.join(self.dest_dir, f))
            self._recover_dir()
            if self.local_cart:
                return self._run_local()
            emit(state="connecting")
            self.check_space()

            sc = self.load_sidecar()
            have = os.path.getsize(self.part) if os.path.exists(self.part) else 0
            if have and not (
                sc
                and sc.get("url") == self.url
                and bool(sc.get("updating")) == self.updating
                and (sc.get("cart_etag") or sc.get("cart_last_modified"))
            ):
                self.discard()
                have, sc = 0, None
            if have and sc.get("total") is not None and have > sc["total"]:
                self.discard()
                have, sc = 0, None

            for attempt in range(2):
                try:
                    if attempt == 0 or self.expected_sha256 is None:
                        loaded = self._load_and_resolve_manifest(have, sc)
                        if loaded is None:
                            return 0
                        have, sc = loaded
                    if self.open_cart is None:
                        self.resolve(self.target_url)
                    return self.transfer(have, sc)
                except Restart:
                    if attempt:
                        raise Fail("interrupted", f"{self.host} keeps changing the file; try again") from None
                    self.discard()
                    self.prior_hops = []
                    self.prior_insecure = False
                    self.hops = []
                    have, sc = 0, None
        finally:
            if self.open_cart is not None:
                self.open_cart.response.close()
                self.open_cart = None
            os.close(self.lock_fd)

    def _run_local(self):
        """Validate and install an already-staged local .cmx file with no network access."""
        self.phase = "verifying"
        try:
            size = os.path.getsize(self.part)
        except OSError as e:
            raise Fail("interrupted", f"uploaded cartridge is missing ({e.strerror or e})") from None
        if size > self.max_bytes:
            raise Fail(
                "too_large",
                f"the cartridge is {validate.mib(size)}; the limit is {validate.mib(self.max_bytes)}",
                size=size,
            )
        self.got = self.total = size
        try:
            with open(self.part, "rb") as f:
                obj, cover = cart_prefix.read_prefix(
                    f.read,
                    min(self.caps["manifest_bytes"], mf.MANIFEST_MAX),
                    validate.COVER_MAX,
                    include_cover=True,
                )
        except OSError as e:
            raise Fail("interrupted", f"couldn't read uploaded cartridge ({e.strerror or e})") from None
        except mf.Refused as r:
            raise self._invalid_manifest(r, r.manifest) from None
        m = mf.Manifest(obj)
        if urls.local_url(m.id) != self.url:
            raise Fail("identity_changed", f"the uploaded cartridge's id ({m.id}) doesn't match {self.url}")
        remote = {
            "bare": True,
            "manifest": obj,
            "manifest_sha256": mf.manifest_sha256(obj),
            "base_url": self.url,
            "release": m.release,
            "save_max": m.save_max,
            "kind": m.kind,
            "id": m.id,
            "addon_for": m.addon_for,
            "hardware": m.hardware,
            "cart": {"url": self.url, "size": size, "sha256": None},
            "cover_bytes": cover,
            "cover_url": None,
            "cover_note": None,
        }
        hardware_issue = self.hardware_refusal(remote)
        if self.updating:
            self.check_identity(remote)
            installed_rel = getattr(self.a, "current_release", None)
            if installed_rel is not None and m.release is not None and m.release < installed_rel:
                raise Fail(
                    "invalid_cart",
                    f"release {m.release} is older than installed release {installed_rel}",
                    reason="rollback",
                )
            if hardware_issue:
                self.discard()
                finish("up_to_date")
                return 0
        self._apply_remote_manifest(
            remote,
            {"final_url": self.url, "base_url": self.url, "hops": [], "insecure": False},
        )
        self._publish_metadata(remote, 0, hardware_issue)
        sha = getattr(self.a, "local_sha256", None)
        if sha:
            self.expected_sha256 = sha.lower()
        return self.verify(None)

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
            "manifest": self.manifest_obj,
            "manifest_base_url": self.manifest_base_url,
            "manifest_etag": self.manifest_etag,
            "manifest_weak_etag": self.manifest_weak_etag,
            "manifest_last_modified": self.manifest_last_modified,
            "manifest_final_url": self.manifest_final_url,
            "manifest_insecure": self.manifest_insecure,
            "cart_url": self.target_url,
            "expected_sha256": self.expected_sha256,
            "expected_size": self.expected_size,
            "updating": self.updating,
            "cart_etag": self.cart_etag,
            "cart_weak_etag": self.cart_weak_etag,
            "cart_last_modified": self.cart_last_modified,
            "total": self.total,
            "final_url": self.final_url,
            "redirects": list(self.hops),
            "insecure": self.insecure(),
            "started": started if isinstance(started, (int, float)) else time.time(),
        })

    def transfer(self, have, sc):
        headers = {}
        if have:
            headers["Range"] = f"bytes={have}-"
            headers["If-Range"] = sc.get("cart_etag") or sc["cart_last_modified"]
        initial = b""
        if self.open_cart is not None:
            h, self.final_url, resp, self.hops, initial = self.open_cart
            self.open_cart = None
            code = 200
        else:
            resume_url = sc.get("final_url") if have and not self.expected_sha256 else None
            code, h, self.final_url, resp = self._open(self.target_url, headers=headers, cond_for_url=resume_url)
        host = urllib.parse.urlsplit(self.final_url).hostname or self.host
        etag = h.get("ETag")
        strong = etag if etag and not etag.startswith("W/") else None
        weak = etag if etag and etag.startswith("W/") else None
        last_mod = h.get("Last-Modified")

        if code == 416:
            # Only a sidecar digest can authenticate a complete saved part on its own.
            if not self.expected_sha256:
                raise Restart()
            if have and sc and sc.get("total") == have:
                self.total, self.got = have, have
                self.cart_etag, self.cart_last_modified = sc.get("cart_etag"), sc.get("cart_last_modified")
                self.cart_weak_etag = sc.get("cart_weak_etag")
                self.restore_sidecar_hops(sc)
                return self.verify(None)
            raise Restart()

        if code == 206:
            if not have or resp is None:
                if resp is not None:
                    resp.close()
                raise Restart()
            cr = h.get("Content-Range", "")
            try:
                unit, _, rng = cr.partition(" ")
                span, _, tot = rng.partition("/")
                start = int(span.split("-")[0])
                total = int(tot)
            except ValueError:
                resp.close()
                raise Restart() from None
            if (not self.expected_sha256
                    and (sc.get("final_url") != self.final_url or not strong or sc.get("cart_etag") != strong)):
                resp.close()
                raise Restart()
            if (unit != "bytes" or start != have or (sc.get("total") is not None and total != sc["total"])
                    or (sc.get("cart_etag") and strong and strong != sc["cart_etag"])
                    or (not sc.get("cart_etag") and last_mod and last_mod != sc.get("cart_last_modified"))):
                resp.close()
                raise Restart()
            self.total = total
            self.cart_etag, self.cart_last_modified = sc.get("cart_etag"), sc.get("cart_last_modified")
            self.cart_weak_etag = sc.get("cart_weak_etag") or weak
            self.restore_sidecar_hops(sc)
        elif code == 200 and resp is not None:
            if have:
                resp.close()
                raise Restart()
            cl = h.get("Content-Length")
            self.total = int(cl) if cl and cl.strip().isdigit() else None
            self.cart_etag, self.cart_weak_etag, self.cart_last_modified = strong, weak, last_mod
        else:
            if resp is not None:
                resp.close()
            raise classify_http(code, h, host)

        if self.expected_size is not None and self.total is not None and self.total != self.expected_size:
            resp.close()
            if self.expected_sha256 is None:
                raise Restart()
            raise Fail(
                "invalid_cart",
                f"cartridge size ({self.total}) doesn't match manifest ({self.expected_size})",
                reason="hash_mismatch",
            )
        if self.total is not None and self.total > self.max_bytes:
            resp.close()
            raise Fail("too_large", f"the cartridge is {validate.mib(self.total)}; the limit is {validate.mib(self.max_bytes)}",
                       size=self.total)
        self.check_space((self.total - have) if self.total is not None else None)

        ctype = (h.get("Content-Type") or "").lower()
        if code == 200 and not have and not initial:
            try:
                initial = self._read_sniff(resp)
                if initial.startswith(validate.ZIP_MAGIC):
                    embedded, _, initial = self._prefix(resp, initial, include_cover=False)
                    self._check_embedded(self.manifest_obj, embedded)
            except Fail:
                resp.close()
                raise
            except (OSError, http.client.HTTPException, ValueError) as e:
                resp.close()
                raise classify_os(e, self.current_host(), True) from None
            if initial[:4] != validate.ZIP_MAGIC:
                resp.close()
                self.sniff(initial, ctype)

        if not have:
            self.write_sidecar()
        elif sc and (list(self.hops) != sc.get("redirects") or self.insecure() != bool(sc.get("insecure"))
                     or self.final_url != sc.get("final_url")):
            self.write_sidecar(started=sc.get("started"))
        hasher = None if have else hashlib.sha256()
        return self.body(resp, have, hasher, ctype, initial=initial)

    def body(self, resp, have, hasher, ctype, initial=b""):
        self.got = have
        self.phase = "body"
        self.progress(force=True)
        sniff = b"" if not have and not initial else None
        since_space = since_sync = 0
        with open(self.part, "ab" if have else "wb", buffering=0) as f:
            try:
                pending_first = memoryview(initial)
                while True:
                    if pending_first:
                        chunk = pending_first[:CHUNK]
                        pending_first = pending_first[CHUNK:]
                    else:
                        chunk = resp.read1(CHUNK)
                    if not chunk:
                        break
                    if sniff is not None:
                        sniff += chunk
                        if len(sniff) >= 4:
                            self.sniff(sniff, ctype)
                            sniff = None
                    if self.got + len(chunk) > self.max_bytes:
                        raise Fail("too_large", f"the cartridge is over the {validate.mib(self.max_bytes)} limit")
                    if have > 0 and self.total is not None and self.got + len(chunk) > self.total:
                        raise Restart()
                    if self.expected_size is not None and self.got + len(chunk) > self.expected_size:
                        raise Fail(
                            "invalid_cart",
                            f"cartridge exceeded manifest size ({self.expected_size} bytes)",
                            reason="hash_mismatch",
                        )
                    if self.total is not None and self.got + len(chunk) > self.total:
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
                self.sniff(sniff, ctype)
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
        self.committing = True
        self.phase = "committing"
        installed_new = self.installed + ".new"
        manifest_new = self.manifest_file + ".new"
        installed_payload = {
            "version": 1,
            "url": self.url,
            "cart_url": self.target_url,
            "release": self.release,
            "cover": self.cover_name,
            "size": size,
            "sha256": sha,
            "manifest_sha256": self.manifest_sha256,
            "etag": self.manifest_etag,
            "weak_etag": self.manifest_weak_etag,
            "last_modified": self.manifest_last_modified,
            "final_url": self.manifest_final_url,
            "cart_final_url": self.final_url,
            "redirects": list(self.manifest_hops) + list(self.hops),
            "insecure": self.insecure(),
            "installed_at": time.time(),
            "parent": self.parent,
            "validation": res,
        }

        old_backup = None
        try:
            write_json_atomic(manifest_new, self.manifest_obj, sync=True)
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
            commit_install_metadata(self.dest_dir)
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
                f"cartridge size ({size}) doesn't match manifest ({self.expected_size})",
                reason="hash_mismatch",
            )
        if self.expected_sha256 is not None and sha != self.expected_sha256:
            raise Fail(
                "invalid_cart",
                "cartridge checksum doesn't match manifest",
                reason="hash_mismatch",
            )
        if self.expected_sha256 is None:
            self.manifest_etag = self.cart_etag
            self.manifest_weak_etag = self.cart_weak_etag
            self.manifest_last_modified = self.cart_last_modified
            self.manifest_final_url = self.final_url
        cur_sha = getattr(self.a, "current_sha256", None)
        cur_man_sha = getattr(self.a, "current_manifest_sha256", None)
        man_same = (not cur_man_sha) or (self.manifest_sha256 == cur_man_sha.lower())
        if self.updating and cur_sha and sha == cur_sha.lower() and man_same:
            unlink(self.part)
            unlink(self.side)
            fsync_dir(self.a.downloads)
            finish(
                "up_to_date",
                size=size,
                sha256=sha,
                manifest_sha256=self.manifest_sha256,
                etag=self.manifest_etag,
                weak_etag=self.manifest_weak_etag,
                last_modified=self.manifest_last_modified,
                final_url=self.manifest_final_url,
                redirects=list(self.manifest_hops) + list(self.hops),
                insecure=self.insecure(),
                release=self.release,
            )
            return 0

        def checked(done, total):
            self.check_progress(hashed + (done * size // total if total else size), to_check)

        res = validate.validate(self.part, url=self.url, manifest_obj=self.manifest_obj,
                                caps=self.caps, progress=checked,
                                embedded_only=bool(self.local_cart or self.expected_sha256 is None))
        if res["ok"] and not self.cover_name:
            try:
                with open(self.part, "rb") as src:
                    _, art = cart_prefix.read_prefix(src.read, self.caps["manifest_bytes"], validate.COVER_MAX)
                if art is not None:
                    self.cover_name, self.cover_note = self._fetch_cover(None, None, embedded=art)
            except mf.Refused as r:
                raise Fail("invalid_cart", r.detail, reason=r.reason) from None
        if res.get("meta") is not None:
            res["meta"]["cover"] = self.cover_name
            if self.cover_note:
                res["meta"]["notes"].append(self.cover_note)
        if not res["ok"]:
            raise Fail("invalid_cart", res["detail"], reason=res["reason"], validation=res)
        self.check_progress(hashed + size, to_check, force=True)
        if not self.install(res, size, sha, hashed + size, to_check):
            finish("up_to_date")
            return 0
        finish("installed", size=self.got, sha256=sha,
               manifest_sha256=self.manifest_sha256,
               etag=self.manifest_etag, weak_etag=self.manifest_weak_etag,
               last_modified=self.manifest_last_modified,
               final_url=self.manifest_final_url,
               cart_url=self.target_url,
               release=self.release,
               cover=self.cover_name,
               redirects=list(self.manifest_hops) + list(self.hops),
               insecure=self.insecure(), validation=res, parent=self.parent)
        return 0

    def install(self, res, size, sha, base, to_check):
        if os.path.lexists(self.root):
            if os.path.exists(self.installed):
                if not self.updating:
                    raise Fail("interrupted", "the game is installed already")
            else:
                shutil.rmtree(self.root)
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
            # An add-on's files are data: none of them executable.
            validate.extract(self.part, self.root_part, manifest_obj=self.manifest_obj, progress=unpacking,
                             data_only=mf.manifest_kind(self.manifest_obj) == mf.ADDON)
        except validate.Refused as r:
            raise Fail("invalid_cart", r.detail, reason=r.reason,
                       validation={**res, "ok": False, "reason": r.reason, "detail": r.detail}) from None
        except FileNotFoundError:
            raise Fail("interrupted", "the game was removed from the library during the download") from None
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk filled up while unpacking the game", keep_part=True) from None
            raise
        self.check_progress(to_check, to_check, force=True)
        if self.updating and res["kind"] == mf.GAME:
            profile = load_context(getattr(self.a, "context", None)).get("hardware_profile")
            if profile and hardware.evaluate(self.manifest_obj.get("hardware"), profile)["status"] == "refuse":
                # A probe recovered while this update was in flight. The
                # installed release and its validators are still current.
                shutil.rmtree(self.root_part)
                for name in ("cover.new.png", "cover.new.jpg"):
                    unlink(os.path.join(self.dest_dir, name))
                self.discard()
                return False
        self._commit_root(res, size, sha)
        return True

    def insecure(self):
        return (
            bool(self.prior_insecure)
            or bool(self.manifest_insecure)
            or any(
                urllib.parse.urlsplit(u).scheme.lower() == "http"
                for u in [self.url, self.target_url, *self.manifest_hops, *self.prior_hops, *self.hops]
            )
        )


def load_context(path):
    """--context's JSON (resolve_parent), or {} for none or a bad one."""
    if not path:
        return {}
    try:
        with open(path, "rb") as f:
            ctx = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return {}
    return ctx if isinstance(ctx, dict) else {}


def _name(entry, default):
    """A context entry's name for a detail, else its id, else default."""
    for k in ("name", "manifest_id"):
        v = entry.get(k) if isinstance(entry, dict) else None
        if isinstance(v, str) and v.strip():
            return v.strip()[:100]
    return default


def _parse_caps(raw):
    try:
        val = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise argparse.ArgumentTypeError(f"invalid --caps JSON: {e}") from None
    if not isinstance(val, dict):
        raise argparse.ArgumentTypeError("--caps must be a JSON object")
    return val


def main():
    p = argparse.ArgumentParser(description="Download, validate and install a .cmx cart or a .cmx.json release.")
    p.add_argument("--url", required=True, help="the game's normalized source URL")
    p.add_argument("--id", required=True)
    p.add_argument("--library", required=True)
    p.add_argument("--downloads", required=True)
    p.add_argument("--stall", type=float, default=30.0,
                   help="give up after this many seconds without progress, DNS included")
    p.add_argument("--caps", type=_parse_caps, default={},
                   help="the validator's caps, as JSON: validate.CAPS's keys, any of them")
    p.add_argument("--reserve", type=int, default=256 * MiB,
                   help="free space to leave for saves and logs")
    p.add_argument("--progress-every", type=float, default=0.25)
    p.add_argument("--front-flag", help="a file that's there while a game is in front: verify at --slow-rate")
    p.add_argument("--slow-rate", type=int, default=SLOW_RATE, help="bytes a second")
    p.add_argument("--allow-private", action="store_true",
                   help="allow loopback and private peer addresses (tests only)")
    p.add_argument("--allow-catalog", action="store_true",
                   help="detect a Couchmix catalog JSON instead of a game manifest")
    p.add_argument("--replace", action="store_true",
                   help="replace an already-installed cart atomically in place")
    p.add_argument("--check-update", action="store_true",
                   help="check the manifest URL for updates without modifying disk")
    p.add_argument("--hardware-profile", type=json.loads, help="console hardware capabilities as JSON")
    p.add_argument("--current-sha256", default=None)
    p.add_argument("--current-manifest-sha256", default=None)
    p.add_argument("--current-etag", default=None)
    p.add_argument("--current-last-modified", default=None)
    p.add_argument("--current-release", type=int, default=None)
    p.add_argument("--current-final-url", default=None)
    p.add_argument("--context", default=None,
                   help="a JSON file: the installed games an add-on may attach to (resolve_parent)")
    p.add_argument("--local-cart", default=None,
                   help="install an already-staged local .cmx archive without network access")
    p.add_argument("--local-sha256", default=None,
                   help="precomputed SHA-256 of --local-cart")
    a = p.parse_args()
    if a.local_cart:
        if a.check_update:
            p.error("--local-cart cannot be combined with --check-update")
        if not urls.is_local_url(a.url) or urls.game_id(a.url) != a.id:
            p.error("--url must be a valid local:<id> matching --id for --local-cart")
        if a.local_sha256 is not None and mf.SHA256_RE.fullmatch(a.local_sha256) is None:
            p.error("--local-sha256 must be a 64-character hex digest")
    elif urls.normalize(a.url) != a.url or urls.game_id(urls.manifest_url(a.url)) != a.id:
        p.error("--url must be normalized and --id must be its id")

    fx = Fetch(a)

    def on_term(*_):
        if fx.committing or fx.reporting:
            return
        raise Cancelled()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    def watchdog():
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
            if e.errno == errno.ENOSPC:
                raise Fail("no_space", "the disk is full") from None
            raise
    except Cancelled:
        fx.reporting = True
        if a.local_cart:
            fx.discard()
        finish("cancelled", got=fx.got, total=fx.total)
        sys.exit(EXIT["cancelled"])
    except Fail as f:
        fx.reporting = True
        if a.local_cart or (not a.check_update and f.kind in DISCARD_PART and not f.keep_part):
            fx.discard()
        state = "interrupted" if f.kind == "interrupted" else "failed"
        extra = dict(f.extra)
        validation = extra.pop("validation", None)
        msg = {"error": error_dict(f.kind, f.detail, **extra), "got": fx.got, "total": fx.total}
        if validation is not None:
            msg["validation"] = validation
        finish(state, **msg)
        sys.exit(EXIT[state])
    except Exception as e:  # noqa: BLE001
        fx.reporting = True
        if a.local_cart:
            fx.discard()
        traceback.print_exc()
        finish("interrupted", error=error_dict("interrupted", f"internal error: {describe(e)}"),
               got=fx.got, total=fx.total)
        sys.exit(EXIT["interrupted"])


if __name__ == "__main__":
    main()
