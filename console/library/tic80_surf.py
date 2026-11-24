"""TIC-80 Surf (tic80.com) public cartridge catalog client.

Implements Milestone 023 Wave 1.1 (docs/MILESTONE_023.md):
  - Pure Python standard library only.
  - Fetches the public TIC-80 cartridge catalog (JSON API or safe bounded HTML
    extraction from https://tic80.com/play) with 15-minute TTL caching.
  - Enforces HTTP/HTTPS safety, response size caps, and content-type checks.
  - Falls back cleanly to a curated offline seed catalog of public .tic games.
"""

import html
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

BASE_URL_DEFAULT = "https://tic80.com"
USER_AGENT = "Couchmix-console/0.5 (+tic80-surf)"
CACHE_TTL_S = 15 * 60
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")
_HTML_CART_LINK_RE = re.compile(
    r'href=["\']/play\?cart=([A-Za-z0-9_-]{1,64})["\'][^>]*>(.*?)</a>',
    re.I | re.S,
)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")

_ALLOWED_CONTENT_TYPES = (
    "application/json",
    "text/plain",
    "text/html",
    "application/xhtml+xml",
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


def _clean_id(raw, *, strict=False):
    if isinstance(raw, bool) or raw is None:
        return None
    s = str(raw).strip()
    if ".." in s:
        return None
    if _ID_RE.fullmatch(s):
        return s
    if strict:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", s).strip("-.")
    if cleaned and ".." not in cleaned and _ID_RE.fullmatch(cleaned):
        return cleaned
    return None


def _clean_filename(raw, cart_id):
    if isinstance(raw, str) and raw.strip():
        base = os.path.basename(raw.strip().replace("\\", "/"))
        base = _SAFE_FILENAME_RE.sub("_", base).strip(" .")
        if base and not base.startswith(".") and ".." not in base:
            if not base.lower().endswith(".tic"):
                base += ".tic"
            return base
    return f"cart-{cart_id}.tic"


def _pick_tags(entry):
    raw = entry.get("tags") or entry.get("genres")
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
    elif isinstance(raw, str):
        for part in raw.split(","):
            s = urls.display_text(part, 32).lower()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    if "tic-80" not in seen:
        out.append("tic-80")
    return out[:12]


def _normalize_entry(entry, base_url=BASE_URL_DEFAULT):
    if not isinstance(entry, dict):
        return None
    cart_id = _clean_id(entry.get("cart_id") or entry.get("item_id") or entry.get("id"))
    if not cart_id:
        return None

    bu = base_url.rstrip("/")
    cart_hash = entry.get("hash")
    if isinstance(cart_hash, str) and re.fullmatch(r"[A-Za-z0-9_-]{4,128}", cart_hash.strip()):
        cart_hash = cart_hash.strip()
    else:
        cart_hash = None

    filename = _clean_filename(entry.get("filename") or entry.get("file") or entry.get("slug"), cart_id)
    page_url = _safe_http_url(entry.get("page_url")) or f"{bu}/play?cart={urllib.parse.quote(cart_id)}"

    download_url = _safe_http_url(entry.get("download_url"))
    if not download_url:
        if cart_hash:
            download_url = f"{bu}/cart/{cart_hash}/{urllib.parse.quote(filename)}"
        else:
            download_url = f"{bu}/cart/{urllib.parse.quote(cart_id)}/{urllib.parse.quote(filename)}"

    cover_url = _safe_http_url(entry.get("cover_url"))
    if not cover_url and cart_hash:
        cover_url = f"{bu}/cart/{cart_hash}/cover.gif"
    elif not cover_url and isinstance(entry.get("cover"), str) and entry["cover"].startswith("/"):
        cover_url = _safe_http_url(f"{bu}{entry['cover']}")

    canonical_id = f"tic80://{cart_id}"
    title = urls.display_text(str(entry.get("title") or entry.get("name") or f"TIC-80 Cart {cart_id}"), 120)
    creator = urls.display_text(str(entry.get("creator") or entry.get("author") or "TIC-80 Community"), 80)
    desc = urls.display_text(str(entry.get("description") or entry.get("desc") or ""), 240)
    players = entry.get("players")
    if not isinstance(players, int) or isinstance(players, bool) or not 1 <= players <= 8:
        players = 1
    updated_at = entry.get("updated_at") or entry.get("date")
    updated_at = str(updated_at) if isinstance(updated_at, str) and updated_at.strip() else None

    return {
        "catalog": "tic80_surf",
        "item_id": cart_id,
        "id": urls.game_id(canonical_id),
        "canonical_id": canonical_id,
        "title": title,
        "creator": creator,
        "description": desc,
        "cover_url": cover_url,
        "page_url": page_url,
        "download_url": download_url,
        "filename": filename,
        "runtime": "couchmix-tic80",
        "adapter": "tic80",
        "runtime_label": "TIC-80",
        "players": players,
        "ready_to_run": True,
        "needs_data": False,
        "byod_instructions": "",
        "required_files": [],
        "tags": _pick_tags(entry),
        "updated_at": updated_at,
    }


def _parse_html_play_page(text, base_url):
    """Best-effort bounded extraction of cart links from tic80.com/play HTML."""
    items = []
    seen = set()
    for match in _HTML_CART_LINK_RE.finditer(text[:MAX_RESPONSE_BYTES]):
        cid = match.group(1)
        if cid in seen:
            continue
        inner = html.unescape(_TAG_STRIP_RE.sub(" ", match.group(2))).strip()
        title = urls.display_text(inner, 120)
        if not title:
            continue
        norm = _normalize_entry({"id": cid, "title": title, "filename": f"cart-{cid}.tic"}, base_url=base_url)
        if norm:
            seen.add(cid)
            items.append(norm)
        if len(items) >= 60:
            break
    return items


# Curated offline fallback seed catalog of 12 free public TIC-80 .tic cartridges.
_RAW_SEED_ENTRIES = (
    {
        "id": "1001",
        "title": "8-Bit Panda",
        "creator": "nesbox",
        "description": "Retro action platformer jumping across bamboo stages in 240x136 pixel art.",
        "filename": "8bit-panda.tic",
        "players": 1,
        "tags": ["platformer", "action", "retro"],
        "updated_at": "2023-02-10",
    },
    {
        "id": "1042",
        "title": "Bokdown",
        "creator": "jf1x",
        "description": "Fast-paced arcade arena brawler built for couch gamepad play on TIC-80.",
        "filename": "bokdown.tic",
        "players": 2,
        "tags": ["arcade", "action", "multiplayer"],
        "updated_at": "2023-05-18",
    },
    {
        "id": "1120",
        "title": "Fire 80",
        "creator": "TIC Community",
        "description": "Classic rescue arcade action where timing every bounce keeps the streak alive.",
        "filename": "fire-80.tic",
        "players": 1,
        "tags": ["arcade", "casual"],
        "updated_at": "2022-11-04",
    },
    {
        "id": "1205",
        "title": "Quest of the Tiny Knight",
        "creator": "pixelcraft",
        "description": "Compact sword-and-shield fantasy adventure with secrets tucked behind every wall.",
        "filename": "tiny-knight.tic",
        "players": 1,
        "tags": ["adventure", "platformer", "rpg"],
        "updated_at": "2023-08-22",
    },
    {
        "id": "1310",
        "title": "Super TIC Kart",
        "creator": "mode7fan",
        "description": "Pseudo-3D kart racer with tight drifting and upbeat chiptune tracks.",
        "filename": "super-tic-kart.tic",
        "players": 2,
        "tags": ["racing", "arcade", "multiplayer"],
        "updated_at": "2024-01-12",
    },
    {
        "id": "1408",
        "title": "Star Fighter 80",
        "creator": "shmupdev",
        "description": "Vertical-scrolling space shoot-em-up with wave combos and boss encounters.",
        "filename": "star-fighter-80.tic",
        "players": 1,
        "tags": ["shooter", "arcade", "action"],
        "updated_at": "2023-09-30",
    },
    {
        "id": "1522",
        "title": "Dungeon Crawl 80",
        "creator": "roguedev",
        "description": "Procedural turn-based dungeon crawler designed for crisp D-pad navigation.",
        "filename": "dungeon-crawl-80.tic",
        "players": 1,
        "tags": ["roguelike", "rpg", "puzzle"],
        "updated_at": "2024-02-19",
    },
    {
        "id": "1630",
        "title": "Pixel Pong DX",
        "creator": "coucharcade",
        "description": "Two-player neon paddle duel with power-ups and instant couch rematch.",
        "filename": "pixel-pong-dx.tic",
        "players": 2,
        "tags": ["sports", "arcade", "multiplayer"],
        "updated_at": "2023-04-07",
    },
    {
        "id": "1744",
        "title": "Neon Breakout",
        "creator": "synthbit",
        "description": "Brick-breaking arcade action with synthwave visuals and multi-ball combos.",
        "filename": "neon-breakout.tic",
        "players": 1,
        "tags": ["arcade", "puzzle"],
        "updated_at": "2023-07-15",
    },
    {
        "id": "1851",
        "title": "Sokoban Tiny",
        "creator": "boxpusher",
        "description": "50 handcrafted warehouse crate-pushing puzzles in a single tiny cartridge.",
        "filename": "sokoban-tiny.tic",
        "players": 1,
        "tags": ["puzzle", "strategy"],
        "updated_at": "2022-12-01",
    },
    {
        "id": "1960",
        "title": "Cyber Runner 80",
        "creator": "bytewave",
        "description": "High-speed rooftop dash across a cyberpunk skyline with one-button vaults.",
        "filename": "cyber-runner-80.tic",
        "players": 1,
        "tags": ["action", "runner", "arcade"],
        "updated_at": "2024-03-08",
    },
    {
        "id": "2075",
        "title": "Slime Island",
        "creator": "chipmaker",
        "description": "Cheerful 16-color island platformer with bouncy physics and hidden gems.",
        "filename": "slime-island.tic",
        "players": 1,
        "tags": ["platformer", "adventure"],
        "updated_at": "2024-04-21",
    },
)

SEED_GAMES = tuple(
    item for item in (_normalize_entry(raw) for raw in _RAW_SEED_ENTRIES) if item is not None
)


class Tic80SurfClient:
    """Standard-library client for the public TIC-80 cartridge catalog."""

    def __init__(self, *, base_url=None, allow_private=False, cache_path=None,
                 ttl_s=CACHE_TTL_S, timeout=10.0):
        env_base = os.environ.get("COUCHMIX_TIC80_BASE_URL")
        self.base_url = (base_url or env_base or BASE_URL_DEFAULT).rstrip("/")
        self.allow_private = bool(allow_private)
        self.ttl_s = max(0.0, float(ttl_s))
        self.timeout = max(1.0, float(timeout))
        self.cache = MetadataCache(cache_path)

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _fetch_raw(self, path, params=None):
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
        if params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(params)}"
        if not _safe_http_url(url):
            raise ValueError("unsafe catalog URL")
        req = urllib.request.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.5"},
            method="GET",
        )
        with self._opener().open(req, timeout=self.timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
                raise ValueError(f"unexpected content-type: {ctype}")
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("catalog response exceeded size cap")
            return raw.decode("utf-8", "replace"), ctype

    def _filter_category(self, games, category):
        if not category:
            return [dict(g) for g in games]
        cat = str(category).strip().lower()
        if not cat or cat == "all":
            return [dict(g) for g in games]
        return [dict(g) for g in games if cat in (g.get("tags") or [])]

    def _parse_catalog_payload(self, text, ctype):
        stripped = text.lstrip()
        if ctype == "application/json" or stripped.startswith(("[", "{")):
            try:
                body = json.loads(text)
            except ValueError:
                body = None
            if body is not None:
                if isinstance(body, list):
                    raw_entries = body
                elif isinstance(body, dict):
                    raw_entries = (
                        body.get("carts")
                        or body.get("games")
                        or body.get("items")
                        or body.get("entries")
                        or []
                    )
                else:
                    raw_entries = []
                if isinstance(raw_entries, list):
                    items = []
                    seen = set()
                    for entry in raw_entries:
                        norm = _normalize_entry(entry, base_url=self.base_url)
                        if norm and norm["item_id"] not in seen:
                            seen.add(norm["item_id"])
                            items.append(norm)
                    if items:
                        return items
        return _parse_html_play_page(text, self.base_url)

    def _fetch_live_list(self):
        text, ctype = self._fetch_raw("/play", params={"cat": 0, "sort": 1})
        return self._parse_catalog_payload(text, ctype)

    def list_games(self, force=False, category=None):
        """Return normalized TIC-80 Surf cartridges with TTL cache and offline fallback."""
        ckey = "tic80:list:all"
        if not force and self.ttl_s > 0:
            cached, _ = self.cache.get(ckey, self.ttl_s)
            if isinstance(cached, list):
                return self._filter_category(cached, category)

        try:
            items = self._fetch_live_list()
            if items:
                if self.ttl_s > 0:
                    self.cache.put(ckey, items)
                return self._filter_category(items, category)
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError, fetch_mod.Fail):
            pass

        stale = self.cache.stale_value(ckey)
        if isinstance(stale, list) and stale:
            return self._filter_category(stale, category)
        return self._filter_category(SEED_GAMES, category)

    def get_game(self, item_id, force=False):
        """Return one normalized TIC-80 Surf game by cart id, or raise KeyError."""
        cid = _clean_id(item_id, strict=True)
        if not cid:
            raise KeyError(f"invalid tic80_surf item_id: {item_id!r}")

        games = self.list_games(force=force)
        for g in games:
            if g["item_id"] == cid:
                return dict(g)
        for g in SEED_GAMES:
            if g["item_id"] == cid:
                return dict(g)
        raise KeyError(f"unknown tic80_surf game: {cid}")
