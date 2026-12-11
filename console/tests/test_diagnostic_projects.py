"""Native diagnostic projects and the game's sandbox command line."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import jail, manifest  # noqa: E402


DIAGNOSTICS = Path(__file__).resolve().parents[1] / "carts"
GAMES = ("probe", "hello-gl", "hello-sdl3")


def man(**over):
    return manifest.Manifest({"exec": ["bin/game"], **over})


class DiagnosticProjects(unittest.TestCase):
    @unittest.skipUnless(shutil.which("make"), "needs make")
    def test_metadata_and_build_command(self):
        for name in GAMES:
            with self.subTest(project=name):
                project = DIAGNOSTICS / name
                games = manifest.games((project / "couchmix.json").read_bytes())
                self.assertEqual(list(games), [name])
                m = manifest.Manifest(games[name])
                self.assertEqual(m.program, "bin/game")
                self.assertTrue((project / "main.c").is_file())
                plan = subprocess.check_output(["make", "-nB", name], cwd=DIAGNOSTICS, text=True)
                self.assertIn(f"out/{name}/{m.program}", plan)
                self.assertIn(f"out/{name}/couchmix.json", plan)

    @unittest.skipUnless(shutil.which("make") and shutil.which("pkg-config") and
                         subprocess.run(["pkg-config", "--exists", "sdl2", "sdl3", "glesv2"]).returncode == 0,
                         "needs the sim's SDL2, SDL3 and GLES development packages")
    def test_build_and_open_each_folder(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["make", "-C", str(DIAGNOSTICS), "-j3", f"OUT={out}"], check=True)
            for name in GAMES:
                with self.subTest(project=name):
                    root = Path(out, name)
                    self.assertEqual((root / "couchmix.json").read_bytes(),
                                     (DIAGNOSTICS / name / "couchmix.json").read_bytes())
                    self.assertTrue(os.access(root / "bin/game", os.X_OK))
                    game = manifest.load_tree(root)
                    self.assertEqual((game.slug, game.program), (name, "bin/game"))


class Jail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.root)
        self.save = os.path.join(self.tmp.name, "save")
        os.makedirs(self.save)

    def jail(self, m, **kw):
        return jail.Jail(self.root, self.save, m, dri=[], shim="/opt/shim.so", environ={}, **kw)

    def test_the_command_runs_the_directory_game(self):
        j = self.jail(man(exec=["bin/game", "--level", "1"]))
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertIn(f"--ro-bind {self.root} /app", " ".join(a))
        self.assertIn("--unshare-net", a)

    def test_environment(self):
        env = self.jail(man(env={"GAME_DATA": "/app/assets"})).env()
        self.assertEqual(env["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(env["GAME_DATA"], "/app/assets")
        self.assertEqual(env["HOME"], "/save")
        self.assertNotIn("LD_PRELOAD", env)

    def test_build_passes_its_fds(self):
        j = self.jail(man())
        try:
            argv, fds = j.build()
        except RuntimeError:  # no seccomp in this interpreter
            self.skipTest("needs python3-seccomp")
        try:
            fd_options = {"--seccomp", "--file", "--info-fd", "--ro-bind-data", "--block-fd", "--sync-fd"}
            self.assertEqual(set(fds), {int(argv[i + 1]) for i, arg in enumerate(argv) if arg in fd_options})
            for fd in fds:
                os.fstat(fd)
        finally:
            j.release()


if __name__ == "__main__":
    unittest.main()
