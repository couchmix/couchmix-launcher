"""Controller commands, per-game network settings and shared download quotas."""
import asyncio
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import game_data
from library.registry import Record
from library.store import Store
from runner.saves import DATA_CAP
from supervisor.couchmix_supervisor import Supervisor, arg_parser


class Downloads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.sup = Supervisor(arg_parser().parse_args(["--data", str(root / "console"),
            "--builtins", str(root / "builtin"), "--steam-root", str(root / "Steam"), "--focus", "none", "--no-scope"]))
        self.store = self.sup.store
        self.addCleanup(self.store.db.close)
        game = self.store.dev / "pilot"
        game.mkdir()
        (game / ".itch.toml").write_text('[[actions]]\nname="play"\npath="test.love"')
        (game / "test.love").touch()
        self.gid = self.store.register("pilot", "Pilot", True)
        self.path = self.store.data_dir(self.gid)

    def wait_index(self, store):
        # The worker exits when its queue is empty.
        thread = store.downloads.worker
        if thread:
            thread.join(3)
            self.assertFalse(thread.is_alive())

    async def test_game_settings_survive_restart_and_redeployment(self):
        detail = (await self.sup.command("game", {"id": self.gid}))["game"]
        self.assertIs(detail["internet"], True)
        self.assertFalse(detail["has_data"])
        for value in (None, 0, "false"):
            with self.assertRaises(ValueError):
                await self.sup.command("set_internet", {"id": self.gid, "enabled": value})
        await self.sup.command("set_internet", {"id": self.gid, "enabled": False})
        self.store.register("pilot", "Pilot 2", True)
        other = Store(self.store.root, self.store.builtins)
        self.addCleanup(other.db.close)
        self.assertFalse(other.internet(self.gid))
        self.store.sync_steam({"steam:1": Record("steam:1", "steam", "Steam Game", "", None, True, 0)})
        detail = self.store.summary(self.store.game("steam:1"), detail=True)
        self.assertFalse({"internet", "has_data", "data_bytes"} & detail.keys())
        for cmd in ("set_internet", "clear_data"):
            with self.assertRaises(ValueError):
                await self.sup.command(cmd, {"id": "steam:1", "enabled": False})

    async def test_downloads_shared_by_profiles_can_be_cleared_and_uninstalled(self):
        save = self.store.save_dir(self.gid) / "progress"
        save.parent.mkdir(parents=True)
        save.write_text("keep")
        self.path.mkdir(parents=True)
        (self.path / "map").write_bytes(b"new levels")
        added = await self.sup.command("add_profile", {"name": "Guest"})
        await self.sup.command("set_profile", {"id": added["id"]})
        self.assertEqual(self.store.data_dir(self.gid), self.path)
        self.assertNotEqual(self.store.save_dir(self.gid), save.parent)
        await self.sup.command("game", {"id": self.gid})
        self.wait_index(self.store)
        self.assertEqual((await self.sup.command("storage", {}))["data_bytes"], 10)
        self.assertEqual((await self.sup.command("game", {"id": self.gid}))["game"]["data_bytes"], 10)
        for cmd in ("clear_data", "remove"):
            with self.subTest(cmd=cmd):
                self.path.mkdir(parents=True, exist_ok=True)
                inside = self.path / "locked"
                inside.mkdir()
                (inside / "keep").symlink_to(save.parent)
                inside.chmod(0)
                self.path.chmod(0o500)
                reply = await self.sup.command(cmd, {"id": self.gid})
                self.assertEqual(reply["id"], self.gid)
                self.wait_index(self.store)
                self.assertFalse(self.path.exists())
                self.assertEqual(list(self.path.parent.glob(".trash-*")), [])
                self.assertEqual(save.read_text(), "keep")

    async def test_reconciliation_recovers_retired_trees_and_legacy_developer_downloads(self):
        base = self.store.downloads.root
        for path in (base / 'dev-pilot', base / 'dev' / 'gone', base / 'dev' / '.trash-previous'):
            path.mkdir(parents=True)
            (path / 'asset').write_text('map')
        self.store.reconcile()
        self.wait_index(self.store)
        self.assertEqual((self.path / 'asset').read_text(), 'map')
        self.assertFalse((base / 'dev' / 'gone').exists())
        self.assertFalse((base / 'dev' / '.trash-previous').exists())
        self.assertEqual(self.store.storage()["data_bytes"], 3)

    async def test_slow_scan_superseded_by_clear_does_not_restore_stale_data(self):
        self.path.mkdir(parents=True)
        (self.path / "empty-entry").touch()
        entered, released = threading.Event(), threading.Event()
        measure = game_data.data_usage
        def delayed(path):
            value = measure(path)
            entered.set()
            released.wait(3)
            return value
        with patch.object(game_data, "data_usage", delayed):
            try:
                game = (await self.sup.command("game", {"id": self.gid}))["game"]
                self.assertIsNone(game["data_bytes"])
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await self.sup.command("clear_data", {"id": self.gid})
            finally:
                released.set()
            self.wait_index(self.store)
        game = (await self.sup.command("game", {"id": self.gid}))["game"]
        self.assertEqual((game["data_bytes"], game["has_data"]), (0, False))

    async def test_empty_entry_or_unreadable_tree_can_always_be_cleared(self):
        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable):
                self.path.mkdir(parents=True)
                (self.path / "empty").touch()
                if unreadable:
                    self.path.chmod(0)
                await self.sup.command("game", {"id": self.gid})
                self.wait_index(self.store)
                game = (await self.sup.command("game", {"id": self.gid}))["game"]
                self.assertEqual((game["has_data"], game["data_bytes"]), (True, 0))
                self.assertTrue((await self.sup.command("clear_data", {"id": self.gid}))["had_data"])
                self.wait_index(self.store)

    async def test_quota_stops_game_and_allows_player_recovery(self):
        session = Mock(steam=False, preparing=False, unit=None)
        session.process.returncode = None
        session.log_path = self.sup.logs / "test.log"
        session.log_path.parent.mkdir(parents=True)
        session.log_path.touch()
        with patch("runner.runtime.start", new=AsyncMock(return_value=session)) as start, \
                patch("runner.runtime.close", new=AsyncMock()) as close:
            await self.sup.launch(self.gid)
            await self.sup.tick()
            self.assertEqual(start.await_args.kwargs["data"], self.path)
            self.assertIs(start.await_args.kwargs["internet"], True)
            for cmd in ("clear_data", "set_internet"):
                self.assertEqual((await self.sup.command(cmd, {"id": self.gid, "enabled": False}))["reason"], "running")
            self.path.mkdir(parents=True)
            with (self.path / "map").open("wb") as archive:
                archive.truncate(DATA_CAP + 1)
            self.sup.next_data_check = 0
            await self.sup.check_downloads()
            await self.sup.data_scan
            self.sup.broadcast = Mock()
            await self.sup.check_downloads()
            close.assert_awaited_once()
            self.assertIsNone(self.sup.game)
            self.assertTrue(any(c.kwargs.get("reason") == "data_too_large" for c in self.sup.broadcast.call_args_list))
            self.assertEqual((await self.sup.launch(self.gid))["reason"], "data_too_large")
            await self.sup.command("clear_data", {"id": self.gid})
            await self.sup.command("set_internet", {"id": self.gid, "enabled": False})
            await self.sup.launch(self.gid)
            await self.sup.tick()
            self.assertIs(start.await_args.kwargs["internet"], False)
            await self.sup.quit()
            self.wait_index(self.store)

    async def test_failed_network_setup_reaches_the_launcher(self):
        self.sup.game = self.gid
        self.sup.session = Mock(steam=False, network_error="Could not set up game networking")
        self.sup.session.process.returncode = 1
        self.sup.broadcast = Mock()
        await self.sup.tick()
        self.sup.broadcast.assert_any_call("terminated", game=self.gid, reason="jail_failed",
                                           detail="Could not set up game networking", log_path=None)

    async def test_final_measurement_catches_quick_exit_and_suspended_game_is_counted_once(self):
        from supervisor import couchmix_supervisor as supervisor
        self.sup.game = self.gid
        self.sup.session = Mock(steam=False)
        self.sup.session.process.returncode = None
        self.sup.initial_data = game_data.EMPTY
        self.sup.state = "paused"
        self.path.mkdir(parents=True)
        for generation, expect_scan in ((1, True), (1, False), (2, True)):
            self.sup.freeze_generation = generation
            self.sup.next_data_check = 0
            await self.sup.check_downloads()
            self.assertEqual(self.sup.data_scan is not None, expect_scan)
            if expect_scan:
                await self.sup.data_scan
                await self.sup.check_downloads()
        self.sup.session.process.returncode = 0
        with (self.path / "map").open("wb") as archive:
            archive.truncate(DATA_CAP + 1)
        with patch.object(supervisor.runtime, "close", new=AsyncMock()) as close:
            await self.sup.tick()
            await self.sup.data_scan
            await self.sup.tick()
            self.assertIsNone(self.sup.game)
            close.assert_not_awaited()
            self.assertEqual((await self.sup.launch(self.gid))["reason"], "data_too_large")
