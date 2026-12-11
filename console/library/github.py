"""Anonymous, cached repository discovery and GitHub Release downloads."""

import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from updater.artifacts import semver_key
from runner.architecture import LINUX, asset_target, host_arch, normalize_arch
from runner.saves import available_space

from .registry import repository

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
CACHE_TTL = 900
MAX_BACKOFF = 86400
# One anonymous request lists this many recent releases for both channels.
RELEASE_PAGE = 20
CHANNELS = ("stable", "prerelease")
RESOURCE_HOSTS = {
    "github.com",
    "api.github.com",
    "raw.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
}


class ReleaseError(ValueError):
    """A release or network error that can be presented and retried on the TV."""

    def __init__(self, kind, detail, *, available_arches=()):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.available_arches = available_arches


def raw_base(repo, ref):
    if (
        not isinstance(ref, str)
        or not ref
        or len(ref) > 1024
        or not ref.isprintable()
        or "\\" in ref
        or any(part in ("", ".", "..") for part in ref.split("/"))
    ):
        raise ValueError("Invalid GitHub ref.")
    return f"{RAW}/{repository(repo)}/{quote(ref, safe='/')}"


class _DeferredRedirect(Exception):
    """Follow this validated URL once the poller has another request slot."""


class GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in RESOURCE_HOSTS:
            raise ValueError("GitHub redirected to an unsupported download host.")
        if getattr(req, "defer_redirects", False):
            fp.close()
            raise _DeferredRedirect(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def newer(a, b):
    """Whether SemVer tag a ranks above b; None when either isn't SemVer."""
    ka, kb = semver_key(a), semver_key(b)
    if ka is None or kb is None:
        return None
    return ka > kb


def assets_by_arch(release, repo, *, allow_prerelease=False):
    """The preferred uploaded archive for each native target and for web."""
    if (not isinstance(release, dict) or release.get("draft")
            or (release.get("prerelease") and not allow_prerelease)
            or not isinstance(release.get("assets"), list)):
        return {}
    assets = {}
    for asset in release["assets"]:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        url = asset.get("browser_download_url")
        if (not isinstance(name, str) or not isinstance(url, str)
                or asset.get("state", "uploaded") != "uploaded"
                or not name.lower().endswith((".tar.gz", ".zip"))
                or type(asset.get("size")) is not int or asset["size"] <= 0):
            continue
        arch = asset_target(name)
        if not arch:
            continue
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if (parsed.scheme != "https" or parsed.netloc != "github.com"
                or not parsed.path.lower().startswith("/" + repo.lower() + "/releases/download/")):
            continue
        assets.setdefault(arch, []).append(asset)
    # Prefer explicit Linux builds to legacy bare aarch64, then prefer tarballs.
    def preference(asset):
        name = asset["name"]
        return not LINUX.search(name), not name.lower().endswith(".tar.gz"), name

    return {arch: min(items, key=preference) for arch, items in assets.items()}


def asset_for(release, repo, arch=None, *, allow_prerelease=False):
    arch = normalize_arch(arch) if arch is not None else host_arch()
    assets = assets_by_arch(release, repo, allow_prerelease=allow_prerelease)
    return assets.get(arch) or assets.get("web")


def _tag(release):
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if isinstance(tag, str) and 0 < len(tag) <= 256 and tag.isprintable():
        return tag
    return None


def release_entry(release, repo, order=0, *, arch=None):
    """An installable release with its tag, pre-release flag and compatible asset, or None."""
    tag = _tag(release)
    asset = asset_for(release, repo, arch, allow_prerelease=True) if tag else None
    if not asset:
        return None
    published = release.get("published_at") or release.get("created_at") or ""
    return {
        "tag": tag,
        "prerelease": bool(release.get("prerelease")),
        "asset": asset,
        "size": asset["size"],
        "published_at": published if isinstance(published, str) else "",
        "order": order,
    }


def newest_first(entries):
    """SemVer precedence when every tag is SemVer, else the newest published
    first (GitHub's own list order breaking ties)."""
    by_list = sorted(entries, key=lambda e: e["order"])
    by_date = sorted(by_list, key=lambda e: e["published_at"], reverse=True)
    if all(semver_key(e["tag"]) is not None for e in by_date):
        return sorted(by_date, key=lambda e: semver_key(e["tag"]), reverse=True)
    return by_date


def is_newer(entry, other):
    """Whether one release is newer than another: by SemVer when both tags
    are, else by publication time, else by GitHub's list order."""
    by_version = newer(entry["tag"], other["tag"])
    if by_version is not None:
        return by_version
    if entry["published_at"] and other["published_at"] and entry["published_at"] != other["published_at"]:
        return entry["published_at"] > other["published_at"]
    return entry["order"] < other["order"]


def compact_releases(data):
    """Keep only what release selection reads, so the cached page stays small."""
    releases = json.loads(data)
    if not isinstance(releases, list):
        raise ValueError("GitHub returned an unexpected release list.")
    keep = ("id", "name", "state", "size", "browser_download_url", "updated_at", "digest")
    out = []
    for release in releases:
        if not isinstance(release, dict):
            continue
        assets = release.get("assets") if isinstance(release.get("assets"), list) else []
        out.append({
            **{k: release.get(k) for k in ("tag_name", "draft", "prerelease", "published_at", "created_at")},
            "assets": [{k: a.get(k) for k in keep if k in a} for a in assets if isinstance(a, dict)],
        })
    return json.dumps(out, separators=(",", ":")).encode()


def tile(repo):
    slug = repository(repo["full_name"])
    name = repo.get("name") or slug.rsplit("/", 1)[1]
    ref = repo.get("default_branch") or "HEAD"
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
        cover_ref=ref,
    )


