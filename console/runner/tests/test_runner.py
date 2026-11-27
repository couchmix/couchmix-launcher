"""Godot manifest, sandbox, saves, shim and Wayland checks."""

import errno
import json
import os
import re
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

CONSOLE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, CONSOLE)
from runner import jail, manifest, pack, run, saves, wayland  # noqa: E402

WALLS = os.path.join(CONSOLE, "runner", "tests", "walls")
CART = {"couchmix": 1, "runtime": "couchmix-godot", "adapter": "godot-4", "payload": "payload/game.pck"}


class Manifest(unittest.TestCase):
    def ok(self, **kw):
        obj = CART.copy()
        obj.update(kw)
        return manifest.Manifest(obj)

    def refused(self, reason, obj):
        with self.assertRaises(manifest.Refused) as c:
            manifest.Manifest(obj)
        self.assertEqual(c.exception.reason, reason, c.exception.detail)

    def test_defaults(self):
        m = self.ok()
        self.assertEqual((m.payload, m.save_max), ("payload/game.pck", 64 << 20))

    def test_format(self):
        self.refused("manifest_damaged", {"exec": ["bin/game"]})
        self.refused("manifest_damaged", {"couchmix": True, "exec": ["bin/game"]})
        self.refused("format_unsupported", {"couchmix": 2, "exec": ["bin/game"]})

    def test_runtime(self):
        self.refused("runtime_unsupported", {**CART, "runtime": "couchmix-2"})

    def test_exec(self):
        for bad in ([], ["/bin/sh"], ["../x"], ["a//b"], ["./a"], ["a/"], [1], "bin/game", ["x"] * 33):
            self.refused("bad_exec", {**CART, "exec": bad})

    def test_env(self):
        self.refused("bad_env", {**CART, "env": {"GAME_DATA": "/app/assets"}})

    def test_offline(self):
        self.refused("manifest_damaged", {**CART, "net": {"endpoints": ["example.org"]}})

    def test_native_scale(self):
        self.assertFalse(self.ok().native_scale)
        self.assertTrue(self.ok(native_scale=True).native_scale)
        self.refused("manifest_damaged", {**CART, "native_scale": 1})
        self.refused("manifest_damaged", {**CART, "native_scale": "yes"})

    def test_save(self):
        self.assertEqual(self.ok(save={"max_bytes": 1024}).save_max, 1024)
        self.refused("save_too_large", {**CART, "save": {"max_bytes": 257 << 20}})
        self.refused("manifest_damaged", {**CART, "save": {"max_bytes": -1}})

    def test_loads(self):
        self.assertEqual(manifest.loads(b'{"a": 1}'), {"a": 1})
        for bad in (b"[]", b"{", b'{"a": 1, "a": 2}', b"\xff", b" " * (65 * 1024)):
            with self.assertRaises(manifest.Refused):
                manifest.loads(bad)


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


