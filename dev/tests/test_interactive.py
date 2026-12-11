"""Exercise the hardware development loop on a pseudo-terminal and local console fixtures."""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import select
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from test_find import ID
from test_pair import FakeConsole
from test_tool import Here, load_tool


@unittest.skipUnless(os.name == "posix" and shutil.which("ssh-keygen"), "needs a POSIX PTY and OpenSSH")
class Interactive(unittest.TestCase):

    def test_quit_during_blocked_upload_closes_partial_transport(self):
        cli = load_tool()
        import threading
        # The transport never reads stdin. A file larger than the pipe
        # capacity must still be cancellable while send_bytes is blocked.
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                              stdin=subprocess.PIPE) as proc:
            agent = cli.Agent.__new__(cli.Agent)
            agent.p = proc
            agent.cv = threading.Condition()
            agent.closed = False
            agent.poll_keys = Mock(side_effect=[None, cli.DevQuit()])
            with self.assertRaises(cli.DevQuit):
                agent.interactive_upload({"size": 2 << 20}, bytes(2 << 20), None)
            self.assertTrue(agent.closed)
            proc.wait(timeout=2)


    def test_queued_request_cannot_cross_an_abandoned_upload_and_reconnect(self):
        from concurrent.futures import ThreadPoolExecutor
        import io
        import threading
        cli = load_tool()
        queued, release = threading.Event(), threading.Event()
        lock = threading.Lock()
        class WriterLock:
            def __enter__(self):
                if threading.current_thread().name.startswith("background"):
                    queued.set()
                    if not release.wait(4):
                        raise AssertionError("background request did not resume")
                if not lock.acquire(timeout=2):
                    raise AssertionError("upload worker tried to acquire its parent's writer lock")
            def __exit__(self, *args):
                lock.release()

        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(cli.Agent(Here(tmp))) as agent, \
                ThreadPoolExecutor(1, thread_name_prefix="background") as pool:
            previous = agent.p
            agent.wlock = WriterLock()
            queued_reply = pool.submit(agent.op, "hello")
            try:
                self.assertTrue(queued.wait(2))
                agent.poll_keys = lambda: None
                with self.assertRaisesRegex(cli.Fail, "got shorter"):
                    agent.op("put", path="game.bin", data=io.BytesIO(), size=1)
                self.assertTrue(agent.closed)
                agent.ensure()
            finally:
                release.set()
            with self.assertRaisesRegex(cli.Fail, "lost touch"):
                queued_reply.result(timeout=2)
            # A final status and EOF from a retired process must not update
            # the new connection's caches or disconnect its reader.
            mark = agent.mark()
            previous.stdout = io.BytesIO(b'{"sup":{"event":"disconnected"}}\n')
            agent.read(previous)
            self.assertEqual(agent.mark(), mark)
            self.assertTrue(agent.op("hello")["ok"])
            self.assertFalse(agent.replies)

    def test_cancel_stalled_dev_screenshot_removes_partial_file(self):
        cli = load_tool()
        cli.dev_modules()
        with tempfile.TemporaryDirectory() as tmp:
            target = Mock(spec=cli.Console)
            target.python.return_value = [sys.executable, "-c", "import time; time.sleep(30)"]
            with self.assertRaises(cli.DevQuit):
                cli.capture_frame(target, Path(tmp) / "frame.png", tick=Mock(side_effect=cli.DevQuit()))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_all_four_metrics_fit_the_hud(self):
        cli = load_tool()
        hud = cli.dev_hud({"state": "running", "game": "dev:game"},
                          {"cpu_seconds": 1.5, "gpu_bytes": 1700000, "memory": {"current": 312345678}})
        self.assertLess(len(hud), 79)
        for field in ["1.5 CPU s", "1.7 MB GPU", "312.3 MB", "dev:game"]:
            self.assertIn(field, hud)

    def test_cancelling_slow_build_interrupts_compiler_child(self):
        cli = load_tool()
        cli.dev_modules()
        from terminal_ui import run_build
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            program = root / "compile.py"
            program.write_text("""
from pathlib import Path
import signal, sys, time
def cancel(*args):
    Path("cancelled").touch()
    sys.exit(130)
signal.signal(signal.SIGINT, cancel)
Path("started").touch()
time.sleep(30)
""")
            def interrupt():
                if (root / "started").exists():
                    raise KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):
                run_build(["sh", "-c", '"$1" compile.py; true', "sh", sys.executable], interrupt,
                          cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.assertTrue((root / "cancelled").exists())

    def test_nothing_paired_fails_unattended_without_probing_the_lan(self):
        # With nothing chosen and someone at the keyboard (or a card to pair
        # by), couchmix dev looks around first: test_card has that.
        # Unattended with no card, it fails at once.
        cli = load_tool()
        with tempfile.TemporaryDirectory() as config, \
                patch.dict(os.environ, COUCHMIX_CONSOLE="", XDG_CONFIG_HOME=config), \
                patch.object(sys, "stdin", Mock(isatty=lambda: False)), \
                patch.object(cli, "load_consoles", return_value={"default": None, "consoles": {}}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            for make in (lambda: cli.dev_target(argparse.Namespace(console=None), argparse.Namespace(cfg={})),
                         lambda: cli.make_target(argparse.Namespace(console=None), {})):
                with self.assertRaisesRegex(cli.Fail, "No Couchmix TV is paired.*prepare-card.*pair"):
                    make()

    def test_ctrl_c_while_choosing_a_tv_doesnt_say_the_game_runs(self):
        cli = load_tool()
        with patch.object(cli, "find_project", return_value=None), \
                patch.object(cli, "make_target", side_effect=KeyboardInterrupt), \
                patch.object(cli, "say") as say, self.assertRaises(SystemExit) as stopped:
            cli.main(["run"])
        self.assertEqual(stopped.exception.code, 130)
        self.assertFalse(any("still running" in str(c.args[0]) for c in say.call_args_list), say.call_args_list)
        # Once there is a TV, the game keeps running on it.
        with patch.object(cli, "find_project", return_value=None), \
                patch.object(cli, "make_target", return_value=cli.Console("tv.local")), \
                patch.object(cli, "cmd_run", side_effect=KeyboardInterrupt), \
                patch.object(cli, "say") as say, self.assertRaises(SystemExit) as stopped:
            cli.main(["run"])
        self.assertEqual(stopped.exception.code, 130)
        self.assertIn("still running on the console (tv.local)", say.call_args.args[0])

    def test_paired_default_console_skips_lan_discovery(self):
        cli = load_tool()
        entry = {"name": "Living room", "user": "couchmix", "addrs": ["192.168.1.10"], "port": 7979,
                 "key": "/tmp/id_ed25519", "paired_at": 1}
        store = {"default": ID, "consoles": {ID: entry}}
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, COUCHMIX_CONSOLE="", XDG_CONFIG_HOME=tmp), \
                patch.object(cli, "load_consoles", return_value=store), \
                patch.object(cli, "read_pins", return_value={ID: "ssh-ed25519 AAAA"}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            target = cli.dev_target(argparse.Namespace(console=None), argparse.Namespace(cfg={}))
            self.assertIsInstance(target, cli.PinnedConsole)
            self.assertEqual(target.id, ID)


if __name__ == "__main__":
    unittest.main()