class GitHub:
    def __init__(self, meta, opener=None, *, arch=None):
        self.arch = normalize_arch(arch) if arch is not None else host_arch()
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
                DELETE FROM responses WHERE url LIKE 'https://raw.githubusercontent.com/%'
                    AND url NOT LIKE '%/couchmix.json';
            """)

    @contextmanager
    def request(self, url, *, metadata=False, timeout=12, defer_redirects=False, range_start=0):
        headers = {
            "User-Agent": "Couchmix-Console",
            "Accept": "application/vnd.github+json" if metadata else "*/*",
        }
        try:
            if range_start:
                headers["Range"] = f"bytes={range_start}-"
            req = Request(url, headers=headers)
            req.defer_redirects = defer_redirects
            with self.open(req, timeout=timeout) as response:
                yield response
        except HTTPError as error:
            with error:
                if error.code == 404:
                    raise ReleaseError(
                        "not_found", "GitHub could not find this public repository or release."
                    ) from error
                if error.code == 429 or (
                    error.code == 403
                    and (
                        error.headers.get("X-RateLimit-Remaining") == "0"
                        or error.headers.get("Retry-After")
                        or b"rate limit" in error.read(2048).lower()
                    )
                ):
                    raise ReleaseError("rate_limited", "GitHub is rate limited. Try again later.") from error
                if error.code == 403:
                    raise ReleaseError("forbidden", "GitHub refused access to this resource.") from error
                raise ReleaseError(
                    "offline" if error.code >= 500 else "http_error", f"GitHub returned HTTP {error.code}."
                ) from error
        except (TimeoutError, ConnectionError, URLError, HTTPException) as error:
            raise ReleaseError("offline", "GitHub is unavailable. Check the network and try again.") from error

    def fetch(self, url, **kwargs):
        body, _ = self._fetch_with_time(url, **kwargs)
        return body

    def _fetch_with_time(self, url, *, limit=2 << 20, refresh=False, optional=False, transform=None,
                         defer_redirects=False, claim_request=None):
        """Return the body and the wall time it was fetched, including for offline cache hits."""
        # Only API JSON and the small raw manifest enter SQLite. Artwork has its own disk cache.
        resource = "raw"
        if url.startswith(API + "/"):
            resource = "search" if "/search/repositories?" in url else "core"
        with self.network_lock, closing(sqlite3.connect(self.database)) as db:
            now = time.time()
            old = db.execute("SELECT expires,body FROM responses WHERE url=?", (url,)).fetchone()
            if old:
                fetched_at = old[0] - CACHE_TTL
                if fetched_at > now:
                    old = None  # The clock moved back since this response was cached.
                elif now - fetched_at < (10 if refresh else CACHE_TTL):
                    return old[1], fetched_at
            until = db.execute("SELECT until FROM backoff WHERE resource=?", (resource,)).fetchone()
            if until and now < until[0] <= now + MAX_BACKOFF:
                if old and not refresh:
                    return old[1], fetched_at
                raise ReleaseError("rate_limited", "GitHub is rate limited. Try again after the limit resets.")
            try:
                if claim_request is not None:
                    claim_request()
                with self.request(url, metadata=resource != "raw", defer_redirects=defer_redirects) as response:
                    data = response.read(limit + 1)
                    if len(data) > limit:
                        raise ValueError("GitHub response is too large.")
                    if response.headers.get("X-RateLimit-Remaining") == "0":
                        self._backoff(db, resource, response.headers, now)
                if transform is not None:
                    data = transform(data)
            except ReleaseError as error:
                if error.kind == "rate_limited":
                    self._backoff(db, resource, error.__cause__.headers, now)
                if error.kind == "not_found" and optional:
                    data = None
                elif old and not refresh and error.kind in ("rate_limited", "offline"):
                    return old[1], fetched_at
                else:
                    raise
            with db:
                db.execute("INSERT OR REPLACE INTO responses VALUES(?,?,?)", (url, now + CACHE_TTL, data))
                db.execute(
                    "DELETE FROM responses WHERE url IN (SELECT url FROM responses ORDER BY expires DESC LIMIT -1 OFFSET 256)"
                )
            return data, now

    @staticmethod
    def _backoff(db, resource, headers, now):
        try:
            until = max(float(headers.get("X-RateLimit-Reset", 0)), now + float(headers.get("Retry-After", 60)))
        except (ValueError, TypeError):
            until = now + 60
        with db:
            db.execute("INSERT OR REPLACE INTO backoff VALUES(?,?)", (resource, min(until, now + MAX_BACKOFF)))

    def api(self, path, **kwargs):
        data, _ = self._api_with_time(path, **kwargs)
        return data

    def _api_with_time(self, path, *, before_next_request=None, **kwargs):
        url = API + path
        visited = set()
        while True:
            try:
                data, fetched_at = self._fetch_with_time(url, defer_redirects=before_next_request is not None, **kwargs)
                return (json.loads(data) if data is not None else None), fetched_at
            except _DeferredRedirect as redirect:
                visited.add(url)
                url, = redirect.args
                if url in visited or len(visited) > GitHubRedirect.max_redirections:
                    raise ValueError("Too many GitHub redirects.") from redirect
                # Interactive requests can use the client while the poller waits.
                before_next_request()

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

    def releases(self, repo, *, channel="stable", tag=None, refresh=False, before_next_request=None, claim_request=None):
        """List recent installable releases and select the channel's release or an explicit tag.

        A full page of prereleases can require a second request for Stable.
        The poller waits for its next slot before any follow-up, including redirects,
        and claims the slot only when the client is ready to send a request.

        {"selected", "entries" (newest first), "stable", "prerelease" (the
        newest of each), "has_prereleases", "latest_prerelease_tag",
        "newest_tag" (any release, installable or not), "checked_at"
        (the oldest response used to choose this release)}."""
        if channel not in CHANNELS:
            raise ValueError("The release channel must be stable or prerelease.")
        observations = []

        def release_api(path, **kwargs):
            if observations and before_next_request is not None:
                before_next_request()
            data, fetched_at = self._api_with_time(path, optional=True, refresh=refresh,
                                                   before_next_request=before_next_request,
                                                   claim_request=claim_request, **kwargs)
            observations.append(fetched_at)
            return data

        raw = release_api(
            f"/repos/{repo}/releases?per_page={RELEASE_PAGE}",
            limit=8 << 20,
            transform=compact_releases,
        )
        raw = raw if isinstance(raw, list) else []
        entries = [e for i, r in enumerate(raw) for e in [release_entry(r, repo, i, arch=self.arch)] if e]
        stables = [e for e in entries if not e["prerelease"]]
        listed = [r for r in raw if isinstance(r, dict) and not r.get("draft")]
        if (
            channel == "stable"
            and tag is None
            and len(raw) >= RELEASE_PAGE
            and not any(not r.get("prerelease") for r in listed)
        ):
            # A busy pre-release stream can push every stable release off page one.
            latest = release_api(f"/repos/{repo}/releases/latest")
            if _tag(latest) and not latest.get("draft") and not latest.get("prerelease"):
                listed.append(latest)
            entry = release_entry(latest, repo, len(raw), arch=self.arch)
            if entry and not entry["prerelease"]:
                entries.append(entry)
                stables.append(entry)
        ordered = newest_first(entries)
        stable = (newest_first(stables) or [None])[0]
        prereleases = [e for e in ordered if e["prerelease"]]
        prerelease = (newest_first(prereleases) or [None])[0]
        # The newest of each kind, compared directly: the stable choice is the
        # same on either channel, even when tags mix SemVer and other forms.
        ahead = prerelease is not None and (stable is None or is_newer(prerelease, stable))
        if tag is not None:
            selected = next((e for e in entries if e["tag"] == tag), None)
            # A listed release without a compatible build needs no second request.
            if selected is None and not any(_tag(r) == tag for r in listed):
                release = release_api(f"/repos/{repo}/releases/tags/{quote(tag, safe='')}")
                if _tag(release) == tag and not release.get("draft"):
                    listed.append(release)
                    selected = release_entry(release, repo, len(raw), arch=self.arch)
        elif channel == "stable":
            selected = stable
        else:
            selected = prerelease if ahead else stable
        pending = prerelease["tag"] if channel == "stable" and ahead else None
        newest = next((t for r in listed for t in [_tag(r)] if t), None)
        # Cache the API response by URL. Resolve compatibility per console,
        # including for an explicitly requested older tag or a cached page.
        available = set()
        if selected is None:
            for release in listed:
                if _tag(release) and (tag is None or _tag(release) == tag):
                    available.update(assets_by_arch(release, repo, allow_prerelease=True))
        unsupported = bool(available and self.arch not in available and "web" not in available)
        return {
            "unsupported_arch": unsupported,
            "available_arches": sorted(available) if unsupported else [],
            "checked_at": min(observations),
            "selected": selected,
            "entries": ordered,
            "stable": stable,
            "prerelease": prerelease,
            "has_prereleases": prerelease is not None,
            "latest_prerelease_tag": pending,
            "newest_tag": newest,
        }

    def release(self, repo, *, channel="stable", tag=None, refresh=False):
        """The installable release for a channel or tag, as release_entry, or None."""
        return self.releases(repo, channel=channel, tag=tag, refresh=refresh)["selected"]

    @staticmethod
    def fingerprint(asset):
        return "|".join(str(asset.get(k, "")) for k in ("id", "updated_at", "size", "digest"))

    def preview(self, repo, *, channel="stable", refresh=False):
        metadata = self.api("/repos/" + repo, optional=True)
        if not metadata:
            raise ReleaseError("not_found", "Public GitHub repository not found.")
        game = tile(metadata)
        slug = game["repo"]
        found = self.releases(slug, channel=channel, refresh=refresh)
        chosen = found["selected"]
        asset = chosen["asset"] if chosen else None
        game.update(
            channel=channel,
            release_checked_at=found["checked_at"],
            latest_tag=chosen["tag"] if chosen else None,
            latest_prerelease=bool(chosen and chosen["prerelease"]),
            latest_prerelease_tag=found["latest_prerelease_tag"],
            has_prereleases=found["has_prereleases"],
            releases=[
                {k: e[k] for k in ("tag", "prerelease", "size", "published_at")}
                for e in found["entries"][:RELEASE_PAGE]
            ],
            installable=asset is not None,
            release_status="unsupported_arch" if found["unsupported_arch"] else None,
            available_arches=found["available_arches"],
            download_total=asset["size"] if asset else 0,
            asset_id=self.fingerprint(asset) if asset else None,
        )
        # A pre-release-only repository still shows its own title and artwork.
        ref = (
            game["latest_tag"]
            or found["latest_prerelease_tag"]
            or found["newest_tag"]
            or metadata.get("default_branch")
            or "HEAD"
        )
        try:
            base = raw_base(slug, ref)
        except ValueError:
            # A tag raw.githubusercontent.com can't address: the default branch's artwork.
            ref = "HEAD"
            base = raw_base(slug, ref)
        # Optional artwork and descriptive metadata cannot make a release uninstallable.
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
                if type(players) is int and 1 <= players <= 8:
                    game["players"] = players
        except (ValueError, OSError, RecursionError):
            pass
        cover = self.tile_cover(slug, ref)
        if cover:
            game["cover_file"] = game["cover"] = cover
        return game

    def tile_cover(self, repo, ref):
        base = raw_base(repo, ref)
        urls = [base + "/" + name for name in ("cover.png", "cover.jpg", "cover.jpeg")]
        for url in urls:
            try:
                path = self._cover(url)
            except (OSError, ValueError):
                # The untried JPG can still be cached when the PNG request fails offline.
                for candidate in map(self._cover_path, urls):
                    try:
                        if candidate.stat().st_size:
                            return str(candidate)
                    except FileNotFoundError:
                        continue
                return None
            if path:
                return str(path)
        return None

    def _cover_path(self, url):
        return self.covers / (hashlib.sha256(url.encode()).hexdigest() + Path(url).suffix)

    def _cover(self, url):
        path = self._cover_path(url)
        with self.cover_lock:
            try:
                st = path.stat()
            except FileNotFoundError:
                st = None
            if st and time.time() - st.st_mtime < CACHE_TTL:
                return path if st.st_size else None
            try:
                with self.request(url) as response:
                    data = response.read((2 << 20) + 1)
                if len(data) > 2 << 20 or not data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                    data = b""
            except ReleaseError as error:
                if error.kind == "not_found":
                    data = b""  # a TTL-limited negative cache entry
                elif st and st.st_size and error.kind in ("offline", "rate_limited"):
                    return path
                else:
                    raise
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
            return path if data else None

    def download(self, asset, path, progress=None):
        size = asset["size"]
        remaining = size

        def check_space():
            if remaining > available_space(path.parent):
                raise ReleaseError("no_space", "Insufficient space for the release download.")

        check_space()
        digest = hashlib.sha256()
        if progress:
            progress("downloading", 0, size)
        last_report = time.monotonic()
        with self.request(asset["browser_download_url"], timeout=30) as response, path.open("xb") as out:
            while remaining:
                chunk = response.read(min(1 << 20, remaining))
                if not chunk:
                    raise ReleaseError("offline", "Incomplete GitHub Release download.")
                check_space()
                out.write(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
                now = time.monotonic()
                if progress and (remaining == 0 or now - last_report >= 0.2):
                    progress("downloading", size - remaining, size)
                    last_report = now
            if response.read(1):
                raise ReleaseError("bad_archive", "GitHub Release exceeds its published size.")
        check_space()  # Account for the final buffered write and filesystem block rounding.
        if asset.get("digest") and asset["digest"] != "sha256:" + digest.hexdigest():
            raise ReleaseError("bad_archive", "GitHub Release digest mismatch.")
