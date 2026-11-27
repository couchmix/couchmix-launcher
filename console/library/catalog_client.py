"""HTTP client for the self-hosted Couchmix SQLite Game Catalog."""

import hashlib
import ipaddress
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

# The most of a reply read into the supervisor; a list page or game is a few
# KiB, a takedown list of thousands of ids under 200 KiB.
MAX_RESPONSE_BYTES = 4 << 20
MAX_ERROR_BYTES = 64 << 10
MAX_TAKEDOWNS = 50_000
TAKEDOWNS_TIMEOUT_S = 10.0
_GAME_ID_RE = re.compile(r"^[0-9a-f]{16}$")
# Plain http only to this machine, or when this is set (a LAN test catalog).
ALLOW_HTTP_ENV = "COUCHMIX_CATALOG_ALLOW_HTTP"
# A request's whole life, not just one socket operation (urlopen's timeout
# is per read): a catalog that trickles its reply still ends in time.
TOTAL_DEADLINE_S = 60.0
# A publish sends up to the catalog's 25 MiB cart limit: at the catalog's
# own 16 KiB/s floor that's about 27 minutes, but an upload that slow is
# refused there long before; this bounds the console's side.
PUBLISH_DEADLINE_S = 600.0
_READ_CHUNK = 64 << 10


def _loopback(host):
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _TooLarge(Exception):
    pass


class _DeadlineExceeded(Exception):
    pass


def _read_capped(resp, limit, deadline=None):
    """At most limit bytes of resp, in chunks, by the deadline (monotonic)."""
    buf = bytearray()
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise _DeadlineExceeded()
        # read1: what has arrived (up to n), so a trickle can't hold one
        # read past the deadline the way read(n) would.
        read = getattr(resp, "read1", None) or resp.read
        chunk = read(min(_READ_CHUNK, limit + 1 - len(buf)))
        if not chunk:
            return bytes(buf)
        buf += chunk
        if len(buf) > limit:
            raise _TooLarge()


class _StreamedBody:
    """A multipart body read from its parts (bytes, or a file's path) as
    it's sent, never whole in memory. Its SHA-256 (for the signature) and
    length are worked out first, from the same files."""

    def __init__(self, parts, deadline=None):
        self.parts = parts
        self.deadline = deadline
        h = hashlib.sha256()
        n = 0
        for part in parts:
            if isinstance(part, (bytes, bytearray)):
                h.update(part)
                n += len(part)
            else:
                with open(part, "rb") as f:
                    while True:
                        chunk = f.read(_READ_CHUNK)
                        if not chunk:
                            break
                        h.update(chunk)
                        n += len(chunk)
        self.sha256 = h.hexdigest()
        self.length = n
        self._i = 0
        self._f = None
        self._mem = None

    def read(self, size=-1):
        if self.deadline is not None and time.monotonic() > self.deadline:
            self.close()
            raise _DeadlineExceeded()
        size = _READ_CHUNK if size is None or size < 0 else size
        while self._i < len(self.parts):
            part = self.parts[self._i]
            if isinstance(part, (bytes, bytearray)):
                if self._mem is None:
                    self._mem = memoryview(bytes(part))
                out, self._mem = bytes(self._mem[:size]), self._mem[size:]
                if not self._mem:
                    self._mem = None
                    self._i += 1
                if out:
                    return out
                continue
            if self._f is None:
                self._f = open(part, "rb")
            out = self._f.read(size)
            if out:
                return out
            self._f.close()
            self._f = None
            self._i += 1
        return b""

    def close(self):
        if self._f is not None:
            self._f.close()
            self._f = None


def _multipart_parts(fields, files):
    """multipart/form-data as a list of parts: bytes, or a file's path for a
    file's content. files: (field, filename, content type, path)."""
    boundary = "----CouchmixForm" + secrets.token_hex(12)
    parts = []
    for name, val in fields.items():
        if val is None:
            continue
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    for field_name, filename, content_type, path in files:
        safe_fn = os.path.basename(filename).replace('"', "_").replace("\r", "_").replace("\n", "_")
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        parts.append(path)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return parts, f"multipart/form-data; boundary={boundary}"


