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
from unittest.mock import patch

from test_find import ID
from test_pair import FakeConsole
from test_tool import TOOL, FakeSupervisor, HereWithSup, load_tool


def drive():
    """Child process on the PTY. Only discovery and SSH transport are substituted."""
    cli = load_tool()
    home = os.environ["TEST_TV_HOME"]
    selected = {"id": ID, "name": "Living room", "port": int(os.environ["TEST_PAIR_PORT"]),
                "addrs": ["127.0.0.1"], "next": "pair"}
    other = dict(selected, id="aabbccddeeff", name="Other TV")
    cli.discover = lambda **kwargs: ([other, selected], [], cli.new_report())
    cli.port_open = lambda addr: addr == "127.0.0.1"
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
    def boot(self, mode=None):
        if not (Path(home).parent / "allow-sim").exists():
            raise cli.Fail("local simulator installation declined")
    cli.Sim.up = boot
    cli.Sim.python = lambda self, *args: local.python(*args)
    cli.viewer_attachment = lambda *args: contextlib.nullcontext()
    cli.POLL = .04
    return cli.main(["dev", "--no-open"])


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
                       TEST_TV_HOME=str(home), TEST_PAIR_PORT=str(tv.port), COUCHMIX_CONSOLE="")
            proc = subprocess.Popen([sys.executable, __file__, "--drive"], cwd=project, env=env,
                                    stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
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
            wait(lambda: b"\x1b[24;1H" in data and b"from TV" in data)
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
            wait(lambda: any(project.glob("screenshot-*.png")))
            with (runs / "1-demo.log").open("a") as stream:
                print("last remote log", file=stream)
            wait(lambda: b"last remote log" in data)
            self.assertEqual(count, len(builds.read_text().splitlines()))
            (root / "allow-sim").touch()
            key(b"t")
            wait(lambda: simulated.played == [b"second version"] and b"log from the simulator" in data)
            before_return = len(supervisor.played)
            key(b"t")
            wait(lambda: len(supervisor.played) > before_return)
            with (runs / "1-demo.log").open("a") as stream:
                print("returned to TV", file=stream)
            wait(lambda: b"returned to TV" in data)
            self.assertEqual(len(tv.added), 1, "return to the same pinned TV without pairing it again")
            proc.send_signal(signal.SIGINT)
            self.assertEqual(proc.wait(timeout=8), 130)
            self.assertEqual(termios.tcgetattr(slave), before)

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

    def test_explicit_sim_does_not_probe_the_lan(self):
        cli = load_tool()
        with patch.object(cli, "load_consoles", return_value={"default": None, "consoles": {}}), \
                patch.object(cli, "discover", side_effect=AssertionError("unexpected LAN discovery")):
            target = cli.dev_target(argparse.Namespace(target="sim", console=None), argparse.Namespace(cfg={}))
            self.assertIsInstance(target, cli.Sim)


if __name__ == "__main__":
    if sys.argv[1:] == ["--drive"]:
        sys.exit(drive())
    unittest.main()
