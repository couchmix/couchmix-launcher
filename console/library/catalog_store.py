"""Followed catalogs. Persist each publisher's last valid JSON beside a small
subscription index. Only opened catalogs need their entries parsed. The
supervisor lock protects the index and view cache. Snapshot reads and
network refreshes have independent workers. Disk writes use the library's
ordered writer.
"""

import collections
import json
import os
import threading
import time
from urllib.parse import urlsplit

from library import catalog, fetch, urls
from library.catalog_metadata import CatalogMetadata
from runner import hardware


REFRESH_INTERVAL = 6 * 3600
RETRY_INTERVAL = 60
CACHED_CATALOGS = 3
PAGE_SIZE = 6
MAX_PAGE = 24


class CatalogStore:
    def __init__(self, library):
        self.library = library
        self.sup = library.sup
        self.directory = os.path.join(os.path.dirname(os.path.abspath(library.root)), "catalogs")
        self.index = os.path.join(self.directory, "sources.json")
        self.sources = {}
        self.entries = collections.OrderedDict()
        self.queues = {}  # operation -> queue served by its worker
        self.metadata = CatalogMetadata(library)
        self._load_sources()

    @staticmethod
    def _source(url):
        path = urlsplit(url)
        name = path.hostname
        if name == "github.com" and path.path.endswith("/releases/latest/download/catalog.json"):
            name = path.path.split("/releases/", 1)[0].strip("/")
        return {"id": urls.game_id(url), "url": url, "name": name, "description": "",
                "count": 0, "checked_at": 0, "attempt": 0, "generation": 0, "work": set(), "error": None}

    def _snapshot_path(self, cid):
        return os.path.join(self.directory, cid + ".json")

    def _load_sources(self):
        try:
            with open(self.index, "rb") as f:
                rows = json.load(f)
            if not isinstance(rows, list):
                raise ValueError("expected a list of subscriptions")
        except FileNotFoundError:
            return
        except (OSError, ValueError, RecursionError) as exc:
            self.sup.events.write("catalogs_read_failed", error=str(exc))
            return
        for row in rows:
            try:
                source = self._source(urls.normalize(row["url"]))
                if isinstance(row.get("name"), str) and isinstance(row.get("description"), str):
                    source.update(name=row["name"], description=row["description"])
                if type(row.get("count")) is int and row["count"] >= 0:
                    source["count"] = row["count"]
                # A crash can leave the new snapshot on disk while the
                # index still holds the previous summary or a placeholder.
                try:
                    source["checked_at"] = os.path.getmtime(self._snapshot_path(source["id"]))
                except OSError:
                    source["count"] = 0
                self.sources[source["id"]] = source
            except (TypeError, KeyError, ValueError):
                continue

    def _persist_sources(self):
        rows = [{k: source[k] for k in ("url", "name", "description", "count")}
                for source in self.sources.values()]
        self.library.writer.write(self.index, json.dumps(rows, ensure_ascii=False).encode())

    @staticmethod
    def _summary(source):
        out = {k: source[k] for k in ("id", "url", "name", "description", "count", "error")}
        out["loading"] = bool(source["work"])
        return out

    def _changed(self, cid):
        self.sup.broadcast({"event": "catalogs_changed", "id": cid})

    @staticmethod
    def _due(source):
        last, interval = ((source["attempt"], RETRY_INTERVAL) if source["error"] else
                          (source["checked_at"], REFRESH_INTERVAL))
        elapsed = time.time() - last
        return elapsed < 0 or elapsed >= interval

    def _queue(self, source, refresh):
        if self.library.closing:
            return
        was_loading = bool(source["work"])
        if source["id"] not in self.entries and source["checked_at"] > 0:
            self._schedule(source, "snapshot")
        if refresh:
            self._schedule(source, "fetch")
        if not was_loading and source["work"]:
            self._changed(source["id"])

    def _schedule(self, source, operation):
        if operation in source["work"]:
            return
        source["work"].add(operation)
        if operation in self.queues:
            self.queues[operation].append(source)
        else:
            self.queues[operation] = collections.deque([source])
            threading.Thread(target=self._run, args=(operation,), daemon=True,
                             name="catalog-" + operation).start()

    def _adopt(self, source, doc):
        cid = source["id"]
        source.update(name=doc["name"], description=doc["description"], count=len(doc["games"]))
        self.entries[cid] = doc["games"]
        self.entries.move_to_end(cid)
        if len(self.entries) > CACHED_CATALOGS:
            self.entries.popitem(last=False)

    def _run(self, operation):
        while True:
            with self.sup.lock:
                queue = self.queues[operation]
                if not queue or self.library.closing:
                    del self.queues[operation]
                    return
                source = queue.popleft()
                cid, url = source["id"], source["url"]
                if self.sources.get(cid) is not source:
                    continue
                generation = source["generation"]
            doc = error = None
            try:
                if operation == "snapshot":
                    doc = self._read_snapshot(cid, url)
                else:
                    doc, raw = catalog.fetch_catalog(url, allow_private=getattr(self.sup.args, "allow_private", False))
            except Exception as exc:
                kind = exc.kind if isinstance(exc, fetch.Fail) else "catalog_error"
                error = {"kind": kind, "detail": str(exc)}
            with self.sup.lock:
                if self.library.closing or self.sources.get(cid) is not source:
                    continue
                source["work"].remove(operation)
                if operation == "snapshot":
                    self._restore_snapshot(source, doc, generation)
                elif error:
                    source.update(attempt=time.time(), error=error)
                else:
                    self._publish(source, doc, raw)
                self._changed(cid)

    def _read_snapshot(self, cid, url):
        # A recently refreshed shelf can leave the LRU before its newest
        # snapshot is durable. Wait on the disk worker, outside the loop.
        self.library.writer.flush()
        with open(self._snapshot_path(cid), "rb") as f:
            return catalog.parse_catalog(f.read(catalog.CATALOG_MAX + 1), url)

    def _restore_snapshot(self, source, doc, generation):
        # A refresh that finished during this read already published a
        # newer view, even if the LRU has since evicted it.
        if generation != source["generation"]:
            return
        if doc is None:
            source["checked_at"] = 0
            if self._due(source):
                self._schedule(source, "fetch")
            return
        stale_summary = (source["name"] != doc["name"] or source["description"] != doc["description"] or
                         source["count"] != len(doc["games"]))
        self._adopt(source, doc)
        if stale_summary:
            self._persist_sources()

    def _publish(self, source, doc, raw):
        self._adopt(source, doc)
        source.update(checked_at=time.time(), attempt=0, error=None)
        source["generation"] += 1
        self.library.writer.write(self._snapshot_path(source["id"]), raw)
        self.library.writer.after(lambda: None)  # the index cannot overtake its snapshot
        self._persist_sources()

    def cmd_catalogs(self, msg):
        return {"ok": True, "catalogs": [self._summary(source) for source in self.sources.values()]}

    def cmd_follow_catalog(self, msg):
        try:
            raw = msg.get("url")
            url = urls.normalize(urls.catalog_source(raw) or raw)
            if len(url) > 4096:
                raise urls.BadURL("too_long", "catalog address is too long")
        except urls.BadURL as exc:
            return {"ok": False, "error": "bad_url", "reason": exc.reason, "detail": exc.detail}
        cid = urls.game_id(url)
        source = self.sources.get(cid)
        duplicate = source is not None
        if source is None:
            os.makedirs(self.directory, exist_ok=True)
            self.library.writer.dirty(os.path.dirname(self.directory))
            source = self._source(url)
            self.sources[cid] = source
            self._persist_sources()
        if not duplicate or self._due(source):
            self._queue(source, refresh=True)
        return {"ok": True, "id": cid, "catalog": self._summary(source), "duplicate": duplicate}

    def follow_detected(self, raw_url, raw=None):
        """Follow a catalog discovered during a link fetch, adopting its already-fetched snapshot."""
        try:
            url = urls.normalize(urls.catalog_source(raw_url) or raw_url)
            if len(url) > 4096:
                raise urls.BadURL("too_long", "catalog address is too long")
        except urls.BadURL as exc:
            return {"ok": False, "error": "bad_url", "reason": exc.reason, "detail": exc.detail}
        cid = urls.game_id(url)
        source = self.sources.get(cid)
        duplicate = source is not None
        if source is None:
            os.makedirs(self.directory, exist_ok=True)
            self.library.writer.dirty(os.path.dirname(self.directory))
            source = self._source(url)
            self.sources[cid] = source
        doc = None
        if isinstance(raw, (bytes, bytearray)):
            try:
                doc = catalog.parse_catalog(bytes(raw), url)
            except Exception:  # noqa: BLE001
                doc = None
        if doc is not None:
            self._publish(source, doc, bytes(raw))
            self._changed(cid)
        else:
            if not duplicate:
                self._persist_sources()
            if not duplicate or self._due(source):
                self._queue(source, refresh=True)
            else:
                self._changed(cid)
        return {"ok": True, "id": cid, "catalog": self._summary(source), "duplicate": duplicate}

    def cmd_refresh_catalog(self, msg):
        cid = msg.get("id")
        source = self.sources.get(cid)
        if source is None:
            return {"ok": False, "id": cid, "error": "no_such_catalog"}
        self._queue(source, refresh=True)
        return {"ok": True, "id": cid, "catalog": self._summary(source)}

    def cmd_catalog(self, msg):
        cid = msg.get("id")
        offset, limit = msg.get("offset", 0), msg.get("limit", PAGE_SIZE)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= MAX_PAGE:
            return {"ok": False, "id": cid, "offset": offset, "error": "bad_range"}
        source = self.sources.get(cid)
        if source is None:
            return {"ok": False, "id": cid, "offset": offset, "error": "no_such_catalog"}
        due = self._due(source)
        if due or (source["checked_at"] and cid not in self.entries):
            self._queue(source, refresh=due)
        rows = []
        if cid in self.entries:
            self.entries.move_to_end(cid)
            for entry in self.entries[cid][offset:offset + limit]:
                url = entry["manifest"]
                gid = urls.game_id(urls.manifest_url(url))
                rec = self.library.games.get(gid)
                if rec:
                    meta = {"name": rec["name"], "description": rec.get("description"),
                            "state": rec["state"], "cover_file": self.library.cover_file(rec),
                            "kind": "addon" if rec.get("kind") == "addon" else "game",
                            "addon_for": (rec.get("validation") or {}).get("addon_for")}
                    compat = self.library.hardware_compat(rec)
                else:
                    meta = self.metadata.get(url)
                    compat = None
                    if "hardware" in meta and meta.get("kind") != "addon":
                        compat = hardware.evaluate(meta["hardware"], getattr(self.sup, "hardware_profile", None))
                rows.append({**entry, "id": gid, **meta, "hardware_compat": compat})
        return {"ok": True, "id": cid, "catalog": self._summary(source), "offset": offset, "games": rows}

    def cmd_unfollow_catalog(self, msg):
        cid = msg.get("id")
        if cid not in self.sources:
            return {"ok": False, "id": cid, "error": "no_such_catalog"}
        del self.sources[cid]
        self.entries.pop(cid, None)
        self._persist_sources()

        def remove_snapshot():
            try:
                os.unlink(self._snapshot_path(cid))
                self.library.writer.dirty(self.directory)
            except FileNotFoundError:
                pass

        # Behind prior refresh writes, ahead of writes from a new follow.
        self.library.writer.after(remove_snapshot)
        self._changed(cid)
        return {"ok": True, "id": cid}
