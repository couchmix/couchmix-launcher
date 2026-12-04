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
from test_tool import TOOL, FakeSupervisor, Here, HereWithSup, load_tool


def drive():
    """Child process on the PTY. Only discovery and SSH transport are substituted."""
    cli = load_tool()
    home = os.environ["TEST_TV_HOME"]
    selected = {"id": ID, "name": "Living room", "port": int(os.environ["TEST_PAIR_PORT"]),
                "addrs": ["127.0.0.1"], "next": "pair"}
    other = dict(selected, id="aabbccddeeff", name="Other TV")
    cli.discover = lambda **kwargs: ([other, selected], [], cli.new_report())
    cli.port_open = lambda addr, port=22: addr == "127.0.0.1"
    target = HereWithSup(home)
    def transport(self, script, *args):
        if script == cli.CAPTURE:
            return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(open(sys.argv[1],'rb').read())",
                    str(Path(home) / "capture.png")]
        return target.python(script, *args)
    cli.PinnedConsole.python = transport
    # The offline supervisor has no real game PID. Never signal a host process.
    cli.check_runtime = lambda *args: (_ for _ in ()).throw(AssertionError("invalid fixture must fail static audit"))
    cli.POLL = .04
    return cli.main(["dev"])


@unittest.skipUnless(os.name == "posix" and shutil.which("ssh-keygen"), "needs a POSIX PTY and OpenSSH")
class Interactive(unittest.TestCase):
    def test_pair_build_edit_keys_log_hud_and_restore(self):
        import fcntl
        import pty
        import termios
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as resources:
            root = Path(tmp)
            home, project = root / "tv", root / "project"
            project.mkdir()
            (home / "couchmix/carts").mkdir(parents=True)
            runs = home / "couchmix/results/runs"
            runs.mkdir(parents=True)
            (runs / "1-demo.log").write_text("from TV\x1b]2;BAD\x07\n")
            (project / "src").mkdir()
            (project / "src/input").write_text("first version")
            (project / ".gitignore").write_text("cache\\ build/\n")
            (project / "build.py").write_text("""
from pathlib import Path
import os, time
state = Path(os.environ['TEST_TV_HOME']).parent
if (state / "bad-build").exists():
    raise SystemExit("test compiler error")
cart = Path("game.cmx")
cart.write_bytes(Path("src/input").read_bytes())
Path("game.cmx.json").write_text("{}")
Path("generated.dat").write_text(str(time.time_ns()))
with (state / "builds").open("a") as log:
    print(cart.read_text(), file=log)
while not (state / "finish").exists():
    time.sleep(.01)
""")
            (project / "couchmix-dev.json").write_text(json.dumps({
                "name": "devgame", "cart": "game.cmx", "build": "python3 build.py", "watch": ["**/*"]}))
            tv = FakeConsole()
            resources.callback(tv.close)
            supervisor = FakeSupervisor(str(home))
            resources.callback(supervisor.close)
            master, slave = pty.openpty()
            resources.callback(os.close, slave)
            resources.callback(os.close, master)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            before = termios.tcgetattr(slave)
            env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root / "settings"),
                       TEST_TV_HOME=str(home), TEST_PAIR_PORT=str(tv.port), COUCHMIX_CONSOLE="",
                       TERM="xterm", NO_COLOR="")
            def start():
                return subprocess.Popen([sys.executable, __file__, "--drive"], cwd=project, env=env,
                                        stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            proc = start()
            def stop():
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            resources.callback(stop)
            data = bytearray()
            def wait(pred, timeout=10):
                deadline = time.monotonic() + timeout
                while not pred():
                    if time.monotonic() >= deadline or proc.poll() is not None:
                        self.fail(f"timeout or exited {proc.poll()}: {bytes(data[-4096:])!r}")
                    if select.select([master], [], [], .05)[0]:
                        data.extend(os.read(master, 65536))
            def key(value):
                os.write(master, value)
            wait(lambda: b"Select a TV" in data)
            key(b"2\n")
            wait(lambda: b"Code on the TV:" in data)
            key(tv.code.encode("ascii") + b"\n")
            wait(lambda: (root / "builds").exists())
            with (runs / "1-demo.log").open("a") as stream:
                print("live while building", file=stream)
            wait(lambda: b"live while building" in data and b"idle: no game running" in data)
            (project / "src/input").write_text("second version")
            (root / "finish").touch()
            wait(lambda: supervisor.played == [b"first version", b"second version"])
            wait(lambda: b"\x1b[24;1H\x1b[2K\x1b[2mq quit" in data and b"from TV" in data)
            self.assertIn(b"\x1b[1;22r", data)
            self.assertIn(b"\x1b[2mfrom TV", data)
            wait(lambda: b"\x1b[32mbuilt in" in data)
            self.assertNotIn(b"\x1b]2;BAD", data)
            self.assertNotEqual(termios.tcgetattr(slave), before)
            self.assertEqual(len(tv.added), 1)
            self.assertIn(ID, (root / "settings/couchmix-dev/known_hosts").read_text())
            # New projects also honor their ignore file before git init.
            (project / "cache build").mkdir()
            (project / "cache build/output").write_text("generated")
            time.sleep(.4)
            builds = root / "builds"
            self.assertEqual(builds.read_text().splitlines(), ["first version", "second version"])
            key(b"r")
            wait(lambda: len(builds.read_text().splitlines()) == 3)
            key(b"s")
            wait(lambda: len(supervisor.played) == 3)
            key(b"h")
            wait(lambda: "home" in supervisor.cmds)
            key(b"c")
            wait(lambda: b"Check failed:" in data)
            # No compositor exists in this fixture. A failed action must return
            # to the loop, allowing a subsequent rebuild or another hotkey.
            key(b"p")
            wait(lambda: b"Screenshot failed:" in data)
            count = len(builds.read_text().splitlines())
            from test_tool import png_bytes
            (home / "capture.png").write_bytes(png_bytes())
            key(b"p")
            wait(lambda: any(project.glob("build/screenshots/screenshot-*.png")))
            with (runs / "1-demo.log").open("a") as stream:
                print("last remote log", file=stream)
            wait(lambda: b"last remote log" in data)
            self.assertEqual(count, len(builds.read_text().splitlines()))
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 0, 0))
            wait(lambda: b"\x1b[1;28r" in data and b"\x1b[30;1H\x1b[2K\x1b[2mq quit" in data)
            self.assertRegex(bytes(data), rb"\x1b\[29;1H\x1b\[2K[^\r\n\x1b]*"
                                          rb"\x1b\[30;1H\x1b\[2K\x1b\[2mq quit[^\r\n\x1b]*c check\x1b\[0m")
            self.assertNotIn(b"t target", data)
            (root / "bad-build").touch()
            key(b"r")
            wait(lambda: b"test compiler error" in data and b"(exit 1)\x1b[0m" in data)
            self.assertRegex(bytes(data), rb"\x1b\[31m\d\d:\d\d:\d\d the build failed")
            (root / "bad-build").unlink()
            played = len(supervisor.played)
            key(b"s")
            wait(lambda: len(supervisor.played) > played)
            proc.send_signal(signal.SIGINT)
            self.assertEqual(proc.wait(timeout=8), 130)
            self.assertEqual(termios.tcgetattr(slave), before)

            # The paired TV is the default now: no pairing. Quit with a
            # compiler in flight while the previous cart is still running.
            # q should cancel that build.
            proc = start()
            wait(lambda: len(supervisor.played) == played + 2)
            self.assertEqual(len(tv.added), 1, "the same pinned TV, without pairing it again")
            (root / "finish").unlink()
            count = len(builds.read_text().splitlines())
            key(b"r")
            wait(lambda: len(builds.read_text().splitlines()) > count)
            key(b"q")
            self.assertEqual(proc.wait(timeout=8), 0)
            self.assertEqual(termios.tcgetattr(slave), before)

            # The console accepts launch but its first-frame event never
            # arrives. Quit during Agent.wait instead of waiting 25 seconds.
            (root / "finish").touch()
            broadcast = supervisor.broadcast
            def omit_first_frame(msg):
                if msg.get("state") != "running":
                    broadcast(msg)
            with patch.object(supervisor, "broadcast", side_effect=omit_first_frame):
                played = len(supervisor.played)
                proc = start()
                wait(lambda: len(supervisor.played) > played and supervisor.state == "running")
                key(b"xxxxxxxxrrrrssssq")
                self.assertEqual(proc.wait(timeout=8), 0)
            self.assertEqual(termios.tcgetattr(slave), before)

    def test_quit_during_blocked_upload_closes_partial_transport(self):
        cli = load_tool()
        import threading
        # The transport never reads stdin. A cart larger than the pipe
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

    def test_agent_disconnect_removes_uploaded_archive_stages(self):
        cli = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            stage = "carts/.push-deadbeefdeadbeef.cmx.tmp"
            with contextlib.closing(cli.Agent(Here(tmp))) as agent:
                agent.put(stage, data=b"cart", reserve=0)
                self.assertTrue((Path(tmp) / "couchmix" / stage).exists())
            self.assertFalse((Path(tmp) / "couchmix" / stage).exists())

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
                    agent.op("put", path="carts/demo.cmx", data=io.BytesIO(), size=1)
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
        hud = cli.dev_hud({"state": "running", "drawn": [1920, 1080]},
                          {"fps": 59.98, "p99_ms": 17.341, "memory": {"current": 312345678}})
        self.assertLess(len(hud), 79)
        for field in ["60.0 fps", "p99 17.3 ms", "312.3 MB", "1920x1080"]:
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
            cli.main(["run", "--target", "console"])
        self.assertEqual(stopped.exception.code, 130)
        self.assertFalse(any("still running" in str(c.args[0]) for c in say.call_args_list), say.call_args_list)
        # Once there is a TV, the game keeps running on it.
        with patch.object(cli, "find_project", return_value=None), \
                patch.object(cli, "make_target", return_value=Mock(name="tv")) as made, \
                patch.object(cli, "cmd_run", side_effect=KeyboardInterrupt), \
                patch.object(cli, "say") as say, self.assertRaises(SystemExit) as stopped:
            made.return_value.name = "console Living room"
            cli.main(["run"])
        self.assertEqual(stopped.exception.code, 130)
        self.assertIn("still running on the console Living room", say.call_args.args[0])

    def test_target_sim_is_gone(self):
        cli = load_tool()
        with patch.object(cli, "say") as say, self.assertRaises(SystemExit) as stopped:
            cli.main(["run", "--target", "sim"])
        self.assertEqual(stopped.exception.code, 1)
        self.assertIn("the simulator was removed", say.call_args.args[0])
        for gone in (["up"], ["down"], ["doctor"], ["dev", "--no-open"], ["dev", "--ephemeral"]):
            with self.subTest(gone=gone), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as stopped:
                cli.main(gone)
            self.assertEqual(stopped.exception.code, 2)

    def test_a_project_that_targets_the_sim_is_warned_about_once(self):
        cli = load_tool()
        entry = {"name": "Living room", "user": "couchmix", "addrs": ["192.168.1.10"], "port": 7979,
                 "key": "/tmp/id_ed25519", "paired_at": 1}
        store = {"default": ID, "consoles": {ID: entry}}
        with patch.dict(os.environ, COUCHMIX_CONSOLE=""), patch.object(cli, "load_consoles", return_value=store), \
                patch.object(cli, "read_pins", return_value={ID: "ssh-ed25519 AAAA"}), \
                patch.object(cli, "say") as say:
            for _ in range(2):
                target = cli.make_target(argparse.Namespace(console=None), {"target": "sim"})
                self.assertEqual(target.id, ID)
        self.assertEqual(say.call_count, 1)
        self.assertIn('"target": "sim", which is ignored', say.call_args.args[0])

    def test_paired_default_console_skips_lan_discovery(self):
        cli = load_tool()
        entry = {"name": "Living room", "user": "couchmix", "addrs": ["192.168.1.10"], "port": 7979,
                 "key": "/tmp/id_ed25519", "paired_at": 1}
        store = {"default": ID, "consoles": {ID: entry}}
        with patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "load_consoles", return_value=store), \
                patch.object(cli, "read_pins", return_value={ID: "ssh-ed25519 AAAA"}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            target = cli.dev_target(argparse.Namespace(console=None), argparse.Namespace(cfg={}))
            self.assertIsInstance(target, cli.PinnedConsole)
            self.assertEqual(target.id, ID)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--drive"]:
        sys.exit(drive())
    unittest.main()
