"""Tests for the stdlib-only native OS file watcher and polling fallback."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

DEV_DIR = Path(__file__).resolve().parents[1]
if str(DEV_DIR) not in sys.path:
    sys.path.insert(0, str(DEV_DIR))

import watcher  # noqa: E402
from test_tool import load_tool  # noqa: E402


class FileWatcherTests(unittest.TestCase):
    def test_each_edit_to_the_same_input_during_successive_builds_is_kept(self):
        native = mock.Mock(backend="inotify")
        files = {"main.c": 1}
        inputs = watcher.BuildWatch(native, files.copy, created_outputs=set())
        with mock.patch.object(watcher.time, "sleep"):
            for version in range(1, 5):
                self.assertTrue(inputs.pending()[0])
                self.assertEqual(inputs.current, {"main.c": version})
                files["main.c"] += 1
                inputs.complete()

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs native inotify")
    def test_recreated_directory_after_move_is_watched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            src = root / "src"
            src.mkdir(parents=True)
            with watcher.FileWatcher(root) as w:
                src.rename(Path(tmp) / "trash")
                src.mkdir()
                # Wait for the worker to install the new inode's watch.
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    w.clear()
                    (src / "probe").touch()
                    if w.wait(0.05):
                        break
                time.sleep(0.05)
                w.clear()
                (src / "probe").write_text("saved")
                self.assertTrue(w.wait(0.5))
                self.assertEqual(w.backend, "inotify")

    @unittest.skipUnless(os.name == "posix", "requires symlink support")
    def test_external_symlink_edits_trigger_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(watcher, "RECONCILE_INTERVAL", 0.04):
            root = Path(tmp) / "project"
            assets = Path(tmp) / "assets"
            root.mkdir()
            assets.mkdir()
            (root / "assets").symlink_to(assets)
            with watcher.FileWatcher(root) as w:
                w.clear()
                (assets / "level").write_text("updated")
                self.assertTrue(w.wait(0.5))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs native inotify")
    def test_broken_native_event_stream_switches_to_poll(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(watcher.select, "select", side_effect=OSError):
            with watcher.FileWatcher(tmp) as w:
                self.assertTrue(w.wait(1))
                self.assertEqual(w.backend, "poll")

    @unittest.skipUnless(sys.platform.startswith("linux"), "inotify backend is Linux-only")
    def test_inotify_detects_edits_deletes_renames_and_new_subdirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            target = src / "main.c"
            target.write_text("int a = 1;\n")

            with watcher.FileWatcher(root) as w:
                self.assertEqual(w.backend, "inotify")
                w.clear()
                self.assertFalse(w.changed())
                self.assertFalse(w.wait(0.04))

                # Modify existing file.
                def edit():
                    time.sleep(0.02)
                    target.write_text("int a = 2;\n")

                t = threading.Thread(target=edit)
                t.start()
                started = time.monotonic()
                self.assertTrue(w.wait(2.0))
                self.assertLess(time.monotonic() - started, 1.0)
                t.join(timeout=2.0)
                self.assertTrue(w.changed())
                w.clear()
                self.assertFalse(w.changed())

                # Create a brand new nested directory, then later write a file inside it.
                nested = root / "assets" / "levels"
                nested.mkdir(parents=True)
                self.assertTrue(w.wait(2.0))
                # Let inotify finish adding the watch for the new subdir.
                time.sleep(0.05)
                w.clear()
                self.assertFalse(w.changed())

                level_file = nested / "stage1.dat"
                level_file.write_bytes(b"hello")
                self.assertTrue(w.wait(2.0))
                w.clear()

                # Rename and delete.
                renamed = nested / "stage2.dat"
                level_file.rename(renamed)
                self.assertTrue(w.wait(2.0))
                w.clear()

                renamed.unlink()
                self.assertTrue(w.wait(2.0))

    @unittest.skipUnless(sys.platform.startswith("linux"), "inotify backend is Linux-only")
    def test_extra_paths_detects_parent_gitignore_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            project = parent / "game"
            project.mkdir()
            parent_ignore = parent / ".gitignore"
            parent_ignore.write_text("*.tmp\n")

            with watcher.FileWatcher(project, extra_paths=[parent_ignore], extra_interval=0.02) as w:
                self.assertEqual(w.backend, "inotify")
                w.clear()
                self.assertFalse(w.wait(0.05))
                parent_ignore.write_text("*.tmp\nbuild/\n")
                self.assertTrue(w.wait(1.0))
                self.assertTrue(w.changed())

    def test_env_forces_poll_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"COUCHMIX_WATCHER": "poll"}):
                with watcher.FileWatcher(tmp) as w:
                    self.assertEqual(w.backend, "poll")
                    w.clear()
                    self.assertTrue(w.changed())
                    self.assertTrue(w.wait(0.01))

    @unittest.skipUnless(sys.platform.startswith("linux"), "inotify backend is Linux-only")
    def test_init_enospc_falls_back_to_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(watcher, "_InotifyBackend", side_effect=OSError(28, "No space left on device")):
                with watcher.FileWatcher(tmp) as w:
                    self.assertEqual(w.backend, "poll")
                    self.assertTrue(w.changed())

    @unittest.skipUnless(sys.platform.startswith("linux"), "inotify backend is Linux-only")
    def test_dynamic_subdir_overflow_falls_back_to_poll(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with watcher.FileWatcher(root) as w:
                self.assertEqual(w.backend, "inotify")
                w.clear()
                # Force _add_tree to raise ENOSPC when a new subdir is created.
                with mock.patch.object(w._backend_obj, "_add_tree", side_effect=OSError(28, "No space")):
                    (root / "newdir").mkdir()
                    deadline = time.monotonic() + 2.0
                    while w.backend != "poll" and time.monotonic() < deadline:
                        time.sleep(0.01)
                self.assertEqual(w.backend, "poll")
                self.assertTrue(w.changed())

    def test_project_watcher_configures_native_extra_paths_and_external_fallback(self):
        cli = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            (parent / ".gitignore").write_text("ignored/\n")
            proj_dir = parent / "mygame"
            proj_dir.mkdir()
            (proj_dir / "couchmix-dev.json").write_text(json.dumps({
                "name": "mygame",
                "cart": "dist",
                "build": "true",
                "watch": ["src/**/*"],
            }))
            proj = cli.Project(str(proj_dir / "couchmix-dev.json"))
            with cli.project_watcher(proj) as w:
                if sys.platform.startswith("linux"):
                    self.assertEqual(w.backend, "inotify")
                self.assertIn(str((parent / ".gitignore").resolve()), w._extra_paths)

            # External watch pattern falls back to poll.
            (proj_dir / "couchmix-dev.json").write_text(json.dumps({
                "name": "mygame",
                "cart": "dist",
                "build": "true",
                "watch": ["../shared/**/*"],
            }))
            ext_proj = cli.Project(str(proj_dir / "couchmix-dev.json"))
            with cli.project_watcher(ext_proj) as w:
                self.assertEqual(w.backend, "poll")

    def test_fsevents_settles_one_batch_interval_after_the_last_edit(self):
        services, system = mock.Mock(), mock.Mock()
        services.CFStringCreateWithCString.return_value = 1
        with mock.patch.object(watcher.ctypes, "CDLL", side_effect=[services, system]):
            native = watcher._FSEventsBackend(".", lambda: None)
            native.close()
        latency, flags = services.FSEventStreamCreate.call_args.args[-2:]
        self.assertEqual(latency, 0.02)
        self.assertFalse(flags & 0x02, "NoDefer delivers the first event before coalescing")
        system.dispatch_sync_f.assert_called_once()
        w = mock.Mock(backend="fsevents")
        final = {"a.c": 1, "b.c": 1}
        scan = mock.Mock(side_effect=[final, final])
        with mock.patch.object(watcher.time, "sleep") as sleep:
            self.assertEqual(watcher.settle_edits(w, scan, {"a.c": 1}), final)
        self.assertEqual(sleep.call_args_list, [mock.call(0.02), mock.call(0.02)])

    def test_dev_builds_once_after_a_multi_file_save(self):
        cli = load_tool()
        cli.dev_modules()
        import terminal_ui

        project = mock.Mock(build_cmd="build", dir=os.getcwd(), created_outputs=None)
        files = {"a.c": 0, "b.c": 0}
        project.scan.side_effect = lambda captures: files.copy()
        built = []

        def build(**kwargs):
            built.append(files.copy())
            if not files["a.c"]:
                return False, "a.c:2:4: error: missing name", 0
            return True, "", 0
        project.build.side_effect = build

        watcher = mock.Mock()

        def first_save(timeout):
            files["a.c"] = 1
            watcher.wait.side_effect = KeyboardInterrupt
        watcher.wait.side_effect = first_save

        def second_save(seconds):
            self.assertEqual(seconds, 0.05)
            files["b.c"] = 1

        with mock.patch.object(cli, "project_watcher", return_value=nullcontext(watcher)), \
                mock.patch.object(cli, "Agent"), mock.patch.object(cli, "report"), \
                mock.patch.object(cli, "say"), mock.patch.object(cli.time, "sleep", side_effect=second_save), \
                mock.patch.object(cli, "cycle", side_effect=[(False, None, False), (True, "digest", False)]), \
                mock.patch.object(cli, "viewer_post") as post, \
                mock.patch.object(cli, "viewer_attachment", return_value=nullcontext()), \
                mock.patch.object(terminal_ui, "Terminal", return_value=nullcontext(mock.Mock(tty=False))), \
                mock.patch.object(terminal_ui, "LiveLog"), self.assertRaises(KeyboardInterrupt):
            target = mock.Mock(viewer_keys={"host": "a" * 64, "browser": "b" * 64})
            cli.dev_session(mock.Mock(verbose=False, viewer_port=5999), project, target, set())
        self.assertEqual(built, [{"a.c": 0, "b.c": 0}, {"a.c": 1, "b.c": 1}])
        events = [call.args[2] for call in post.call_args_list
                  if call.args[1] == "/_dev/build" and call.args[2]["state"] != "log"]
        self.assertEqual([e["state"] for e in events], ["building", "build_error", "building", "reloaded", "idle"])
        self.assertEqual((events[1]["file"], events[1]["line"]), ("a.c", 2))

    def test_zipapp_bundles_watcher(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("build_zipapp", DEV_DIR / "build-zipapp.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "couchmix.pyz"
            mod.build(out)
            with zipfile.ZipFile(out) as z:
                self.assertIn("watcher.py", z.namelist())


if __name__ == "__main__":
    unittest.main()
