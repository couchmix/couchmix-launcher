import asyncio
import fcntl
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, call, patch
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import steam
from library.store import Store
from supervisor.couchmix_supervisor import INPUT_COMMANDS, Supervisor, arg_parser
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

    def test_quick_menu_migration_preserves_internet_and_scopes_preferences(self):
        gid = "builtin:hello"
        self.store.set_internet(gid, False)
        with self.store.db:
            self.store.db.execute("ALTER TABLE game_settings DROP COLUMN fps_limit")
            self.store.db.execute("DROP TABLE controller_remaps")
            self.store.db.execute("PRAGMA user_version=2")
        store = Store(self.store.root, self.builtins)
        self.addCleanup(store.db.close)
        self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(store.fps_limit(gid), 0)
        store.set_fps_limit(gid, 40)
        self.assertFalse(store.internet(gid))
        store.set_internet(gid, True)
        self.assertEqual(store.fps_limit(gid), 40)
        first = store.active
        second = store.profile_command("add_profile", {"name": "Second"}, False)["id"]
        store.profile_command("set_profile", {"id": second}, False)
        remap = {"swap_face_ab": True, "buttons": {"lb": "x", "rb": "x"}}
        store.set_controller_remap(gid, remap)
        store.profile_command("set_profile", {"id": first}, False)
        self.assertEqual(store.controller_remap(gid), {})
        store.profile_command("delete_profile", {"id": second}, False)
        self.assertEqual(store.db.execute("SELECT count(*) FROM controller_remaps").fetchone()[0], 0)
        for invalid in (None, {"unknown": True}, {"invert_ly": 1}, {"buttons": {"guide": "a"}},
                        {"buttons": {"a": "guide"}}, {"buttons": []}, {"buttons": {"a": ["b"]}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                store.set_controller_remap(gid, invalid)
        for game in ("dev:removed", "steam:42"):
            store.set_controller_remap(game, remap)
            store.set_fps_limit(game, 30)
        store.reconcile()
        self.assertEqual((store.fps_limit("dev:removed"), store.controller_remap("dev:removed")), (0, {}))
        self.assertEqual((store.fps_limit("steam:42"), store.controller_remap("steam:42")), (30, remap))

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
        _, records, _, _ = steam.Scanner().snapshot(sr, inputs, covers)
        self.assertEqual(set(records), {"steam:400", "steam:222"})
        self.assertEqual(records["steam:222"].state, "queued")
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

    def test_login_requires_one_selected_account_with_reusable_login(self):
        login = self.root / "config/loginusers.vdf"
        login.parent.mkdir()
        for rows, expected in (
            ('"1" {"AllowAutoLogin" "1" "Timestamp" "99"}', None),
            ('"1" {"MostRecent" "1" "AllowAutoLogin" "0"}', None),
            ('"1" {"AutoLogin" "0"} "2" {"AutoLogin" "1"}', "2"),
            ('"1" {"MostRecent" "1" "AutoLogin" "0"} "2" {"AutoLogin" "1"}', "2"),
            ('"1" {"MostRecent" "0" "AutoLogin" "1"}', None),
            ('"1" {"MostRecent" "1"} "2" {"MostRecent" "1"}', None),
        ):
            with self.subTest(rows=rows):
                login.write_text('"users" {' + rows + '}')
                account = steam.account(self.root, strict=True)
                self.assertEqual(account["steamid64"] if account["signed_in"] else None, expected)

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

    async def test_quick_menu_local_freezes_once_and_applies_last_limit_after_thaw(self):
        s = self.sup
        s.game = "dev:test"
        session = s.session = Session(Mock(pid=12, returncode=None), None, self.root / "local.log",
                                      self.root / "local.stats", "gamescope", False, "tag",
                                      nested=True, fps_limit_supported=True)
        s.store.set_fps_limit(s.game, 60)
        s.broadcast = Mock()
        freeze = self.enterContext(patch("runner.runtime.freeze", new_callable=AsyncMock))
        audio = self.enterContext(patch("runner.runtime.audio", new_callable=AsyncMock))
        limit = self.enterContext(patch("runner.runtime.set_fps_limit", new=AsyncMock(return_value=True)))
        calls = Mock()
        calls.attach_mock(freeze, "freeze")
        calls.attach_mock(limit, "limit")
        self.assertIn("quick_menu", INPUT_COMMANDS)
        self.assertNotIn("set_controller_remap", INPUT_COMMANDS)
        await s.running()
        limit.assert_awaited_once_with(session, 60)
        await s.command("quick_menu", {})
        self.assertEqual((s.state, s.status()["quick_menu"]), ("paused", True))
        audio.assert_awaited_with(session, True, None)
        for value in (45, 30):
            self.assertTrue((await s.command("set_fps_limit", {"game": s.game, "fps_limit": value}))["applied_on_resume"])
        self.assertEqual(limit.await_count, 1)
        await s.command("home", {})
        self.assertEqual((s.state, s.status()["quick_menu"]), ("paused", False))
        s.broadcast.assert_called_with("state", **s.status())
        await s.command("quick_menu", {})
        freeze.assert_awaited_once_with(session, True)
        remap = {"buttons": {"a": "b"}}
        await s.command("set_controller_remap", {"game": s.game, "remap": remap})
        self.assertEqual(s.status()["controller_remap"], remap)
        with self.assertRaisesRegex(ValueError, "active"):
            await s.command("set_controller_remap", {"game": "dev:old", "remap": {}})
        await s.command("pad_lost", {"slot": 1, "why": "removed"})
        s.broadcast.assert_called_with("pad_lost", key=None, slot=1, why="removed")
        self.assertFalse(s.quick_menu)
        await s.command("quick_menu", {})
        await s.command("resume", {})
        self.assertEqual(calls.mock_calls[-2:], [call.freeze(session, False), call.limit(session, 30)])
        self.assertEqual((s.state, s.quick_menu, session.pending_fps_limit), ("running", False, None))
        audio.assert_awaited_with(session, False, None)
        await s.command("quick_menu", {})
        await s.finish("exited")
        self.assertEqual((s.state, s.quick_menu, s.status()["controller_remap"]), ("idle", False, {}))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await s.command("quick_menu", {})

    async def test_frame_limit_failure_after_thaw_does_not_strand_a_running_game(self):
        s = self.sup
        s.game, s.state, s.quick_menu = "dev:test", "paused", True
        s.session = Session(Mock(pid=12, returncode=None), None, self.root / "local.log",
                            self.root / "local.stats", "gamescope", False, "tag",
                            nested=True, fps_limit_supported=True, pending_fps_limit=40)
        s.broadcast = Mock()
        with patch("runner.runtime.freeze", new_callable=AsyncMock), patch("runner.runtime.audio", new_callable=AsyncMock), \
                patch("runner.runtime.set_fps_limit", new=AsyncMock(return_value=False)):
            await s.command("resume", {})
        self.assertEqual((s.state, s.quick_menu, s.status()["fps_limit_supported"]), ("running", False, False))
        s.broadcast.assert_any_call("rejected", game=s.game, reason="fps_limit_unavailable",
                                    detail="The game frame rate limiter is unavailable.")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await s.command("set_fps_limit", {"fps_limit": 40})

    async def test_immediate_limit_failure_keeps_saved_value_and_only_replies(self):
        s = self.sup
        s.game, s.state = "steam:71", "paused"
        s.session = Session(Mock(pid=12, returncode=None), None, self.root / "steam.log",
                            self.root / "steam.stats", "gamescope", True, "tag",
                            nested=True, fps_limit_supported=True, capped=True)
        s.store.set_fps_limit(s.game, 60)
        s.broadcast = Mock()
        with patch("runner.runtime.set_fps_limit", new=AsyncMock(return_value=False)) as limit:
            with self.assertRaises(ValueError):
                await s.command("set_fps_limit", {"fps_limit": True})
            limit.assert_not_awaited()
            reply = await s.command("set_fps_limit", {"fps_limit": 30})
            limit.assert_awaited_once_with(s.session, 30)
        self.assertEqual((reply["ok"], reply["reason"]), (False, "fps_limit_unavailable"))
        self.assertEqual((s.status()["fps_limit"], s.store.fps_limit(s.game)), (60, 60))
        self.assertFalse(s.status()["fps_limit_supported"])
        s.broadcast.assert_called_once_with("state", **s.status())

    async def test_scope_cpu_uses_consecutive_running_samples(self):
        s = self.sup
        s.game, s.state = "dev:test", "running"
        s.session = Session(Mock(pid=12, returncode=None), None, self.root / "local.log",
                            self.root / "local.stats", "gamescope", False, "tag")
        with patch("runner.diagnostics.stats", side_effect=[
                {"cpu_usec": 1000}, {"cpu_usec": 251000}, {"cpu_usec": 300000}]), \
                patch("time.monotonic", return_value=100.0) as clock:
            self.assertIsNone((await s.command("stats", {}))["cpu_percent"])
            clock.return_value = 100.5
            self.assertEqual((await s.command("stats", {}))["cpu_percent"], 50)
            s.transition("paused")
            s.transition("running")
            self.assertIsNone((await s.command("stats", {}))["cpu_percent"])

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
                          'printf map > "$COUCHMIX_DATA_DIR/map"\n'
                          'exec sleep 60\n')
        binary.chmod(0o755)
        with patch.dict(os.environ, {"COUCHMIX_NO_GAMESCOPE": "1"}):
            await s.command("dev_register", {"slug": "test", "title": "Test", "pinned": True})
            await s.command("set_internet", {"id": "dev:test", "enabled": False})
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
                self.assertEqual((s.store.data_dir("dev:test") / "map").read_text(), "map")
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
            consent = Path(tmp) / "consent"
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
            with patch("urllib.request.urlopen") as fetch:
                with self.assertRaisesRegex(ValueError, "consent"):
                    steam_client.bootstrap(root, installer, consent=consent)
                fetch.assert_not_called()
                self.assertFalse(root.exists())
            consent.touch()
            with patch("urllib.request.urlopen", return_value=io.BytesIO(archive.getvalue())):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    steam_client.bootstrap(root, installer, consent=consent)
                self.assertFalse((root / "steam.sh").exists())
            digest = hashlib.sha256(archive.getvalue()).hexdigest()
            installer.write_text(f'version="1.0"\nsha256="{digest}"\n')
            with patch("urllib.request.urlopen", return_value=io.BytesIO(archive.getvalue())) as fetch:
                steam_client.bootstrap(root, installer, consent=consent)
                steam_client.bootstrap(root, installer, consent=consent)
                fetch.assert_called_once()
            self.assertTrue(os.access(root / "steam.sh", os.X_OK))
