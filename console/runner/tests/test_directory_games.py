import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import diagnostics, jail, manifest, runtime


class DirectoryGames(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "root"
        self.root.mkdir()
        self.save = Path(tmp.name) / "save"
        self.save.mkdir()

    def action(self, path):
        (self.root / ".itch.toml").write_text(f'[[actions]]\nname="play"\npath="{path}"\n')

    def test_paths_platform_and_args(self):
        (self.root / "src").mkdir()
        (self.root / "src/main.lua").touch()
        (self.root / ".itch.toml").write_text("""
            [[prereqs]]
            name = "vcredist"
            [[actions]]
            name = "play"
            path = "windows.exe"
            platform = "windows"
            [[actions]]
            name = "editor"
            path = "editor"
            [[actions]]
            name = "play"
            path = "src/main.lua"
            sandbox = true
            scope = "profile:me"
            args = ["a b", "-x"]
        """)
        target = manifest.resolve(self.root)
        self.assertEqual((target.kind, target.args), ("love", ("a b", "-x")))
        argv = jail.command(self.root, self.save, environ={})
        self.assertEqual(argv[-4:], ["love", "/app/src", "a b", "-x"])
        for group in (["--dev", "/dev"], ["--dev-bind-try", "/dev/couchmix-pads", "/dev/input"],
                      ["--tmpfs", "/home"], ["--ro-bind", str(self.root), "/app"],
                      ["--setenv", "SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "0"],
                      ["--setenv", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1"]):
            self.assertTrue(any(argv[i:i+len(group)] == group for i in range(len(argv))))
        self.assertNotIn(str(Path.home()), argv)
        self.assertNotIn("/dev/hidraw0", argv)

    def test_invalid_paths_and_missing_linux_action(self):
        (self.root / "outside").symlink_to(self.save)
        for path in ("https://example.org", "../file", "/bin/true", "outside/x"):
            self.action(path)
            with self.subTest(path=path), self.assertRaises(ValueError):
                manifest.resolve(self.root)
        (self.root / ".itch.toml").write_text('[[actions]]\nname="play"\nplatform="osx"\npath="game.app"')
        (self.root / "main.lua").touch()
        with self.assertRaisesRegex(ValueError, "No Linux"):
            manifest.resolve(self.root)

    def test_detection_dispatch_and_windows_refusal(self):
        for path, kind in (("project.godot", "godot"), ("level.pck", "godot"), ("main.lua", "love"),
                           ("puzzle.love", "love"), ("index.html", "web")):
            with self.subTest(path=path):
                (self.root / path).touch()
                self.assertEqual(manifest.resolve(self.root).kind, kind)
                self.assertIn("--", jail.command(self.root, self.save, environ={}))
                (self.root / path).unlink()
        (self.root / "game.exe").touch()
        with self.assertRaisesRegex(ValueError, "Steam"):
            manifest.resolve(self.root)
        self.action("game.exe")
        with self.assertRaisesRegex(ValueError, "Steam"):
            manifest.resolve(self.root)

    def test_real_bwrap_game(self):
        if not shutil.which("bwrap") or subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--",
                "/bin/true"], capture_output=True).returncode:
            self.skipTest("Bubblewrap namespaces unavailable.")
        program = self.root / "game"
        program.write_text("#!/bin/sh\nset -e\ntest ! -e /dev/uinput\ntest ! -e /run/user/game/bus\n"
                           "test ! -e /home/private\ntest -z \"$(ls -A /home)\"\n"
                           "test ! -e /etc/shadow\ntest ! -w /app/game\n"
                           "echo persisted > \"$HOME/score\"\n")
        program.chmod(0o755)
        result = subprocess.run(jail.command(self.root, self.save, environ={}), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.save / "score").read_text(), "persisted\n")

    def test_native_detection_with_libraries_and_fat_mode_bits(self):
        bindir = self.root / "bin"
        bindir.mkdir()
        elf = Path(shutil.which("true")).read_bytes()
        shared = bytearray(elf)
        shared[16:18] = (3).to_bytes(2, "little" if elf[5] == 1 else "big")
        shared[24:32] = bytes(8)  # ET_DYN without an entry point
        for path, data in ((self.root / "UnityPlayer.so", elf), (bindir / "libSDL2.so.0", elf),
                           (bindir / "plugin", shared), (self.root / "cover.png", b"\x89PNG"),
                           (self.root / "README.txt", b"play the game"), (bindir / "truncated", b"\x7fELF")):
            path.write_bytes(data)
            path.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "No launch target"):
            manifest.resolve(self.root)
        game = bindir / "game.x86_64"
        game.write_bytes(elf)
        game.chmod(0o644)
        self.assertEqual(manifest.resolve(self.root).path, game)
        script = self.root / "play"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "Multiple Linux executable"):
            manifest.resolve(self.root)
        game.unlink()
        self.assertEqual(manifest.resolve(self.root).path, script)
        self.action("play")
        script.write_text("printf ready")
        script.chmod(0o755)
        self.assertEqual(manifest.resolve(self.root).kind, "native")

    def test_exported_godot_pair_and_standard_itch_extension(self):
        pack = self.root / "Couch Game.pck"
        pack.touch()
        self.assertEqual(manifest.resolve(self.root).kind, "godot")
        binary = self.root / "Couch Game.x86_64"
        binary.write_bytes(Path(shutil.which("true")).read_bytes())
        (self.root / "uninstall.sh").write_text("#!/bin/sh\n")
        self.assertEqual(manifest.resolve(self.root), manifest.LaunchTarget(binary, "native"))
        (self.root / ".itch.toml").write_text('[[actions]]\nname="play"\npath="Couch Game.x86_64{{EXT}}"\nargs=["{{EXT}}"]')
        self.assertEqual(manifest.resolve(self.root), manifest.LaunchTarget(binary, "native", ("{{EXT}}",)))
        self.action("Couch Game.pck")
        self.assertEqual(manifest.resolve(self.root).kind, "godot")


    def test_read_only_script_and_elf_run_at_their_original_paths(self):
        import importlib.util

        if (not shutil.which("bwrap") or not importlib.util.find_spec("seccomp")
                or subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "--", "/bin/true"],
                                  capture_output=True).returncode):
            self.skipTest("Requires the installed Bubblewrap runtime.")
        bindir = self.root / "bin"
        bindir.mkdir()
        (bindir / "message").write_text("sibling resource\n")
        program = bindir / "play"
        (self.root / ".itch.toml").write_text('[[actions]]\nname="play"\npath="bin/play"\nargs=["ready"]\n')
        for data, expected in (
                (b'#!/bin/sh\nset -eu\ntest ! -w "$0"\ncat "$(dirname "$0")/message"\n', "sibling resource"),
                (Path(shutil.which("echo")).read_bytes(), "ready")):
            with self.subTest(expected=expected):
                program.write_bytes(data)
                program.chmod(0o644)
                env = dict(os.environ, XDG_RUNTIME_DIR=str(self.save), WAYLAND_DISPLAY="", DISPLAY="")
                result = subprocess.run([sys.executable, runtime.__file__, self.root, self.save, "bwrap"],
                                        capture_output=True, text=True, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)
                self.assertEqual(program.stat().st_mode & 0o777, 0o644)

    def test_scope_and_frame_stats(self):
        options = runtime.scope_command(runtime.LOCAL_UNIT, ["love", "/app"])
        self.assertIn("TasksMax=4096", options)
        self.assertIn("TasksMax=infinity", runtime.scope_command(runtime.STEAM_UNIT, ["steam"]))
        stats = self.save / "stats"
        self.assertEqual(diagnostics.frame_stats(stats), (None, None))
        stats.write_text("fps=20\nfocus=steam\nfps=50.00\n")
        self.assertEqual(diagnostics.frame_stats(stats), (50, 20))
        os.utime(stats, (0, 0))
        self.assertEqual(diagnostics.frame_stats(stats), (None, None))


