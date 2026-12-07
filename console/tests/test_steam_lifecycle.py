"""Read-only Valve handoffs, exercised against synthetic account and manifest data."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library.registry import Record
from runner import runtime
from runner.steam_client import listening
from supervisor.couchmix_supervisor import Supervisor, arg_parser
from supervisor.steam_lifecycle import IDLE_SECONDS, SIGN_OUT_SETTLE_SECONDS
from runner.runtime import mapped, shutdown_steam


class SteamLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.s = Supervisor(arg_parser().parse_args(["--data", str(self.root / "couchmix"),
                              "--steam-root", str(self.root / "Steam"), "--builtins", str(self.root / "games"),
                              "--no-scope", "--focus", "wlrctl"]))
        self.addCleanup(self.s.store.db.close)
        self.s.focus = AsyncMock(return_value=True)
        self.s.broadcast = Mock()
        self.session = runtime.Session(Mock(pid=13, returncode=None), None, self.root / "steam.log",
                                       self.root / "steam.stats", "gamescope", True, "tag")
        self.session.log_path.touch()
        self.start = self.enterContext(patch("runner.runtime.start", new=AsyncMock(return_value=self.session)))
        self.audio = self.enterContext(patch("runner.runtime.audio", new_callable=AsyncMock))
        self.active = self.enterContext(patch("runner.runtime.steam_focused", new=AsyncMock(return_value=False)))
        self.mapped = self.enterContext(patch("runner.runtime.mapped", new=AsyncMock(return_value=True)))
        self.uri = self.enterContext(patch("runner.runtime.steam_uri", new_callable=AsyncMock))
        self.shutdown = self.enterContext(patch("runner.runtime.shutdown_steam", new_callable=AsyncMock))
        self.close_app = self.enterContext(patch("runner.runtime.close_app", new_callable=AsyncMock))
        self.processes = self.enterContext(patch("library.steam.game_processes", return_value={}))
        self.listening = self.enterContext(patch("runner.steam_client.listening", return_value=True))
        self.account_path = self.s.args.steam_root / "config/loginusers.vdf"

    def login(self, recent=1, steamid="76561197960265741"):
        self.account_path.parent.mkdir(parents=True, exist_ok=True)
        self.account_path.write_text(f'"users" {{"{steamid}" {{"PersonaName" "Test Player" '
                                     f'"MostRecent" "{recent}"' + '}}')

    def games(self, states, history=None):
        self.s.refresh_account()
        self.s.store.sync_steam({f"steam:{app}": Record(f"steam:{app}", "steam", f"Test {app}", "",
                                 None, True, 0, state=state) for app, state in states.items()}, history,
                               account=self.s.account_id())

    def manifest(self, app, flags):
        folder = self.s.args.steam_root / "steamapps"
        folder.mkdir(exist_ok=True, parents=True)
        path = folder / f"appmanifest_{app}.acf"
        path.write_text(f'"AppState" {{"appid" "{app}" "StateFlags" "{flags}" '
                        '"BytesDownloaded" "2" "BytesToDownload" "4"}')
        return path

    async def poll(self, ahead=0):
        self.s.steam.next_poll = 0
        await self.s.steam.poll(time.monotonic() + ahead)

    async def warm(self):
        await self.s.command("steam_bootstrap", {"consent": True})
        await self.poll()
        self.assertEqual(self.s.status()["steam_bootstrap"], "ready")
        self.s.focus.reset_mock()

    async def test_consent_required_for_every_cold_path_and_stored_across_restarts(self):
        self.login()
        self.games({71: "installed", 72: "not_installed"})
        for cmd, msg in (("steam_bootstrap", {}), ("steam_bootstrap", {"consent": 1}),
                         ("steam_link", {}), ("launch", {"id": "steam:71"}),
                         ("install", {"id": "steam:72"}), ("remove", {"id": "steam:71"})):
            with self.subTest(cmd=cmd):
                self.assertEqual((await self.s.command(cmd, msg))["reason"], "steam_consent_required")
        self.start.assert_not_awaited()
        self.listening.return_value = False
        r = await self.s.command("steam_bootstrap", {"consent": True})
        self.assertEqual(r["steam_bootstrap"], "downloading")
        self.start.assert_awaited_once()
        self.assertTrue(self.start.await_args.kwargs["steam_consent"].is_file())
        self.session.log_path.with_suffix(".bootstrap").write_text("42")
        await self.poll()
        self.assertEqual(self.s.status()["steam_download_progress"], .42)
        self.listening.return_value = True
        await self.poll()
        self.assertEqual(self.s.status()["steam_bootstrap"], "ready")
        self.s.focus.assert_not_awaited()
        other = Supervisor(self.s.args)
        self.addCleanup(other.store.db.close)
        self.assertTrue(other.status()["steam_consent"])
        self.assertIsNone(other.steam.session)

    async def test_explicit_library_refresh_wakes_only_a_linked_consented_idle_console(self):
        self.login()
        await self.s.command("steam_refresh", {})
        self.start.assert_not_awaited()
        self.s.steam.marker.touch()
        self.login(recent=0)
        await self.s.command("steam_refresh", {})
        self.start.assert_not_awaited()
        self.login()
        await self.s.command("sync", {})
        self.s.game = "dev:playing"
        await self.s.command("steam_refresh", {})
        self.start.assert_not_awaited()
        self.s.game = None
        self.s.rescan.clear()
        await self.s.command("steam_refresh", {})
        self.assertTrue(self.s.rescan.is_set())
        self.s.steam.idle_since = 0
        await self.s.command("steam_refresh", {})
        self.start.assert_awaited_once()
        self.assertGreater(self.s.steam.idle_since, 0)
        self.assertIsNone(self.s.steam.visible)
        self.s.focus.assert_not_awaited()

    async def test_link_and_sign_out_wait_for_valve_and_leave_account_files_untouched(self):
        await self.warm()
        self.games({71: "installed", 72: "not_installed"})
        await self.s.command("steam_link", {})
        await self.poll()
        self.assertEqual(self.s.status()["steam_handoff"], "link")
        self.s.focus.assert_awaited_with("gamescope")
        await self.s.home()
        self.assertIsNone(self.s.status()["steam_handoff"])
        await self.s.command("steam_link", {})
        self.login()
        await self.poll()
        self.assertTrue(self.s.rescan.is_set())
        self.s.broadcast.assert_any_call("steam_linked", steam_account=self.s.steam_account)
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.games({71: "installed", 72: "not_installed"})
        await self.s.command("steam_sign_out", {})
        await self.poll()
        self.uri.assert_awaited_once_with("steam://settings/account")
        self.assertEqual(self.s.status()["steam_handoff"], "sign_out")
        self.account_path.write_text('"users" {')
        await self.poll()
        self.assertEqual(self.s.status()["steam_handoff"], "sign_out")
        self.login(recent=0)
        before = self.account_path.read_bytes()
        await self.poll()
        self.assertIsNone(self.s.account_id())
        await self.poll(ahead=SIGN_OUT_SETTLE_SECONDS)
        self.assertEqual(self.account_path.read_bytes(), before)
        self.assertIsNone(self.s.status()["steam_handoff"])
        self.assertEqual([row["id"] for row in self.s.store.games()], ["steam:71"])
        self.shutdown.assert_not_awaited()
        await self.poll(ahead=IDLE_SECONDS + 1)
        self.shutdown.assert_awaited_once_with(self.session, True)

    async def test_signout_with_stale_most_recent_and_auto_login_disabled(self):
        self.login()
        await self.warm()
        self.games({71: "installed", 72: "not_installed"})
        await self.s.command("steam_sign_out", {})
        await self.poll()
        self.account_path.write_text('"users" {"76561197960265741" {"MostRecent" "1" "AllowAutoLogin" "0"}}')
        before = self.account_path.read_bytes()
        self.session.process.returncode = 0
        await self.poll()
        self.assertIsNone(self.s.account_id())
        self.assertIsNone(self.s.steam.operation)
        self.assertIsNone(self.s.steam.session)
        self.assertEqual([r["id"] for r in self.s.store.games()], ["steam:71"])
        self.assertEqual(self.account_path.read_bytes(), before)

    async def test_signout_switch_reclaims_focus_and_keeps_the_new_client(self):
        self.login()
        await self.warm()
        self.games({71: "installed", 72: "not_installed"})
        await self.s.command("steam_sign_out", {})
        await self.poll()
        self.login(recent=0)
        await self.poll()
        self.assertEqual(self.s.steam.visible, "sign_out")
        self.login(steamid="76561197960265742")
        await self.poll()
        self.assertEqual(self.s.account_id(), "76561197960265742")
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.s.broadcast.assert_any_call("steam_linked", steam_account=self.s.steam_account)
        self.assertIsNone(self.s.steam.operation)
        self.shutdown.assert_not_awaited()
        self.assertEqual([r["id"] for r in self.s.store.games()], ["steam:71"])

    async def test_switch_without_a_signed_out_interval_completes_the_handoff(self):
        self.login()
        await self.warm()
        await self.s.command("steam_sign_out", {})
        await self.poll()
        self.login(steamid="76561197960265742")
        await self.poll()
        self.assertIsNone(self.s.status()["steam_handoff"])
        self.s.broadcast.assert_any_call("steam_linked", steam_account=self.s.steam_account)
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.shutdown.assert_not_awaited()

    async def test_live_updater_with_ipc_does_not_start_the_sign_in_handoff(self):
        await self.s.command("steam_bootstrap", {"consent": True})
        self.session.log_path.with_suffix(".bootstrap").write_text("starting")
        await self.s.command("steam_link", {})
        self.mapped.side_effect = lambda session, *, client_ui=False: not client_ui
        for focus in ("wlrctl", "none"):
            with self.subTest(focus=focus):
                self.s.args.focus = focus
                await self.poll()
                self.assertEqual(self.s.status()["steam_bootstrap"], "starting")
                self.assertIsNone(self.s.status()["steam_handoff"])
                self.assertEqual(self.s.steam.deadline, 0)
                self.s.focus.assert_not_awaited()
        self.mapped.side_effect = None
        await self.poll()
        self.assertEqual(self.s.status()["steam_bootstrap"], "ready")
        self.assertEqual(self.s.status()["steam_handoff"], "link")
        self.assertGreater(self.s.steam.deadline, 0)
        self.mapped.assert_awaited_with(self.session, client_ui=True)
        await self.s.steam.shutdown()
        self.assertEqual(self.s.status()["steam_bootstrap"], "idle")

    async def test_batch_dispatch_and_uninstall_follow_real_manifest_transitions(self):
        await self.warm()
        self.games({71: "not_installed", 72: "not_installed"})
        self.assertEqual((await self.s.command("install", {"id": "steam:71"}))["reason"], "steam_auth_required")
        self.login()
        self.games({71: "not_installed", 72: "not_installed"})
        await self.s.command("install", {"ids": ["steam:71", "steam:72", "steam:71"]})
        await self.poll()
        self.uri.assert_awaited_once_with("steam://install/71")
        self.assertEqual(self.s.status()["steam_handoff"], "install")
        self.manifest(71, 2)
        await self.poll()
        await self.poll()
        self.uri.assert_awaited_with("steam://install/72")
        path = self.manifest(72, 1024)
        await self.poll()
        self.assertIsNone(self.s.status()["steam_handoff"])
        self.audio.assert_awaited_with(self.session, True)
        self.games({71: "not_installed", 72: "installed"})
        await self.s.command("remove", {"id": "steam:72"})
        await self.poll()
        self.uri.assert_awaited_with("steam://uninstall/72")
        path.unlink()
        await self.poll()
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.assertIsNone(self.s.steam.operation)

    async def test_cancel_stops_install_batch_and_space_is_checked_before_dispatch(self):
        await self.warm()
        self.login()
        self.games({71: "not_installed", 72: "not_installed"})
        with patch("shutil.disk_usage", return_value=Mock(free=0)):
            with self.assertRaisesRegex(ValueError, "free space"):
                await self.s.command("install", {"id": "steam:71"})
        self.uri.assert_not_awaited()
        await self.s.command("install", {"ids": ["steam:71", "steam:72"]})
        await self.poll()
        await self.s.command("home", {})
        self.manifest(71, 1024)
        await self.poll()
        self.uri.assert_awaited_once_with("steam://install/71")

    async def test_resume_paused_update_then_uninstall_without_removing_manifest_file(self):
        await self.warm()
        self.login()
        self.games({71: "paused"})
        self.manifest(71, 4 | 512)
        with patch("shutil.disk_usage", return_value=Mock(free=0)):
            await self.s.command("install", {"id": "steam:71"})
        await self.poll()
        self.uri.assert_awaited_once_with("steam://install/71")
        self.assertEqual(self.s.steam.visible, "install")
        await self.poll()
        self.uri.assert_awaited_once()
        self.manifest(71, 4 | 1024)
        await self.poll()
        self.assertIsNone(self.s.steam.operation)
        self.games({71: "updating"})
        await self.s.command("remove", {"id": "steam:71"})
        await self.poll()
        self.uri.assert_awaited_with("steam://uninstall/71")
        self.manifest(71, 1)  # Steam left the app's now-uninstalled manifest on disk.
        await self.poll()
        self.assertIsNone(self.s.steam.operation)
        self.s.focus.assert_awaited_with("couchmix-launcher")

    async def test_launch_tracks_process_and_frame_with_prompt_only_outside_updates(self):
        await self.warm()
        self.games({71: "installed", 72: "not_installed"})
        self.assertEqual((await self.s.command("launch", {"id": "steam:71"}))["reason"], "steam_auth_required")
        self.login()
        self.games({71: "installed", 72: "not_installed"})
        self.assertEqual((await self.s.command("launch", {"id": "steam:72"}))["reason"], "not_installed")
        await self.s.command("launch", {"id": "steam:71"})
        await self.s.tick()
        await self.s.sample()
        self.uri.assert_awaited_once_with("steam://rungameid/71")
        self.mapped.side_effect = lambda session, app=None: app is None
        self.processes.return_value = {613: "71"}
        await self.s.sample()
        self.assertEqual(self.s.state, "launching")
        self.s.focus.assert_not_awaited()
        self.s.started -= 11
        self.manifest(71, 1028)
        await self.s.sample()
        self.s.focus.assert_not_awaited()
        self.assertEqual(self.s.status()["steam_progress"], .5)
        self.manifest(71, 4)
        self.s.started -= 11
        await self.s.sample()
        self.assertTrue(self.s.status()["steam_prompt"])
        self.assertIsNone(self.s.status()["steam_handoff"])
        self.s.steam.prompt_since -= 1
        await self.s.sample()
        self.assertEqual(self.s.status()["steam_handoff"], "launch_prompt")
        self.s.focus.assert_awaited_with("gamescope")
        self.assertEqual(self.s.game, "steam:71")
        await self.s.home()
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.audio.assert_awaited_with(self.session, True, "71")
        await self.s.resume()
        self.assertEqual(self.s.state, "launching")
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.mapped.side_effect = None
        await self.s.sample()
        self.assertEqual(self.s.state, "running")
        await self.s.tick()
        self.s.focus.assert_awaited_with("gamescope")
        self.processes.return_value = {}
        await self.s.sample()
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.assertEqual((self.s.state, self.s.game), ("idle", None))
        self.assertIs(self.s.steam.session, self.session)

    async def test_cancel_launch_dismisses_pending_valve_launch(self):
        await self.warm()
        self.login()
        self.games({71: "installed"})
        await self.s.launch("steam:71")
        await self.s.tick()
        await self.s.sample()
        await self.s.command("quit", {})
        self.close_app.assert_awaited_once_with("71")
        self.shutdown.assert_awaited_once()
        self.assertEqual(self.s.state, "idle")

    async def test_quick_menu_keeps_steam_live_and_releases_cap_when_app_exits(self):
        self.login()
        await self.warm()
        self.games({71: "installed"})
        self.session.fps_limit_supported = True
        self.session.stats_path.write_text("fps=120\n")
        cap = self.enterContext(patch("runner.runtime.set_fps_limit", new=AsyncMock(return_value=True)))
        freeze = self.enterContext(patch("runner.runtime.freeze", new_callable=AsyncMock))
        await self.s.launch("steam:71")
        await self.s.tick()
        await self.s.sample()
        await self.s.home()
        with self.assertRaisesRegex(ValueError, "unavailable"):
            await self.s.command("quick_menu", {})
        await self.s.resume()
        self.processes.return_value = {613: "71"}
        await self.s.sample()
        self.assertEqual(self.session.stats_path.read_bytes(), b"")
        await self.s.command("quick_menu", {})
        self.assertTrue(self.s.quick_menu)
        self.audio.assert_awaited_with(self.session, True, "71")
        self.active.return_value = True
        await self.poll()
        self.s.focus.assert_awaited_with("couchmix-launcher")
        change = await self.s.command("set_fps_limit", {"game": "steam:71", "fps_limit": 30})
        self.assertFalse(change["applied_on_resume"])
        await self.s.command("resume", {})
        self.audio.assert_awaited_with(self.session, False, "71")
        await self.s.command("quick_menu", {})
        self.processes.return_value = {}
        await self.s.sample()
        freeze.assert_not_awaited()
        self.assertEqual(cap.await_args_list, [call(self.session, 30), call(self.session, 0)])
        self.assertIs(self.s.steam.session, self.session)
        self.assertEqual((self.s.state, self.s.quick_menu), ("idle", False))

    async def test_idle_steam_retries_a_failed_cap_reset(self):
        await self.warm()
        self.s.game, self.s.session = "steam:71", self.session
        self.s.state = "running"
        self.session.fps_limit_supported = self.session.capped = True
        with patch("runner.runtime.set_fps_limit", new=AsyncMock(side_effect=[False, True])) as cap:
            await self.s.finish("exited")
            self.assertTrue(self.session.capped)
            self.s.steam.next_mute = 0
            await self.poll()
            self.assertFalse(self.session.capped)
            self.assertEqual(cap.await_args_list, [call(self.session, 0), call(self.session, 0)])

    async def test_history_is_scoped_and_promotes_without_a_second_identity(self):
        self.login()
        self.s.steam.marker.touch()
        self.games({71: "history_only"}, {"steam:71": (120, 600)})
        result = await self.s.command("library", {})
        self.assertEqual(result["games"], [])
        self.assertEqual([(r["id"], r["playtime_s"]) for r in result["steam_history"]], [("steam:71", 600)])
        detail = await self.s.command("game", {"id": "steam:71"})
        self.assertEqual(detail["game"]["state"], "history_only")
        self.assertFalse((await self.s.command("launch", {"id": "steam:71"}))["ok"])
        for cmd in ("install", "remove"):
            with self.assertRaises(ValueError):
                await self.s.command(cmd, {"id": "steam:71"})
        self.start.assert_not_called()
        self.uri.assert_not_called()

        first = result["profile"]
        second = (await self.s.command("add_profile", {"name": "Test Two"}))["id"]
        await self.s.command("set_profile", {"id": second})
        self.assertEqual((await self.s.command("library", {}))["steam_history"], [])
        await self.s.command("set_profile", {"id": first})
        self.games({71: "installed"}, {"steam:71": (120, 600)})
        promoted = await self.s.command("library", {})
        self.assertEqual([(r["id"], r["playtime_s"]) for r in promoted["games"]], [("steam:71", 600)])
        self.assertEqual(promoted["steam_history"], [])
        self.games({71: "history_only"}, {"steam:71": (120, 600)})
        self.login(steamid="76561197960265742")
        switched = await self.s.command("library", {})
        self.assertEqual(switched["steam_history"], [])
        self.assertEqual(switched["steam_account"]["steamid64"], "76561197960265742")
        with self.assertRaises(ValueError):
            await self.s.command("game", {"id": "steam:71"})

    async def test_background_work_keeps_client_and_low_memory_game_releases_it(self):
        await self.warm()
        self.s.steam.idle_since -= 600
        self.s.steam.next_idle_check = 0
        path = self.manifest(71, 6)
        await self.poll()
        self.shutdown.assert_not_awaited()
        path.unlink()
        self.s.steam.idle_since -= 600
        self.s.steam.next_idle_check = 0
        await self.poll()
        self.shutdown.assert_awaited_once()
        await self.warm()
        root = self.s.store.dev / "local"
        root.mkdir()
        (root / "project.godot").touch()
        self.s.store.register("local", "Local", True)
        with patch("runner.hardware.memavailable_bytes", return_value=1 << 30):
            await self.s.launch("dev:local")
        await self.s.quit()
        self.assertEqual(self.shutdown.await_count, 2)
        self.assertIsNone(self.s.steam.session)

    async def test_hidden_steam_returns_keyboard_focus_to_launcher_or_local_game(self):
        self.active.return_value = True
        await self.s.command("steam_bootstrap", {"consent": True})
        await self.poll()
        self.s.focus.assert_awaited_with("couchmix-launcher")
        self.s.game = "dev:example"
        self.s.session = runtime.Session(Mock(pid=42, returncode=None), None, self.root / "local.log",
                                         self.root / "local.stats", "gamescope-local", False, "tag2")
        self.s.state = "running"
        await self.poll()
        self.s.focus.assert_awaited_with("gamescope-local")
        self.s.game = self.s.session = None
        self.s.state = "idle"
        await self.s.command("steam_link", {})
        await self.poll()
        self.s.focus.assert_awaited_with("gamescope")
        self.s.focus.reset_mock()
        await self.poll()
        self.s.focus.assert_not_awaited()

    async def test_shader_worker_preserves_hidden_scope_after_the_manifest_finishes(self):
        await self.warm()
        self.s.steam.idle_since -= 600
        self.s.steam.next_idle_check = 0
        self.manifest(71, 4)
        with patch("runner.runtime.shader_work", return_value=True) as shaders:
            await self.poll()
            shaders.assert_called_once_with(self.session)
        self.shutdown.assert_not_awaited()
        proc = self.root / "proc"
        (proc / "41").mkdir(parents=True)
        (proc / "41/exe").symlink_to("/steam/ubuntu12_64/fossilize_replay")
        with patch("runner.diagnostics.scope_path", return_value=Path("scope")), \
             patch("runner.diagnostics.scope_pids", return_value=[42]) as pids:
            self.assertFalse(runtime.shader_work(self.session, proc))
            pids.return_value = [41]
            self.assertTrue(runtime.shader_work(self.session, proc))

    async def test_missing_valve_prompt_never_takes_controls_from_launching(self):
        await self.warm()
        self.login()
        self.games({71: "installed"})
        await self.s.launch("steam:71")
        await self.s.tick()
        await self.s.sample()
        self.s.started -= 11
        self.mapped.return_value = False
        await self.s.sample()
        self.s.steam.prompt_since -= 1
        await self.s.sample()
        self.s.focus.assert_not_awaited()
        self.assertIsNone(self.s.status()["steam_handoff"])
        await self.s.command("home", {})
        self.assertEqual(self.s.state, "paused")
        await self.s.command("resume", {})
        await self.s.command("quit", {})
        self.assertEqual(self.s.state, "idle")
        self.close_app.assert_awaited_once_with("71")

    async def test_foreground_game_excludes_other_handoffs(self):
        self.s.game, self.s.state = "dev:example", "paused"
        for command in ("steam_link", "steam_sign_out", "install"):
            with self.assertRaisesRegex(ValueError, "current game"):
                await self.s.command(command, {"id": "steam:71"})

    async def test_runtime_requires_matched_steam_game_window_and_graceful_shutdown(self):
        with patch("runner.runtime.toplevels", new=AsyncMock(return_value={"steamwebhelper", "game", "steam_app_72"})), \
             patch("runner.runtime.window", new=AsyncMock(return_value=True)):
            self.assertFalse(await mapped(self.session, "71"))
        self.session.process.wait = AsyncMock(return_value=0)
        with patch("runner.runtime.tool", new=AsyncMock(return_value=(0, ""))) as tool, \
             patch("runner.runtime.close", new_callable=AsyncMock) as close:
            await shutdown_steam(self.session, True)
            tool.assert_awaited_once_with(["/usr/games/steam", "-shutdown"], timeout=5)
            close.assert_awaited_once_with(self.session, close_window=False)

    def test_listening_requires_live_pid_and_fifo(self):
        (self.root / "steam.pid").write_text(str(os.getpid()))
        self.assertFalse(listening(self.root))
        os.mkfifo(self.root / "steam.pipe")
        self.assertTrue(listening(self.root))
