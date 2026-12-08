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


# ─── responsive RoomGlass HTML5 page (matches Couchmix Launcher) ───────────

ROOM_SCENES = ("dawn", "midday", "golden-hour", "dusk", "late-night")

_LIGHT_TOKENS = {
    "scheme": "light",
    "ground": "#F4F4F1",
    "raised": "#E4E4DF",
    "raised2": "#D3D3CF",
    "glass_row": "rgba(228, 228, 223, 0.58)",
    "glass_row_hover": "rgba(211, 211, 207, 0.76)",
    # Matches RoomGlass.qml: 0.43 glass over ground vs 0.46 menu over ground => (1 - 0.065) * 0.46 = 0.43.
    "pane_bg": "rgba(244, 244, 241, 0.065)",
    "pane_fallback": "rgba(244, 244, 241, 0.86)",
    "row_sep": "rgba(244, 244, 241, 0.58)",
    "field_bg": "#E4E4DF",
    "field_focus": "#F4F4F1",
    "text": "#191915",
    "muted": "#64645D",
    "divider": "rgba(25, 25, 21, 0.36)",
    "drop_stroke": "rgba(25, 25, 21, 0.22)",
    "accent": "#FF6B2C",
    "on_accent": "#22110B",
    "ring": "#E9570B",
    "ring_glow": "rgba(233, 87, 11, 0.22)",
    "sky": "#0D6ABB",
    "sky_bg": "rgba(13, 106, 187, 0.13)",
    "coral": "#996302",
    "coral_on_panel": "#7D5002",
    "coral_bg": "rgba(153, 99, 2, 0.13)",
    "ok_bg": "rgba(25, 25, 21, 0.08)",
    "track_bg": "rgba(25, 25, 21, 0.12)",
    "room_opacity": "0.46",
    "room_zoom": "1",
    "btn_hover_filter": "brightness(0.95)",
}

_DARK_TOKENS = {
    "scheme": "dark",
    "ground": "#121316",
    "raised": "#1E2023",
    "raised2": "#2C2D31",
    # Exact Theme.qml glassRow: #dc414a5d -> rgba(65, 74, 93, 0.863)
    "glass_row": "rgba(65, 74, 93, 0.863)",
    "glass_row_hover": "rgba(79, 90, 112, 0.92)",
    # Matches RoomGlass.qml: 0.35 glass over ground vs 0.36 menu over ground => (1 - 0.028) * 0.36 = 0.35.
    "pane_bg": "rgba(18, 19, 22, 0.028)",
    "pane_fallback": "rgba(18, 19, 22, 0.86)",
    "row_sep": "rgba(18, 19, 22, 0.72)",
    "field_bg": "#1E2023",
    "field_focus": "#25272B",
    "text": "#F4F5F8",
    "muted": "#AAABAE",
    "divider": "rgba(244, 245, 248, 0.36)",
    "drop_stroke": "rgba(244, 245, 248, 0.22)",
    "accent": "#FF6B2C",
    "on_accent": "#22110B",
    "ring": "#FF6B2C",
    "ring_glow": "rgba(255, 107, 44, 0.26)",
    "sky": "#8EC2FD",
    "sky_bg": "rgba(142, 194, 253, 0.15)",
    "coral": "#FEBC66",
    "coral_on_panel": "#FEBC66",
    "coral_bg": "rgba(254, 188, 102, 0.15)",
    "ok_bg": "rgba(244, 245, 248, 0.12)",
    "track_bg": "rgba(18, 19, 22, 0.65)",
    "room_opacity": "0.36",
    "room_zoom": "1",
    "btn_hover_filter": "brightness(1.08)",
}

# Synced with launcher/couchmix_launcher/theme.py room_theme().
_SCENE_THEMES = {
    "dawn": {
        **_LIGHT_TOKENS,
        "focus_tint": "#FFD2A8",
        "focus_text": "#191915",
        "focus_detail": "#5A5A54",
        "ambient": (
            "radial-gradient(circle at 82% 18%, rgba(255, 198, 178, 0.46), transparent 52%),"
            "radial-gradient(circle at 18% 82%, rgba(140, 152, 206, 0.34), transparent 55%)"
        ),
    },
    "midday": {
        **_LIGHT_TOKENS,
        "focus_tint": "#9FDEFF",
        "focus_text": "#191915",
        "focus_detail": "#5A5A54",
        "ambient": (
            "radial-gradient(circle at 80% 18%, rgba(132, 205, 255, 0.44), transparent 54%),"
            "radial-gradient(circle at 20% 80%, rgba(196, 174, 220, 0.32), transparent 55%)"
        ),
    },
    "golden-hour": {
        **_LIGHT_TOKENS,
        "focus_tint": "#FFD2A8",
        "focus_text": "#191915",
        "focus_detail": "#5A5A54",
        "ambient": (
            "radial-gradient(circle at 80% 22%, rgba(255, 176, 92, 0.46), transparent 52%),"
            "radial-gradient(circle at 18% 82%, rgba(154, 108, 128, 0.30), transparent 55%)"
        ),
    },
    "dusk": {
        **_DARK_TOKENS,
        "focus_tint": "#603121",
        "focus_text": "#F4F5F8",
        "focus_detail": "#AAABAE",
        "ambient": (
            "radial-gradient(circle at 82% 20%, rgba(212, 108, 118, 0.34), transparent 52%),"
            "radial-gradient(circle at 20% 80%, rgba(104, 62, 134, 0.34), transparent 56%)"
        ),
    },
    "late-night": {
        **_DARK_TOKENS,
        "focus_tint": "#38F2DE",
        "focus_text": "#191915",
        "focus_detail": "#5A5A54",
        "room_zoom": "1.075",
        "ambient": (
            "radial-gradient(circle at 82% 16%, rgba(72, 116, 212, 0.32), transparent 48%),"
            "radial-gradient(circle at 24% 82%, rgba(68, 48, 138, 0.36), transparent 56%)"
        ),
    },
}

