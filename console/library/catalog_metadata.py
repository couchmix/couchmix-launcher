"""Fetch visible catalog entries' display metadata, without installing games.

Keep network and filesystem work off the supervisor loop. Preview workers
use the cartridge fetcher's manifest and cover validation in a separate cache.
"""
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import fetch, urls, validate
from runner import manifest as mf


FRESH_SECONDS = 6 * 3600
RETRY_SECONDS = 60
MAX_WORKERS = 3
MAX_QUEUE = 24
MAX_CACHED_GAMES = 128
MAX_CACHE_BYTES = 64 << 20
COVER_NAME = re.compile(r"cover-[a-f0-9]{16}\.(?:png|jpg)")
STAGED_FILE = re.compile(r"(?:cover\.(?:png|jpg)(?:\.tmp-\d+)?|preview\.json\.tmp-\d+)")
EVICTED_DIR = re.compile(r"\.evict-[a-f0-9]{16}(?:-\d+)?")


def fresh_for(record):
    if not record.get("cover_retry"):
        return FRESH_SECONDS
    delay = record.get("cover_retry_seconds")
    return min(FRESH_SECONDS, max(RETRY_SECONDS, delay)) if type(delay) is int else RETRY_SECONDS


def read_record(directory, url):
    try:
        record = json.loads((directory / "preview.json").read_bytes())
        if (record.get("url") == url and isinstance(record.get("name"), str)
                and type(record.get("checked")) in (float, int)):
            if record.get("hardware") is not None:
                record["hardware"] = mf.parse_hardware(record["hardware"])
            cover = record.get("cover")
            if cover and (not isinstance(cover, str) or not COVER_NAME.fullmatch(cover)):
                return {}
            if cover and not (directory / cover).is_file():
                record.update(cover=None, cover_retry=True)
            return record
    except (OSError, ValueError, AttributeError, mf.Refused):
        pass
    return {}


