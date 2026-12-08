"""Directory installs, crash recovery and per-profile save/data ownership."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import github
from library.store import Store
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
        with sqlite3.connect(self.store.client.database) as db:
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
        with ThreadPoolExecutor(1) as pool:
            other = pool.submit(self.store.install, GID).result()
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

    def test_no_release_does_not_install_source_code(self):
        with self.assertRaisesRegex(ValueError, "latest GitHub Release"):
            self.store.install(GID)
        self.assertEqual(self.store.games(), [])
        self.assertEqual(len(self.network.calls), 1)