class Command(unittest.TestCase):
    def jail(self, **kw):
        m = manifest.Manifest({**CART, "save": {"max_bytes": 4096}})
        env = {"WAYLAND_DISPLAY": "wayland-9", "XDG_RUNTIME_DIR": "/nonexistent", "SDL_AUDIODRIVER": "dummy",
               "LIBGL_ALWAYS_SOFTWARE": "1", "LD_PRELOAD": "/evil.so", "HOME": "/home/x", "SECRET": "s"}
        return jail.Jail("/carts/x", "/saves/x", m, heartbeat_fd=7, control_fd=8, environ=env,
                         dri=["/dev/dri/card1", "/dev/dri/renderD128"], shim="/opt/shim.so", **kw)

    def test_the_scale_is_hidden_unless_the_cart_says(self):
        """A 4K TV is a 1920x1080 screen to a game (the shim's
        COUCHMIX_HIDE_SCALE), unless its manifest says native_scale."""
        self.assertEqual(self.jail().env()["COUCHMIX_HIDE_SCALE"], "1")
        m = manifest.Manifest({**CART, "native_scale": True})
        e = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so").env()
        self.assertNotIn("COUCHMIX_HIDE_SCALE", e)

    def test_env(self):
        e = self.jail(fullscreen=True).env()
        self.assertEqual(e["HOME"], "/save")
        self.assertEqual(e["LD_PRELOAD"], jail.JAIL_SHIM)
        self.assertNotIn("LD_LIBRARY_PATH", e)
        self.assertEqual((e["COUCHMIX_HEARTBEAT_FD"], e["COUCHMIX_CONTROL_FD"]), ("7", "8"))
        self.assertEqual(e["COUCHMIX_SAVE_MAX"], "4096")
        self.assertEqual(e["COUCHMIX_FULLSCREEN"], "1")
        self.assertEqual((e["SDL_AUDIODRIVER"], e["LIBGL_ALWAYS_SOFTWARE"]), ("dummy", "1"))
        self.assertNotIn("SECRET", e)
        self.assertNotIn("WAYLAND_DISPLAY", e)  # its socket doesn't exist here
        self.assertEqual(e["SDL_VIDEO_WAYLAND_WMCLASS"], "couchmix-game")
        self.assertEqual(e["COUCHMIX_APP_ID"], "couchmix-game")  # the shim's, for every window
        self.assertEqual(e["COUCHMIX_HIDE_CURSOR"], "1")  # the shim's: no pointer over the game
        self.assertEqual(e["COUCHMIX_HIDE_SHADER_CACHE"], "1")  # Mesa owns driver shader/pipeline caches
        self.assertNotIn("MESA_SHADER_CACHE_DIR", e)  # no cache given: Mesa's is in /tmp, with XDG_CACHE_HOME
        self.assertEqual(e["XDG_CACHE_HOME"], "/tmp/.cache")

    def test_shader_cache(self):
        j = self.jail(cache_dir="/caches/x")
        e = j.env()
        self.assertEqual((e["MESA_SHADER_CACHE_DIR"], e["MESA_SHADER_CACHE_MAX_SIZE"]), ("/var/cache/mesa", "128M"))
        self.assertEqual(e["XDG_CACHE_HOME"], "/var/cache/xdg")
        s = " ".join(j.argv(10, 11, 12, 13))
        self.assertIn("--bind /caches/x/mesa /var/cache/mesa", s)
        self.assertIn("--bind /caches/x/xdg /var/cache/xdg", s)
        no_cache = " ".join(self.jail().argv(10, 11, 12, 13))
        self.assertNotIn("/var/cache/mesa", no_cache)
        self.assertNotIn("/var/cache/xdg", no_cache)

    def test_prepare_cache_dir_migrates_legacy_mesa_cache(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_db = os.path.join(d, "mesa_shader_cache_db", "part0")
            os.makedirs(legacy_db)
            with open(os.path.join(legacy_db, "mesa.db"), "wb") as f:
                f.write(b"mesa")
            link = os.path.join(d, "stray-link")
            os.symlink("/etc/hosts", link)
            mesa_dir, xdg_dir = jail.prepare_cache_dir(d)
            self.assertEqual((mesa_dir, xdg_dir), (os.path.join(d, "mesa"), os.path.join(d, "xdg")))
            self.assertTrue(os.path.isdir(mesa_dir))
            self.assertTrue(os.path.isdir(xdg_dir))
            self.assertTrue(os.path.isfile(os.path.join(mesa_dir, "mesa_shader_cache_db", "part0", "mesa.db")))
            self.assertFalse(os.path.exists(os.path.join(d, "mesa_shader_cache_db")))
            self.assertTrue(os.path.islink(link))
            # A second call is idempotent and leaves existing xdg/ untouched.
            with open(os.path.join(xdg_dir, "app.cache"), "wb") as f:
                f.write(b"xdg")
            jail.prepare_cache_dir(d)
            self.assertTrue(os.path.isfile(os.path.join(xdg_dir, "app.cache")))

    def test_supervisor_deadline_reaches_the_game(self):
        environment = self.jail(extra_env={"COUCHMIX_HEARTBEAT_DEADLINE_NS": "125000000"}).env()
        self.assertEqual(environment["COUCHMIX_HEARTBEAT_DEADLINE_NS"], "125000000")

    def test_vram_budget_passthrough_and_supervisor_override(self):
        m = manifest.Manifest(CART.copy())
        unset_jail = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim="/opt/shim.so")
        self.assertNotIn("COUCHMIX_VRAM_BUDGET", unset_jail.env())

        forwarded_jail = jail.Jail(
            "/carts/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824", "UNRELATED": "x"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(forwarded_jail.env()["COUCHMIX_VRAM_BUDGET"], "1073741824")
        self.assertNotIn("UNRELATED", forwarded_jail.env())
        self.assertIn("--setenv COUCHMIX_VRAM_BUDGET 1073741824", " ".join(forwarded_jail.argv(10, 11, 12, 13)))

        overridden_jail = jail.Jail(
            "/carts/x", "/saves/x", m,
            environ={"COUCHMIX_VRAM_BUDGET": "1073741824"},
            extra_env={"COUCHMIX_VRAM_BUDGET": "1415577600"},
            dri=[], shim="/opt/shim.so",
        )
        self.assertEqual(overridden_jail.env()["COUCHMIX_VRAM_BUDGET"], "1415577600")

    def test_panfrost_and_v3d_env_prefixes_and_etc_vulkan_reach_the_jail(self):
        j = jail.Jail(
            "/carts/x",
            "/saves/x",
            manifest.Manifest(CART.copy()),
            environ={"V3D_DEBUG": "perf", "PAN_MESA_DEBUG": "sync", "PANFROST_DEBUG": "1", "OTHER_DEBUG": "no"},
            dri=["/dev/dri/card0", "/dev/dri/renderD128"],
            shim="/opt/shim.so",
        )
        e = j.env()
        self.assertEqual((e["V3D_DEBUG"], e["PAN_MESA_DEBUG"], e["PANFROST_DEBUG"]), ("perf", "sync", "1"))
        self.assertNotIn("OTHER_DEBUG", e)
        self.assertIn("--ro-bind-try /etc/vulkan /etc/vulkan", " ".join(j.argv(10, 11, 12, 13)))

    def test_argv(self):
        j = self.jail()
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[0], "bwrap")
        for flag in ("--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--disable-userns",
                     "--die-with-parent", "--clearenv"):
            self.assertIn(flag, a)
        s = " ".join(a)
        self.assertIn("--ro-bind /carts/x /app", s)
        self.assertIn("--bind /saves/x /save", s)
        self.assertIn("--dev-bind /dev/dri/renderD128 /dev/dri/renderD128", s)
        self.assertIn("--dev-bind /dev/dri/card1 /dev/dri/card1", s)
        self.assertIn("--ro-bind /opt/shim.so /run/couchmix/couchmix-shim.so", s)
        self.assertIn(f"--size {jail.TMP_BYTES} --tmpfs /tmp", s)
        self.assertIn(f"--size {jail.RUN_BYTES} --tmpfs /run", s)
        self.assertIn(f"--ro-bind-try /nonexistent/pulse/native /run/user/{os.getuid()}/pulse/native", s)
        self.assertNotIn("pipewire-0", s)
        self.assertNotIn("/etc/pipewire", s)
        self.assertIn("--seccomp 10 --info-fd 13", s)
        self.assertIn("--file 11 /etc/passwd --file 12 /etc/group", s)
        self.assertEqual(a[a.index("--") + 1:], j.man.host_exec(j.renderer))
        self.assertEqual(a[-2:], ["--renderer", j.renderer])
        # The game's environment is only what --setenv gives it.
        setenv = {a[i + 1]: a[i + 2] for i, x in enumerate(a) if x == "--setenv"}
        self.assertEqual(setenv, j.env())

    def test_missing_shim_fails_closed_unless_unrequired(self):
        m = manifest.Manifest(CART.copy())
        with tempfile.NamedTemporaryFile(suffix=".so") as custom:
            with mock.patch.object(jail, "SHIM_PLACES", ()):
                self.assertEqual(jail.find_shim({"COUCHMIX_SHIM": custom.name}), custom.name)
                found = jail.Jail("/carts/x", "/saves/x", m, environ={"COUCHMIX_SHIM": custom.name}, dri=[])
                self.assertEqual(found.shim, custom.name)

                missing = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim=None)
                self.assertIsNone(missing.shim)
                with self.assertRaisesRegex(RuntimeError, "couchmix-shim.so"):
                    missing.build()

                unreq = jail.Jail("/carts/x", "/saves/x", m, environ={}, dri=[], shim=None, require_shim=False)
                r1, w1 = os.pipe()
                r2, w2 = os.pipe()
                r3, w3 = os.pipe()
                r4, w4 = os.pipe()
                try:
                    os.close(w1)
                    os.close(w2)
                    os.close(w3)
                    os.close(w4)
                    with (
                        mock.patch.object(jail, "seccomp_filter_fd", return_value=r1),
                        mock.patch.object(jail, "_memfd", side_effect=[r2, r3, r4]),
                    ):
                        argv, _fds = unreq.build()
                    self.assertNotIn(jail.JAIL_SHIM, argv)
                    self.assertNotIn("LD_PRELOAD", unreq.env())
                finally:
                    unreq.release()

    def test_exit_reason(self):
        self.assertEqual(jail.exit_reason(0), (None, 0))
        self.assertEqual(jail.exit_reason(3), (None, 3))
        self.assertEqual(jail.exit_reason(139), (11, None))
        self.assertEqual(jail.exit_reason(-9), (9, None))

    def test_bwraps_info_from_two_threads(self):
        """bwrap's info fd read by two threads at once (the supervisor's
        find_game and anything else that asks game_pid): each gets the pid,
        though bwrap's JSON comes in pieces, and the fd is closed once."""
        import threading
        import time
        j = self.jail()
        j.info_r, w = os.pipe()
        got = []
        readers = [threading.Thread(target=lambda: got.append(j.read_info(5.0))) for _ in range(2)]
        for t in readers:
            t.start()
        os.write(w, b'{\n    "child-pid": 4')
        time.sleep(0.2)
        os.write(w, b'242\n}\n')
        for t in readers:
            t.join(10)
        self.assertEqual(got, [4242, 4242])
        self.assertIsNone(j.info_r)
        self.assertEqual(j.read_info(0.1), 4242)
        os.close(w)

    def test_bwraps_info_slow_then_said(self):
        """A read that times out before bwrap says keeps what it had and the
        fd: a later one gets the pid. One whose bwrap closed the fd without
        a word gets None, and the fd is closed."""
        j = self.jail()
        j.info_r, w = os.pipe()
        os.write(w, b'{"child-pid": ')
        self.assertIsNone(j.read_info(0.1))
        self.assertIsNotNone(j.info_r)
        os.write(w, b'77}')
        self.assertEqual(j.read_info(1.0), 77)
        os.close(w)
        j = self.jail()
        j.info_r, w = os.pipe()
        os.close(w)
        self.assertIsNone(j.read_info(1.0))
        self.assertIsNone(j.info_r)
        j.release()

    def test_the_runner_ends_as_the_game_did(self):
        """A game killed by SIGKILL (the OOM killer) or SIGTERM kills the
        runner with the same signal; an exit code comes back as it was.
        Not SIGSEGV: the Mac files a crash report for every one."""
        for rc, want in ((-9, -9), (137, -9), (143, -15), (-15, -15), (3, 3), (0, 0)):
            r = subprocess.run([sys.executable, "-c", f"import sys; from runner import run; sys.exit(run.exit_like({rc}))"],
                               cwd=CONSOLE, capture_output=True, text=True)
            self.assertEqual(r.returncode, want, (rc, r.stderr))


