#!/usr/bin/env python3
"""Gate 0 itch.io OAuth PKCE (and Device Grant) smoke-test script.

Zero third-party dependencies (Python 3 standard library only).

Verifies that a registered Couchmix OAuth client_id can obtain a user token
and call all Milestone 022 scopes against itch.io:
  - profile:me            -> GET /profile
  - profile:owned         -> GET /profile/owned-keys
  - profile:collections   -> GET /profile/collections (+ GET /collections/<id>/collection-games)
  - game:view:uploads     -> GET /games/<id>/uploads + GET /uploads/<id>/download

Also verifies the live Cloudflare R2 download quirks:
  1. Stripping Authorization on cross-host 302 redirects (else R2 400).
  2. Using GET + Range: bytes=0-63 instead of HEAD (else R2 403).
  3. Paid game ownership check without bypassing min_price > 0.

Usage:
  ITCH_CLIENT_ID=<your-client-id> python3 dev/itch-oauth-smoke.py
  python3 dev/itch-oauth-smoke.py --client-id <id> --open
  python3 dev/itch-oauth-smoke.py --client-id <id> --device    # once urn:itchio:poll is approved
"""

import argparse
import base64
import hashlib
import http.client
import http.server
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

API_BASE = os.environ.get("COUCHMIX_ITCH_API_BASE", "https://api.itch.io").rstrip("/")
WEB_BASE = os.environ.get("COUCHMIX_ITCH_WEB_BASE", "https://itch.io").rstrip("/")
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/callback"
DEFAULT_COLLECTION_ID = 8552871
DEFAULT_FREE_GAME_ID = 1110109  # Varooom 3D (GBA) in Couchmix Test Picks
DEFAULT_PAID_GAME_ID = 415749   # Micro Mages ($9.99) in Couchmix Test Picks
DEFAULT_SCOPES = (
    "profile:me",
    "profile:owned",
    "profile:collections",
    "game:view:uploads",
)
USER_AGENT = "Couchmix-console/0.4 (+itch-oauth-smoke)"


def _as_list(val):
    """Normalize itch.io Lua/cjson arrays where empty tables serialize as {}."""
    if isinstance(val, list):
        return val
    if val == {}:
        return []
    return None


def make_pkce():
    """Return (code_verifier, code_challenge) for RFC 7636 S256 PKCE."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def redact_url(url):
    """Strip query parameters and fragments from a URL before printing."""
    if not url:
        return ""
    u = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((u.scheme, u.netloc, u.path, "<redacted>" if u.query else "", ""))


class CrossHostAuthStrippingRedirect(urllib.request.HTTPRedirectHandler):
    """Strip Authorization and Cookie headers whenever a redirect changes host/scheme/port."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_u = urllib.parse.urlsplit(req.full_url)
        new_u = urllib.parse.urlsplit(new_req.full_url)
        if (old_u.scheme.lower(), (old_u.hostname or "").lower(), old_u.port) != (
            new_u.scheme.lower(), (new_u.hostname or "").lower(), new_u.port
        ):
            for hdr in list(new_req.headers):
                if hdr.lower() in ("authorization", "cookie"):
                    new_req.remove_header(hdr)
            for hdr in list(new_req.unredirected_hdrs):
                if hdr.lower() in ("authorization", "cookie"):
                    new_req.unredirected_hdrs.pop(hdr, None)
        return new_req


def _build_opener():
    return urllib.request.build_opener(CrossHostAuthStrippingRedirect())


def api_json(method, path, *, token=None, form=None, params=None, timeout=20.0):
    """Issue a JSON API request to api.itch.io. Returns (status_code, parsed_json_or_dict)."""
    url = path if path.startswith(("http://", "https://")) else f"{API_BASE}{path}"
    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode(params)}"
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _build_opener().open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"raw": raw[:300]}
        return e.code, body


