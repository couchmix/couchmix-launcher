"""Cancellation and diagnostics before the game's startup barrier opens."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import select
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from runner import jail, manifest, network
from runner.tests.test_game_network import held_game, namespace_tools


class NetworkStartup(unittest.TestCase):
    def test_release_during_bwrap_info(self):
        j = jail.Jail(".", None, manifest.Manifest({"couchmix": 1, "id": "test.info", "exec": ["play"]}))
        reading, unblock = threading.Event(), threading.Event()

        def slow_info(timeout):
            reading.set()
            unblock.wait(timeout)
            return os.getpid()

        with mock.patch.object(j, "read_info", side_effect=slow_info), ThreadPoolExecutor(2) as workers:
            try:
                starting = workers.submit(j.start_network)
                self.assertTrue(reading.wait(2))
                workers.submit(j.release).result(timeout=1)
            finally:
                unblock.set()
            with self.assertRaisesRegex(RuntimeError, "ended"):
                starting.result(timeout=1)

    def test_reaper_keeps_its_directory_until_it_has_exited(self):
        # Simulate a reaper creating its last file during teardown, and a
        # late readiness message racing with cancellation.
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "serve.py"
            script.write_text("""
from pathlib import Path
import sys
directory = Path(sys.argv[-1])
sys.stdin.buffer.read()
(directory / "pasta.pid").write_text("exiting")
print("ready", flush=True)
""")
            with mock.patch.object(network, "SCRIPT", str(script)):
                session = network.Session(os.getpid(), 0)
            try:
                session.close()
                session.wait_ready()
                self.assertEqual(session.process.returncode, 0)
                self.assertFalse(Path(session.directory.name).exists())
            finally:
                session.process.stdout.close()

    def test_installer_cancellation_interrupts_a_partial_reply(self):
        reply, installer = os.pipe()
        cancelled, supervisor = os.pipe()
        try:
            with os.fdopen(reply, "rb") as stream:
                os.write(installer, b"rea")
                with ThreadPoolExecutor(1) as workers:
                    waiting = workers.submit(network._ready, stream, 5, [cancelled])
                    deadline = time.monotonic() + 2
                    while select.select([stream], [], [], 0)[0] and time.monotonic() < deadline:
                        time.sleep(.005)
                    self.assertFalse(select.select([stream], [], [], 0)[0], "installer reply was not read")
                    os.write(supervisor, b"cancel")
                    with self.assertRaisesRegex(RuntimeError, "cancelled"):
                        waiting.result(timeout=1)
        finally:
            for fd in (installer, cancelled, supervisor):
                os.close(fd)

    def test_pasta_stderr_reaches_the_launch_error(self):
        if not namespace_tools():
            self.skipTest("needs game namespace tools")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pasta = root / "pasta"
            pasta.write_text("#!/usr/bin/python3\nimport sys\n"
                             "sys.stderr.write('discard early text' + 'x' * 100_000 + '\\nTAP setup failed\\n')\n"
                             "sys.exit(42)\n")
            pasta.chmod(0o755)
            with mock.patch.dict(network.HELPER_ENV, PATH=tmp + ":" + network.HELPER_ENV["PATH"]), \
                    held_game(root, 'open("/data/ran", "w").close()') as (j, game):
                with self.assertRaisesRegex(RuntimeError, r"exit 42.*TAP setup failed") as error:
                    j.start_network()
                self.assertLess(len(str(error.exception)), 1200)
                self.assertNotIn("discard early text", str(error.exception))
                self.assertIsNone(game.poll())
                self.assertFalse((root / "data/ran").exists())

    def test_cancel_while_pasta_is_configuring(self):
        if not namespace_tools():
            self.skipTest("needs game namespace tools")
        for cancel in ("release", "bwrap_exit"):
            with self.subTest(cancel=cancel), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                pasta = root / "pasta"
                pasta.write_text("#!/usr/bin/python3\nfrom pathlib import Path\nimport os, time\n"
                                 "marker = Path(__file__).with_name('pid')\n"
                                 "marker.write_text(str(os.getpid()))\n"
                                 "marker.rename(marker.with_name('entered'))\n"
                                 "time.sleep(30)\n")
                pasta.chmod(0o755)
                with mock.patch.dict(network.HELPER_ENV, PATH=tmp + ":" + network.HELPER_ENV["PATH"]), \
                        held_game(root, 'open("/data/ran", "w").close()') as (j, game), \
                        ThreadPoolExecutor(2) as workers:
                    starting = workers.submit(j.start_network)
                    deadline = time.monotonic() + 5
                    while not (root / "entered").exists() and time.monotonic() < deadline:
                        if starting.done():
                            starting.result()  # report the setup error
                        time.sleep(.005)
                    transport = int((root / "entered").read_text())
                    session = j.network_session
                    if cancel == "release":
                        workers.submit(j.release).result(timeout=1)
                    else:
                        os.killpg(game.pid, signal.SIGKILL)
                    with self.assertRaisesRegex(RuntimeError, "cancelled"):
                        starting.result(timeout=1)
                    self.assertIsNotNone(session.process.poll())
                    with self.assertRaises(ProcessLookupError):
                        os.kill(transport, 0)
                    self.assertFalse(Path(session.directory.name).exists())
                    self.assertFalse((root / "data/ran").exists())
