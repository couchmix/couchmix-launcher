"""Exercise the generated Python starter's compile and link decisions offline."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


BUILD = Path(__file__).resolve().parents[1] / "templates/sdl3/build.py"

# Produce Clang-style NMake dependencies. The trace distinguishes compilation
# from linking, including when a deliberately deleted header breaks a build.
DRIVER = r'''
import os
from pathlib import Path
import sys
import time

args = sys.argv[1:]
output = Path(args[args.index("-o") + 1])
if "-c" in args:
    source = Path(args[args.index("-c") + 1])
    if os.environ.get("TEST_PARALLEL_COMPILE"):
        # Split both streams mid-line and force the two compilers to overlap.
        print("compile ", end="", flush=True)
        print("warning from ", end="", file=sys.stderr, flush=True)
        Path(source.name + ".started").touch()
        other = "other.cpp" if source.name == "main.c" else "main.c"
        deadline = time.monotonic() + 10
        while not Path(other + ".started").exists():
            if time.monotonic() >= deadline:
                raise SystemExit("other compiler did not start")
            time.sleep(0.01)
        print(source.name, flush=True)
        print(source.name, file=sys.stderr, flush=True)
    else:
        print("compile " + source.name, flush=True)
    names = [source]
    if source.name == "main.c":
        names.extend([source.parent / "outer.h", source.parent / "inner opts.h"])
    output.write_bytes(b"".join(p.read_bytes() for p in names))
    deps = Path(args[args.index("-MF") + 1])
    paths = [str(source), *(str(p.relative_to(Path.cwd())) for p in names[1:])]
    tokens = ['"' + p + '"' if " " in p else p for p in paths]
    deps.write_text("_: " + " \\\n  ".join(tokens), encoding="utf-8")
else:
    print("link", flush=True)
    output.write_bytes(b"".join(Path(p).read_bytes() for p in args if p.endswith(".o")))
'''


class Starter(unittest.TestCase):
    def test_incremental_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "player's game #1"
            src = root / "src"
            src.mkdir(parents=True)
            driver = root / "driver.py"
            driver.write_text(DRIVER, encoding="utf-8")
            shutil.copyfile(BUILD, root / "build.py")
            (root / "manifest.json").write_text("{}")
            (root / "cover.png").write_bytes(b"cover")
            for name in ("main.c", "other.cpp", "outer.h", "inner opts.h"):
                (src / name).write_text(name)
            command = [sys.executable, str(driver)]
            env = dict(os.environ, COUCHMIX_CC_ARGV=json.dumps(command), COUCHMIX_CXX_ARGV=json.dumps(command),
                       COUCHMIX_LDFLAGS_ARGV="[]")

            def build(*expected, ok=True):
                result = subprocess.run([sys.executable, root / "build.py"], env=env, cwd=root,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, ok, result.stderr)
                if env.get("TEST_PARALLEL_COMPILE"):
                    self.assertCountEqual(result.stderr.splitlines(), ["warning from main.c", "warning from other.cpp"])
                actual = result.stdout.splitlines()
                if "link" in expected:
                    self.assertEqual(actual[-1:], ["link"])
                self.assertCountEqual(actual, expected)

            if (os.cpu_count() or 1) > 1:
                env["TEST_PARALLEL_COMPILE"] = "1"
            build("compile main.c", "compile other.cpp", "link")
            env.pop("TEST_PARALLEL_COMPILE", None)
            game = root / "build/cart/bin/game"
            self.assertEqual(game.read_bytes(), b"main.couter.hinner opts.hother.cpp")
            initial = game.stat().st_mtime_ns
            build()
            (root / "manifest.json").write_text('{"release": 2}')
            build()
            self.assertEqual(game.stat().st_mtime_ns, initial)
            self.assertEqual((root / "build/cart/manifest.json").read_text(), '{"release": 2}')

            # Editors commonly replace headers atomically.
            incoming = src / "new.h"
            incoming.write_text("edited")
            incoming.replace(src / "inner opts.h")
            build("compile main.c", "link")
            self.assertIn(b"edited", game.read_bytes())
            env["COUCHMIX_CXX_ARGV"] = json.dumps(command + ["-DCHANGED"])
            build("compile other.cpp", "link")
            env["COUCHMIX_LDFLAGS_ARGV"] = json.dumps(["-lm"])
            build("link")
            (src / "other.cpp").unlink()
            build("link")
            old = game.read_bytes()
            (src / "inner opts.h").unlink()
            build("compile main.c", ok=False)
            self.assertEqual(game.read_bytes(), old)
            (src / "inner opts.h").write_text("restored")
            build("compile main.c", "link")
            self.assertIn(b"restored", game.read_bytes())

            # The scaffold watches all of src/. Two translation units can
            # have the same basename and must keep separate dependency state.
            for name in ("assets/ui/helpers.cpp", "player/helpers.cpp", "physics/step.c"):
                unit = src / name
                unit.parent.mkdir(parents=True)
                unit.write_text(name)
            build("compile step.c", "compile helpers.cpp", "compile helpers.cpp", "link")
            build()
            self.assertIn(b"assets/ui/helpers.cpp", game.read_bytes())
            self.assertIn(b"player/helpers.cpp", game.read_bytes())
            (src / "player/helpers.cpp").write_text("edited nested C++")
            build("compile helpers.cpp", "link")
            (src / "physics/step.c").unlink()
            build("link")
            self.assertIn(b"edited nested C++", game.read_bytes())
            self.assertNotIn(b"physics/step.c", game.read_bytes())

    def test_compile_failure_stops_scheduling_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src"
            src.mkdir()
            for name in ("a.c", "b.c", "c.cpp"):
                (src / name).touch()
            shutil.copyfile(BUILD, root / "build.py")
            driver = root / "fail.py"
            driver.write_text("from pathlib import Path\nimport sys\n"
                              "name = Path(sys.argv[sys.argv.index('-c') + 1]).name\n"
                              "print(name, flush=True)\nsys.exit('failed ' + name)\n")
            command = json.dumps([sys.executable, str(driver)])
            env = dict(os.environ, COUCHMIX_CC_ARGV=command, COUCHMIX_CXX_ARGV=command)
            launch = "import os, runpy; os.cpu_count = lambda: 1; runpy.run_path('build.py')"
            result = subprocess.run([sys.executable, "-c", launch], cwd=root, env=env,
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout.splitlines(), ["a.c"])
            self.assertIn("failed a.c", result.stderr)
            self.assertFalse((root / "build/cart/bin/game").exists())