class WindowSelectors(unittest.IsolatedAsyncioTestCase):
    async def test_fps_limit_only_targets_the_nested_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "game.log"
            session = runtime.Session(None, None, log, log.with_suffix(".stats"), "gamescope", False, "tag", nested=True)
            with patch("runner.runtime.tool", new=AsyncMock(return_value=(0, ""))) as tool:
                self.assertFalse(await runtime.set_fps_limit(session, 30))
                log.with_suffix(".display").write_text(":23 gamescope-2\n")
                self.assertTrue(await runtime.set_fps_limit(session, 30))
                tool.assert_awaited_once_with(["xprop", "-display", ":23", "-root", "-format", "GAMESCOPE_FPS_LIMIT",
                                               "32c", "-set", "GAMESCOPE_FPS_LIMIT", "30"], timeout=1)
                session.nested = False
                self.assertFalse(await runtime.set_fps_limit(session, 30))

    async def test_persistent_stats_stream_keeps_only_latest_fps_and_closes_fifo(self):
        with tempfile.TemporaryDirectory() as tmp:
            fifo, stats = Path(tmp) / "pipe", Path(tmp) / "stats"
            os.mkfifo(fifo)
            exit_event = asyncio.Event()
            proc = Mock(wait=exit_event.wait)
            loop = asyncio.get_running_loop()
            add_reader = self.enterContext(patch.object(loop, "add_reader", wraps=loop.add_reader))
            task = asyncio.create_task(diagnostics.capture_steam_stats(proc, fifo, stats))
            try:
                await asyncio.sleep(0)
                drain = add_reader.call_args.args[1]
                drain()  # Spurious readiness on an empty non-blocking FIFO
                self.assertFalse(stats.exists())
                with fifo.open("wb", buffering=0) as stream:
                    stream.write(b"fps=20.0\nfocus=steam\nfps=50.0\n")
                    drain()
                    with stats.open("rb") as previous:
                        stream.write(b"fps=60\n")
                        with patch.object(Path, "replace", side_effect=OSError("disk full")), self.assertLogs(level="WARNING"):
                            drain()
                        self.assertEqual(stats.read_bytes(), b"fps=50.0\n")
                        stream.write(b"fps=55\n")
                        async with asyncio.timeout(2):
                            while stats.read_bytes() != b"fps=55\n":
                                await asyncio.sleep(.01)
                        self.assertEqual(previous.read(), b"fps=50.0\n")
            finally:
                exit_event.set()
                await task
            self.assertFalse(fifo.exists())

    async def test_missing_stats_fifo_does_not_fail_the_game_task(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertLogs(level="WARNING"):
            await diagnostics.capture_steam_stats(Mock(), Path(tmp) / "missing", Path(tmp) / "stats")

    async def test_steam_readiness_checks_the_focused_inner_xwindow_class(self):
        from unittest.mock import AsyncMock, call, patch
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "steam.log"
            log.with_suffix(".display").write_text(":17 gamescope-2\n")
            session = runtime.Session(None, None, log, Path(), "gamescope", True, "tag", nested=True)
            focus = (0, "GAMESCOPE_FOCUSED_WINDOW = 892\nGAMESCOPE_FOCUSED_APP_GFX = 769\n")
            with patch("runner.runtime.tool", new_callable=AsyncMock) as tool:
                tool.side_effect = [focus, (0, 'WM_CLASS:  not found.'), focus, (0, 'WM_CLASS = "steam", "Steam"'),
                                    focus, (0, 'WM_CLASS = "steamwebhelper", "steam"'), (0, "")]
                self.assertFalse(await runtime.mapped(session, client_ui=True))
                self.assertFalse(await runtime.mapped(session, client_ui=True))
                self.assertTrue(await runtime.mapped(session, client_ui=True))
                self.assertEqual(tool.await_args_list[1],
                                 call(["xprop", "-display", ":17", "-id", "0x37c", "-notype", "WM_CLASS"], timeout=1))

    async def test_nested_readiness_requires_a_committed_inner_window_on_the_right_display(self):
        from unittest.mock import AsyncMock, patch
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "game.log"
            session = runtime.Session(None, None, log, Path(), "gamescope", True, "tag", nested=True)
            with patch("runner.runtime.tool", new_callable=AsyncMock) as tool:
                self.assertFalse(await runtime.mapped(session))
                log.with_suffix(".display").write_text(":17 gamescope-2\n")
                tool.return_value = (0, "GAMESCOPE_FOCUSED_WINDOW = \n")
                self.assertFalse(await runtime.mapped(session))
                self.assertIn(":17", tool.await_args.args[0])
                tool.return_value = (0, "GAMESCOPE_FOCUSED_WINDOW = 892\nGAMESCOPE_FOCUSED_APP_GFX = 769\n")
                self.assertFalse(await runtime.mapped(session, "123"))
                self.assertTrue(await runtime.mapped(session))
                tool.return_value = (0, "GAMESCOPE_FOCUSED_WINDOW = 0x25\nGAMESCOPE_FOCUSED_APP_GFX = 123\n")
                self.assertTrue(await runtime.mapped(session, "123"))

    async def test_bootstrap_window_can_be_replaced_by_the_big_picture_window(self):
        from unittest.mock import AsyncMock, patch
        session = runtime.Session(None, None, Path(), Path(), "steam", True, "tag",
                                  frozenset({"couchmix-launcher"}))
        with patch("runner.runtime.tool", new_callable=AsyncMock) as tool:
            updater = (0, ": Steam\ncouchmix-launcher: Couchmix Launcher")
            tool.side_effect = [updater, updater, (0, ""),
                                (0, "steamwebhelper: Steam Big Picture Mode\ncouchmix-launcher: Couchmix Launcher"), (0, "")]
            self.assertFalse(await runtime.mapped(session, client_ui=True))
            self.assertTrue(await runtime.mapped(session))
            self.assertEqual(session.window, "title:Steam")
            self.assertTrue(await runtime.mapped(session, client_ui=True))
            self.assertEqual(session.window, "steamwebhelper")
            self.assertEqual(tool.await_args_list[2].args[0][-1], "title:Steam")
            self.assertEqual(tool.await_args_list[4].args[0][-1], "app_id:steamwebhelper")
