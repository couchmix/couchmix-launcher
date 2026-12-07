import asyncio
import fcntl
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import steam
from library.store import Store
from supervisor.couchmix_supervisor import Supervisor, arg_parser
from runner.runtime import Session


class Library(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.builtins = self.root / "builtins"
        (self.builtins / "hello").mkdir(parents=True)
        self.store = Store(self.root / "data", self.builtins)
        self.addCleanup(self.store.db.close)

    def test_source_separation_profiles_history_and_removal(self):
        (self.store.dev / "hello").mkdir()
        gid = self.store.register("hello", "Developer Hello", True)
        self.assertEqual({r["source"] for r in self.store.games()}, {"builtin", "dev"})
        self.assertNotEqual(self.store.save_dir(gid), self.store.save_dir("builtin:hello"))
        save = self.store.save_dir(gid)
        save.mkdir(parents=True)
        (save / "score").write_text("1")
        cache = self.store.cache_dir(gid)
        cache.mkdir(parents=True)
        (cache / "texture").write_bytes(b"imported")
        self.assertEqual(self.store.storage()["caches_bytes"], 8)
        self.store.played(gid, 5.5, started=True)
        self.assertEqual(self.store.games()[0]["id"], gid)
        self.assertEqual(self.store.games()[0]["playtime_s"], 5.5)
        pid = self.store.profile_command("add_profile", {"name": "Sam"}, False)["id"]
        self.assertFalse(self.store.profile_command("set_profile", {"id": pid}, True)["ok"])
        self.store.profile_command("set_profile", {"id": pid}, False)
        self.assertFalse(self.store.save_dir(gid).exists())
        self.assertFalse(self.store.cache_dir(gid).exists())
        self.assertTrue(all(not row["play_count"] for row in self.store.games()))
        self.assertGreaterEqual(self.store.storage()["saves_bytes"], 1)
        with (self.store.locks / "hello.lock").open("w") as fp:
            fcntl.flock(fp, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "deployment"):
                self.store.remove(gid)
        self.store.remove(gid)
        self.assertTrue((save / "score").is_file())
        self.assertFalse(cache.exists())
        self.assertFalse((self.store.dev / "hello").exists())
        reopened = Store(self.store.root, self.builtins)
        self.addCleanup(reopened.db.close)
        self.assertEqual(reopened.active, pid)
        self.assertEqual([r["id"] for r in reopened.games()], ["builtin:hello"])

    def test_existing_xdg_cache_is_moved_once_and_real_saves_survive(self):
        gid = "builtin:hello"
        save = self.store.save_dir(gid)
        (save / "cache").mkdir(parents=True)
        (save / "cache/shaders").write_bytes(b"compiled")
        self.store.db.execute("PRAGMA user_version=0")
        reopened = Store(self.store.root, self.builtins)
        self.addCleanup(reopened.db.close)
        self.assertEqual((reopened.cache_dir(gid) / "runtime/xdg/shaders").read_bytes(), b"compiled")
        self.assertFalse(reopened.summary(reopened.game(gid), detail=True)["has_save"])
        self.assertEqual((reopened.storage()["saves_bytes"], reopened.storage()["caches_bytes"]), (0, 8))
        (save / "cache").mkdir()
        (save / "cache/score").write_text("42")
        again = Store(self.store.root, self.builtins)
        self.addCleanup(again.db.close)
        self.assertTrue(again.summary(again.game(gid))["has_save"])
        self.assertEqual((save / "cache/score").read_text(), "42")

    def test_multiple_steam_libraries_state_and_login(self):
        sr, other, covers = self.root / "Steam", self.root / "Volume 2", self.root / "covers"
        for library in (sr, other):
            (library / "steamapps/common/Portal").mkdir(parents=True)
        (sr / "steamapps/libraryfolders.vdf").write_text(f'"LibraryFolders" {{ "1" {{ "path" "{other}" }} }}')
        (sr / "config").mkdir()
        (sr / "config/loginusers.vdf").write_text('"users" { "123" { "AccountName" "x" "PersonaName" "Y" "MostRecent" "1" } }')
        acf = '"AppState" {{ "appid" "{id}" "name" "{name}" "StateFlags" "{flags}" "SizeOnDisk" "250" "installdir" "Portal" }}'
        for game, name, flags in (("400", "Portal", 4), ("111", "Proton Experimental", 4), ("222", "Down", 2)):
            (other / f"steamapps/appmanifest_{game}.acf").write_text(acf.format(id=game, name=name, flags=flags))
        inputs = steam.scan_inputs(sr)
        records = steam.installed(inputs, covers)
        self.assertEqual(list(records), ["steam:400"])
        self.assertEqual(records["steam:400"].size, 250)
        self.assertEqual(steam.account(sr)["persona_name"], "Y")
        (other / "steamapps/appmanifest_400.acf").unlink()
        self.assertNotEqual(inputs, steam.scan_inputs(sr))

    def test_godot_log_and_empty_user_directory_do_not_count_as_saved_progress(self):
        from runner.saves import SaveWatch
        gid = "builtin:hello"
        save = self.store.save_dir(gid)
        user = save / "data/godot/app_userdata/Hello"
        logs = user / "logs"
        logs.mkdir(parents=True)
        watch = SaveWatch(str(save), 1024)
        (logs / "godot.log").write_text("booted\n" * 20)
        (logs / "godot2026-12-06T18.44.22.log").touch()
        for path in (user / "shader_cache/CanvasShader/a/b.cache", save / "config/pulse/cookie",
                     save / "data/Custom Project/vulkan/pipelines.forward_plus.radv.cache"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"runtime")
        self.assertEqual(watch.poll(), (False, None))
        self.assertEqual(watch.poll(), (False, None))
        self.assertIsNotNone(SaveWatch(str(save), 64).poll()[1])
        self.assertFalse(self.store.games()[0]["has_save"])
        self.assertFalse(self.store.clear_save(gid)["had_save"])
        storage = self.store.storage()
        self.assertEqual((storage["saves_bytes"], storage["caches_bytes"]), (0, 140 + 3 * 7))
        (user / "checkpoint").touch()
        self.assertTrue(self.store.games()[0]["has_save"])
        self.assertTrue(self.store.clear_save(gid)["had_save"])

    def test_login_uses_most_recent_flag_then_numeric_timestamp(self):
        login = self.root / "config/loginusers.vdf"
        login.parent.mkdir()
        rows = '"1" {"Timestamp" "99"} "2" {"Timestamp" "100"} "3" {"Timestamp" "bad"}'
        login.write_text('"users" {' + rows + '}')
        self.assertEqual(steam.account(self.root)["steamid64"], "2")
        login.write_text('"users" {' + rows + ' "4" {"MostRecent" "1"} }')
        self.assertEqual(steam.account(self.root)["steamid64"], "4")

    def test_steam_processes_match_complete_environment_entry(self):
        for name, value in (("1", b"xSteamAppId=12"), ("2", b"PATH=/usr/bin\0SteamAppId=12\0X=3"),
                            ("3", b"SteamAppId=123")):
            (self.root / name).mkdir()
            (self.root / name / "environ").write_bytes(value)
        self.assertEqual(steam.game_processes("12", self.root), {2: "12"})
        self.assertEqual(steam.game_processes(proc=self.root, pids=[2, 9]), {2: "12"})


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sup = Supervisor(arg_parser().parse_args(["--data", str(self.root / "data"),
            "--builtins", str(self.root / "builtins"), "--steam-root", str(self.root / "Steam"),
            "--focus", "none", "--no-scope"]))
        self.addCleanup(self.sup.store.db.close)

    async def test_steam_direct_tile_reuses_session_and_home_does_not_freeze(self):
        from library.registry import Record
        s = self.sup
        s.store.sync_steam({"steam:123": Record("steam:123", "steam", "A", "", None, True, 0)})
        (s.args.steam_root / "ubuntu12_32").mkdir(parents=True)
        (s.args.steam_root / "ubuntu12_32/steam").touch()
        session = Session(AsyncMock(pid=1, returncode=None), None, self.root / "steam.log",
                          self.root / "steam.stats", "gamescope", True, "tag", nested=True)
        session.log_path.touch()
        with patch("runner.runtime.start", new=AsyncMock(return_value=session)) as start, \
             patch("runner.runtime.audio", new=AsyncMock()) as audio, \
             patch("runner.runtime.freeze", new=AsyncMock()) as freeze, \
             patch("runner.runtime.tool", new=AsyncMock(return_value=(0, ""))) as tool, \
             patch("runner.runtime.close_app", new=AsyncMock()) as close_app, \
             patch("library.steam.game_processes", return_value={12: "123"}):
            await s.command("launch", {"game": "steam:123"})
            await s.tick()
            await s.sample()
            self.assertEqual(s.state, "running")
            await s.home()
            self.assertEqual(s.state, "paused")
            freeze.assert_not_called()
            audio.assert_awaited_with(session, True, "123")
            await s.resume()
            await s.quit()
            self.assertIs(s.steam_session, session)
            close_app.assert_awaited_with("123")
            await s.command("launch", {"game": "steam:123"})
            await s.tick()
            tool.assert_awaited_with(["/usr/games/steam", "steam://rungameid/123"], timeout=8)
            start.assert_awaited_once()

    async def test_paused_big_picture_accepts_a_tile_and_survives_a_rejected_uri(self):
        from library.registry import Record
        s = self.sup
        s.store.sync_steam({"steam:123": Record("steam:123", "steam", "Portal", "", None, True, 0)})
        session = Session(AsyncMock(pid=1, returncode=None), None, self.root / "steam.log",
                          self.root / "steam.stats", "steamwebhelper", True, "tag")
        session.log_path.touch()
        s.game, s.session, s.steam_session = "steam:client", session, session
        s.state = "paused"
        with patch("runner.runtime.start", new_callable=AsyncMock) as start, \
             patch("runner.runtime.audio", new_callable=AsyncMock), \
             patch("runner.runtime.close", new_callable=AsyncMock) as close, \
             patch("runner.runtime.toplevels", new=AsyncMock(return_value={"steamwebhelper"})), \
             patch("runner.runtime.tool", new_callable=AsyncMock) as tool, \
             patch("library.steam.game_processes", return_value={12: "123"}):
            with self.assertRaisesRegex(ValueError, "no longer installed"):
                await s.command("launch", {"game": "steam:987"})
            tool.assert_not_awaited()
            tool.return_value = (1, "")
            with self.assertRaisesRegex(ValueError, "did not accept"):
                await s.command("launch", {"game": "steam:123"})
            self.assertEqual((s.game, s.state, s.session), ("steam:client", "paused", session))
            tool.reset_mock()
            tool.return_value = (0, "")
            await s.command("launch", {"game": "steam:123"})
            await s.tick()
            self.assertEqual((s.game, s.state, s.steam_session), ("steam:123", "running", session))
            tool.assert_awaited_once_with(["/usr/games/steam", "steam://rungameid/123"], timeout=8)
            start.assert_not_awaited()
            close.assert_not_awaited()
            await s.command("close_steam", {})
            close.assert_awaited_once_with(session, was_frozen=False)

    async def test_direct_steam_tile_tracks_the_window_after_the_game_process_starts(self):
        from library.registry import Record
        s = self.sup
        s.args.focus = "wlrctl"
        s.store.sync_steam({"steam:123": Record("steam:123", "steam", "Portal", "", None, True, 0)})
        (s.args.steam_root / "ubuntu12_32").mkdir(parents=True)
        (s.args.steam_root / "ubuntu12_32/steam").touch()
        session = Session(AsyncMock(pid=1, returncode=None), None, self.root / "steam.log",
                          self.root / "steam.stats", "steam", True, "tag", frozenset({"terminal"}))
        session.log_path.touch()
        windows = {"couchmix-launcher", "terminal"}
        with patch("runner.runtime.start", new=AsyncMock(return_value=session)), \
             patch("runner.runtime.audio", new_callable=AsyncMock), \
             patch("runner.runtime.toplevels", new=AsyncMock(return_value=windows)), \
             patch("runner.runtime.window", new=AsyncMock(return_value=True)) as window, \
             patch("library.steam.game_processes", return_value={}) as processes:
            await s.command("launch", {"game": "steam:123"})
            await s.tick()
            await s.sample()
            self.assertEqual(s.state, "launching")
            windows.add("steamwebhelper")
            await s.sample()
            self.assertEqual(s.state, "launching")
            s.started -= 4
            await s.sample()
            self.assertEqual((s.state, s.game, session.window), ("running", "steam:client", "steamwebhelper"))
            self.assertEqual(s.store.games()[0]["play_count"], 0)
            s.started -= 240
            await s.sample()
            self.assertEqual(s.game, "steam:client")
            await s.tick()
            window.assert_awaited_with("focus", "steamwebhelper")
            processes.return_value = {12: "123"}
            await s.sample()
            self.assertEqual(s.game, "steam:client")
            windows.add("portal2_linux")
            await s.sample()
            await s.tick()
            self.assertEqual(s.game, "steam:123")
            self.assertFalse(s.from_big_picture)
            self.assertEqual(session.window, "portal2_linux")
            window.assert_awaited_with("focus", "portal2_linux")
            await s.home()
            windows.add("Steam_App_123")
            await s.resume()
            window.assert_awaited_with("focus", "Steam_App_123")

    async def test_game_opened_inside_big_picture_returns_to_its_client(self):
        from library.registry import Record
        s = self.sup
        s.store.sync_steam({"steam:123": Record("steam:123", "steam", "Portal", "", None, True, 0)})
        session = Session(AsyncMock(pid=1, returncode=None), None, self.root / "steam.log",
                          self.root / "steam.stats", "gamescope", True, "tag")
        session.log_path.touch()
        s.session = s.steam_session = session
        s.game, s.state = "steam:client", "running"
        s.args.focus = "wlrctl"
        with patch("library.steam.game_processes", return_value={12: "123"}) as processes, \
             patch("runner.runtime.audio", new_callable=AsyncMock), patch.object(s, "focus", new_callable=AsyncMock) as focus, \
             patch("runner.runtime.mapped", new=AsyncMock(return_value=True)), \
             patch("runner.runtime.tool", new=AsyncMock(return_value=(0, ""))) as tool:
            for paused in (False, True):
                processes.return_value = {12: "123"}
                await s.sample()
                self.assertEqual(s.game, "steam:123")
                if paused:
                    await s.home()
                processes.return_value = {}
                s.app_seen -= 3
                focus.reset_mock()
                tool.reset_mock()
                await s.sample()
                self.assertEqual((s.game, s.state), ("steam:client", "paused" if paused else "running"))
                self.assertIs(s.session, session)
                if paused:
                    focus.assert_not_awaited()
                    tool.assert_not_awaited()
                else:
                    focus.assert_awaited_once_with("gamescope")
                    tool.assert_awaited_once_with(["/usr/games/steam", "steam://open/bigpicture"], timeout=8)
            self.assertEqual(s.store.games()[0]["play_count"], 2)

    async def test_local_game_leaves_steam_running_and_close_steam_only_stops_steam(self):
        s = self.sup
        client = Session(AsyncMock(pid=1, returncode=None), None, self.root / "steam.log",
                         self.root / "steam.stats", "gamescope", True, "steam")
        s.game, s.state = "steam:client", "paused"
        s.session = s.steam_session = client
        root = s.store.dev / "local"
        root.mkdir()
        (root / "main.lua").touch()
        s.store.register("local", "Local", True)
        s.store.save_dir("dev:local").mkdir(parents=True)
        local = Session(AsyncMock(pid=2, returncode=None), None, self.root / "local.log",
                        self.root / "local.stats", "gamescope-local", False, "local")
        local.log_path.touch()
        with patch("runner.runtime.start", new=AsyncMock(return_value=local)) as start, \
             patch("runner.runtime.close", new_callable=AsyncMock) as close, \
             patch("runner.runtime.audio", new_callable=AsyncMock) as audio:
            await s.launch("dev:local")
            await s.tick()
            self.assertTrue(start.await_args.kwargs["alongside_steam"])
            self.assertIs(s.steam_session, client)
            audio.assert_awaited_with(client, True)
            close.assert_not_awaited()
            await s.command("close_steam", {})
            close.assert_awaited_once_with(client, close_window=False)
            self.assertIsNone(s.steam_session)
            self.assertIs(s.session, local)
            await s.quit()

    async def test_real_native_game_lifecycle(self):
        import shutil
        import subprocess
        if not shutil.which("bwrap") or subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/",
                "--", "/bin/true"], capture_output=True).returncode:
            self.skipTest("Bubblewrap namespaces unavailable.")
        s = self.sup
        root = s.store.dev / "test"
        root.mkdir()
        binary = root / "play"
        binary.write_text('#!/bin/sh\nset -eu\necho hello\nmkdir -p "$XDG_CACHE_HOME" "$MESA_SHADER_CACHE_DIR"\n'
                          'printf font > "$XDG_CACHE_HOME/font"\nprintf gpu > "$MESA_SHADER_CACHE_DIR/shader"\n'
                          'exec sleep 60\n')
        binary.chmod(0o755)
        with patch.dict(os.environ, {"COUCHMIX_NO_GAMESCOPE": "1"}):
            await s.command("dev_register", {"slug": "test", "title": "Test", "pinned": True})
            await s.command("launch", {"id": "dev:test"})
            await s.tick()
            try:
                await asyncio.sleep(.5)
                await s.tick()
                self.assertEqual(s.state, "running", Path(s.last_log).read_text())
                game = (await s.command("game", {"id": "dev:test"}))["game"]
                self.assertFalse(game["has_save"])
                self.assertEqual(game["save"]["bytes"], 0)
                storage = await s.command("storage", {})
                self.assertEqual((storage["caches_bytes"], storage["saves_bytes"]), (7, 0))
                self.assertEqual((s.store.cache_dir("dev:test") / "runtime/mesa/shader").read_text(), "gpu")
                for _ in range(2):
                    self.assertEqual(s.save_watch.poll(), (False, None))
                await s.command("home", {})
                self.assertEqual(s.state, "paused")
                await s.command("resume", {})
                self.assertEqual(s.state, "running")
                self.assertIsNone((await s.command("stats", {}))["fps"])
            finally:
                await s.quit()
            self.assertEqual(s.state, "idle")
            self.assertIn("hello", Path(s.last_log).read_text())