_FONT_ASSETS = (
    ("Figtree-SemiBold.ttf", "fonts/Figtree-SemiBold.ttf", 600),
    ("Figtree-Bold.ttf", "fonts/Figtree-Bold.ttf", 700),
    ("Figtree-ExtraBold.ttf", "fonts/Figtree-ExtraBold.ttf", 800),
)


def default_room_scene(local_hour=None):
    """Match launcher/couchmix_launcher/console.py's time-of-day room schedule."""
    if local_hour is None:
        local_hour = time.localtime().tm_hour
    if local_hour < 5 or local_hour >= 21:
        return "late-night"
    if local_hour < 9:
        return "dawn"
    if local_hour < 16:
        return "midday"
    if local_hour < 19:
        return "golden-hour"
    return "dusk"


def normalize_scene(scene):
    if isinstance(scene, str) and scene in _SCENE_THEMES:
        return scene
    return default_room_scene()


def _discover_launcher_assets_dir(explicit=None):
    """Locate the sibling launcher directory (repo `launcher/` or Pi `couchmix-launcher/`)."""
    if explicit is not None:
        if explicit and os.path.isdir(explicit):
            if os.path.isdir(os.path.join(explicit, "fonts")) or os.path.isdir(os.path.join(explicit, "assets", "room")):
                return explicit
        return None
    parent = os.path.dirname(_CONSOLE_DIR)
    for cand in (
        os.path.join(parent, "launcher"),
        os.path.join(parent, "couchmix-launcher"),
    ):
        if os.path.isdir(cand):
            if os.path.isdir(os.path.join(cand, "fonts")) or os.path.isdir(os.path.join(cand, "assets", "room")):
                return cand
    return None


def _build_asset_map(assets_dir, scene):
    """Build a strict allowlist mapping URL asset names to (abs_path, content_type)."""
    if not assets_dir:
        return {}
    mapping = {}
    for name, rel, _weight in _FONT_ASSETS:
        p = os.path.join(assets_dir, rel)
        if os.path.isfile(p):
            mapping[name] = (p, "font/ttf")
    menu_jpg = os.path.join(assets_dir, "assets", "room", "menu", f"{scene}.jpg")
    if os.path.isfile(menu_jpg):
        mapping["room-menu.jpg"] = (menu_jpg, "image/jpeg")
    return mapping


def render_page_html(
    *,
    scene=None,
    asset_prefix="",
    has_room_image=False,
    has_fonts=False,
    uploads_enabled=True,
):
    """Render the responsive Couchmix RoomGlass HTML page for the active room scene."""
    resolved_scene = normalize_scene(scene)
    t = _SCENE_THEMES[resolved_scene]

    font_rules = []
    if has_fonts and asset_prefix:
        for name, _rel, weight in _FONT_ASSETS:
            font_rules.append(
                f'@font-face {{ font-family: "Figtree"; src: url("{asset_prefix}/{name}") format("truetype"); '
                f'font-weight: {weight}; font-style: normal; font-display: swap; }}'
            )
    font_css = "\n  ".join(font_rules)

    room_img_css = ""
    if has_room_image and asset_prefix:
        room_img_css = (
            f'.room-photo {{ background-image: url("{asset_prefix}/room-menu.jpg"); }}'
        )

    lead_text = (
        "Paste a link or drop a .cmx cartridge — it appears on your TV right away."
        if uploads_enabled
        else "Paste a link — it appears on your TV right away."
    )
    upload_hidden = "" if uploads_enabled else " hidden"

    return _PAGE_TEMPLATE.format(
        scene=resolved_scene,
        font_css=font_css,
        room_img_css=room_img_css,
        lead_text=lead_text,
        upload_hidden=upload_hidden,
        **t,
    )


