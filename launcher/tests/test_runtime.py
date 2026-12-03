"""Launcher runtime directory, default socket paths, and boot marker."""

import os
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from couchmix_launcher.console import Console, runtime_dir, write_boot_mark
from test_console import Sock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from couchmix_launcher import app
except ImportError:
    app = None


class RuntimeDirAndBootMarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rt-boot-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_runtime_dir_prefers_xdg_then_owned_run_user_then_private_fallback(self):
        xdg = os.path.join(self.tmp, "xdg")
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": xdg}, clear=False):
            self.assertEqual(runtime_dir(), xdg)

        uid = os.getuid()
        fake_run = os.path.join(self.tmp, f"run-user-{uid}")
        os.mkdir(fake_run, 0o700)
        orig_lstat = os.lstat

        def fake_lstat_owned(path):
            if path == f"/run/user/{uid}":
                return orig_lstat(fake_run)
            return orig_lstat(path)

        env_no_xdg = {k: v for k, v in os.environ.items() if k != "XDG_RUNTIME_DIR"}
        with mock.patch.dict(os.environ, env_no_xdg, clear=True), \
                mock.patch("couchmix_launcher.console.os.lstat", side_effect=fake_lstat_owned):
            self.assertEqual(runtime_dir(), f"/run/user/{uid}")

        # Missing /run/user/<uid> falls back to a 0o700 per-uid dir inside temp.
        def fake_lstat_missing(path):
            if path == f"/run/user/{uid}":
                raise FileNotFoundError(path)
            return orig_lstat(path)

        with mock.patch.dict(os.environ, env_no_xdg, clear=True), \
                mock.patch("couchmix_launcher.console.os.lstat", side_effect=fake_lstat_missing), \
                mock.patch("couchmix_launcher.console.tempfile.gettempdir", return_value=self.tmp):
            rt = runtime_dir()
            self.assertEqual(rt, os.path.join(self.tmp, f"couchmix-{uid}"))
            st = os.lstat(rt)
            self.assertEqual(st.st_mode & 0o777, 0o700)

    @unittest.skipIf(app is None, "needs PySide6")
    def test_the_sockets_and_boot_mark_default_to_the_runtime_dir(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": self.tmp}, clear=False):
            args = app.parse_args([])
        self.assertEqual(args.socket, os.path.join(self.tmp, "couchmix.sock"))
        self.assertEqual(args.system_socket, os.path.join(self.tmp, "couchmix-system.sock"))
        self.assertEqual(args.boot_mark, os.path.join(self.tmp, "couchmix-whos-playing"))

    def test_write_boot_mark_and_check_boot_refuse_symlinks_and_write_0600(self):
        mark = os.path.join(self.tmp, "boot-mark")
        write_boot_mark(mark, "p1\n")
        st = os.lstat(mark)
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(st.st_mode & 0o777, 0o600)
        with open(mark, encoding="utf-8") as f:
            self.assertEqual(f.read(), "p1\n")

        # Symlink target must never be overwritten or treated as a valid boot mark.
        victim = os.path.join(self.tmp, "victim.txt")
        with open(victim, "w", encoding="utf-8") as f:
            f.write("keep-me")
        sym = os.path.join(self.tmp, "sym-mark")
        os.symlink(victim, sym)
        with self.assertRaises(OSError):
            write_boot_mark(sym, "clobbered\n")
        with open(victim, encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep-me")

        # Console.check_boot logs boot_mark_error and does NOT suppress Who's playing on a symlink.
        sup, inp, bt = Sock(), Sock(), Sock()
        logged = []
        c = Console(sup, inp, bt, lambda k, **kw: logged.append((k, kw)), lambda _s, _fn: None, boot_path=sym)
        c.on_sup_up()
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "profiles", "ok": True, "active": "p1",
                  "profiles": [{"id": "p1", "name": "One", "avatar": 0},
                               {"id": "p2", "name": "Two", "avatar": 1}]})
        self.assertEqual(c.screen, "whos")
        self.assertTrue(any(k == "boot_mark_error" for k, _ in logged))


if __name__ == "__main__":
    unittest.main()
