"""GOG.com OAuth client, per-profile token store, curated native ARM64 recipes, and safe payload extractor.

Implements Milestone 025 (`docs/MILESTONE_025.md`, Section 4):
  - Pure Python standard library only.
  - Strictly native ARM64 recipes ONLY (ScummVM, DOSBox-Pure, PortMaster BYOD asset bridge) —
    never Wine, Box64, or unsupported Windows-only GOG installers.
  - Per-profile `0600` credential store at `<accounts_root>/<profile_id>/gog.json` strictly outside
    `saves/`, with full token/secret/signed-URL redaction and automatic `refresh_token` rotation.
  - Real GOG installer extraction supporting plain `.zip`, Linux makeself/MojoSetup `.sh`
    (embedded ZIP with `data/noarch/game/` stripping), and Windows Inno Setup `.exe` (via
    `innoextract`), always rejecting symlinks, path traversal (`..`), absolute paths, encrypted
    entries, and zip bombs before writing any files.
"""

import base64
import errno
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from library import fetch as fetch_mod
from library import portmaster, urls

AUTH_BASE_DEFAULT = "https://auth.gog.com"
API_BASE_DEFAULT = "https://embed.gog.com"
USER_AGENT = "Couchmix-console/0.6 (+gog)"
DEFAULT_CLIENT_ID = "46899977096215655"
DEFAULT_CLIENT_SECRET = (
    "9d85c43b1482497dbbce61f6e4aa173a433796eeae2ca8c5f6129f2dc4de46d9"
)
DEFAULT_REDIRECT_URI = "https://embed.gog.com/on_login_success?origin=client"

OWNED_TTL_S = 5 * 60
TOKEN_REFRESH_MARGIN_S = 60
MAX_RESPONSE_BYTES = 8 * (1 << 20)
MAX_EXTRACT_FILES = 10_000
MAX_EXTRACT_BYTES = 4 * (1 << 30)  # 4 GiB cap
MAX_ZIP_DIR_BYTES = 16 * (1 << 20)  # 16 MiB central directory cap
EXTRACT_CHUNK = 64 * 1024
INNOEXTRACT_DEFAULT_BIN = "/usr/bin/innoextract"
INNOEXTRACT_TIMEOUT_S = 300

_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_INNO_MARKERS = (b"Inno Setup", b"inno setup", b"My Inno Setup")
_INSTALLER_EXTS = frozenset((".zip", ".sh", ".exe", ".bin", ".pkg", ".dmg"))

_SENSITIVE_EXACT_KEYS = frozenset((
    "access_token",
    "refresh_token",
    "code",
    "client_secret",
    "authorization",
    "code_verifier",
    "token",
    "secret",
    "password",
))
_SENSITIVE_SUBSTRINGS = ("token", "secret", "authorization", "password")
_SIGNED_URL_KEYS = frozenset(("download_url", "signed_url", "final_url", "downlink"))
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(
    r"([?&]|^)(access_token|refresh_token|code|client_secret|token|signature|x-amz-signature)=([^&#\s]*)",
    re.IGNORECASE,
)


class GogError(Exception):
    """Structured GOG OAuth / catalog / extraction error."""

    def __init__(self, code, detail, status=None):
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status = status


# ─── redaction & helpers ──────────────────────────────────────────────────

def redact(value):
    """Return a deep copy of value with GOG OAuth tokens, codes, secrets, and signed URLs scrubbed."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in _SENSITIVE_EXACT_KEYS or any(s in kl for s in _SENSITIVE_SUBSTRINGS):
                out[k] = "[REDACTED]"
            elif kl in _SIGNED_URL_KEYS and isinstance(v, str):
                out[k] = urls.redact_url(v)
            else:
                out[k] = redact(v)
        return out
    if isinstance(value, list):
        return [redact(x) for x in value]
    if isinstance(value, tuple):
        return tuple(redact(x) for x in value)
    if isinstance(value, str):
        cleaned = _BEARER_RE.sub("Bearer [REDACTED]", value)
        if cleaned.startswith(("http://", "https://")) and "?" in cleaned:
            low = cleaned.lower()
            if any(
                marker in low
                for marker in (
                    "access_token=",
                    "refresh_token=",
                    "code=",
                    "client_secret=",
                    "token=",
                    "signature=",
                    "x-amz-signature=",
                    "expires=",
                    "policy=",
                    "key-pair-id=",
                )
            ):
                return urls.redact_url(cleaned)
        cleaned = _QUERY_SECRET_RE.sub(r"\1\2=[REDACTED]", cleaned)
        return cleaned
    return value


def make_pkce():
    """Return `(code_verifier, code_challenge)` for RFC 7636 S256 PKCE."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def extract_auth_code_and_state(raw_input):
    """Extract `(code, state, is_gog_direct_redirect)` from either a raw code or a pasted redirect URL.

    Supports pasting the full GOG redirect URL:
      `https://embed.gog.com/on_login_success?origin=client&code=...`
    as well as callback URLs containing both `code` and `state`, or raw authorization codes.
    """
    text = str(raw_input or "").strip()
    if not text:
        return "", None, False

    low = text.lower()
    if low.startswith(("http://", "https://")):
        try:
            parsed = urllib.parse.urlsplit(text)
        except ValueError:
            return "", None, False
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        code = (qs.get("code") or [""])[0].strip()
        url_state = (qs.get("state") or [None])[0]
        if url_state is not None:
            url_state = url_state.strip() or None
        origin = (qs.get("origin") or [""])[0].strip().lower()
        is_gog_direct = (
            (parsed.hostname or "").lower() == "embed.gog.com"
            and parsed.path.rstrip("/") == "/on_login_success"
            and origin == "client"
            and url_state is None
            and bool(code)
        )
        return code, url_state, is_gog_direct

    return text, None, False


def default_accounts_dir():
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(xdg, "couchmix", "accounts")


def _validate_profile_id(profile_id):
    if not isinstance(profile_id, str) or not _PROFILE_ID_RE.fullmatch(profile_id):
        raise ValueError(f"invalid profile id: {profile_id!r}")
    return profile_id


def _is_loopback_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (parsed.hostname or "").lower() in ("127.0.0.1", "::1")


def _atomic_write_json(path, data, *, mode=0o600, dir_mode=0o700):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, mode=dir_mode, exist_ok=True)
    os.chmod(parent, dir_mode)
    tmp = f"{path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, mode)
        try:
            dfd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ─── curated native ARM64 recipes (14 live-verified catalog.gog.com IDs) ──

