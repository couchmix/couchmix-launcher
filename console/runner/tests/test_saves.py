"""Save durability, downloaded-data quotas and disk usage on directory games."""
import errno
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from runner import saves


class Saves(unittest.TestCase):
    """SaveWatch.sync: what changed since the last sync fsynced, file then
    directories, opened with no symlink followed (the game owns the tree),
    and nothing but files and directories."""

    def setUp(self):
        self.top = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.top)
        self.save = os.path.join(self.top, "profile", "game")
        os.makedirs(self.save)
        self.synced = []
        real = os.fsync

        def fsync(fd):
            self.synced.append(os.path.relpath(os.readlink(f"/proc/self/fd/{fd}"), self.top))
            real(fd)
        os.fsync = fsync
        self.addCleanup(setattr, os, "fsync", real)

    def write(self, rel, data=b"x"):
        p = os.path.join(self.save, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)

    def settle(self, w):
        w.poll()
        saved, over = w.poll()
        self.assertEqual((saved, over), (True, None))

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_changed_files_then_their_directories(self):
        self.write("old.bin")
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("slot1/deep/progress.json")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 4))
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game", "profile"])
        self.assertEqual(w.sync(), (0, 0), "nothing new")
        del self.synced[:]
        os.remove(os.path.join(self.save, "old.bin"))
        self.write("slot1/deep/progress.json", b"more")
        self.settle(w)
        self.assertEqual(w.sync(), (1, 3), "the profile's directory only the first time")
        self.assertEqual(self.synced, ["profile/game/slot1/deep/progress.json", "profile/game/slot1/deep",
                                       "profile/game/slot1", "profile/game"])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_no_symlink_is_followed_and_a_fifo_is_let_be(self):
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("d/save.bin")
        outside = os.path.join(self.top, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "save.bin"), "wb") as f:
            f.write(b"x")
        os.mkfifo(os.path.join(self.save, "pipe"))
        self.settle(w)
        # Between the scan and the sync, the game swaps its directory for
        # a symlink out of its saves.
        shutil.rmtree(os.path.join(self.save, "d"))
        os.symlink(outside, os.path.join(self.save, "d"))
        files, _ = w.sync()
        self.assertEqual(files, 0)
        self.assertFalse([p for p in self.synced if p.startswith("outside")], self.synced)
        self.assertNotIn("profile/game/pipe", self.synced)

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "reads fds' paths from /proc")
    def test_the_cards_failure_is_raised_once_the_rest_is_synced(self):
        w = saves.SaveWatch(self.save, 1 << 20)
        self.write("a.bin")
        self.write("b.bin")
        self.settle(w)
        recorded = os.fsync

        def failing(fd):
            if os.readlink(f"/proc/self/fd/{fd}").endswith("a.bin"):
                raise OSError(errno.EIO, "Input/output error")
            recorded(fd)
        os.fsync = failing
        with self.assertRaises(OSError) as cm:
            w.sync()
        self.assertEqual(cm.exception.errno, errno.EIO)
        self.assertEqual(self.synced, ["profile/game/b.bin", "profile/game", "profile"], "the rest synced")
        os.fsync = recorded
        self.assertEqual(w.sync(), (2, 1), "both files again, and their directory")
        self.assertEqual(w.sync(), (0, 0))

    def test_directories_count_toward_the_file_cap(self):
        """Empty directories have no size, but each takes the card's space:
        without a count a game could make them without end."""
        for n in range(3):
            os.makedirs(os.path.join(self.save, f"d{n}"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 0, ()), "files only, under the cap")
        w = saves.SaveWatch(self.save, 1 << 20, max_files=3)
        os.makedirs(os.path.join(self.save, "d3"))
        self.assertEqual(saves.scan(self.save, max_files=3), (0, 4, None), "past it")
        self.assertEqual(w.poll(), (False, "its saves are over 3 files and directories"))
        self.assertEqual(saves.cache_over(self.save, 1 << 20, max_files=3),
                         "its shader cache is over 3 files and directories")
        self.assertIsNone(saves.cache_over(self.save, 1 << 20, max_files=4))

    def test_downloaded_data_quota_and_low_space_only_after_growth(self):
        self.write("levels", b"")
        self.write("dlc/receipt", b"paid")
        initial = saves.data_usage(self.save)
        self.assertEqual((initial.bytes, initial.entries, initial.has_data), (4, 3, True))
        with mock.patch("os.statvfs", return_value=mock.Mock(f_bavail=0, f_frsize=4096)) as space:
            self.assertIsNone(saves.data_over(self.save, initial, initial))
            space.assert_not_called()
            self.write("dlc/receipt", b"paid-more")
            self.assertIn("grew", saves.data_over(self.save, saves.data_usage(self.save), initial))
        with mock.patch.object(saves, "DATA_FILES_CAP", 1):
            usage = saves.data_usage(self.save)
            self.assertIn("files and directories", saves.data_over(self.save, usage, initial))
        with mock.patch.object(saves, "DATA_CAP", 1):
            self.assertIn("downloaded data is over", saves.data_over(self.save, initial, initial))
        os.chmod(os.path.join(self.save, "dlc"), 0o300)
        self.addCleanup(os.chmod, os.path.join(self.save, "dlc"), 0o700)
        usage = saves.data_usage(self.save)
        self.assertTrue(usage.has_data)
        self.assertIn("unreadable", saves.data_over(self.save, usage, initial))
        self.assertEqual(self.synced, [])

    def test_unreadable_directories_caught_by_quota_checks(self):
        for mode in (0o000, 0o400, 0o200):
            with self.subTest(mode=oct(mode)):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                save_dir = os.path.join(tmp.name, "save")
                hidden = os.path.join(save_dir, "hidden")
                os.makedirs(hidden)
                with open(os.path.join(hidden, "secret.bin"), "wb") as f:
                    f.write(b"x" * 1024)
                w = saves.SaveWatch(save_dir, 1 << 20, max_files=10)
                os.chmod(hidden, mode)
                self.addCleanup(os.chmod, hidden, 0o700)
                self.assertEqual(saves.scan(save_dir, max_files=10), (0, 11, None))
                self.assertEqual(saves._scan(save_dir, max_files=10), (0, 1, None, True))
                self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
                self.assertEqual(saves.cache_over(save_dir, 1 << 20, max_files=10),
                                 "its shader cache contains an unreadable directory or file")

        root_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(root_tmp.cleanup)
        save_root = os.path.join(root_tmp.name, "save")
        os.makedirs(save_root)
        w = saves.SaveWatch(save_root, 1 << 20, max_files=10)
        os.chmod(save_root, 0o000)
        self.addCleanup(os.chmod, save_root, 0o700)
        self.assertEqual(saves.scan(save_root, max_files=10), (0, 11, None))
        self.assertEqual(saves._scan(save_root, max_files=10), (0, 0, None, True))
        self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
        self.assertEqual(saves.cache_over(save_root, 1 << 20, max_files=10),
                         "its shader cache contains an unreadable directory or file")

    def test_chmod_dirs_nofollow_restores_nested_and_skips_symlinks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        root = os.path.join(tmp.name, "save")
        a = os.path.join(root, "a")
        b = os.path.join(a, "b")
        c = os.path.join(b, "c")
        os.makedirs(c)
        with open(os.path.join(c, "file.bin"), "wb") as f:
            f.write(b"ok")
        os.symlink(outside, os.path.join(root, "link_out"))
        os.symlink(outside, os.path.join(a, "link_nested"))

        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(c, 0o000)
        os.chmod(b, 0o200)
        os.chmod(a, 0o400)
        os.chmod(root, 0o000)

        saves.chmod_dirs_nofollow(root)

        for d in (root, a, b, c):
            self.assertEqual(stat.S_IMODE(os.stat(d).st_mode) & 0o700, 0o700, d)
        self.assertEqual(os.listdir(c), ["file.bin"])
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)

    def test_symlink_root_and_trailing_slash_rejected(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = os.path.join(tmp.name, "outside")
        os.makedirs(outside)
        os.chmod(outside, 0o000)
        self.addCleanup(os.chmod, outside, 0o700)

        link = os.path.join(tmp.name, "save_link")
        os.symlink(outside, link)
        for target in (link, link + os.sep):
            with self.subTest(target=target):
                saves.chmod_dirs_nofollow(target)
                self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o000)
                self.assertEqual(saves._scan(target, max_files=10), (0, 0, None, True))
                self.assertEqual(saves.scan(target, max_files=10), (0, 11, None))

    def test_wide_sibling_tree_under_tight_rlimit_nofile(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "wide")
        os.makedirs(root)
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        for i in range(150):
            d = os.path.join(root, f"d{i:03d}")
            os.makedirs(d)
            os.chmod(d, 0o000)

        code = (
            "import os, resource, stat, sys\n"
            "from runner import saves\n"
            "root = sys.argv[1]\n"
            "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
            "resource.setrlimit(resource.RLIMIT_NOFILE, (min(100, hard), hard))\n"
            "before_fds = len(os.listdir('/proc/self/fd'))\n"
            "saves.chmod_dirs_nofollow(root)\n"
            "after_chmod_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_chmod_fds <= before_fds + 1, (before_fds, after_chmod_fds)\n"
            "for i in range(150):\n"
            "    mode = stat.S_IMODE(os.stat(os.path.join(root, f'd{i:03d}')).st_mode)\n"
            "    assert (mode & 0o700) == 0o700, (i, oct(mode))\n"
            "total, files, fp, unreadable = saves._scan(root, max_files=1000)\n"
            "assert not unreadable and files == 0 and fp == (), (total, files, fp, unreadable)\n"
            "after_scan_fds = len(os.listdir('/proc/self/fd'))\n"
            "assert after_scan_fds <= before_fds + 1, (before_fds, after_scan_fds)\n"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = CONSOLE
        r = subprocess.run([sys.executable, "-c", code, root], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

    def test_0500_dir_restored_and_preexisting_unreadable_savewatch_safe(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = os.path.join(tmp.name, "save")
        ro_dir = os.path.join(root, "ro")
        os.makedirs(ro_dir)
        secret = os.path.join(ro_dir, "data.bin")
        with open(secret, "wb") as f:
            f.write(b"abc")
        self.addCleanup(saves.chmod_dirs_nofollow, root)
        os.chmod(ro_dir, 0o500)
        saves.chmod_dirs_nofollow(root)
        self.assertEqual(stat.S_IMODE(os.stat(ro_dir).st_mode) & 0o700, 0o700)
        os.unlink(secret)

        locked = os.path.join(root, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0o000)
        w = saves.SaveWatch(root, 1 << 20, max_files=10)
        self.assertIsNone(w.reported)
        self.assertEqual(w.poll(), (False, "its saves contain an unreadable directory or file"))
        self.assertIsNone(w.reported)
        self.assertEqual(w.sync(), (0, 0))


class SaveProgress(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.TemporaryDirectory()
        self.addCleanup(self.top.cleanup)
        self.save = os.path.join(self.top.name, "save")
        os.mkdir(self.save)

    def write(self, name="slot.bin", data=b"one"):
        path = os.path.join(self.save, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as stream:
            stream.write(data)
        return path

    def settled(self, watch):
        watch.poll()
        self.assertEqual(watch.poll(), (True, None))

    def test_atomic_replacement_with_same_size_and_mtime_is_synced(self):
        path = self.write()
        prior = os.stat(path)
        watch = saves.SaveWatch(self.save, 1 << 20)
        replacement = os.path.join(self.top.name, "replacement")
        with open(replacement, "wb") as stream:
            stream.write(b"two")
        os.utime(replacement, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        os.replace(replacement, path)
        self.settled(watch)
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")

    def test_in_progress_sync_remains_observable_without_waiting(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        entered, release = threading.Event(), threading.Event()
        errors, records = [], []

        def blocked(_fd):
            if not entered.is_set():
                entered.set()
                release.wait()
            return True

        def sync():
            try:
                watch.sync(observer=records.append)
            except Exception as error:
                errors.append(error)

        with mock.patch.object(saves, "_fsync", side_effect=blocked):
            thread = threading.Thread(target=sync, daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(1.0))
                progress = watch.sync_progress()
                current = progress["current"]
                self.assertEqual((current["phase"], current["event"]), ("file_sync", "start"))
                self.assertEqual(current["path"], "slot.bin")
                self.assertGreater(current["thread_id"], 0)
                self.assertEqual(watch.poll(), (False, None))
            finally:
                release.set()
                thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(watch.sync_progress()["current"]["event"], "end")
        start = next(record for record in records if record["phase"] == "file_sync")
        end = next(record for record in records
                   if record["phase"] == "file_sync" and record["event"] == "end")
        self.assertEqual(start["operation_id"], end["operation_id"])
        self.assertGreaterEqual(end["monotonic_ns"], start["monotonic_ns"])

    def test_error_preserves_unsynced_snapshot_and_retry_identity(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        prior = watch.synced
        with mock.patch.object(saves, "_fsync", side_effect=[OSError(errno.EIO, "fault"), True, True]):
            with self.assertRaises(OSError):
                watch.sync()
        self.assertEqual(watch.synced, prior)
        failed = watch.sync_progress()["current"]
        self.assertEqual((failed["event"], failed["errno"]), ("error", errno.EIO))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync()[0], 1)
        current = watch.sync_progress()["current"]
        self.assertGreater(current["sync_id"], failed["sync_id"])
        self.assertEqual(current["event"], "end")

    def test_diagnostic_bounds_and_observer_failure_preserve_sync(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        directory = "a" * 200 + "/" + "b" * 100
        for index in range(80):
            self.write(f"{directory}/item{index:03}")
        self.settled(watch)
        observer = mock.Mock(side_effect=RuntimeError("lost diagnostics"))
        with mock.patch.object(saves, "_fsync", return_value=True):
            self.assertEqual(watch.sync(observer=observer)[0], 80)
        progress = watch.sync_progress()
        self.assertLessEqual(observer.call_count, saves.SYNC_EVENT_LIMIT)
        self.assertLessEqual(len(progress["recent"]), saves.SYNC_HISTORY_LIMIT)
        self.assertGreater(progress["history_dropped"], 0)
        self.assertGreater(progress["event_dropped"], 0)
        self.assertEqual(progress["observer_failed"], observer.call_count)
        self.assertTrue(any(record["path_truncated"] for record in progress["recent"]))
        self.assertTrue(all(len(record["path"]) <= saves.SYNC_PATH_LIMIT for record in progress["recent"]))
        self.assertEqual(progress["current"]["event"], "end")

    def test_missing_save_root_is_a_visible_sync_failure(self):
        watch = saves.SaveWatch(self.save, 1 << 20)
        self.write()
        self.settled(watch)
        os.rename(self.save, self.save + "-removed")
        with self.assertRaises(OSError) as error:
            watch.sync()
        self.assertEqual(error.exception.errno, errno.ENOENT)
        self.assertEqual(watch.sync_progress()["current"]["errno"], errno.ENOENT)