_PAGE_TEMPLATE = """<!doctype html>
<html lang="en" data-scene="{scene}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="{ground}">
<title>Add a game or catalog · Couchmix</title>
<style>
  {font_css}
  :root {{
    color-scheme: {scheme};
    --ground: {ground};
    --raised: {raised};
    --raised2: {raised2};
    --glass-row: {glass_row};
    --glass-row-hover: {glass_row_hover};
    --pane-bg: {pane_bg};
    --pane-fallback: {pane_fallback};
    --row-sep: {row_sep};
    --field-bg: {field_bg};
    --field-focus: {field_focus};
    --text: {text};
    --muted: {muted};
    --divider: {divider};
    --drop-stroke: {drop_stroke};
    --accent: {accent};
    --on-accent: {on_accent};
    --ring: {ring};
    --ring-glow: {ring_glow};
    --focus-tint: {focus_tint};
    --focus-text: {focus_text};
    --focus-detail: {focus_detail};
    --sky: {sky};
    --sky-bg: {sky_bg};
    --coral: {coral};
    --coral-on-panel: {coral_on_panel};
    --coral-bg: {coral_bg};
    --ok-bg: {ok_bg};
    --track-bg: {track_bg};
    --room-opacity: {room_opacity};
    --room-zoom: {room_zoom};
    --btn-hover-filter: {btn_hover_filter};
    --font-sans: "Figtree", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  }}

  *, *::before, *::after {{ box-sizing: border-box; }}

  html, body {{
    margin: 0;
    padding: 0;
    background-color: var(--ground);
    color: var(--text);
    font-family: var(--font-sans);
    font-weight: 600;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }}

  /* Full-bleed living room backdrop, matching Main.qml */
  .room-bg {{
    position: fixed;
    inset: 0;
    z-index: 0;
    pointer-events: none;
    overflow: hidden;
    background-color: var(--ground);
    background-image: {ambient};
  }}
  .room-photo {{
    position: absolute;
    right: 0;
    bottom: 0;
    width: calc(100% * var(--room-zoom));
    height: calc(100% * var(--room-zoom));
    background-size: cover;
    background-position: right bottom;
    background-repeat: no-repeat;
    opacity: var(--room-opacity);
  }}
  {room_img_css}

  .shell {{
    position: relative;
    z-index: 1;
    width: 100%;
    max-width: 1080px;
    margin: 0 auto;
    padding:
      max(16px, env(safe-area-inset-top))
      max(12px, env(safe-area-inset-right))
      max(32px, env(safe-area-inset-bottom))
      max(12px, env(safe-area-inset-left));
  }}

  /* Top bar matching TopBar.qml: title | hairline | context, status pill on right */
  .topbar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 4px 8px 16px;
  }}
  .brand-group {{
    display: flex;
    align-items: center;
    gap: 14px;
    min-width: 0;
  }}
  .brand {{
    font-size: 1.2rem;
    font-weight: 700;
    letter-spacing: -0.015em;
    color: var(--text);
    white-space: nowrap;
  }}
  .hairline {{
    width: 2px;
    height: 1.2rem;
    border-radius: 1px;
    background: var(--divider);
    flex-shrink: 0;
  }}
  .context {{
    font-size: 0.96rem;
    font-weight: 600;
    color: var(--text);
    opacity: 0.72;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .conn-pill {{
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 4px 2px;
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--text);
    white-space: nowrap;
    flex-shrink: 0;
  }}
  .conn-pill.bad {{ color: var(--coral); }}
  .conn-pill svg {{
    width: 19px;
    height: 19px;
    flex-shrink: 0;
  }}

  /* Frosted RoomGlass main pane — matches RoomGlass.qml:
     only the sampled artwork is soft, clipped cleanly with no rim or drop shadow. */
  .pane {{
    background: var(--pane-bg);
    -webkit-backdrop-filter: blur(42px);
    backdrop-filter: blur(42px);
    border-radius: 22px;
    overflow: hidden;
    padding: 22px 18px 24px;
  }}
  @supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {{
    .pane {{
      background: var(--pane-fallback);
    }}
  }}

  .pane-head {{
    margin-bottom: 24px;
  }}
  h1 {{
    margin: 0 0 8px;
    font-size: clamp(1.55rem, 1.25rem + 1.3vw, 2.2rem);
    font-weight: 800;
    letter-spacing: -0.024em;
    line-height: 1.1;
    color: var(--text);
  }}
  .lead {{
    margin: 0;
    font-size: clamp(0.92rem, 0.88rem + 0.25vw, 1.02rem);
    font-weight: 600;
    line-height: 1.45;
    color: var(--muted);
    max-width: 64ch;
    text-wrap: balance;
  }}

  /* Responsive SplitPane workspace */
  .workspace {{
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 28px;
    align-items: start;
  }}
  .actions-col {{
    display: flex;
    flex-direction: column;
    gap: 28px;
    min-width: 0;
  }}
  .session-col {{
    min-width: 0;
  }}

  .sec {{
    min-width: 0;
  }}
  .sec[hidden] {{
    display: none;
  }}
  .sec-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 10px;
  }}
  .sec-title {{
    margin: 0;
    font-size: 1.05rem;
    font-weight: 700;
    letter-spacing: -0.01em;
    color: var(--text);
  }}
  .sec-meta {{
    font-size: 0.84rem;
    font-weight: 600;
    color: var(--muted);
    white-space: nowrap;
  }}
  .sec-sub {{
    margin: 0 0 12px;
    font-size: 0.88rem;
    font-weight: 600;
    line-height: 1.45;
    color: var(--muted);
  }}
  .sec-sub strong {{
    color: var(--text);
    font-weight: 700;
  }}

  /* Link input form */
  .link-form {{
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  .link-bar {{
    display: flex;
    flex-direction: column;
    gap: 10px;
  }}
  input[name=url] {{
    width: 100%;
    min-width: 0;
    height: 54px;
    padding: 0 16px;
    font-family: var(--font-sans);
    font-size: 1rem;
    font-weight: 600;
    color: var(--text);
    background: var(--field-bg);
    border: 2px solid transparent;
    border-radius: 16px;
    outline: none;
    transition: background-color 150ms ease, border-color 150ms ease, box-shadow 150ms ease;
  }}
  input[name=url]::placeholder {{
    color: var(--muted);
    opacity: 0.85;
  }}
  input[name=url]:focus {{
    background: var(--field-focus);
    border-color: var(--ring);
    box-shadow: 0 0 0 3px var(--ring-glow);
  }}

  /* Primary button matching Ringed + FocusLift */
  .btn-primary {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    width: 100%;
    height: 54px;
    padding: 0 22px;
    border: 0;
    border-radius: 16px;
    background: var(--focus-tint);
    color: var(--focus-text);
    font-family: var(--font-sans);
    font-size: 0.98rem;
    font-weight: 700;
    letter-spacing: -0.005em;
    cursor: pointer;
    white-space: nowrap;
    flex-shrink: 0;
    transition: transform 180ms cubic-bezier(0.22, 1.4, 0.36, 1), filter 150ms ease, opacity 150ms ease;
  }}
  .btn-primary:hover:not(:disabled) {{
    transform: scale(1.014);
    filter: var(--btn-hover-filter);
  }}
  .btn-primary:active:not(:disabled) {{
    transform: scale(0.99);
  }}
  .btn-primary:focus-visible {{
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }}
  .btn-primary:disabled {{
    opacity: 0.62;
    cursor: default;
  }}

  /* Inline feedback line matching AddGame.qml addNote (collapsed when empty) */
  .msg {{
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 2px 2px 0;
    font-size: 0.92rem;
    font-weight: 700;
    line-height: 1.35;
    color: var(--text);
  }}
  .msg:empty {{
    display: none;
  }}
  .msg.busy {{
    color: var(--sky);
  }}
  .msg.ok {{
    color: var(--text);
  }}
  .msg.bad {{
    color: var(--coral-on-panel);
  }}
  .msg svg {{
    width: 18px;
    height: 18px;
    flex-shrink: 0;
  }}

  /* Tactile .cmx dropzone */
  .dropzone {{
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    width: 100%;
    min-height: 142px;
    padding: 24px 20px;
    border-radius: 20px;
    background: var(--glass-row);
    border: 2px dashed var(--drop-stroke);
    cursor: pointer;
    text-align: center;
    color: var(--text);
    transition:
      background-color 180ms ease,
      border-color 180ms ease,
      color 180ms ease,
      transform 200ms cubic-bezier(0.22, 1.4, 0.36, 1);
  }}
  .dropzone input[type=file] {{
    display: none;
  }}
  .drop-badge {{
    width: 46px;
    height: 46px;
    border-radius: 50%;
    background: var(--field-bg);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--text);
    transition: background-color 180ms ease, color 180ms ease;
  }}
  .drop-badge svg {{
    width: 22px;
    height: 22px;
  }}
  .drop-title {{
    font-size: 1rem;
    font-weight: 700;
    letter-spacing: -0.01em;
    color: inherit;
  }}
  .drop-hint {{
    font-size: 0.86rem;
    font-weight: 600;
    color: var(--muted);
    transition: color 180ms ease;
  }}
  .dropzone:hover, .dropzone.drag {{
    background: var(--focus-tint);
    border-style: solid;
    border-color: var(--focus-tint);
    color: var(--focus-text);
    transform: scale(1.01);
  }}
  .dropzone:hover .drop-badge, .dropzone.drag .drop-badge {{
    background: rgba(25, 25, 21, 0.12);
    color: var(--focus-text);
  }}
  .dropzone:hover .drop-hint, .dropzone.drag .drop-hint {{
    color: var(--focus-detail);
  }}
  .dropzone:focus-within {{
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }}

  /* Grouped rows matching Settings.qml & Pairing.qml (2px ground dividers) */
  .group-panel {{
    display: flex;
    flex-direction: column;
    gap: 2px;
    border-radius: 20px;
    overflow: hidden;
    background: var(--row-sep);
  }}
  .group-panel:empty {{
    display: none;
  }}
  .uploads {{
    margin-top: 12px;
  }}

  .up-row {{
    background: var(--glass-row);
    padding: 13px 16px;
  }}
  .up-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 9px;
  }}
  .up-name {{
    min-width: 0;
    flex: 1 1 auto;
    font-size: 0.92rem;
    font-weight: 700;
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .up-state {{
    flex-shrink: 0;
    font-size: 0.82rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    color: var(--sky);
    text-align: right;
  }}
  .up-state.ok {{ color: var(--text); }}
  .up-state.bad {{ color: var(--coral-on-panel); }}
  .up-head.wrap-err {{
    flex-wrap: wrap;
    row-gap: 4px;
  }}
  .up-head.wrap-err .up-state {{
    flex-basis: 100%;
    text-align: left;
  }}

  /* ProgressBar.qml style pill track */
  .bar-track {{
    width: 100%;
    height: 7px;
    border-radius: 999px;
    background: var(--track-bg);
    overflow: hidden;
  }}
  .bar-fill {{
    height: 100%;
    width: 0%;
    min-width: 7px;
    border-radius: 999px;
    background: var(--sky);
    transition: width 140ms linear, background-color 180ms ease;
  }}
  .bar-fill.ok {{ background: var(--text); }}
  .bar-fill.bad {{ background: var(--coral-on-panel); }}

  /* Sent This Session rows */
  .session-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 6px 14px;
    background: var(--glass-row);
    padding: 14px 16px;
  }}
  .row-main {{
    min-width: 0;
    flex: 1 1 170px;
  }}
  .row-title {{
    font-size: 0.94rem;
    font-weight: 700;
    color: var(--text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .row-sub {{
    margin-top: 2px;
    font-size: 0.8rem;
    font-weight: 600;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }}
  .row-status {{
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
    max-width: 100%;
    padding: 5px 10px;
    border-radius: 10px;
    font-size: 0.8rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
    line-height: 1.25;
  }}
  .row-status svg {{
    width: 15px;
    height: 15px;
    flex-shrink: 0;
  }}
  .row-status.ok {{
    background: var(--ok-bg);
    color: var(--text);
  }}
  .row-status.busy {{
    background: var(--sky-bg);
    color: var(--sky);
  }}
  .row-status.bad {{
    background: var(--coral-bg);
    color: var(--coral-on-panel);
  }}

  /* Empty state inside session panel */
  .empty-state {{
    background: var(--glass-row);
    padding: 28px 20px;
    text-align: center;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
  }}
  .empty-icon {{
    width: 40px;
    height: 40px;
    border-radius: 50%;
    background: var(--field-bg);
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--muted);
    margin-bottom: 4px;
  }}
  .empty-icon svg {{
    width: 20px;
    height: 20px;
  }}
  .empty-title {{
    margin: 0;
    font-size: 0.95rem;
    font-weight: 700;
    color: var(--text);
  }}
  .empty-sub {{
    margin: 0;
    font-size: 0.84rem;
    font-weight: 600;
    line-height: 1.4;
    color: var(--muted);
    max-width: 30ch;
  }}

  @media (max-width: 479px) {{
    .session-row {{
      flex-direction: column;
      align-items: flex-start;
      gap: 8px;
    }}
    .row-main {{
      flex: none;
      width: 100%;
    }}
  }}

  @media (max-width: 380px) {{
    .hairline, .context {{ display: none; }}
  }}

  /* Tablet */
  @media (min-width: 560px) {{
    .shell {{
      padding:
        max(24px, env(safe-area-inset-top))
        max(24px, env(safe-area-inset-right))
        max(44px, env(safe-area-inset-bottom))
        max(24px, env(safe-area-inset-left));
    }}
    .topbar {{
      padding: 4px 10px 20px;
    }}
    .pane {{
      border-radius: 26px;
      padding: 30px 28px 32px;
    }}
    .link-bar {{
      flex-direction: row;
      align-items: stretch;
    }}
    .link-bar input[name=url] {{
      flex: 1 1 auto;
    }}
    .btn-primary {{
      width: auto;
    }}
  }}

  /* Desktop SplitPane */
  @media (min-width: 880px) {{
    .shell {{
      padding:
        max(36px, env(safe-area-inset-top))
        max(40px, env(safe-area-inset-right))
        max(56px, env(safe-area-inset-bottom))
        max(40px, env(safe-area-inset-left));
    }}
    .topbar {{
      padding: 0 12px 24px;
    }}
    .brand {{
      font-size: 1.35rem;
    }}
    .pane {{
      padding: 38px 40px 42px;
    }}
    .pane-head {{
      margin-bottom: 30px;
    }}
    .workspace {{
      grid-template-columns: minmax(0, 1.18fr) minmax(0, 0.92fr);
      gap: 38px;
    }}
    .actions-col {{
      gap: 32px;
    }}
    .session-col {{
      position: sticky;
      top: 24px;
    }}
    .dropzone {{
      min-height: 164px;
      padding: 30px 24px;
    }}
    .empty-state {{
      padding: 44px 24px;
    }}
  }}

  @media (prefers-reduced-motion: reduce) {{
    *, *::before, *::after {{
      transition-duration: 0.01ms !important;
      animation-duration: 0.01ms !important;
    }}
  }}
</style>
</head>
<body>
<div class="room-bg" aria-hidden="true"><div class="room-photo"></div></div>

<div class="shell">
  <header class="topbar">
    <div class="brand-group">
      <span class="brand">Couchmix</span>
      <span class="hairline" aria-hidden="true"></span>
      <span class="context">Wi-Fi drop</span>
    </div>
    <div id="conn-pill" class="conn-pill" role="status" aria-live="polite">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M12 19.5h.01M9.17 16.17a4 4 0 0 1 5.66 0M6.34 13.34a8 8 0 0 1 11.32 0M3.51 10.51a12 12 0 0 1 16.98 0"/>
      </svg>
      <span id="conn-text">Connected</span>
    </div>
  </header>

  <main class="pane">
    <div class="pane-head">
      <h1>Add a game or catalog</h1>
      <p id="lead-text" class="lead">{lead_text}</p>
    </div>

    <div class="workspace">
      <div class="actions-col">
        <section class="sec" aria-labelledby="link-heading">
          <div class="sec-head">
            <h2 id="link-heading" class="sec-title">Paste a link</h2>
          </div>
          <p class="sec-sub">Supports <strong>.cmx.json</strong>, <strong>.cmx</strong>, <strong>catalog.json</strong>, or GitHub <strong>owner/repo</strong>.</p>
          <form id="link-form" class="link-form" autocomplete="off">
            <div class="link-bar">
              <input id="url-input" name="url" type="text" inputmode="url"
                     placeholder="https://example.com/game.cmx.json"
                     autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
                     required autofocus>
              <button id="send-btn" class="btn-primary" type="submit">Add to Couchmix</button>
            </div>
            <div id="msg" class="msg" role="status" aria-live="polite"></div>
          </form>
        </section>

        <section id="upload-card" class="sec" aria-labelledby="upload-heading"{upload_hidden}>
          <div class="sec-head">
            <h2 id="upload-heading" class="sec-title">Upload a .cmx file</h2>
            <span class="sec-meta">Updates keep saves</span>
          </div>
          <label id="dropzone" class="dropzone" for="file-input">
            <span class="drop-badge" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M12 16V5M7.5 9.5 12 5l4.5 4.5M5 20h14"/>
              </svg>
            </span>
            <span class="drop-title">Choose .cmx files</span>
            <span class="drop-hint">or drag and drop here</span>
            <input id="file-input" type="file" accept=".cmx,application/octet-stream,application/zip" multiple>
          </label>
          <div id="upload-list" class="group-panel uploads"></div>
        </section>
      </div>

      <section class="sec session-col" aria-labelledby="session-heading">
        <div class="sec-head">
          <h2 id="session-heading" class="sec-title">Sent this session</h2>
          <span id="links-count" class="sec-meta"></span>
        </div>
        <div id="links" class="group-panel">
          <div class="empty-state">
            <span class="empty-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01"/>
              </svg>
            </span>
            <p class="empty-title">Nothing sent yet</p>
            <p class="empty-sub">Links and cartridges you send here appear on your TV right away.</p>
          </div>
        </div>
      </section>
    </div>
  </main>
</div>

<script>
(function() {{
  var base = window.location.pathname.replace(/\\/+$/, "");
  var form = document.getElementById("link-form");
  var input = document.getElementById("url-input");
  var btn = document.getElementById("send-btn");
  var msg = document.getElementById("msg");
  var linksEl = document.getElementById("links");
  var linksCount = document.getElementById("links-count");
  var uploadCard = document.getElementById("upload-card");
  var leadText = document.getElementById("lead-text");
  var dropzone = document.getElementById("dropzone");
  var fileInput = document.getElementById("file-input");
  var uploadList = document.getElementById("upload-list");
  var connPill = document.getElementById("conn-pill");
  var connText = document.getElementById("conn-text");
  var pollTimer = null;
  var closed = false;

  var ICON_PATHS = {{
    check: "M5 12.5l4.5 4.5L19 7.5",
    busy: "M12 4v11M7.5 10.5 12 15l4.5-4.5M5 20h14",
    bad: "M12 7v6M12 17h.01M12 3a9 9 0 1 1 0 18a9 9 0 1 1 0-18z",
    pad: "M7.5 7h9A4.5 4.5 0 0 1 21 11.5v1.8a3.7 3.7 0 0 1-6.7 2.2L13.3 14h-2.6l-1 1.5A3.7 3.7 0 0 1 3 13.3v-1.8A4.5 4.5 0 0 1 7.5 7zM8 9.8v3.4M6.3 11.5h3.4M15.5 10.5h.01M17.5 12.5h.01"
  }};

  function makeIcon(name) {{
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    var path = document.createElementNS(ns, "path");
    path.setAttribute("d", ICON_PATHS[name] || ICON_PATHS.check);
    svg.appendChild(path);
    return svg;
  }}

  function setMsg(tone, text) {{
    msg.textContent = "";
    if (!text) {{
      msg.className = "msg";
      return;
    }}
    msg.className = "msg " + (tone || "ok");
    msg.appendChild(makeIcon(tone === "bad" ? "bad" : tone === "busy" ? "busy" : "check"));
    var span = document.createElement("span");
    span.textContent = text;
    msg.appendChild(span);
  }}

  function setConn(state, text) {{
    connPill.className = "conn-pill" + (state === "bad" ? " bad" : "");
    connText.textContent = text;
  }}

  function fmtBytes(n) {{
    if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return Math.round(n / 1024) + " KB";
    return n + " B";
  }}

  function isActiveStatus(st) {{
    return st.indexOf("...") !== -1 || st.indexOf("Uploading") === 0;
  }}

  function renderLinks(items) {{
    linksEl.textContent = "";
    if (!items || !items.length) {{
      linksCount.textContent = "";
      var empty = document.createElement("div");
      empty.className = "empty-state";
      var iconWrap = document.createElement("span");
      iconWrap.className = "empty-icon";
      iconWrap.setAttribute("aria-hidden", "true");
      iconWrap.appendChild(makeIcon("pad"));
      var title = document.createElement("p");
      title.className = "empty-title";
      title.textContent = "Nothing sent yet";
      var sub = document.createElement("p");
      sub.className = "empty-sub";
      sub.textContent = "Links and cartridges you send here appear on your TV right away.";
      empty.appendChild(iconWrap);
      empty.appendChild(title);
      empty.appendChild(sub);
      linksEl.appendChild(empty);
      return false;
    }}

    linksCount.textContent = items.length === 1 ? "1 item" : (items.length + " items");
    var busy = false;
    items.slice().reverse().forEach(function(item) {{
      var st = item.status || "";
      var active = isActiveStatus(st);
      if (active) busy = true;

      var row = document.createElement("div");
      row.className = "session-row";

      var main = document.createElement("div");
      main.className = "row-main";
      var nm = document.createElement("div");
      nm.className = "row-title";
      nm.textContent = item.title || item.url || "Link";
      var meta = document.createElement("div");
      meta.className = "row-sub";
      meta.textContent = item.url || "";
      main.appendChild(nm);
      if (item.url && item.url !== item.title) main.appendChild(meta);

      var bad = item.tone === "bad";
      var kind = bad ? "bad" : (active ? "busy" : "ok");
      var badge = document.createElement("span");
      badge.className = "row-status " + kind;
      badge.appendChild(makeIcon(bad ? "bad" : (active ? "busy" : "check")));
      var label = document.createElement("span");
      label.textContent = st || (bad ? "Error" : "Added");
      badge.appendChild(label);

      row.appendChild(main);
      row.appendChild(badge);
      linksEl.appendChild(row);
    }});
    return busy;
  }}

  function schedulePoll(fast) {{
    if (closed) return;
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(refreshStatus, fast ? 1500 : 4000);
  }}

  function refreshStatus() {{
    if (closed) return;
    fetch(base + "/status", {{ cache: "no-store" }})
      .then(function(r) {{
        if (r.status === 403 || r.status === 503) {{
          closed = true;
          setConn("bad", "Session ended");
          return null;
        }}
        return r.ok ? r.json() : null;
      }})
      .then(function(data) {{
        if (closed) return;
        if (!data) {{
          setConn("bad", "Reconnecting...");
          return schedulePoll(false);
        }}
        setConn("ok", "Connected");
        if (data.uploads_enabled === false && uploadCard) {{
          uploadCard.hidden = true;
          if (leadText) {{
            leadText.textContent = "Paste a link — it appears on your TV right away.";
          }}
        }}
        var busy = renderLinks(data.links || []);
        schedulePoll(busy);
      }})
      .catch(function() {{
        if (!closed) {{
          setConn("bad", "Reconnecting...");
          schedulePoll(false);
        }}
      }});
  }}

  function uploadFile(file) {{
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

    xhr.upload.onprogress = function(ev) {{
      if (ev.lengthComputable && ev.total > 0) {{
        var pct = Math.min(100, Math.round((ev.loaded / ev.total) * 100));
        fill.style.width = pct + "%";
        st.textContent = pct < 100
          ? (pct + "% · " + fmtBytes(ev.loaded) + " / " + fmtBytes(ev.total))
          : "Verifying...";
      }} else {{
        st.textContent = "Uploading " + fmtBytes(ev.loaded) + "...";
      }}
    }};

    xhr.onload = function() {{
      var res = null;
      try {{ res = JSON.parse(xhr.responseText); }} catch (e) {{}}
      if (xhr.status >= 200 && xhr.status < 300 && res && res.ok) {{
        fill.style.width = "100%";
        fill.className = "bar-fill ok";
        st.className = "up-state ok";
        st.textContent = res.status || "Installing...";
      }} else {{
        fill.style.width = "100%";
        fill.className = "bar-fill bad";
        st.className = "up-state bad";
        var errText = (res && (res.detail || res.error)) || ("Upload failed (" + xhr.status + ")");
        if (errText.length > 26) head.classList.add("wrap-err");
        st.textContent = errText;
      }}
      refreshStatus();
    }};

    xhr.onerror = function() {{
      fill.style.width = "100%";
      fill.className = "bar-fill bad";
      st.className = "up-state bad";
      head.classList.add("wrap-err");
      st.textContent = "Connection lost. Check Wi-Fi.";
      refreshStatus();
    }};

    xhr.send(file);
  }}

  function handleFiles(files) {{
    if (!files || !files.length) return;
    for (var i = 0; i < files.length; i++) {{
      uploadFile(files[i]);
    }}
  }}

  if (fileInput) {{
    fileInput.addEventListener("change", function() {{
      handleFiles(fileInput.files);
      fileInput.value = "";
    }});
  }}

  ["dragover", "drop"].forEach(function(evName) {{
    window.addEventListener(evName, function(ev) {{
      ev.preventDefault();
    }});
  }});

  if (dropzone) {{
    ["dragenter", "dragover"].forEach(function(evName) {{
      dropzone.addEventListener(evName, function(ev) {{
        ev.preventDefault();
        ev.stopPropagation();
        dropzone.classList.add("drag");
      }});
    }});
    ["dragleave", "drop"].forEach(function(evName) {{
      dropzone.addEventListener(evName, function(ev) {{
        ev.preventDefault();
        ev.stopPropagation();
        dropzone.classList.remove("drag");
      }});
    }});
    dropzone.addEventListener("drop", function(ev) {{
      if (ev.dataTransfer && ev.dataTransfer.files) {{
        handleFiles(ev.dataTransfer.files);
      }}
    }});
  }}

  form.addEventListener("submit", function(ev) {{
    ev.preventDefault();
    var val = (input.value || "").trim();
    if (!val) return;
    btn.disabled = true;
    setMsg("busy", "Sending to Couchmix...");
    fetch(base + "/submit", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ url: val }}),
      cache: "no-store"
    }})
      .then(function(r) {{ return r.json().catch(function() {{ return {{ ok: false, detail: "Unexpected response" }}; }}); }})
      .then(function(res) {{
        if (res.ok) {{
          setMsg("ok", res.catalog
            ? (res.duplicate ? "Already following this catalog." : "Catalog sent to Couchmix.")
            : (res.duplicate ? "Already in your library." : "Sent to Couchmix."));
          input.value = "";
        }} else {{
          setMsg("bad", res.detail || res.error || "Could not add that link.");
        }}
        refreshStatus();
      }})
      .catch(function() {{
        setMsg("bad", "Could not reach Couchmix. Check Wi-Fi.");
      }})
      .finally(function() {{
        btn.disabled = false;
      }});
  }});

  refreshStatus();
}})();
</script>
</body>
</html>
"""