def libwayland_client():
    for d in ("/usr/lib/aarch64-linux-gnu", "/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib"):
        p = os.path.join(d, "libwayland-client.so.0")
        if os.path.exists(p):
            return p
    return None


@unittest.skipUnless(libwayland_client() and shutil.which("readelf"), "needs libwayland-client and readelf")
class WaylandRequests(unittest.TestCase):
    def test_every_request_reaches_the_array_call_through_the_plt(self):
        """The shim gives every window the game's app id from
        wl_proxy_marshal_array_flags. A request from the protocol's inline
        functions goes to libwayland-client's own wl_proxy_marshal_flags
        (GLFW takes it by name from its own handle), and only reaches the
        shim if that calls the array call through the PLT, as Debian's
        build does. A build linked -Bsymbolic wouldn't."""
        r = subprocess.run(["readelf", "-rW", libwayland_client()], capture_output=True, text=True)
        self.assertRegex(r.stdout, r"JUMP_SLOT\s+\S+\s+wl_proxy_marshal_array_flags")


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
class ShimIdle(unittest.TestCase):
    def test_idle_and_separate_render_thread_pause(self):
        """The shim's idle checkpoints and cooperative pause work both when
        the main thread presents directly and when a dedicated render thread
        presents while the initial main thread runs the event/sleep loop."""
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            stub_so = os.path.join(build, "libnative-stub.so")
            idle_bin = os.path.join(build, "shim_idle_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"]
            subprocess.run(
                ["cc", *cflags, "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-o", stub_so, os.path.join(runner_dir, "tests", "native_stub.c")],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-o", idle_bin, os.path.join(runner_dir, "tests", "shim_idle_test.c"),
                 "-lpthread", "-ldl"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ, LD_PRELOAD=shim_so)
            r = subprocess.run([idle_bin, stub_so], env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("shim idle test: ok", r.stdout)


class RunUnpackSafety(unittest.TestCase):
    def _write_zip(self, path, entries):
        with zipfile.ZipFile(path, "w") as zf:
            for item in entries:
                name, data = item[0], item[1]
                compress_type = item[2] if len(item) > 2 else zipfile.ZIP_DEFLATED
                external_attr = item[3] if len(item) > 3 else (0o100644 << 16)
                zi = zipfile.ZipInfo(name)
                zi.compress_type = compress_type
                zi.external_attr = external_attr
                zf.writestr(zi, data)

    def _manifest_bytes(self, **extra):
        obj = {**CART, "name": "UnpackSafety"}
        obj.update(extra)
        return json.dumps(obj).encode()

    def test_valid_cmx_unpacks_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmx = os.path.join(tmp, "game.cmx")
            self._write_zip(cmx, [("manifest.json", self._manifest_bytes()), (CART["payload"], b"GDPC")])
            dest = os.path.join(tmp, "dest")
            man = run.unpack(cmx, dest)
            self.assertFalse(os.access(os.path.join(dest, man.payload), os.X_OK))

    def test_entry_count_entry_size_and_total_size_caps(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmx = os.path.join(tmp, "caps.cmx")
            self._write_zip(cmx, [
                ("manifest.json", self._manifest_bytes()),
                (CART["payload"], b"GDPC", zipfile.ZIP_DEFLATED, 0o100755 << 16),
                ("payload/assets/a.bin", b"x" * 900),
                ("payload/assets/b.bin", b"y" * 900),
            ])

            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, os.path.join(tmp, "d1"), max_entries=3)
            self.assertEqual(c.exception.reason, "too_large")

            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, os.path.join(tmp, "d2"), max_entry_bytes=512)
            self.assertEqual(c.exception.reason, "file_too_large")

            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, os.path.join(tmp, "d3"), max_total_bytes=1500)
            self.assertEqual(c.exception.reason, "too_large")

    def test_lying_zip_header_stream_cap_refused(self):
        import zlib
        with tempfile.TemporaryDirectory() as tmp:
            cmx = os.path.join(tmp, "bomb.cmx")
            self._write_zip(cmx, [
                ("manifest.json", self._manifest_bytes()),
                (CART["payload"], b"GDPC", zipfile.ZIP_DEFLATED, 0o100755 << 16),
                ("payload/assets/bomb.bin", b"A" * 8192, zipfile.ZIP_DEFLATED),
            ])
            with zipfile.ZipFile(cmx) as zf:
                bomb_zi = zf.getinfo("payload/assets/bomb.bin")
                local_off = bomb_zi.header_offset
            with open(cmx, "rb") as f:
                raw = bytearray(f.read())
            self.assertEqual(struct.unpack_from("<I", raw, local_off + 22)[0], 8192)
            struct.pack_into("<I", raw, local_off + 22, 512)
            cd_needle = b"payload/assets/bomb.bin"
            cd_name_off = raw.rfind(cd_needle)
            cd_hdr_off = cd_name_off - 46
            self.assertEqual(raw[cd_hdr_off:cd_hdr_off + 4], b"PK\x01\x02")
            self.assertEqual(struct.unpack_from("<I", raw, cd_hdr_off + 24)[0], 8192)
            struct.pack_into("<I", raw, cd_hdr_off + 24, 512)
            with open(cmx, "wb") as f:
                f.write(raw)

            d_crc = os.path.join(tmp, "d_crc")
            os.mkdir(d_crc)
            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, d_crc, max_entry_bytes=1024)
            self.assertEqual(c.exception.reason, "zip_damaged")
            self.assertEqual(os.path.getsize(os.path.join(d_crc, "payload", "assets", "bomb.bin")), 0)

            forged_crc = zlib.crc32(b"A" * 512) & 0xFFFFFFFF
            struct.pack_into("<I", raw, local_off + 14, forged_crc)
            struct.pack_into("<I", raw, cd_hdr_off + 16, forged_crc)
            with open(cmx, "wb") as f:
                f.write(raw)

            d_forged = os.path.join(tmp, "d_forged")
            os.mkdir(d_forged)
            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, d_forged, max_entry_bytes=1024)
            self.assertEqual(c.exception.reason, "zip_damaged")

    def test_manifest_max_enforced_before_json_load(self):
        huge = b'{**CART, "pad": "' + (b"x" * manifest.MANIFEST_MAX) + b'"}'
        with tempfile.TemporaryDirectory() as tmp:
            cmx = os.path.join(tmp, "huge_man.cmx")
            self._write_zip(cmx, [
                ("manifest.json", huge),
                (CART["payload"], b"GDPC", zipfile.ZIP_DEFLATED, 0o100755 << 16),
            ])
            dest = os.path.join(tmp, "dest")
            os.mkdir(dest)
            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, dest)
            self.assertEqual(c.exception.reason, "manifest_damaged")

            cart_dir = os.path.join(tmp, "cart_dir")
            os.makedirs(os.path.join(cart_dir, "bin"))
            with open(os.path.join(cart_dir, "manifest.json"), "wb") as f:
                f.write(huge)
            with open(os.path.join(cart_dir, "bin", "game"), "wb") as f:
                f.write(b"GDPC")
            with self.assertRaises(manifest.Refused) as c:
                run.read_manifest(cart_dir)
            self.assertEqual(c.exception.reason, "manifest_damaged")
            self.assertEqual(run.main([cart_dir, "--print"]), 64)

    def test_symlinks_rejected_in_cmx(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmx = os.path.join(tmp, "symlink.cmx")
            self._write_zip(cmx, [
                ("manifest.json", self._manifest_bytes()),
                (CART["payload"], b"GDPC", zipfile.ZIP_DEFLATED, 0o100755 << 16),
                ("lib/libevil.so.1", b"/etc/passwd", zipfile.ZIP_STORED, 0o120777 << 16),
            ])
            dest = os.path.join(tmp, "dest")
            os.mkdir(dest)
            with self.assertRaises(manifest.Refused) as c:
                run.unpack(cmx, dest)
            self.assertEqual(c.exception.reason, "bad_tree")



@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
class ShimAuditFixes(unittest.TestCase):
    def test_sdl2_sdl3_and_rtld_local_hooks_and_wait_sliced_errors(self):
        """Compiles shim.c and SDL2/SDL3/RTLD_LOCAL tests cleanly without warnings
        and verifies RTLD_LOCAL dlsym hook storage, SDL_WaitEvent error bailout,
        SDL3 _Bool return masking, COUCHMIX_APP_ID strdup anti-spoofing, and
        CLOCK_MONOTONIC pause condvar."""
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            local_dir = os.path.join(build, "local")
            os.mkdir(local_dir)
            shim_so = os.path.join(build, "couchmix-shim.so")
            sdl2_stub = os.path.join(build, "libSDL2-stub.so")
            sdl3_stub = os.path.join(build, "libSDL3-stub.so")
            shim_test = os.path.join(build, "shim_test")
            shim3_test = os.path.join(build, "shim3_test")
            shim_local_test = os.path.join(build, "shim_local_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-Werror", "-fPIC"]

            def cc(*args):
                r = subprocess.run(["cc", *cflags, *args], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(r.stderr, "")

            cc("-fvisibility=hidden", "-shared", "-o", shim_so,
               os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
               "-ldl", "-lpthread")
            cc("-shared", "-o", sdl2_stub, os.path.join(runner_dir, "tests", "sdl_stub.c"))
            cc("-shared", "-o", sdl3_stub, os.path.join(runner_dir, "tests", "sdl3_stub.c"))
            cc("-o", shim_test, os.path.join(runner_dir, "tests", "shim_test.c"),
               f"-L{build}", "-lSDL2-stub", f"-Wl,-rpath,{build}", "-lpthread", "-ldl")
            cc("-o", shim3_test, os.path.join(runner_dir, "tests", "shim3_test.c"),
               f"-L{build}", "-lSDL3-stub", f"-Wl,-rpath,{build}", "-lpthread")
            for soname in ("libwayland-client.so.0", "libopenal.so.1", "libopenal.so.0"):
                cc("-shared", f"-Wl,-soname,{soname}", "-o", os.path.join(local_dir, soname),
                   os.path.join(runner_dir, "tests", "native_stub.c"))
            cc("-shared", "-Wl,-soname,libSDL2-2.0.so.0", "-o", os.path.join(local_dir, "libSDL2-2.0.so.0"),
               os.path.join(runner_dir, "tests", "sdl_stub.c"))
            cc("-shared", "-Wl,-soname,libSDL3.so.0", "-o", os.path.join(local_dir, "libSDL3.so.0"),
               os.path.join(runner_dir, "tests", "sdl3_stub.c"))
            cc("-o", shim_local_test, os.path.join(runner_dir, "tests", "shim_local_test.c"),
               "-lpthread", "-ldl")

            env = dict(os.environ, LD_PRELOAD=shim_so)
            for cmd in (
                [shim_test],
                [shim_test, "quit-playing"],
                [shim3_test],
                [shim3_test, "quit-playing"],
                [shim_local_test, local_dir, "libopenal.so.1"],
                [shim_local_test, local_dir, "libopenal.so.0"],
            ):
                r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, f"{cmd}: {r.stdout}{r.stderr}")


class ShimVram(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "needs C compiler")
    def test_portable_vram_budget_parsing_and_clamping(self):
        """Exercises shim.c's _Static_assert Vulkan ABI checks, COUCHMIX_VRAM_BUDGET
        parsing, VkPhysicalDeviceMemoryProperties clamping, and
        VkPhysicalDeviceMemoryProperties2 + VK_EXT_memory_budget pNext clamping."""
        runner_dir = os.path.join(CONSOLE, "runner")
        with tempfile.TemporaryDirectory() as build:
            portable_bin = os.path.join(build, "shim_vram_portable")
            subprocess.run(
                ["cc", "-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter",
                 "-DCOUCHMIX_VRAM_PORTABLE_TEST", "-DSHIM_VRAM_PORTABLE_MAIN",
                 "-o", portable_bin,
                 os.path.join(runner_dir, "shim.c"),
                 os.path.join(runner_dir, "tests", "shim_vram_test.c")],
                check=True, capture_output=True, text=True,
            )
            r = subprocess.run([portable_bin], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("shim portable vram test: ok", r.stdout)

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
    def test_vulkan_loader_preload_vram_clamping(self):
        """Exercises LD_PRELOAD Vulkan heap clamping across unset/0/invalid,
        standalone COUCHMIX_VRAM_BUDGET, heartbeat-active COUCHMIX_VRAM_BUDGET,
        RTLD_LOCAL dlopen, dlsym, vkGetInstanceProcAddr (including hidden KHR),
        direct PLT symbol calls, and layer/ICD pass-through."""
        runner_dir = os.path.join(CONSOLE, "runner")
        test_src = os.path.join(runner_dir, "tests", "shim_vram_test.c")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            loader_so = os.path.join(build, "libvulkan.so.1")
            layer_so = os.path.join(build, "layer.so")
            local_bin = os.path.join(build, "shim_vram_test")
            direct_bin = os.path.join(build, "shim_vram_direct_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"]
            subprocess.run(
                ["cc", *cflags, "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-soname,libvulkan.so.1", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_VRAM_STUB_LOADER", "-o", loader_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_VRAM_STUB_LAYER", "-o", layer_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-o", local_bin, test_src, "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-DSHIM_VRAM_TEST_DIRECT", "-o", direct_bin, test_src,
                 f"-L{build}", "-l:libvulkan.so.1", "-Wl,-rpath,$ORIGIN", "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ, LD_PRELOAD=shim_so)
            for binary, mode in ((local_bin, "RTLD_LOCAL"), (direct_bin, "linked")):
                with self.subTest(mode=mode):
                    r = subprocess.run([binary, loader_so, layer_so], env=env,
                                       capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    self.assertIn(f"shim vram preload test ({mode}): ok", r.stdout)


class ShimShaderCache(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("cc"), "needs Linux ELF toolchain")
    def test_egl_gl_and_vulkan_shader_cache_ownership(self):
        """Exercises COUCHMIX_HIDE_SHADER_CACHE=1 across EGL_ANDROID_blob_cache,
        GL_NUM_PROGRAM_BINARY_FORMATS / GL_{ARB,OES}_get_program_binary, and
        vkGetPipelineCacheData in both RTLD_LOCAL and linked modes, plus inactive
        pass-through and Vulkan layer/ICD pass-through."""
        runner_dir = os.path.join(CONSOLE, "runner")
        test_src = os.path.join(runner_dir, "tests", "shim_shader_cache_test.c")
        with tempfile.TemporaryDirectory() as build:
            shim_so = os.path.join(build, "couchmix-shim.so")
            egl_so = os.path.join(build, "libegl-gl-stub.so")
            vk_so = os.path.join(build, "libvulkan.so.1")
            layer_so = os.path.join(build, "layer.so")
            local_bin = os.path.join(build, "shim_shader_cache_test")
            direct_bin = os.path.join(build, "shim_shader_cache_direct_test")
            cflags = ["-O2", "-g", "-Wall", "-Wextra", "-Wno-unused-parameter", "-fPIC"]
            c = subprocess.run(
                ["cc", *cflags, "-fvisibility=hidden", "-shared", "-o", shim_so,
                 os.path.join(runner_dir, "shim.c"), os.path.join(runner_dir, "shim_pulse.c"),
                 "-ldl", "-lpthread"],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(c.stderr, "", f"shim.c warnings:\n{c.stderr}")
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_EGL_GL", "-o", egl_so, test_src, "-ldl"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-soname,libvulkan.so.1", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_VK_LOADER", "-o", vk_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-shared", "-Wl,-Bsymbolic-functions",
                 "-DSHIM_SC_STUB_VK_LAYER", "-o", layer_so, test_src],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-o", local_bin, test_src, "-ldl"],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["cc", *cflags, "-DSHIM_SC_TEST_DIRECT", "-o", direct_bin, test_src,
                 f"-L{build}", "-l:libegl-gl-stub.so", "-l:libvulkan.so.1",
                 "-Wl,-rpath,$ORIGIN", "-ldl"],
                check=True, capture_output=True, text=True,
            )
            env = dict(os.environ, LD_PRELOAD=shim_so)
            for binary, mode in ((local_bin, "RTLD_LOCAL"), (direct_bin, "linked")):
                for state in ("active", "inactive"):
                    with self.subTest(mode=mode, state=state):
                        r = subprocess.run([binary, egl_so, vk_so, layer_so, state], env=env,
                                           capture_output=True, text=True, timeout=60)
                        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                        self.assertIn(f"shader cache shim test ({mode}, {state}): ok", r.stdout)


@unittest.skipUnless(os.environ.get("WAYLAND_DISPLAY") and os.environ.get("XDG_RUNTIME_DIR"),
                     "needs a compositor (the sim's labwc: . sim/start-labwc.sh)")
class SecurityContext(unittest.TestCase):
    def test_the_game_gets_no_privileged_protocols(self):
        """labwc keeps screen capture, a virtual keyboard and pointer, layer
        shell and the like from a client on a security context's socket."""
        from runner import wayland
        display = os.path.join(os.environ["XDG_RUNTIME_DIR"], os.environ["WAYLAND_DISPLAY"])
        m = manifest.Manifest(CART.copy())
        j = jail.Jail("/tmp", "/tmp", m, shim="/opt/shim.so")
        argv, _ = j.build()
        try:
            self.assertNotEqual(j.wayland_socket(), display)
            self.assertIn(f"--ro-bind {j.wayland_socket()} /run/user/{os.getuid()}/wayland-0", " ".join(argv))
            plain = wayland.globals_of(wayland._Conn(display))
            game = wayland.globals_of(wayland._Conn(j.wayland_socket()))
        finally:
            j.release()
        for privileged in ("zwlr_screencopy_manager_v1", "zwp_virtual_keyboard_manager_v1", "zwlr_layer_shell_v1",
                           "zwlr_virtual_pointer_manager_v1", "zwlr_foreign_toplevel_manager_v1",
                           "zwlr_output_manager_v1", "zwlr_data_control_manager_v1"):
            self.assertIn(privileged, plain)
            self.assertNotIn(privileged, game)
        for needed in ("wl_compositor", "xdg_wm_base", "wl_seat", "wl_output"):
            self.assertIn(needed, game)
        self.assertFalse(os.path.exists(j.wayland.path if j.wayland else "/nonexistent"))


def jail_works():
    if not shutil.which("bwrap") or jail.seccomp is None or not os.path.isfile(os.path.join(WALLS, "runtimes", "bin", "godot4-template")):
        return False
    r = subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(jail_works(), "needs bwrap, user namespaces, python3-seccomp and the walls cart "
                                   "(make -C console/runner walls), as in the sim image with --privileged")
class Walls(unittest.TestCase):
    def test_walls(self):
        save = tempfile.mkdtemp()
        hb_r, hb_w = os.pipe()
        env = dict(os.environ, COUCHMIX_HEARTBEAT_FD=str(hb_w), SDL_VIDEODRIVER="offscreen")
        env["COUCHMIX_RUNTIMES_DIR"] = os.path.join(WALLS, "runtimes")
        env.pop("WAYLAND_DISPLAY", None)
        r = subprocess.run([sys.executable, "-m", "runner.run", os.path.join(WALLS, "cart"), "--save-dir", save], cwd=CONSOLE, env=env,
                           pass_fds=(hb_w,), capture_output=True, text=True, timeout=60)
        os.close(hb_w)
        beats = os.read(hb_r, 1 << 16).decode().splitlines()
        os.close(hb_r)
        lines = [line.split(" ", 3) for line in r.stdout.splitlines() if line.startswith("walls: ")]
        opened = [" ".join(x[1:]) for x in lines if len(x) > 2 and x[2] == "OPEN" and x[1] != "input"]
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(opened, [], "walls that let it through")
        self.assertIn("walls: done", r.stdout)
        self.assertTrue(beats and beats[0].startswith("I 1 "), beats[:3])
        self.assertTrue(any(b.startswith("F ") for b in beats), beats[:3])
        shutil.rmtree(save)


if __name__ == "__main__":
    unittest.main()