class SteamBootstrap(unittest.TestCase):
    def test_accepts_existing_valve_or_debian_installation(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            default = home / ".steam/debian-installation"
            self.assertEqual(steam.install_root(home), default)
            valve = home / ".local/share/Steam"
            valve.mkdir(parents=True)
            self.assertEqual(steam.install_root(home), valve)
            default.mkdir(parents=True)
            (home / ".steam/root").symlink_to(valve)
            self.assertEqual(steam.install_root(home), valve)

    def test_verified_archive_only_and_repeated_start(self):
        import hashlib
        import io
        import tarfile
        from runner import steam_client
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Steam"
            bootstrap = io.BytesIO()
            with tarfile.open(mode="w:xz", fileobj=bootstrap) as inner:
                for name in steam_client.REQUIRED:
                    item = tarfile.TarInfo(name)
                    item.mode = 0o755
                    inner.addfile(item)
            archive = io.BytesIO()
            with tarfile.open(mode="w:gz", fileobj=archive) as outer:
                item = tarfile.TarInfo("steam-launcher/bootstraplinux_ubuntu12_32.tar.xz")
                item.size = len(bootstrap.getvalue())
                bootstrap.seek(0)
                outer.addfile(item, bootstrap)
            installer = Path(tmp) / "steam"
            installer.write_text('version="1.0"\nsha256="' + '0' * 64 + '"\n')
            with patch("urllib.request.urlopen", return_value=io.BytesIO(archive.getvalue())):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    steam_client.bootstrap(root, installer)
                self.assertFalse((root / "steam.sh").exists())
            digest = hashlib.sha256(archive.getvalue()).hexdigest()
            installer.write_text(f'version="1.0"\nsha256="{digest}"\n')
            with patch("urllib.request.urlopen", return_value=io.BytesIO(archive.getvalue())) as fetch:
                steam_client.bootstrap(root, installer)
                steam_client.bootstrap(root, installer)
                fetch.assert_called_once()
            self.assertTrue(os.access(root / "steam.sh", os.X_OK))