_PAGE_HTML = render_page_html()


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
        scene=None,
        assets_dir=None,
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
        self.scene = normalize_scene(scene)
        self.assets_dir = _discover_launcher_assets_dir(assets_dir)
        self._asset_map = _build_asset_map(self.assets_dir, self.scene)
        self._asset_cache = {}
        self._page_bytes = b""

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

    def update_link_by_gid(self, gid, *, new_gid=None, title=None, status=None, tone=None, final=False, emit=True):
        """Update session entries matching a game/catalog id and optionally broadcast."""
        if not gid:
            return False
        changed = False
        with self._lock:
            for item in self._links:
                if item.get("id") != gid:
                    continue
                entry_id = item.get("entry_id")
                if not final and entry_id in self._final_entries:
                    continue
                if new_gid is not None and item.get("id") != new_gid:
                    item["id"] = new_gid
                    changed = True
                if title is not None and item.get("title") != title:
                    item["title"] = title
                    changed = True
                if status is not None and item.get("status") != status:
                    item["status"] = status
                    changed = True
                if tone is not None and item.get("tone") != tone:
                    item["tone"] = tone
                    changed = True
                if final and entry_id is not None:
                    self._final_entries.add(entry_id)
            if changed:
                self._last_activity = time.monotonic()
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

            def _send_bytes(self, status, content_type, body, cache_control="no-store"):
                self.close_connection = True
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", cache_control)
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
                    with owner._lock:
                        page = owner._page_bytes
                    self._send_bytes(200, "text/html; charset=utf-8", page)
                    return
                if sub.startswith("/assets/"):
                    asset_name = sub[len("/assets/"):]
                    asset = owner._read_asset(asset_name)
                    if asset is None:
                        self._send_json(404, {"ok": False, "error": "not_found", "detail": "Not found"})
                        return
                    content_type, data = asset
                    self._send_bytes(200, content_type, data, cache_control="private, max-age=300")
                    return
                if sub == "/status":
                    st = owner.status()
                    self._send_json(200, {
                        "ok": True,
                        "active": st["active"],
                        "links": st["links"],
                        "uploads_enabled": bool(owner.staging_dir),
                        "scene": owner.scene,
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

    def _read_asset(self, name):
        entry = self._asset_map.get(name)
        if entry is None:
            return None
        with self._lock:
            cached = self._asset_cache.get(name)
        if cached is not None:
            return cached
        path, content_type = entry
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            return None
        result = (content_type, data)
        with self._lock:
            self._asset_cache[name] = result
        return result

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
            self._page_bytes = render_page_html(
                scene=self.scene,
                asset_prefix=f"/{token}/assets",
                has_room_image="room-menu.jpg" in self._asset_map,
                has_fonts=any(name in self._asset_map for name, _, _ in _FONT_ASSETS),
                uploads_enabled=bool(self.staging_dir),
            ).encode("utf-8")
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
            self._page_bytes = b""
            self._stopping = False
        self._emit_change()
        return True
