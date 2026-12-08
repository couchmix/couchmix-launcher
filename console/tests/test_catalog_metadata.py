import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from test_library_kit import ADDON_MANIFEST, DEFAULT_MANIFEST, PNG, cart, cart_manifest_bytes
from fault_server import FaultServer
from library import catalog_metadata, urls


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.srv = FaultServer().start()
        self.addCleanup(self.srv.stop)
        self.path = "/game.cmx.json"
        self.url = self.srv.url(self.path)
        self.srv.put(self.path, cart_manifest_bytes(b"payload", {**DEFAULT_MANIFEST, "name": "Friday game",
                                                                 "cover": "poster.png"}))
        self.srv.put("/poster.png", PNG)
        self.root_cache = self.root / "catalog-previews"
        self.directory = self.root_cache / urls.game_id(self.url)

    def test_fetches_only_manifest_and_cover_and_revalidates(self):
        catalog_metadata.refresh(self.root_cache, self.url, True)
        data = json.loads((self.directory / "preview.json").read_bytes())
        self.assertEqual(data["name"], "Friday game")
        self.assertEqual((self.directory / data["cover"]).read_bytes(), PNG)
        catalog_metadata.refresh(self.root_cache, self.url, True)
        self.assertEqual(self.srv.requests(self.path)[-1]["if_none_match"], data["etag"])
        self.assertEqual([r["path"] for r in self.srv.requests()], [self.path, "/poster.png", self.path])

    def test_bare_preview_refresh_uses_cached_mode(self):
        obj = {**DEFAULT_MANIFEST, "name": "Inside", "hardware": {"memory_mb": 256}}
        data = cart(manifest=obj, cover=PNG)
        self.srv.put("/only.cmx", data)
        for path in ("/only.cmx", "/play"):
            with self.subTest(path=path):
                self.srv.clear()
                self.srv.always("/play", {"kind": "redirect", "to": "/only.cmx"})
                url = self.srv.url(path)
                directory = self.root_cache / urls.game_id(url)
                catalog_metadata.refresh(self.root_cache, url, True)
                record = catalog_metadata.read_record(directory, url)
                self.assertEqual(record["name"], "Inside")
                self.assertEqual(record["hardware"], {"memory_mb": 256})
                self.assertEqual((directory / record["cover"]).read_bytes(), PNG)
                catalog_metadata.refresh(self.root_cache, url, True)
                self.assertEqual(len(self.srv.requests("/only.cmx.json")), 1)
                self.assertEqual(self.srv.requests("/only.cmx")[-1]["if_none_match"], record["etag"])
                self.assertTrue(all(r["range"] is None for r in self.srv.requests()))

    def test_missing_cached_bare_cart_rediscovers_published_sidecar(self):
        path = "/only.cmx"
        url = self.srv.url(path)
        data = cart()
        self.srv.put(path, data)
        catalog_metadata.refresh(self.root_cache, url, True)
        self.srv.clear()
        self.srv.always(path, {"kind": "status", "code": 404})
        self.srv.put(path + ".json", cart_manifest_bytes(data, {**DEFAULT_MANIFEST, "name": "Published"},
                                                         cart_url="only-2.cmx"))
        catalog_metadata.refresh(self.root_cache, url, True)
        record = catalog_metadata.read_record(self.root_cache / urls.game_id(url), url)
        self.assertEqual(record["name"], "Published")
        self.assertFalse(record["bare"])
        catalog_metadata.refresh(self.root_cache, url, True)
        self.assertEqual([r["path"] for r in self.srv.requests()], [path, path + ".json", path + ".json"])

    def test_missing_external_artwork_uses_embedded_cover_without_retry(self):
        data = cart(cover=PNG)
        self.srv.put("/only.cmx", data)
        self.srv.put("/only.cmx.json",
                     cart_manifest_bytes(data, {**DEFAULT_MANIFEST, "name": "Listing", "cover": "missing.png"}))
        url = self.srv.url("/only.cmx")
        directory = self.root_cache / urls.game_id(url)
        catalog_metadata.refresh(self.root_cache, url, True)
        record = catalog_metadata.read_record(directory, url)
        self.assertEqual(record["name"], "Listing")
        self.assertEqual((directory / record["cover"]).read_bytes(), PNG)
        self.assertFalse(record["cover_retry"])
        catalog_metadata.refresh(self.root_cache, url, True)
        self.assertEqual([r["path"] for r in self.srv.requests()],
                         ["/only.cmx.json", "/missing.png", "/only.cmx", "/only.cmx.json"])
        self.assertTrue(all(r["range"] is None for r in self.srv.requests()))

    def test_pre_profile_cache_fetches_requirements_even_with_valid_etag(self):
        self.srv.put(self.path, cart_manifest_bytes(b"payload", {**DEFAULT_MANIFEST,
                                                                "hardware": {"graphics": {"gl": "4.0"}}}))
        catalog_metadata.refresh(self.root_cache, self.url, True)
        path = self.directory / "preview.json"
        old = json.loads(path.read_bytes())
        self.assertEqual(old.pop("hardware"), {"graphics": {"gl": "4.0"}})
        path.write_text(json.dumps(old))
        catalog_metadata.refresh(self.root_cache, self.url, True)
        self.assertFalse(self.srv.requests(self.path)[-1].get("if_none_match"))
        self.assertEqual(json.loads(path.read_bytes())["hardware"], {"graphics": {"gl": "4.0"}})

    def test_an_add_on_says_so(self):
        """An add-on's manifest previews as one ("Add-on" in Browse), and
        a game's as a game."""
        addon = self.srv.url("/winter.cmx.json")
        self.srv.put("/winter.cmx.json", cart_manifest_bytes(b"levels", ADDON_MANIFEST))
        sup = SimpleNamespace(args=SimpleNamespace(allow_private=True), broadcast=lambda _: None)
        previews = catalog_metadata.CatalogMetadata(SimpleNamespace(root=self.root / "library", sup=sup))
        try:
            for url in (addon, self.url):
                catalog_metadata.refresh(self.root_cache, url, True)
                previews._cache(url, catalog_metadata.read_record(self.root_cache / urls.game_id(url), url), 60)
            self.assertEqual((previews.get(addon)["kind"], previews.get(addon)["addon_for"],
                              previews.get(addon)["name"]), ("addon", "com.example.game", "Winter Levels"))
            self.assertEqual((previews.get(self.url)["kind"], previews.get(self.url)["addon_for"]), ("game", None))
        finally:
            previews.close()

    def test_restart_uses_cached_metadata_offline_and_bad_entry_is_independent(self):
        catalog_metadata.refresh(self.root_cache, self.url, True)
        self.srv.clear()
        self.srv.always(self.path, {"kind": "status", "code": 503})
        changed = threading.Event()
        sup = SimpleNamespace(args=SimpleNamespace(allow_private=True), broadcast=lambda _: changed.set())
        previews = catalog_metadata.CatalogMetadata(SimpleNamespace(root=self.root / "library", sup=sup))
        try:
            self.assertEqual(previews.get(self.url), {})
            self.assertTrue(changed.wait(5))
            self.assertEqual(previews.get(self.url)["name"], "Friday game")
            self.assertEqual(self.srv.requests(), [])
            changed.clear()
            broken = self.srv.url("/missing.cmx.json")
            self.assertEqual(previews.get(broken), {})
            self.assertTrue(changed.wait(5))
            self.assertFalse(previews.get(broken)["available"])
            self.assertTrue(previews.get(self.url)["available"])
        finally:
            previews.close()
            stop = time.monotonic() + 3
            while previews.running and time.monotonic() < stop:
                time.sleep(0.01)
            self.assertFalse(previews.running)

    def test_cover_failure_recovers_with_unchanged_manifest(self):
        self.srv.always("/poster.png", {"kind": "status", "code": 503})
        catalog_metadata.refresh(self.root_cache, self.url, True)
        record = catalog_metadata.read_record(self.directory, self.url)
        self.assertIsNone(record["cover"])
        self.assertTrue(record["cover_retry"])
        self.srv.always("/poster.png", None)
        catalog_metadata.refresh(self.root_cache, self.url, True)
        record = catalog_metadata.read_record(self.directory, self.url)
        self.assertFalse(record["cover_retry"])
        self.assertEqual((self.directory / record["cover"]).read_bytes(), PNG)

    def test_cover_backoff_is_persisted_bounded_and_resets_for_new_artwork(self):
        self.srv.put("/poster.png", b"invalid image")
        for delay in (60, 120, 240):
            catalog_metadata.refresh(self.root_cache, self.url, True)
            record = catalog_metadata.read_record(self.directory, self.url)
            self.assertEqual(catalog_metadata.fresh_for(record), delay)
        record["cover_retry_seconds"] = catalog_metadata.FRESH_SECONDS
        (self.directory / "preview.json").write_text(json.dumps(record))
        catalog_metadata.refresh(self.root_cache, self.url, True)
        record = catalog_metadata.read_record(self.directory, self.url)
        self.assertEqual(record["cover_retry_seconds"], catalog_metadata.FRESH_SECONDS)
        self.srv.put(self.path, cart_manifest_bytes(b"payload", {**DEFAULT_MANIFEST, "cover": "other.png"}))
        catalog_metadata.refresh(self.root_cache, self.url, True)  # new cover responds with 404
        record = catalog_metadata.read_record(self.directory, self.url)
        self.assertEqual(catalog_metadata.fresh_for(record), 60)

    def test_worker_takes_recently_visible_entry_first(self):
        previews = catalog_metadata.CatalogMetadata(SimpleNamespace(root=self.root / "library", sup=None))
        with mock.patch.object(catalog_metadata, "MAX_WORKERS", 1), mock.patch.object(threading, "Thread") as worker:
            previews.get("first")  # fills the only worker slot
            previews.get("old row")
            previews.get("row to revisit")
            previews.get("intermediate row")
            previews.get("row to revisit")
            with previews.lock:
                previews.running.pop("first")
                previews._start_next()
            self.assertEqual(worker.call_args.kwargs["args"], ("row to revisit",))


class CacheMaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.events = mock.Mock()
        sup = SimpleNamespace(args=SimpleNamespace(allow_private=True), events=self.events, broadcast=lambda _: None)
        self.previews = catalog_metadata.CatalogMetadata(SimpleNamespace(root=Path(temp.name) / "library", sup=sup))
        self.root = self.previews.root
        self.root.mkdir()

    def test_trim_reaps_old_trash_and_preserves_active_or_unrelated_directories(self):
        old = self.root / urls.game_id("https://studio.example/old.cmx.json")
        active_url = "https://studio.example/active.cmx.json"
        active = self.root / urls.game_id(active_url)
        self.previews.running[active_url] = None
        trash = self.root / (".evict-" + old.name)
        interrupted = self.root / (trash.name + "-12345")
        other = self.root / "unrelated"
        for directory in (old, active, trash, interrupted, other):
            directory.mkdir()
            (directory / "file").write_bytes(b"cached")
        with mock.patch.object(catalog_metadata, "MAX_CACHE_BYTES", 0):
            self.previews._trim()
        self.assertCountEqual(list(self.root.iterdir()), [active, other])

    def test_disappearing_worker_file_does_not_abort_eviction(self):
        active_url = "https://studio.example/active.cmx.json"
        self.previews.running[active_url] = None
        active = self.root / urls.game_id(active_url)
        active.mkdir()
        disappearing = active / "preview.json.tmp-42"
        disappearing.touch()
        old = self.root / urls.game_id("https://studio.example/old.cmx.json")
        old.mkdir()
        (old / "preview.json").write_bytes(b"some bytes")
        lstat = Path.lstat

        def race(path):
            if path == disappearing:
                path.unlink(missing_ok=True)
            return lstat(path)

        with mock.patch.object(Path, "lstat", race), mock.patch.object(catalog_metadata, "MAX_CACHE_BYTES", 0):
            self.previews._trim()
        self.assertFalse(old.exists())
        self.assertTrue(active.is_dir())

    def test_blocked_trash_does_not_block_same_game_eviction(self):
        old = self.root / urls.game_id("https://studio.example/game.cmx.json")
        trash = self.root / (".evict-" + old.name)
        for directory in (old, trash):
            directory.mkdir()
            (directory / "preview.json").write_bytes(b"content")
        remove = catalog_metadata.shutil.rmtree

        def remove_new_only(directory):
            if directory == trash:
                raise PermissionError("busy")
            return remove(directory)

        with mock.patch.object(catalog_metadata.shutil, "rmtree", remove_new_only), \
                mock.patch.object(catalog_metadata, "MAX_CACHE_BYTES", 0):
            self.previews._trim()
        self.assertEqual(list(self.root.iterdir()), [trash])
        self.events.write.assert_called_once_with("catalog_preview_trim_failed", path=str(trash), error="busy")
        self.previews._trim()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_trim_error_preserves_successful_fetch_freshness(self):
        with FaultServer() as server:
            path = "/game.cmx.json"
            url = server.url(path)
            server.put(path, cart_manifest_bytes(cart(), DEFAULT_MANIFEST))
            with mock.patch.object(self.previews, "_trim", side_effect=PermissionError("read-only cache")):
                self.previews._load(url)
            self.assertEqual([r["path"] for r in server.requests()], [path])
        expiry, preview = self.previews.cache[url]
        self.assertTrue(preview["available"])
        self.assertGreater(expiry - time.monotonic(), catalog_metadata.FRESH_SECONDS - 5)
        self.events.write.assert_called_once_with("catalog_preview_trim_failed", error="read-only cache")

    def test_refresh_cleans_abandoned_staging_after_304(self):
        with FaultServer() as server:
            path = "/game.cmx.json"
            url = server.url(path)
            server.put(path, cart_manifest_bytes(b"payload", {**DEFAULT_MANIFEST, "cover": "art.png"}))
            server.put("/art.png", PNG)
            catalog_metadata.refresh(self.root, url, True)
            directory = self.root / urls.game_id(url)
            current = catalog_metadata.read_record(directory, url)["cover"]
            for name in ("cover.png", "cover.jpg", "cover.jpg.tmp-19", "preview.json.tmp-42",
                         "cover-0123456789abcdef.png", "other-file"):
                (directory / name).touch()
            catalog_metadata.refresh(self.root, url, True)
            self.assertIsNotNone(server.requests(path)[-1]["if_none_match"])
            self.assertCountEqual([p.name for p in directory.iterdir()], ["preview.json", current, "other-file"])