def _encode_multipart(fields, files):
    """Build a multipart/form-data body using stdlib only."""
    boundary = "----CouchmixForm" + secrets.token_hex(12)
    chunks = []
    for name, val in fields.items():
        if val is None:
            continue
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{val}\r\n".encode("utf-8")
        )
    for field_name, filename, content_type, data in files:
        safe_fn = os.path.basename(filename).replace('"', "_")
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n".encode("utf-8")
        )
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class CatalogClient:
    """Talks to COUCHMIX_CATALOG_URL for Popular browsing, publishing, and telemetry."""

    def __init__(self, base_url=None, device_key=None, timeout_s=15.0, allow_http=None):
        raw = base_url if base_url is not None else os.environ.get("COUCHMIX_CATALOG_URL", "")
        self.base_url = (raw or "").strip().rstrip("/")
        self.device_key = device_key
        self.timeout_s = float(timeout_s)
        if allow_http is None:
            allow_http = os.environ.get(ALLOW_HTTP_ENV, "").strip().lower() in ("1", "true", "yes")
        self.allow_http = bool(allow_http)

    def is_configured(self):
        return self.base_url.startswith(("http://", "https://"))

    def is_secure(self):
        """https, or plain http to this machine (or allowed by ALLOW_HTTP_ENV):
        signed uploads and the carts the console installs aren't sent in the
        clear across a network."""
        if self.base_url.startswith("https://"):
            return True
        if not self.base_url.startswith("http://"):
            return False
        if self.allow_http:
            return True
        try:
            host = urllib.parse.urlsplit(self.base_url).hostname
        except ValueError:
            return False
        return _loopback(host)

    def _request(self, method, path, *, body=None, content_type=None, signed=False,
                 timeout_s=None, max_bytes=MAX_RESPONSE_BYTES, deadline_s=TOTAL_DEADLINE_S):
        if not self.is_configured():
            return {"ok": False, "error": "catalog_unconfigured",
                    "detail": "No catalog server is configured (set COUCHMIX_CATALOG_URL)."}
        if not self.is_secure():
            return {"ok": False, "error": "catalog_insecure",
                    "detail": "The catalog must be an https:// URL (plain http is allowed only to "
                              f"this machine, or with {ALLOW_HTTP_ENV}=1)."}
        url = self.base_url + path
        deadline = time.monotonic() + deadline_s
        streamed = body if isinstance(body, _StreamedBody) else None
        if streamed is not None:
            streamed.deadline = deadline
            body_bytes, digest = b"", streamed.sha256
        else:
            body_bytes = (body if isinstance(body, (bytes, bytearray))
                          else (b"" if body is None else body.encode("utf-8")))
            digest = None
        headers = {"Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        if streamed is not None:
            headers["Content-Length"] = str(streamed.length)
        if signed:
            if self.device_key is None:
                return {"ok": False, "error": "no_device_key", "detail": "Console device key is unavailable."}
            sign_path = urllib.parse.urlsplit(path).path
            headers.update(self.device_key.sign_request(method, sign_path, body_bytes, body_sha256=digest))
        data = None
        if method in ("POST", "PUT", "PATCH"):
            data = streamed if streamed is not None else body_bytes
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s if timeout_s is None else timeout_s) as resp:
                raw = _read_capped(resp, max_bytes, deadline)
                data = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(data, dict):
                    data.setdefault("ok", 200 <= resp.status < 300)
                    return data
                return {"ok": True, "data": data}
        except urllib.error.HTTPError as e:
            try:
                err_body = json.loads(_read_capped(e, MAX_ERROR_BYTES, deadline).decode("utf-8", "replace"))
                if isinstance(err_body, dict):
                    err_body.setdefault("ok", False)
                    err_body.setdefault("status", e.code)
                    return err_body
            except Exception:  # noqa: BLE001
                pass
            finally:
                e.close()
            return {"ok": False, "error": f"http_{e.code}", "status": e.code, "detail": str(e)}
        except _TooLarge:
            return {"ok": False, "error": "response_too_large",
                    "detail": f"The catalog's reply is over {max_bytes} bytes."}
        except _DeadlineExceeded:
            return {"ok": False, "error": "catalog_unreachable",
                    "detail": f"The catalog didn't finish answering within {deadline_s:.0f} s."}
        except (ValueError, UnicodeDecodeError) as e:
            return {"ok": False, "error": "bad_response", "detail": f"The catalog's reply isn't JSON ({e})."}
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if isinstance(getattr(e, "reason", None), _DeadlineExceeded):
                return {"ok": False, "error": "catalog_unreachable",
                        "detail": f"The catalog didn't finish answering within {deadline_s:.0f} s."}
            return {"ok": False, "error": "catalog_unreachable", "detail": str(e)}
        finally:
            if streamed is not None:
                streamed.close()

    def health(self):
        return self._request("GET", "/v1/health")

    def list_games(self, *, sort="popular", query="", limit=24, offset=0):
        qs = urllib.parse.urlencode({
            "sort": sort,
            "q": query or "",
            "limit": int(limit),
            "offset": int(offset),
        })
        return self._request("GET", f"/v1/games?{qs}")

    def get_game(self, game_id):
        safe_id = urllib.parse.quote(str(game_id), safe="")
        return self._request("GET", f"/v1/games/{safe_id}")

    def publish_game(self, cmx_path, *, title=None, description=None, creator_name=None,
                     players=None, parent_id=None, prompt_summary=None, cover_path=None,
                     godot_version="4.7.2"):
        if not os.path.isfile(cmx_path):
            return {"ok": False, "error": "missing_cart", "detail": f"Cart not found: {cmx_path}"}
        meta = {
            "title": title,
            "description": description,
            "creator_name": creator_name,
            "players": players,
            "parent_id": parent_id,
            "prompt_summary": prompt_summary,
            "godot_version": godot_version,
        }
        meta = {k: v for k, v in meta.items() if v is not None}
        # The cart (and cover) go from disk as they're sent: never whole in
        # the supervisor's memory.
        files = [("cart", os.path.basename(cmx_path), "application/octet-stream", cmx_path)]
        if cover_path and os.path.isfile(cover_path):
            ctype = "image/jpeg" if cover_path.lower().endswith((".jpg", ".jpeg")) else "image/png"
            files.append(("cover", os.path.basename(cover_path), ctype, cover_path))
        parts, ctype = _multipart_parts({"meta": json.dumps(meta)}, files)
        try:
            body = _StreamedBody(parts)
        except OSError as e:
            return {"ok": False, "error": "missing_cart", "detail": f"Couldn't read the cart: {e}"}
        return self._request("POST", "/v1/games", body=body, content_type=ctype, signed=True,
                             deadline_s=PUBLISH_DEADLINE_S)

    def send_session(self, game_id, duration_s, *, players_connected=1, remixed=False):
        # remixed is accepted for old callers and not sent: the catalog counts
        # remixes from published children (parent_id), not from this flag.
        del remixed
        safe_id = urllib.parse.quote(str(game_id), safe="")
        payload = json.dumps({
            "duration_s": float(max(0.0, duration_s)),
            "players_connected": int(max(1, players_connected)),
        })
        return self._request("POST", f"/v1/games/{safe_id}/session",
                             body=payload, content_type="application/json", signed=True)

    def report_game(self, game_id, reason, detail=""):
        safe_id = urllib.parse.quote(str(game_id), safe="")
        payload = json.dumps({"reason": str(reason)[:100], "detail": str(detail)[:500]})
        return self._request("POST", f"/v1/games/{safe_id}/report",
                             body=payload, content_type="application/json", signed=True)

    def fetch_takedowns(self, *, timeout_s=TAKEDOWNS_TIMEOUT_S):
        """The catalog ids taken down by its moderators, or None when the
        catalog can't say (unconfigured, unreachable, a bad reply): a caller
        keeps the list it had rather than lifting every takedown. Bounded:
        the reply's size, the ids' count and form, and a short timeout."""
        res = self._request("GET", "/v1/takedowns", timeout_s=timeout_s)
        ids = res.get("hidden_ids") if isinstance(res, dict) else None
        if not res.get("ok") or not isinstance(ids, list):
            return None
        out = []
        seen = set()
        for gid in ids[:MAX_TAKEDOWNS]:
            if isinstance(gid, str) and _GAME_ID_RE.match(gid) and gid not in seen:
                seen.add(gid)
                out.append(gid)
        return out

    def takedowns(self):
        """fetch_takedowns(), with [] when the catalog can't say."""
        return self.fetch_takedowns() or []
