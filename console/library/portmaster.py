"""PortMaster catalog client and BYOD asset verification helper.

Implements Milestone 024 Wave 2.2 (docs/MILESTONE_024.md):
  - Pure Python standard library only.
  - Consumes PortMaster's open ports.json manifest with 15-minute TTL caching
    and a curated offline fallback covering both Ready-to-Run freeware/open-source
    ports and Commercial BYOD ports.
  - Enforces HTTP/HTTPS safety, response size caps, and content-type checks.
  - Exposes check_byod_assets(payload_dir, required_files) with strict
    case-insensitive matching inside payload_dir (rejecting symlinks and '..').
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

MANIFEST_URL_DEFAULT = "https://raw.githubusercontent.com/PortsMaster/PortMaster-Info/main/ports.json"
DOWNLOAD_BASE_DEFAULT = "https://github.com/PortsMaster/PortMaster-Releases/releases/latest/download"
COVER_BASE_DEFAULT = "https://raw.githubusercontent.com/PortsMaster/PortMaster-New/main/ports"
WEB_BASE_DEFAULT = "https://portmaster.games"
USER_AGENT = "Couchmix-console/0.5 (+portmaster)"
CACHE_TTL_S = 15 * 60
MAX_RESPONSE_BYTES = 16 * 1024 * 1024

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._ -]+")
_ALLOWED_ARCHES = frozenset(("aarch64", "arm64", "all", "any"))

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
    if s.endswith(".zip"):
        s = s[:-4]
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


def _clean_filename(raw, slug):
    if isinstance(raw, str) and raw.strip():
        base = os.path.basename(raw.strip().replace("\\", "/"))
        base = _SAFE_FILENAME_RE.sub("_", base).strip(" .")
        if base and not base.startswith(".") and ".." not in base:
            return base
    return f"{slug}.zip"


def _is_safe_relpath(rel):
    if not isinstance(rel, str) or not rel or "\0" in rel or "\\" in rel:
        return False
    if rel.startswith("/") or rel.endswith("/"):
        return False
    parts = rel.split("/")
    return all(part not in ("", ".", "..") for part in parts)


def _clean_required_files(raw):
    if not isinstance(raw, (list, tuple)):
        return []
    out = []
    seen = set()
    for item in raw:
        if isinstance(item, str) and _is_safe_relpath(item):
            key = item.casefold()
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out


def check_byod_assets(payload_dir, required_files):
    """Verify user-supplied BYOD files strictly inside payload_dir.

    Performs case-insensitive relative path matching segment-by-segment,
    rejecting symlinks (at any directory or file component), absolute paths,
    and '..' traversal components.

    Returns:
        {"ready": bool, "present": list[str], "missing": list[str]}
    """
    reqs = list(required_files or ())
    if not reqs:
        return {"ready": True, "present": [], "missing": []}

    if (
        not isinstance(payload_dir, str)
        or not payload_dir
        or os.path.islink(payload_dir)
        or not os.path.isdir(payload_dir)
    ):
        return {"ready": False, "present": [], "missing": [str(r) for r in reqs]}

    base_real = os.path.realpath(payload_dir)
    present = []
    missing = []

    for req in reqs:
        if not _is_safe_relpath(req):
            missing.append(str(req))
            continue

        parts = req.split("/")
        cur = payload_dir
        matched = True

        for idx, part in enumerate(parts):
            want_fold = part.casefold()
            is_last = idx == len(parts) - 1
            chosen = None
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        if entry.name.casefold() != want_fold:
                            continue
                        # Never follow symlinks at any component
                        if entry.is_symlink():
                            continue
                        if is_last:
                            if not entry.is_file(follow_symlinks=False):
                                continue
                        else:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                        if entry.name == part:
                            chosen = entry.path
                            break
                        if chosen is None:
                            chosen = entry.path
            except OSError:
                chosen = None

            if not chosen:
                matched = False
                break

            try:
                cand_real = os.path.realpath(chosen)
                if os.path.commonpath([base_real, cand_real]) != base_real:
                    matched = False
                    break
            except ValueError:
                matched = False
                break

            cur = chosen

        if matched:
            present.append(req)
        else:
            missing.append(req)

    return {
        "ready": len(missing) == 0,
        "present": present,
        "missing": missing,
    }


def _arch_supported(attr):
    arch = attr.get("arch")
    if not arch:
        return True
    if isinstance(arch, str):
        return arch.strip().lower() in _ALLOWED_ARCHES
    if isinstance(arch, list):
        vals = [str(a).strip().lower() for a in arch if isinstance(a, str) and a.strip()]
        return not vals or any(v in _ALLOWED_ARCHES for v in vals)
    return True


def _pick_creator(entry, attr):
    for src in (attr.get("porter"), entry.get("creator"), entry.get("author")):
        if isinstance(src, str) and src.strip():
            return src.strip()
        if isinstance(src, list):
            parts = [str(x).strip() for x in src if isinstance(x, str) and x.strip()]
            if parts:
                return ", ".join(parts)
    return "PortMaster Community"


def _pick_tags(entry, attr, ready_to_run):
    raw = attr.get("genres") or entry.get("tags") or entry.get("genres")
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
    status_tag = "freeware" if ready_to_run else "byod"
    if status_tag not in seen:
        out.append(status_tag)
    return out[:12]


# Curated offline fallback seed catalog: Ready-to-Run freeware + Commercial BYOD ports.
_RAW_SEED_ENTRIES = (
    # ── Ready-to-Run freeware / open-source ports ──
    {
        "slug": "hydra.castle.labyrinth",
        "title": "Hydra Castle Labyrinth",
        "creator": "E. Hashimoto / PortMaster",
        "description": "Freeware action-adventure Metroidvania exploring a sprawling monster-filled castle.",
        "ready_to_run": True,
        "tags": ["action", "platformer", "metroidvania"],
        "players": 1,
        "updated_at": "2025-11-10",
    },
    {
        "slug": "spelunky",
        "title": "Spelunky Classic HD",
        "creator": "Derek Yu / PortMaster",
        "description": "Procedural cave-diving roguelike platformer with whip, bombs, and endless secrets.",
        "ready_to_run": True,
        "tags": ["roguelike", "platformer", "action"],
        "players": 1,
        "updated_at": "2025-12-01",
    },
    {
        "slug": "cave.story",
        "title": "Cave Story (NXEngine)",
        "creator": "Studio Pixel / NXEngine",
        "description": "Beloved freeware run-and-gun platform adventure powered by open-source NXEngine.",
        "ready_to_run": True,
        "tags": ["adventure", "platformer", "action"],
        "players": 1,
        "updated_at": "2025-10-18",
    },
    {
        "slug": "supertuxkart",
        "title": "SuperTuxKart",
        "creator": "SuperTuxKart Team / PortMaster",
        "description": "Open-source 3D arcade kart racer with tracks, items, and local split-screen fun.",
        "ready_to_run": True,
        "tags": ["racing", "arcade", "multiplayer"],
        "players": 4,
        "updated_at": "2026-01-05",
    },
    {
        "slug": "opentyrian",
        "title": "OpenTyrian",
        "creator": "OpenTyrian Team / PortMaster",
        "description": "Classic vertical-scrolling arcade space shooter with deep ship upgrades and co-op.",
        "ready_to_run": True,
        "tags": ["shooter", "arcade", "multiplayer"],
        "players": 2,
        "updated_at": "2025-09-22",
    },
    {
        "slug": "mindustry",
        "title": "Mindustry",
        "creator": "Anuken / PortMaster",
        "description": "Open-source factory-building tower defense strategy game across alien sectors.",
        "ready_to_run": True,
        "tags": ["strategy", "simulation"],
        "players": 1,
        "updated_at": "2026-01-20",
    },
    {
        "slug": "wesnoth",
        "title": "Battle for Wesnoth",
        "creator": "Wesnoth Team / PortMaster",
        "description": "Turn-based tactical fantasy strategy with dozens of open-source campaigns.",
        "ready_to_run": True,
        "tags": ["strategy", "rpg"],
        "players": 2,
        "updated_at": "2025-11-28",
    },
    # ── Commercial BYOD ports (user supplies legitimately owned game files) ──
    {
        "slug": "stardewvalley",
        "title": "Stardew Valley",
        "creator": "ConcernedApe / PortMaster",
        "description": "Open-ended country-life farming RPG. Requires your own Linux/compatibility game files.",
        "ready_to_run": False,
        "byod_instructions": (
            "Copy the contents of your legally owned Stardew Valley Linux (compatibility branch) "
            "installation into gamedata/ using QR LAN Drop."
        ),
        "required_files": [
            "gamedata/Stardew Valley.dll",
            "gamedata/Content/XACT/Wave Bank.xwb",
        ],
        "tags": ["rpg", "simulation", "indie"],
        "players": 1,
        "updated_at": "2026-02-01",
    },
    {
        "slug": "celeste",
        "title": "Celeste",
        "creator": "Maddy Makes Games / PortMaster",
        "description": "Precision mountain-climbing platformer. Requires your own Steam/itch.io Linux PC game files.",
        "ready_to_run": False,
        "byod_instructions": (
            "Copy your legally owned Steam or itch.io Linux Celeste game files (Celeste.exe and Content/) "
            "into gamedata/ using QR LAN Drop."
        ),
        "required_files": [
            "gamedata/Celeste.exe",
            "gamedata/Content/Graphics/Atlases/Gameplay.meta",
        ],
        "tags": ["platformer", "action", "indie"],
        "players": 1,
        "updated_at": "2026-01-14",
    },
    {
        "slug": "balatro",
        "title": "Balatro",
        "creator": "LocalThunk / PortMaster",
        "description": "Hypnotic poker-inspired roguelike deckbuilder. Requires your own Balatro.exe.",
        "ready_to_run": False,
        "byod_instructions": (
            "Drop Balatro.exe from your legally owned Steam/PC copy into gamedata/ using QR LAN Drop."
        ),
        "required_files": [
            "gamedata/Balatro.exe",
        ],
        "tags": ["roguelike", "strategy", "card"],
        "players": 1,
        "updated_at": "2026-02-10",
    },
    {
        "slug": "shovel.knight",
        "title": "Shovel Knight",
        "creator": "Yacht Club Games / PortMaster",
        "description": "Sweeping 8-bit action-adventure platformer. Requires your own Linux PC files.",
        "ready_to_run": False,
        "byod_instructions": (
            "Copy the data/ folder from your legally owned Linux version of Shovel Knight: Treasure Trove "
            "into gamedata/ using QR LAN Drop."
        ),
        "required_files": [
            "gamedata/data/pak/global.pak",
        ],
        "tags": ["platformer", "action", "retro"],
        "players": 2,
        "updated_at": "2025-12-19",
    },
    {
        "slug": "undertale",
        "title": "Undertale",
        "creator": "Toby Fox / PortMaster",
        "description": "Iconic RPG where nobody has to get hurt. Requires your own game assets.",
        "ready_to_run": False,
        "byod_instructions": (
            "Copy game.unx (Linux) or data.win (Windows) and audio assets from your legally owned copy "
            "of Undertale into assets/ using QR LAN Drop."
        ),
        "required_files": [
            "assets/game.unx",
        ],
        "tags": ["rpg", "adventure", "indie"],
        "players": 1,
        "updated_at": "2025-11-03",
    },
    {
        "slug": "tmntsr",
        "title": "TMNT: Shredder's Revenge",
        "creator": "Tribute Games / PortMaster",
        "description": "Couch co-op arcade beat-em-up. Requires your own Linux/PC game files.",
        "ready_to_run": False,
        "byod_instructions": (
            "Copy your legally owned TMNT: Shredder's Revenge Linux/PC files (TMNT.exe and Content/) "
            "into gamedata/ using QR LAN Drop."
        ),
        "required_files": [
            "gamedata/TMNT.exe",
            "gamedata/Content/Textures.xnb",
        ],
        "tags": ["action", "arcade", "multiplayer"],
        "players": 4,
        "updated_at": "2026-01-25",
    },
)

_SEED_BYOD_FILES = {
    raw["slug"]: list(raw.get("required_files") or ())
    for raw in _RAW_SEED_ENTRIES
    if not raw.get("ready_to_run", True) and raw.get("required_files")
}
_SEED_BYOD_INSTRUCTIONS = {
    raw["slug"]: str(raw.get("byod_instructions") or "")
    for raw in _RAW_SEED_ENTRIES
    if not raw.get("ready_to_run", True) and raw.get("byod_instructions")
}


def _parse_bool(raw, default=False):
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no", ""):
            return False
    return default


def _normalize_entry(entry, key_hint=None):
    if not isinstance(entry, dict):
        return None
    attr = entry.get("attr") if isinstance(entry.get("attr"), dict) else {}
    src = entry.get("source") if isinstance(entry.get("source"), dict) else {}

    if not _arch_supported(attr):
        return None

    slug = _clean_slug(
        entry.get("slug")
        or entry.get("item_id")
        or key_hint
        or entry.get("name")
    )
    if not slug:
        return None

    title = urls.display_text(str(attr.get("title") or entry.get("title") or slug), 120) or slug

    # Dynamically derive ready_to_run and needs_data for ALL live ports.json entries
    if "rtr" in attr:
        ready_to_run = _parse_bool(attr.get("rtr"), default=False)
    elif "ready_to_run" in entry:
        ready_to_run = _parse_bool(entry.get("ready_to_run"), default=False)
    else:
        ready_to_run = False
    needs_data = not ready_to_run

    req_files = _clean_required_files(entry.get("required_files") or attr.get("required_files"))
    if needs_data and not req_files and slug in _SEED_BYOD_FILES:
        req_files = list(_SEED_BYOD_FILES[slug])

    byod_inst = ""
    if needs_data:
        raw_inst = (
            attr.get("inst")
            or attr.get("instmd")
            or entry.get("byod_instructions")
            or _SEED_BYOD_INSTRUCTIONS.get(slug, "")
        )
        byod_inst = urls.display_text(str(raw_inst or ""), 400)
        if not byod_inst:
            byod_inst = (
                f"Copy your legally owned {title} game files into this port's data folder "
                f"using QR LAN Drop."
            )

    filename = _clean_filename(entry.get("filename") or entry.get("name"), slug)
    download_url = _safe_http_url(src.get("url") or entry.get("download_url"))
    if not download_url:
        download_url = f"{DOWNLOAD_BASE_DEFAULT}/{urllib.parse.quote(filename)}"

    page_url = _safe_http_url(entry.get("page_url")) or f"{WEB_BASE_DEFAULT}/detail.html?name={urllib.parse.quote(slug)}"

    cover_url = _safe_http_url(entry.get("cover_url"))
    if not cover_url:
        img = attr.get("image") if isinstance(attr.get("image"), dict) else {}
        img_name = img.get("cover") or img.get("screenshot")
        if isinstance(img_name, str) and img_name.strip():
            if img_name.startswith(("http://", "https://")):
                cover_url = _safe_http_url(img_name)
            else:
                cover_url = f"{COVER_BASE_DEFAULT}/{urllib.parse.quote(slug)}/{urllib.parse.quote(img_name.strip())}"

    canonical_id = f"portmaster://{slug}"
    creator = urls.display_text(_pick_creator(entry, attr), 80)
    desc = urls.display_text(str(attr.get("desc") or entry.get("description") or ""), 240)
    players = entry.get("players")
    if not isinstance(players, int) or isinstance(players, bool) or not 1 <= players <= 8:
        players = 1
    updated_at = src.get("date_updated") or entry.get("updated_at")
    updated_at = str(updated_at) if isinstance(updated_at, str) and updated_at.strip() else None

    return {
        "catalog": "portmaster",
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
        "runtime": "couchmix-portmaster",
        "adapter": "portmaster",
        "runtime_label": "PortMaster",
        "players": players,
        "ready_to_run": ready_to_run,
        "needs_data": needs_data,
        "byod_instructions": byod_inst,
        "required_files": req_files,
        "tags": _pick_tags(entry, attr, ready_to_run),
        "updated_at": updated_at,
    }


SEED_GAMES = tuple(
    item for item in (_normalize_entry(raw) for raw in _RAW_SEED_ENTRIES) if item is not None
)


class PortMasterClient:
    """Standard-library client for PortMaster's ports.json manifest."""

    def __init__(self, *, manifest_url=None, allow_private=False, cache_path=None,
                 ttl_s=CACHE_TTL_S, timeout=15.0):
        env_url = os.environ.get("COUCHMIX_PORTMASTER_MANIFEST_URL")
        self.manifest_url = (manifest_url or env_url or MANIFEST_URL_DEFAULT).strip()
        self.allow_private = bool(allow_private)
        self.ttl_s = max(0.0, float(ttl_s))
        self.timeout = max(1.0, float(timeout))
        self.cache = MetadataCache(cache_path)

    def _opener(self):
        return fetch_mod.build_opener([], allow_private=self.allow_private)

    def _fetch_manifest(self):
        if not _safe_http_url(self.manifest_url):
            raise ValueError("unsafe manifest URL")
        req = urllib.request.Request(
            self.manifest_url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain;q=0.8"},
            method="GET",
        )
        with self._opener().open(req, timeout=self.timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype and ctype not in _ALLOWED_CONTENT_TYPES:
                raise ValueError(f"unexpected content-type: {ctype}")
            raw = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ValueError("manifest response exceeded size cap")
            return json.loads(raw.decode("utf-8"))

    def _parse_manifest(self, doc):
        items = []
        seen = set()
        if isinstance(doc, dict) and isinstance(doc.get("ports"), dict):
            pairs = doc["ports"].items()
        elif isinstance(doc, dict) and isinstance(doc.get("ports"), list):
            pairs = ((None, e) for e in doc["ports"])
        elif isinstance(doc, list):
            pairs = ((None, e) for e in doc)
        else:
            pairs = ()

        for key_hint, entry in pairs:
            norm = _normalize_entry(entry, key_hint=key_hint)
            if norm and norm["item_id"] not in seen:
                seen.add(norm["item_id"])
                items.append(norm)
        # Present Ready-to-Run ports first, then alphabetically by title
        items.sort(key=lambda g: (not g["ready_to_run"], g["title"].casefold()))
        return items

    def _filter_category(self, games, category):
        if not category:
            return [dict(g) for g in games]
        cat = str(category).strip().lower()
        if not cat or cat == "all":
            return [dict(g) for g in games]
        if cat in ("ready", "ready_to_run", "rtr", "freeware"):
            return [dict(g) for g in games if g.get("ready_to_run")]
        if cat in ("byod", "commercial", "needs_data"):
            return [dict(g) for g in games if g.get("needs_data")]
        return [dict(g) for g in games if cat in (g.get("tags") or [])]

    def list_games(self, force=False, category=None):
        """Return normalized PortMaster games with TTL cache and offline fallback."""
        ckey = "portmaster:list:all"
        if not force and self.ttl_s > 0:
            cached, _ = self.cache.get(ckey, self.ttl_s)
            if isinstance(cached, list):
                return self._filter_category(cached, category)

        try:
            doc = self._fetch_manifest()
            items = self._parse_manifest(doc)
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
        """Return one normalized PortMaster game by slug, or raise KeyError."""
        slug = _clean_slug(item_id, strict=True)
        if not slug:
            raise KeyError(f"invalid portmaster item_id: {item_id!r}")

        games = self.list_games(force=force)
        for g in games:
            if g["item_id"] == slug:
                return dict(g)
        for g in SEED_GAMES:
            if g["item_id"] == slug:
                return dict(g)
        raise KeyError(f"unknown portmaster game: {slug}")