def preview_cover(directory, reader, remote, previous):
    """Reuse verified artwork when only the signed manifest URL rotated."""
    cover_url = remote["cover_url"]
    prior_cover = previous.get("cover") if previous.get("cover_url") == cover_url else None
    if (cover_url and prior_cover and not previous.get("cover_retry")
            and previous.get("manifest_sha256") == remote["manifest_sha256"]
            and previous.get("base_url") == remote["base_url"]):
        return prior_cover, False
    embedded = remote.get("cover_bytes")
    staged, note = reader._fetch_cover(cover_url, remote["cover_note"], embedded=embedded, sync=False)
    if note and not remote.get("bare"):
        try:
            embedded = reader.fetch_embedded_cover(remote)
        except fetch.Fail:
            return prior_cover, True
        if embedded is not None:
            staged, note = reader._fetch_cover(None, None, embedded=embedded, sync=False)
    if not staged:
        return prior_cover if note else None, bool(note)
    path = directory / staged
    with path.open("rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:16]
    name = "cover-" + digest + path.suffix
    path.replace(directory / name)
    return name, False


def refresh(root, url, allow_private):
    """Worker entry point. A successful check replaces the cached preview."""
    gid = urls.game_id(url)
    directory = root / gid
    directory.mkdir(parents=True, exist_ok=True)
    previous = read_record(directory, url)
    reader = fetch.Fetch(SimpleNamespace(
        url=url, id=gid, library=str(root), downloads=str(root), stall=8, allow_private=allow_private,
    ))
    headers = {}
    final_url = previous.get("final_url")
    if (final_url and previous.get("base_url") and "bare" in previous and "hardware" in previous
            and not previous.get("cover_retry")):
        if previous.get("etag"):
            headers["If-None-Match"] = previous["etag"]
        elif previous.get("last_modified"):
            headers["If-Modified-Since"] = previous["last_modified"]
    prefer_bare = previous.get("bare", False)
    status, remote, info = reader.fetch_manifest(
        cond_headers=headers, cond_for_url=final_url, prefer_bare=prefer_bare,
    )
    if status == "not_modified" and headers and (
        info["final_url"] != final_url or info["base_url"] != previous["base_url"]
    ):
        # Identical bytes can point at different relative assets on a new
        # release. Parse a fresh copy using the current redirect chain.
        status, remote, info = reader.fetch_manifest(prefer_bare=prefer_bare)
        headers = {}
    if status == "not_modified":
        if not headers:
            raise fetch.Fail("interrupted", "unexpected 304 for a catalog entry")
        record = previous
    else:
        meta = validate.page_meta(remote["manifest"], url)
        cover, retry = preview_cover(directory, reader, remote, previous)
        record = dict(url=url, name=meta["name"], description=meta["description"],
                      kind=remote["kind"], addon_for=remote["addon_for"], bare=bool(remote.get("bare")),
                      hardware=remote["hardware"],
                      cover=cover, cover_retry=retry, cover_url=remote["cover_url"], final_url=info["final_url"],
                      base_url=info["base_url"], manifest_sha256=remote["manifest_sha256"],
                      etag=info["etag"] or info["weak_etag"],
                      last_modified=info["last_modified"])
        if retry:
            same_failure = previous.get("cover_retry") and previous.get("cover_url") == remote["cover_url"]
            record["cover_retry_seconds"] = min(2 * fresh_for(previous), FRESH_SECONDS) if same_failure else RETRY_SECONDS
    record["checked"] = time.time()
    fetch.write_json_atomic(directory / "preview.json", record)
    # A killed worker can leave a staged cover, an atomic-write temp, or
    # an older hashed cover. Only this URL's worker writes its directory.
    for old in directory.iterdir():
        if old.name != record["cover"] and (COVER_NAME.fullmatch(old.name) or STAGED_FILE.fullmatch(old.name)):
            old.unlink(missing_ok=True)


class CatalogMetadata:
    def __init__(self, library):
        self.library = library
        self.root = Path(library.root).absolute().parent / "catalog-previews"
        self.lock = threading.Lock()
        self.prune_lock = threading.Lock()
        self.cache = collections.OrderedDict()
        self.waiting = collections.OrderedDict()
        self.running = {}  # URL -> child process or None while loading from disk
        self.closed = False

    def get(self, url):
        """Immediately return what is known, scheduling missing or stale metadata."""
        with self.lock:
            expiry, data = self.cache.get(url, (0, {}))
            if data:
                self.cache.move_to_end(url)
            if self.closed or expiry > time.monotonic() or url in self.running:
                return data
            self.waiting[url] = None
            # Re-reading a visible row promotes even work that was already queued.
            self.waiting.move_to_end(url)
            if len(self.waiting) > MAX_QUEUE:
                self.waiting.popitem(last=False)
            if len(self.running) < MAX_WORKERS:
                self._start_next()
            return data

    def _start_next(self):
        if self.waiting and not self.closed:
            url, _ = self.waiting.popitem(last=True)
            self.running[url] = None
            threading.Thread(target=self._load, args=(url,), daemon=True, name="catalog-preview").start()

    def _cache(self, url, record, ttl):
        data = {"available": False}
        if record:
            cover = record.get("cover")
            cover_path = self.root / urls.game_id(url) / cover if cover else None
            # An add-on's row can say so (Browse's "Add-on"); installing
            # one is the same add as a game's.
            data = dict(name=record["name"], description=record.get("description"),
                        cover_file=str(cover_path) if cover_path and cover_path.is_file() else None,
                        available=True, kind="addon" if record.get("kind") == "addon" else "game",
                        addon_for=record.get("addon_for") if record.get("kind") == "addon" else None)
            if "hardware" in record:
                data["hardware"] = record["hardware"]
        with self.lock:
            if self.closed:
                return
            previous = self.cache.get(url)
            self.cache[url] = (time.monotonic() + ttl, data)
            self.cache.move_to_end(url)
            if len(self.cache) > MAX_CACHED_GAMES:
                self.cache.popitem(last=False)
        if previous is None or previous[1] != data:
            self.library.sup.broadcast({"event": "catalog_metadata_changed", "manifest": url})

    def _load(self, url):
        directory = self.root / urls.game_id(url)
        record = {}
        try:
            record = read_record(directory, url)
            if record:
                age = time.time() - record["checked"]
                interval = fresh_for(record)
                ttl = interval - age if "hardware" in record and 0 <= age < interval else 0
                self._cache(url, record, ttl)
                if ttl:
                    return
            cmd = [sys.executable, __file__, str(self.root), url]
            if getattr(self.library.sup.args, "allow_private", False):
                cmd.append("--allow-private")
            with self.lock:
                if self.closed:
                    return
            with subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
                with self.lock:
                    self.running[url] = proc
                    if self.closed:
                        proc.kill()
                try:
                    proc.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                succeeded = proc.returncode == 0
            if succeeded:
                record = read_record(directory, url)
            self._cache(url, record, fresh_for(record) if succeeded and record else RETRY_SECONDS)
        except (OSError, ValueError, KeyError, TypeError):
            self._cache(url, record, RETRY_SECONDS)
        else:
            try:
                self._trim()
            except OSError as exc:
                self.library.sup.events.write("catalog_preview_trim_failed", error=str(exc))
        finally:
            with self.lock:
                self.running.pop(url, None)
                self._start_next()

    def _remove_trash(self, directory):
        try:
            shutil.rmtree(directory)
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.library.sup.events.write("catalog_preview_trim_failed", path=str(directory), error=str(exc))

    def _trim(self):
        """Bound the on-disk cache, evicting the oldest checked previews first."""
        with self.prune_lock:
            if not self.root.is_dir():
                return
            rows = []
            for directory in self.root.iterdir():
                try:
                    if not stat.S_ISDIR(directory.lstat().st_mode):
                        continue
                    if EVICTED_DIR.fullmatch(directory.name):
                        self._remove_trash(directory)
                        continue
                    if not re.fullmatch(r"[a-f0-9]{16}", directory.name):
                        continue
                    newest = size = 0
                    for item in directory.iterdir():
                        try:
                            info = item.lstat()
                        except FileNotFoundError:
                            continue  # a worker renamed its temp or removed an old cover
                        if stat.S_ISREG(info.st_mode):
                            newest = max(newest, info.st_mtime)
                            size += info.st_size
                    rows.append((newest, directory, size))
                except FileNotFoundError:
                    continue
            total = sum(size for _, _, size in rows)
            count = len(rows)
            for _, directory, size in sorted(rows):
                if total <= MAX_CACHE_BYTES and count <= MAX_CACHED_GAMES:
                    break
                with self.lock:
                    if any(urls.game_id(url) == directory.name for url in self.running):
                        continue
                    # Reclaim abandoned trash on the next trim, including
                    # if another version of the same preview now exists.
                    trash = directory.with_name(f".evict-{directory.name}-{time.time_ns()}")
                    try:
                        directory.rename(trash)
                    except FileNotFoundError:
                        continue
                    for url in list(self.cache):
                        if urls.game_id(url) == directory.name:
                            del self.cache[url]
                self._remove_trash(trash)
                total -= size
                count -= 1

    def close(self):
        with self.lock:
            self.closed = True
            self.waiting.clear()
            for proc in self.running.values():
                if proc is not None:
                    proc.kill()


if __name__ == "__main__":
    try:
        refresh(Path(sys.argv[1]), sys.argv[2], "--allow-private" in sys.argv[3:])
    except (OSError, ValueError, fetch.Fail):
        sys.exit(1)
