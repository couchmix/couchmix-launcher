"""couchmix new: the starter game, as a developer meets it.

The kit's starter (kit/starter) is current: its prebuilt cart was built
from the sources its .build-stamp names, and passes the cart audit. A new
project plays with no compiler: its build says the cart is up to date and
check --static passes with nothing on PATH, and only an edit to src/ asks
for a way to build (a container engine here, faked). build.py --desktop
builds it for this computer with its compiler and SDL3 (faked) and plays
it, or says what it needs. new refuses a directory that isn't empty, and
works from the zipapp too, leaving out what --desktop built in the kit.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile

DEV = Path(__file__).resolve().parents[1]
TOOL = DEV / "couchmix-dev"
STARTER = DEV / "kit" / "starter"
sys.path[:0] = [str(DEV), str(DEV.parent / "console")]


def load_build(root):
    spec = importlib.util.spec_from_file_location("starter_build_" + str(abs(hash(str(root)))),
                                                  Path(root) / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Starter(unittest.TestCase):
    def test_the_prebuilt_cart_is_built_from_the_sources(self):
        # Change src/ or the flags, and dev/build-starter.py rebuilds the cart.
        stamp = (STARTER / ".build-stamp").read_text(encoding="ascii").strip()
        self.assertEqual(load_build(STARTER).fingerprint(), stamp,
                         "kit/starter changed: run dev/build-starter.py and commit the cart")

    def test_the_prebuilt_cart_passes_the_audit(self):
        from kit import audit
        report = audit.audit_tree(STARTER / "cart")
        self.assertEqual(report["program"], "bin/game")
        self.assertEqual(report["interp"], "/lib/ld-linux-aarch64.so.1")
        self.assertIn("libSDL3.so.0", report["needed"])
        self.assertLessEqual(set(report["needed"]), audit.RUNTIME_LIBS)
        manifest = json.loads((STARTER / "cart/manifest.json").read_text())
        self.assertEqual(manifest["exec"], ["bin/game"])
        self.assertEqual(manifest["id"], "local.my-game")

    def test_the_game_says_how_to_change_it(self):
        source = (STARTER / "src/main.c").read_text()
        self.assertIn('"Edit src/main.c and save"', source)
        self.assertIn("SDL_EVENT_GAMEPAD_ADDED", source)
        # A keyboard plays too: on a desktop, and on the TV.
        self.assertIn("SDL_EVENT_KEY_DOWN", source)
        for key in ("SPACE", "RETURN", "UP", "W", "A", "S", "D"):
            self.assertIn(f"SDL_SCANCODE_{key}", source)


class New(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bare = self.dir / "empty-path"
        self.bare.mkdir()
        # No compiler, container engine or pkg-config: only what the kit brings.
        self.env = {k: v for k, v in os.environ.items() if k not in ("CC", "PATH")}
        self.env["PATH"] = str(self.bare)
        self.env["XDG_CONFIG_HOME"] = str(self.dir / "config")

    def tool(self, *args, cwd=None, app=None):
        command = [sys.executable, "-I", str(app)] if app else [sys.executable, str(TOOL)]
        return subprocess.run([*command, *args], cwd=cwd or self.dir, env=self.env,
                              capture_output=True, text=True, timeout=120)

    def build(self, project):
        return subprocess.run([sys.executable, "build.py"], cwd=project, env=self.env,
                              capture_output=True, text=True, timeout=120)

    def test_a_new_game_plays_before_anything_is_installed(self):
        r = self.tool("new", "Space Game")
        self.assertEqual(r.returncode, 0, r.stderr)
        project = self.dir / "Space Game"
        self.assertIn("\nNext:\n", r.stdout)
        self.assertIn("  cd 'Space Game'\n" if os.name != "nt" else '  cd "Space Game"\n', r.stdout)
        self.assertTrue(r.stdout.rstrip().endswith("couchmix-dev dev"))
        self.assertIn("plays it on your TV", r.stdout)
        self.assertIn("python3 build.py --desktop", r.stdout)
        self.assertEqual(json.loads((project / "couchmix-dev.json").read_text()),
                         {"name": "Space-Game", "build": "python3 build.py", "cart": "cart",
                          "watch": ["src/**/*"]})
        made = json.loads((project / "cart/manifest.json").read_text())
        self.assertEqual((made["name"], made["id"]), ("Space Game", "local.space-game"))
        self.assertEqual(list(made)[:2], ["couchmix", "id"])
        self.assertIn("# Space Game\n", (project / "README.md").read_text())
        self.assertTrue((project / ".gitignore").is_file())
        self.assertFalse((project / "AGENTS.md").exists())
        self.assertEqual((project / "cart/bin/game").read_bytes(), (STARTER / "cart/bin/game").read_bytes())
        if os.name != "nt":
            self.assertTrue(os.stat(project / "cart/bin/game").st_mode & stat.S_IXUSR)

        r = self.build(project)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("up to date", r.stdout)
        r = self.tool("check", "--static", "--json", cwd=project)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout.strip().splitlines()[-1])["ok"])

        # An edit needs a way to build, and says what that could be.
        main = project / "src/main.c"
        main.write_text(main.read_text().replace("HELLO, COUCH!", "HELLO, SPACE!"))
        stamp = (project / ".build-stamp").read_text()
        r = self.build(project)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Docker or Podman", r.stderr)
        self.assertEqual((project / ".build-stamp").read_text(), stamp)
        self.assertTrue((project / "cart/bin/game").is_file())

    def test_line_endings_alone_need_no_build(self):
        self.assertEqual(self.tool("new", "game").returncode, 0)
        main = self.dir / "game/src/main.c"
        main.write_bytes(main.read_bytes().replace(b"\n", b"\r\n"))
        r = self.build(self.dir / "game")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("up to date", r.stdout)

    @unittest.skipIf(os.name == "nt", "a POSIX shell script stands in for the container engine")
    def test_an_edit_builds_in_a_container(self):
        self.assertEqual(self.tool("new", "game").returncode, 0)
        project = self.dir / "game"
        log = self.dir / "docker.log"
        # Podman is installed but not running (a Mac's machine not started);
        # Docker has the image, takes the sources as a tar on stdin, and
        # answers with a "program" on stdout.
        (self.bare / "podman").write_text("#!/bin/sh\nexit 125\n")
        (self.bare / "docker").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" >> {log}
            if [ "$1" = run ]; then cat > {self.dir}/sources.tar; printf '\\177ELFnew'; fi
            exit 0
            """))
        for name in ("podman", "docker"):
            (self.bare / name).chmod(0o755)
        main = project / "src/main.c"
        main.write_text(main.read_text() + "\n/* more */\n")
        env = dict(self.env, PATH=f"{self.bare}{os.pathsep}/bin{os.pathsep}/usr/bin")
        r = subprocess.run([sys.executable, "build.py", "--with", "container"], cwd=project, env=env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((project / "cart/bin/game").read_bytes(), b"\x7fELFnew")
        self.assertTrue(os.stat(project / "cart/bin/game").st_mode & stat.S_IXUSR)
        self.assertEqual((project / ".build-stamp").read_text().strip(), load_build(project).fingerprint())
        calls = log.read_text()
        self.assertTrue(calls.startswith("version\nimage inspect couchmix-sdl3-build:"), calls)
        self.assertIn("\nrun --rm -i couchmix-sdl3-build:", calls)
        self.assertIn("-Wl,-z,max-page-size=16384 -o /tmp/game src/main.c -lm\n", calls)
        import tarfile
        with tarfile.open(self.dir / "sources.tar") as sources:
            self.assertEqual(sources.getnames(), ["src/main.c"])
        r = subprocess.run([sys.executable, "build.py"], cwd=project, env=env, capture_output=True, text=True)
        self.assertIn("up to date", r.stdout)

    def test_the_desktop_build_says_what_it_needs(self):
        self.assertEqual(self.tool("new", "game").returncode, 0)
        project = self.dir / "game"
        cart = (project / "cart/bin/game").read_bytes()
        r = subprocess.run([sys.executable, "build.py", "--desktop"], cwd=project, env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1)
        self.assertIn("a C compiler", r.stderr)
        self.assertIn("SDL3", r.stderr)
        self.assertIn("brew install sdl3", r.stderr)
        self.assertEqual((project / "cart/bin/game").read_bytes(), cart)

    @unittest.skipIf(os.name == "nt", "POSIX shell scripts stand in for the compiler and pkg-config")
    def test_the_desktop_build_plays_on_this_computer(self):
        self.assertEqual(self.tool("new", "game").returncode, 0)
        project = self.dir / "game"
        cart = (project / "cart/bin/game").read_bytes()
        stamp = (project / ".build-stamp").read_text()
        log = self.dir / "cc.log"
        # The "compiler" writes a program that says it played; pkg-config
        # knows SDL3.
        (self.bare / "cc").write_text(textwrap.dedent(f"""\
            #!/bin/sh
            echo "$@" > {log}
            while [ "$1" != -o ]; do shift; done
            printf '#!/bin/sh\\necho played in "$PWD"\\nexit 3\\n' > "$2"
            chmod +x "$2"
            """))
        (self.bare / "pkg-config").write_text('#!/bin/sh\n[ "$3" = sdl3 ] && echo -I/sdl3 -lSDL3\n')
        for name in ("cc", "pkg-config"):
            (self.bare / name).chmod(0o755)
        main = project / "src/main.c"
        main.write_text(main.read_text() + "\n/* more */\n")
        env = dict(self.env, PATH=f"{self.bare}{os.pathsep}/bin{os.pathsep}/usr/bin")
        r = subprocess.run([sys.executable, "build.py", "--desktop"], cwd=project, env=env,
                           capture_output=True, text=True, timeout=60)
        # The game's own exit status, after it played from the project.
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn(f"played in {project}\n", r.stdout)
        args = log.read_text()
        self.assertIn("-o build/desktop/game src/main.c -I/sdl3 -lSDL3 -lm", args)
        self.assertNotIn("max-page-size", args)
        self.assertTrue((project / "build/desktop/game").is_file())
        # The cart is the console's, and stays as it was.
        self.assertEqual((project / "cart/bin/game").read_bytes(), cart)
        self.assertEqual((project / ".build-stamp").read_text(), stamp)
        self.assertIn("/build/", (project / ".gitignore").read_text().splitlines())

    def test_only_a_new_or_empty_directory(self):
        (self.dir / "taken").mkdir()
        (self.dir / "taken/notes.txt").write_text("mine")
        r = self.tool("new", "taken")
        self.assertEqual(r.returncode, 1)
        self.assertIn("isn't empty", r.stderr)
        self.assertEqual(os.listdir(self.dir / "taken"), ["notes.txt"])
        (self.dir / "file").write_text("")
        self.assertIn("isn't a directory", self.tool("new", "file").stderr)
        # The default name, and an empty directory made beforehand.
        self.assertEqual(self.tool("new").returncode, 0)
        self.assertTrue((self.dir / "my-game/couchmix-dev.json").is_file())
        (self.dir / "here").mkdir()
        r = self.tool("new", ".", "--agents", cwd=self.dir / "here")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("cd ", r.stdout)
        self.assertEqual(json.loads((self.dir / "here/couchmix-dev.json").read_text())["name"], "here")
        self.assertTrue((self.dir / "here/AGENTS.md").is_file())

    def test_the_id(self):
        from kit import new
        from runner import manifest
        for name, ident in (("my-game", "local.my-game"), ("Space Game", "local.space-game"),
                            ("Café_Racer 2", "local.cafe-racer-2"), ("--", "local.my-game")):
            with self.subTest(name=name):
                self.assertEqual(new.game_id(name), ident)
        self.assertTrue(manifest.valid_id(new.game_id("x" * 300)))
        r = self.tool("new", "game", "--id", "com.example.space")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads((self.dir / "game/cart/manifest.json").read_text())["id"], "com.example.space")
        r = self.tool("new", "other", "--id", "Space")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--id 'Space' isn't lowercase", r.stderr)
        self.assertFalse((self.dir / "other").exists())

    def test_from_the_zipapp(self):
        # What build.py --desktop leaves when the kit's own starter is
        # played: neither the zipapp nor a new game takes it.
        leftover = STARTER / "build"
        if not leftover.exists():
            (leftover / "desktop").mkdir(parents=True)
            self.addCleanup(shutil.rmtree, leftover, ignore_errors=True)
            (leftover / "desktop/game").write_text("a desktop build\n")
        app = self.dir / "couchmix.pyz"
        subprocess.run([sys.executable, str(DEV / "build-zipapp.py"), "-o", str(app)], check=True)
        with zipfile.ZipFile(app) as archive:
            self.assertIn("kit/starter/cart/bin/game", archive.namelist())
            self.assertFalse([n for n in archive.namelist() if n.startswith("kit/starter/") and "__pycache__" in n])
            self.assertFalse([n for n in archive.namelist() if n.startswith("kit/starter/build/")])
        r = self.tool("new", "checkout")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.dir / "checkout/build").exists())
        r = self.tool("new", "zipped", app=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.rstrip().endswith("couchmix dev"))
        self.assertEqual((self.dir / "zipped/cart/bin/game").read_bytes(),
                         (STARTER / "cart/bin/game").read_bytes())
        self.assertTrue((self.dir / "zipped/.gitignore").is_file())
        r = self.tool("check", "--static", "--json", cwd=self.dir / "zipped", app=app)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_completion_offers_directories(self):
        r = self.tool("completion", "bash")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("new:0) kind=dir", r.stdout)


if __name__ == "__main__":
    unittest.main()