GOG_RECIPES = {
    # ── ScummVM (7 live-verified recipes) ──
    1207658695: {
        "product_id": 1207658695,
        "slug": "beneath-a-steel-sky",
        "title": "Beneath a Steel Sky",
        "creator": "Revolution Software",
        "description": "Freeware cyberpunk point-and-click sci-fi adventure running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "sky",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/beneath_a_steel_sky",
        "players": 1,
        "free": True,
    },
    1207659723: {
        "product_id": 1207659723,
        "slug": "flight-of-the-amazon-queen",
        "title": "Flight of the Amazon Queen",
        "creator": "Interactive Binary Illusions",
        "description": "Freeware 1940s pulp-adventure comedy running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "queen",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/flight_of_the_amazon_queen",
        "players": 1,
        "free": True,
    },
    1207666253: {
        "product_id": 1207666253,
        "slug": "secret-of-monkey-island",
        "title": "The Secret of Monkey Island: Special Edition",
        "creator": "LucasArts",
        "description": "Classic pirate point-and-click adventure running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "monkey",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/the_secret_of_monkey_island_special_edition",
        "players": 1,
        "free": False,
    },
    1456922969: {
        "product_id": 1456922969,
        "slug": "day-of-the-tentacle",
        "title": "Day of the Tentacle Remastered",
        "creator": "LucasArts / Double Fine",
        "description": "Time-traveling cartoon adventure classic running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "tentacle",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/day_of_the_tentacle_remastered",
        "players": 1,
        "free": False,
    },
    1207667183: {
        "product_id": 1207667183,
        "slug": "grim-fandango",
        "title": "Grim Fandango Remastered",
        "creator": "LucasArts / Double Fine",
        "description": "Noir Land of the Dead adventure masterpiece running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "grim",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/grim_fandango_remastered",
        "players": 1,
        "free": False,
    },
    1207658900: {
        "product_id": 1207658900,
        "slug": "broken-sword-dc",
        "title": "Broken Sword: Director's Cut",
        "creator": "Revolution Software",
        "description": "Globe-trotting conspiracy mystery adventure running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "sword1",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/broken_sword_directors_cut",
        "players": 1,
        "free": False,
    },
    1207666303: {
        "product_id": 1207666303,
        "slug": "sam-and-max-hit-the-road",
        "title": "Sam & Max Hit the Road",
        "creator": "LucasArts",
        "description": "Freelance Police road-trip detective comedy running natively on ScummVM.",
        "recipe_kind": "scummvm",
        "scummvm_id": "samnmax",
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-scummvm",
        "runtime_label": "ScummVM",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/sam_max_hit_the_road",
        "players": 1,
        "free": False,
    },
    # ── DOSBox-Pure (4 live-verified recipes) ──
    1207658901: {
        "product_id": 1207658901,
        "slug": "tyrian-2000",
        "title": "Tyrian 2000",
        "creator": "Eclipse Productions / Epic MegaGames",
        "description": "Freeware vertical arcade shoot-em-up running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/tyrian_2000",
        "players": 2,
        "free": True,
    },
    1440166133: {
        "product_id": 1440166133,
        "slug": "quake",
        "title": "Quake",
        "creator": "id Software",
        "description": "Classic dark-fantasy 3D arena shooter running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/quake_the_offering",
        "players": 1,
        "free": False,
    },
    1207658969: {
        "product_id": 1207658969,
        "slug": "simcity-2000",
        "title": "SimCity 2000 Special Edition",
        "creator": "Maxis",
        "description": "Timeless isometric city-building simulation running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/simcity_2000_special_edition",
        "players": 1,
        "free": False,
    },
    1808582759: {
        "product_id": 1808582759,
        "slug": "jazz-jackrabbit",
        "title": "Jazz Jackrabbit Collection",
        "creator": "Epic MegaGames",
        "description": "High-speed 1990s DOS run-and-gun platformer running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/jazz_jackrabbit_collection",
        "players": 1,
        "free": False,
    },
    # ── PortMaster Native ARM64 Asset Bridge (3 live-verified recipes) ──
    1453375253: {
        "product_id": 1453375253,
        "slug": "stardew-valley",
        "title": "Stardew Valley",
        "creator": "ConcernedApe",
        "description": "Country-life farming RPG bridged to native ARM64 PortMaster runtime.",
        "recipe_kind": "portmaster_bridge",
        "scummvm_id": None,
        "target_port_slug": "stardewvalley",
        "asset_dest_prefix": "gamedata",
        "required_files": [
            "gamedata/Stardew Valley.dll",
            "gamedata/Content/XACT/Wave Bank.xwb",
        ],
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster Bridge",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/stardew_valley",
        "players": 1,
        "free": False,
    },
    1456487183: {
        "product_id": 1456487183,
        "slug": "undertale",
        "title": "Undertale",
        "creator": "Toby Fox",
        "description": "Iconic indie RPG bridged to native ARM64 PortMaster runtime.",
        "recipe_kind": "portmaster_bridge",
        "scummvm_id": None,
        "target_port_slug": "undertale",
        "asset_dest_prefix": "assets",
        "required_files": [
            "assets/game.unx",
        ],
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster Bridge",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/undertale",
        "players": 1,
        "free": False,
    },
    1207664823: {
        "product_id": 1207664823,
        "slug": "shovel-knight",
        "title": "Shovel Knight: Treasure Trove",
        "creator": "Yacht Club Games",
        "description": "Sweeping 8-bit action-adventure platformer bridged to native ARM64 PortMaster runtime.",
        "recipe_kind": "portmaster_bridge",
        "scummvm_id": None,
        "target_port_slug": "shovel.knight",
        "asset_dest_prefix": "gamedata",
        "required_files": [
            "gamedata/data/pak/global.pak",
        ],
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster Bridge",
        "cover_url": None,
        "page_url": "https://www.gog.com/en/game/shovel_knight",
        "players": 2,
        "free": False,
    },
}


def normalize_recipe(recipe, *, owned=False):
    """Build the normalized TV-friendly catalog dict for one curated GOG recipe."""
    pid = int(recipe["product_id"])
    canonical_id = f"gog://{pid}"
    return {
        "product_id": pid,
        "id": urls.game_id(canonical_id),
        "canonical_id": canonical_id,
        "slug": recipe["slug"],
        "title": recipe["title"],
        "creator": recipe["creator"],
        "description": recipe["description"],
        "recipe_kind": recipe["recipe_kind"],
        "target_port_slug": recipe.get("target_port_slug"),
        "scummvm_id": recipe.get("scummvm_id"),
        "runtime": recipe["runtime"],
        "adapter": recipe["adapter"],
        "runtime_label": recipe["runtime_label"],
        "cover_url": recipe.get("cover_url"),
        "page_url": recipe["page_url"],
        "players": int(recipe.get("players") or 1),
        "required_files": list(recipe.get("required_files") or ()),
        "owned": bool(owned),
        "free": bool(recipe.get("free", False)),
    }


# ─── per-profile credential store ─────────────────────────────────────────

class GogAccountStore:
    """Stores per-profile GOG OAuth tokens at `<accounts_root>/<profile_id>/gog.json` (0600)."""

    def __init__(self, accounts_root=None):
        self.root = os.path.abspath(accounts_root or default_accounts_dir())
        self._lock = threading.Lock()

    def _path(self, profile_id):
        pid = _validate_profile_id(profile_id)
        target = os.path.abspath(os.path.join(self.root, pid, "gog.json"))
        if os.path.commonpath([self.root, target]) != self.root:
            raise ValueError(f"invalid profile id: {profile_id!r}")
        return target

    def load(self, profile_id):
        with self._lock:
            path = self._path(profile_id)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return None
            if (
                not isinstance(data, dict)
                or not isinstance(data.get("access_token"), str)
                or not data["access_token"].strip()
            ):
                return None
            return data

    def save(self, profile_id, data):
        if not isinstance(data, dict):
            raise ValueError("account data must be a dict")
        access_token = str(data.get("access_token") or "").strip()
        if not access_token:
            raise ValueError("access_token is required")
        record = {
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or "").strip() or None,
            "expires_at": data.get("expires_at"),
            "username": str(data.get("username") or "").strip() or None,
            "user_id": data.get("user_id"),
            "linked_at": data.get("linked_at") if data.get("linked_at") is not None else time.time(),
        }
        with self._lock:
            path = self._path(profile_id)
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            os.chmod(self.root, 0o700)
            _atomic_write_json(path, record, mode=0o600, dir_mode=0o700)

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

    def public_status(self, profile_id):
        """Return safe status metadata without ever exposing OAuth tokens."""
        rec = self.load(profile_id)
        if not rec:
            return {
                "linked": False,
                "profile": profile_id,
                "username": None,
                "user_id": None,
                "linked_at": None,
            }
        return {
            "linked": True,
            "profile": profile_id,
            "username": rec.get("username") or "GOG Player",
            "user_id": rec.get("user_id"),
            "linked_at": rec.get("linked_at"),
        }


