"""Loose metadata and libraries must not bypass installation repair."""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile
from unittest import mock

from test_library_kit import cart, put_tree, write_cart
from library import dev_archive, dev_delta, dev_install, validate
from runner import pack


class RequiredFiles(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dev-install-files-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.source = self.base / "game.cmx"
        self.contents = {
            "payload/level.pck": b"bundled content",
            "payload/world.tres": b"world catalog",
            "payload/game.tscn": b"game package",
            "payload/music.ogg": b"sound data",
        }
        write_cart(self.source, cart(files=[("payload/", b""), *self.contents.items()]))
        self.trees = self.base / "dev-trees"
        self.events = []

    def prepare(self):
        return dev_install.prepare(
            str(self.trees), str(self.source), dev_install.source_key(self.source),
            validate.CAPS, 0, lambda *_: None, lambda operation: operation(),
            lambda **row: self.events.append(row))

    def test_missing_world_catalog_or_game_package_repairs_the_same_digest_install(self):
        _, root = self.prepare()
        digest = dev_install.cart_digest(self.source)
        for name in ("payload/world.tres", "payload/game.tscn"):
            with self.subTest(file=name):
                cached = dev_install.cache_files(root)
                Path(root, name).unlink()
                self.assertFalse(dev_install.cache_valid(cached))
                self.assertIsNone(dev_install.reuse(
                    str(self.trees), str(self.source), dev_install.source_key(self.source)))
                _, repaired = self.prepare()
                self.assertEqual(repaired, root)
                self.assertEqual(Path(repaired, name).read_bytes(), self.contents[name])
                self.assertEqual(dev_install.cart_digest(self.source), digest)
                self.assertFalse(self.events[-1]["reused"])

    def test_changed_asset_repairs_after_archive_freshness_changes(self):
        _, root = self.prepare()
        digest = dev_install.cart_digest(self.source)
        name = "payload/music.ogg"
        installed = Path(root, name)
        original = installed.stat()
        cached = dev_install.cache_files(root)
        installed.write_bytes(b"broken audio")
        os.utime(installed, ns=(original.st_atime_ns, original.st_mtime_ns))
        self.assertFalse(dev_install.cache_valid(cached))
        self.source.touch()
        _, repaired = self.prepare()
        self.assertEqual(dev_install.cart_digest(self.source), digest)
        self.assertEqual(Path(repaired, name).read_bytes(), self.contents[name])
        self.assertFalse(self.events[-1]["reused"])

    def test_relocated_parent_symlink_invalidates_cache_without_changing_leaf_metadata(self):
        _, root = self.prepare()
        cache = dev_install.cache_files(root)
        catalog = Path(root, "payload/world.tres")
        original = dev_install.fingerprint(catalog)
        assets = Path(root, "payload")
        moved = self.base / "relocated-assets"
        assets.rename(moved)
        assets.symlink_to(moved, target_is_directory=True)
        self.assertEqual(dev_install.fingerprint(catalog), original)
        self.assertFalse(dev_install.cache_valid(cache))
        self.assertIsNone(dev_install.reuse(
            str(self.trees), str(self.source), dev_install.source_key(self.source)))
        _, repaired = self.prepare()
        self.assertFalse(Path(repaired, "payload").is_symlink())
        self.assertEqual(Path(repaired, "payload/world.tres").read_bytes(), self.contents["payload/world.tres"])
        self.assertFalse(self.events[-1]["reused"])

    def test_incomplete_old_receipt_requires_repair(self):
        _, root = self.prepare()
        receipt_path = Path(root).parent / "installed.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["required"].pop("payload/game.tscn")
        receipt_path.write_text(json.dumps(receipt))
        self.assertIsNone(dev_install.reuse(
            str(self.trees), str(self.source), dev_install.source_key(self.source)))
        _, repaired = self.prepare()
        restored = json.loads((Path(repaired).parent / "installed.json").read_text())
        self.assertEqual(len(restored["required"]), restored["validation"]["files"])
        self.assertIn("payload/game.tscn", restored["required"])
        self.assertFalse(self.events[-1]["reused"])


class DeltaFiles(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.trees = self.base / "dev-trees"
        self.target = self.base / "game.cmx"
        self.src = self.base / "src"
        self.stage = self.base / ".push-0000000000000000.delta.tmp"
        self.stage.mkdir()
        put_tree(temporary.name, "src", files=[("data/level", b"level")])
        self.package()

    def package(self):
        pack.pack(self.src, self.target, stored_limit=validate.CAPS["cart_bytes"])
        (self.stage / "manifest.json").write_bytes(Path(str(self.target) + ".json").read_bytes())
        table = {}
        with zipfile.ZipFile(self.target) as archive:
            for info in archive.infolist()[1:]:
                data = archive.read(info)
                sha = hashlib.sha256(data).hexdigest()
                table[info.filename] = {"sha256": sha, "size": len(data),
                                        "mode": stat.S_IMODE(info.external_attr >> 16)}
                (self.stage / sha).write_bytes(data)
        (self.stage / "files.json").write_text(json.dumps(table))
        self.all_digests = {item["sha256"] for item in table.values()}

    def candidate(self, stack, plan=False):
        borrower = dev_install.Borrower(self.trees)
        stack.callback(borrower.close)
        return dev_delta.prepare(stack, self.trees, self.target, self.stage,
                                 dev_install.cart_digest(self.target), validate.CAPS,
                                 0, borrower, lambda: None, plan)

    def install(self, candidate=None):
        result, root = dev_install.prepare(
            self.trees, self.target, dev_install.source_key(self.target),
            validate.CAPS, 0, lambda *_: None, lambda operation: operation(),
            lambda **_: None, delta_candidate=candidate)
        self.assertTrue(result["ok"], result)
        return Path(root)

    def test_spare_never_overwrites_live_links_or_open_readers(self):
        spare = self.base / dev_archive.SPARE
        staged = self.base / "staged"
        for held_open in (False, True):
            with self.subTest(held_open=held_open):
                other = self.base / "old"
                other.write_bytes(b"old cart")
                os.link(other, spare)
                with other.open("rb") as reader:
                    if held_open:
                        other.unlink()
                    with dev_archive.private_output(staged, self.target, True) as out:
                        out.write(b"new")
                    self.assertEqual(reader.read(), b"old cart")
                if other.exists():
                    self.assertEqual(other.read_bytes(), b"old cart")
                    other.unlink()
                staged.unlink()

    def test_unopenable_spare_falls_back_to_private_output(self):
        spare = self.base / dev_archive.SPARE
        spare.write_bytes(b"old data")
        staged = self.base / "staged"
        real_open = os.open
        def deny_spare(path, flags, *args):
            if Path(path) == staged and flags & os.O_NOFOLLOW:
                raise PermissionError("unreadable spare")
            return real_open(path, flags, *args)
        with mock.patch.object(os, "open", side_effect=deny_spare):
            with dev_archive.private_output(staged, self.target, True) as out:
                out.write(b"new")
        self.assertEqual(staged.read_bytes()[:3], b"new")
        self.assertFalse(spare.exists())

    def test_legacy_receipt_requires_upload_and_keeps_original_fingerprints(self):
        legacy = self.install()
        snapshots = {path: dev_install.fingerprint(path) for path in legacy.rglob("*") if path.is_file()}
        with contextlib.ExitStack() as stack:
            self.assertEqual(set(self.candidate(stack, plan=True)), self.all_digests)
            _, _, candidate = self.candidate(stack)
            self.assertNotEqual((Path(candidate.root) / "data/level").stat().st_ino,
                                (legacy / "data/level").stat().st_ino)
        self.assertEqual(snapshots, {path: dev_install.fingerprint(path) for path in snapshots})
        self.assertEqual(Path(dev_install.checked_install(self.trees, legacy.parent.name)[1]), legacy)

    def test_delta_without_leases_hashes_once_without_linking_the_prior_install(self):
        with contextlib.ExitStack() as stack:
            _, _, cold = self.candidate(stack)
            old = self.install(cold)
        asset = old / "data/level"
        before = dev_install.fingerprint(asset)
        (self.src / "new-file").write_bytes(b"new")
        self.package()
        table = json.loads((self.stage / "files.json").read_text())
        size = sum(item["size"] for item in table.values())
        with mock.patch.object(dev_archive, "hold_read_lease",
                               side_effect=lambda fd: contextlib.nullcontext(lambda: False)), contextlib.ExitStack() as stack:
            archive, _, warm = self.candidate(stack)
            self.assertEqual(Path(archive).read_bytes(), self.target.read_bytes())
            self.assertEqual(warm.source_bytes_hashed, size)
            self.assertEqual(warm.copied_bytes, size)
            self.assertFalse(asset.samefile(Path(warm.root) / "data/level"))
        self.assertEqual(dev_install.fingerprint(asset), before)
        self.assertFalse(dev_archive.is_verified_inode((-1,), None))

    def test_duplicate_content_links_and_unlinks_preserve_both_tree_receipts(self):
        with contextlib.ExitStack() as stack:
            _, _, cold = self.candidate(stack)
            old = self.install(cold)
        hold = dev_install.Borrower(self.trees)
        hold.hold(old.parent.name)
        self.addCleanup(hold.close)
        old_asset = old / "data/level"
        receipt = (old.parent / "installed.json").read_bytes()
        (self.src / "copy").write_bytes(b"level")
        self.package()
        with contextlib.ExitStack() as stack:
            self.assertEqual(self.candidate(stack, plan=True), [])
            _, _, warm = self.candidate(stack)
            new = self.install(warm)
        self.assertTrue(old_asset.samefile(new / "data/level"))
        self.assertTrue(old_asset.samefile(new / "copy"))
        self.assertEqual((old.parent / "installed.json").read_bytes(), receipt)
        self.assertEqual(Path(dev_install.checked_install(self.trees, old.parent.name)[1]), old)
        hold.close()
        self.assertFalse(old.exists())
        self.assertEqual(Path(dev_install.checked_install(self.trees, new.parent.name)[1]), new)
        misses = dev_install._matches_relinked.cache_info().misses
        dev_install.checked_install(self.trees, new.parent.name)
        self.assertTrue(dev_install.cache_valid(dev_install.cache_files(new)))
        self.assertEqual(dev_install._matches_relinked.cache_info().misses, misses)
        asset = new / "copy"
        original = asset.stat()
        asset.write_bytes(b"other")
        os.utime(asset, ns=(original.st_atime_ns, original.st_mtime_ns))
        with self.assertRaises(ValueError):
            dev_install.checked_install(self.trees, new.parent.name)

    def test_link_source_swapped_after_receipt_verification(self):
        with contextlib.ExitStack() as stack:
            _, _, cold = self.candidate(stack)
            old = self.install(cold)
        write_entry = dev_delta._write_entry
        for rel in ("data", "data/level"):
            with self.subTest(component=rel):
                node = old / rel
                elsewhere = self.base / "elsewhere"

                def switch(stage, prior, prior_name, *args):
                    if prior_name == "data/level":
                        node.rename(elsewhere)
                        node.symlink_to(elsewhere)
                    return write_entry(stage, prior, prior_name, *args)

                with mock.patch.object(dev_delta, "_write_entry", side_effect=switch):
                    with contextlib.ExitStack() as stack, self.assertRaises(OSError):
                        self.candidate(stack)
                self.assertTrue(node.is_symlink())
                node.unlink()
                elsewhere.rename(node)
                self.assertEqual((old / "data/level").read_bytes(), b"level")

    def _install_staged_delta(self, arch, man, candidate):
        target_manifest = Path(str(self.target) + ".json")
        staged_key = dev_install.source_key(arch, man)

        def promote():
            dev_archive.propagate_plan(
                (arch, str(self.target)),
                lambda: os.replace(arch, self.target),
            )
            os.replace(man, target_manifest)
            return dev_install.source_key(self.target)

        result, root = dev_install.prepare(
            self.trees, arch, staged_key, validate.CAPS, 0,
            lambda *_: None, lambda operation: operation(), lambda **_: None,
            target_path=self.target, promote=promote,
            expected_sha256=candidate.digest, manifest_path=man,
            delta_candidate=candidate,
        )
        self.assertTrue(result["ok"], result)
        return Path(root)

    def test_prefix_reuse_skips_hashing_across_pushes_and_retirement(self):
        big = os.urandom(256 * 1024)
        (self.src / "data/big.bin").write_bytes(big)
        (self.src / "a-code").write_bytes(b"v1")
        # Force the non-CoW (ext4) spare-file path so seed_spare + Promotion recycling are exercised.
        with mock.patch.object(dev_archive, "_clone", return_value=False):
            expected_v1_path = self.base / "expected-v1.cmx"
            pack.pack(self.src, expected_v1_path, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
            expected_v1 = expected_v1_path.read_bytes()
            self._stage_from_archive(expected_v1_path)
            self.target.unlink()
            Path(str(self.target) + ".json").unlink()
            with contextlib.ExitStack() as stack:
                arch, man, cold = self._candidate_for(stack, self.expected_digest)
                old = self._install_staged_delta(arch, man, cold)
            old_inode = (old / "data/big.bin").stat().st_ino
            self.assertEqual(self.target.read_bytes(), expected_v1)
            self.assertTrue((self.base / dev_archive.SPARE).is_file())

            # Push #2: edit small file; large prefix should reuse with ~0 hashed/compared.
            (self.src / "a-code").write_bytes(b"v2-longer-payload" * 100)
            expected_cart = self.base / "expected-v2.cmx"
            pack.pack(self.src, expected_cart, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
            expected_v2 = expected_cart.read_bytes()
            self._stage_from_archive(expected_cart)
            with contextlib.ExitStack() as stack:
                arch2, man2, warm2 = self._candidate_for(stack, self.expected_digest)
                self.assertGreaterEqual(warm2.archive_bytes_reused, len(big))
                self.assertLess(warm2.archive_bytes_written, 64 * 1024)
                self.assertLess(warm2.archive_bytes_compared, 64 * 1024)
                self.assertLess(warm2.source_bytes_hashed, 64 * 1024)
                new2 = self._install_staged_delta(arch2, man2, warm2)
            self.assertEqual(self.target.read_bytes(), expected_v2)
            self.assertEqual((new2 / "data/big.bin").stat().st_ino, old_inode)

            # Push #1 tree was retired; verify Push #3 doesn't rehash surviving hardlink.
            self.assertFalse(old.exists())
            misses_before = dev_install._matches_relinked.cache_info().misses

            (self.src / "a-code").write_bytes(b"v3-another-edit" * 150)
            expected_cart3 = self.base / "expected-v3.cmx"
            pack.pack(self.src, expected_cart3, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
            expected_v3 = expected_cart3.read_bytes()
            self._stage_from_archive(expected_cart3)
            with contextlib.ExitStack() as stack:
                arch3, man3, warm3 = self._candidate_for(stack, self.expected_digest)
                self.assertGreaterEqual(warm3.archive_bytes_reused, len(big))
                self.assertLess(warm3.archive_bytes_written, 64 * 1024)
                self.assertLess(warm3.archive_bytes_compared, 64 * 1024)
                self.assertLess(warm3.source_bytes_hashed, 64 * 1024)
                new3 = self._install_staged_delta(arch3, man3, warm3)
            self.assertEqual((new3 / "data/big.bin").stat().st_ino, old_inode)
            self.assertEqual(dev_install._matches_relinked.cache_info().misses, misses_before)
            self.assertEqual(self.target.read_bytes(), expected_v3)

    def _stage_from_archive(self, archive_path):
        for child in self.stage.iterdir():
            child.unlink()
        (self.stage / "manifest.json").write_bytes(Path(str(archive_path) + ".json").read_bytes())
        table = {}
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist()[1:]:
                data = archive.read(info)
                sha = hashlib.sha256(data).hexdigest()
                table[info.filename] = {"sha256": sha, "size": len(data),
                                        "mode": stat.S_IMODE(info.external_attr >> 16)}
                (self.stage / sha).write_bytes(data)
        (self.stage / "files.json").write_text(json.dumps(table))
        self.expected_digest = dev_install.cart_digest(archive_path)

    def _candidate_for(self, stack, expected_digest):
        borrower = dev_install.Borrower(self.trees)
        stack.callback(borrower.close)
        return dev_delta.prepare(stack, self.trees, self.target, self.stage,
                                 expected_digest, validate.CAPS,
                                 0, borrower, lambda: None, False)

    def test_tampered_spare_invalidates_plan_and_produces_byte_exact_cart(self):
        big = os.urandom(256 * 1024)
        (self.src / "data/big.bin").write_bytes(big)
        with mock.patch.object(dev_archive, "_clone", return_value=False):
            expected_v1 = self.base / "expected-v1.cmx"
            pack.pack(self.src, expected_v1, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
            self._stage_from_archive(expected_v1)
            self.target.unlink()
            Path(str(self.target) + ".json").unlink()
            with contextlib.ExitStack() as stack:
                arch, man, cold = self._candidate_for(stack, self.expected_digest)
                self._install_staged_delta(arch, man, cold)
            spare = self.base / dev_archive.SPARE
            st = spare.stat()
            with spare.open("r+b") as handle:
                with zipfile.ZipFile(self.target) as archive:
                    handle.seek(archive.getinfo("data/big.bin").header_offset + 100)
                handle.write(bytes([handle.read(1)[0] ^ 0xFF]))
            os.utime(spare, ns=(st.st_atime_ns, st.st_mtime_ns))

            (self.src / "data/level").write_bytes(b"level-v2")
            expected_cart = self.base / "expected-tamper.cmx"
            pack.pack(self.src, expected_cart, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
            self._stage_from_archive(expected_cart)
            with contextlib.ExitStack() as stack:
                arch2, man2, warm2 = self._candidate_for(stack, self.expected_digest)
                # Tampered big.bin must NOT be reused from spare; its bytes are re-hashed & repaired.
                self.assertLess(warm2.archive_bytes_reused, len(big))
                self.assertGreaterEqual(warm2.source_bytes_hashed, len(big))
                self.assertEqual(Path(arch2).read_bytes(), expected_cart.read_bytes())

    def test_post_restart_fallback_verifies_spare_in_single_pass(self):
        big = os.urandom(256 * 1024)
        (self.src / "data/big.bin").write_bytes(big)
        expected_v1 = self.base / "expected-v1.cmx"
        pack.pack(self.src, expected_v1, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
        self._stage_from_archive(expected_v1)
        self.target.unlink()
        Path(str(self.target) + ".json").unlink()
        with contextlib.ExitStack() as stack:
            arch, man, cold = self._candidate_for(stack, self.expected_digest)
            self._install_staged_delta(arch, man, cold)
        # Simulate supervisor restart: drop in-memory ArchivePlans.
        with dev_archive._plans_lock:
            dev_archive._plans.clear()
            dev_archive._active_plans.clear()

        (self.src / "data/level").write_bytes(b"level-after-restart")
        expected_cart = self.base / "expected-restart.cmx"
        pack.pack(self.src, expected_cart, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
        self._stage_from_archive(expected_cart)
        with contextlib.ExitStack() as stack:
            arch2, man2, warm2 = self._candidate_for(stack, self.expected_digest)
            self.assertGreaterEqual(warm2.archive_bytes_reused, len(big))
            self.assertLess(warm2.archive_bytes_written, 64 * 1024)
            self.assertLess(warm2.archive_bytes_compared, 64 * 1024)
            self.assertGreaterEqual(warm2.source_bytes_hashed, len(big))
            self.assertEqual(Path(arch2).read_bytes(), expected_cart.read_bytes())

    def test_shifted_prefix_falls_back_cleanly_to_patch_writer(self):
        a = os.urandom(128 * 1024)
        b = os.urandom(128 * 1024)
        (self.src / "data/a.bin").write_bytes(a)
        (self.src / "data/b.bin").write_bytes(b)
        expected_v1 = self.base / "expected-v1.cmx"
        pack.pack(self.src, expected_v1, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
        self._stage_from_archive(expected_v1)
        self.target.unlink()
        Path(str(self.target) + ".json").unlink()
        with contextlib.ExitStack() as stack:
            arch, man, cold = self._candidate_for(stack, self.expected_digest)
            old = self._install_staged_delta(arch, man, cold)
        old_b_inode = (old / "data/b.bin").stat().st_ino

        # Resize first large file (at offset 0 under large_first) so second shifts offset.
        (self.src / "data/a.bin").write_bytes(os.urandom(140 * 1024))
        expected_cart = self.base / "expected-shifted.cmx"
        pack.pack(self.src, expected_cart, stored_limit=validate.CAPS["cart_bytes"], large_first=True)
        self._stage_from_archive(expected_cart)
        with contextlib.ExitStack() as stack:
            arch2, man2, warm2 = self._candidate_for(stack, self.expected_digest)
            self.assertEqual(warm2.archive_bytes_reused, 0)
            self.assertEqual(Path(arch2).read_bytes(), expected_cart.read_bytes())
            new = self._install_staged_delta(arch2, man2, warm2)
        self.assertEqual((new / "data/b.bin").stat().st_ino, old_b_inode)


if __name__ == "__main__":
    unittest.main()
