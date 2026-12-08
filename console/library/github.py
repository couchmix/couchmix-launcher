"""Anonymous, cached repository discovery and native GitHub Release downloads."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .archives import MAX_DOWNLOAD, RESERVE
from .registry import repository

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
CACHE_TTL = 900
ARM = re.compile(
    r"(?:^|[^a-z0-9])(?:linux[-_.]?arm64|linux[-_.]?aarch64|aarch64(?:[-_.]linux)?|arm64[-_.]linux)(?:[^a-z0-9]|$)",
    re.I,
)
OTHER_OS = re.compile(
    r"(?:^|[^a-z0-9])(?:android|darwin|macos|osx|windows|ios|freebsd|win32)(?:[^a-z0-9]|$)", re.I
)
RESOURCE_HOSTS = {
    "github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in RESOURCE_HOSTS:
            raise ValueError("GitHub redirected to an unsupported download host.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def asset_for(release, repo):
    if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
        return None
    assets = []
    for asset in release.get("assets", []):
        name = asset.get("name", "")
        if (
            not isinstance(name, str)
            or asset.get("state", "uploaded") != "uploaded"
            or not name.lower().endswith((".tar.gz", ".zip"))
            or not ARM.search(name)
            or OTHER_OS.search(name)
        ):
            continue
        url = asset.get("browser_download_url") or ""
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "github.com"
            or not parsed.path.lower().startswith("/" + repo.lower() + "/releases/download/")
            or type(asset.get("size")) is not int
            or not 0 < asset["size"] <= MAX_DOWNLOAD
        ):
            continue
        assets.append(asset)
    # Prefer the tarball when the same build is offered in both formats.
    return min(assets, key=lambda a: (not a["name"].lower().endswith(".tar.gz"), a["name"])) if assets else None


def tile(repo):
    slug = repository(repo["full_name"])
    name = repo.get("name") or slug.rsplit("/", 1)[1]
    ref = quote(repo.get("default_branch") or "HEAD", safe="")
    prefix = f"{RAW}/{slug}/{ref}"
    return dict(
        id="github:" + slug,
        source="github",
        repo=slug,
        name=name,
        title=name,
        description=(repo.get("description") or "")[:2000],
        state="not_installed",
        tag=None,
        latest_tag=None,
        update_needed=False,
        cover=None,
        cover_file=None,
        players=None,
        cover_url=prefix + "/cover.png",
        cover_fallback_url=prefix + "/cover.jpg",
    )


class GitHub:
    def __init__(self, meta, opener=None):
        self.meta = Path(meta)
        self.database = self.meta / "github-cache.sqlite3"
        self.covers = self.meta / "github-covers"
        self.covers.mkdir(exist_ok=True)
        self.open = opener or build_opener(GitHubRedirect()).open
        self.network_lock = threading.Lock()
        self.cover_lock = threading.Lock()
        with closing(sqlite3.connect(self.database)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS responses(url TEXT PRIMARY KEY, expires REAL, body BLOB);
                CREATE TABLE IF NOT EXISTS backoff(resource TEXT PRIMARY KEY, until REAL);
            """)

    def fetch(self, url, *, limit=2 << 20, refresh=False, optional=False):
        # Serialize anonymous API calls so two new page visits share a cache fill.
        resource = "search" if "/search/repositories?" in url else "core" if url.startswith(API + "/") else "raw"
        with self.network_lock, closing(sqlite3.connect(self.database)) as db:
            now = time.time()
            old = db.execute("SELECT expires,body FROM responses WHERE url=?", (url,)).fetchone()
            if old and old[0] > now + (CACHE_TTL - 10 if refresh else 0):
                return old[1]
            until = db.execute("SELECT until FROM backoff WHERE resource=?", (resource,)).fetchone()
            if until and until[0] > now:
                if old and not refresh:
                    return old[1]
                raise ValueError("GitHub is rate limited. Try again after the limit resets.")
            headers = {
                "User-Agent": "Couchmix-Console",
                "Accept": "application/vnd.github+json" if resource != "raw" else "*/*",
            }
            try:
                with self.open(Request(url, headers=headers), timeout=12) as response:
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise ValueError("GitHub response is too large.")
                    if response.headers.get("X-RateLimit-Remaining") == "0":
                        self._backoff(db, resource, response.headers, now)
            except HTTPError as error:
                error.close()
                if error.code == 404 and optional:
                    data = None
                elif error.code in (403, 429):
                    self._backoff(db, resource, error.headers, now)
                    if old and not refresh:
                        return old[1]
                    raise ValueError("GitHub is rate limited. Try again later.") from error
                elif old and not refresh and error.code >= 500:
                    return old[1]
                else:
                    raise ValueError(f"GitHub returned HTTP {error.code}.") from error
            except (TimeoutError, URLError) as error:
                if old and not refresh:
                    return old[1]
                raise ValueError("GitHub is unavailable. Check the network and try again.") from error
            with db:
                db.execute("INSERT OR REPLACE INTO responses VALUES(?,?,?)", (url, now + CACHE_TTL, data))
                db.execute(
                    "DELETE FROM responses WHERE url IN (SELECT url FROM responses ORDER BY expires DESC LIMIT -1 OFFSET 256)"
                )
            return data

    @staticmethod
    def _backoff(db, resource, headers, now):
        try:
            until = max(float(headers.get("X-RateLimit-Reset", 0)), now + float(headers.get("Retry-After", 60)))
        except (ValueError, TypeError):
            until = now + 60
        with db:
            db.execute("INSERT OR REPLACE INTO backoff VALUES(?,?)", (resource, min(until, now + 86400)))

    def api(self, path, **kwargs):
        data = self.fetch(API + path, **kwargs)
        return json.loads(data) if data is not None else None

    def search(self, query):
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError("Invalid search query.")
        query = query.strip()
        if "/" in query:
            repo = self.api("/repos/" + repository(query), optional=True)
            return [tile(repo)] if repo else []
        criteria = " ".join(filter(None, (query, "topic:couchmix-game", "archived:false")))
        result = self.api("/search/repositories?" + urlencode({"q": criteria, "per_page": 24}))
        return [tile(r) for r in result["items"] if not r.get("private")]

    def release(self, repo, *, refresh=False):
        release = self.api(f"/repos/{repo}/releases/latest", optional=True, refresh=refresh)
        tag = release.get("tag_name") if release else None
        return tag, asset_for(release, repo)

    @staticmethod
    def fingerprint(asset):
        return "|".join(str(asset.get(k, "")) for k in ("id", "updated_at", "size", "digest"))

    def preview(self, repo, *, refresh=False):
        metadata = self.api("/repos/" + repo, optional=True)
        if not metadata:
            raise ValueError("Public GitHub repository not found.")
        game = tile(metadata)
        slug = game["repo"]
        tag, asset = self.release(slug, refresh=refresh)
        game.update(
            latest_tag=tag,
            installable=asset is not None,
            download_total=asset["size"] if asset else 0,
            asset_id=self.fingerprint(asset) if asset else None,
        )
        ref = quote(tag or metadata.get("default_branch", "HEAD"), safe="")
        base = f"{RAW}/{slug}/{ref}"
        # Optional artwork and descriptive metadata cannot make a native release uninstallable.
        try:
            raw = self.fetch(base + "/couchmix.json", limit=64 << 10, optional=True)
            info = json.loads(raw) if raw else {}
            if isinstance(info, dict):
                for field in ("title", "description"):
                    value = info.get(field)
                    if (
                        isinstance(value, str)
                        and value.strip()
                        and len(value) <= (256 if field == "title" else 2000)
                    ):
                        game[field] = value.strip()
                game["name"] = game["title"]
                players = info.get("players")
                if type(players) is int and 1 <= players <= 64:
                    game["players"] = players
        except (ValueError, OSError, RecursionError):
            pass
        for name in ("cover.png", "cover.jpg"):
            try:
                cover = self.cover(base + "/" + name)
                if cover:
                    game["cover_file"] = game["cover"] = str(cover)
                    break
            except (OSError, ValueError):
                continue
        return game

    def cover(self, url):
        path = self.covers / (hashlib.sha256(url.encode()).hexdigest() + Path(url).suffix)
        with self.cover_lock:
            if path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL:
                return path
            data = self.fetch(url, limit=2 << 20, optional=True)
            if not data or not data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                return None
            with tempfile.NamedTemporaryFile(dir=self.covers, delete=False) as tmp:
                try:
                    tmp.write(data)
                    tmp.flush()
                    os.replace(tmp.name, path)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)
            # Cache files can be opened directly by Qt. Bound their on-disk lifetime separately
            # from the JSON cache so years of browsing releases cannot consume game storage.
            used = 0
            files = sorted(self.covers.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
            for index, item in enumerate(files):
                used += item.stat().st_size
                if used > 64 << 20 or index >= 256:
                    item.unlink(missing_ok=True)
            return path

    def download(self, asset, path):
        size = asset["size"]
        if size + RESERVE > shutil.disk_usage(path.parent).free:
            raise ValueError("Insufficient space for the release download.")
        request = Request(asset["browser_download_url"], headers={"User-Agent": "Couchmix-Console"})
        remaining = size
        digest = hashlib.sha256()
        with self.open(request, timeout=30) as response, path.open("xb") as out:
            while remaining:
                chunk = response.read(min(1 << 20, remaining))
                if not chunk:
                    raise ValueError("Incomplete GitHub Release download.")
                out.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
            if response.read(1):
                raise ValueError("GitHub Release exceeds its published size.")
        if asset.get("digest") and asset["digest"] != "sha256:" + digest.hexdigest():
            raise ValueError("GitHub Release digest mismatch.")
