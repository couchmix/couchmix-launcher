"""Homebrew Hub (hh3.gbdev.io) catalog client for GB / GBC / GBA homebrew.

Implements Milestone 023 Wave 1.1 (docs/MILESTONE_023.md):
  - Pure Python standard library only.
  - Queries https://hh3.gbdev.io/api for Game Boy, Game Boy Color, and
    Game Boy Advance homebrew titles with 15-minute TTL caching.
  - Builds real static asset URLs at
    https://hh3.gbdev.io/static/{basepath}/entries/{slug}/{path}.
  - Enforces HTTP/HTTPS safety, response size caps, and content-type checks.
  - Falls back cleanly to a curated offline seed catalog of live-verified
    hh3.gbdev.io entries when offline or when the upstream API is unavailable.
"""

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from library import fetch as fetch_mod
from library import urls
from library.itch import MetadataCache

API_BASE_DEFAULT = "https://hh3.gbdev.io/api"
STATIC_BASE_DEFAULT = "https://hh3.gbdev.io/static"
WEB_BASE_DEFAULT = "https://hh.gbdev.io"
USER_AGENT = "Couchmix-console/0.5 (+homebrew-hub)"
CACHE_TTL_S = 15 * 60
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BASEPATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")

_PLATFORMS = {
    "gb": ("libretro-gb", "GB", ".gb"),
    "dmg": ("libretro-gb", "GB", ".gb"),
    "gbc": ("libretro-gbc", "GBC", ".gbc"),
    "cgb": ("libretro-gbc", "GBC", ".gbc"),
    "gba": ("libretro-gba", "GBA", ".gba"),
    "agb": ("libretro-gba", "GBA", ".gba"),
}

_ALLOWED_CONTENT_TYPES = (
    "application/json",
    "text/plain",
    "application/octet-stream",
)


def _safe_http_url(raw):
    if not isinstance(raw, str):
        return None
    u = raw.strip()
    if not u.startswith(("http://", "https://")):
        return None
    try:
        parsed = urllib.parse.urlsplit(u)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return u


def _clean_slug(raw, *, strict=False):
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    if ".." in s:
        return None
    if _SLUG_RE.fullmatch(s):
        return s
    if strict:
        return None
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", s).strip("-.")
    if cleaned and ".." not in cleaned and _SLUG_RE.fullmatch(cleaned):
        return cleaned
    return None


def _clean_basepath(raw, platform):
    if isinstance(raw, str):
        bp = raw.strip().strip("/")
        if bp and ".." not in bp and _BASEPATH_RE.fullmatch(bp):
            return bp
    return "database-gba" if platform == "gba" else "database-gb"


def _clean_relpath(raw):
    """Sanitize a relative static asset path while preserving safe subdirectories."""
    if not isinstance(raw, str):
        return None
    norm = raw.strip().replace("\\", "/")
    if not norm or "\0" in norm or norm.startswith("/") or norm.endswith("/"):
        return None
    parts = norm.split("/")
    cleaned_parts = []
    for part in parts:
        p = part.strip()
        if not p or p in (".", "..") or ".." in p or p.startswith("."):
            return None
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in p):
            return None
        cleaned_parts.append(p)
    return "/".join(cleaned_parts) if cleaned_parts else None


def _quote_relpath(relpath):
    return "/".join(urllib.parse.quote(seg, safe="") for seg in relpath.split("/"))


def _clean_filename(raw, fallback_slug, default_ext):
    if isinstance(raw, str) and raw.strip():
        base = os.path.basename(raw.strip().replace("\\", "/"))
        base = _SAFE_FILENAME_RE.sub("_", base).strip(" .")
        if base and not base.startswith(".") and ".." not in base:
            return base
    return f"{fallback_slug}{default_ext}"


def _norm_platform(raw, filename=""):
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in _PLATFORMS:
            norm_key = {"dmg": "gb", "cgb": "gbc", "agb": "gba"}.get(key, key)
            return norm_key, _PLATFORMS[key]
    low = str(filename or "").lower()
    if low.endswith(".gba"):
        return "gba", _PLATFORMS["gba"]
    if low.endswith(".gbc"):
        return "gbc", _PLATFORMS["gbc"]
    if low.endswith(".gb"):
        return "gb", _PLATFORMS["gb"]
    return None, None


