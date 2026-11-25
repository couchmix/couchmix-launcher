"""itch.io OAuth 2.0, REST API client, upload classifier, and per-profile token store.

Implements Milestone 022 (docs/MILESTONE_022.md):
  - Pure Python standard library only (no butlerd, no scraping).
  - Supports OAuth 2.0 Device Authorization Grant (urn:itchio:poll for QR login),
    Authorization Code + PKCE loopback (http://127.0.0.1:8765/callback), and
    direct API key linking (developer/test mode).
  - Per-profile token storage at <accounts_root>/<profile_id>/itch.json with
    0600 permissions, strictly outside saves/ and never logged.
  - Strict ToS guardrails: own client_id, per-user tokens, API-only access,
    lazy upload inspection with TTL/ETag caching, paid/PWYW gating
    (min_price > 0 never bypassed), and secret/URL redaction.
"""

import base64
from collections import Counter
import hashlib
import http.client
import http.server
import io
import json
import os
import re
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from library import fetch as fetch_mod
from library import curation, itch_archive, urls, validate
from library.itch_archive import DIRECT_EXTENSIONS
from runner import manifest as mf

API_BASE_DEFAULT = "https://api.itch.io"
WEB_BASE_DEFAULT = "https://itch.io"
USER_AGENT = "Couchmix-console/0.4 (+itch)"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/callback"
DEVICE_REDIRECT_URI = "urn:itchio:poll"
DEFAULT_SCOPES = (
    "profile:me",
    "profile:owned",
    "profile:collections",
    "game:view:uploads",
)
DEFAULT_PICKS = (
    {"id": 8552871, "title": "Couchmix Picks", "slug": "couchmix-test-picks"},
)
# Metadata-only fallback for collection 8552871 when itch.io OAuth tokens lack
# collection:view (or when browsing unlinked). Zero download URLs or binaries —
# all uploads/downloads are fetched live per-user via GET /games/<id>/uploads.
COLLECTION_TTL_S = 15 * 60
UPLOADS_TTL_S = 5 * 60
OWNED_TTL_S = 2 * 60
COVER_MAX_BYTES = 8 * 1024 * 1024
_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")
COVER_FORMATS = {".png": (b"\x89PNG\r\n\x1a\n",), ".jpg": (b"\xff\xd8\xff",), ".gif": (b"GIF87a", b"GIF89a")}

# Extension -> (runtime, adapter, priority)
DIRECT_EXTENSIONS = {
    ".cmx": ("couchmix-1", "cmx", 100),
    ".gba": ("couchmix-libretro", "libretro-gba", 85),
    ".gbc": ("couchmix-libretro", "libretro-gbc", 84),
    ".gb": ("couchmix-libretro", "libretro-gb", 83),
    ".nes": ("couchmix-libretro", "libretro-nes", 82),
    ".sfc": ("couchmix-libretro", "libretro-snes", 81),
    ".smc": ("couchmix-libretro", "libretro-snes", 80),
    ".md": ("couchmix-libretro", "libretro-genesis", 79),
    ".gen": ("couchmix-libretro", "libretro-genesis", 79),
    ".smd": ("couchmix-libretro", "libretro-genesis", 79),
    ".fba": ("couchmix-libretro", "libretro-arcade", 78),
    ".tic": ("couchmix-tic80", "tic80", 75),
    ".love": ("couchmix-love", "love", 74),
    ".pck": ("couchmix-godot", "godot-4", 73),
    ".swf": ("couchmix-ruffle", "ruffle-swf", 72),
}

UNSUPPORTED_EXTENSIONS = (
    ".exe", ".msi", ".dmg", ".pkg", ".apk", ".ipa", ".deb", ".rpm",
    ".appimage", ".flatpak", ".snap", ".bat", ".cmd",
    ".pdf", ".epub", ".mp3", ".ogg", ".wav", ".flac", ".txt",
)
# Note: .md is Mega Drive ROM only when upload is not documentation and carries ROM signal.
_DESKTOP_ONLY_EXTS = (
    ".exe", ".msi", ".dmg", ".pkg", ".apk", ".ipa", ".deb", ".rpm",
    ".appimage", ".flatpak", ".snap", ".bat", ".cmd", ".pdf", ".epub",
    ".mp3", ".ogg", ".wav", ".flac", ".txt",
)

_SENSITIVE_KEYS = frozenset((
    "access_token", "token", "api_key", "authorization", "download_key",
    "download_key_id", "device_code", "code_verifier", "client_secret", "secret",
))

_GAMEPAD_TAG_RE = re.compile(r"\b(gamepad|controller|joystick|xbox|playstation|switch|d-pad)\b", re.I)
_MD_DOC_NAME_RE = re.compile(
    r"(^|[^a-z0-9])(readme|changelog|changes|license|licence|manual|credits|notes|guide|faq|todo|contributing|history|notice)([^a-z0-9]|$)",
    re.I,
)
_GENESIS_GAME_HINT_RE = re.compile(r"(^|[^a-z0-9])(mega[\s_-]?drive|megadrive|sega[\s_-]?genesis|genesis)([^a-z0-9]|$)", re.I)
_GODOT_HINT_RE = re.compile(r"(^|[^a-z0-9])godot([\s._-]?([34]))?([^a-z0-9]|$)", re.I)
_MD_ROM_MIN_BYTES = 64 * 1024

_ADAPTER_LABEL_FALLBACKS = {
    "libretro-genesis": "Genesis",
    "libretro-arcade": "Arcade",
    "godot-3": "Godot 3",
    "godot-4": "Godot 4",
    "ruffle-swf": "Flash",
    "portmaster": "PortMaster",
}


class ItchError(Exception):
    def __init__(self, code, detail, status=None, retry_after=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status
        self.retry_after = retry_after


# ─── redaction ────────────────────────────────────────────────────────────

def redact(value):
    """Return a deep copy of value with all tokens, keys, and signed URLs scrubbed."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_KEYS or any(s in kl for s in ("token", "secret", "authorization", "api_key")):
                out[k] = "[REDACTED]"
            elif kl in ("download_url", "signed_url", "final_url") and isinstance(v, str):
                out[k] = urls.redact_url(v)
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(x) for x in value]
    if isinstance(value, tuple):
        return tuple(redact(x) for x in value)
    if isinstance(value, str):
        if "Bearer " in value:
            return re.sub(r"Bearer\s+\S+", "Bearer [REDACTED]", value)
        if ("X-Amz-Signature=" in value or "download_key_id=" in value or "api_key=" in value):
            return urls.redact_url(value)
    return value


def _as_list(val):
    """Normalize itch.io Lua/cjson arrays where empty tables serialize as {}."""
    if isinstance(val, list):
        return val
    if val == {}:
        return []
    return []


def make_pkce():
    """Return (code_verifier, code_challenge) for RFC 7636 S256 PKCE."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def default_accounts_dir():
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg, "couchmix", "accounts")


def configured_picks():
    """Return the configured curated itch.io collections."""
    raw = os.environ.get("COUCHMIX_ITCH_PICKS")
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and parsed:
                out = []
                for item in parsed:
                    if isinstance(item, dict) and item.get("id"):
                        out.append({
                            "id": int(item["id"]),
                            "title": str(item.get("title") or f"Collection {item['id']}"),
                            "slug": str(item.get("slug") or ""),
                        })
                if out:
                    return out
        except (ValueError, TypeError):
            pass
    return [dict(p) for p in DEFAULT_PICKS]


def seed_games_for_collection(collection_id):
    """Return metadata-only seed game dicts for a curated collection, if known."""
    if int(collection_id) != 8552871:
        return []
    with open(os.path.join(os.path.dirname(__file__), "itch-picks.json"), encoding="utf-8") as src:
        return json.load(src)


