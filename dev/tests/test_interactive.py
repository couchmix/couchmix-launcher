"""Exercise the hardware development loop on a pseudo-terminal and local console fixtures."""
import argparse
import contextlib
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
import webbrowser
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
    cli.port_open = lambda addr, port: addr == "127.0.0.1"
    target = HereWithSup(home)
    def transport(self, script, *args):
        if script == cli.CAPTURE:
            return [sys.executable, "-c", "import sys; sys.stdout.buffer.write(open(sys.argv[1],'rb').read())",
                    str(Path(home) / "capture.png")]
        return target.python(script, *args)
    cli.PinnedConsole.python = transport
    # The offline supervisor has no real game PID. Never signal a host process.
    cli.check_runtime = lambda *args: (_ for _ in ()).throw(AssertionError("invalid fixture must fail static audit"))
    local = HereWithSup(str(Path(home).parent / "sim"))
    cli.Sim.preflight = lambda self, mode: "fixture"
    def boot(self, mode=None, *, progress=None, image=None):
        if not (Path(home).parent / "allow-sim").exists():
            raise cli.Fail("local simulator installation declined")
    cli.Sim.up = boot
    cli.Sim.python = lambda self, *args: local.python(*args)
    cli.viewer_attachment = lambda *args: contextlib.nullcontext()
    cli.POLL = .04
    def open_viewer(url, *, new, autoraise):
        assert new == 0 and autoraise
        (Path(home).parent / "opened-url").write_text(url)
        return True
    with patch.object(cli, "mac_tv_window", return_value=False), patch.object(cli, "viewer_post"), \
            patch.object(webbrowser, "get", return_value=argparse.Namespace(open=open_viewer)), \
            patch.object(webbrowser, "open", side_effect=open_viewer):
        return cli.main(["dev", "--target", sys.argv[2], "--no-open"])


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
            sim_home = root / "sim"
            (sim_home / "couchmix/carts").mkdir(parents=True)
            sim_log = sim_home / "couchmix/results/runs/1-demo.log"
            sim_log.parent.mkdir(parents=True)
            sim_log.write_text("log from the simulator\n")
            simulated = FakeSupervisor(str(sim_home))
            resources.callback(simulated.close)
            master, slave = pty.openpty()
            resources.callback(os.close, slave)
            resources.callback(os.close, master)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            before = termios.tcgetattr(slave)
            env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root / "settings"),
                       TEST_TV_HOME=str(home), TEST_PAIR_PORT=str(tv.port), COUCHMIX_CONSOLE="",
                       TERM="xterm", NO_COLOR="", COUCHMIX_DEV_PORT="5977")
            def start(target):
                return subprocess.Popen([sys.executable, __file__, "--drive", target], cwd=project, env=env,
                                        stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
            proc = start("console")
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
            key(b"t")
            wait(lambda: b"local simulator" in data)
            # No compositor exists in this fixture. A failed action must return
            # to the loop, allowing a subsequent rebuild or another hotkey.
            key(b"p")
            wait(lambda: b"Screenshot failed:" in data)
            count = len(builds.read_text().splitlines())
            shutil.copyfile(Path(TOOL).parent / "templates/sdl3/cover.png", home / "capture.png")
            key(b"p")
            wait(lambda: any(project.glob("build/screenshots/screenshot-*.png")))
            with (runs / "1-demo.log").open("a") as stream:
                print("last remote log", file=stream)
            wait(lambda: b"last remote log" in data)
            self.assertEqual(count, len(builds.read_text().splitlines()))
            (root / "allow-sim").touch()
            key(b"t")
            wait(lambda: simulated.played == [b"second version"] and b"log from the simulator" in data)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 0, 0))
            wait(lambda: b"\x1b[1;28r" in data and b"\x1b[30;1H\x1b[2K\x1b[2mq quit" in data)
            self.assertRegex(bytes(data), rb"\x1b\[29;1H\x1b\[2K[^\r\n\x1b]*http://127\.0\.0\.1:5977/"
                                          rb"\x1b\[30;1H\x1b\[2K\x1b\[2mq quit[^\r\n\x1b]*c check\x1b\[0m")
            self.assertFalse((root / "opened-url").exists())
            key(b"o")
            opened = root / "opened-url"
            wait(lambda: opened.is_file() and opened.read_text() == "http://127.0.0.1:5977/")
            (root / "bad-build").touch()
            key(b"r")
            wait(lambda: b"test compiler error" in data and b"(exit 1)\x1b[0m" in data)
            self.assertRegex(bytes(data), rb"\x1b\[31m\d\d:\d\d:\d\d the build failed")
            (root / "bad-build").unlink()
            before_return = len(supervisor.played)
            key(b"t")
            wait(lambda: len(supervisor.played) > before_return)
            self.assertEqual(simulated.state, "idle")
            with (runs / "1-demo.log").open("a") as stream:
                print("returned to TV", file=stream)
            wait(lambda: b"returned to TV" in data)
            self.assertEqual(len(tv.added), 1, "return to the same pinned TV without pairing it again")
            key(b"t")
            wait(lambda: len(simulated.played) == 2 and data.count(b"devgame.cmx launched on the sim") == 2)
            proc.send_signal(signal.SIGINT)
            self.assertEqual(proc.wait(timeout=8), 130)
            self.assertEqual(simulated.state, "idle")
            self.assertEqual((Path(simulated.saves) / "dev-devgame/counter").read_bytes(), b"saved by run 2")
            self.assertEqual(termios.tcgetattr(slave), before)

            # Quit with a compiler in flight while the previous cart is still
            # running. q should cancel that build and persist the game's save.
            proc = start("sim")
            wait(lambda: len(simulated.played) == 3)
            (root / "finish").unlink()
            count = len(builds.read_text().splitlines())
            key(b"r")
            wait(lambda: len(builds.read_text().splitlines()) > count)
            key(b"q")
            self.assertEqual(proc.wait(timeout=8), 0)
            self.assertEqual(simulated.state, "idle")
            self.assertEqual((Path(simulated.saves) / "dev-devgame/counter").read_bytes(), b"saved by run 3")
            self.assertEqual(termios.tcgetattr(slave), before)

            # The guest accepts launch but its first-frame event never
            # arrives. Quit during Agent.wait instead of waiting 25 seconds.
            (root / "finish").touch()
            broadcast = simulated.broadcast
            def omit_first_frame(msg):
                if msg.get("state") != "running":
                    broadcast(msg)
            with patch.object(simulated, "broadcast", side_effect=omit_first_frame):
                proc = start("sim")
                wait(lambda: simulated.state == "running")
                key(b"xxxxxxxxrrrrssssq")
                self.assertEqual(proc.wait(timeout=8), 0)
            self.assertEqual(simulated.state, "idle")
            self.assertEqual((Path(simulated.saves) / "dev-devgame/counter").read_bytes(), b"saved by run 4")
            self.assertEqual(termios.tcgetattr(slave), before)

    def test_q_reports_failed_cleanup_and_ctrl_c_preserves_interrupt(self):
        cli = load_tool()
        sim = Mock(spec=cli.Sim)
        sim.record.return_value = ("stopped", {})
        with patch.object(cli, "Agent"), patch.object(cli, "finish_dev_sim", side_effect=cli.Fail("save timeout")), \
                patch.object(cli, "say") as say:
            with self.assertRaisesRegex(cli.Fail, "save timeout.*already stopped"), \
                    cli.dev_agent(argparse.Namespace(), sim, Mock()):
                raise cli.DevQuit()
            say.assert_not_called()
            with self.assertRaises(KeyboardInterrupt), cli.dev_agent(argparse.Namespace(), sim, Mock()):
                raise KeyboardInterrupt()
            self.assertIn("save timeout", say.call_args.args[0])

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

    def test_remote_dev_retains_sim_on_connect_and_reconnect(self):
        cli = load_tool()
        class Remote(HereWithSup, cli.Console):
            pass

        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(FakeSupervisor(tmp)) as supervisor:
            keys = Path(tmp) / "couchmix/.viewer-keys"
            keys.parent.mkdir()
            remote = Remote(tmp)
            for paired, viewer, should_retain in ((True, False, True), (False, True, True), (False, False, False)):
                with self.subTest(paired=paired, viewer=viewer), patch.object(
                        supervisor, "handle", wraps=supervisor.handle) as handle:
                    remote.is_sim = paired
                    if viewer:
                        keys.touch()
                    else:
                        keys.unlink(missing_ok=True)
                    with cli.dev_agent(argparse.Namespace(), remote, Mock()) as agent:
                        agent.p.kill()
                        agent.reader.join(2)
                        agent.ensure()
                    requests = [call.args[1] for call in handle.call_args_list]
                    self.assertEqual(requests, [{"cmd": "status", "retain_sim": True}] * (2 if should_retain else 0))

    def test_background_agent_request_waits_for_upload(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        cli = load_tool()
        reading, resume = threading.Event(), threading.Event()
        data = b"cart" * 4096
        class StalledCart:
            def read(self, size):
                reading.set()
                if not resume.wait(3):
                    raise TimeoutError("fixture upload stalled")
                return data

        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(cli.Agent(Here(tmp))) as agent, \
                ThreadPoolExecutor(1) as pool:
            def poll_viewer():
                self.assertTrue(reading.wait(2))
                resume.set()
                return cli.agent_viewer_post(agent, "/_dev/reload", {}, "test")
            post = pool.submit(poll_viewer)
            agent.poll_keys = lambda: self.assertIs(threading.current_thread(), threading.main_thread())
            self.assertTrue(agent.op("put", data=StalledCart(), path="carts/demo.cmx",
                                     size=len(data), reserve=0)["ok"])
            self.assertIsNone(post.result(timeout=3))
            self.assertEqual((Path(tmp) / "couchmix/carts/demo.cmx").read_bytes(), data)

    def test_queued_request_cannot_cross_an_abandoned_upload_and_reconnect(self):
        from concurrent.futures import ThreadPoolExecutor
        import io
        import threading
        cli = load_tool()
        queued, release = threading.Event(), threading.Event()
        lock = threading.Lock()
        class WriterLock:
            def __enter__(self):
                if threading.current_thread().name.startswith("viewer"):
                    queued.set()
                    if not release.wait(4):
                        raise AssertionError("viewer did not resume")
                if not lock.acquire(timeout=2):
                    raise AssertionError("upload worker tried to acquire its parent's writer lock")
            def __exit__(self, *args):
                lock.release()

        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(cli.Agent(Here(tmp))) as agent, \
                ThreadPoolExecutor(1, thread_name_prefix="viewer") as pool:
            previous = agent.p
            agent.wlock = WriterLock()
            queued_reply = pool.submit(agent.op, "hello", interactive=False)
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

    def test_background_requests_wait_for_reconnect_hello_and_retention(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        cli = load_tool()
        with tempfile.TemporaryDirectory() as tmp, contextlib.closing(cli.Agent(Here(tmp))) as agent, \
                ThreadPoolExecutor(1) as pool:
            agent.retain_sim = True
            agent.abandon()
            hello, retained = threading.Event(), threading.Event()
            allow_hello, allow_retain = threading.Event(), threading.Event()
            op = agent.op
            def pause_hello(name, **kw):
                hello.set()
                self.assertTrue(allow_hello.wait(3))
                return op(name, **kw)
            def pause_retain(cmd, *, retain_sim):
                self.assertEqual((cmd, retain_sim), ("status", True))
                retained.set()
                self.assertTrue(allow_retain.wait(3))
            with patch.object(agent, "op", pause_hello), patch.object(agent, "sup", pause_retain):
                reconnect = pool.submit(agent.ensure)
                try:
                    self.assertTrue(hello.wait(2))
                    with self.assertRaisesRegex(cli.Fail, "connecting"):
                        op("hello", interactive=False)
                    allow_hello.set()
                    self.assertTrue(retained.wait(2))
                    with self.assertRaisesRegex(cli.Fail, "connecting"):
                        op("hello", interactive=False)
                finally:
                    allow_hello.set()
                    allow_retain.set()
                reconnect.result(timeout=3)
            self.assertTrue(op("hello", interactive=False)["ok"])

    def test_cancel_stalled_dev_screenshot_removes_partial_file(self):
        cli = load_tool()
        cli.dev_modules()
        with tempfile.TemporaryDirectory() as tmp:
            target = Mock(spec=cli.Sim)
            target.python.return_value = [sys.executable, "-c", "import time; time.sleep(30)"]
            with self.assertRaises(cli.DevQuit):
                cli.capture_frame(target, Path(tmp) / "frame.png", tick=Mock(side_effect=cli.DevQuit()))
            target.ready.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_quit_during_sdk_bootstrap_cancels_setup(self):
        cli = load_tool()
        cli.dev_modules()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            sdk.mkdir()
            from sdk import bootstrap
            shutil.copyfile(bootstrap.__file__, sdk / "bootstrap.py")
            shutil.copyfile(Path(TOOL).parent / "sdk/host.py", sdk / "host.py")
            (sdk / "__init__.py").touch()
            started = root / "started"
            (sdk / "toolchain.py").write_text(
                "from pathlib import Path\nimport time\n"
                "def build_environment(**kwargs):\n"
                f"    Path({str(started)!r}).touch()\n"
                "    time.sleep(30)\n")
            def quit_when_started():
                if started.exists():
                    raise cli.DevQuit()
            with patch.object(bootstrap, "__file__", str(sdk / "bootstrap.py")), \
                    patch.dict(os.environ, COUCHMIX_CACHE_DIR=tmp), self.assertRaises(cli.DevQuit):
                cli.build_sdk_environment(quit_when_started)

    def test_exit_before_first_launch_reports_sim_state_without_quitting_another_cart(self):
        cli = load_tool()
        sim = Mock(spec=cli.Sim)
        for state, message in (("idle", "down --target sim"), ("running", "in use")):
            with self.subTest(state=state), patch.object(cli, "Agent") as make_agent, patch.object(cli, "say") as say:
                cleanup = make_agent.return_value
                cleanup.sup.return_value = {"state": state}
                cli.finish_dev_sim(argparse.Namespace(), sim, Mock(), Mock(dev_launch_attempted=False))
                cleanup.sup.assert_called_once_with("status")
                self.assertIn(message, say.call_args.args[0])
                sim.down.assert_not_called()

    def test_ephemeral_down_after_session_exits(self):
        cli = load_tool()
        sim = Mock(spec=cli.Sim)
        sim.lifecycle.return_value = contextlib.nullcontext()
        for delay, ephemeral, accepted in [(None, True, True), (None, True, False),
                                           (None, False, True), (15, False, True)]:
            with self.subTest(delay=delay, ephemeral=ephemeral, accepted=accepted):
                sim.reset_mock()
                with patch.object(cli, "Agent") as make_agent:
                    make_agent.return_value.sup.side_effect = [
                        {"sim_idle_stop": True}, {"sim_idle_stop": True}, {"ok": True, "accepted": accepted}]
                    args = argparse.Namespace(idle_timeout=delay, ephemeral=ephemeral)
                    with self.assertRaises(KeyboardInterrupt), cli.dev_agent(args, sim, Mock()):
                        raise KeyboardInterrupt
                self.assertEqual(sim.down.call_count, int(ephemeral and accepted))
                self.assertEqual(make_agent.return_value.sup.call_args.kwargs["seconds"], 0 if ephemeral else (delay or 25) * 60)

    @unittest.skipUnless(hasattr(signal, "SIGHUP"), "terminal hangup is a POSIX signal")
    def test_terminal_hangup_arms_default_idle_shutdown(self):
        import errno
        cli = load_tool()
        sim = Mock(spec=cli.Sim)
        original = signal.getsignal(signal.SIGHUP)
        with patch.object(cli, "Agent") as make_agent, \
                patch.object(cli, "say", side_effect=OSError(errno.EIO, "Input/output error")):
            make_agent.return_value.sup.side_effect = [
                {"sim_idle_stop": True}, {"sim_idle_stop": True}, {"ok": True, "accepted": True}]
            def session(args):
                with cli.dev_agent(args, sim, Mock()):
                    signal.raise_signal(signal.SIGHUP)
            with patch.object(cli, "cmd_dev", session), self.assertRaises(SystemExit) as stopped:
                cli.main(["dev"])
            self.assertEqual(stopped.exception.code, 130)
            call = make_agent.return_value.sup.call_args
            self.assertEqual(call.args, ("sim_idle_stop",))
            self.assertEqual(call.kwargs["seconds"], 25 * 60)
        self.assertEqual(signal.getsignal(signal.SIGHUP), original)

    def test_runtime_check_retains_simulator_before_build(self):
        cli = load_tool()
        sim = Mock(spec=cli.Sim)
        project = Mock(build_cmd=True)
        for static in (True, False):
            with self.subTest(static=static), patch.object(cli, "find_project", return_value=project), \
                    patch.object(cli, "make_target", return_value=sim) as resolve, patch.object(cli, "say"):
                def build():
                    self.assertEqual(sim.retain_if_running.called, not static)
                    return False, "fixture build failed", 0
                sim.reset_mock()
                project.build.side_effect = build
                self.assertEqual(cli.cmd_check(argparse.Namespace(static=static, json=True)), 1)
                self.assertEqual(resolve.called, not static)
                sim.ready.assert_not_called()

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

    def test_default_and_explicit_sim_do_not_probe_the_lan(self):
        cli = load_tool()
        with patch("msb_host.sim_host_issue", return_value=None), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "load_consoles", return_value={"default": None, "consoles": {}}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            for target_flag in (None, "sim"):
                target = cli.dev_target(argparse.Namespace(target=target_flag, console=None), argparse.Namespace(cfg={}))
                self.assertIsInstance(target, cli.Sim)

    def test_sim_viewer_reports_missing_pairing_only_when_requested(self):
        cli = load_tool()
        cli.dev_modules()
        project = argparse.Namespace(cfg={})
        other = {ID: {"name": "Living room"}}
        for consoles, port, selected, warn in [
            ({}, None, None, False), (other, None, None, False),
            ({}, 5901, None, True), (other, 5901, None, True),
            ({}, None, "Unknown TV", True), (other, None, "Unknown TV", True),
        ]:
            with self.subTest(consoles=consoles, port=port, selected=selected), \
                    patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                    patch.object(cli, "load_consoles", return_value={"default": None, "consoles": consoles}), \
                    patch.object(cli, "say") as say:
                args = argparse.Namespace(viewer_port=port, console=selected)
                with cli.viewer_attachment(args, project, cli.Sim()) as attachment:
                    self.assertIsNone(attachment)
                if warn:
                    say.assert_called_once_with("Push to paired TV requires a TV selected by its paired ID or name.")
                else:
                    say.assert_not_called()

    def test_headless_viewer_leaves_foreground_browsers_alone(self):
        cli = load_tool()
        url = "http://127.0.0.1:5977/"
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, DISPLAY="", WAYLAND_DISPLAY=""):
            for browser in (webbrowser.GenericBrowser("lynx"), webbrowser.Elinks("elinks")):
                with self.subTest(browser=browser.name), patch.object(webbrowser, "get", return_value=browser), \
                        patch.object(browser, "open") as launch:
                    self.assertFalse(cli.open_viewer(url))
                    launch.assert_not_called()
            with patch.object(webbrowser, "get", side_effect=webbrowser.Error()):
                self.assertFalse(cli.open_viewer(url))
            browser = webbrowser.BackgroundBrowser("remote-viewer")
            with patch.object(webbrowser, "get", return_value=browser), patch.object(browser, "open") as launch:
                launch.return_value = True
                self.assertTrue(cli.open_viewer(url))
                launch.assert_called_once_with(url, new=0, autoraise=True)

    def test_paired_default_console_skips_lan_discovery(self):
        cli = load_tool()
        entry = {"name": "Living room", "user": "couchmix", "addrs": ["192.168.1.10"], "port": 7979,
                 "key": "/tmp/id_ed25519", "paired_at": 1}
        store = {"default": ID, "consoles": {ID: entry}}
        with patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "load_consoles", return_value=store), \
                patch.object(cli, "read_pins", return_value={ID: "ssh-ed25519 AAAA"}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            target = cli.dev_target(argparse.Namespace(target=None, console=None), argparse.Namespace(cfg={}))
            self.assertIsInstance(target, cli.PinnedConsole)
            self.assertEqual(target.id, ID)

    def test_t_hotkey_from_sim_discovers_console_on_demand(self):
        cli = load_tool()
        cli.dev_modules()
        import terminal_ui

        class FakeAgent:
            closed = False
            def sup(self, cmd, **kwargs): return {}
            def op(self, name, **kwargs): return {}
            def mark(self): return 0
            def close(self): pass

        class FakeLogs:
            proc = argparse.Namespace(poll=lambda: None)
            def drain(self, fn): pass
            def close(self): pass

        class FakeTerminal:
            tty = True
            def __init__(self): self.keys = iter(["t"])
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def key(self): return next(self.keys, None)
            def style(self, text, kind): return text
            def hud(self, text, hotkeys, url): return True
            def prompt(self): return contextlib.nullcontext()

        class FakeWatcher:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def changed(self): return False
            def clear(self): pass
            def mark_dirty(self): pass
            def wait(self, timeout): pass

        project = argparse.Namespace(name="demo", dir=".", cfg={}, build_cmd=None, created_outputs=None, scan=lambda captures: {},
                                     build=Mock(return_value=(True, "", 0.0)))
        args = argparse.Namespace(target=None, console=None, verbose=False, viewer_port=None, no_open=True)
        discovered = {"id": ID, "name": "Living room", "port": 7979, "addrs": ["127.0.0.1"], "next": "ready"}
        entry = {"name": "Living room", "user": "couchmix", "addrs": ["127.0.0.1"], "port": 7979,
                 "key": "/tmp/id_ed25519", "paired_at": 1}
        store_empty = {"default": None, "consoles": {}}
        store_paired = {"default": ID, "consoles": {ID: entry}}
        with patch("msb_host.sim_host_issue", return_value=None), patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "load_consoles", return_value=store_empty), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            sim = cli.dev_target(args, project)
        self.assertIsInstance(sim, cli.Sim)
        with patch.dict(os.environ, COUCHMIX_CONSOLE=""), \
                patch.object(cli, "load_consoles", side_effect=[store_empty, store_paired]), \
                patch.object(cli, "read_pins", return_value={ID: "ssh-ed25519 AAAA"}), \
                patch.object(cli, "discover", return_value=([discovered], [], cli.new_report())) as discover, \
                patch.object(cli, "Agent", return_value=FakeAgent()), \
                patch.object(cli, "report", return_value=0), \
                patch.object(cli, "cycle", return_value=(True, "demo", False)), \
                patch.object(cli, "viewer_attachment", return_value=contextlib.nullcontext()), \
                patch.object(cli, "project_watcher", return_value=FakeWatcher()), \
                patch.object(cli, "prepare_dev_target") as prepare, \
                patch.object(cli, "say"), \
                patch.object(sim, "python", return_value=["true"]), \
                patch.object(terminal_ui, "Terminal", return_value=FakeTerminal()), \
                patch.object(terminal_ui, "LiveLog", return_value=FakeLogs()):
            peer = cli.dev_session(args, project, sim, set())
        self.assertEqual(project.build.call_args.kwargs["profile"], "dev")
        discover.assert_called_once()
        self.assertIsInstance(peer, cli.PinnedConsole)
        self.assertEqual(peer.id, ID)
        prepare.assert_called_once()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--drive"]:
        sys.exit(drive())
    unittest.main()