# ─── GOG OAuth + API client ───────────────────────────────────────────────

class GogClient:
    """Pure-stdlib GOG OAuth & library API client filtered strictly to native ARM64 recipes."""

    def __init__(
        self,
        auth_base=AUTH_BASE_DEFAULT,
        api_base=API_BASE_DEFAULT,
        cache_dir=None,
        account_store=None,
        *,
        client_id=None,
        client_secret=None,
        redirect_uri=None,
        allow_private=None,
        timeout=15.0,
    ):
        env_auth = os.environ.get("COUCHMIX_GOG_AUTH_BASE")
        env_api = os.environ.get("COUCHMIX_GOG_API_BASE")
        self.auth_base = (auth_base if auth_base is not None else (env_auth or AUTH_BASE_DEFAULT)).rstrip("/")
        self.api_base = (api_base if api_base is not None else (env_api or API_BASE_DEFAULT)).rstrip("/")
        self.cache_dir = os.path.abspath(cache_dir) if cache_dir else None
        self.account_store = account_store if account_store is not None else GogAccountStore()
        self.client_id = client_id or os.environ.get("COUCHMIX_GOG_CLIENT_ID") or DEFAULT_CLIENT_ID
        if client_secret is not None:
            self.client_secret = str(client_secret)
        else:
            env_secret = os.environ.get("COUCHMIX_GOG_CLIENT_SECRET")
            self.client_secret = env_secret if env_secret is not None else DEFAULT_CLIENT_SECRET
        self.redirect_uri = redirect_uri or os.environ.get("COUCHMIX_GOG_REDIRECT_URI") or DEFAULT_REDIRECT_URI
        if allow_private is None:
            self.allow_private = _is_loopback_url(self.auth_base) or _is_loopback_url(self.api_base)
        else:
            self.allow_private = bool(allow_private)
        self.timeout = max(1.0, float(timeout))
        self._lock = threading.Lock()
        self._pending_auth = {}  # profile_id -> session dict (contains private code_verifier)
        self._owned_cache = {}  # profile_id -> {"ids": list[int], "at": float}

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _request_json(self, method, url, *, token=None, params=None, form=None):
        full_url = url
        if params:
            sep = "&" if "?" in full_url else "?"
            full_url = f"{full_url}{sep}{urllib.parse.urlencode(params)}"
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(full_url, data=data, headers=headers, method=method)
        try:
            with self._opener().open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise GogError("response_too_large", "GOG response exceeded size limit")
                text = raw.decode("utf-8", "replace").strip()
                return json.loads(text) if text else {}
        except GogError:
            raise
        except urllib.error.HTTPError as e:
            raw_err = ""
            try:
                raw_err = e.read(2048).decode("utf-8", "replace")
            except OSError:
                pass
            detail = redact(raw_err.strip() or f"HTTP {e.code}")
            if e.code in (401, 403):
                raise GogError("auth_error", detail, status=e.code) from None
            if e.code in (404, 410):
                raise GogError("not_found", detail, status=e.code) from None
            raise GogError("api_error", detail, status=e.code) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, fetch_mod.Fail) as e:
            raise GogError("network_error", redact(f"couldn't reach GOG ({e})")) from None
        except ValueError as e:
            raise GogError("bad_response", redact(f"invalid JSON from GOG ({e})")) from None

    # ── OAuth flow & token refresh ──

    def start_auth(self, profile_id, *, redirect_uri=None):
        """Start PKCE OAuth login for `profile_id`; returns QR-ready auth URL + state."""
        pid = _validate_profile_id(profile_id)
        ruri = redirect_uri or self.redirect_uri
        verifier, challenge = make_pkce()
        oauth_state = secrets.token_urlsafe(16)
        qs = urllib.parse.urlencode({
            "client_id": self.client_id,
            "redirect_uri": ruri,
            "response_type": "code",
            "layout": "client2",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": oauth_state,
        })
        auth_url = f"{self.auth_base}/auth?{qs}"
        expires_at = time.time() + 600
        with self._lock:
            self._pending_auth[pid] = {
                "profile": pid,
                "redirect_uri": ruri,
                "code_verifier": verifier,
                "oauth_state": oauth_state,
                "expires_at": expires_at,
            }
        return {
            "state": "pending",
            "profile": pid,
            "auth_url": auth_url,
            "verification_uri": auth_url,
            "verification_uri_complete": auth_url,
            "oauth_state": oauth_state,
            "redirect_uri": ruri,
            "expires_at": expires_at,
        }

    def complete_auth(self, profile_id, code, *, state=None):
        """Exchange an OAuth authorization code (or pasted GOG redirect URL) for tokens and persist 0600 creds."""
        pid = _validate_profile_id(profile_id)
        auth_code, url_state, is_gog_direct_redirect = extract_auth_code_and_state(code)
        if not auth_code:
            raise GogError("bad_code", "GOG authorization code is required")

        effective_state = state if state is not None else url_state

        with self._lock:
            sess = self._pending_auth.get(pid)

        if sess is None:
            if not is_gog_direct_redirect:
                raise GogError("no_pending_auth", "no pending GOG sign-in session; start sign-in first")
        else:
            if time.time() > float(sess.get("expires_at") or 0):
                with self._lock:
                    self._pending_auth.pop(pid, None)
                raise GogError("auth_expired", "GOG sign-in session expired; start again")
            expected_state = sess.get("oauth_state")
            if expected_state:
                if effective_state is None:
                    if not is_gog_direct_redirect:
                        raise GogError("state_mismatch", "GOG OAuth state is required")
                else:
                    if not secrets.compare_digest(
                        str(effective_state).encode("utf-8"),
                        str(expected_state).encode("utf-8"),
                    ):
                        raise GogError("state_mismatch", "GOG OAuth state mismatch")

        form = {
            "client_id": self.client_id,
            "grant_type": "authorization_code",
            "code": auth_code,
            "redirect_uri": (sess or {}).get("redirect_uri") or self.redirect_uri,
        }
        if self.client_secret:
            form["client_secret"] = self.client_secret
        if sess and sess.get("code_verifier"):
            form["code_verifier"] = sess["code_verifier"]

        body = self._request_json("POST", f"{self.auth_base}/token", form=form)
        if not isinstance(body, dict) or not body.get("access_token"):
            raise GogError("oauth_error", "GOG did not return an access token")

        access_token = str(body["access_token"]).strip()
        refresh_token = str(body.get("refresh_token") or "").strip() or None
        expires_in = body.get("expires_in")
        expires_at = (time.time() + int(expires_in)) if isinstance(expires_in, (int, float)) else None
        user_id = body.get("user_id")
        username = body.get("username")

        # Best-effort user profile lookup to obtain display username
        if not username:
            try:
                udata = self._request_json("GET", f"{self.api_base}/userData.json", token=access_token)
                if isinstance(udata, dict):
                    username = udata.get("username") or udata.get("galaxyUserId") or username
                    if user_id is None:
                        user_id = udata.get("userId")
            except GogError:
                pass

        self.account_store.save(pid, {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
            "username": str(username or "").strip() or (f"gog-{user_id}" if user_id else "GOG Player"),
            "user_id": user_id,
            "linked_at": time.time(),
        })
        with self._lock:
            self._pending_auth.pop(pid, None)
            self._owned_cache.pop(pid, None)
        return self.account_store.public_status(pid)

    def refresh_token_if_needed(self, profile_id, *, force=False):
        """Refresh the stored GOG access token if within 60s of expiry (or forced) and persist at 0600."""
        pid = _validate_profile_id(profile_id)
        acct = self.account_store.load(pid)
        if not acct:
            return None

        expires_at = acct.get("expires_at")
        expiring = (
            isinstance(expires_at, (int, float))
            and (time.time() + TOKEN_REFRESH_MARGIN_S) >= float(expires_at)
        )
        if not force and not expiring:
            return acct

        refresh_tok = str(acct.get("refresh_token") or "").strip()
        if not refresh_tok:
            if force:
                raise GogError(
                    "auth_error",
                    "GOG session expired and no refresh token is available; sign in again",
                    status=401,
                )
            return acct

        form = {
            "client_id": self.client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_tok,
        }
        if self.client_secret:
            form["client_secret"] = self.client_secret

        body = self._request_json("POST", f"{self.auth_base}/token", form=form)
        if not isinstance(body, dict) or not str(body.get("access_token") or "").strip():
            raise GogError("auth_error", "GOG token refresh did not return an access token", status=401)

        new_access = str(body["access_token"]).strip()
        new_refresh = str(body.get("refresh_token") or "").strip() or refresh_tok
        expires_in = body.get("expires_in")
        new_expires_at = (
            (time.time() + int(expires_in))
            if isinstance(expires_in, (int, float))
            else None
        )

        self.account_store.save(pid, {
            "access_token": new_access,
            "refresh_token": new_refresh,
            "expires_at": new_expires_at,
            "username": acct.get("username"),
            "user_id": body.get("user_id") if body.get("user_id") is not None else acct.get("user_id"),
            "linked_at": acct.get("linked_at"),
        })
        return self.account_store.load(pid)

    def _authed_request_json(self, profile_id, method, url, *, params=None, form=None):
        acct = self.refresh_token_if_needed(profile_id, force=False)
        if not acct:
            raise GogError("not_linked", "GOG account is not linked for this profile")
        try:
            return self._request_json(method, url, token=acct["access_token"], params=params, form=form)
        except GogError as e:
            if e.code == "auth_error" and e.status == 401 and acct.get("refresh_token"):
                refreshed = self.refresh_token_if_needed(profile_id, force=True)
                return self._request_json(
                    method, url, token=refreshed["access_token"], params=params, form=form
                )
            raise

    def cancel_auth(self, profile_id=None):
        """Cancel pending GOG OAuth flow."""
        with self._lock:
            if profile_id is not None:
                pid = _validate_profile_id(profile_id)
                cancelled = self._pending_auth.pop(pid, None) is not None
            else:
                cancelled = bool(self._pending_auth)
                self._pending_auth.clear()
        return {"ok": True, "cancelled": cancelled}

    def sign_out(self, profile_id):
        pid = _validate_profile_id(profile_id)
        self.cancel_auth(pid)
        self.account_store.delete(pid)
        with self._lock:
            self._owned_cache.pop(pid, None)
        path = self._owned_cache_path(pid)
        if path:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        return self.account_store.public_status(pid)

    def status(self, profile_id):
        pid = _validate_profile_id(profile_id)
        st = self.account_store.public_status(pid)
        with self._lock:
            st["auth_pending"] = pid in self._pending_auth
        return st

    # ── library listing & download details ──

    def _owned_cache_path(self, profile_id):
        if not self.cache_dir:
            return None
        pid = _validate_profile_id(profile_id)
        return os.path.join(self.cache_dir, "gog_owned", f"{pid}.json")

    def _load_owned_cache(self, profile_id):
        pid = _validate_profile_id(profile_id)
        with self._lock:
            mem = self._owned_cache.get(pid)
            if isinstance(mem, dict):
                return dict(mem)
        path = self._owned_cache_path(pid)
        if path:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and isinstance(raw.get("ids"), list):
                    with self._lock:
                        self._owned_cache[pid] = raw
                    return dict(raw)
            except (OSError, ValueError):
                pass
        return None

    def _save_owned_cache(self, profile_id, ids):
        pid = _validate_profile_id(profile_id)
        entry = {"ids": [int(x) for x in ids], "at": time.time()}
        with self._lock:
            self._owned_cache[pid] = entry
        path = self._owned_cache_path(pid)
        if path:
            try:
                _atomic_write_json(path, entry, mode=0o600, dir_mode=0o700)
            except OSError:
                pass

    def _freeware_games(self):
        items = [
            normalize_recipe(recipe, owned=False)
            for recipe in GOG_RECIPES.values()
            if recipe.get("free")
        ]
        items.sort(key=lambda g: g["title"].casefold())
        return items

    def list_ready_games(self, profile_id, force=False, *, include_freeware=True):
        """Return native Couchmix-ready GOG games for `profile_id`.

        When linked, queries `/user/data/games` (TTL-cached, with automatic token refresh) and
        filters STRICTLY to owned product IDs present in `GOG_RECIPES` (never surfacing non-native
        Windows-only games). When unlinked (or offline with no cached owned list), returns curated
        freeware classics when `include_freeware` is True.
        """
        pid = _validate_profile_id(profile_id)
        acct = self.account_store.load(pid)
        if not acct:
            return self._freeware_games() if include_freeware else []

        cached = self._load_owned_cache(pid)
        owned_ids = None
        if not force and cached and (time.time() - float(cached.get("at") or 0)) <= OWNED_TTL_S:
            owned_ids = cached["ids"]

        if owned_ids is None:
            try:
                body = self._authed_request_json(pid, "GET", f"{self.api_base}/user/data/games")
                if isinstance(body, dict):
                    raw_ids = body.get("owned") if isinstance(body.get("owned"), list) else body.get("games")
                elif isinstance(body, list):
                    raw_ids = body
                else:
                    raw_ids = []
                parsed_ids = []
                for x in (raw_ids or []):
                    if isinstance(x, dict):
                        x = x.get("id") or x.get("product_id")
                    try:
                        parsed_ids.append(int(x))
                    except (TypeError, ValueError):
                        continue
                owned_ids = parsed_ids
                self._save_owned_cache(pid, owned_ids)
            except GogError as e:
                if e.code == "network_error":
                    if cached and isinstance(cached.get("ids"), list):
                        owned_ids = cached["ids"]
                    elif include_freeware:
                        return self._freeware_games()
                    else:
                        return []
                else:
                    raise

        seen = set()
        ready = []
        for raw_pid in owned_ids:
            if raw_pid in seen or raw_pid not in GOG_RECIPES:
                continue
            seen.add(raw_pid)
            ready.append(normalize_recipe(GOG_RECIPES[raw_pid], owned=True))
        ready.sort(key=lambda g: g["title"].casefold())
        return ready

    @staticmethod
    def _derive_download_filename(chosen, dl_url, recipe):
        for key in ("filename", "name"):
            raw = str(chosen.get(key) or "").strip()
            if raw:
                base = os.path.basename(raw.replace("\\", "/"))
                ext = os.path.splitext(base)[1].lower()
                if ext in _INSTALLER_EXTS and "/" not in base and ".." not in base:
                    return base
        try:
            url_base = os.path.basename(urllib.parse.urlsplit(dl_url).path)
        except ValueError:
            url_base = ""
        if url_base and os.path.splitext(url_base)[1].lower() in _INSTALLER_EXTS:
            return url_base
        return f"{recipe['slug']}.zip"

    def _pick_download_entry(self, details, recipe):
        """Extract `(download_url, filename, size)` from GOG gameDetails JSON."""
        if not isinstance(details, dict):
            return None, f"{recipe['slug']}.zip", None

        # Direct/simplified format
        if isinstance(details.get("download_url"), str) and details["download_url"].strip():
            url = details["download_url"].strip()
            if url.startswith("/"):
                url = f"{self.api_base}{url}"
            fname = self._derive_download_filename(details, url, recipe)
            return url, fname, details.get("size")

        downloads = details.get("downloads")
        candidates = []

        def _collect(node, platform_hint=""):
            if isinstance(node, list):
                # GOG downloads often look like [["English", {"linux": [...], "windows": [...]}]]
                for item in node:
                    _collect(item, platform_hint)
            elif isinstance(node, dict):
                if "manualUrl" in node or "downlink" in node or "url" in node:
                    raw_url = node.get("downlink") or node.get("manualUrl") or node.get("url")
                    if isinstance(raw_url, str) and raw_url.strip():
                        candidates.append((platform_hint.lower(), node, raw_url.strip()))
                else:
                    for key, val in node.items():
                        _collect(val, str(key))

        _collect(downloads)
        if not candidates:
            return None, f"{recipe['slug']}.zip", None

        # Prefer Linux MojoSetup/ZIP archives (native extract), then Windows Inno Setup, avoid macOS .pkg
        prefer = ("linux", "windows", "")

        def _rank(item):
            plat, _node, raw_url = item
            try:
                p_rank = prefer.index(plat)
            except ValueError:
                p_rank = len(prefer)
            url_path = urllib.parse.urlsplit(raw_url).path.lower()
            if url_path.endswith(".zip"):
                ext_rank = 0
            elif url_path.endswith(".sh"):
                ext_rank = 1
            elif url_path.endswith(".exe"):
                ext_rank = 2
            elif url_path.endswith((".pkg", ".dmg")):
                ext_rank = 9
            else:
                ext_rank = 3
            return (p_rank, ext_rank)

        candidates.sort(key=_rank)
        _, chosen, raw_url = candidates[0]
        dl_url = f"{self.api_base}{raw_url}" if raw_url.startswith("/") else raw_url
        fname = self._derive_download_filename(chosen, dl_url, recipe)
        return dl_url, fname, chosen.get("size")

    def get_download_info(self, profile_id, product_id):
        """Resolve native recipe + download metadata from GOG `/account/gameDetails/<id>.json`."""
        pid = _validate_profile_id(profile_id)
        try:
            prod_id = int(product_id)
        except (TypeError, ValueError):
            raise GogError("unsupported_game", f"invalid GOG product_id: {product_id!r}") from None
        recipe = GOG_RECIPES.get(prod_id)
        if not recipe:
            raise GogError("unsupported_game", f"GOG product {prod_id} has no native Couchmix recipe")

        acct = self.account_store.load(pid)
        if not acct:
            return {
                "product_id": prod_id,
                "canonical_id": f"gog://{prod_id}",
                "recipe": dict(recipe),
                "game": normalize_recipe(recipe, owned=False),
                "download_url": recipe.get("download_url"),
                "filename": f"{recipe['slug']}.zip",
                "size": None,
                "linked": False,
                "free": bool(recipe.get("free", False)),
            }

        details = self._authed_request_json(
            pid,
            "GET",
            f"{self.api_base}/account/gameDetails/{prod_id}.json",
        )
        dl_url, filename, size = self._pick_download_entry(details, recipe)
        return {
            "product_id": prod_id,
            "canonical_id": f"gog://{prod_id}",
            "recipe": dict(recipe),
            "game": normalize_recipe(recipe, owned=True),
            "download_url": dl_url,
            "filename": filename,
            "size": size,
            "linked": True,
            "free": bool(recipe.get("free", False)),
        }


