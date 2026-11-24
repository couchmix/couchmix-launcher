"""Homebrew Hub (hh.gbdev.io) catalog client for GB / GBC / GBA homebrew.

Implements Milestone 023 Wave 1.1 (docs/MILESTONE_023.md):
  - Pure Python standard library only.
  - Queries https://hh.gbdev.io/api for Game Boy, Game Boy Color, and
    Game Boy Advance homebrew titles with 15-minute TTL caching.
  - Enforces HTTP/HTTPS safety, response size caps, and content-type checks.
  - Falls back cleanly to a curated offline seed catalog when offline or
    when the upstream API is unavailable.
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

API_BASE_DEFAULT = "https://hh.gbdev.io/api"
WEB_BASE_DEFAULT = "https://hh.gbdev.io"
USER_AGENT = "Couchmix-console/0.5 (+homebrew-hub)"
CACHE_TTL_S = 15 * 60
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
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
                    return fn
    for key in ("rom", "filename", "file"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return f"game{default_ext}"


def _pick_creator(entry):
    for key in ("developer", "creator", "author"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            parts = [str(x).strip() for x in val if isinstance(x, str) and x.strip()]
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


def _normalize_entry(entry, web_base=WEB_BASE_DEFAULT):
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

    wb = web_base.rstrip("/")
    page_url = _safe_http_url(entry.get("page_url")) or f"{wb}/game/{slug}"

    download_url = _safe_http_url(entry.get("download_url"))
    if not download_url:
        encoded_file = urllib.parse.quote(filename)
        download_url = f"{wb}/static/entries/{urllib.parse.quote(slug)}/{encoded_file}"

    cover_url = _safe_http_url(entry.get("cover_url"))
    if not cover_url:
        shots = entry.get("screenshots")
        if isinstance(shots, list) and shots and isinstance(shots[0], str) and shots[0].strip():
            s0 = shots[0].strip()
            if s0.startswith(("http://", "https://")):
                cover_url = _safe_http_url(s0)
            else:
                cover_url = f"{wb}/static/entries/{urllib.parse.quote(slug)}/{urllib.parse.quote(s0)}"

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


# Curated offline fallback seed catalog of real, open-source/free GB/GBC/GBA homebrew games.
_RAW_SEED_ENTRIES = (
    {
        "slug": "tobu-tobu-girl-deluxe",
        "title": "Tobu Tobu Girl Deluxe",
        "developer": "Tangram Games",
        "platform": "gbc",
        "description": "Fast-paced arcade platformer where you bounce upward to rescue your floating cat.",
        "filename": "tobutobugirldx.gbc",
        "tags": ["arcade", "platformer", "action"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2019-10-01",
    },
    {
        "slug": "unearthed",
        "title": "Unearthed",
        "developer": "Ben Jelter",
        "platform": "gbc",
        "description": "Atmospheric top-down sci-fi action adventure built for Game Boy Color.",
        "filename": "unearthed.gbc",
        "tags": ["adventure", "action", "sci-fi"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2021-06-15",
    },
    {
        "slug": "dangan-gb",
        "title": "Dangan GB",
        "developer": "Snorpung",
        "platform": "gb",
        "description": "60fps bullet-hell boss rush shoot-em-up pushing the original Game Boy hardware.",
        "filename": "dangan.gb",
        "tags": ["shooter", "arcade", "action"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2020-02-20",
    },
    {
        "slug": "celeste-classic-gb",
        "title": "Celeste Classic GB",
        "developer": "Community Port",
        "platform": "gb",
        "description": "Tight precision mountain-climbing platformer demake for classic Game Boy.",
        "filename": "celeste-classic.gb",
        "tags": ["platformer", "action", "retro"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2022-04-10",
    },
    {
        "slug": "goodboy-galaxy-demo",
        "title": "Goodboy Galaxy Demo",
        "developer": "Goodboy Galaxy",
        "platform": "gba",
        "description": "Exploration platformer starring Maxwell the space dog on a mission across the galaxy.",
        "filename": "goodboy-galaxy-demo.gba",
        "tags": ["platformer", "adventure", "metroidvania"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2023-09-01",
    },
    {
        "slug": "porklike-gb",
        "title": "Porklike GB",
        "developer": "binji",
        "platform": "gb",
        "description": "Turn-based pocket roguelike adventure with tight dungeon crawling mechanics.",
        "filename": "porklike.gb",
        "tags": ["roguelike", "rpg", "puzzle"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2021-03-14",
    },
    {
        "slug": "deadeus",
        "title": "Deadeus",
        "developer": "-IZMA-",
        "platform": "gb",
        "description": "Authentic Game Boy psychological horror adventure with 11 different endings.",
        "filename": "deadeus.gb",
        "tags": ["adventure", "horror", "story"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2020-10-31",
    },
    {
        "slug": "apotris",
        "title": "Apotris",
        "developer": "akouzoukos",
        "platform": "gba",
        "description": "Modern customizable falling-block puzzle game with 60fps controls for GBA.",
        "filename": "apotris.gba",
        "tags": ["puzzle", "arcade", "action"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2024-05-01",
    },
    {
        "slug": "anguna-gba",
        "title": "Anguna: Warriors of Virtue",
        "developer": "Nathan Tolbert",
        "platform": "gba",
        "description": "Classic top-down dungeon crawler inspired by early 8-bit action-adventures.",
        "filename": "anguna.gba",
        "tags": ["adventure", "rpg", "action"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2018-07-12",
    },
    {
        "slug": "2048-gb",
        "title": "2048 GB",
        "developer": "Sanqui",
        "platform": "gb",
        "description": "Crisp tile-sliding number puzzle classic adapted cleanly for Game Boy.",
        "filename": "2048.gb",
        "tags": ["puzzle", "casual"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2019-01-15",
    },
    {
        "slug": "varooom-3d",
        "title": "Varooom 3D",
        "developer": "GValiente",
        "platform": "gba",
        "description": "Polygonal 3D arcade racer showcasing Butano engine graphics on Game Boy Advance.",
        "filename": "varooom-3d.gba",
        "tags": ["racing", "arcade", "3d"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2022-01-20",
    },
    {
        "slug": "ucity",
        "title": "uCity",
        "developer": "AntonioND",
        "platform": "gbc",
        "description": "Open-source city-building simulation engineered specifically for Game Boy Color.",
        "filename": "ucity.gbc",
        "tags": ["simulation", "strategy"],
        "screenshots": ["screenshot.png"],
        "updated_at": "2020-08-05",
    },
)

SEED_GAMES = tuple(
    item for item in (_normalize_entry(raw) for raw in _RAW_SEED_ENTRIES) if item is not None
)


class HomebrewHubClient:
    """Standard-library client for the Homebrew Hub API with TTL cache and offline fallback."""

    def __init__(self, *, api_base=None, web_base=None, allow_private=False,
                 cache_path=None, ttl_s=CACHE_TTL_S, timeout=10.0):
        env_api = os.environ.get("COUCHMIX_HOMEBREW_HUB_API_BASE")
        self.api_base = (api_base or env_api or API_BASE_DEFAULT).rstrip("/")
        if web_base:
            self.web_base = web_base.rstrip("/")
        elif api_base or env_api:
            parsed = urllib.parse.urlsplit(self.api_base)
            self.web_base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else WEB_BASE_DEFAULT
        else:
            self.web_base = WEB_BASE_DEFAULT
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
            norm = _normalize_entry(entry, web_base=self.web_base)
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
            norm = _normalize_entry(entry, web_base=self.web_base)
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
