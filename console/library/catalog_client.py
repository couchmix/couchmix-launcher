"""HTTP client for the self-hosted Couchmix SQLite Game Catalog."""

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request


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

    def __init__(self, base_url=None, device_key=None, timeout_s=15.0):
        raw = base_url if base_url is not None else os.environ.get("COUCHMIX_CATALOG_URL", "")
        self.base_url = (raw or "").strip().rstrip("/")
        self.device_key = device_key
        self.timeout_s = float(timeout_s)

    def is_configured(self):
        return self.base_url.startswith(("http://", "https://"))

    def _request(self, method, path, *, body=None, content_type=None, signed=False):
        if not self.is_configured():
            return {"ok": False, "error": "catalog_unconfigured",
                    "detail": "No catalog server is configured (set COUCHMIX_CATALOG_URL)."}
        url = self.base_url + path
        body_bytes = body if isinstance(body, (bytes, bytearray)) else (b"" if body is None else body.encode("utf-8"))
        headers = {"Accept": "application/json"}
        if content_type:
            headers["Content-Type"] = content_type
        if signed:
            if self.device_key is None:
                return {"ok": False, "error": "no_device_key", "detail": "Console device key is unavailable."}
            sign_path = urllib.parse.urlsplit(path).path
            headers.update(self.device_key.sign_request(method, sign_path, body_bytes))
        req = urllib.request.Request(url, data=(body_bytes if method in ("POST", "PUT", "PATCH") else None),
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                data = json.loads(raw.decode("utf-8")) if raw else {}
                if isinstance(data, dict):
                    data.setdefault("ok", 200 <= resp.status < 300)
                    return data
                return {"ok": True, "data": data}
        except urllib.error.HTTPError as e:
            try:
                err_body = json.loads(e.read().decode("utf-8", "replace"))
                if isinstance(err_body, dict):
                    err_body.setdefault("ok", False)
                    err_body.setdefault("status", e.code)
                    return err_body
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "error": f"http_{e.code}", "status": e.code, "detail": str(e)}
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            return {"ok": False, "error": "catalog_unreachable", "detail": str(e)}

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
        with open(cmx_path, "rb") as f:
            cart_bytes = f.read()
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
        files = [("cart", os.path.basename(cmx_path), "application/octet-stream", cart_bytes)]
        if cover_path and os.path.isfile(cover_path):
            with open(cover_path, "rb") as cf:
                cbytes = cf.read()
            ctype = "image/jpeg" if cover_path.lower().endswith((".jpg", ".jpeg")) else "image/png"
            files.append(("cover", os.path.basename(cover_path), ctype, cbytes))
        body, ctype = _encode_multipart({"meta": json.dumps(meta)}, files)
        return self._request("POST", "/v1/games", body=body, content_type=ctype, signed=True)

    def send_session(self, game_id, duration_s, *, players_connected=1, remixed=False):
        safe_id = urllib.parse.quote(str(game_id), safe="")
        payload = json.dumps({
            "duration_s": float(max(0.0, duration_s)),
            "players_connected": int(max(1, players_connected)),
            "remixed": bool(remixed),
        })
        return self._request("POST", f"/v1/games/{safe_id}/session",
                             body=payload, content_type="application/json", signed=True)

    def report_game(self, game_id, reason, detail=""):
        safe_id = urllib.parse.quote(str(game_id), safe="")
        payload = json.dumps({"reason": str(reason)[:100], "detail": str(detail)[:500]})
        return self._request("POST", f"/v1/games/{safe_id}/report",
                             body=payload, content_type="application/json", signed=True)

    def takedowns(self):
        res = self._request("GET", "/v1/takedowns")
        if res.get("ok") and isinstance(res.get("hidden_ids"), list):
            return list(res["hidden_ids"])
        return []