# ─── per-profile token store ──────────────────────────────────────────────

class AccountStore:
    """Stores per-profile itch.io OAuth tokens at <root>/<profile_id>/itch.json (0600)."""

    def __init__(self, root=None):
        self.root = os.path.abspath(root or default_accounts_dir())
        self._lock = threading.Lock()

    def _path(self, profile_id):
        if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", profile_id):
            raise ValueError(f"invalid profile id: {profile_id!r}")
        return os.path.join(self.root, profile_id, "itch.json")

    def load(self, profile_id):
        with self._lock:
            path = self._path(profile_id)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return None
            if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not data["access_token"]:
                return None
            return data

    def save(self, profile_id, data):
        with self._lock:
            path = self._path(profile_id)
            parent = os.path.dirname(path)
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            os.makedirs(parent, mode=0o700, exist_ok=True)
            os.chmod(parent, 0o700)
            tmp = f"{path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=1, sort_keys=True)
                    f.write("\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
                os.chmod(path, 0o600)
                dfd = os.open(parent, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    def delete(self, profile_id):
        with self._lock:
            path = self._path(profile_id)
            removed = False
            try:
                os.unlink(path)
                removed = True
            except FileNotFoundError:
                pass
            parent = os.path.dirname(path)
            try:
                if os.path.isdir(parent) and not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass
            return removed

    def token(self, profile_id):
        rec = self.load(profile_id)
        return rec["access_token"] if rec else None

    def public_status(self, profile_id):
        """Return safe status metadata for UI/IPC (never includes tokens)."""
        rec = self.load(profile_id)
        if not rec:
            return {"linked": False, "profile": profile_id, "user": None}
        u = rec.get("user") if isinstance(rec.get("user"), dict) else {}
        return {
            "linked": True,
            "profile": profile_id,
            "user": {
                "id": u.get("id"),
                "username": u.get("username") or "",
                "display_name": u.get("display_name") or u.get("username") or "",
                "url": u.get("url") or "",
            },
            "linked_at": rec.get("linked_at"),
            "auth_method": rec.get("auth_method"),
            "scopes": list(rec.get("scopes") or ()),
        }


# ─── upload classifier ────────────────────────────────────────────────────

def _adapter_label(runtime, adapter):
    _, ad = mf.adapter_spec(runtime, adapter)
    if ad and ad.get("label"):
        return ad["label"]
    if adapter in _ADAPTER_LABEL_FALLBACKS:
        return _ADAPTER_LABEL_FALLBACKS[adapter]
    return mf.adapter_label(runtime, adapter)


def _game_hint_strings(game):
    if not isinstance(game, dict):
        return []
    out = []
    tags = game.get("tags") or []
    if isinstance(tags, list):
        for t in tags:
            name = t.get("name") if isinstance(t, dict) else str(t)
            if name:
                out.append(str(name))
    traits = game.get("traits") or []
    if isinstance(traits, list):
        for t in traits:
            if t:
                out.append(str(t))
    for k in ("short_text", "title"):
        v = game.get(k)
        if v:
            out.append(str(v))
    return out


def _has_gamepad_hint(game):
    return any(_GAMEPAD_TAG_RE.search(s) for s in _game_hint_strings(game))


def _has_genesis_hint(game):
    return any(_GENESIS_GAME_HINT_RE.search(s) for s in _game_hint_strings(game))


def _godot_hint_adapter(upload, game):
    """Return 'godot-4' or 'godot-3' if upload/game indicates a Godot build, else None."""
    parts = [
        str(upload.get("filename") or ""),
        str(upload.get("display_name") or ""),
        *(str(t) for t in (upload.get("traits") or [])),
        *_game_hint_strings(game),
    ]
    found_any = False
    found_v3 = False
    found_v4 = False
    for text in parts:
        for m in _GODOT_HINT_RE.finditer(text):
            found_any = True
            ver = m.group(3)
            if ver == "3":
                found_v3 = True
            elif ver == "4":
                found_v4 = True
    if not found_any:
        return None
    if found_v3 and not found_v4:
        return "godot-3"
    return "godot-4"


def _is_md_genesis_rom(low, utype, size, game):
    if _MD_DOC_NAME_RE.search(low) or utype in ("book", "other", "documentation"):
        return False, "Documentation file, not a playable game."
    if isinstance(size, (int, float)) and not isinstance(size, bool) and size >= _MD_ROM_MIN_BYTES:
        return True, None
    if _has_genesis_hint(game):
        return True, None
    return False, "Markdown documentation or ambiguous .md file (use .gen/.smd or provide ROM metadata)."


def classify_upload(upload, game=None, *, allow_web=False):
    """Classify one itch.io upload object for Couchmix compatibility.

    Returns a dict:
      upload_id, filename, display_name, size, updated_at, build_id,
      playable (bool), runtime, adapter, label, wrapped_zip (bool),
      godot_extract (bool), needs_gamepad_warning (bool), priority (int),
      reason (str|None)
    """
    uid = upload.get("id")
    filename = str(upload.get("filename") or "")
    display = str(upload.get("display_name") or filename or f"upload-{uid}")
    low = filename.lower()
    utype = str(upload.get("type") or "default").lower()
    size = upload.get("size")
    build = upload.get("build") if isinstance(upload.get("build"), dict) else {}
    build_id = build.get("id") or upload.get("build_id")
    updated_at = upload.get("updated_at") or build.get("updated_at") or upload.get("created_at")
    traits = set(str(t).lower() for t in (upload.get("traits") or []))

    base = {
        "upload_id": uid,
        "filename": filename,
        "display_name": display,
        "size": int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else None,
        "updated_at": updated_at,
        "build_id": build_id,
        "md5_hash": upload.get("md5_hash"),
        "storage": upload.get("storage") or "hosted",
        "playable": False,
        "runtime": None,
        "adapter": None,
        "label": None,
        "wrapped_zip": False,
        "godot_extract": False,
        "needs_gamepad_warning": False,
        "priority": 0,
        "reason": None,
    }

    if upload.get("storage") == "external":
        base["reason"] = "Hosted on an external site, not directly on itch.io."
        return base

    # 0. Raw PICO-8 cartridges require an HTML5 export on Couchmix
    if low.endswith(".p8") or low.endswith(".p8.png"):
        base["reason"] = "Raw PICO-8 cartridge (requires an HTML5 export on Couchmix)."
        return base

    # 1. Direct native .cmx or single-file built-in runtime formats
    for ext, (rt, ad, prio) in DIRECT_EXTENSIONS.items():
        if low.endswith(ext):
            # Guard against README.md / Markdown docs being mistaken for a Sega Genesis ROM
            if ext == ".md":
                ok_md, md_reason = _is_md_genesis_rom(low, utype, size, game)
                if not ok_md:
                    base["reason"] = md_reason
                    return base
            if rt == "couchmix-godot":
                ad = _godot_hint_adapter(upload, game) or ad
            base.update(
                playable=True,
                runtime=rt,
                adapter=ad,
                label=_adapter_label(rt, ad),
                needs_gamepad_warning=(not _has_gamepad_hint(game)) if rt == "couchmix-ruffle" else False,
                priority=prio,
            )
            return base

    # 2. Explicitly desktop/mobile/non-game extensions
    if any(low.endswith(ext) for ext in _DESKTOP_ONLY_EXTS):
        base["reason"] = "Built for another platform, not Couchmix."
        return base

    # 3. Zip archives: check compound extensions first (foo.gba.zip, foo.swf.zip, foo.pck.zip, etc.)
    if low.endswith(".zip"):
        stem = low[:-4]
        if stem.endswith(".p8") or stem.endswith(".p8.png"):
            base["reason"] = "Raw PICO-8 cartridge (requires an HTML5 export on Couchmix)."
            return base
        for ext, (rt, ad, prio) in DIRECT_EXTENSIONS.items():
            if stem.endswith(ext):
                if ext == ".md" and (_MD_DOC_NAME_RE.search(stem) or utype in ("book", "other", "documentation")):
                    base["reason"] = "Documentation file, not a playable game."
                    return base
                if rt == "couchmix-godot":
                    ad = _godot_hint_adapter(upload, game) or ad
                base.update(
                    playable=True,
                    runtime=rt,
                    adapter=ad,
                    label=_adapter_label(rt, ad),
                    wrapped_zip=True,
                    godot_extract=(rt == "couchmix-godot"),
                    needs_gamepad_warning=(not _has_gamepad_hint(game)) if rt == "couchmix-ruffle" else False,
                    priority=prio - 2,
                )
                return base

        # Explicitly HTML5-typed uploads (type == "html" or p_web trait) take precedence.
        explicit_html = utype == "html" or "p_web" in traits
        if explicit_html:
            if allow_web:
                has_pad = _has_gamepad_hint(game)
                base.update(
                    playable=True,
                    runtime="couchmix-web",
                    adapter="web-html5",
                    label=_adapter_label("couchmix-web", "web-html5"),
                    wrapped_zip=True,
                    needs_gamepad_warning=not has_pad,
                    priority=50 if has_pad else 40,
                )
                return base
            base["reason"] = "HTML5 web game (requires Phase 2 web runtime)."
            return base

        # Check Windows / macOS / Linux / Android desktop platform flags BEFORE filename hints
        # so desktop archives like Spiderweb_win64.zip or I-Love-You-linux.zip aren't misclassified.
        is_android = bool(upload.get("p_android") or ("p_android" in traits))
        desktop_tagged = bool(
            upload.get("p_windows") or upload.get("p_osx") or upload.get("p_linux") or is_android
            or ("p_windows" in traits) or ("p_osx" in traits) or ("p_linux" in traits)
            or re.search(r"(^|[^a-z0-9])(win32|win64|windows|macos|osx|darwin|linux|x86_64|amd64|i386|x64)([^a-z0-9]|$)", low)
        )
        godot_ad = _godot_hint_adapter(upload, game)
        if desktop_tagged:
            if godot_ad and not is_android:
                base.update(
                    playable=True,
                    runtime="couchmix-godot",
                    adapter=godot_ad,
                    label=_adapter_label("couchmix-godot", godot_ad),
                    wrapped_zip=True,
                    godot_extract=True,
                    priority=55,
                )
                return base
            base["reason"] = "Built for Windows, macOS, Linux desktop, or Android, not Couchmix."
            return base

        # Filename hints for untagged HTML5 zips
        if re.search(r"(^|[^a-z0-9])(html5|html|web)([^a-z0-9]|$)", low):
            if allow_web:
                has_pad = _has_gamepad_hint(game)
                base.update(
                    playable=True,
                    runtime="couchmix-web",
                    adapter="web-html5",
                    label=_adapter_label("couchmix-web", "web-html5"),
                    wrapped_zip=True,
                    needs_gamepad_warning=not has_pad,
                    priority=48 if has_pad else 38,
                )
                return base
            base["reason"] = "HTML5 web game (requires Phase 2 web runtime)."
            return base

        # Untagged Godot zip (extracts embedded .pck at install time)
        if godot_ad:
            base.update(
                playable=True,
                runtime="couchmix-godot",
                adapter=godot_ad,
                label=_adapter_label("couchmix-godot", godot_ad),
                wrapped_zip=True,
                godot_extract=True,
                priority=63,
            )
            return base

        # Hints for untagged zipped homebrew ROMs or TIC-80/LÖVE/Flash builds (common on itch.io!)
        rom_hints = (
            (r"\b(gba|game\s*boy\s*advance)\b", "couchmix-libretro", "libretro-gba", 68),
            (r"\b(gbc|game\s*boy\s*color)\b", "couchmix-libretro", "libretro-gbc", 67),
            (r"\b(gb|game\s*boy|rom)\b", "couchmix-libretro", "libretro-gb", 66),
            (r"\b(nes|famicom)\b", "couchmix-libretro", "libretro-nes", 65),
            (r"\b(snes|sfc|super\s*famicom)\b", "couchmix-libretro", "libretro-snes", 64),
            (r"\b(genesis|mega\s*drive|megadrive)\b", "couchmix-libretro", "libretro-genesis", 63),
            (r"\b(tic-?80)\b", "couchmix-tic80", "tic80", 62),
            (r"\b(love2d|l[oö]ve)\b", "couchmix-love", "love", 61),
            (r"\b(fbneo|arcade|neogeo|neo\s*geo|cps[123]?)\b", "couchmix-libretro", "libretro-arcade", 60),
            (r"\b(flash|swf)\b", "couchmix-ruffle", "ruffle-swf", 58),
        )
        haystack = f"{filename} {display}".lower()
        for pat, rt, ad, prio in rom_hints:
            if re.search(pat, haystack):
                base.update(
                    playable=True,
                    runtime=rt,
                    adapter=ad,
                    label=_adapter_label(rt, ad),
                    wrapped_zip=True,
                    needs_gamepad_warning=(not _has_gamepad_hint(game)) if rt == "couchmix-ruffle" else False,
                    priority=prio,
                )
                return base

        # Untagged zip (common for homebrew ROM zips whose filename is just game.zip)
        base.update(
            playable=True,
            runtime="couchmix-auto",
            adapter="zip-inspect",
            label="Archive",
            wrapped_zip=True,
            priority=30,
        )
        return base

    base["reason"] = "Unsupported file format on Couchmix."
    return base


def select_best_upload(uploads, game=None, *, allow_web=False, curated=None, inspect_archive=None):
    """Classify all uploads and return (best_playable_or_None, all_classified)."""
    classified = [classify_upload(u, game=game, allow_web=allow_web) for u in (uploads or [])]
    if inspect_archive:
        for item in classified:
            if not item["playable"] or not item["wrapped_zip"] or item["adapter"] == "web-html5":
                continue
            archive = inspect_archive(item)
            if archive is None:
                item["inspection_pending"] = True
                continue
            fmt = archive["format"]
            item["members"] = archive["members"]
            item["has_browser"] = allow_web and archive["web"]
            item["browser_warning"] = item["has_browser"] and not _has_gamepad_hint(game)
            if fmt in DIRECT_EXTENSIONS:
                runtime, adapter, priority = DIRECT_EXTENSIONS[fmt]
                item.update(runtime=runtime, adapter=adapter, label=mf.adapter_label(runtime, adapter),
                            priority=priority - 2)
            elif fmt == "multiple":
                item.update(adapter="zip-inspect", runtime="couchmix-auto", label="Multiple versions",
                            requires_choice=True, priority=55)
            elif fmt == "html" and allow_web:
                pad = _has_gamepad_hint(game)
                item.update(runtime="couchmix-web", adapter="web-html5", label=mf.adapter_label("couchmix-web", "web-html5"),
                            needs_gamepad_warning=not pad, priority=48 if pad else 38)
            elif fmt is not None:
                item.update(playable=False, priority=0, reason="No supported game could be selected from this archive.")
    playable = [c for c in classified if c["playable"]]
    playable.sort(key=lambda c: (-c["priority"], -(c.get("upload_id") or 0)))
    if curated:
        for upload in playable:
            if curation.entry_matches_upload(curated, adapter=upload["adapter"], filename=upload["filename"]):
                return upload, classified
    return (playable[0] if playable else None), classified


def version_options(uploads, *, curated=None):
    """Choices for a picker, with the same stable identity used by the installer."""
    native, browser = [], []
    for upload in uploads:
        if not upload["playable"]:
            continue
        uid = upload["upload_id"]
        for path in upload.get("members", []):
            rt, ad, _ = DIRECT_EXTENSIONS[os.path.splitext(path.lower())[1]]
            native.append({"upload_id": uid, "member": path, "adapter": ad, "label": mf.adapter_label(rt, ad),
                           "filename": path})
        if upload["adapter"] == "web-html5" or upload.get("has_browser"):
            warn = upload["needs_gamepad_warning"] or upload.get("browser_warning", False)
            if (isinstance(curated, dict) and curated.get("verified")
                    and curation.entry_matches_upload(curated, adapter="web-html5", filename=upload["filename"])):
                warn = False
            browser.append({"upload_id": uid, "adapter": "web-html5", "label": "Browser",
                            "filename": upload["filename"], "needs_gamepad_warning": warn})
        if not upload.get("members") and upload["adapter"] not in ("web-html5", "zip-inspect"):
            native.append({"upload_id": uid, "adapter": upload["adapter"], "label": upload["label"],
                           "filename": upload["filename"]})
    # Identically named members in different uploads need their archive names on screen.
    counts = Counter(option["filename"] for option in native)
    names = {u["upload_id"]: u["filename"] for u in uploads}
    system_names = {"libretro-gb": "Game Boy", "libretro-gbc": "Game Boy Color", "libretro-gba": "Game Boy Advance"}
    for option in native:
        option["label"] = system_names.get(option["adapter"], option["label"])
        if counts[option["filename"]] > 1:
            option["archive"] = names[option["upload_id"]]
    return native + browser


def resolve_version(game, uploads, version, *, update, curated=None):
    options = version_options(uploads, curated=curated)
    if isinstance(version, dict):
        same_file = [o for o in options if o["adapter"] == version.get("adapter")
                     and o.get("member") == version.get("member")]
        for option in same_file:
            if option["upload_id"] == version.get("upload_id"):
                return option
        previous = next((u for u in uploads if u["upload_id"] == version.get("upload_id")), None)
        if previous and previous.get("inspection_pending"):
            raise ItchError("network_error", "Couldn't check the selected file in this archive. Try again.")
        if update and previous is None and version.get("member") and len(same_file) == 1:
            return same_file[0]
    if options:
        raise VersionChoiceRequired(game, options)
    raise ItchError("unsupported_upload", "Couldn't find a playable version in the available uploads.")


class VersionChoiceRequired(ItchError):
    def __init__(self, game, options):
        super().__init__("choose_version", "Choose a version to download.")
        self.game_id = game["id"]
        self.title = game.get("title")
        self.options = options


def game_purchase_info(game, download_key_id=None):
    """Evaluate itch.io monetization state without ever bypassing min_price > 0."""
    min_price = 0
    if isinstance(game, dict):
        raw = game.get("min_price")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            min_price = max(0, int(raw))
    owned = download_key_id is not None
    purchase_required = min_price > 0 and not owned
    if min_price > 0:
        dollars = min_price / 100.0
        price_text = f"${dollars:.2f}"
    else:
        price_text = "Free"
    return {
        "min_price": min_price,
        "price_text": price_text,
        "owned": owned,
        "purchase_required": purchase_required,
        "can_download": not purchase_required,
    }


# ─── TTL / ETag metadata cache ────────────────────────────────────────────

class MetadataCache:
    """Bounded, schema-versioned 0600 JSON cache with TTL and ETag tracking."""

    SCHEMA_VERSION = 2
    MAX_ENTRIES = 256

    def __init__(self, path=None):
        self.path = path
        self._lock = threading.Lock()
        self._entries = {}
        if path:
            self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and raw.get("version") == self.SCHEMA_VERSION and isinstance(raw.get("entries"), dict):
                self._entries = raw["entries"]
                try:
                    if (os.stat(self.path).st_mode & 0o777) != 0o600:
                        os.chmod(self.path, 0o600)
                except OSError:
                    pass
                return
            # Legacy unversioned v1 cache (may contain old owned: or raw download_key_id keys):
            # discard and recreate with 0600 permissions.
            self._entries = {}
            self._save()
        except FileNotFoundError:
            self._entries = {}
        except (OSError, ValueError):
            self._entries = {}
            self._save()

    def _save(self):
        if not self.path:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            if len(self._entries) > self.MAX_ENTRIES:
                oldest = sorted(self._entries.items(), key=lambda kv: (kv[1].get("at") or 0))
                for k, _ in oldest[:len(self._entries) - self.MAX_ENTRIES]:
                    self._entries.pop(k, None)
            tmp = f"{self.path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": self.SCHEMA_VERSION, "entries": self._entries}, f)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def get(self, key, ttl_s):
        with self._lock:
            e = self._entries.get(key)
            if not isinstance(e, dict):
                return None, None
            etag = e.get("etag")
            if time.time() - (e.get("at") or 0) <= ttl_s:
                return e.get("value"), etag
            return None, etag

    def stale_value(self, key):
        with self._lock:
            e = self._entries.get(key)
            return e.get("value") if isinstance(e, dict) else None

    def put(self, key, value, etag=None):
        with self._lock:
            self._entries[key] = {"at": time.time(), "etag": etag, "value": value}
            self._save()

    def touch(self, key):
        with self._lock:
            e = self._entries.get(key)
            if isinstance(e, dict):
                e["at"] = time.time()
                self._save()

    def invalidate_prefix(self, prefix):
        with self._lock:
            gone = [k for k in self._entries if k.startswith(prefix)]
            for k in gone:
                del self._entries[k]
            if gone:
                self._save()