class RedirectedPreviews(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.publisher = FaultServer().start()
        self.addCleanup(self.publisher.stop)
        self.cdn = FaultServer().start()
        self.addCleanup(self.cdn.stop)
        self.entry = "/latest/game.cmx.json"
        self.url = self.publisher.url(self.entry)
        self.blob = "/blob?signature=original"
        self.manifest = cart_manifest_bytes(b"payload", {**DEFAULT_MANIFEST, "cover": "poster.png"})
        self.cdn.put("/blob", self.manifest)
        self.publish("v1", self.blob)

    def publish(self, release, blob):
        tag = f"/{release}/game.cmx.json"
        self.publisher.always(self.entry, {"kind": "redirect", "to": tag})
        self.publisher.always(tag, {"kind": "redirect", "to": self.cdn.url(blob)})
        self.publisher.put(f"/{release}/poster.png", PNG + release.encode())

    def refresh(self):
        catalog_metadata.refresh(self.root, self.url, True)
        return catalog_metadata.read_record(self.root / urls.game_id(self.url), self.url)

    def test_only_final_hop_receives_its_validator(self):
        for validator in ("if_none_match", "if_modified_since"):
            with self.subTest(validator=validator):
                etag = '"v1"' if validator == "if_none_match" else None
                self.cdn.put("/blob", self.manifest, etag=etag)
                self.refresh()
                self.publisher.clear()
                self.cdn.clear()
                self.publish("v1", self.blob)
                self.refresh()
                hops = self.publisher.requests()
                self.assertEqual([hop["path"] for hop in hops], [self.entry, "/v1/game.cmx.json"])
                self.assertTrue(all(hop[validator] is None for hop in hops))
                self.assertTrue(self.cdn.requests("/blob")[-1][validator])

    def test_same_blob_on_different_release_reloads_relative_cover(self):
        first = self.refresh()
        self.publish("v2", self.blob)
        second = self.refresh()
        self.assertEqual([r["if_none_match"] for r in self.cdn.requests()], [None, first["etag"], None])
        self.assertEqual(second["cover_url"], self.publisher.url("/v2/poster.png"))
        self.assertNotEqual(first["cover"], second["cover"])

    def test_validator_is_omitted_when_only_signed_query_changes(self):
        initial = self.refresh()
        self.publish("v1", "/blob?signature=rotated")
        refreshed = self.refresh()
        self.assertEqual([r["if_none_match"] for r in self.cdn.requests()], [None, None])
        self.assertEqual(refreshed["cover"], initial["cover"])
        self.assertEqual(len(self.publisher.requests("/v1/poster.png")), 1)
        # A publisher can replace cover bytes at the same URL with a new release.
        self.cdn.put("/blob", cart_manifest_bytes(b"new", {**DEFAULT_MANIFEST, "cover": "poster.png"}))
        self.publisher.put("/v1/poster.png", PNG + b"changed")
        self.assertNotEqual(self.refresh()["cover"], initial["cover"])
        self.assertEqual(len(self.publisher.requests("/v1/poster.png")), 2)

    def test_unexpected_304_at_new_target_gets_retried_without_validators(self):
        self.refresh()
        self.cdn.put("/new-blob", cart_manifest_bytes(b"new", {**DEFAULT_MANIFEST, "name": "New game"}))
        self.cdn.script("/new-blob", {"kind": "status", "code": 304})
        self.publish("v2", "/new-blob?signature=new")
        self.assertEqual(self.refresh()["name"], "New game")
        self.assertEqual([r["if_none_match"] for r in self.cdn.requests("/new-blob")], [None, None])


if __name__ == "__main__":
    unittest.main()
