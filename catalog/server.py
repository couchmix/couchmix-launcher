"""Standalone self-hosted HTTP server for the Couchmix SQLite Game Catalog."""

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONSOLE_DIR = os.path.join(REPO_ROOT, "console")
if CONSOLE_DIR not in sys.path:
    sys.path.insert(0, CONSOLE_DIR)

from library import device_key, validate  # noqa: E402
from catalog.db import CatalogDB  # noqa: E402

RESERVED_PORTS = frozenset((22, 2222, 3773, 8188, 13305))
DEFAULT_MAX_CART_BYTES = 25 * 1024 * 1024   # 25 MiB
DEFAULT_MAX_COVER_BYTES = 4 * 1024 * 1024   # 4 MiB
MAX_JSON_BODY = 64 * 1024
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


def _public_game(game, base_url):
    out = dict(game)
    gid = out["id"]
    out["cmx_url"] = f"{base_url}/v1/games/{gid}/cart.cmx"
    out["cover_url"] = f"{base_url}/v1/games/{gid}/cover.png" if out.get("has_cover") else None
    out.pop("cover_ext", None)
    out.pop("hidden", None)
    return out


class CatalogServer:
    """Embeddable & standalone HTTP server for the Couchmix SQLite catalog."""

    def __init__(self, data_dir, *, host="127.0.0.1", port=8765, public_url=None,
                 max_cart_bytes=DEFAULT_MAX_CART_BYTES, max_cover_bytes=DEFAULT_MAX_COVER_BYTES,
                 max_publishes_per_hour=20, max_sessions_per_hour=120, auto_hide_reports=5):
        if port in RESERVED_PORTS:
            raise ValueError(f"port {port} is reserved")
        self.host = host
        self.port = int(port)
        self.public_url = (public_url or "").rstrip("/")
        self.max_cart_bytes = int(max_cart_bytes)
        self.max_cover_bytes = int(max_cover_bytes)
        self.db = CatalogDB(
            data_dir,
            max_publishes_per_hour=max_publishes_per_hour,
            max_sessions_per_hour=max_sessions_per_hour,
            auto_hide_reports=auto_hide_reports,
        )
        self._httpd = None
        self._thread = None

    @property
    def base_url(self):
        if self.public_url:
            return self.public_url
        actual_port = self._httpd.server_address[1] if self._httpd else self.port
        h = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{h}:{actual_port}"

    def start(self):
        handler = self._make_handler()
        self._httpd = ThreadingHTTPServer((self.host, self.port), handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def serve_forever(self):
        handler = self._make_handler()
        self._httpd = ThreadingHTTPServer((self.host, self.port), handler)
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

            def log_message(self, fmt, *args):
                return

            def _base(self):
                if parent.public_url:
                    return parent.public_url
                host_hdr = self.headers.get("Host")
                if host_hdr:
                    return f"http://{host_hdr}"
                return parent.base_url

            def _send_json(self, status, payload):
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(raw)

            def _read_body(self, max_bytes):
                raw_cl = self.headers.get("Content-Length")
                if raw_cl is None:
                    return None, (411, "length_required", "Content-Length required")
                try:
                    n = int(raw_cl)
                except ValueError:
                    return None, (400, "bad_content_length", "Invalid Content-Length")
                if n < 0 or n > max_bytes:
                    return None, (413, "payload_too_large", f"Body exceeds {max_bytes} bytes")
                data = self.rfile.read(n) if n > 0 else b""
                return data, None

            def _verify_device(self, method, path, body):
                ok, dev_id, pub_pem, err = device_key.verify_request_headers(
                    self.headers, method, path, body
                )
                if not ok:
                    return None, (401, err, f"Device signature check failed: {err}")
                banned = parent.db.touch_device(dev_id, pub_pem)
                if banned:
                    return None, (403, "device_banned", "This console is blocked from publishing.")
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

            def do_HEAD(self):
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

            def do_GET(self):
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

            def do_POST(self):
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                parts = [p for p in path.split("/") if p]

                if parts == ["v1", "games"]:
                    max_body = parent.max_cart_bytes + parent.max_cover_bytes + 128 * 1024
                    body, err = self._read_body(max_body)
                    if err:
                        return self._send_json(err[0], {"ok": False, "error": err[1], "detail": err[2]})
                    dev_id, derr = self._verify_device("POST", path, body)
                    if derr:
                        return self._send_json(derr[0], {"ok": False, "error": derr[1], "detail": derr[2]})
                    if not parent.db.check_publish_rate(dev_id):
                        return self._send_json(429, {"ok": False, "error": "rate_limited",
                                                     "detail": "Publish rate limit exceeded; try again later."})
                    try:
                        fields, files = _parse_multipart(body, self.headers.get("Content-Type", ""))
                    except ValueError as e:
                        return self._send_json(400, {"ok": False, "error": "bad_multipart", "detail": str(e)})
                    if "cart" not in files:
                        return self._send_json(400, {"ok": False, "error": "missing_cart", "detail": "Missing cart file"})
                    _, _, cart_bytes = files["cart"]
                    if not cart_bytes or len(cart_bytes) > parent.max_cart_bytes:
                        return self._send_json(413, {"ok": False, "error": "cart_too_large",
                                                     "detail": f"Cart exceeds {parent.max_cart_bytes} bytes"})
                    cover_bytes = None
                    cover_ext = ".png"
                    if "cover" in files:
                        _, _, cdata = files["cover"]
                        if len(cdata) > parent.max_cover_bytes:
                            return self._send_json(413, {"ok": False, "error": "cover_too_large",
                                                         "detail": "Cover image too large"})
                        if cdata.startswith(b"\x89PNG\r\n\x1a\n"):
                            cover_bytes, cover_ext = cdata, ".png"
                        elif cdata.startswith(b"\xff\xd8\xff"):
                            cover_bytes, cover_ext = cdata, ".jpg"
                        else:
                            return self._send_json(400, {"ok": False, "error": "bad_cover",
                                                         "detail": "Cover must be PNG or JPEG"})

                    meta = {}
                    if "meta" in fields:
                        try:
                            meta = json.loads(fields["meta"])
                            if not isinstance(meta, dict):
                                raise ValueError("meta must be JSON object")
                        except ValueError as e:
                            return self._send_json(400, {"ok": False, "error": "bad_meta", "detail": str(e)})
                    for k in ("title", "description", "creator_name", "players", "parent_id",
                              "prompt_summary", "godot_version"):
                        if k in fields and k not in meta:
                            meta[k] = fields[k]

                    with tempfile.TemporaryDirectory(prefix="cmx-cat-stage-") as td:
                        staged = os.path.join(td, "cart.cmx")
                        with open(staged, "wb") as f:
                            f.write(cart_bytes)
                        vres = validate.validate(staged, full=True)
                        if not vres.get("ok"):
                            return self._send_json(422, {
                                "ok": False,
                                "error": vres.get("reason") or "invalid_cart",
                                "detail": vres.get("detail") or "Cart failed Couchmix Godot validation",
                            })
                        # Extract cover from inside the .cmx if none was uploaded separately.
                        if cover_bytes is None and (vres.get("meta") or {}).get("cover"):
                            import zipfile
                            try:
                                with zipfile.ZipFile(staged) as zf:
                                    cdata = zf.read(vres["meta"]["cover"])
                                    if len(cdata) <= parent.max_cover_bytes:
                                        if cdata.startswith(b"\x89PNG\r\n\x1a\n"):
                                            cover_bytes, cover_ext = cdata, ".png"
                                        elif cdata.startswith(b"\xff\xd8\xff"):
                                            cover_bytes, cover_ext = cdata, ".jpg"
                            except Exception:  # noqa: BLE001
                                pass

                        vmeta = vres.get("meta") or {}
                        sha = hashlib.sha256(cart_bytes).hexdigest()
                        title = str(meta.get("title") or vmeta.get("name") or "Untitled Game").strip()
                        desc = str(meta.get("description") or vmeta.get("description") or "").strip()
                        creator = str(meta.get("creator_name") or vmeta.get("creator") or "Anonymous").strip()
                        try:
                            players = int(meta.get("players") or vmeta.get("players") or 1)
                        except (TypeError, ValueError):
                            players = 1
                        parent_id = meta.get("parent_id") or vmeta.get("parent_id")
                        prompt_summary = str(meta.get("prompt_summary") or vmeta.get("prompt") or "").strip()
                        godot_ver = str(meta.get("godot_version") or "4.7.2").strip()

                        game, duplicate = parent.db.create_game(
                            staged_cart_path=staged, sha256=sha, size_bytes=len(cart_bytes),
                            title=title, description=desc, creator_name=creator, players=players,
                            parent_id=parent_id, prompt_summary=prompt_summary, godot_version=godot_ver,
                            device_id=dev_id, cover_bytes=cover_bytes, cover_ext=cover_ext,
                        )
                    return self._send_json(200 if duplicate else 201, {
                        "ok": True,
                        "duplicate": duplicate,
                        "game": _public_game(game, self._base()),
                    })

                if len(parts) == 4 and parts[:2] == ["v1", "games"] and parts[3] in ("session", "report"):
                    gid, action = parts[2], parts[3]
                    body, err = self._read_body(MAX_JSON_BODY)
                    if err:
                        return self._send_json(err[0], {"ok": False, "error": err[1], "detail": err[2]})
                    dev_id, derr = self._verify_device("POST", path, body)
                    if derr:
                        return self._send_json(derr[0], {"ok": False, "error": derr[1], "detail": derr[2]})
                    try:
                        payload = json.loads(body.decode("utf-8")) if body else {}
                        if not isinstance(payload, dict):
                            raise ValueError("JSON object required")
                    except ValueError as e:
                        return self._send_json(400, {"ok": False, "error": "bad_json", "detail": str(e)})

                    if action == "session":
                        if not parent.db.check_session_rate(dev_id):
                            return self._send_json(429, {"ok": False, "error": "rate_limited"})
                        ok = parent.db.record_session(
                            gid, dev_id,
                            duration_s=payload.get("duration_s", 0.0),
                            players_connected=payload.get("players_connected", 1),
                            remixed=bool(payload.get("remixed", False)),
                        )
                        if not ok:
                            return self._send_json(404, {"ok": False, "error": "not_found"})
                        return self._send_json(200, {"ok": True})

                    reason = str(payload.get("reason") or "inappropriate").strip()
                    detail = str(payload.get("detail") or "").strip()
                    ok, hidden = parent.db.record_report(gid, dev_id, reason=reason, detail=detail)
                    if not ok:
                        return self._send_json(404, {"ok": False, "error": "not_found"})
                    return self._send_json(200, {"ok": True, "reported": True, "hidden": hidden})

                return self._send_json(404, {"ok": False, "error": "not_found"})

        return Handler
