"""Exercise slow storage and interrupted Local Dev publication over the real socket."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock

from library.store import Store
from supervisor import dev_agent
from supervisor.development import Development, Upload, Watch
from test_development import DevelopmentFixture, GAME, KIT, SECOND


class PublicationCleanup(unittest.TestCase):
    def test_interrupted_agent_leaves_the_rollback_tree_for_the_supervisor(self):
        with tempfile.TemporaryDirectory() as root:
            sync = dev_agent.guest.Sync()
            sync.dest = Path(root) / "racer"
            sync.stage = stage = Path(root) / ".racer.stage-01234567"
            stage.mkdir()
            link = Mock()
            link.call.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                dev_agent.publish(sync, link, {"title": "Racer", "pinned": False})
            sync.close()
            self.assertTrue(stage.is_dir())

    def test_worker_closes_policy_connection_after_activation(self):
        with tempfile.TemporaryDirectory() as root:
            sup = MagicMock(stopping=False)
            store = sup.library.store = Store(Path(root))
            store.close()
            dev = Development(sup)
            dev.publish = Mock()
            dev.authorized = Mock(return_value=True)
            sup.parental.refresh.side_effect = lambda: store.db.execute("SELECT 1")
            watch = Watch(SECOND, upload=Upload("racer", ExitStack(), publishing=True))
            dev.worker(object(), watch, {})
            sup.parental.refresh.assert_called_once()
            self.assertFalse(hasattr(store.local, "db"))


class Publication(DevelopmentFixture):
    def setUp(self):
        super().setUp()
        self.sup.kill()
        self.gate = self.home / "block-fsync"
        self.error = self.home / "error-fsync"
        self.sup.env.update(COUCHMIX_TEST_FSYNC_GATE=str(self.gate), COUCHMIX_TEST_FSYNC_EIO=str(self.error))
        self.c = self.sup.start()
        self.agent = self.laptop()
        (self.project.root / "cover.png").write_bytes(b"test cover")
        KIT.sync_game(self.agent, self.project, pinned=True)
        self.live = self.data / "dev/racer/build.txt"
        self.marker.write_text("edited")

    def test_switch_during_fsync_cancels_publish_and_keeps_slug_locked_through_rollback(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            self.gate.touch()
            try:
                pending = pool.submit(KIT.sync_game, self.agent, self.project, pinned=True)
                deadline = time.monotonic() + 5
                while self.live.read_text() != "edited":
                    self.assertLess(time.monotonic(), deadline, self.sup.output())
                    time.sleep(.01)
                # The live pathname has been exchanged, but the new tree
                # cannot launch and the console must still answer requests.
                self.assertEqual(self.c.call("launch", id=GAME, timeout=2)["reason"], "busy")
                self.assertTrue(self.c.call("set_profile", id=self.jo, timeout=2)["ok"])
                self.agent.p.wait(timeout=3)
                with self.assertRaises(KIT.Fail):
                    pending.result(timeout=3)
                # The old SSH process is gone. Neither another upload nor
                # an OS update may interfere with the outstanding rollback.
                sibling = self.laptop(SECOND)
                with self.assertRaisesRegex(KIT.Fail, "being updated"):
                    sibling.op("begin", slug="racer", files={})
                with (self.data / "meta/update-install.lock").open("a") as lock:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                self.gate.unlink(missing_ok=True)
        deadline = time.monotonic() + 5
        with (self.data / "meta/dev-locks/racer.lock").open("a") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.assertLess(time.monotonic(), deadline, self.sup.output())
                    time.sleep(.01)
        self.assertEqual(self.live.read_text(), "first build")
        self.assertEqual(self.library(), {})
        self.assertEqual(KIT.sync_game(sibling, self.project, pinned=True), 1)

    def test_parent_directory_fsync_error_restores_previous_build(self):
        before = self.library()[GAME]
        self.assertEqual(before["cover_file"], str(self.live.with_name("cover.png")))
        self.error.write_text(str(self.data / "dev"))
        with self.assertRaisesRegex(KIT.Fail, "could not be published"):
            KIT.sync_game(self.agent, self.project, pinned=True)
        self.error.unlink()
        self.assertEqual(self.live.read_text(), "first build")
        self.assertEqual(self.library()[GAME], before)
        self.assertEqual(KIT.sync_game(self.agent, self.project, pinned=True), 1)
