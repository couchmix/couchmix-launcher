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
from test_github import GID, META, RELEASES, REPO, Network, asset, zip_game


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

    def test_reconcile_only_reclaims_abandoned_runtime_uploads(self):
        stage = self.store.meta / "web-push-1234abcd"
        stage.mkdir()
        upload = stage / "bundle"
        upload.write_bytes(b"partial")
        other = self.store.meta / "web-push-keep"
        other.mkdir()
        link = self.store.meta / "web-push-abcdefgh"
        link.symlink_to(other)
        for directory in (self.store.meta, stage):
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self.store.reconcile()
                self.assertTrue(upload.exists())
            finally:
                os.close(fd)
        self.store.reconcile()
        self.assertFalse(stage.exists())
        self.assertTrue(link.is_symlink())
        self.assertTrue(other.is_dir())

    def release(self, tag, data=None):
        return self.publish((tag, False, data))[0]

    def publish(self, *releases, repo=REPO):
        """GitHub's release list, newest first: (tag, prerelease, archive or None)."""
        listed, artifacts = [], []
        for tag, prerelease, data in releases:
            data = zip_game() if data is None else data
            artifact = asset(data, tag=tag)
            artifact["browser_download_url"] = artifact["browser_download_url"].replace(REPO, repo, 1)
            listed.append({"tag_name": tag, "prerelease": prerelease, "assets": [artifact]})
            self.network.routes[artifact["browser_download_url"]] = data
            artifacts.append(artifact)
        self.network.routes[RELEASES.replace(REPO, repo, 1)] = listed
        with closing(sqlite3.connect(self.store.client.database)) as db, db:
            db.execute("DELETE FROM responses")
        return artifacts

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
        with patch("runner.saves._free_bytes", return_value=0):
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

    def test_channels_are_kept_per_console_and_per_game_before_install(self):
        self.assertEqual(self.store.default_channel(), "stable")
        self.assertEqual(self.store.channel_info(GID),
                         {"channel": "stable", "channel_override": None, "default_channel": "stable"})
        self.assertEqual(self.store.set_default_channel("prerelease"), {"default_channel": "prerelease"})
        self.assertEqual(self.store.effective_channel(GID), "prerelease")
        result = self.store.set_channel("github:SamPle/Game", "stable")
        self.assertEqual(result, {"id": GID, "channel": "stable", "channel_override": "stable",
                                  "default_channel": "prerelease"})
        self.assertEqual(self.store.channel_override(GID), "stable")
        self.publish(("v0.2.0-beta.1", True, None), ("v0.1.0", False, None))
        preview = self.store.preview(GID)
        self.assertEqual((preview["state"], preview["channel"], preview["latest_tag"], preview["latest_prerelease_tag"]),
                         ("not_installed", "stable", "v0.1.0", "v0.2.0-beta.1"))
        self.assertEqual(self.store.set_channel(GID, None)["channel"], "prerelease")
        self.assertIsNone(self.store.channel_override(GID))
        with closing(sqlite3.connect(self.store.client.database)) as db, db:
            db.execute("DELETE FROM responses")
        self.assertEqual(self.store.preview(GID)["latest_tag"], "v0.2.0-beta.1")
        for bad in (lambda: self.store.set_default_channel("beta"), lambda: self.store.set_channel(GID, "nightly"),
                    lambda: self.store.set_channel("dev:local", "stable")):
            with self.assertRaises(ValueError):
                bad()
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.default_channel(), "prerelease")

    def test_yanked_release_survives_restart_and_tracks_the_effective_channel(self):
        self.release("v2.0.0")
        self.store.install(GID)
        replacement = self.release("v1.0.0")
        page = self.store.preview(GID)
        self.assertEqual((page["latest_tag"], page["downgrade"], page["update_needed"]), ("v1.0.0", True, True))
        self.assertNotIn("release_checked_at", page)
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.games()[0]["update_needed"])
        offline = reopened.summary(reopened.game(GID), detail=True)
        self.assertTrue(offline["update_needed"])
        self.assertNotIn("update", offline)
        self.assertIsNone(reopened.next_due())
        reopened.set_default_channel("prerelease")
        self.assertFalse(reopened.games()[0]["update_needed"])
        self.assertEqual(reopened.next_due(spacing=0), (GID, REPO, "prerelease"))
        reopened.set_channel(GID, "stable")
        self.assertTrue(reopened.games()[0]["update_needed"])
        self.assertTrue(reopened.record_check(GID, "stable", None))
        self.assertFalse(reopened.record_check(GID, "prerelease", {"tag": "v1.0.0", "asset": replacement}))
        self.assertIsNone(reopened.next_due(spacing=0))  # The late result didn't replace the stable check.

    def test_replaced_asset_changes_badge_and_successful_install_invalidates_the_check(self):
        self.release("v1")
        self.store.install(GID)
        rebuilt = self.release("v1", zip_game(b"#!/bin/sh\nexit 1\n"))
        chosen = {"tag": "v1", "asset": rebuilt}
        self.assertTrue(self.store.record_check(GID, "stable", chosen))
        self.assertFalse(self.store.record_check(GID, "stable", chosen))
        self.assertFalse(self.store.install(GID)["update_needed"])
        self.assertEqual(self.store.next_due(), (GID, REPO, "stable"))
        self.store.record_check(GID, "stable", chosen)
        self.assertIsNone(self.store.next_due(spacing=0))
        self.store.install(GID, tag="v1")  # Already-installed early return.
        self.assertEqual(self.store.next_due(), (GID, REPO, "stable"))
        self.store.record_check(GID, "stable", chosen)
        self.store.remove(GID)
        self.assertFalse(self.store.record_check(GID, "stable", chosen))
        self.assertEqual(list(self.store.db.execute("SELECT game FROM game_updates")), [])

    def test_poll_spacing_and_stalest_first_survive_a_clock_jump(self):
        other_repo = "sample/other"
        other = "github:" + other_repo
        for repo in (other_repo, REPO):
            self.publish(("v1", False, None), repo=repo)
            self.store.install("github:" + repo)
        self.assertEqual(self.store.next_due(100), (GID, REPO, "stable"))
        self.store.record_check(GID, "stable", None, now=100)
        self.assertIsNone(self.store.next_due(699))
        self.assertEqual(self.store.next_due(700), (other, other_repo, "stable"))
        self.store.record_check(other, "stable", None, now=700)
        self.assertIsNone(self.store.next_due(100 + 8 * 3600 - 1))
        self.assertEqual(self.store.next_due(700 + 8 * 3600), (GID, REPO, "stable"))
        self.store.record_check(GID, "stable", None, now=100000)
        with patch("time.time", return_value=1300):
            self.assertEqual(self.store.next_due(), (GID, REPO, "stable"))
            self.store.record_check(GID, "stable", None)
            self.assertIsNone(self.store.next_due(spacing=0))

    def test_stale_offline_preview_and_late_poll_cannot_delay_or_undo_fresher_checks(self):
        with patch("time.time", return_value=1000):
            self.release("v1")
            self.store.install(GID)
            self.assertFalse(self.store.preview(GID)["update_needed"])
        with patch("time.time", return_value=31000):
            self.network.routes[RELEASES] = ConnectionResetError()
            self.store.preview(GID)
            self.assertEqual(self.store.next_due(), (GID, REPO, "stable"))
            self.assertTrue(self.store.record_check(GID, "stable", {"tag": "v2", "asset": asset(b"new")}))
            page = self.store.preview(GID)  # Same offline fallback still points to v1.
            self.assertTrue(page["update_needed"])
            self.assertNotIn("latest_tag", page)
            self.assertFalse(self.store.record_check(GID, "stable", None, now=30999))
            self.assertTrue(self.store.games()[0]["update_needed"])

    def test_switching_versions_keeps_one_install_and_the_shared_save(self):
        self.publish(("v0.2.0-beta.1", True, None), ("v0.1.0", False, None))
        stable = self.store.install(GID)
        self.assertEqual((stable["tag"], stable["prerelease"], stable["channel"]), ("v0.1.0", False, "stable"))
        save = self.store.save_dir(GID)
        save.mkdir(parents=True)
        (save / "slot").write_bytes(b"level 3")
        page = self.store.preview(GID)
        self.assertEqual((page["update_needed"], page["latest_prerelease_tag"], page["has_prereleases"]),
                         (False, "v0.2.0-beta.1", True))
        self.assertEqual([r["tag"] for r in page["releases"]], ["v0.2.0-beta.1", "v0.1.0"])
        # Picking the beta by hand opts this game in to pre-releases.
        beta = self.store.install(GID, tag="v0.2.0-beta.1")
        self.assertEqual((beta["tag"], beta["prerelease"], beta["channel_override"]),
                         ("v0.2.0-beta.1", True, "prerelease"))
        self.assertFalse(Path(stable["install_dir"]).exists())
        self.assertEqual(len(list((self.home / "github" / REPO).iterdir())), 1)
        page = self.store.preview(GID)
        self.assertEqual((page["update_needed"], page["latest_prerelease"], page["latest_prerelease_tag"]),
                         (False, True, None))
        # Back on Stable, the stable release is an older version.
        self.store.set_channel(GID, "stable")
        page = self.store.preview(GID)
        self.assertEqual((page["latest_tag"], page["update_needed"], page["downgrade"], page["prerelease"]),
                         ("v0.1.0", True, True, True))
        rolled = self.store.install(GID, tag="v0.1.0")
        self.assertEqual((rolled["tag"], rolled["prerelease"], rolled["channel"]), ("v0.1.0", False, "stable"))
        self.assertEqual((save / "slot").read_bytes(), b"level 3")
        self.assertEqual(rolled["save_path"], str(save))
        # The same build again is a no-op.
        self.assertEqual(self.store.install(GID, tag="v0.1.0")["install_dir"], rolled["install_dir"])
        with self.assertRaises(github.ReleaseError) as missing:
            self.store.install(GID, tag="v9.9.9")
        self.assertEqual(missing.exception.kind, "not_found")
        self.store.remove(GID)
        self.assertIsNone(self.store.channel_override(GID))
        self.assertEqual((save / "slot").read_bytes(), b"level 3")

    def test_stable_channel_explains_a_prerelease_only_repository(self):
        self.publish(("v0.1.0-alpha.1", True, None))
        with self.assertRaises(github.ReleaseError) as only:
            self.store.install(GID)
        self.assertEqual(only.exception.kind, "no_release")
        self.assertIn("pre-release", str(only.exception))
        self.store.set_channel(GID, "prerelease")
        game = self.store.install(GID)
        self.assertEqual((game["tag"], game["prerelease"]), ("v0.1.0-alpha.1", True))

    def test_prerelease_flag_survives_offline_and_older_libraries(self):
        self.publish(("v0.2.0-beta.1", True, None))
        self.store.set_channel(GID, "prerelease")
        self.store.install(GID)
        self.network.routes.clear()  # GitHub is unreachable now
        offline = self.store.summary(self.store.game(GID), detail=True)
        self.assertEqual((offline["prerelease"], offline["channel"], offline["channel_override"],
                          offline["default_channel"]), (True, "prerelease", "prerelease", "stable"))
        self.assertIs(self.store.games()[0]["prerelease"], True)
        # A library from before channels: no prerelease column or channel tables.
        self.store.close()
        with closing(sqlite3.connect(self.home / "meta/library.sqlite3")) as db, db:
            db.execute("ALTER TABLE games DROP COLUMN prerelease")
            db.execute("DROP TABLE game_channels")
            db.execute("DROP TABLE library_settings")
        reopened = Store(self.home)
        self.addCleanup(reopened.close)
        old = reopened.summary(reopened.game(GID), detail=True)
        self.assertEqual((old["tag"], old["prerelease"], old["channel"]), ("v0.2.0-beta.1", False, "stable"))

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

    def test_a_pre_release_that_waits_for_a_program_keeps_its_channel(self):
        multi = self.multi_zip({"bin/editor": b"#!/bin/sh\nexit 1\n", "bin/play": b"#!/bin/sh\nexit 0\n"})
        self.publish(("v0.2.0-beta.1", True, multi), ("v0.1.0", False, None))
        self.store.install(GID)
        self.store.preview(GID)
        self.assertIsNone(self.store.next_due(spacing=0))
        # Picked by hand from Switch version while the game follows stable.
        with self.assertRaises(ProgramChoiceRequired) as needed:
            self.store.install(GID, tag="v0.2.0-beta.1")
        pending = needed.exception
        self.assertEqual((pending.tag, pending.prerelease, pending.opt_in), ("v0.2.0-beta.1", True, True))
        self.assertIsNone(self.store.channel_override(GID))
        game = self.store.complete_pending(GID, pending.pending_dir, pending.tag, pending.asset_id, "bin/play",
                                           prerelease=pending.prerelease, opt_in=pending.opt_in)
        self.assertEqual((game["tag"], game["prerelease"], game["program"]), ("v0.2.0-beta.1", True, "bin/play"))
        self.assertEqual((game["channel"], game["channel_override"]), ("prerelease", "prerelease"))
        self.assertEqual(list(self.store.db.execute("SELECT game FROM game_updates")), [])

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
