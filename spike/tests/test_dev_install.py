"""Persistent developer installs must never publish incomplete content."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import zipfile

from test_library_kit import cart, put_tree
from library import dev_install, validate
from runner import pack


class Install(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dev-install-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "game.cmx"
        self.source.write_bytes(cart(files=[("assets/world.cmxbundle", b"chunk data")]))
        self.trees = self.base / "dev-trees"
        self.events = []

    def prepare(self, publish=None):
        return dev_install.prepare(str(self.trees), str(self.source), dev_install.source_key(self.source),
                                   validate.CAPS, 0, lambda *_: None, publish or (lambda operation: operation()),
                                   lambda **row: self.events.append(row))

    def test_reuse_uses_content_identity_and_does_not_rehash_or_rewrite_assets(self):
        _, root = self.prepare()
        key = dev_install.source_key(self.source)
        before = Path(root, "assets/world.cmxbundle").stat()
        with mock.patch.object(validate, "sha256_file", side_effect=AssertionError("payload rescan")), \
                mock.patch.object(validate, "extract", side_effect=AssertionError("asset rewrite")):
            result = self.prepare()
        self.assertEqual(result[1], root)
        self.assertEqual(self.events[-1]["asset_install_bytes"], 0)
        self.assertEqual(Path(root, "assets/world.cmxbundle").stat().st_mtime_ns, before.st_mtime_ns)
        record = json.loads(Path(dev_install.locator(str(self.trees), str(self.source))).read_text())
        self.assertEqual(record["sha256"], validate.sha256_file(self.source))
        self.assertEqual(record["source"], list(key))

    def test_interruption_before_locator_publication_preserves_previous_install(self):
        _, previous = self.prepare()
        locator = Path(dev_install.locator(str(self.trees), str(self.source)))
        committed = locator.read_bytes()
        self.source.write_bytes(cart(files=[("assets/world.cmxbundle", b"new chunks")]))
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
        self.assertEqual(Path(previous, "assets/world.cmxbundle").read_bytes(), b"chunk data")
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])
        _, recovered = self.prepare()
        self.assertEqual(Path(recovered, "assets/world.cmxbundle").read_bytes(), b"new chunks")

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
        digest = validate.sha256_file(self.source)
        candidate = home / digest
        self.assertTrue((candidate / "installed.json").is_file())
        self.assertFalse((candidate / "published.json").exists())
        self.assertFalse(Path(dev_install.locator(str(self.trees), str(self.source))).exists())
        with self.assertRaises(FileNotFoundError):
            dev_install.checked_install(str(self.trees), digest)
        _, root = self.prepare()
        self.assertEqual(Path(root, "assets/world.cmxbundle").read_bytes(), b"chunk data")
        self.assertFalse(self.events[-1]["reused"])
        self.assertTrue((candidate / "published.json").is_file())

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
        self.source.write_bytes(cart(files=[("assets/world.cmxbundle", b"new chunks")]))
        usage = type("Usage", (), {"free": 0})()
        with mock.patch.object(dev_install.shutil, "disk_usage", return_value=usage):
            with self.assertRaisesRegex(OSError, "not enough storage"):
                self.prepare()
        self.assertEqual(locator.read_bytes(), committed)
        self.assertEqual(Path(previous, "assets/world.cmxbundle").read_bytes(), b"chunk data")

    def test_modified_or_symlinked_bundle_cannot_reuse_a_receipt(self):
        _, root = self.prepare()
        bundle = Path(root, "assets/world.cmxbundle")
        bundle.write_bytes(b"bad chunks")
        self.assertIsNone(dev_install.reuse(str(self.trees), str(self.source), dev_install.source_key(self.source)))
        bundle.unlink()
        bundle.symlink_to(self.source)
        self.assertIsNone(dev_install.reuse(str(self.trees), str(self.source), dev_install.source_key(self.source)))

    def test_bundles_are_stored_and_packing_streams_their_content(self):
        tree = self.base / "cart"
        put_tree(str(self.base), "cart", files=[("assets/world.cmxbundle", b"chunks" * 1000)])
        output = self.base / "packed.cmx"
        pack.pack(str(tree), str(output))
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.getinfo("assets/world.cmxbundle").compress_type, zipfile.ZIP_STORED)
            self.assertEqual(archive.read("assets/world.cmxbundle"), b"chunks" * 1000)
            self.assertTrue(validate.validate(output)["ok"])


if __name__ == "__main__":
    unittest.main()
