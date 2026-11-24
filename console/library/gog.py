"""GOG.com OAuth client, per-profile token store, curated native ARM64 recipes, and safe payload extractor.

Implements Milestone 024 (`docs/MILESTONE_024.md`, Section 4):
  - Pure Python standard library only.
  - Strictly native ARM64 recipes ONLY (ScummVM, DOSBox-Pure, PortMaster BYOD asset bridge) —
    never Wine, Box64, or unsupported Windows-only GOG installers.
  - Per-profile `0600` credential store at `<accounts_root>/<profile_id>/gog.json` strictly outside
    `saves/`, with full token/secret/signed-URL redaction.
  - Safe archive extraction rejecting symlinks, path traversal (`..`), absolute paths, encrypted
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
DEFAULT_REDIRECT_URI = "https://embed.gog.com/on_login_success?origin=client"

OWNED_TTL_S = 5 * 60
MAX_RESPONSE_BYTES = 8 * (1 << 20)
MAX_EXTRACT_FILES = 10_000
MAX_EXTRACT_BYTES = 4 * (1 << 30)  # 4 GiB cap
MAX_ZIP_DIR_BYTES = 16 * (1 << 20)  # 16 MiB central directory cap
EXTRACT_CHUNK = 64 * 1024

_PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")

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


# ─── curated native ARM64 recipes (NO Wine / Box64) ──────────────────────

GOG_RECIPES = {
    # ── ScummVM (7 recipes) ──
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
        "cover_url": "https://images.gog-statics.com/beneath-a-steel-sky.jpg",
        "page_url": "https://www.gog.com/en/game/beneath_a_steel_sky",
        "players": 1,
        "free": True,
    },
    1207658719: {
        "product_id": 1207658719,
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
        "cover_url": "https://images.gog-statics.com/flight-of-the-amazon-queen.jpg",
        "page_url": "https://www.gog.com/en/game/flight_of_the_amazon_queen",
        "players": 1,
        "free": True,
    },
    1424861753: {
        "product_id": 1424861753,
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
        "cover_url": "https://images.gog-statics.com/secret-of-monkey-island.jpg",
        "page_url": "https://www.gog.com/en/game/the_secret_of_monkey_island_special_edition",
        "players": 1,
        "free": False,
    },
    1445516929: {
        "product_id": 1445516929,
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
        "cover_url": "https://images.gog-statics.com/day-of-the-tentacle.jpg",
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
        "cover_url": "https://images.gog-statics.com/grim-fandango.jpg",
        "page_url": "https://www.gog.com/en/game/grim_fandango_remastered",
        "players": 1,
        "free": False,
    },
    1207658691: {
        "product_id": 1207658691,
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
        "cover_url": "https://images.gog-statics.com/broken-sword-dc.jpg",
        "page_url": "https://www.gog.com/en/game/broken_sword_directors_cut",
        "players": 1,
        "free": False,
    },
    1424795838: {
        "product_id": 1424795838,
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
        "cover_url": "https://images.gog-statics.com/sam-and-max-hit-the-road.jpg",
        "page_url": "https://www.gog.com/en/game/sam_max_hit_the_road",
        "players": 1,
        "free": False,
    },
    # ── DOSBox-Pure (5 recipes) ──
    1207658924: {
        "product_id": 1207658924,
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
        "cover_url": "https://images.gog-statics.com/tyrian-2000.jpg",
        "page_url": "https://www.gog.com/en/game/tyrian_2000",
        "players": 2,
        "free": True,
    },
    1435827232: {
        "product_id": 1435827232,
        "slug": "doom-classic",
        "title": "DOOM Classic",
        "creator": "id Software",
        "description": "Iconic 1993 first-person shooter running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": "https://images.gog-statics.com/doom-classic.jpg",
        "page_url": "https://www.gog.com/en/game/doom_1993",
        "players": 1,
        "free": False,
    },
    1435828198: {
        "product_id": 1435828198,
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
        "cover_url": "https://images.gog-statics.com/quake.jpg",
        "page_url": "https://www.gog.com/en/game/quake_the_offering",
        "players": 1,
        "free": False,
    },
    1424803582: {
        "product_id": 1424803582,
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
        "cover_url": "https://images.gog-statics.com/jazz-jackrabbit.jpg",
        "page_url": "https://www.gog.com/en/game/jazz_jackrabbit_collection",
        "players": 1,
        "free": False,
    },
    1207658976: {
        "product_id": 1207658976,
        "slug": "simcity-2000",
        "title": "SimCity 2000",
        "creator": "Maxis",
        "description": "Timeless isometric city-building simulation running natively via DOSBox-Pure.",
        "recipe_kind": "dosbox",
        "scummvm_id": None,
        "target_port_slug": None,
        "runtime": "couchmix-libretro",
        "adapter": "libretro-dosbox",
        "runtime_label": "DOS",
        "cover_url": "https://images.gog-statics.com/simcity-2000.jpg",
        "page_url": "https://www.gog.com/en/game/simcity_2000_special_edition",
        "players": 1,
        "free": False,
    },
    # ── PortMaster Native ARM64 Asset Bridge (4 recipes) ──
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
        "cover_url": "https://images.gog-statics.com/stardew-valley.jpg",
        "page_url": "https://www.gog.com/en/game/stardew_valley",
        "players": 1,
        "free": False,
    },
    1349000904: {
        "product_id": 1349000904,
        "slug": "celeste",
        "title": "Celeste",
        "creator": "Maddy Makes Games",
        "description": "Precision mountain-climbing platformer bridged to native ARM64 PortMaster runtime.",
        "recipe_kind": "portmaster_bridge",
        "scummvm_id": None,
        "target_port_slug": "celeste",
        "asset_dest_prefix": "gamedata",
        "required_files": [
            "gamedata/Celeste.exe",
            "gamedata/Content/Graphics/Atlases/Gameplay.meta",
        ],
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster Bridge",
        "cover_url": "https://images.gog-statics.com/celeste.jpg",
        "page_url": "https://www.gog.com/en/game/celeste",
        "players": 1,
        "free": False,
    },
    1427907200: {
        "product_id": 1427907200,
        "slug": "shovel-knight",
        "title": "Shovel Knight: Treasure Trove",
        "creator": "Yacht Club Games",
        "description": "Sweeping 8-bit action-adventure platformer bridged to native ARM64 PortMaster runtime.",
        "recipe_kind": "portmaster_bridge",
        "scummvm_id": None,
        "target_port_slug": "shovelknight",
        "asset_dest_prefix": "gamedata",
        "required_files": [
            "gamedata/data/pak/global.pak",
        ],
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster Bridge",
        "cover_url": "https://images.gog-statics.com/shovel-knight.jpg",
        "page_url": "https://www.gog.com/en/game/shovel_knight",
        "players": 2,
        "free": False,
    },
    1425144979: {
        "product_id": 1425144979,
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
        "cover_url": "https://images.gog-statics.com/undertale.jpg",
        "page_url": "https://www.gog.com/en/game/undertale",
        "players": 1,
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
        "cover_url": recipe["cover_url"],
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
        self.client_secret = client_secret if client_secret is not None else (os.environ.get("COUCHMIX_GOG_CLIENT_SECRET") or "")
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

    # ── OAuth flow ──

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
        """Exchange an OAuth authorization code for tokens and persist 0600 credentials."""
        pid = _validate_profile_id(profile_id)
        auth_code = str(code or "").strip()
        if not auth_code:
            raise GogError("bad_code", "GOG authorization code is required")

        with self._lock:
            sess = self._pending_auth.get(pid)
        if sess is not None:
            if time.time() > float(sess.get("expires_at") or 0):
                with self._lock:
                    self._pending_auth.pop(pid, None)
                raise GogError("auth_expired", "GOG sign-in session expired; start again")
            if state is not None and state != sess.get("oauth_state"):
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

        When linked, queries `/user/data/games` (TTL-cached) and filters STRICTLY to owned
        product IDs present in `GOG_RECIPES` (never surfacing non-native Windows-only games).
        When unlinked (or offline with no cached owned list), returns curated freeware classics
        when `include_freeware` is True.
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
                body = self._request_json("GET", f"{self.api_base}/user/data/games", token=acct["access_token"])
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

    def _pick_download_entry(self, details, recipe):
        """Extract `(download_url, filename, size)` from GOG gameDetails JSON."""
        if not isinstance(details, dict):
            return None, f"{recipe['slug']}.zip", None

        # Direct/simplified format
        if isinstance(details.get("download_url"), str) and details["download_url"].strip():
            url = details["download_url"].strip()
            if url.startswith("/"):
                url = f"{self.api_base}{url}"
            fname = str(details.get("filename") or f"{recipe['slug']}.zip")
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

        # Prefer Linux archives for PortMaster bridges; otherwise Linux/Windows equally
        prefer = ("linux", "windows", "mac") if recipe["recipe_kind"] == "portmaster_bridge" else ("linux", "windows", "")

        def _rank(item):
            plat, _node, _url = item
            try:
                return prefer.index(plat)
            except ValueError:
                return len(prefer)

        candidates.sort(key=_rank)
        _, chosen, raw_url = candidates[0]
        dl_url = f"{self.api_base}{raw_url}" if raw_url.startswith("/") else raw_url
        fname = str(chosen.get("name") or chosen.get("filename") or f"{recipe['slug']}.zip")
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

        details = self._request_json(
            "GET",
            f"{self.api_base}/account/gameDetails/{prod_id}.json",
            token=acct["access_token"],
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


# ─── safe archive extraction for native recipes ───────────────────────────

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


def _copy_file_nofollow(src_path, dest_path, max_bytes):
    """Stream-copy a single regular file without following symlinks, enforcing max_bytes."""
    written = 0
    with _open_read_nofollow(src_path) as src, _open_write_nofollow(dest_path, 0o644) as dst:
        while True:
            chunk = src.read(EXTRACT_CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                dst.close()
                try:
                    os.unlink(dest_path)
                except OSError:
                    pass
                raise GogError("archive_too_large", "payload file exceeds safety cap")
            dst.write(chunk)


def _check_zip_cd_safe(archive_path, *, max_files=None, max_dir_bytes=None):
    """Bound ZIP central directory size & entry count before zipfile constructs ZipInfo objects."""
    if max_files is None:
        max_files = MAX_EXTRACT_FILES
    if max_dir_bytes is None:
        max_dir_bytes = MAX_ZIP_DIR_BYTES
    try:
        with _open_read_nofollow(archive_path) as f:
            head = f.read(4)
            if head not in (b"PK\x03\x04", b"PK\x05\x06"):
                raise GogError("bad_archive", "damaged ZIP archive (bad magic)")
            try:
                end = zipfile._EndRecData(f)
            except OSError:
                end = None
            if not end:
                raise GogError("bad_archive", "damaged ZIP archive (no central directory)")
            size_cd = end[zipfile._ECD_SIZE]
            if size_cd > max_dir_bytes:
                raise GogError("archive_too_large", "ZIP central directory exceeds safety limit")
            if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
                start = end[zipfile._ECD_OFFSET]
            else:
                start = end[zipfile._ECD_LOCATION] - size_cd
            if start < 0:
                raise GogError("bad_archive", "damaged ZIP archive (invalid central directory offset)")
            f.seek(start)
            count = 0
            pos = 0
            while pos < size_cd:
                hdr = f.read(46)
                if len(hdr) < 46 or hdr[:4] != b"PK\x01\x02":
                    raise GogError("bad_archive", "damaged ZIP archive (bad central directory header)")
                name_len, extra_len, comment_len = struct.unpack_from("<HHH", hdr, 28)
                f.seek(name_len + extra_len + comment_len, os.SEEK_CUR)
                pos += 46 + name_len + extra_len + comment_len
                count += 1
                if count > max_files:
                    raise GogError("archive_too_large", f"ZIP archive exceeds {max_files} entries")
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


def _extract_validated_zip(z, validated, dest_dir, *, strip_prefix="", target_subdir="", max_bytes=None):
    if max_bytes is None:
        max_bytes = MAX_EXTRACT_BYTES
    base_real = os.path.realpath(dest_dir)
    extracted = []
    written_total = 0

    for info, rel, is_dir in validated:
        if not rel or is_dir:
            continue
        mapped = rel
        if strip_prefix and mapped.lower().startswith(strip_prefix.lower()):
            mapped = mapped[len(strip_prefix):]
        if not mapped:
            continue
        if target_subdir:
            mapped = f"{target_subdir}/{mapped}"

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
):
    """Safely extract a GOG archive into `dest_payload_dir` according to its native ARM64 recipe.

    - `scummvm`: unpacks data files and writes `<dest_payload_dir>/<slug>.scummvm` with `scummvm_id`.
    - `dosbox`: validates and stages a clean `<dest_payload_dir>/<slug>.dosz` archive.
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
    is_zip = zipfile.is_zipfile(archive_path)

    # ── ScummVM recipe ──
    if kind == "scummvm":
        slug = _safe_slug(rec.get("slug"))
        scummvm_id = str(rec.get("scummvm_id") or "").strip()
        if not scummvm_id or not re.fullmatch(r"[A-Za-z0-9:_-]{1,64}", scummvm_id):
            raise GogError("bad_recipe", f"invalid scummvm_id: {scummvm_id!r}")

        if is_zip:
            z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
            try:
                files = _extract_validated_zip(z, validated, dest_payload_dir, max_bytes=max_bytes)
            finally:
                z.close()
        else:
            file_size = os.path.getsize(archive_path)
            if file_size > max_bytes:
                raise GogError("archive_too_large", "payload file exceeds safety cap")
            base_name = os.path.basename(str(archive_path))
            if not base_name or base_name in (".", "..") or "/" in base_name or "\\" in base_name:
                raise GogError("unsafe_archive", f"unsafe source filename: {base_name!r}")
            dest_path = os.path.abspath(os.path.join(dest_real, base_name))
            _assert_no_symlink_ancestors(dest_real, dest_path)
            _copy_file_nofollow(archive_path, dest_path, max_bytes)
            files = [base_name]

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
        tmp_dosz = f"{dosz_path}.tmp-{os.getpid()}-{secrets.token_hex(4)}"

        members = []
        total_written = 0
        try:
            if is_zip:
                z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
                try:
                    with _open_write_nofollow(tmp_dosz, 0o644) as tmp_f:
                        with zipfile.ZipFile(tmp_f, "w", compression=zipfile.ZIP_DEFLATED) as out_z:
                            for info, rel, is_dir in validated:
                                if not rel or is_dir:
                                    continue
                                use_zip64 = info.file_size >= (1 << 31) - 1
                                with z.open(info, "r") as src, out_z.open(rel, "w", force_zip64=use_zip64) as dst:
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
                finally:
                    z.close()
            else:
                file_size = os.path.getsize(archive_path)
                if file_size > max_bytes:
                    raise GogError("archive_too_large", "DOSBox payload exceeds safety cap")
                base_name = os.path.basename(str(archive_path))
                if not base_name or base_name in (".", ".."):
                    raise GogError("unsafe_archive", f"unsafe source filename: {base_name!r}")
                use_zip64 = file_size >= (1 << 31) - 1
                with _open_write_nofollow(tmp_dosz, 0o644) as tmp_f:
                    with zipfile.ZipFile(tmp_f, "w", compression=zipfile.ZIP_DEFLATED) as out_z:
                        with _open_read_nofollow(archive_path) as src, out_z.open(
                            base_name, "w", force_zip64=use_zip64
                        ) as dst:
                            while True:
                                chunk = src.read(EXTRACT_CHUNK)
                                if not chunk:
                                    break
                                total_written += len(chunk)
                                if total_written > max_bytes:
                                    raise GogError("archive_too_large", "DOSBox payload exceeds safety cap")
                                dst.write(chunk)
                members.append(base_name)
            os.replace(tmp_dosz, dosz_path)
        except BaseException:
            try:
                os.unlink(tmp_dosz)
            except OSError:
                pass
            raise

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

    if is_zip:
        z, validated = _inspect_zip_safe(archive_path, max_bytes=max_bytes, max_files=max_files)
        try:
            file_rels = [rel for (_info, rel, is_dir) in validated if rel and not is_dir]
            strip_prefix = ""
            target_subdir = ""
            if asset_prefix:
                has_prefix = any(r.lower().startswith(f"{asset_prefix.lower()}/") for r in file_rels)
                if not has_prefix:
                    # Common GOG Linux installer archive wrapper: data/noarch/game/...
                    if file_rels and all(r.lower().startswith("data/noarch/game/") for r in file_rels):
                        strip_prefix = "data/noarch/game/"
                    target_subdir = asset_prefix
            bridged_files = _extract_validated_zip(
                z,
                validated,
                dest_payload_dir,
                strip_prefix=strip_prefix,
                target_subdir=target_subdir,
                max_bytes=max_bytes,
            )
        finally:
            z.close()
    else:
        file_size = os.path.getsize(archive_path)
        if file_size > max_bytes:
            raise GogError("archive_too_large", "asset file exceeds safety cap")
        base_name = os.path.basename(str(archive_path))
        if not base_name or base_name in (".", "..") or "/" in base_name or "\\" in base_name:
            raise GogError("unsafe_archive", f"unsafe source filename: {base_name!r}")
        rel_dest = f"{asset_prefix}/{base_name}" if asset_prefix else base_name
        dest_path = os.path.abspath(os.path.join(dest_real, *rel_dest.split("/")))
        _assert_no_symlink_ancestors(dest_real, dest_path)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        _assert_no_symlink_ancestors(dest_real, dest_path)
        _copy_file_nofollow(archive_path, dest_path, max_bytes)
        bridged_files = [rel_dest]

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
