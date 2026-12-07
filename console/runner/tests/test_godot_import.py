import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import godot, jail


class GodotImport(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "game"
        self.cache = self.root.parent / "cache"
        self.save = self.root.parent / "save"
        self.save.mkdir()
        self.project = Path("nested/project.godot")
        self.asset = self.root / "nested/cover.png"
        self.asset.parent.mkdir(parents=True)
        self.asset.write_bytes(b"first")
        (self.root / self.project).touch()
        (self.root / ".itch.toml").write_text('[[actions]]\nname="play"\npath="nested/project.godot"\nargs=["--demo"]')
        self.calls = []

    def importer(self, upper, work):
        self.calls.append(upper)
        self.assertTrue(work.is_dir())
        (upper / self.project.parent / ".godot").mkdir(parents=True)

    def prepare(self, importer=None, version=b"4.4"):
        return godot.prepare(self.root, self.project, self.cache, version, importer or self.importer)

    def test_hash_tracks_bytes_version_and_cleanly_retires_previous_import(self):
        first = self.prepare()
        writable = self.cache / "runtime"
        writable.mkdir()
        (writable / "shader").write_bytes(b"compiled")
        self.assertEqual(self.prepare(), first)
        self.assertEqual(len(self.calls), 1)
        prev_time = self.asset.stat()
        self.asset.write_bytes(b"other")
        os.utime(self.asset, ns=(prev_time.st_atime_ns, prev_time.st_mtime_ns))
        second = self.prepare()
        self.assertNotEqual(first, second)
        self.assertEqual(set(self.cache.iterdir()), {second, writable})
        self.assertNotEqual(second, self.prepare(version=b"4.5"))
        self.assertEqual(len(self.calls), 3)
        self.assertFalse((self.asset.parent / ".godot").exists())
        self.assertEqual((writable / "shader").read_bytes(), b"compiled")

    def test_failed_and_interrupted_import_can_be_retried(self):
        previous = self.prepare()
        self.asset.write_bytes(b"updated")

        def fail(upper, work):
            self.importer(upper, work)
            raise RuntimeError("import failed")

        with self.assertRaisesRegex(RuntimeError, "import failed"):
            self.prepare(fail)
        self.assertEqual(list(self.cache.iterdir()), [previous])
        stale = self.cache / ".import-cancelled/work/work"
        stale.mkdir(parents=True)
        (stale / "partial").touch()
        stale.chmod(0)
        generation = self.prepare()
        self.assertEqual(list(self.cache.iterdir()), [generation])

    def test_sandbox_import_and_game_have_different_writable_mounts(self):
        upper, work = self.cache / "upper", self.cache / "work"
        cache = self.cache / "runtime"
        importing = jail.command(self.root, self.save, cache=cache, upper=upper, work=work, environ={})
        self.assertEqual(importing[importing.index("--overlay"):][:4], ["--overlay", str(upper), str(work), "/app"])
        self.assertNotIn(str(self.save), importing)
        self.assertNotIn(str(cache), importing)
        self.assertEqual(importing[importing.index("--")+1:],
                         [godot.GODOT, "--headless", "--path", "/app/nested", "--import"])
        running = jail.command(self.root, self.save, cache=cache, upper=upper, environ={})
        i = running.index("--overlay-src")
        self.assertEqual(running[i:i+6], ["--overlay-src", str(self.root), "--overlay-src", str(upper), "--ro-overlay", "/app"])
        self.assertEqual(running[running.index("--bind"):][:3], ["--bind", str(self.save), "/save"])
        self.assertEqual(running[running.index(str(cache))-1:][:3], ["--bind", str(cache), "/cache"])
        self.assertEqual(running[running.index("--")+1:], [godot.GODOT, "--path", "/app/nested", "--fullscreen",
                                                         "--log-file", "/cache/xdg/godot.log", "--demo"])
