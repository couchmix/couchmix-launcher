"""Persistent developer installs must never publish incomplete content."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

from test_library_kit import cart, put_tree, write_cart
from library import dev_install, validate
from runner import pack


class Install(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dev-install-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "game.cmx"
        write_cart(self.source, cart(files=[("payload/level.pck", b"chunk data")]))
        self.trees = self.base / "dev-trees"
        self.events = []

    def prepare(self, publish=None):
        return dev_install.prepare(str(self.trees), str(self.source), dev_install.source_key(self.source),
                                   validate.CAPS, 0, lambda *_: None, publish or (lambda operation: operation()),
                                   lambda **row: self.events.append(row))

    def test_reuse_uses_content_identity_and_does_not_rehash_or_rewrite_assets(self):
        _, root = self.prepare()
        key = dev_install.source_key(self.source)
        before = Path(root, "payload/level.pck").stat()
        with mock.patch.object(validate, "sha256_file", side_effect=AssertionError("payload rescan")), \
                mock.patch.object(validate, "extract", side_effect=AssertionError("asset rewrite")):
            result = self.prepare()
        self.assertEqual(result[1], root)
        self.assertEqual(self.events[-1]["asset_install_bytes"], 0)
        self.assertEqual(Path(root, "payload/level.pck").stat().st_mtime_ns, before.st_mtime_ns)
        record = json.loads(Path(dev_install.locator(str(self.trees), str(self.source))).read_text())
        self.assertEqual(record["sha256"], dev_install.cart_digest(self.source))
        self.assertEqual(record["source"], list(key))

    def test_interruption_before_locator_publication_preserves_previous_install(self):
        _, previous = self.prepare()
        locator = Path(dev_install.locator(str(self.trees), str(self.source)))
        committed = locator.read_bytes()
        write_cart(self.source, cart(files=[("payload/level.pck", b"new chunks")]))
        calls = 0
        def interrupt(operation):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise InterruptedError("power lost before locator publication")
            operation()
        with self.assertRaises(InterruptedError):
            self.prepare(interrupt)
        self.assertEqual(locator.read_bytes(), committed)
        self.assertEqual(Path(previous, "payload/level.pck").read_bytes(), b"chunk data")
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])
        _, recovered = self.prepare()
        self.assertEqual(Path(recovered, "payload/level.pck").read_bytes(), b"new chunks")

    def test_failed_parent_sync_cannot_turn_a_renamed_candidate_into_an_install(self):
        home = self.trees / ".installed-v1"
        real_sync = dev_install.sync_dir
        home_syncs = 0
        def fail_commit(path):
            nonlocal home_syncs
            if Path(path) == home:
                home_syncs += 1
                if home_syncs == 2:
                    raise OSError("installation parent sync failed")
            real_sync(path)
        with mock.patch.object(dev_install, "sync_dir", side_effect=fail_commit):
            with self.assertRaisesRegex(OSError, "parent sync failed"):
                self.prepare()
        digest = dev_install.cart_digest(self.source)
        candidate = home / digest
        self.assertEqual(home_syncs, 2)
        self.assertFalse(candidate.exists())
        self.assertFalse((candidate / "published.json").exists())
        self.assertFalse(Path(dev_install.locator(str(self.trees), str(self.source))).exists())
        with self.assertRaises(FileNotFoundError):
            dev_install.checked_install(str(self.trees), digest)
        _, root = self.prepare()
        self.assertEqual(Path(root, "payload/level.pck").read_bytes(), b"chunk data")
        self.assertFalse(self.events[-1]["reused"])
        self.assertTrue((candidate / "published.json").is_file())

    def test_cancelled_same_digest_worker_cannot_commit_or_clean_a_new_candidate(self):
        home = self.trees / ".installed-v1"
        old_blocked, new_blocked = threading.Event(), threading.Event()
        release_old, release_new = threading.Event(), threading.Event()
        lock = threading.Lock()
        active = {"token": "old"}
        calls, errors, results = {}, {}, {}
        real_sync = dev_install.sync_dir

        def held_sync(path):
            real_sync(path)
            name = threading.current_thread().name
            if Path(path) == home and name in ("old", "new"):
                calls[name] = calls.get(name, 0) + 1
                if calls[name] == 2:
                    (old_blocked if name == "old" else new_blocked).set()
                    gate = release_old if name == "old" else release_new
                    if not gate.wait(10):
                        raise TimeoutError("test did not release installation sync")

        def run(name):
            def progress(*_):
                if active["token"] != name:
                    raise InterruptedError("preparation was cancelled")
            def publish(operation):
                with lock:
                    progress()
                    operation()
            try:
                results[name] = dev_install.prepare(
                    str(self.trees), str(self.source), dev_install.source_key(self.source),
                    validate.CAPS, 0, progress, publish, lambda **_: None)
            except BaseException as error:
                errors[name] = error

        old = threading.Thread(target=run, args=("old",), name="old", daemon=True)
        new = threading.Thread(target=run, args=("new",), name="new", daemon=True)
        with mock.patch.object(dev_install, "sync_dir", side_effect=held_sync):
            try:
                old.start()
                self.assertTrue(old_blocked.wait(5))
                with lock:
                    active["token"] = "new"
                new.start()
                self.assertTrue(new_blocked.wait(5))
                target = home / dev_install.cart_digest(self.source)
                self.assertTrue((target / "previous").is_dir())
                self.assertFalse((target / "published.json").exists())
                release_old.set()
                old.join(5)
                self.assertFalse(old.is_alive())
                self.assertIsInstance(errors.get("old"), InterruptedError)
                self.assertFalse((target / "published.json").exists())
                self.assertTrue((target / "previous").is_dir())
            finally:
                release_old.set()
                release_new.set()
                if old.ident is not None:
                    old.join(5)
                if new.ident is not None:
                    new.join(5)
        self.assertFalse(new.is_alive())
        self.assertNotIn("new", errors, errors)
        self.assertEqual(Path(results["new"][1], "payload/level.pck").read_bytes(), b"chunk data")
        self.assertTrue((target / "published.json").is_file())
        self.assertFalse((target / "previous").exists())

    def test_reuse_syncs_a_visible_marker_before_the_cancelled_publisher_finishes(self):
        digest = dev_install.cart_digest(self.source)
        target = self.trees / ".installed-v1" / digest
        old_blocked, new_blocked = threading.Event(), threading.Event()
        release_old, release_new = threading.Event(), threading.Event()
        active = {"token": "old"}
        lock = threading.Lock()
        errors, results, reports = {}, {}, {}
        real_sync = dev_install.os.fsync

        def held_sync(fd):
            name = threading.current_thread().name
            marker = target / "published.json"
            if name in ("old", "new") and marker.exists():
                owned = dev_install.os.fstat(fd)
                named = target.stat()
                if (owned.st_dev, owned.st_ino) == (named.st_dev, named.st_ino):
                    (old_blocked if name == "old" else new_blocked).set()
                    gate = release_old if name == "old" else release_new
                    if not gate.wait(10):
                        raise TimeoutError("test did not release marker sync")
            real_sync(fd)

        def run(name):
            def progress(*_):
                if active["token"] != name:
                    raise InterruptedError("preparation was cancelled")
            def publish(operation):
                with lock:
                    progress()
                    operation()
            try:
                results[name] = dev_install.prepare(
                    str(self.trees), str(self.source), dev_install.source_key(self.source),
                    validate.CAPS, 0, progress, publish,
                    lambda **row: reports.setdefault(name, []).append(row))
            except BaseException as error:
                errors[name] = error

        old = threading.Thread(target=run, args=("old",), name="old", daemon=True)
        new = threading.Thread(target=run, args=("new",), name="new", daemon=True)
        with mock.patch.object(dev_install.os, "fsync", side_effect=held_sync):
            try:
                old.start()
                self.assertTrue(old_blocked.wait(5))
                with lock:
                    active["token"] = "new"
                new.start()
                self.assertTrue(new_blocked.wait(5))
                self.assertTrue(new.is_alive())
                self.assertNotIn("new", results)
                release_new.set()
                new.join(5)
                self.assertFalse(new.is_alive())
                self.assertNotIn("new", errors, errors)
                self.assertEqual(reports["new"][-1]["phase"], "installed")
                self.assertTrue(reports["new"][-1]["reused"])
                self.assertEqual(reports["new"][-1]["asset_install_bytes"], 0)
                self.assertTrue(old.is_alive())
            finally:
                release_new.set()
                release_old.set()
                if old.ident is not None:
                    old.join(5)
                if new.ident is not None:
                    new.join(5)
        self.assertIsInstance(errors.get("old"), InterruptedError)
        self.assertEqual(Path(results["new"][1], "payload/level.pck").read_bytes(), b"chunk data")

    def test_reuse_rejects_a_directory_replaced_during_its_metadata_sync(self):
        _, root = self.prepare()
        directory = Path(root).parent
        before = directory.stat()
        real_sync = dev_install.os.fsync
        moved = self.base / "moved-installation"
        def replace_during_sync(fd):
            current = dev_install.os.fstat(fd)
            if (current.st_dev, current.st_ino) == (before.st_dev, before.st_ino):
                directory.rename(moved)
                dev_install.shutil.copytree(moved, directory)
            real_sync(fd)
        with mock.patch.object(dev_install.os, "fsync", side_effect=replace_during_sync):
            with self.assertRaisesRegex(ValueError, "replaced during validation"):
                dev_install.checked_install(str(self.trees), directory.name)

    def test_startup_cleanup_removes_only_its_snapshot(self):
        self.trees.mkdir()
        abandoned = self.trees / ".prepare-abandoned"
        abandoned.mkdir()
        sources = self.trees / ".installed-v1/sources"
        sources.mkdir(parents=True)
        leaked = sources / ".receipt-abandoned"
        leaked.write_bytes(b"interrupted")
        snapshot = dev_install.stale_preparations(str(self.trees))
        current = self.trees / ".prepare-current"
        current.mkdir()
        current_receipt = sources / ".receipt-current"
        current_receipt.write_bytes(b"current")
        dev_install.remove_preparations(snapshot)
        self.assertFalse(abandoned.exists())
        self.assertFalse(leaked.exists())
        self.assertTrue(current.is_dir())
        self.assertEqual(current_receipt.read_bytes(), b"current")

    def test_low_storage_cannot_replace_the_previous_install(self):
        _, previous = self.prepare()
        locator = Path(dev_install.locator(str(self.trees), str(self.source)))
        committed = locator.read_bytes()
        write_cart(self.source, cart(files=[("payload/level.pck", b"new chunks")]))
        usage = type("Usage", (), {"free": 0})()
        with mock.patch.object(dev_install.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(OSError, "not enough storage"):
                self.prepare()
        self.assertEqual(locator.read_bytes(), committed)
        self.assertEqual(Path(previous, "payload/level.pck").read_bytes(), b"chunk data")

    def test_modified_or_symlinked_bundle_cannot_reuse_a_receipt(self):
        _, root = self.prepare()
        bundle = Path(root, "payload/level.pck")
        bundle.write_bytes(b"bad chunks")
        self.assertIsNone(dev_install.reuse(str(self.trees), str(self.source), dev_install.source_key(self.source)))
        bundle.unlink()
        bundle.symlink_to(self.source)
        self.assertIsNone(dev_install.reuse(str(self.trees), str(self.source), dev_install.source_key(self.source)))

    def test_packed_assets_roundtrip_and_validate(self):
        tree = self.base / "cart"
        put_tree(str(self.base), "cart", files=[("payload/level.pck", b"chunks" * 1000)])
        output = self.base / "packed.cmx"
        pack.pack(str(tree), str(output))
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.read("payload/level.pck"), b"chunks" * 1000)
            self.assertTrue(validate.validate(output)["ok"])

    def test_concurrent_uncancelled_peer_adopts_newly_published_same_digest(self):
        # Worker A extracts and publishes digest D; worker B started extracting
        # before A published and must adopt A's published tree instead of moving it.
        digest = dev_install.cart_digest(self.source)
        target = self.trees / ".installed-v1" / digest
        b_extracted, release_b = threading.Event(), threading.Event()
        real_extract = validate.extract
        errors, results = {}, {}

        def gated_extract(path, dest, *args, **kwargs):
            out = real_extract(path, dest, *args, **kwargs)
            if threading.current_thread().name == "peer-b":
                b_extracted.set()
                if not release_b.wait(10):
                    raise TimeoutError("test did not release peer-b")
            return out

        def run_b():
            try:
                results["b"] = self.prepare()
            except BaseException as e:
                errors["b"] = e

        with mock.patch.object(validate, "extract", side_effect=gated_extract):
            t = threading.Thread(target=run_b, name="peer-b", daemon=True)
            t.start()
            self.assertTrue(b_extracted.wait(5))
            # Worker A publishes the exact same digest while B is paused before publish.
            _, root_a = self.prepare()
            a_ino = target.stat().st_ino
            release_b.set()
            t.join(5)
        self.assertNotIn("b", errors, errors)
        self.assertEqual(results["b"][1], root_a)
        self.assertEqual(target.stat().st_ino, a_ino, "peer-b must not replace peer-a's published directory")
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])

    def test_peer_publishing_after_checked_install_miss_is_not_replaced(self):
        # Reproduce the TOCTOU window where worker B misses checked_install,
        # pauses before extracting, and peer A finishes publishing in between.
        entered, release = threading.Event(), threading.Event()
        real_checked = dev_install.checked_install
        errors, results = {}, {}

        def gated_checked(base, digest):
            try:
                return real_checked(base, digest)
            except FileNotFoundError:
                if threading.current_thread().name == "peer-b":
                    entered.set()
                    if not release.wait(10):
                        raise TimeoutError("test did not release peer-b")
                raise

        def run_b():
            try:
                results["b"] = self.prepare()
            except BaseException as e:
                errors["b"] = e

        with mock.patch.object(dev_install, "checked_install", side_effect=gated_checked):
            t = threading.Thread(target=run_b, name="peer-b", daemon=True)
            t.start()
            self.assertTrue(entered.wait(5))
            _, root_a = self.prepare()
            a_root_ino = Path(root_a).stat().st_ino
            release.set()
            t.join(5)
        self.assertNotIn("b", errors, errors)
        self.assertEqual(results["b"][1], root_a)
        self.assertEqual(Path(root_a).stat().st_ino, a_root_ino,
                         "peer-b must not replace peer-a's published root inode")
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])

    def test_failed_final_content_check_precedes_staged_publication(self):
        _, old = self.prepare()
        stage = self.base / ".push-check.tmp"
        write_cart(stage, cart(files=[("payload/version", b"next")]))
        promote = mock.Mock(side_effect=AssertionError("candidate should never be promoted"))
        with mock.patch.object(dev_install, "cache_valid", return_value=False):
            with self.assertRaisesRegex(OSError, "installed content changed"):
                dev_install.prepare(str(self.trees), str(stage), dev_install.source_key(stage),
                                    validate.CAPS, 0, lambda *_: None, lambda op: op(), lambda **_: None,
                                    target_path=str(self.source), promote=promote)
        promote.assert_not_called()
        self.assertEqual(self.prepare()[1], old)

    def test_failed_post_promote_dir_sync_rolls_back_previous_cart_and_keeps_it_playable(self):
        v1 = self.source.read_bytes()
        v1_man = Path(str(self.source) + ".json").read_bytes()
        _, root_v1 = self.prepare()
        stage = self.base / ".push-123.cmx.tmp"
        stage_man = Path(str(stage) + ".json")
        write_cart(stage, cart(files=[("payload/level.pck", b"new v2 chunks")]))

        def promote():
            dev_install.os.replace(stage, self.source)
            dev_install.os.replace(stage_man, Path(str(self.source) + ".json"))
            return dev_install.source_key(self.source)

        real_sync = dev_install.sync_dir

        def fail_after_rename(path):
            if Path(path) == self.base and not stage.exists():
                raise OSError("simulated carts directory sync failure")
            real_sync(path)

        with mock.patch.object(dev_install, "sync_dir", side_effect=fail_after_rename):
            with self.assertRaisesRegex(OSError, "simulated carts directory sync failure"):
                dev_install.prepare(
                    str(self.trees), str(stage), dev_install.source_key(stage, stage_man),
                    validate.CAPS, 0, lambda *_: None, lambda op: op(), lambda **_: None,
                    target_path=str(self.source), promote=promote, manifest_path=str(stage_man))

        self.assertEqual(self.source.read_bytes(), v1, "live cart must roll back to v1 on post-rename failure")
        self.assertEqual(Path(str(self.source) + ".json").read_bytes(), v1_man)
        self.assertEqual(list(self.base.glob(".push-*.tmp")), [], "backup hard link must be cleaned up")
        # Previous version remains immediately playable without re-extracting.
        with mock.patch.object(validate, "extract", side_effect=AssertionError("unexpected extract")):
            _, recovered = self.prepare()
        self.assertEqual(recovered, root_v1)
        self.assertEqual((Path(recovered) / "payload/level.pck").read_bytes(), b"chunk data")

    def test_failed_post_promote_for_new_cart_removes_uncommitted_target(self):
        brand_new = self.base / "brand-new.cmx"
        brand_new_man = Path(str(brand_new) + ".json")
        stage = self.base / ".push-new.cmx.tmp"
        stage_man = Path(str(stage) + ".json")
        write_cart(stage, cart(files=[("payload/level.pck", b"fresh")]))

        def promote():
            dev_install.os.replace(stage, brand_new)
            dev_install.os.replace(stage_man, brand_new_man)
            return dev_install.source_key(brand_new)

        real_sync = dev_install.sync_dir

        def fail_after_rename(path):
            if Path(path) == self.base and not stage.exists():
                raise OSError("simulated carts directory sync failure")
            real_sync(path)

        with mock.patch.object(dev_install, "sync_dir", side_effect=fail_after_rename):
            with self.assertRaisesRegex(OSError, "simulated carts directory sync failure"):
                dev_install.prepare(
                    str(self.trees), str(stage), dev_install.source_key(stage, stage_man),
                    validate.CAPS, 0, lambda *_: None, lambda op: op(), lambda **_: None,
                    target_path=str(brand_new), promote=promote, manifest_path=str(stage_man))

        self.assertFalse(brand_new.exists(), "uncommitted new cart must be removed on post-rename failure")
        self.assertFalse(brand_new_man.exists(), "uncommitted new manifest must be removed on post-rename failure")
        self.assertEqual(list(self.base.glob(".push-*.tmp")), [])

    def test_cancel_after_locator_rename_restores_previous_source_and_locator(self):
        v1 = self.source.read_bytes()
        _, old_root = self.prepare()
        loc = Path(dev_install.locator(str(self.trees), str(self.source)))
        old_locator = loc.read_bytes()
        stage = self.base / ".push-cancel.tmp"
        sidecar = Path(str(stage) + ".json")
        write_cart(stage, cart(files=[("payload/level.pck", b"new data")]))
        digest = dev_install.cart_digest(stage, sidecar)

        def promote():
            stage.replace(self.source)
            sidecar.replace(str(self.source) + ".json")
            return dev_install.source_key(self.source)

        def progress(*_):
            if json.loads(loc.read_text())["sha256"] == digest:
                raise InterruptedError("cancelled before commit")

        with self.assertRaisesRegex(InterruptedError, "cancelled before commit"):
            dev_install.prepare(str(self.trees), str(stage), dev_install.source_key(stage, sidecar),
                                validate.CAPS, 0, progress, lambda op: op(), lambda **_: None,
                                target_path=str(self.source), promote=promote, manifest_path=str(sidecar))
        self.assertEqual(self.source.read_bytes(), v1)
        self.assertEqual(loc.read_bytes(), old_locator)
        self.assertEqual(self.prepare()[1], old_root)

    def test_rollback_does_not_clobber_independent_source_replacement(self):
        self.prepare()
        stage = self.base / ".push-superseded.tmp"
        write_cart(stage, cart(files=[("payload/version", b"staged")]))
        independent = self.base / "manual.cmx"
        write_cart(independent, cart(files=[("payload/version", b"independent")]))
        later = dev_install.cart_digest(independent)
        sidecar = Path(str(self.source) + ".json")

        def promote():
            stage.replace(self.source)
            Path(str(stage) + ".json").replace(sidecar)
            key = dev_install.source_key(self.source)
            independent.replace(self.source)
            Path(str(independent) + ".json").replace(sidecar)
            return key

        def publish(operation):
            if not stage.exists():
                raise OSError("the promoted cart changed")
            operation()

        with self.assertRaisesRegex(OSError, "the promoted cart changed"):
            dev_install.prepare(str(self.trees), str(stage), dev_install.source_key(stage),
                                validate.CAPS, 0, lambda *_: None, publish, lambda **_: None,
                                target_path=str(self.source), promote=promote)
        self.assertEqual(dev_install.cart_digest(self.source), later)
        _, root = self.prepare()
        self.assertEqual((Path(root) / "payload/version").read_bytes(), b"independent")

    def test_partial_promote_failure_rolls_back_replaced_cart(self):
        v1 = self.source.read_bytes()
        v1_man = Path(str(self.source) + ".json").read_bytes()
        _, root_v1 = self.prepare()
        stage = self.base / ".push-half.cmx.tmp"
        stage_man = Path(str(stage) + ".json")
        write_cart(stage, cart(files=[("payload/level.pck", b"v2 half")]))

        def fail_mid_promote():
            dev_install.os.replace(stage, self.source)
            raise OSError("simulated manifest replace failure")

        with self.assertRaisesRegex(OSError, "simulated manifest replace failure"):
            dev_install.prepare(
                str(self.trees), str(stage), dev_install.source_key(stage, stage_man),
                validate.CAPS, 0, lambda *_: None, lambda op: op(), lambda **_: None,
                target_path=str(self.source), promote=fail_mid_promote, manifest_path=str(stage_man))

        self.assertEqual(self.source.read_bytes(), v1, "partially promoted .cmx must roll back to v1")
        self.assertEqual(Path(str(self.source) + ".json").read_bytes(), v1_man)
        self.assertEqual(list(self.base.glob(".push-prev*.tmp")), [])
        with mock.patch.object(validate, "extract", side_effect=AssertionError("unexpected extract")):
            _, recovered = self.prepare()
        self.assertEqual(recovered, root_v1)


if __name__ == "__main__":
    unittest.main()
