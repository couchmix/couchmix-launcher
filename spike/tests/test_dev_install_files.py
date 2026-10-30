"""Loose metadata and libraries must not bypass installation repair."""

import json
import os
from pathlib import Path
import tempfile
import unittest

from test_library_kit import cart
from library import dev_install, validate


class RequiredFiles(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dev-install-files-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "game.cmx"
        self.contents = {
            "assets/world.cmxbundle": b"bundled content",
            "assets/world.cmxworld": b"world catalog",
            "assets/game.cmxgame": b"game package",
            "lib/libhelper.so": b"shared library",
        }
        self.source.write_bytes(cart(files=[("assets/", b""), *self.contents.items()]))
        self.trees = self.base / "dev-trees"
        self.events = []

    def prepare(self):
        return dev_install.prepare(
            str(self.trees), str(self.source), dev_install.source_key(self.source),
            validate.CAPS, 0, lambda *_: None, lambda operation: operation(),
            lambda **row: self.events.append(row))

    def test_missing_world_catalog_or_game_package_repairs_the_same_digest_install(self):
        _, root = self.prepare()
        digest = validate.sha256_file(self.source)
        for name in ("assets/world.cmxworld", "assets/game.cmxgame"):
            with self.subTest(file=name):
                cached = dev_install.cache_files(root)
                Path(root, name).unlink()
                self.assertFalse(dev_install.cache_valid(cached))
                self.assertIsNone(dev_install.reuse(
                    str(self.trees), str(self.source), dev_install.source_key(self.source)))
                _, repaired = self.prepare()
                self.assertEqual(repaired, root)
                self.assertEqual(Path(repaired, name).read_bytes(), self.contents[name])
                self.assertEqual(validate.sha256_file(self.source), digest)
                self.assertFalse(self.events[-1]["reused"])

    def test_changed_library_repairs_after_archive_freshness_changes(self):
        _, root = self.prepare()
        digest = validate.sha256_file(self.source)
        name = "lib/libhelper.so"
        installed = Path(root, name)
        original = installed.stat()
        cached = dev_install.cache_files(root)
        installed.write_bytes(b"broken library")
        os.utime(installed, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertFalse(dev_install.cache_valid(cached))
        self.source.touch()
        _, repaired = self.prepare()
        self.assertEqual(validate.sha256_file(self.source), digest)
        self.assertEqual(Path(repaired, name).read_bytes(), self.contents[name])
        self.assertFalse(self.events[-1]["reused"])

    def test_relocated_parent_symlink_invalidates_cache_without_changing_leaf_metadata(self):
        _, root = self.prepare()
        cache = dev_install.cache_files(root)
        catalog = Path(root, "assets/world.cmxworld")
        original = dev_install.fingerprint(catalog)
        assets = Path(root, "assets")
        moved = self.base / "relocated-assets"
        assets.rename(moved)
        assets.symlink_to(moved, target_is_directory=True)
        self.assertEqual(dev_install.fingerprint(catalog), original)
        self.assertFalse(dev_install.cache_valid(cache))
        self.assertIsNone(dev_install.reuse(
            str(self.trees), str(self.source), dev_install.source_key(self.source)))
        _, repaired = self.prepare()
        self.assertFalse(Path(repaired, "assets").is_symlink())
        self.assertEqual(Path(repaired, "assets/world.cmxworld").read_bytes(), self.contents["assets/world.cmxworld"])
        self.assertFalse(self.events[-1]["reused"])

    def test_incomplete_old_receipt_requires_repair(self):
        _, root = self.prepare()
        receipt_path = Path(root).parent / "installed.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["required"].pop("assets/game.cmxgame")
        receipt_path.write_text(json.dumps(receipt))
        self.assertIsNone(dev_install.reuse(
            str(self.trees), str(self.source), dev_install.source_key(self.source)))
        _, repaired = self.prepare()
        restored = json.loads((Path(repaired).parent / "installed.json").read_text())
        self.assertEqual(len(restored["required"]), restored["validation"]["files"])
        self.assertIn("assets/game.cmxgame", restored["required"])
        self.assertFalse(self.events[-1]["reused"])


if __name__ == "__main__":
    unittest.main()