# ─── safe archive & installer extraction for native recipes ───────────────

def _is_zip_symlink(info):
    return stat.S_IFMT(info.external_attr >> 16) == stat.S_IFLNK


def _is_zip_special(info):
    mode_type = stat.S_IFMT(info.external_attr >> 16)
    return mode_type not in (0, stat.S_IFREG, stat.S_IFDIR)


def _validate_zip_relpath(raw_name):
    """Validate and normalize one ZIP member path; raises GogError('unsafe_archive', ...) on any violation."""
    if not isinstance(raw_name, str) or not raw_name:
        raise GogError("unsafe_archive", "ZIP archive contains an empty filename")
    if "\0" in raw_name or "\\" in raw_name:
        raise GogError("unsafe_archive", f"unsafe archive member path: {raw_name!r}")
    if raw_name.startswith("/"):
        raise GogError("unsafe_archive", f"absolute path in archive: {raw_name!r}")
    is_dir = raw_name.endswith("/")
    stripped = raw_name.rstrip("/")
    if not stripped:
        return "", True
    parts = stripped.split("/")
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            raise GogError("unsafe_archive", f"path traversal in archive: {raw_name!r}")
    return "/".join(parts), is_dir


def _open_read_nofollow(path):
    """Open an existing regular file read-only without following symlinks."""
    if os.path.islink(path):
        raise GogError("unsafe_archive", f"refused symlink archive: {path!r}")
    flags = os.O_RDONLY | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise GogError("unsafe_archive", f"refused symlink archive: {path!r}") from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GogError("unsafe_archive", f"refused non-regular archive: {path!r}")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "rb")


