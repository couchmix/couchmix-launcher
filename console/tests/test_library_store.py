"""Directory installs, crash recovery and per-profile save/data ownership."""

import fcntl
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import github
from library.store import MissingGame, ProgramChoiceRequired, Store, fsync_dir, remove_tree
from test_github import GID, META, REPO, Network, asset, zip_game


class DirectoryGames(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.store = Store(self.home)
        self.addCleanup(self.store.close)
        self.network = Network()
        self.store.client.open = self.network.open
        self.network.routes[github.API + "/repos/" + REPO] = META

    def release(self, tag, data=None):
        data = zip_game() if data is None else data
        artifact = asset(data, tag=tag)
        self.network.routes[github.API + f"/repos/{REPO}/releases/latest"] = {
            "tag_name": tag,
            "assets": [artifact],
        }
        self.network.routes[artifact["browser_download_url"]] = data
        with closing(sqlite3.connect(self.store.client.database)) as db, db:
            db.execute("DELETE FROM responses")
        return artifact

    def test_install_update_and_remove_preserve_save_and_internet_settings(self):
        self.release("v1")
        game = self.store.install(GID)
        self.assertEqual((game["repo"], game["tag"], game["state"]), (REPO, "v1", "installed"))
        self.assertEqual(game["title"], "game")
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "score").write_bytes(b"7")
        data = self.store.data_dir(GID)
        data.mkdir(parents=True)
        (data / "map").touch()
        self.store.set_internet(GID, True)
        self.store.played(GID, started=True)
        self.release("v2", zip_game(b"#!/bin/sh\nexit 1\n"))
        self.assertTrue(self.store.preview(GID)["update_needed"])

        def worker():
            try:
                return self.store.install(GID)
            finally:
                self.store.close()

        with ThreadPoolExecutor(1) as pool:
            other = pool.submit(worker).result()
        self.assertEqual(other["tag"], "v2")
        self.assertEqual(other["play_count"], 1)
        self.assertTrue(other["internet"])
        self.assertTrue((data / "map").is_file())
        self.assertEqual((save / "score").read_bytes(), b"7")
        self.assertFalse(Path(game["install_dir"]).exists())
        self.store.remove(GID)
        self.assertEqual(self.store.games(), [])
        self.assertEqual((save / "score").read_bytes(), b"7")

    def test_failed_update_keeps_old_generation_and_registered_metadata(self):
        self.release("v1")
        old = self.store.install(GID)
        self.release("v2", zip_game(name="../invalid"))
        with self.assertRaises(ValueError):
            self.store.install(GID)
        self.assertEqual(self.store.game(GID)["tag"], "v1")
        self.assertTrue(Path(old["install_dir"]).is_dir())
        self.assertEqual(list((self.home / "github" / REPO).glob(".stage-*")), [])

    def test_wrong_digest_keeps_library_empty(self):
        artifact = self.release("v1")
        artifact["digest"] = "sha256:" + 64 * "a"
        with self.assertRaisesRegex(ValueError, "digest"):
            self.store.install(GID)
        self.assertEqual(self.store.games(), [])

    def test_release_update_waits_for_launch_and_retains_old_running_tree(self):
        self.release("v1")
        old = self.store.install(GID)
        self.release("v2")
        publication, directory = self.store.hold_launch(GID)
        try:
            with self.assertRaisesRegex(ValueError, "launched or updated"):
                self.store.install(GID)
            publication.close()
            self.assertEqual(self.store.install(GID)["tag"], "v2")
            self.assertTrue(Path(old["install_dir"]).exists())
        finally:
            publication.close()
            os.close(directory)
        self.store.reconcile()
        self.assertFalse(Path(old["install_dir"]).exists())

    def test_migrates_profile_and_recovers_a_dev_publication_after_restart(self):
        self.store.close()
        other = self.home / "old"
        other.mkdir()
        (other / "profiles.json").write_text(
            json.dumps({"active": "jan", "profiles": [{"id": "jan", "name": "Jan", "avatar": 4}]})
        )
        saves = other / "saves/jan/dev-demo"
        saves.mkdir(parents=True)
        (saves / "level").touch()
        downloads = other / "data/dev-demo"
        downloads.mkdir(parents=True)
        (downloads / "level-pack").write_bytes(b"levels")
        old_game = other / "library/ab541cd4065a3db9/data"
        old_game.mkdir(parents=True)
        (old_game / "unmapped").touch()
        game = other / "dev/demo"
        game.mkdir(parents=True)
        program = game / "play"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        store = Store(other)
        self.addCleanup(store.close)
        self.assertEqual(store.active, "jan")
        self.assertEqual(store.games()[0]["id"], "dev:demo")
        self.assertTrue((store.save_dir("dev:demo") / "level").exists())
        self.assertTrue(store.clear_save("dev:demo")["had_save"])
        self.assertEqual((store.data_dir("dev:demo") / "level-pack").read_bytes(), b"levels")
        self.assertTrue((old_game / "unmapped").exists())

    def test_reclaims_staged_dev_trees_after_reload_and_uninstall(self):
        game = self.store.dev / "demo"
        game.mkdir()
        program = game / "play"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        self.store.register("demo")
        staged = self.store.dev / ".demo.stage-test"
        staged.mkdir()
        with self.store._publication("dev:demo"):
            self.store.reconcile()
            self.assertTrue(staged.exists())
        self.store.reconcile()
        self.assertFalse(staged.exists())
        staged.mkdir()
        self.store.remove("dev:demo")
        self.assertFalse(staged.exists())

    def test_quit_without_replaced_build_never_takes_the_publication_lock(self):
        with patch.object(self.store, "_publication") as lock:
            self.store.collect_dev_stages("dev:counter")
            lock.assert_not_called()

    def test_slow_stale_tree_deletion_does_not_block_immediate_uninstall(self):
        path = self.store.dev / "counter"
        path.mkdir()
        (path / "play").write_text("#!/bin/sh\nexit 0\n")
        (path / "play").chmod(0o755)
        gid = self.store.register("counter")
        staged = self.store.dev / ".counter.stage-old"
        staged.mkdir()
        (staged / "slow-delete").touch()
        deleting = threading.Event()
        resume = threading.Event()

        def slow_remove(tree):
            if (tree / "slow-delete").exists():
                deleting.set()
                self.assertTrue(resume.wait(5))
            remove_tree(tree)

        with patch("library.store.remove_tree", side_effect=slow_remove), ThreadPoolExecutor(1) as pool:
            cleanup = pool.submit(self.store.collect_dev_stages, gid)
            try:
                self.assertTrue(deleting.wait(5))
                self.assertEqual(self.store.remove(gid)["id"], gid)
            finally:
                resume.set()
            cleanup.result(5)
        self.assertEqual(list(self.store.dev.iterdir()), [])

    def test_collector_preserves_a_publisher_stage_and_a_running_build(self):
        gid = "dev:counter"
        staged = self.store.dev / ".counter.stage-pending"
        staged.mkdir()
        with self.store._publication(gid):
            self.store.collect_dev_stages(gid)
            self.assertTrue(staged.exists())
        fd = os.open(staged, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            self.store.collect_dev_stages(gid)
            self.assertTrue(staged.exists())
        finally:
            os.close(fd)
        self.store.collect_dev_stages(gid)
        self.assertFalse(staged.exists())

    def test_mixed_case_uses_one_history_setting_and_install_key(self):
        self.release("v1")
        mixed = "github:SamPle/Game"
        progress = []
        game = self.store.install(mixed, lambda *args: progress.append(args))
        self.assertEqual(game["id"], GID)
        self.assertEqual([p[0] for p in progress], ["downloading", "downloading", "verifying"])
        self.assertEqual(progress[0][1], 0)
        self.assertEqual(progress[-1][1:], (len(zip_game()), len(zip_game())))
        self.store.played(mixed, 9, started=True)
        self.store.set_internet(mixed, True)
        self.assertTrue(self.store.internet(GID))
        self.assertEqual(self.store.games()[0]["playtime_s"], 9)
        path = self.store.save_dir(mixed)
        path.mkdir(parents=True)
        (path / "saved").touch()
        with patch("library.store.fsync_dir", wraps=fsync_dir) as synced:
            self.assertTrue(self.store.clear_save(mixed)["had_save"])
            synced.assert_called_with(path.parent)
        path.mkdir()
        (path / "saved").touch()
        self.assertTrue(self.store.remove(mixed)["save_kept"])
        with self.assertRaises(MissingGame):
            self.store.game(GID)
        self.assertTrue((path / "saved").exists())

    def test_bad_deflate_and_storage_shortage_have_distinct_error_kinds(self):
        self.release("v1")
        with patch("library.archives.unpack", side_effect=zlib.error("invalid deflate stream")):
            with self.assertRaises(github.ReleaseError) as failure:
                self.store.install(GID)
        self.assertEqual(failure.exception.kind, "bad_archive")
        with patch("library.github.shutil.disk_usage") as usage:
            usage.return_value.free = 0
            with self.assertRaises(github.ReleaseError) as failure:
                self.store.install(GID)
        self.assertEqual(failure.exception.kind, "no_space")
        self.assertEqual(self.store.games(), [])

    def test_stale_dev_registration_cannot_change_the_observed_generation(self):
        path = self.store.dev / "client"
        path.mkdir()
        program = path / "run"
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        inode = path.stat()
        gen = f"dev:{inode.st_dev}:{inode.st_ino}"
        self.store.register("client", "Client", True, gen)
        with self.assertRaisesRegex(ValueError, "no longer current"):
            self.store.register("client", "Old", False, "dev:0:0")
        self.store.reconcile()
        row = self.store.game("dev:client")
        self.assertEqual((row["asset_id"], row["title"], row["pinned"]), (gen, "Client", True))

    def test_no_release_does_not_install_source_code(self):
        with self.assertRaisesRegex(ValueError, "latest GitHub Release"):
            self.store.install(GID)
        self.assertEqual(self.store.games(), [])
        self.assertEqual(len(self.network.calls), 1)

    @staticmethod
    def multi_zip(entries, manifest_obj=None):
        import io
        import zipfile
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for name, body in entries.items():
                info = zipfile.ZipInfo(name)
                info.external_attr = 0o100755 << 16
                z.writestr(info, body)
            if manifest_obj is not None:
                z.writestr("couchmix.json", json.dumps(manifest_obj))
        return out.getvalue()

    def test_multi_executable_install_cancel_complete_switch_and_updates(self):
        # Initial install with two ARM64 candidates stages a pending tree and does not commit.
        v1 = self.multi_zip({"bin/editor": b"#!/bin/sh\nexit 1\n", "bin/play": b"#!/bin/sh\nexit 0\n"})
        self.release("v1", v1)
        with self.assertRaises(ProgramChoiceRequired) as needed:
            self.store.install(GID)
        self.assertEqual(needed.exception.candidates, ("bin/editor", "bin/play"))
        self.assertTrue(needed.exception.pending_dir.is_dir())
        self.assertEqual(self.store.games(), [])

        # Cancelling removes the staged pending tree cleanly.
        retired = self.store.detach_pending(GID, needed.exception.pending_dir)
        self.store.retire_detached(retired)
        self.assertEqual(list((self.home / "github" / REPO).iterdir()), [])

        # Re-install and pick bin/play; invalid choices leave the pending tree intact.
        self.release("v1", v1)
        with self.assertRaises(ProgramChoiceRequired) as needed:
            self.store.install(GID)
        with self.assertRaises(ValueError):
            self.store.complete_pending(GID, needed.exception.pending_dir, needed.exception.tag,
                                        needed.exception.asset_id, "bin/missing")
        self.assertTrue(needed.exception.pending_dir.is_dir())
        installed = self.store.complete_pending(GID, needed.exception.pending_dir, needed.exception.tag,
                                                needed.exception.asset_id, "bin/play")
        self.assertEqual((installed["program"], installed["candidates"]), ("bin/play", ["bin/editor", "bin/play"]))
        self.assertEqual(self.store.program(GID), "bin/play")
        self.assertFalse(needed.exception.pending_dir.exists())

        # Switching launch program on an installed game persists and rejects invalid entries.
        switched = self.store.set_program(GID, "bin/editor")
        self.assertEqual(switched["program"], "bin/editor")
        self.assertEqual(self.store.program(GID), "bin/editor")
        self.assertEqual(self.store.game(GID)["program"], "bin/editor")
        with self.assertRaises(ValueError):
            self.store.set_program(GID, "../escape")

        # Update v2 still containing bin/editor reuses the saved choice automatically.
        v2 = self.multi_zip({"bin/editor": b"#!/bin/sh\nexit 2\n", "bin/play": b"#!/bin/sh\nexit 0\n"})
        self.release("v2", v2)
        updated = self.store.install(GID)
        self.assertEqual((updated["tag"], updated["program"], updated["candidates"]),
                         ("v2", "bin/editor", ["bin/editor", "bin/play"]))

        # Update v3 renaming both executables prompts again while preserving v2 if cancelled.
        v3 = self.multi_zip({"bin/client": b"#!/bin/sh\nexit 0\n", "bin/server": b"#!/bin/sh\nexit 1\n"})
        self.release("v3", v3)
        with self.assertRaises(ProgramChoiceRequired) as renamed:
            self.store.install(GID)
        self.assertEqual(renamed.exception.candidates, ("bin/client", "bin/server"))
        self.assertEqual(self.store.game(GID)["tag"], "v2")
        self.assertEqual(self.store.program(GID), "bin/editor")
        # Orphaned .pending-* directories are reclaimed on reconcile.
        self.store.reconcile()
        self.assertFalse(renamed.exception.pending_dir.exists())

        # Update v4 adding explicit exec in couchmix.json supersedes and clears the saved override.
        v4 = self.multi_zip({"bin/client": b"#!/bin/sh\nexit 0\n", "bin/server": b"#!/bin/sh\nexit 1\n"},
                            manifest_obj={"title": "Multi", "exec": ["bin/client"]})
        self.release("v4", v4)
        fixed = self.store.install(GID)
        self.assertEqual((fixed["tag"], fixed["program"], fixed["candidates"]), ("v4", "bin/client", []))
        self.assertIsNone(self.store.program(GID))
        with self.assertRaisesRegex(ValueError, "fixed"):
            self.store.set_program(GID, "bin/server")

        # Update v5 with a single renamed executable auto-detects without prompting.
        self.store.remove(GID)
        self.release("v1", v1)
        with self.assertRaises(ProgramChoiceRequired) as again:
            self.store.install(GID)
        self.store.complete_pending(GID, again.exception.pending_dir, again.exception.tag,
                                    again.exception.asset_id, "bin/play")
        self.release("v5", zip_game(b"#!/bin/sh\nexit 0\n", name="bin/solo"))
        solo = self.store.install(GID)
        self.assertEqual((solo["tag"], solo["program"], solo["candidates"]), ("v5", "bin/solo", []))
        self.assertIsNone(self.store.program(GID))