def _pick_rom_filename(entry, default_ext):
    files = entry.get("files")
    if isinstance(files, list):
        # Prefer default playable ROM file
        for prefer_default in (True, False):
            for f in files:
                if not isinstance(f, dict):
                    continue
                if prefer_default and not f.get("default"):
                    continue
                fn = f.get("filename") or f.get("name")
                if isinstance(fn, str) and fn.lower().endswith((".gb", ".gbc", ".gba", ".zip")):
                    return fn.strip()
    for key in ("rom", "filename", "file"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return f"game{default_ext}"


def _extract_creator_name(obj):
    if isinstance(obj, str):
        s = obj.strip()
        return s or None
    if isinstance(obj, dict):
        for k in ("name", "display_name", "username", "title", "handle", "slug", "id"):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None


def _pick_creator(entry):
    for key in ("developer", "developers", "creator", "author"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            name = _extract_creator_name(val)
            if name:
                return name
        if isinstance(val, list):
            parts = []
            seen = set()
            for item in val:
                name = _extract_creator_name(item)
                if name and name.casefold() not in seen:
                    seen.add(name.casefold())
                    parts.append(name)
            if parts:
                return ", ".join(parts)
    return "Homebrew Community"


def _pick_tags(entry, platform):
    raw = entry.get("tags")
    out = []
    seen = set()
    if isinstance(raw, list):
        for t in raw:
            name = t.get("name") if isinstance(t, dict) else t
            if isinstance(name, str):
                s = urls.display_text(name, 32).lower()
                if s and s not in seen:
                    seen.add(s)
                    out.append(s)
    if platform and platform not in seen:
        out.append(platform)
    return out[:12]


def _normalize_entry(entry, web_base=WEB_BASE_DEFAULT, static_base=STATIC_BASE_DEFAULT):
    if not isinstance(entry, dict):
        return None
    slug = _clean_slug(entry.get("slug") or entry.get("item_id") or entry.get("id"))
    if not slug:
        return None
    rom_raw = _pick_rom_filename(entry, "")
    platform, pinfo = _norm_platform(entry.get("platform"), rom_raw)
    if not platform or not pinfo:
        return None
    adapter, runtime_label, default_ext = pinfo
    filename = _clean_filename(rom_raw, slug, default_ext)
    if not filename.lower().endswith((".gb", ".gbc", ".gba", ".zip")):
        filename = f"{slug}{default_ext}"

    basepath = _clean_basepath(entry.get("basepath"), platform)
    wb = web_base.rstrip("/")
    sb = static_base.rstrip("/")
    page_url = _safe_http_url(entry.get("page_url")) or f"{wb}/game/{urllib.parse.quote(slug, safe='')}"

    download_url = _safe_http_url(entry.get("download_url"))
    if not download_url:
        rom_rel = _clean_relpath(rom_raw)
        if not rom_rel or not rom_rel.lower().endswith((".gb", ".gbc", ".gba", ".zip")):
            rom_rel = filename
        download_url = (
            f"{sb}/{urllib.parse.quote(basepath, safe='')}/entries/"
            f"{urllib.parse.quote(slug, safe='')}/{_quote_relpath(rom_rel)}"
        )

    cover_url = _safe_http_url(entry.get("cover_url"))
    if not cover_url:
        shots = entry.get("screenshots")
        if isinstance(shots, list) and shots and isinstance(shots[0], str) and shots[0].strip():
            s0 = shots[0].strip()
            if s0.startswith(("http://", "https://")):
                cover_url = _safe_http_url(s0)
            else:
                shot_rel = _clean_relpath(s0)
                if shot_rel:
                    cover_url = (
                        f"{sb}/{urllib.parse.quote(basepath, safe='')}/entries/"
                        f"{urllib.parse.quote(slug, safe='')}/{_quote_relpath(shot_rel)}"
                    )

    canonical_id = f"hh://{slug}"
    title = urls.display_text(str(entry.get("title") or slug), 120) or slug
    creator = urls.display_text(_pick_creator(entry), 80)
    desc = urls.display_text(str(entry.get("description") or entry.get("short_text") or ""), 240)
    players = entry.get("players")
    if not isinstance(players, int) or isinstance(players, bool) or not 1 <= players <= 8:
        players = 1
    updated_at = entry.get("updated_at") or entry.get("date")
    updated_at = str(updated_at) if isinstance(updated_at, str) and updated_at.strip() else None

    return {
        "catalog": "homebrew_hub",
        "item_id": slug,
        "id": urls.game_id(canonical_id),
        "canonical_id": canonical_id,
        "title": title,
        "creator": creator,
        "description": desc,
        "cover_url": cover_url,
        "page_url": page_url,
        "download_url": download_url,
        "filename": filename,
        "runtime": "couchmix-libretro",
        "adapter": adapter,
        "runtime_label": runtime_label,
        "platform": platform,
        "players": players,
        "ready_to_run": True,
        "needs_data": False,
        "byod_instructions": "",
        "required_files": [],
        "tags": _pick_tags(entry, platform),
        "updated_at": updated_at,
    }


# Curated offline fallback seed catalog of 12 real, live-verified hh3.gbdev.io entries.
_RAW_SEED_ENTRIES = (
    # ── Game Boy (GB) ──
    {
        "slug": "xenocide21_orion-gb",
        "title": "Orion GB",
        "developer": {"name": "xenocide21"},
        "platform": "GB",
        "basepath": "database-gb",
        "description": "Original Game Boy homebrew sci-fi action adventure.",
        "files": [{"default": True, "filename": "files/orion-gb-v1.2.gb", "playable": True}],
        "screenshots": ["screenshots/01.png"],
        "tags": ["action", "adventure"],
        "updated_at": "2024-06-01",
    },
    {
        "slug": "waternet",
        "title": "Waternet",
        "developer": {"name": "Daid"},
        "platform": "GB",
        "basepath": "database-gb",
        "description": "Pipe-rotation network puzzle game for Game Boy and Game Boy Color.",
        "files": [{"default": True, "filename": "waternet.gbc", "playable": True}],
        "screenshots": ["title_gbc.png"],
        "tags": ["puzzle", "strategy"],
        "updated_at": "2022-09-15",
    },
    {
        "slug": "skull-buster",
        "title": "Skull Buster GB",
        "developer": {"name": "Homebrew Community"},
        "platform": "GB",
        "basepath": "database-gb",
        "description": "Fast-paced arcade action homebrew built for Game Boy.",
        "files": [{"default": True, "filename": "skulls.gbc", "playable": True}],
        "screenshots": ["main_menu.png"],
        "tags": ["arcade", "action"],
        "updated_at": "2023-10-31",
    },
    {
        "slug": "ryuha-studio_drakoko-gbc",
        "title": "Drakoko",
        "developer": {"name": "Ryuha Studio"},
        "platform": "GB",
        "basepath": "database-gb",
        "description": "Charming retro homebrew platformer adventure.",
        "files": [{"default": True, "filename": "files/drakoko2026demo.gbc", "playable": True}],
        "screenshots": ["cover.png"],
        "tags": ["platformer", "adventure"],
        "updated_at": "2026-01-15",
    },
    # ── Game Boy Color (GBC) ──
    {
        "slug": "chagas12_dont-cross-the-bridge",
        "title": "Don't Cross the Bridge",
        "developer": {"name": "chagas12"},
        "platform": "GBC",
        "basepath": "database-gb",
        "description": "Atmospheric Game Boy Color horror adventure.",
        "files": [{"default": True, "filename": "files/dont-cross-the-bridge.gbc", "playable": True}],
        "screenshots": ["cover.png"],
        "tags": ["adventure", "horror"],
        "updated_at": "2025-10-01",
    },
    {
        "slug": "chagas12_augury",
        "title": "Augury",
        "developer": {"name": "chagas12"},
        "platform": "GBC",
        "basepath": "database-gb",
        "description": "Story-driven mystery adventure crafted for Game Boy Color.",
        "files": [{"default": True, "filename": "files/augury.gbc", "playable": True}],
        "screenshots": ["cover.png"],
        "tags": ["adventure", "story"],
        "updated_at": "2025-11-01",
    },
    {
        "slug": "dreadhollow-gbc",
        "title": "DREADHOLLOW MANOR",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBC",
        "basepath": "database-gb",
        "description": "Explore a haunted manor in this Game Boy Color survival adventure.",
        "files": [{"default": True, "filename": "dreadhollow-gbc-v12.gbc", "playable": True}],
        "screenshots": ["title.png"],
        "tags": ["adventure", "horror"],
        "updated_at": "2024-10-20",
    },
    {
        "slug": "precrna-rupa",
        "title": "Precrna Rupa",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBC",
        "basepath": "database-gb",
        "description": "Vibrant Game Boy Color puzzle-action homebrew.",
        "files": [{"default": True, "filename": "precrna-rupa.gbc", "playable": True}],
        "screenshots": ["screenshot_6.png"],
        "tags": ["puzzle", "arcade"],
        "updated_at": "2024-05-12",
    },
    # ── Game Boy Advance (GBA) ──
    {
        "slug": "dicebits",
        "title": "DICEBITS",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBA",
        "basepath": "database-gba",
        "description": "Tactical dice-based roguelike adventure for Game Boy Advance.",
        "files": [{"default": True, "filename": "dicebits_gba_v132_demo.gba", "playable": True}],
        "screenshots": ["title.png"],
        "tags": ["roguelike", "puzzle", "strategy"],
        "updated_at": "2025-04-10",
    },
    {
        "slug": "totp-gba",
        "title": "totp-gba",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBA",
        "basepath": "database-gba",
        "description": "Open-source Game Boy Advance homebrew utility and showcase.",
        "files": [{"default": True, "filename": "totp-gba.gba", "playable": True}],
        "screenshots": ["01-main.png"],
        "tags": ["homebrew", "retro"],
        "updated_at": "2024-08-01",
    },
    {
        "slug": "no-rights-reserved",
        "title": "NO RIGHTS RESERVED",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBA",
        "basepath": "database-gba",
        "description": "Fast-paced public-domain Game Boy Advance homebrew game.",
        "files": [{"default": True, "filename": "no-rights-reserved.gba", "playable": True}],
        "screenshots": ["screenshot1.png"],
        "tags": ["action", "arcade"],
        "updated_at": "2024-09-15",
    },
    {
        "slug": "dare-to-doku",
        "title": "Dare To Doku",
        "developer": {"name": "Homebrew Community"},
        "platform": "GBA",
        "basepath": "database-gba",
        "description": "Crisp handheld Sudoku logic puzzle homebrew for Game Boy Advance.",
        "files": [{"default": True, "filename": "DareToDoku.gba", "playable": True}],
        "screenshots": ["start_menu.png"],
        "tags": ["puzzle", "casual"],
        "updated_at": "2024-03-20",
    },
)

SEED_GAMES = tuple(
    item for item in (_normalize_entry(raw) for raw in _RAW_SEED_ENTRIES) if item is not None
)


class HomebrewHubClient:
    """Standard-library client for the Homebrew Hub API with TTL cache and offline fallback."""

    def __init__(self, *, api_base=None, web_base=None, static_base=None,
                 allow_private=False, cache_path=None, ttl_s=CACHE_TTL_S, timeout=10.0):
        env_api = os.environ.get("COUCHMIX_HOMEBREW_HUB_API_BASE")
        env_static = os.environ.get("COUCHMIX_HOMEBREW_HUB_STATIC_BASE")
        self.api_base = (api_base or env_api or API_BASE_DEFAULT).rstrip("/")
        if web_base:
            self.web_base = web_base.rstrip("/")
        elif api_base or env_api:
            parsed = urllib.parse.urlsplit(self.api_base)
            self.web_base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else WEB_BASE_DEFAULT
        else:
            self.web_base = WEB_BASE_DEFAULT

        if static_base:
            self.static_base = static_base.rstrip("/")
        elif env_static:
            self.static_base = env_static.rstrip("/")
        elif api_base or env_api:
            if self.api_base.endswith("/api"):
                self.static_base = self.api_base[:-4] + "/static"
            else:
                parsed = urllib.parse.urlsplit(self.api_base)
                self.static_base = (
                    f"{parsed.scheme}://{parsed.netloc}/static"
                    if parsed.scheme and parsed.netloc
                    else STATIC_BASE_DEFAULT
                )
        else:
            self.static_base = STATIC_BASE_DEFAULT

        self.allow_private = bool(allow_private)
        self.ttl_s = max(0.0, float(ttl_s))
        self.timeout = max(1.0, float(timeout))
        self.cache = MetadataCache(cache_path)

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _fetch_json(self, path, params=None):
        url = path if path.startswith(("http://", "https://")) else f"{self.api_base}{path}"
        if params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params)}"
        if not _safe_http_url(url):
            raise ValueError("unsafe catalog URL")
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            method="GET",
        )
        with self._opener().open(req, timeout=self.timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
                raise ValueError(f"unexpected content-type: {ctype}")
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("catalog response exceeded size cap")
            return json.loads(raw.decode("utf-8"))

    def _filter_category(self, games, category):
        if not category:
            return [dict(g) for g in games]
        cat = str(category).strip().lower()
        if not cat or cat == "all":
            return [dict(g) for g in games]
        out = []
        for g in games:
            if g.get("platform") == cat or g.get("adapter") == cat or cat in (g.get("tags") or []):
                out.append(dict(g))
        return out

    def _fetch_live_list(self, category=None):
        params = {"typetag": "game", "results": 50}
        if category and str(category).strip().lower() in ("gb", "gbc", "gba"):
            params["platform"] = str(category).strip().upper()
        body = self._fetch_json("/search", params=params)
        if isinstance(body, list):
            raw_entries = body
        elif isinstance(body, dict):
            raw_entries = body.get("entries") or body.get("results") or body.get("games") or []
        else:
            raw_entries = []
        if not isinstance(raw_entries, list):
            return []
        items = []
        seen = set()
        for entry in raw_entries:
            norm = _normalize_entry(entry, web_base=self.web_base, static_base=self.static_base)
            if norm and norm["item_id"] not in seen:
                seen.add(norm["item_id"])
                items.append(norm)
        return items

    def list_games(self, force=False, category=None):
        """Return normalized Homebrew Hub games, using TTL cache and offline fallback."""
        cat_key = str(category).strip().lower() if category else "all"
        ckey = f"hh:list:{cat_key}"
        if not force and self.ttl_s > 0:
            cached, _ = self.cache.get(ckey, self.ttl_s)
            if isinstance(cached, list):
                return [dict(g) for g in cached]
        try:
            items = self._fetch_live_list(category=category if cat_key in ("gb", "gbc", "gba") else None)
            if items:
                filtered = self._filter_category(items, category)
                if self.ttl_s > 0:
                    self.cache.put(ckey, filtered)
                return filtered
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, fetch_mod.Fail):
            pass

        # Graceful offline fallback: serve stale cache if available, else curated seeds
        stale = self.cache.stale_value(ckey)
        if isinstance(stale, list) and stale:
            return [dict(g) for g in stale]
        return self._filter_category(SEED_GAMES, category)

    def get_game(self, item_id, force=False):
        """Return one normalized Homebrew Hub game by slug, or raise KeyError."""
        slug = _clean_slug(item_id, strict=True)
        if not slug:
            raise KeyError(f"invalid homebrew_hub item_id: {item_id!r}")

        ckey = f"hh:game:{slug}"
        if not force and self.ttl_s > 0:
            cached, _ = self.cache.get(ckey, self.ttl_s)
            if isinstance(cached, dict):
                return dict(cached)

        # Check cached list first when not forcing
        if not force:
            for g in (self.cache.stale_value("hh:list:all") or ()):
                if isinstance(g, dict) and g.get("item_id") == slug:
                    return dict(g)

        try:
            body = self._fetch_json(f"/entry/{urllib.parse.quote(slug)}.json")
            entry = body.get("entry") if isinstance(body, dict) and isinstance(body.get("entry"), dict) else body
            norm = _normalize_entry(entry, web_base=self.web_base, static_base=self.static_base)
            if norm:
                if self.ttl_s > 0:
                    self.cache.put(ckey, norm)
                return dict(norm)
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, fetch_mod.Fail):
            pass

        for g in SEED_GAMES:
            if g["item_id"] == slug:
                return dict(g)
        raise KeyError(f"unknown homebrew_hub game: {slug}")