def _open_write_nofollow(path, mode=0o644):
    """Open a regular destination file for writing without following symlinks."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, mode)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise GogError("unsafe_archive", f"refused symlink in destination: {path!r}") from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise GogError("unsafe_archive", f"refused non-regular destination: {path!r}")
    except BaseException:
        os.close(fd)
        raise
    return os.fdopen(fd, "wb")


def _detect_inno_setup_exe(archive_path):
    """Return True if `archive_path` starts with Windows PE `MZ` and carries an Inno Setup signature."""
    try:
        with _open_read_nofollow(archive_path) as f:
            head = f.read(4096)
            if len(head) < 2 or head[:2] != b"MZ":
                return False
            if any(marker in head for marker in _INNO_MARKERS):
                return True
            # Scan first 512 KiB and last 64 KiB for Inno Setup markers
            scan_first = head + f.read(512 * 1024 - len(head))
            if any(marker in scan_first for marker in _INNO_MARKERS):
                return True
            f.seek(0, os.SEEK_END)
            total = f.tell()
            if total > 512 * 1024:
                tail_start = max(0, total - 64 * 1024)
                f.seek(tail_start)
                tail = f.read(64 * 1024)
                if any(marker in tail for marker in _INNO_MARKERS):
                    return True
            return False
    except GogError:
        raise
    except OSError:
        return False


def _is_pe_executable(archive_path):
    try:
        with _open_read_nofollow(archive_path) as f:
            return f.read(2) == b"MZ"
    except GogError:
        raise
    except OSError:
        return False


def _check_zip_cd_safe(archive_path, *, max_files=None, max_dir_bytes=None):
    """Bound ZIP central directory size & entry count before zipfile constructs ZipInfo objects.

    Supports both plain `.zip` archives and prefixed makeself/MojoSetup `.sh` installers with an
    appended ZIP archive by validating EOCD offsets and verifying local file header signatures.
    """
    if max_files is None:
        max_files = MAX_EXTRACT_FILES
    if max_dir_bytes is None:
        max_dir_bytes = MAX_ZIP_DIR_BYTES
    try:
        with _open_read_nofollow(archive_path) as f:
            f.seek(0, os.SEEK_END)
            file_size = f.tell()
            f.seek(0)
            try:
                end = zipfile._EndRecData(f)
            except OSError:
                end = None
            if not end:
                raise GogError("bad_archive", "damaged ZIP archive (no central directory)")
            size_cd = end[zipfile._ECD_SIZE]
            offset_cd = end[zipfile._ECD_OFFSET]
            location = end[zipfile._ECD_LOCATION]
            if size_cd > max_dir_bytes:
                raise GogError("archive_too_large", "ZIP central directory exceeds safety limit")
            concat = location - size_cd - offset_cd
            if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
                concat -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
            start = offset_cd + concat
            if concat < 0 or start < 0 or start + size_cd > file_size:
                raise GogError("bad_archive", "damaged ZIP archive (invalid central directory offset)")
            if size_cd == 0:
                f.seek(location)
                if f.read(4) != b"PK\x05\x06":
                    raise GogError("bad_archive", "damaged ZIP archive (bad EOCD magic)")
                return
            f.seek(start)
            count = 0
            pos = 0
            first_local_offset = None
            while pos < size_cd:
                hdr = f.read(46)
                if len(hdr) < 46 or hdr[:4] != b"PK\x01\x02":
                    raise GogError("bad_archive", "damaged ZIP archive (bad central directory header)")
                if first_local_offset is None:
                    first_local_offset = struct.unpack_from("<I", hdr, 42)[0]
                name_len, extra_len, comment_len = struct.unpack_from("<HHH", hdr, 28)
                f.seek(name_len + extra_len + comment_len, os.SEEK_CUR)
                pos += 46 + name_len + extra_len + comment_len
                count += 1
                if count > max_files:
                    raise GogError("archive_too_large", f"ZIP archive exceeds {max_files} entries")
            if first_local_offset is not None and first_local_offset != 0xFFFFFFFF:
                local_pos = first_local_offset + concat
                if local_pos < 0 or local_pos + 4 > file_size:
                    raise GogError("bad_archive", "damaged ZIP archive (invalid local header offset)")
                f.seek(local_pos)
                if f.read(4) != b"PK\x03\x04":
                    raise GogError("bad_archive", "damaged ZIP archive (bad local header magic)")
    except GogError:
        raise
    except OSError as e:
        raise GogError("bad_archive", f"damaged ZIP archive ({e})") from None


def _inspect_zip_safe(archive_path, *, max_bytes=None, max_files=None):
    """Open and validate every ZIP entry upfront (rejecting symlinks, traversal, encryption, zip bombs)."""
    if max_bytes is None:
        max_bytes = MAX_EXTRACT_BYTES
    if max_files is None:
        max_files = MAX_EXTRACT_FILES
    _check_zip_cd_safe(archive_path, max_files=max_files)
    try:
        z = zipfile.ZipFile(archive_path, "r")
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise GogError("bad_archive", f"damaged ZIP archive ({e})") from None

    try:
        infos = z.infolist()
        if len(infos) > max_files:
            raise GogError("archive_too_large", f"ZIP archive exceeds {max_files} entries")
        total_declared = 0
        validated = []
        for info in infos:
            if info.flag_bits & 0x1:
                raise GogError("unsafe_archive", f"encrypted ZIP entry not allowed: {info.filename!r}")
            if _is_zip_symlink(info):
                raise GogError("unsafe_archive", f"symlink entry rejected in archive: {info.filename!r}")
            if _is_zip_special(info):
                raise GogError("unsafe_archive", f"special file entry rejected in archive: {info.filename!r}")
            rel, is_dir = _validate_zip_relpath(info.filename)
            if not is_dir:
                total_declared += max(0, int(info.file_size))
                if total_declared > max_bytes:
                    raise GogError("archive_too_large", "ZIP archive uncompressed size exceeds safety cap")
            validated.append((info, rel, is_dir))
        return z, validated
    except BaseException:
        z.close()
        raise


def _assert_no_symlink_ancestors(base_real, target_path):
    target_abs = os.path.abspath(target_path)
    if os.path.commonpath([base_real, target_abs]) != base_real:
        raise GogError("unsafe_archive", f"destination escaped payload directory: {target_path!r}")
    rel = os.path.relpath(target_abs, base_real)
    cur = base_real
    for part in rel.split(os.sep):
        if part in ("", "."):
            continue
        cur = os.path.join(cur, part)
        if os.path.islink(cur):
            raise GogError("unsafe_archive", f"refused symlink in destination: {cur!r}")


def _detect_mojosetup_prefix(file_rels):
    """Detect GOG Linux MojoSetup archive data prefix (`data/noarch/game/` or `data/noarch/data/`)."""
    for prefix in ("data/noarch/game/", "data/noarch/data/"):
        if any(r.lower().startswith(prefix) for r in file_rels):
            return prefix
    return ""


def _filter_and_map_zip_entries(validated, *, strip_prefix="", only_with_prefix=False, target_subdir=""):
    """Filter validated ZIP entries and return list of `(info, mapped_rel)` for regular files."""
    out = []
    pl = strip_prefix.lower()
    for info, rel, is_dir in validated:
        if not rel or is_dir:
            continue
        mapped = rel
        if strip_prefix:
            if mapped.lower().startswith(pl):
                mapped = mapped[len(strip_prefix):]
            elif only_with_prefix:
                continue
        if not mapped:
            continue
        if target_subdir:
            mapped = f"{target_subdir}/{mapped}"
        out.append((info, mapped))
    return out


def _extract_mapped_zip(z, mapped_entries, dest_dir, *, max_bytes=None):
    if max_bytes is None:
        max_bytes = MAX_EXTRACT_BYTES
    base_real = os.path.realpath(dest_dir)
    extracted = []
    written_total = 0

    for info, mapped in mapped_entries:
        dest_path = os.path.abspath(os.path.join(base_real, *mapped.split("/")))
        _assert_no_symlink_ancestors(base_real, dest_path)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        _assert_no_symlink_ancestors(base_real, dest_path)

        with z.open(info, "r") as src, _open_write_nofollow(dest_path, 0o644) as dst:
            while True:
                chunk = src.read(EXTRACT_CHUNK)
                if not chunk:
                    break
                written_total += len(chunk)
                if written_total > max_bytes:
                    dst.close()
                    try:
                        os.unlink(dest_path)
                    except OSError:
                        pass
                    raise GogError("archive_too_large", "extracted bytes exceeded safety cap (zip bomb rejected)")
                dst.write(chunk)
        extracted.append(mapped)

    return extracted


def _resolve_innoextract_bin(innoextract_bin=None):
    if innoextract_bin is not None:
        cand = str(innoextract_bin).strip()
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
        raise GogError(
            "innoextract_missing",
            "innoextract is required to extract Windows GOG Inno Setup installers",
        )
    env_bin = os.environ.get("COUCHMIX_INNOEXTRACT_BIN")
    if env_bin:
        cand = env_bin.strip()
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
        raise GogError(
            "innoextract_missing",
            "COUCHMIX_INNOEXTRACT_BIN does not point to an executable innoextract binary",
        )
    if os.path.isfile(INNOEXTRACT_DEFAULT_BIN) and os.access(INNOEXTRACT_DEFAULT_BIN, os.X_OK):
        return INNOEXTRACT_DEFAULT_BIN
    found = shutil.which("innoextract")
    if found and os.access(found, os.X_OK):
        return found
    raise GogError(
        "innoextract_missing",
        "innoextract is not installed; install innoextract to extract Windows GOG installers",
    )


def _walk_staging_dir_safe(root_dir, *, max_files, max_bytes):
    """Walk an extracted staging directory without following symlinks; enforce file count and byte caps."""
    root_real = os.path.realpath(root_dir)
    files = []  # list of (abs_path, rel_posix, size)
    total_bytes = 0

    def _scan(cur_dir, rel_prefix):
        nonlocal total_bytes
        with os.scandir(cur_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            if entry.is_symlink():
                raise GogError("unsafe_archive", f"symlink rejected in extracted installer: {entry.name!r}")
            name = entry.name
            if not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
                raise GogError("unsafe_archive", f"unsafe extracted filename: {name!r}")
            rel = f"{rel_prefix}/{name}" if rel_prefix else name
            if entry.is_dir(follow_symlinks=False):
                _scan(entry.path, rel)
            elif entry.is_file(follow_symlinks=False):
                st = entry.stat(follow_symlinks=False)
                if len(files) + 1 > max_files:
                    raise GogError("archive_too_large", f"extracted installer exceeds {max_files} files")
                total_bytes += st.st_size
                if total_bytes > max_bytes:
                    raise GogError("archive_too_large", "extracted installer exceeds safety byte cap")
                abs_p = os.path.realpath(entry.path)
                if os.path.commonpath([root_real, abs_p]) != root_real:
                    raise GogError("unsafe_archive", f"extracted file escaped staging directory: {rel!r}")
                files.append((abs_p, rel, st.st_size))
            else:
                raise GogError("unsafe_archive", f"special file rejected in extracted installer: {rel!r}")

    _scan(root_real, "")
    return files


def _run_innoextract(archive_path, staging_dir, *, innoextract_bin=None, max_files, max_bytes):
    """Run `innoextract --silent --output-dir <staging_dir> <archive_path>` and return safe staged file list."""
    bin_path = _resolve_innoextract_bin(innoextract_bin)
    cmd = [bin_path, "--silent", "--output-dir", staging_dir, str(archive_path)]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=INNOEXTRACT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GogError("extract_failed", "innoextract timed out extracting Windows GOG installer") from None
    except OSError as e:
        raise GogError("extract_failed", redact(f"failed to run innoextract ({e})")) from None

    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
        raise GogError("extract_failed", redact(f"innoextract failed: {err_msg}"))

    # GOG Inno Setup installers normally place game content under `<staging>/app/`
    app_subdir = os.path.join(staging_dir, "app")
    if not os.path.islink(app_subdir) and os.path.isdir(app_subdir):
        app_files = _walk_staging_dir_safe(app_subdir, max_files=max_files, max_bytes=max_bytes)
        if app_files:
            return app_files
    all_files = _walk_staging_dir_safe(staging_dir, max_files=max_files, max_bytes=max_bytes)
    if not all_files:
        raise GogError("bad_archive", "innoextract produced no game files")
    return all_files


def _copy_staged_files_to_dest(staged_files, dest_dir, *, target_subdir="", max_bytes=None):
    if max_bytes is None:
        max_bytes = MAX_EXTRACT_BYTES
    base_real = os.path.realpath(dest_dir)
    extracted = []
    written_total = 0

    for abs_src, rel, _size in staged_files:
        mapped = f"{target_subdir}/{rel}" if target_subdir else rel
        dest_path = os.path.abspath(os.path.join(base_real, *mapped.split("/")))
        _assert_no_symlink_ancestors(base_real, dest_path)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        _assert_no_symlink_ancestors(base_real, dest_path)
        with _open_read_nofollow(abs_src) as src, _open_write_nofollow(dest_path, 0o644) as dst:
            while True:
                chunk = src.read(EXTRACT_CHUNK)
                if not chunk:
                    break
                written_total += len(chunk)
                if written_total > max_bytes:
                    dst.close()
                    try:
                        os.unlink(dest_path)
                    except OSError:
                        pass
                    raise GogError("archive_too_large", "extracted bytes exceeded safety cap")
                dst.write(chunk)
        extracted.append(mapped)

    return extracted


def _pack_dosz_from_zip(z, mapped_entries, dosz_path, *, max_bytes):
    tmp_dosz = f"{dosz_path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    members = []
    total_written = 0
    try:
        with _open_write_nofollow(tmp_dosz, 0o644) as tmp_f:
            with zipfile.ZipFile(tmp_f, "w", compression=zipfile.ZIP_DEFLATED) as out_z:
                for info, mapped in mapped_entries:
                    use_zip64 = info.file_size >= (1 << 31) - 1
                    with z.open(info, "r") as src, out_z.open(mapped, "w", force_zip64=use_zip64) as dst:
                        while True:
                            chunk = src.read(EXTRACT_CHUNK)
                            if not chunk:
                                break
                            total_written += len(chunk)
                            if total_written > max_bytes:
                                raise GogError(
                                    "archive_too_large",
                                    "DOSBox archive uncompressed size exceeded safety cap",
                                )
                            dst.write(chunk)
                    members.append(mapped)
        os.replace(tmp_dosz, dosz_path)
    except BaseException:
        try:
            os.unlink(tmp_dosz)
        except OSError:
            pass
        raise
    return members


def _pack_dosz_from_staged(staged_files, dosz_path, *, max_bytes):
    tmp_dosz = f"{dosz_path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    members = []
    total_written = 0
    try:
        with _open_write_nofollow(tmp_dosz, 0o644) as tmp_f:
            with zipfile.ZipFile(tmp_f, "w", compression=zipfile.ZIP_DEFLATED) as out_z:
                for abs_src, rel, size in staged_files:
                    use_zip64 = size >= (1 << 31) - 1
                    with _open_read_nofollow(abs_src) as src, out_z.open(rel, "w", force_zip64=use_zip64) as dst:
                        while True:
                            chunk = src.read(EXTRACT_CHUNK)
                            if not chunk:
                                break
                            total_written += len(chunk)
                            if total_written > max_bytes:
                                raise GogError(
                                    "archive_too_large",
                                    "DOSBox archive uncompressed size exceeded safety cap",
                                )
                            dst.write(chunk)
                    members.append(rel)
        os.replace(tmp_dosz, dosz_path)
    except BaseException:
        try:
            os.unlink(tmp_dosz)
        except OSError:
            pass
        raise
    return members


def _resolve_recipe(recipe):
    if isinstance(recipe, int) and not isinstance(recipe, bool):
        if recipe not in GOG_RECIPES:
            raise GogError("unsupported_game", f"unknown GOG recipe id: {recipe}")
        return GOG_RECIPES[recipe]
    if isinstance(recipe, dict) and recipe.get("recipe_kind"):
        return recipe
    raise GogError("bad_recipe", "invalid GOG recipe specification")


def _safe_slug(raw):
    slug = str(raw or "").strip().lower()
    if not _SAFE_SLUG_RE.fullmatch(slug) or ".." in slug:
        raise GogError("bad_recipe", f"invalid recipe slug: {raw!r}")
    return slug


def extract_gog_recipe_payload(
    archive_path,
    recipe,
    dest_payload_dir,
    *,
    max_bytes=None,
    max_files=None,
    innoextract_bin=None,
):
    """Safely extract a GOG archive/installer into `dest_payload_dir` according to its native ARM64 recipe.

    Supported formats:
      - Plain `.zip` archives (strips `data/noarch/game/` if present).
      - Linux makeself / MojoSetup `.sh` installers (embedded ZIP, strips `data/noarch/game/`).
      - Windows Inno Setup `.exe` installers (extracted via `innoextract --silent --output-dir`).
      - Refuses raw `.exe` binaries without Inno Setup extraction and unrecognized formats.

    Recipe kinds:
      - `scummvm`: unpacks data files and writes `<dest_payload_dir>/<slug>.scummvm` with `scummvm_id`.
      - `dosbox`: validates and streams into a clean `<dest_payload_dir>/<slug>.dosz` archive.
      - `portmaster_bridge`: unpacks game assets and validates with `portmaster.check_byod_assets`.
    """
    if max_bytes is None:
        max_bytes = MAX_EXTRACT_BYTES
    if max_files is None:
        max_files = MAX_EXTRACT_FILES
    rec = _resolve_recipe(recipe)
    kind = str(rec.get("recipe_kind") or "").strip().lower()
    if kind not in ("scummvm", "dosbox", "portmaster_bridge"):
        raise GogError("bad_recipe", f"unsupported recipe_kind: {kind!r}")

    if not isinstance(archive_path, (str, os.PathLike)):
        raise GogError("not_found", f"archive not found: {archive_path!r}")
    if os.path.islink(archive_path):
        raise GogError("unsafe_archive", f"refused symlink archive: {archive_path!r}")
    if not os.path.isfile(archive_path):
        raise GogError("not_found", f"archive not found: {archive_path!r}")
    if not isinstance(dest_payload_dir, str) or not dest_payload_dir or os.path.islink(dest_payload_dir):
        raise GogError("bad_dest", f"invalid destination directory: {dest_payload_dir!r}")

    os.makedirs(dest_payload_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_payload_dir)

    is_inno = _detect_inno_setup_exe(archive_path)
    is_zip = False if is_inno else zipfile.is_zipfile(archive_path)
    if not is_inno and not is_zip:
        if _is_pe_executable(archive_path):
            raise GogError(
                "unsupported_installer",
                "Windows executable is not a supported Inno Setup installer or ZIP archive",
            )
        raise GogError(
            "bad_archive",
            "unrecognized GOG archive/installer format (expected .zip, MojoSetup .sh, or Inno Setup .exe)",
        )

    # ── ScummVM recipe ──
    if kind == "scummvm":
        slug = _safe_slug(rec.get("slug"))
        scummvm_id = str(rec.get("scummvm_id") or "").strip()
        if not scummvm_id or not re.fullmatch(r"[A-Za-z0-9:_-]{1,64}", scummvm_id):
            raise GogError("bad_recipe", f"invalid scummvm_id: {scummvm_id!r}")

        if is_inno:
            staging_dir = tempfile.mkdtemp(prefix="cm-gog-inno-")
            try:
                staged_files = _run_innoextract(
                    archive_path,
                    staging_dir,
                    innoextract_bin=innoextract_bin,
                    max_files=max_files,
                    max_bytes=max_bytes,
                )
                files = _copy_staged_files_to_dest(staged_files, dest_payload_dir, max_bytes=max_bytes)
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)
        else:
            z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
            try:
                file_rels = [rel for (_info, rel, is_dir) in validated if rel and not is_dir]
                mojo_prefix = _detect_mojosetup_prefix(file_rels)
                mapped = _filter_and_map_zip_entries(
                    validated,
                    strip_prefix=mojo_prefix,
                    only_with_prefix=bool(mojo_prefix),
                )
                files = _extract_mapped_zip(z, mapped, dest_payload_dir, max_bytes=max_bytes)
            finally:
                z.close()

        marker_name = f"{slug}.scummvm"
        marker_path = os.path.abspath(os.path.join(dest_real, marker_name))
        _assert_no_symlink_ancestors(dest_real, marker_path)
        with _open_write_nofollow(marker_path, 0o644) as f:
            f.write(f"{scummvm_id}\n".encode("utf-8"))

        return {
            "ok": True,
            "recipe_kind": "scummvm",
            "payload": f"payload/{marker_name}",
            "scummvm_id": scummvm_id,
            "files": files,
        }

    # ── DOSBox-Pure recipe ──
    if kind == "dosbox":
        slug = _safe_slug(rec.get("slug"))
        dosz_name = f"{slug}.dosz"
        dosz_path = os.path.abspath(os.path.join(dest_real, dosz_name))
        _assert_no_symlink_ancestors(dest_real, dosz_path)

        if is_inno:
            staging_dir = tempfile.mkdtemp(prefix="cm-gog-inno-")
            try:
                staged_files = _run_innoextract(
                    archive_path,
                    staging_dir,
                    innoextract_bin=innoextract_bin,
                    max_files=max_files,
                    max_bytes=max_bytes,
                )
                members = _pack_dosz_from_staged(staged_files, dosz_path, max_bytes=max_bytes)
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)
        else:
            z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
            try:
                file_rels = [rel for (_info, rel, is_dir) in validated if rel and not is_dir]
                mojo_prefix = _detect_mojosetup_prefix(file_rels)
                mapped = _filter_and_map_zip_entries(
                    validated,
                    strip_prefix=mojo_prefix,
                    only_with_prefix=bool(mojo_prefix),
                )
                members = _pack_dosz_from_zip(z, mapped, dosz_path, max_bytes=max_bytes)
            finally:
                z.close()

        return {
            "ok": True,
            "recipe_kind": "dosbox",
            "payload": f"payload/{dosz_name}",
            "files": members,
        }

    # ── PortMaster BYOD Asset Bridge recipe ──
    target_port_slug = str(rec.get("target_port_slug") or "").strip()
    required_files = list(rec.get("required_files") or ())
    if not required_files and target_port_slug:
        required_files = list(portmaster._SEED_BYOD_FILES.get(target_port_slug, ()))

    asset_prefix = str(rec.get("asset_dest_prefix") or "").strip().strip("/")
    if not asset_prefix and required_files and "/" in required_files[0]:
        asset_prefix = required_files[0].split("/", 1)[0]

    if is_inno:
        staging_dir = tempfile.mkdtemp(prefix="cm-gog-inno-")
        try:
            staged_files = _run_innoextract(
                archive_path,
                staging_dir,
                innoextract_bin=innoextract_bin,
                max_files=max_files,
                max_bytes=max_bytes,
            )
            file_rels = [rel for (_abs, rel, _sz) in staged_files]
            target_subdir = ""
            if asset_prefix and not any(r.lower().startswith(f"{asset_prefix.lower()}/") for r in file_rels):
                target_subdir = asset_prefix
            bridged_files = _copy_staged_files_to_dest(
                staged_files,
                dest_payload_dir,
                target_subdir=target_subdir,
                max_bytes=max_bytes,
            )
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)
    else:
        z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
        try:
            file_rels = [rel for (_info, rel, is_dir) in validated if rel and not is_dir]
            mojo_prefix = _detect_mojosetup_prefix(file_rels)
            effective_rels = [
                r[len(mojo_prefix):]
                for r in file_rels
                if not mojo_prefix or r.lower().startswith(mojo_prefix)
            ]
            target_subdir = ""
            if asset_prefix and not any(r.lower().startswith(f"{asset_prefix.lower()}/") for r in effective_rels):
                target_subdir = asset_prefix
            mapped = _filter_and_map_zip_entries(
                validated,
                strip_prefix=mojo_prefix,
                only_with_prefix=bool(mojo_prefix),
                target_subdir=target_subdir,
            )
            bridged_files = _extract_mapped_zip(z, mapped, dest_payload_dir, max_bytes=max_bytes)
        finally:
            z.close()

    check = portmaster.check_byod_assets(dest_payload_dir, required_files)
    return {
        "ok": True,
        "recipe_kind": "portmaster_bridge",
        "target_port_slug": target_port_slug or None,
        "bridged_files": bridged_files,
        "present_files": check["present"],
        "missing_files": check["missing"],
        "ready": check["ready"],
    }