def probe_download_range(upload_id, token, download_key_id=None, timeout=20.0):
    """Test GET /uploads/{id}/download -> cross-host 302 -> R2 GET Range 0-63."""
    params = {}
    if download_key_id is not None:
        params["download_key_id"] = str(download_key_id)
    url = f"{API_BASE}/uploads/{int(upload_id)}/download"
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {token}",
            "Range": "bytes=0-63",
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    try:
        with _build_opener().open(req, timeout=timeout) as resp:
            head = resp.read(64)
            return {
                "ok": True,
                "status": resp.status,
                "final_url": redact_url(resp.geturl()),
                "content_range": resp.headers.get("Content-Range"),
                "content_length": resp.headers.get("Content-Length"),
                "magic_hex": head[:8].hex(),
                "bytes_read": len(head),
            }
    except urllib.error.HTTPError as e:
        body = e.read(300).decode("utf-8", "replace")
        return {
            "ok": False,
            "status": e.code,
            "final_url": redact_url(getattr(e, "url", "")),
            "detail": body[:200],
        }


def run_pkce_flow(client_id, redirect_uri, scopes, open_browser=False, timeout=300):
    """Run OAuth 2.0 Authorization Code + PKCE against a local loopback listener."""
    parsed = urllib.parse.urlsplit(redirect_uri)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8765
    expected_path = parsed.path or "/callback"

    verifier, challenge = make_pkce()
    state = secrets.token_urlsafe(16)
    result = {"code": None, "error": None, "state": None}
    done = threading.Event()

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            if u.path != expected_path:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(u.query)
            result["state"] = (qs.get("state") or [None])[0]
            result["code"] = (qs.get("code") or [None])[0]
            result["error"] = (qs.get("error") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            if result["code"]:
                body = "<h1>Couchmix OAuth complete</h1><p>You can close this tab and return to your terminal.</p>"
            else:
                body = f"<h1>Couchmix OAuth failed</h1><p>{result['error'] or 'missing code'}</p>"
            self.wfile.write(body.encode("utf-8"))
            done.set()

        def log_message(self, fmt, *args):
            pass  # never log query strings containing authorization codes

    server = http.server.HTTPServer((host, port), CallbackHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        auth_params = urllib.parse.urlencode({
            "client_id": client_id,
            "scope": " ".join(scopes),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        })
        auth_url = f"{WEB_BASE}/user/oauth?{auth_params}"
        print("\n=== Step 1: Authorize in browser ===")
        print(auth_url)
        if open_browser:
            webbrowser.open(auth_url)
        print(f"\nWaiting up to {timeout}s on {redirect_uri} ...")
        if not done.wait(timeout=timeout):
            raise RuntimeError("timed out waiting for OAuth callback")
    finally:
        server.shutdown()
        server.server_close()

    if result["error"]:
        raise RuntimeError(f"OAuth authorization error: {result['error']}")
    if result["state"] != state:
        raise RuntimeError("OAuth state mismatch")
    if not result["code"]:
        raise RuntimeError("OAuth callback did not include an authorization code")

    status, body = api_json(
        "POST",
        "/oauth/token",
        form={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": result["code"],
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    if status != 200 or not body.get("access_token"):
        raise RuntimeError(f"token exchange failed (HTTP {status}): {body.get('errors') or body.get('error') or body}")
    return body["access_token"]


def run_device_flow(client_id, scopes, timeout=600):
    """Run OAuth 2.0 Device Authorization Grant (urn:itchio:poll)."""
    verifier, challenge = make_pkce()
    status, start = api_json(
        "POST",
        "/oauth/device",
        form={
            "client_id": client_id,
            "scope": " ".join(scopes),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    if status != 200 or not start.get("device_code"):
        raise RuntimeError(f"device flow start failed (HTTP {status}): {start}")

    device_code = start["device_code"]
    interval = max(2, int(start.get("interval") or 5))
    expires_in = min(timeout, int(start.get("expires_in") or timeout))
    deadline = time.monotonic() + expires_in

    print("\n=== Step 1: Device Authorization Grant ===")
    print(f"Verification URL : {start.get('verification_uri')}")
    print(f"Complete URL     : {start.get('verification_uri_complete')}")
    print(f"User code        : {start.get('user_code')}")
    print(f"Polling every {interval}s (expires in {expires_in}s)...")

    while time.monotonic() < deadline:
        time.sleep(interval)
        pstatus, poll = api_json(
            "POST",
            "/oauth/device/poll",
            form={"client_id": client_id, "device_code": device_code},
        )
        if pstatus == 429:
            interval = min(interval * 2, 60)
            print(f"  429 rate limited -> backing off to {interval}s")
            continue
        state = poll.get("status")
        if state == "pending":
            continue
        if state == "approved" and poll.get("code"):
            tstatus, tbody = api_json(
                "POST",
                "/oauth/token",
                form={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": poll["code"],
                    "redirect_uri": "urn:itchio:poll",
                    "code_verifier": verifier,
                },
            )
            if tstatus != 200 or not tbody.get("access_token"):
                raise RuntimeError(f"device token exchange failed (HTTP {tstatus}): {tbody}")
            return tbody["access_token"]
        raise RuntimeError(f"device poll ended with status={state!r} (HTTP {pstatus}): {poll}")

    raise RuntimeError("device authorization timed out")


def verify_endpoints(token, collection_id, free_game_id, paid_game_id):
    """Run Gate 0 verification checks across all Milestone 022 endpoints."""
    failures = []
    warnings = []

    print("\n=== Step 2: Verify profile:me (GET /profile) ===")
    st, prof = api_json("GET", "/profile", token=token)
    user = prof.get("user") if isinstance(prof, dict) else None
    if st == 200 and isinstance(user, dict) and user.get("username"):
        print(f"  PASS: signed in as @{user['username']} (id={user.get('id')})")
    else:
        failures.append(f"profile:me failed (HTTP {st})")
        print(f"  FAIL: HTTP {st} {prof}")

    print("\n=== Step 3: Verify profile:owned (GET /profile/owned-keys) ===")
    st, owned = api_json("GET", "/profile/owned-keys", token=token, params={"per_page": 50})
    owned_keys = _as_list(owned.get("owned_keys")) if isinstance(owned, dict) else None
    owned_by_game = {}
    if st == 200 and owned_keys is not None:
        for k in owned_keys:
            if isinstance(k, dict) and k.get("game_id"):
                owned_by_game[int(k["game_id"])] = k.get("id")
        print(f"  PASS: {len(owned_keys)} owned keys on page 1")
    else:
        failures.append(f"profile:owned failed (HTTP {st})")
        print(f"  FAIL: HTTP {st} {owned}")

    print("\n=== Step 4: Verify profile:collections (GET /profile/collections) ===")
    st, colls = api_json("GET", "/profile/collections", token=token)
    clist = _as_list(colls.get("collections")) if isinstance(colls, dict) else None
    if st == 200 and clist is not None:
        print(f"  PASS: {len(clist)} collections visible")
    else:
        failures.append(f"profile:collections failed (HTTP {st})")
        print(f"  FAIL: HTTP {st} {colls}")

    print(f"\n=== Step 5: Check GET /collections/{collection_id}/collection-games ===")
    st, cgames = api_json("GET", f"/collections/{collection_id}/collection-games", token=token)
    entries = _as_list(cgames.get("collection_games")) if isinstance(cgames, dict) else None
    free_candidate = None
    paid_entry = None
    if st == 200 and entries is not None:
        print(f"  PASS: {len(entries)} games in collection {collection_id}")
        for entry in entries:
            g = entry.get("game") or {}
            gid = g.get("id")
            price = g.get("min_price") or 0
            print(f"    - [{gid}] {g.get('title')} (min_price={price}, url={g.get('url')})")
            if gid == paid_game_id:
                paid_entry = g
            elif price == 0 and free_candidate is None:
                free_candidate = g
    elif st == 403:
        warnings.append(f"collection:view not granted to OAuth token (HTTP 403): {cgames}")
        print(f"  WARN: HTTP 403 {cgames} (itch.io OAuth does not currently expose collection:view; "
              f"falling back to game {free_game_id} & {paid_game_id} for Steps 6-7)")
    else:
        failures.append(f"collection-games failed (HTTP {st})")
        print(f"  FAIL: HTTP {st} {cgames}")

    print("\n=== Step 6: Verify game:view:uploads + cross-host R2 GET Range ===")
    test_free_id = free_candidate["id"] if free_candidate else free_game_id
    test_free_title = free_candidate.get("title") if free_candidate else f"game {test_free_id}"
    st, up = api_json("GET", f"/games/{test_free_id}/uploads", token=token)
    uploads = _as_list(up.get("uploads")) if isinstance(up, dict) else None
    if st == 200 and uploads:
        chosen = uploads[0]
        print(f"  PASS: game {test_free_id} ({test_free_title}) has {len(uploads)} upload(s); "
              f"testing upload {chosen.get('id')} ({chosen.get('filename')})")
        probe = probe_download_range(chosen["id"], token, download_key_id=owned_by_game.get(test_free_id))
        if probe["ok"] and probe["status"] in (200, 206) and probe["bytes_read"] > 0:
            print(f"  PASS: download range succeeded (HTTP {probe['status']}, "
                  f"range={probe['content_range']}, magic={probe['magic_hex']}, "
                  f"final={probe['final_url']})")
        else:
            failures.append(f"upload download probe failed: {probe}")
            print(f"  FAIL: download probe failed: {probe}")
    else:
        failures.append(f"game:view:uploads failed on game {test_free_id} (HTTP {st})")
        print(f"  FAIL: HTTP {st} {up}")

    print(f"\n=== Step 7: Verify paid game gating (game {paid_game_id}) ===")
    owned_paid = paid_game_id in owned_by_game
    if paid_entry:
        print(f"  INFO: {paid_entry.get('title')} min_price={paid_entry.get('min_price')} owned={owned_paid}")
    st_p, up_p = api_json("GET", f"/games/{paid_game_id}/uploads", token=token)
    print(f"  INFO: GET /games/{paid_game_id}/uploads -> HTTP {st_p} (owned={owned_paid})")
    if not owned_paid:
        print("  PASS: unowned paid game detected; refusing to bypass monetization (QR purchase modal path)")
    else:
        print("  INFO: account already owns this game (download_key_id present)")

    print("\n=== Summary ===")
    for w in warnings:
        print(f"  WARN: {w}")
    if failures:
        print(f"FAILED ({len(failures)} issue(s)):")
        for f in failures:
            print(f"  - {f}")
        return 1
    print("GATE 0 CORE OAUTH CHECKS PASSED (no tokens or signed URLs printed).")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Gate 0 itch.io OAuth PKCE / Device Grant smoke test.")
    p.add_argument("--client-id", default=os.environ.get("ITCH_CLIENT_ID"),
                   help="itch.io OAuth client_id (or set ITCH_CLIENT_ID)")
    p.add_argument("--redirect-uri", default=DEFAULT_REDIRECT_URI,
                   help=f"PKCE loopback redirect URI (default: {DEFAULT_REDIRECT_URI})")
    p.add_argument("--collection-id", type=int, default=DEFAULT_COLLECTION_ID,
                   help=f"Collection ID to test (default: {DEFAULT_COLLECTION_ID})")
    p.add_argument("--free-game-id", type=int, default=DEFAULT_FREE_GAME_ID,
                   help=f"Free game ID fallback for uploads/R2 probe (default: {DEFAULT_FREE_GAME_ID})")
    p.add_argument("--paid-game-id", type=int, default=DEFAULT_PAID_GAME_ID,
                   help=f"Paid game ID for gating check (default: {DEFAULT_PAID_GAME_ID})")
    p.add_argument("--scopes", default=" ".join(DEFAULT_SCOPES),
                   help="Space-separated OAuth scopes to request")
    p.add_argument("--device", action="store_true",
                   help="Use Device Authorization Grant (urn:itchio:poll) instead of PKCE loopback")
    p.add_argument("--token", default=os.environ.get("ITCH_ACCESS_TOKEN"),
                   help="Skip interactive OAuth and test an existing token/API key (or ITCH_ACCESS_TOKEN)")
    p.add_argument("--open", action="store_true", help="Open the authorization URL in the system browser")
    p.add_argument("--timeout", type=int, default=300, help="Auth timeout in seconds")
    a = p.parse_args(argv)

    scopes = tuple(s for s in a.scopes.split() if s)
    token = a.token
    if not token:
        if not a.client_id:
            p.error("pass --client-id <id> (or set ITCH_CLIENT_ID / --token)")
        if a.device:
            token = run_device_flow(a.client_id, scopes, timeout=a.timeout)
        else:
            token = run_pkce_flow(a.client_id, a.redirect_uri, scopes,
                                  open_browser=a.open, timeout=a.timeout)

    return verify_endpoints(token, a.collection_id, a.free_game_id, a.paid_game_id)


if __name__ == "__main__":
    sys.exit(main())