# ─── HTTP / REST client ───────────────────────────────────────────────────

class ItchClient:
    """Standard-library itch.io API + OAuth client."""

    def __init__(self, *, api_base=None, web_base=None, client_id=None, redirect_uri=None,
                 allow_private=False, cache_path=None, timeout=15.0):
        self.api_base = (api_base or os.environ.get("COUCHMIX_ITCH_API_BASE") or API_BASE_DEFAULT).rstrip("/")
        self.web_base = (web_base or os.environ.get("COUCHMIX_ITCH_WEB_BASE") or WEB_BASE_DEFAULT).rstrip("/")
        self.client_id = client_id or os.environ.get("COUCHMIX_ITCH_CLIENT_ID") or os.environ.get("ITCH_CLIENT_ID") or ""
        self.redirect_uri = redirect_uri or os.environ.get("COUCHMIX_ITCH_REDIRECT_URI") or DEFAULT_REDIRECT_URI
        self.allow_private = bool(allow_private)
        self.timeout = float(timeout)
        self.cache = MetadataCache(cache_path)
        self._rate_until = 0.0
        self._owned_lock = threading.Lock()
        self._owned_mem = {}  # in-memory only; never persist download_key_id to caches/itch-meta.json

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _request_json(self, method, path, *, token=None, form=None, params=None, etag=None):
        now = time.monotonic()
        if now < self._rate_until:
            wait = round(self._rate_until - now, 1)
            raise ItchError("rate_limited", f"itch.io asked us to slow down; retry in {wait}s",
                            status=429, retry_after=wait)
        url = path if path.startswith(("http://", "https://")) else f"{self.api_base}{path}"
        if params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if etag:
            headers["If-None-Match"] = etag
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener().open(req, timeout=self.timeout) as resp:
                raw = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
                body = json.loads(raw) if raw.strip() else {}
                return resp.status, body, resp.headers.get("ETag")
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return 304, None, etag
            if e.code == 429:
                ra = e.headers.get("Retry-After") if e.headers else None
                delay = int(ra) if ra and ra.strip().isdigit() else 10
                self._rate_until = time.monotonic() + min(delay, 60)
                raise ItchError("rate_limited", "itch.io rate limit reached; try again shortly",
                                status=429, retry_after=delay) from None
            raw = e.read(4096).decode("utf-8", "replace")
            try:
                err_body = json.loads(raw)
            except ValueError:
                err_body = {}
            errs = err_body.get("errors") if isinstance(err_body, dict) else None
            msg = "; ".join(str(x) for x in errs) if isinstance(errs, list) and errs else f"HTTP {e.code}"
            if e.code in (401, 403):
                code = "auth_revoked" if e.code == 401 else "access_denied"
                raise ItchError(code, msg, status=e.code) from None
            if e.code in (404, 410):
                raise ItchError("not_found", msg, status=e.code) from None
            raise ItchError("api_error", msg, status=e.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            raise ItchError("network_error", f"couldn't reach itch.io ({e})") from None

    # ── OAuth endpoints ──
    def start_device_auth(self, *, client_id=None, scopes=DEFAULT_SCOPES):
        cid = client_id or self.client_id
        if not cid:
            raise ItchError("missing_client_id", "no itch.io OAuth client_id is configured")
        verifier, challenge = make_pkce()
        _, body, _ = self._request_json(
            "POST",
            "/oauth/device",
            form={
                "client_id": cid,
                "scope": " ".join(scopes),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        if not isinstance(body, dict) or not body.get("device_code"):
            raise ItchError("oauth_error", "itch.io didn't return a device code")
        now = time.time()
        expires_in = int(body.get("expires_in") or 600)
        interval = max(2, int(body.get("interval") or 5))
        return {
            "client_id": cid,
            "device_code": body["device_code"],
            "code_verifier": verifier,
            "user_code": str(body.get("user_code") or ""),
            "verification_uri": str(body.get("verification_uri") or f"{self.web_base}/user/oauth/device"),
            "verification_uri_complete": str(body.get("verification_uri_complete") or body.get("verification_uri") or ""),
            "interval": interval,
            "expires_at": now + expires_in,
            "scopes": list(scopes),
        }

    def poll_device_auth(self, session):
        """Poll /oauth/device/poll once. Returns dict with status:
        pending | slow_down | approved (with code) | denied | expired."""
        try:
            _, body, _ = self._request_json(
                "POST",
                "/oauth/device/poll",
                form={
                    "client_id": session["client_id"],
                    "device_code": session["device_code"],
                },
            )
        except ItchError as e:
            if e.code == "rate_limited":
                return {"status": "slow_down", "retry_after": e.retry_after}
            raise
        if not isinstance(body, dict):
            return {"status": "pending"}
        status = str(body.get("status") or "pending").lower()
        if status == "approved":
            return {"status": "approved", "code": body.get("code")}
        if status in ("denied", "expired", "pending", "slow_down"):
            return {"status": status}
        return {"status": "error", "detail": str(body.get("error") or status)}

    def exchange_code(self, *, client_id, code, redirect_uri, code_verifier):
        _, body, _ = self._request_json(
            "POST",
            "/oauth/token",
            form={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            },
        )
        if not isinstance(body, dict) or not body.get("access_token"):
            raise ItchError("oauth_error", "itch.io didn't return an access token")
        return body

    def pkce_authorize_url(self, *, client_id=None, redirect_uri=None, scopes=DEFAULT_SCOPES):
        cid = client_id or self.client_id
        ruri = redirect_uri or self.redirect_uri
        if not cid:
            raise ItchError("missing_client_id", "no itch.io OAuth client_id is configured")
        verifier, challenge = make_pkce()
        state = secrets.token_urlsafe(16)
        qs = urllib.parse.urlencode({
            "client_id": cid,
            "scope": " ".join(scopes),
            "response_type": "code",
            "redirect_uri": ruri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
        })
        return {
            "client_id": cid,
            "redirect_uri": ruri,
            "code_verifier": verifier,
            "state": state,
            "auth_url": f"{self.web_base}/user/oauth?{qs}",
            "scopes": list(scopes),
        }

    # ── Profile, collections, owned keys, uploads ──
    def get_profile(self, token):
        _, body, _ = self._request_json("GET", "/profile", token=token)
        user = body.get("user") if isinstance(body, dict) else None
        if not isinstance(user, dict):
            raise ItchError("api_error", "missing user profile from itch.io")
        return user

    def _owned_mem_get(self, key, ttl):
        with self._owned_lock:
            entry = self._owned_mem.get(key)
            if not entry:
                return None, None
            ts, val, etag = entry
            if time.time() - ts < ttl:
                return val, etag
            return None, etag

    def _owned_mem_put(self, key, val, etag=None):
        with self._owned_lock:
            if key in self._owned_mem:
                del self._owned_mem[key]
            self._owned_mem[key] = (time.time(), val, etag)
            while len(self._owned_mem) > 64:
                self._owned_mem.pop(next(iter(self._owned_mem)))

    def _owned_mem_stale(self, key):
        with self._owned_lock:
            entry = self._owned_mem.get(key)
            return entry[1] if entry else None

    def list_owned_keys(self, token, *, game_ids=None, page=1, per_page=100, force=False):
        params = {"page": int(page), "per_page": int(per_page)}
        if game_ids:
            params["game_ids"] = ",".join(str(int(g)) for g in game_ids[:50])
        ckey = f"owned:{hashlib.sha256(token.encode()).hexdigest()[:12]}:{json.dumps(params, sort_keys=True)}"
        if not force:
            cached, etag = self._owned_mem_get(ckey, OWNED_TTL_S)
            if cached is not None:
                return cached
        else:
            etag = None
        st, body, new_etag = self._request_json("GET", "/profile/owned-keys", token=token, params=params, etag=etag)
        if st == 304:
            stale = self._owned_mem_stale(ckey) or []
            self._owned_mem_put(ckey, stale, etag)
            return stale
        keys = _as_list(body.get("owned_keys")) if isinstance(body, dict) else []
        self._owned_mem_put(ckey, keys, new_etag)
        return keys

    def list_all_owned_keys(self, token, *, force=False, per_page=100, max_pages=50):
        """Fetch all pages of /profile/owned-keys (cached in memory only)."""
        ckey = f"owned_all:{hashlib.sha256(token.encode()).hexdigest()[:12]}"
        if not force:
            cached, _ = self._owned_mem_get(ckey, OWNED_TTL_S)
            if cached is not None:
                return cached
        all_keys = []
        seen_ids = set()
        for page in range(1, max_pages + 1):
            page_keys = self.list_owned_keys(token, page=page, per_page=per_page, force=True)
            if not page_keys:
                break
            added = 0
            for k in page_keys:
                if not isinstance(k, dict):
                    continue
                kid = k.get("id")
                if kid is not None:
                    if kid in seen_ids:
                        continue
                    seen_ids.add(kid)
                all_keys.append(k)
                added += 1
            # itch.io documents that a short non-empty page may precede further pages,
            # so stop only on an empty page or a repeated page (added == 0).
            if added == 0:
                break
        self._owned_mem_put(ckey, all_keys)
        return all_keys

    def find_download_key(self, token, game_id):
        """Return download_key_id for game_id if the user owns it, else None.
        Tries filtered lookup first, then falls back to full pagination if the
        server ignored game_ids= or returned an unfiltered page."""
        if not token:
            return None
        target = int(game_id)
        keys = self.list_owned_keys(token, game_ids=[target], force=True)
        for k in keys:
            if isinstance(k, dict) and int(k.get("game_id") or 0) == target:
                return k.get("id")
        if keys:
            for k in self.list_all_owned_keys(token, force=True):
                if isinstance(k, dict) and int(k.get("game_id") or 0) == target:
                    return k.get("id")
        return None

    def list_collections(self, token, *, force=False):
        ckey = f"colls:{hashlib.sha256(token.encode()).hexdigest()[:12]}"
        if not force:
            cached, etag = self.cache.get(ckey, COLLECTION_TTL_S)
            if cached is not None:
                return cached
        else:
            etag = None
        st, body, new_etag = self._request_json("GET", "/profile/collections", token=token, etag=etag)
        if st == 304:
            self.cache.touch(ckey)
            return self.cache.stale_value(ckey) or []
        colls = _as_list(body.get("collections")) if isinstance(body, dict) else []
        self.cache.put(ckey, colls, new_etag)
        return colls

    @staticmethod
    def _tok_tag(token):
        return hashlib.sha256(token.encode()).hexdigest()[:12] if token else "anon"

    def list_collection_games(self, collection_id, *, token=None, page=1, per_page=100, force=False):
        ckey = f"coll_games:{int(collection_id)}:{int(page)}:{int(per_page)}:{self._tok_tag(token)}"
        if not force:
            cached, etag = self.cache.get(ckey, COLLECTION_TTL_S)
            if cached is not None:
                return cached
        else:
            etag = None
        st, body, new_etag = self._request_json(
            "GET",
            f"/collections/{int(collection_id)}/collection-games",
            token=token,
            params={"page": int(page), "per_page": int(per_page)},
            etag=etag,
        )
        if st == 304:
            self.cache.touch(ckey)
            return self.cache.stale_value(ckey) or []
        entries = _as_list(body.get("collection_games")) if isinstance(body, dict) else []
        games = []
        for entry in entries:
            g = entry.get("game") if isinstance(entry, dict) else None
            if isinstance(g, dict) and g.get("id"):
                games.append(g)
        self.cache.put(ckey, games, new_etag)
        return games

    def list_game_uploads(self, game_id, *, token=None, download_key_id=None, force=False):
        params = {}
        if download_key_id is not None:
            params["download_key_id"] = str(download_key_id)
        dkey_tag = hashlib.sha256(str(download_key_id).encode()).hexdigest()[:12] if download_key_id is not None else "none"
        ckey = f"uploads:{int(game_id)}:{self._tok_tag(token)}:{dkey_tag}"
        if not force:
            cached, etag = self.cache.get(ckey, UPLOADS_TTL_S)
            if cached is not None:
                return cached
        else:
            etag = None
        st, body, new_etag = self._request_json(
            "GET",
            f"/games/{int(game_id)}/uploads",
            token=token,
            params=params or None,
            etag=etag,
        )
        if st == 304:
            self.cache.touch(ckey)
            return self.cache.stale_value(ckey) or []
        uploads = _as_list(body.get("uploads")) if isinstance(body, dict) else []
        self.cache.put(ckey, uploads, new_etag)
        return uploads

    def get_game(self, game_id, *, token=None):
        _, body, _ = self._request_json("GET", f"/games/{int(game_id)}", token=token)
        g = body.get("game") if isinstance(body, dict) else None
        if not isinstance(g, dict):
            raise ItchError("not_found", f"itch.io game {game_id} not found")
        return g

    def resolve_page_url(self, page_url):
        """Resolve https://<creator>.itch.io/<slug> via its public /data.json."""
        parsed = urls.parse_itch_page_url(page_url)
        if parsed is None:
            raise ItchError("bad_url", "not an itch.io game page address")
        _, _, canonical = parsed
        # Support test overrides via COUCHMIX_ITCH_WEB_BASE
        if self.web_base != WEB_BASE_DEFAULT:
            u = urllib.parse.urlsplit(canonical)
            data_url = f"{self.web_base}/{u.hostname}{u.path}/data.json"
        else:
            data_url = f"{canonical}/data.json"
        _, body, _ = self._request_json("GET", data_url)
        if not isinstance(body, dict) or not body.get("id"):
            raise ItchError("not_found", "couldn't find an itch.io game at that address")
        out = {
            "id": int(body["id"]),
            "title": str(body.get("title") or ""),
            "url": str(body.get("url") or canonical),
            "cover_url": body.get("cover_image") or body.get("cover_url"),
            "user": body.get("user") if isinstance(body.get("user"), dict) else {},
        }
        raw_price = body.get("min_price")
        if isinstance(raw_price, (int, float)) and not isinstance(raw_price, bool):
            out["min_price"] = max(0, int(raw_price))
        return out

    def upload_download_url(self, upload_id, *, download_key_id=None):
        url = f"{self.api_base}/uploads/{int(upload_id)}/download"
        if download_key_id is not None:
            url = f"{url}?{urllib.parse.urlencode({'download_key_id': str(download_key_id)})}"
        return url

    def archive_inspector(self, token, download_key_id):
        """Read at most 128 KiB per unknown ZIP. Cache format and selectable archive paths."""
        deadline = time.monotonic() + min(self.timeout, 10)

        def inspect(item):
            uid = item["upload_id"]
            if not isinstance(uid, int):
                return None
            version = [item[k] for k in ("filename", "build_id", "updated_at", "md5_hash", "size")]
            key = f"archive-members:{item['adapter']}:{self._tok_tag(token)}:{uid}:{json.dumps(version)}"
            cached, _ = self.cache.get(key, UPLOADS_TTL_S)
            if cached is not None:
                return cached
            remaining = deadline - time.monotonic()
            if remaining <= 0 or time.monotonic() < self._rate_until:
                return None
            limit = 128 * 1024
            req = urllib.request.Request(self.upload_download_url(uid, download_key_id=download_key_id), headers={
                "Authorization": f"Bearer {token}", "Range": f"bytes=-{limit}", "Accept-Encoding": "identity",
                "User-Agent": USER_AGENT,
            })
            full_body = False
            try:
                with self._opener().open(req, timeout=min(remaining, 4)) as resp:
                    if resp.status == 206:
                        span = fetch_mod.content_range(resp.headers.get("Content-Range"))
                        if not span or span != (max(0, span[2] - limit), span[2] - 1, span[2]):
                            return None
                    elif resp.status != 200:
                        return None
                    tail = resp.read(limit + 1)
                    if len(tail) > limit or (resp.status == 206 and len(tail) != span[1] - span[0] + 1):
                        return None
                    full_body = resp.status == 200 or (resp.status == 206 and span[0] == 0)
                # ZipFile locates the directory relative to the end; if it extends
                # before this window, leave the upload at its metadata ranking.
                with zipfile.ZipFile(io.BytesIO(tail)) as z:
                    files, _ = validate._check_tree(z.infolist())
                carts = [p for p in files if p.lower().endswith(".cmx")]
                members = itch_archive.native_candidates(files)
                member = itch_archive.native_member(members, item["filename"], item["adapter"])
                web = bool(itch_archive.web_entry(files))
                if len(carts) == 1 and item["adapter"] in ("zip-inspect", "cmx"):
                    fmt = ".cmx"
                    members = []
                elif member:
                    fmt = os.path.splitext(member.lower())[1]
                elif members:
                    fmt = "multiple"
                elif web:
                    fmt = "html"
                else:
                    fmt = "unsupported"
            except validate.Refused:
                result = {"format": "unsupported", "members": [], "web": False}
                self.cache.put(key, result)
                return result
            except zipfile.BadZipFile:
                if not full_body:
                    return None
                result = {"format": "unsupported", "members": [], "web": False}
                self.cache.put(key, result)
                return result
            except (OSError, http.client.HTTPException, ValueError, EOFError,
                    NotImplementedError, fetch_mod.Fail):
                return None
            result = {"format": fmt, "members": members, "web": web}
            self.cache.put(key, result)
            return result

        return inspect

    def fetch_cover(self, cover_url, dest_stem):
        """Fetch cover_url directly from itch.io into the cover cache.
        Returns the saved file path or None if invalid/unavailable."""
        if not isinstance(cover_url, str) or not cover_url.startswith(("http://", "https://")):
            return None
        req = urllib.request.Request(cover_url, headers={"User-Agent": USER_AGENT, "Accept": "image/png,image/jpeg,image/gif"})
        try:
            with self._opener().open(req, timeout=self.timeout) as resp:
                data = resp.read(COVER_MAX_BYTES + 1)
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            return None
        if not data or len(data) > COVER_MAX_BYTES:
            return None
        ext = next((ext for ext, signatures in COVER_FORMATS.items() if data.startswith(signatures)), None)
        if ext is None:
            return None
        dest = dest_stem + ext
        tmp = f"{dest}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
            return dest
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return None


def summarize_game(game, *, owned_key_id=None, best_upload=None, uploads=None, installed_id=None, cover_path=None,
                   curated=None):
    """Build a TV-friendly itch.io game summary dict for RPC & UI."""
    gid = int(game["id"])
    user = game.get("user") if isinstance(game.get("user"), dict) else {}
    creator = user.get("display_name") or user.get("username") or game.get("author") or ""
    purchase = game_purchase_info(game, download_key_id=owned_key_id)
    playable = bool(best_upload and best_upload.get("playable")) if best_upload is not None else None
    runtime_label = best_upload.get("label") if best_upload and best_upload.get("playable") else None
    reason = None
    if uploads is not None and not playable:
        if not uploads:
            reason = "This game has no downloadable files on itch.io."
        else:
            reason = next((u.get("reason") for u in uploads if u.get("reason")), "Not supported on Couchmix.")
    return {
        "itch_id": gid,
        "id": urls.game_id(urls.itch_uri(gid)),
        "title": urls.display_text(str(game.get("title") or f"Game {gid}"), 120),
        "creator": urls.display_text(str(creator), 80),
        "short_text": urls.display_text(str(game.get("short_text") or ""), 240),
        "page_url": str(game.get("url") or ""),
        "cover_url": game.get("cover_url") or game.get("cover_image") or "",
        "cover_path": cover_path or "",
        "source": "itch",
        "installed": bool(installed_id),
        "playable": playable,
        "runtime": best_upload.get("runtime") if best_upload else None,
        "adapter": best_upload.get("adapter") if best_upload else None,
        "runtime_label": runtime_label,
        "upload_id": best_upload.get("upload_id") if best_upload else None,
        "versions": version_options(uploads or [], curated=curated) if best_upload and best_upload.get("requires_choice") else [],
        "upload_filename": best_upload.get("filename") if best_upload else None,
        "upload_size": best_upload.get("size") if best_upload else None,
        "godot_extract": bool(best_upload.get("godot_extract")) if best_upload else False,
        "needs_gamepad_warning": bool(best_upload.get("needs_gamepad_warning")) if best_upload else False,
        "unsupported_reason": reason,
        **purchase,
    }


# ─── background OAuth controller (Device Grant + PKCE loopback) ──────────

class AuthManager:
    """Manages one active OAuth login session at a time (Device Grant or PKCE)."""

    def __init__(self, client, store, on_event=None):
        self.client = client
        self.store = store
        self.on_event = on_event or (lambda _ev: None)
        self._lock = threading.Lock()
        self._active = None  # dict with gen, stop Event, profile, state, public info
        self._gen = 0
        self._pending_gen = None
        self._pending_profile = None
        self._invalidated_before = {}  # profile_id -> min valid gen

    @staticmethod
    def _shutdown_server_async(srv):
        if srv is None:
            return
        def _close():
            try:
                srv.shutdown()
            except OSError:
                pass
            try:
                srv.server_close()
            except OSError:
                pass
        threading.Thread(target=_close, daemon=True, name="itch-pkce-shutdown").start()

    def _reserve_start(self, profile_id):
        """Atomically cancel any previous login and reserve a generation BEFORE
        performing blocking network or socket bind calls."""
        prev_srv = None
        prev_profile = None
        with self._lock:
            if self._active is not None:
                self._active["stop"].set()
                prev_srv = self._active.get("server")
                prev_profile = self._active["profile"]
                self._active["public"]["state"] = "cancelled"
                self._active = None
            self._gen += 1
            my_gen = self._gen
            self._pending_gen = my_gen
            self._pending_profile = profile_id
        self._shutdown_server_async(prev_srv)
        if prev_profile is not None:
            self.on_event({"event": "itch_auth", "state": "cancelled", "profile": prev_profile})
        return my_gen

    def invalidate_profile(self, profile_id):
        """Invalidate any in-flight or active OAuth/API-key link for profile_id
        (used on sign-out and profile deletion)."""
        srv = None
        was_active = False
        with self._lock:
            self._gen += 1
            self._invalidated_before[profile_id] = self._gen
            if self._pending_profile == profile_id:
                self._pending_gen = None
                self._pending_profile = None
                was_active = True
            if self._active is not None and self._active["profile"] == profile_id:
                self._active["stop"].set()
                srv = self._active.get("server")
                self._active["public"]["state"] = "cancelled"
                self._active = None
                was_active = True
        self._shutdown_server_async(srv)
        return was_active

    def _is_active(self, entry):
        with self._lock:
            if entry["gen"] <= self._invalidated_before.get(entry["profile"], 0):
                return False
            return self._active is entry and not entry["stop"].is_set()

    def _save_and_authorize(self, entry, access_token, user, scopes, auth_method):
        with self._lock:
            if (self._active is not entry or entry["stop"].is_set()
                    or entry["gen"] <= self._invalidated_before.get(entry["profile"], 0)):
                return False
            self.store.save(entry["profile"], {
                "access_token": access_token,
                "user": {
                    "id": user.get("id"),
                    "username": user.get("username") or "",
                    "display_name": user.get("display_name") or user.get("username") or "",
                    "url": user.get("url") or "",
                },
                "scopes": scopes,
                "linked_at": time.time(),
                "auth_method": auth_method,
            })
            status = self.store.public_status(entry["profile"])
            self._active = None
            if self._pending_gen == entry["gen"]:
                self._pending_gen = None
                self._pending_profile = None
            entry["public"]["state"] = "authorized"
            entry["public"]["user"] = status["user"]
            payload = dict(entry["public"])
        self.on_event({"event": "itch_auth", **payload})
        return True

    def state(self, profile_id=None):
        with self._lock:
            a = self._active
            if a is not None:
                if profile_id and a["profile"] != profile_id:
                    return {"state": "idle"}
                return dict(a["public"])
            if self._pending_gen is not None:
                if profile_id and self._pending_profile != profile_id:
                    return {"state": "idle"}
                return {"state": "starting", "profile": self._pending_profile}
            return {"state": "idle"}

    def cancel(self):
        srv = None
        prof = None
        with self._lock:
            a = self._active
            had_pending = self._pending_gen is not None
            if a is None and not had_pending:
                return {"ok": True, "cancelled": False}
            self._gen += 1
            prof = a["profile"] if a is not None else self._pending_profile
            self._pending_gen = None
            self._pending_profile = None
            if a is not None:
                a["stop"].set()
                srv = a.get("server")
                a["public"]["state"] = "cancelled"
                self._active = None
        self._shutdown_server_async(srv)
        self.on_event({"event": "itch_auth", "state": "cancelled", "profile": prof})
        return {"ok": True, "cancelled": True}

    def link_api_key(self, profile_id, api_key):
        """Developer/test helper: link using an existing itch.io API key or OAuth token."""
        if not isinstance(api_key, str) or not api_key.strip():
            raise ItchError("bad_token", "API key is empty")
        tok = api_key.strip()
        with self._lock:
            self._gen += 1
            my_gen = self._gen
        user = self.client.get_profile(tok)
        with self._lock:
            if my_gen <= self._invalidated_before.get(profile_id, 0):
                raise ItchError("cancelled", "Sign-in was cancelled.")
            self.store.save(profile_id, {
                "access_token": tok,
                "user": {
                    "id": user.get("id"),
                    "username": user.get("username") or "",
                    "display_name": user.get("display_name") or user.get("username") or "",
                    "url": user.get("url") or "",
                },
                "scopes": list(DEFAULT_SCOPES),
                "linked_at": time.time(),
                "auth_method": "api_key",
            })
            st = self.store.public_status(profile_id)
        self.on_event({"event": "itch_auth", "state": "authorized", "profile": profile_id, "user": st["user"]})
        return st

    def start_device(self, profile_id, *, client_id=None):
        my_gen = self._reserve_start(profile_id)
        try:
            sess = self.client.start_device_auth(client_id=client_id)
        except Exception:
            with self._lock:
                if self._pending_gen == my_gen:
                    self._pending_gen = None
                    self._pending_profile = None
            raise
        stop = threading.Event()
        pub = {
            "state": "pending",
            "method": "device",
            "profile": profile_id,
            "user_code": sess["user_code"],
            "verification_uri": sess["verification_uri"],
            "verification_uri_complete": sess["verification_uri_complete"],
            "expires_at": sess["expires_at"],
            "interval": sess["interval"],
        }
        with self._lock:
            if self._pending_gen != my_gen or my_gen <= self._invalidated_before.get(profile_id, 0):
                raise ItchError("cancelled", "Sign-in was cancelled.")
            entry = {"gen": my_gen, "profile": profile_id, "stop": stop, "public": pub, "session": sess}
            self._active = entry
        self.on_event({"event": "itch_auth", **pub})
        threading.Thread(target=self._poll_device_loop, args=(entry,), daemon=True, name="itch-device-poll").start()
        return dict(pub)

    def _poll_device_loop(self, entry):
        sess = entry["session"]
        stop = entry["stop"]
        interval = sess["interval"]
        try:
            while not stop.is_set() and self._is_active(entry):
                if time.time() >= sess["expires_at"]:
                    self._finish(entry, "expired", detail="The sign-in code expired. Try again.")
                    return
                if stop.wait(interval):
                    return
                if not self._is_active(entry):
                    return
                try:
                    res = self.client.poll_device_auth(sess)
                except ItchError as e:
                    if e.code == "network_error":
                        continue
                    self._finish(entry, "error", detail=e.detail)
                    return
                if not self._is_active(entry):
                    return
                st = res.get("status")
                if st == "pending":
                    continue
                if st == "slow_down":
                    interval = min(interval * 2, 60)
                    with self._lock:
                        if self._active is entry:
                            entry["public"]["interval"] = interval
                    continue
                if st == "approved" and res.get("code"):
                    try:
                        tok = self.client.exchange_code(
                            client_id=sess["client_id"],
                            code=res["code"],
                            redirect_uri=DEVICE_REDIRECT_URI,
                            code_verifier=sess["code_verifier"],
                        )
                        if not self._is_active(entry):
                            return
                        access_token = tok["access_token"]
                        user = self.client.get_profile(access_token)
                        self._save_and_authorize(entry, access_token, user, sess["scopes"], "device")
                    except ItchError as e:
                        self._finish(entry, "error", detail=e.detail)
                    return
                if st in ("denied", "expired"):
                    self._finish(entry, st, detail="Sign-in was declined." if st == "denied" else "The sign-in code expired.")
                    return
                self._finish(entry, "error", detail=res.get("detail") or "Sign-in failed.")
                return
        except Exception as e:  # noqa: BLE001
            self._finish(entry, "error", detail=f"Sign-in failed unexpectedly ({e}).")

    def start_pkce(self, profile_id, *, client_id=None, redirect_uri=None, timeout=300):
        my_gen = self._reserve_start(profile_id)
        try:
            sess = self.client.pkce_authorize_url(client_id=client_id, redirect_uri=redirect_uri)
        except Exception:
            with self._lock:
                if self._pending_gen == my_gen:
                    self._pending_gen = None
                    self._pending_profile = None
            raise
        parsed = urllib.parse.urlsplit(sess["redirect_uri"])
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8765
        expected_path = parsed.path or "/callback"
        stop = threading.Event()
        got = {"code": None, "state": None, "error": None}
        done = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 5.0

            def setup(self):
                self.request.settimeout(self.timeout)
                super().setup()

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                if u.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(u.query)
                got["code"] = (qs.get("code") or [None])[0]
                got["state"] = (qs.get("state") or [None])[0]
                got["error"] = (qs.get("error") or [None])[0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                msg = "Couchmix linked! You can close this tab." if got["code"] else "Couchmix sign-in cancelled."
                self.wfile.write(f"<h1>{msg}</h1>".encode("utf-8"))
                done.set()

            def log_message(self, fmt, *args):
                pass

        try:
            server = http.server.HTTPServer((host, port), Handler)
            server.timeout = 1.0
        except OSError as e:
            with self._lock:
                if self._pending_gen == my_gen:
                    self._pending_gen = None
                    self._pending_profile = None
            raise ItchError("pkce_bind_failed", f"couldn't listen on {host}:{port} ({e})") from None

        expires_at = time.time() + timeout
        pub = {
            "state": "pending",
            "method": "pkce",
            "profile": profile_id,
            "user_code": "",
            "verification_uri": sess["auth_url"],
            "verification_uri_complete": sess["auth_url"],
            "redirect_uri": sess["redirect_uri"],
            "expires_at": expires_at,
        }
        with self._lock:
            if self._pending_gen != my_gen or my_gen <= self._invalidated_before.get(profile_id, 0):
                cancelled = True
            else:
                cancelled = False
                entry = {"gen": my_gen, "profile": profile_id, "stop": stop, "public": pub, "session": sess, "server": server}
                self._active = entry
        if cancelled:
            try:
                server.server_close()
            except OSError:
                pass
            raise ItchError("cancelled", "Sign-in was cancelled.")
        self.on_event({"event": "itch_auth", **pub})

        def serve():
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
            t.start()
            try:
                try:
                    while not stop.is_set() and not done.is_set():
                        if time.time() >= expires_at:
                            self._finish(entry, "expired", detail="Sign-in timed out.")
                            return
                        done.wait(0.2)
                finally:
                    try:
                        server.shutdown()
                    except OSError:
                        pass
                    try:
                        server.server_close()
                    except OSError:
                        pass
                if stop.is_set() or not self._is_active(entry):
                    return
                if got["error"] or not got["code"] or got["state"] != sess["state"]:
                    self._finish(entry, "denied", detail=got["error"] or "Sign-in was cancelled.")
                    return
                try:
                    tok = self.client.exchange_code(
                        client_id=sess["client_id"],
                        code=got["code"],
                        redirect_uri=sess["redirect_uri"],
                        code_verifier=sess["code_verifier"],
                    )
                    if not self._is_active(entry):
                        return
                    access_token = tok["access_token"]
                    user = self.client.get_profile(access_token)
                    self._save_and_authorize(entry, access_token, user, sess["scopes"], "pkce")
                except ItchError as e:
                    self._finish(entry, "error", detail=e.detail)
            except Exception as e:  # noqa: BLE001
                self._finish(entry, "error", detail=f"Sign-in failed unexpectedly ({e}).")

        threading.Thread(target=serve, daemon=True, name="itch-pkce-wait").start()
        return dict(pub)

    def _finish(self, entry, state, **extra):
        with self._lock:
            if (self._active is not entry or entry["stop"].is_set()
                    or entry["gen"] <= self._invalidated_before.get(entry["profile"], 0)):
                return False
            self._active = None
            if self._pending_gen == entry["gen"]:
                self._pending_gen = None
                self._pending_profile = None
            entry["public"]["state"] = state
            entry["public"].update(extra)
            payload = dict(entry["public"])
        self.on_event({"event": "itch_auth", **payload})
        return True
