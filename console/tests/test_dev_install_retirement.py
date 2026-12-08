"""Same-source replacement must reclaim only unused prior installations."""

from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from test_library_kit import cart, write_cart as kit_write_cart
from library import dev_install, dev_retirement, validate


class Retirement(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dev-install-retirement-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "game.cmx"
        self.trees = self.base / "dev-trees"
        self.events = []
        self.active_tree = None
        dev_install.set_retirement(str(self.trees), self.guard, self.report)
        self.write_cart(self.source, b"initial content")

    def report(self, **fields):
        self.events.append(fields)

    def guard(self, target, operation):
        if self.active_tree is not None and Path(target) / "root" == self.active_tree:
            return False
        return operation()

    @staticmethod
    def write_cart(source, content):
        kit_write_cart(source, cart(files=[("payload/level.pck", content)]))

    def prepare(self, source=None):
        source = self.source if source is None else source
        validation, root = dev_install.prepare(
            str(self.trees), str(source), dev_install.source_key(source), validate.CAPS,
            0, lambda *_: None, lambda operation: operation(), self.report)
        self.assertTrue(validation["ok"])
        return Path(root)

    def wait_removed(self, path):
        deadline = time.monotonic() + 3
        while path.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertFalse(path.exists(), f"prior installation remains: {path}")

    def test_repeated_same_filename_updates_remove_only_prior_content(self):
        initial = self.prepare()
        unrelated = initial.parent.parent / ("0" * 64)
        unrelated.mkdir()
        (unrelated / "keep").write_bytes(b"unrelated installation")
        prior = [initial.parent]
        current = initial
        for content in (b"second content", b"third content", b"fourth content"):
            self.write_cart(self.source, content)
            current = self.prepare()
            for old in prior:
                self.wait_removed(old)
            self.assertEqual((current / "payload/level.pck").read_bytes(), content)
            prior.append(current.parent)
        self.assertEqual((unrelated / "keep").read_bytes(), b"unrelated installation")
        installation_dirs = {entry.name for entry in current.parent.parent.iterdir()
                             if entry.is_dir() and len(entry.name) == 64}
        self.assertEqual(installation_dirs, {current.parent.name, unrelated.name})
        self.assertEqual(list(self.trees.glob(".prepare-retired-*")), [])

    def test_another_source_locator_preserves_the_prior_digest(self):
        original = self.prepare()
        shared_source = self.base / "shared.cmx"
        shared_source.write_bytes(self.source.read_bytes())
        Path(str(shared_source) + ".json").write_bytes(Path(str(self.source) + ".json").read_bytes())
        self.assertEqual(self.prepare(shared_source), original)
        self.write_cart(self.source, b"replacement content")
        self.prepare()
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        self.assertEqual(self.prepare(shared_source), original)
        self.write_cart(shared_source, b"shared source replacement")
        self.prepare(shared_source)
        self.wait_removed(original.parent)

    def test_failed_locator_sync_preserves_the_prior_installation(self):
        original = self.prepare()
        self.write_cart(self.source, b"replacement content")
        sources = self.trees / ".installed-v1" / "sources"
        real_sync = dev_install.sync_dir

        def failed_locator_sync(path):
            if Path(path) == sources:
                raise OSError("source locator was not synchronized")
            real_sync(path)

        with mock.patch.object(dev_install, "sync_dir", side_effect=failed_locator_sync):
            with self.assertRaisesRegex(OSError, "locator was not synchronized"):
                self.prepare()
        dev_install.retire_pending(str(self.trees))
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        _, checked = dev_install.checked_install(str(self.trees), original.parent.name)
        self.assertEqual(Path(checked), original)
        dev_install.retire_pending(str(self.trees), recover=True)
        self.wait_removed(original.parent)
        reused = dev_install.reuse(str(self.trees), str(self.source), dev_install.source_key(self.source))
        self.assertIsNotNone(reused)
        self.assertEqual((Path(reused[1]) / "payload/level.pck").read_bytes(), b"replacement content")

    def test_cancellation_during_locator_sync_keeps_the_prior_installation(self):
        original = self.prepare()
        self.write_cart(self.source, b"replacement content")
        sources = self.trees / ".installed-v1" / "sources"
        cancelled = False
        real_sync = dev_install.sync_dir
        def cancel_during_sync(path):
            nonlocal cancelled
            if Path(path) == sources:
                cancelled = True
            real_sync(path)
        def progress(*_):
            if cancelled:
                raise InterruptedError("preparation cancelled during locator sync")
        with mock.patch.object(dev_install, "sync_dir", side_effect=cancel_during_sync):
            with self.assertRaisesRegex(InterruptedError, "cancelled during locator sync"):
                dev_install.prepare(str(self.trees), str(self.source), dev_install.source_key(self.source),
                                    validate.CAPS, 0, progress, lambda operation: operation(), self.report)
        dev_install.retire_pending(str(self.trees))
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")

    def test_a_new_source_reference_during_retirement_keeps_the_prior_installation(self):
        original = self.prepare()
        archive = self.source.read_bytes()
        manifest_bytes = Path(str(self.source) + ".json").read_bytes()
        shared = self.base / "shared.cmx"
        injected = False
        def guard(target, operation):
            nonlocal injected
            if Path(target) == original.parent and not injected:
                injected = True
                shared.write_bytes(archive)
                Path(str(shared) + ".json").write_bytes(manifest_bytes)
                self.assertEqual(self.prepare(shared), original)
            return self.guard(target, operation)
        dev_install.set_retirement(str(self.trees), guard, self.report)
        self.write_cart(self.source, b"replacement content")
        self.prepare()
        self.assertTrue(injected)
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        self.assertEqual(self.prepare(shared), original)

    def test_a_preparation_borrower_defers_retirement_until_release(self):
        original = self.prepare()
        borrower = dev_install.Borrower(str(self.trees))
        self.addCleanup(borrower.close)
        borrower.hold(original.parent.name)
        self.write_cart(self.source, b"replacement content")
        current = self.prepare()
        self.assertNotEqual(current, original)
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        borrower.close()
        self.wait_removed(original.parent)
        self.assertEqual((current / "payload/level.pck").read_bytes(), b"replacement content")

    def test_an_active_game_guard_preserves_its_installation(self):
        original = self.prepare()
        self.active_tree = original
        self.write_cart(self.source, b"replacement content")
        current = self.prepare()
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        self.active_tree = None
        dev_install.retire_pending(str(self.trees))
        self.wait_removed(original.parent)
        self.assertEqual((current / "payload/level.pck").read_bytes(), b"replacement content")

    def test_unreadable_reference_metadata_cannot_authorize_retirement(self):
        original = self.prepare()
        unknown = self.trees / ".installed-v1" / "sources" / (("f" * 64) + ".json")
        unknown.write_bytes(b"incomplete source locator")
        self.write_cart(self.source, b"replacement content")
        self.prepare()
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
        unknown.unlink()
        dev_install.retire_pending(str(self.trees))
        self.wait_removed(original.parent)

    def test_repeated_cancelled_candidates_do_not_accumulate_unreferenced_roots(self):
        original = self.prepare()
        home = original.parent.parent
        for content in (b"cancel one", b"cancel two", b"cancel three", b"cancel four"):
            self.write_cart(self.source, content)
            digest = dev_install.cart_digest(self.source)
            target = home / digest

            def cancel_after_directory_publish(operation):
                operation()
                if target.is_dir() and not (target / "published.json").exists():
                    raise InterruptedError("cancelled after candidate directory publication")

            with self.assertRaisesRegex(InterruptedError, "after candidate directory publication"):
                dev_install.prepare(
                    str(self.trees), str(self.source), dev_install.source_key(self.source),
                    validate.CAPS, 0, lambda *_: None, cancel_after_directory_publish, self.report)
            self.wait_removed(target)
            self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")
            roots = {entry.name for entry in home.iterdir() if entry.is_dir() and len(entry.name) == 64}
            self.assertEqual(roots, {original.parent.name})
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])

    def test_startup_reclaims_a_ticketed_candidate_left_before_locator_publication(self):
        original = self.prepare()
        self.write_cart(self.source, b"crashed candidate")
        digest = dev_install.cart_digest(self.source)
        target = original.parent.parent / digest

        def stop_after_directory_publish(operation):
            operation()
            if target.is_dir() and not (target / "published.json").exists():
                raise InterruptedError("publisher stopped before locator publication")

        # A killed process cannot execute its borrower-close cleanup.
        with mock.patch.object(dev_retirement, "retire_pending"):
            with self.assertRaisesRegex(InterruptedError, "before locator publication"):
                dev_install.prepare(
                    str(self.trees), str(self.source), dev_install.source_key(self.source),
                    validate.CAPS, 0, lambda *_: None, stop_after_directory_publish, self.report)
        self.assertTrue((target / "installed.json").is_file())
        self.assertFalse((target / "published.json").exists())
        dev_retirement.retire_pending(str(self.trees), recover=True)
        self.wait_removed(target)
        self.assertEqual((original / "payload/level.pck").read_bytes(), b"initial content")

    def test_reuse_cleans_an_owned_previous_tree_without_rewriting_payload(self):
        original = self.prepare()
        directory = original.parent
        previous = directory / "previous"
        previous.mkdir()
        (previous / "obsolete").write_bytes(b"old repair payload")
        payload = original / "payload/level.pck"
        before = payload.stat()
        dev_retirement.candidate(str(self.trees), directory.name)
        with mock.patch.object(validate, "extract", side_effect=AssertionError("asset rewrite")), \
                mock.patch.object(validate, "sha256_file", side_effect=AssertionError("payload rescan")):
            self.assertEqual(self.prepare(), original)
        self.assertFalse(previous.exists())
        after = payload.stat()
        self.assertEqual((before.st_ino, before.st_size, before.st_mtime_ns),
                         (after.st_ino, after.st_size, after.st_mtime_ns))
        self.assertEqual(payload.read_bytes(), b"initial content")

    def test_repeated_locator_sync_failures_keep_at_most_the_prior_and_current_roots(self):
        original = self.prepare()
        home = original.parent.parent
        sources = home / "sources"
        real_sync = dev_install.sync_dir

        def fail_locator_sync(path):
            if Path(path) == sources:
                raise OSError("locator sync failed")
            real_sync(path)

        for content in (b"first failed commit", b"second failed commit", b"third failed commit"):
            self.write_cart(self.source, content)
            with mock.patch.object(dev_install, "sync_dir", side_effect=fail_locator_sync):
                with self.assertRaisesRegex(OSError, "locator sync failed"):
                    self.prepare()
            roots = [entry for entry in home.iterdir() if entry.is_dir() and len(entry.name) == 64]
            self.assertLessEqual(len(roots), 2)
        current = self.prepare()
        roots = {entry.name for entry in home.iterdir() if entry.is_dir() and len(entry.name) == 64}
        self.assertEqual(roots, {current.parent.name})
        self.assertEqual((current / "payload/level.pck").read_bytes(), b"third failed commit")
        self.assertEqual(list(self.trees.glob(".prepare-*")), [])


if __name__ == "__main__":
    unittest.main()
