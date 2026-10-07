#!/usr/bin/env python3
"""couchmix-dev (milestone 008, task 3), used as a game developer would.

Without Docker (Offline): the project file, the watched files, and the
agent that runs on the console, run here on the Mac against a fake
~/couchmix: putting carts, moving a save aside, stats from a .frames file,
memory from a scope or the resident set. And run and run --watch against
a fake supervisor (Cycle): a failed build touches nothing on the console,
--reset-save waits for a build that works, an edit saved during the first
build is built, a crash is said and the watch carries on.

Against the dev console (Sim), with a scratch project (scratch.py) whose
build packs its cart in Docker, and the screen read over VNC:
  - up shows the launcher's library; up again says it's up;
  - run builds and plays the cart;
  - run --watch: an edit is on screen, with the save's counter carried
    over, within 5 s plus the build's own time (timed, three edits); a
    failed build prints the error and leaves the game running; ^C leaves
    it running too; started on a broken build, it keeps watching; an
    unchanged cart isn't restarted;
  - run --reset-save starts from no save, and keeps the old one aside;
  - logs prints the game's log and follows it into the next run, and ^C
    leaves nothing running in the console;
  - stats reads fps, frame time and memory;
  - push lists a cart in the launcher at once, and push --launch plays it;
  - check runs the bench's malformed, hang and Home checks;
  - a watch carries on through down and up, and the game through both
    with its save.

Needs Docker and couchmix-dev-base (dev/Dockerfile says how to build it);
skips without them. up builds the dev image from this checkout, named
COUCHMIX_DEV_IMAGE (default couchmix-dev). From the repo root:

  python3 -m unittest discover -s dev/tests -v

The console is couchmix-dev-tooltest, with its own volume, on a free port;
both are removed after.
"""

import argparse
import importlib.machinery
import importlib.util
import hashlib
import io
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from unittest import mock

import scratch
from devconsole import REPO, have_image, free_port, rfb, docker
from test_console import is_library, is_probe

TOOL = os.path.join(REPO, "dev", "couchmix-dev")
IMAGE = os.environ.get("COUCHMIX_DEV_IMAGE", "couchmix-dev")


def load_tool():
    loader = importlib.machinery.SourceFileLoader("couchmix_dev", TOOL)
    spec = importlib.util.spec_from_loader("couchmix_dev", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cmdev = load_tool()


def agent_namespace():
    """The agent's functions, to call here."""
    ns = {"__name__": "agent"}
    exec(cmdev.AGENT, ns)
    return ns


class Here:
    """A target that is this Mac, with HOME somewhere else: the agent's
    ~/couchmix is a temp dir."""
    name = "here"

    def __init__(self, home):
        self.home = home

    def __str__(self):
        return "here"

    def python(self, script, *args):
        return ["env", f"HOME={self.home}", "COUCHMIX_SOCKET=" + os.path.join(self.home, "no.sock"),
                sys.executable, "-c", script, *args]


class Offline(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="couchmix-dev-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def tool(self, *args, cwd=None):
        return subprocess.run([sys.executable, TOOL, *args], cwd=cwd or self.dir, capture_output=True, text=True)

    def test_init_writes_the_project(self):
        d = os.path.join(self.dir, "My Game")
        os.makedirs(os.path.join(d, "src"))
        r = self.tool("init", "--build", "zig build", "--cart", "zig-out/game.wasc", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "zig build",
                                             "cart": "zig-out/game.wasc", "watch": ["src/**/*"]})
        r = self.tool("init", "--build", "make", cwd=d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--force", r.stderr)
        r = self.tool("init", "--cart", "game.wasc", "--target", "pi", "--pi", "me@pi.local", "--force", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "", "cart": "game.wasc",
                                             "watch": ["game.wasc"], "target": "pi", "pi": "me@pi.local"})

    def test_the_project_is_found_from_inside_it(self):
        scratch.make(self.dir, "123456")
        self.assertEqual(self.tool("init", "--build", "true", "--cart", "out/x.wasc").returncode, 0)
        p = cmdev.find_project(os.path.join(self.dir, "src"))
        self.assertEqual(p.dir, self.dir)
        self.assertEqual((p.name, p.console_cart, p.save), (os.path.basename(self.dir), p.name + ".wasc",
                                                            f"dev-{p.name}.sav"))
        self.assertIsNone(cmdev.find_project("/"))

    def test_the_watched_files_but_not_the_cart(self):
        scratch.make(self.dir, "123456")
        path = os.path.join(self.dir, "couchmix-dev.json")
        with open(path, "w") as f:
            json.dump({"build": "true", "cart": "out/x.wasc", "watch": ["**/*"]}, f)
        os.makedirs(os.path.join(self.dir, "out"))
        open(os.path.join(self.dir, "out", "x.wasc"), "w").close()
        p = cmdev.Project(path)
        a = p.scan()
        self.assertEqual(sorted(a), ["build.py", "couchmix-dev.json", "src/game.cfg"])
        time.sleep(0.01)
        scratch.set_color(self.dir, "654321")
        open(os.path.join(self.dir, "src", "new.txt"), "w").close()
        os.remove(os.path.join(self.dir, "build.py"))
        with open(os.path.join(self.dir, "out", "x.wasc"), "w") as f:
            f.write("rebuilt")
        self.assertEqual(cmdev.changed(a, p.scan()), ["build.py", "src/game.cfg", "src/new.txt"])
        self.assertNotIn("src/game.cfg", p.scan(skip={"src/game.cfg"}))

    def test_a_failed_build_says_why(self):
        scratch.make(self.dir, "123456")
        with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
            json.dump({"build": "echo half; echo broken >&2; exit 3", "cart": "x.wasc"}, f)
        ok, out, _ = cmdev.Project(os.path.join(self.dir, "couchmix-dev.json")).build()
        self.assertFalse(ok)
        self.assertEqual(out.split("\n")[:2], ["half", "broken"])
        self.assertIn("exit 3", out)
        with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
            json.dump({"build": "true", "cart": "x.wasc"}, f)
        ok, out, _ = cmdev.Project(os.path.join(self.dir, "couchmix-dev.json")).build()
        self.assertFalse(ok, "the build worked but made no cart")
        self.assertIn("made no x.wasc", out)

    def agent(self):
        a = cmdev.Agent(Here(self.dir))
        self.addCleanup(a.close)
        return a

    def test_the_agent_puts_carts_and_moves_saves_aside(self):
        a = self.agent()
        self.assertEqual(a.hello["home"], self.dir)
        data = os.urandom(3 << 20)
        a.put("carts/big.wasc", data)
        with open(os.path.join(self.dir, "couchmix", "carts", "big.wasc"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(a.op("ls", path="carts")["names"], ["big.wasc"])
        save = os.path.join(self.dir, "couchmix", "saves", "default", "dev-big.sav")
        os.makedirs(os.path.dirname(save))
        with open(save, "wb") as f:
            f.write(b"progress")
        r = a.op("aside", path="saves/default/dev-big.sav")
        self.assertEqual((r["moved"], r["to"]), (True, "saves/default/dev-big.sav.reset"))
        self.assertFalse(os.path.exists(save))
        with open(save + ".reset", "rb") as f:
            self.assertEqual(f.read(), b"progress")
        self.assertFalse(a.op("aside", path="saves/default/dev-big.sav")["moved"])
        a.op("rm", path="carts/big.wasc")
        self.assertEqual(a.op("ls", path="carts")["names"], [])
        with self.assertRaises(cmdev.Fail):
            a.put("../outside", b"x")

    def test_a_cart_is_sent_from_its_file_if_theres_room(self):
        # A big cart isn't read into memory, and one that wouldn't leave
        # the console's reserve free isn't sent at all.
        a = self.agent()
        src = os.path.join(self.dir, "game.wasc")
        data = os.urandom(9 << 20)
        with open(src, "wb") as f:
            f.write(data)
        a.put("carts/game.wasc", src=src)
        with open(os.path.join(self.dir, "couchmix", "carts", "game.wasc"), "rb") as f:
            self.assertEqual(f.read(), data)
        free = a.op("space", path="carts/game.wasc")
        self.assertEqual(free["there"], len(data))
        with self.assertRaisesRegex(cmdev.Fail, "not enough space on here: game.wasc is 9.4 MB"):
            a.put("carts/game.wasc", src=src, reserve=free["free"])
        self.assertEqual(a.op("ls", path="carts")["names"], ["game.wasc"])
        self.assertEqual(cmdev.file_digest(src), hashlib.sha256(data).hexdigest())

    def tmp_files(self):
        d = os.path.join(self.dir, "couchmix", "carts")
        return [n for n in os.listdir(d) if n.endswith(".couchmix-dev-tmp")] if os.path.isdir(d) else []

    def test_a_push_cut_short_leaves_no_temp_file(self):
        # ^C here, or a dropped ssh connection: the agent sees its input
        # end. The temp file used to stay, gigabytes for a big cart that
        # nothing removed or counted.
        p = subprocess.Popen(Here(self.dir).python(cmdev.AGENT), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdin.write(json.dumps({"op": "put", "id": 1, "path": "carts/big.wasc", "size": 10 << 20}).encode()
                      + b"\n" + os.urandom(3 << 20))
        p.stdin.close()
        reply = json.loads(p.stdout.readline())
        self.assertEqual(p.wait(10), 0)
        p.stdout.close()
        self.assertEqual((reply["ok"], reply["error"]), (False, "the cart was cut short"))
        self.assertEqual(self.tmp_files(), [])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "couchmix", "carts", "big.wasc")))

    def test_the_reserve_is_kept_as_it_writes(self):
        # Checked once up front, a push alongside a console download took
        # the card to 0 bytes free. The agent checks every 4 MiB, as the
        # downloads do, and stops short of the reserve.
        ns = agent_namespace()
        ns["CM"] = os.path.join(self.dir, "couchmix")
        frees = iter([300 << 20, 100 << 20])
        ns["free_at"] = lambda d: next(frees)
        data = os.urandom(12 << 20)
        end = json.dumps({"sha256": hashlib.sha256(data).hexdigest(), "keep": True}).encode() + b"\n"
        with self.assertRaisesRegex(ns["Desync"], "went under the 256 MiB it keeps"):
            ns["op_put"]({"path": "carts/g.wasc", "size": len(data), "reserve": 256 << 20},
                         io.BytesIO(data + end))
        self.assertEqual(self.tmp_files(), [])
        # With room all along it's put in, and says what it got.
        ns["free_at"] = lambda d: 1 << 40
        r = ns["op_put"]({"path": "carts/g.wasc", "size": len(data), "reserve": 256 << 20}, io.BytesIO(data + end))
        self.assertEqual(r, {"ok": True, "sha256": hashlib.sha256(data).hexdigest()})

    def sending(self, a, src, then):
        """A put of src during which then() runs, once the first MiB has
        gone (a builder writing the cart in place meanwhile)."""
        real, done = a.p.stdin.write, []

        def write(b):
            n = real(b)
            if len(b) == 1 << 20 and not done:
                done.append(1)
                then()
            return n
        a.p.stdin.write = write
        try:
            return a.put("carts/game.wasc", src=src)
        finally:
            if not a.p.stdin.closed:
                a.p.stdin.write = real

    def test_a_cart_that_shrinks_while_its_sent(self):
        # The agent was left counting bytes that would never come, and
        # read every later command as cart data: a watch timed out on
        # every cycle until couchmix-dev was restarted.
        a = self.agent()
        src = os.path.join(self.dir, "game.wasc")
        with open(src, "wb") as f:
            f.write(os.urandom(8 << 20))

        def shrink():
            with open(src, "wb") as f:
                f.write(os.urandom(3 << 20))
        with self.assertRaisesRegex(cmdev.Fail, "got shorter while it was sent"):
            self.sending(a, src, shrink)
        self.assertTrue(a.closed)
        a.ensure()
        self.assertEqual(a.op("ls", path="carts", timeout=5)["names"], [])
        self.assertEqual(self.tmp_files(), [])

    def test_a_cart_rewritten_while_its_sent_isnt_put_in(self):
        # The same size, other bytes: a torn cart. Not renamed in, and the
        # agent stays in step.
        a = self.agent()
        src = os.path.join(self.dir, "game.wasc")
        old = os.urandom(8 << 20)
        with open(src, "wb") as f:
            f.write(old)
        a.put("carts/game.wasc", src=src)

        def rewrite():
            with open(src, "r+b") as f:
                f.write(os.urandom(8 << 20))
            os.utime(src, ns=(time.time_ns(), time.time_ns() + 10**9))
        with self.assertRaisesRegex(cmdev.Fail, "changed while it was sent; nothing was replaced"):
            self.sending(a, src, rewrite)
        self.assertFalse(a.closed)
        with open(os.path.join(self.dir, "couchmix", "carts", "game.wasc"), "rb") as f:
            self.assertEqual(f.read(), old)
        self.assertEqual(self.tmp_files(), [])
        with open(src, "rb") as f:
            new = f.read()
        self.assertEqual(a.put("carts/game.wasc", src=src)["sha256"], hashlib.sha256(new).hexdigest())

    def test_no_supervisor_is_said(self):
        with self.assertRaisesRegex(cmdev.Fail, "no supervisor at"):
            self.agent().sup("status")

    def test_stats_from_the_newest_run(self):
        runs = os.path.join(self.dir, "couchmix", "results", "runs")
        os.makedirs(runs)
        now = time.monotonic()
        with open(os.path.join(runs, "000009-old.frames"), "w") as f:
            f.write("1 1\n")
        # The newest run: 60 fps for 3 s, one 50 ms frame, then the latest.
        ts = [now - 3.1 + i / 60 for i in range(180)]
        ts.append(ts[-1] + 0.05)
        with open(os.path.join(runs, "000010-game.frames"), "w") as f:
            f.writelines(f"{i} {int(t * 1e6)}\n" for i, t in enumerate(ts))
        a = self.agent()
        s = a.op("stats", window=5)
        self.assertEqual((s["run"], s["frames"]), ("000010-game.frames", 181))
        self.assertAlmostEqual(s["fps"], 180 / (179 / 60 + 0.05), delta=0.1)
        self.assertAlmostEqual(s["p50_ms"], 16.7, delta=0.2)
        self.assertAlmostEqual(s["max_ms"], 50.0, delta=0.2)
        self.assertLess(s["last_frame_age"], 1.0)
        # A window is the last so many seconds of frames.
        self.assertLess(a.op("stats", window=1)["frames"], 70)

    def test_memory_from_the_scope_or_the_resident_set(self):
        game_memory = agent_namespace()["game_memory"]
        proc, cg = os.path.join(self.dir, "proc"), os.path.join(self.dir, "cg")
        scope = "/user.slice/user-1000.slice/user@1000.service/app.slice/couchmix-game-77-3.scope"
        os.makedirs(os.path.join(proc, "42"))
        os.makedirs(cg + scope)
        for name, v in (("memory.current", "52428800\n"), ("memory.peak", "62914560\n"), ("memory.max", "1073741824\n")):
            with open(cg + scope + "/" + name, "w") as f:
                f.write(v)
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::" + scope + "\n")
        with open(os.path.join(proc, "42", "status"), "w") as f:
            f.write("Name:\twasmcart-run\nVmHWM:\t  300000 kB\nVmRSS:\t  200000 kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "scope", "current": 52428800, "peak": 62914560,
                                                     "max": 1073741824})
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::/\n")  # no scope: the sim's --no-scope
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 200000 * 1024,
                                                     "peak": 300000 * 1024})
        self.assertIsNone(game_memory(43, proc, cg))

    def test_the_runner_pin_is_the_pis(self):
        pin = cmdev.runner_pin()
        self.assertRegex(pin, r"^[0-9a-f]{40}$")
        with open(os.path.join(REPO, "spike", "pi", "setup.sh")) as f:
            self.assertIn(f"\nWASMCART_NATIVE_REV={pin}\n", f.read(), "up compares the sim's runner to this")

    def test_stats_lines(self):
        line = cmdev.stats_line
        self.assertEqual(line({"state": "idle"}, {}), "idle: no game running")
        self.assertEqual(line({"state": "paused", "cart": "g.wasc"}, {"window": 5.0, "fps": 0, "memory": None}),
                         "g.wasc paused: no frames in the last 5 s")
        self.assertEqual(
            line({"state": "running", "cart": "g.wasc"},
                 {"window": 5.0, "fps": 59.94, "p50_ms": 16.68, "p99_ms": 17.2, "max_ms": 18.0,
                  "memory": {"source": "scope", "current": 52428800, "peak": 62914560}}),
            "g.wasc running: 59.9 fps, frame time p50 16.7 ms, p99 17.2 ms, max 18.0 ms; "
            "memory 52.4 MB (scope, peak 62.9 MB)")


class FakeSupervisor:
    """Just enough of the supervisor's socket for couchmix-dev's cycle:
    status, launch and restart of dev carts (in front at once), quit,
    reset_failures and carts_changed. A game's quit or restart writes its
    save, as the runner does on SIGTERM, in .saves. .cmds is what it was
    asked, and .played the bytes of each cart it started. .profile is the
    active one's id in status, or None for a supervisor from before
    profiles, which says none (its saves are saves/default/)."""

    def __init__(self, home):
        self.carts = os.path.join(home, "couchmix", "carts")
        self.profile = None
        self.saves = os.path.join(home, "couchmix", "saves", "default")
        self.state, self.cart, self.runs = "idle", None, 0
        self.cmds, self.played, self.clients = [], [], []
        self.lock = threading.RLock()
        self.lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        # A relative path, bound from home: a temp dir's full path can be
        # longer than a Unix socket's path may be.
        cwd = os.getcwd()
        os.chdir(home)
        try:
            self.lsock.bind("sup.sock")
        finally:
            os.chdir(cwd)
        self.lsock.listen(4)
        threading.Thread(target=self.accept, daemon=True).start()

    def close(self):
        self.lsock.close()
        for c in self.clients:
            c.close()

    def accept(self):
        while True:
            try:
                c, _ = self.lsock.accept()
            except OSError:
                return
            self.clients.append(c)
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def send(self, c, msg):
        try:
            c.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            pass

    def broadcast(self, msg):
        for c in list(self.clients):
            self.send(c, msg)

    def set_state(self, state):
        self.state = state
        self.broadcast({"event": "state", "state": state, "cart": self.cart})

    def start(self):
        with open(os.path.join(self.carts, self.cart), "rb") as f:
            self.played.append(f.read())
        self.runs += 1
        self.set_state("launching")
        self.set_state("running")

    def end(self, restart):
        os.makedirs(self.saves, exist_ok=True)
        with open(os.path.join(self.saves, f"dev-{os.path.splitext(self.cart)[0]}.sav"), "wb") as f:
            f.write(b"saved by run %d" % self.runs)
        self.broadcast({"event": "terminated", "cart": self.cart, "reason": "quit", "restart": restart})

    def serve(self, c):
        try:
            for line in c.makefile("rb"):
                self.handle(c, json.loads(line))
        except (OSError, ValueError):
            pass  # closed

    def handle(self, c, msg):
        cmd = msg["cmd"]
        with self.lock:
            self.cmds.append(cmd)
            r, after = {"ok": True}, None
            if cmd == "status":
                r.update(state=self.state, cart=self.cart, pid=self.runs or None)
                if self.profile:
                    r["profile"] = self.profile
            elif cmd == "launch":
                if self.state != "idle":
                    r = {"ok": False, "error": "a game is already running"}
                elif not os.path.isfile(os.path.join(self.carts, msg["cart"])):
                    r = {"ok": False, "error": "no such cart"}
                else:
                    self.cart, after = msg["cart"], self.start
            elif cmd == "quit" and self.state in ("running", "paused"):
                after = self.quit
            elif cmd == "restart" and self.state in ("running", "paused"):
                after = self.restart
            elif cmd == "carts_changed":
                after = self.carts_changed
            elif cmd != "reset_failures":
                r = {"ok": False, "error": f"can't {cmd} now"}
            r["reply_to"] = cmd
            self.send(c, r)
            if after:
                after()

    def quit(self):
        self.end(False)
        self.cart = None
        self.set_state("idle")

    def restart(self):
        self.end(True)
        self.start()

    def carts_changed(self):
        self.broadcast({"event": "carts_changed"})

    def crash(self):
        with self.lock:
            self.broadcast({"event": "terminated", "cart": self.cart, "reason": "trap",
                            "detail": "unreachable", "restart": False})
            self.cart = None
            self.set_state("idle")


class HereWithSup(Here):
    """Here, with a FakeSupervisor's socket in home."""

    def python(self, script, *args):
        return ["sh", "-c", 'cd "$0" && exec "$@"', self.home, "env", f"HOME={self.home}",
                "COUCHMIX_SOCKET=sup.sock", sys.executable, "-c", script, *args]

    def ready(self):
        pass


class Cycle(unittest.TestCase):
    """run and run --watch against a FakeSupervisor, with a project whose
    build is a shell command: what reaches the console, and when."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="couchmix-dev-cycle-")
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(os.path.join(self.home, "couchmix", "carts"))
        self.sup = FakeSupervisor(self.home)
        self.addCleanup(self.sup.close)
        self.dir = os.path.join(self.home, "game [old]")  # a glob's [] in its path
        os.makedirs(os.path.join(self.dir, "src"))
        self.lines = []
        say = mock.patch.object(cmdev, "say", lambda msg, stream=None: self.lines.append(msg))
        say.start()
        self.addCleanup(say.stop)

    def project(self, build, src):
        """build fails unless src/x says good; it copies src/x to g.wasc."""
        self.write("src/x", src)
        with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
            json.dump({"name": "g", "build": build, "cart": "g.wasc", "watch": ["src/**/*"]}, f)
        return cmdev.Project(os.path.join(self.dir, "couchmix-dev.json"))

    def write(self, rel, text):
        with open(os.path.join(self.dir, rel), "w") as f:
            f.write(text)

    def agent(self):
        a = cmdev.Agent(HereWithSup(self.home))
        self.addCleanup(a.close)
        return a

    def save(self, suffix=""):
        try:
            with open(os.path.join(self.sup.saves, "dev-g.sav" + suffix), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def test_the_watched_files_are_found_in_a_directory_named_like_a_glob(self):
        p = self.project("true", "good")
        self.assertEqual(sorted(p.scan()), ["src/x"])

    def test_reset_save_waits_for_a_build_that_works(self):
        os.makedirs(self.sup.saves)
        with open(os.path.join(self.sup.saves, "dev-g.sav"), "wb") as f:
            f.write(b"progress")
        p = self.project("grep -q good src/x && cp src/x g.wasc", "bad")
        a = self.agent()
        ok, last, reset = cmdev.cycle(a, p, None, reset_save=True)
        self.assertEqual((ok, last, reset), (False, None, True))
        self.assertEqual(self.sup.cmds, [], "a failed build touches nothing on the console")
        self.assertEqual(self.save(), b"progress")
        self.write("src/x", "good")
        ok, last, reset = cmdev.cycle(a, p, last, reset)
        self.assertEqual((ok, last, reset), (True, hashlib.sha256(b"good").hexdigest(), False))
        self.assertEqual(self.save(".reset"), b"progress", "set aside, as asked, once the build worked")
        self.assertEqual(self.sup.played, [b"good"])
        self.assertIsNone(self.save(), "and the game started without it")

    def test_reset_save_is_the_active_profiles(self):
        default = os.path.join(self.home, "couchmix", "saves", "default", "dev-g.sav")
        os.makedirs(os.path.dirname(default))
        with open(default, "wb") as f:
            f.write(b"player 1's")
        self.sup.profile = "p0123abcd"
        self.sup.saves = os.path.join(self.home, "couchmix", "saves", self.sup.profile)
        os.makedirs(self.sup.saves)
        with open(os.path.join(self.sup.saves, "dev-g.sav"), "wb") as f:
            f.write(b"sam's")
        p = self.project("cp src/x g.wasc", "good")
        ok, last, reset = cmdev.cycle(self.agent(), p, None, reset_save=True)
        self.assertEqual((ok, reset), (True, False))
        self.assertEqual(self.save(".reset"), b"sam's")
        self.assertIn("the old save is saves/p0123abcd/dev-g.sav.reset now", self.lines)
        with open(default, "rb") as f:
            self.assertEqual(f.read(), b"player 1's", "another profile's save stays")

    def test_a_failed_build_leaves_the_game_alone(self):
        p = self.project("grep -q good src/x && cp src/x g.wasc", "good 1")
        a = self.agent()
        ok, last, _ = cmdev.cycle(a, p, None)
        self.assertTrue(ok)
        n = len(self.sup.cmds)
        self.write("src/x", "bad")
        self.assertEqual(cmdev.cycle(a, p, last), (False, last, False))
        self.assertEqual(self.sup.cmds[n:], [])
        self.assertEqual(self.sup.state, "running")
        self.write("src/x", "good 2")
        self.assertEqual(cmdev.cycle(a, p, last)[:2], (True, hashlib.sha256(b"good 2").hexdigest()))
        self.assertIn("restart", self.sup.cmds[n:])
        self.assertEqual(self.save(), b"saved by run 1", "the restart wrote the save first")
        self.assertEqual(self.sup.played, [b"good 1", b"good 2"])

    def test_no_build_and_no_cart_yet(self):
        p = self.project("", "good")
        ok, out, _ = p.build()
        self.assertFalse(ok)
        self.assertIn("there's no g.wasc", out)
        self.assertEqual(cmdev.cycle(None, p, None), (False, None, False))
        self.assertIn("there's no g.wasc", self.lines[-1])

    def watch(self, p):
        """couchmix-dev run --watch in a thread, until the test ends (as
        ^C would end it)."""
        args = argparse.Namespace(watch=True, reset_save=False, verbose=False)
        stop = threading.Event()
        report = cmdev.report

        def stoppable(*a):
            if stop.is_set():
                raise KeyboardInterrupt
            return report(*a)

        def run():
            try:
                cmdev.cmd_run(args, HereWithSup(self.home), p)
            except KeyboardInterrupt:
                pass
        patch = mock.patch.object(cmdev, "report", stoppable)
        patch.start()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(patch.stop)
        self.addCleanup(t.join, 10)
        self.addCleanup(stop.set)

    def wait_until(self, pred, timeout=10):
        deadline = time.monotonic() + timeout
        while not pred():
            self.assertLess(time.monotonic(), deadline, "\n".join(self.lines))
            time.sleep(0.05)

    def test_an_edit_saved_during_the_first_build_is_built(self):
        # The first build sees v1, and src/x changes before it ends, as if
        # saved meanwhile; the watch must build that too.
        p = self.project("cp src/x g.wasc && if [ ! -e .edited ]; then touch .edited; "
                         "echo 'good, edited' > src/x; fi", "good v1")
        self.watch(p)
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played, [b"good v1", b"good, edited\n"])

    def test_a_crash_is_said_and_the_watch_carries_on(self):
        p = self.project("cp src/x g.wasc", "v1")
        self.watch(p)
        self.wait_until(lambda: any(line.startswith("watching") for line in self.lines))
        self.sup.crash()
        self.wait_until(lambda: any(line.endswith("g.wasc ended: trap (unreachable)") for line in self.lines))
        self.write("src/x", "v2, fixed")
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played[-1], b"v2, fixed")
        self.assertEqual(self.sup.cmds[-1], "launch", "launched again: nothing was running")


class Ssh(unittest.TestCase):
    def test_a_tilde_in_couchmix_dev_ssh(self):
        with mock.patch.dict(os.environ, {"COUCHMIX_DEV_SSH": "-F '~/.ssh/couchmix config'"}):
            ssh = cmdev.Pi("pi").ssh()
        self.assertEqual(ssh[-2:], ["-F", os.path.expanduser("~/.ssh/couchmix config")])


# ─── against the dev console ──────────────────────────────────────────────


class Bg:
    """The tool running in the background, its output collected."""

    def __init__(self, args, cwd, env):
        self.p = subprocess.Popen([sys.executable, TOOL, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                  start_new_session=True)
        self.lines = []
        self.t = threading.Thread(target=self.read, daemon=True)
        self.t.start()

    def read(self):
        for line in self.p.stdout:
            self.lines.append(line.rstrip("\n"))

    def mark(self):
        return len(self.lines)

    def wait_for(self, pattern, since=0, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for line in self.lines[since:]:
                m = re.search(pattern, line)
                if m:
                    return m
            if self.p.poll() is not None and not self.t.is_alive():
                break
            time.sleep(0.02)
        raise AssertionError(f"no {pattern!r} in:\n" + "\n".join(self.lines))

    def interrupt(self):
        """^C, which a terminal sends to the whole group."""
        os.killpg(self.p.pid, signal.SIGINT)
        rc = self.p.wait(timeout=15)
        self.t.join(5)
        self.p.stdout.close()
        return rc


class ToolCase(unittest.TestCase):
    """Runs couchmix-dev in cls.dir (a project) with cls.env."""

    @classmethod
    def run_tool(cls, args, timeout=120):
        return subprocess.run([sys.executable, TOOL, *args], cwd=getattr(cls, "dir", None), env=cls.env,
                              capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)

    def tool(self, *args, timeout=120):
        r = self.run_tool(list(args), timeout)
        self.assertEqual(r.returncode, 0, f"couchmix-dev {' '.join(args)}:\n{r.stdout}{r.stderr}")
        return r.stdout

    def bg(self, *args):
        b = Bg(list(args), self.dir, self.env)
        self.addCleanup(lambda: b.p.poll() is None and b.interrupt())
        return b


def need_console(cls):
    ok = have_image("couchmix-dev-base")
    return unittest.skipUnless(ok, "needs Docker and the couchmix-dev-base image (see dev/Dockerfile)")(cls)


@need_console
class Sim(ToolCase):
    """One console and one project for the whole flow, in order."""
    name = "couchmix-dev-tooltest"
    COLORS = ["c05030", "30a050", "a030b0"]  # the edits; none black or white

    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.env = dict(os.environ, COUCHMIX_DEV_IMAGE=IMAGE, COUCHMIX_DEV_CONTAINER=cls.name,
                       COUCHMIX_DEV_VOLUME=cls.name + "-state", COUCHMIX_DEV_PORT=str(cls.port))
        cls.cleanup()
        cls.dir = tempfile.mkdtemp(prefix="couchmix-dev-scratch-")
        scratch.make(cls.dir, "3050c0")
        r = cls.run_tool(["init", "--name", "scratch", "--build", scratch.build_command(IMAGE),
                          "--cart", "out/scratch.wasc", "--watch", "src/**/*", "--watch", "build.py"])
        assert r.returncode == 0, r.stderr
        t = time.monotonic()
        r = cls.run_tool(["up", "--no-open"], timeout=900)
        assert r.returncode == 0, r.stdout + r.stderr
        cls.up_s = time.monotonic() - t
        cls.vnc = rfb.RFB(port=cls.port)

    @classmethod
    def tearDownClass(cls):
        cls.vnc.close()
        cls.cleanup()
        shutil.rmtree(cls.dir, ignore_errors=True)

    @classmethod
    def cleanup(cls):
        docker("rm", "-f", cls.name, check=False)
        docker("volume", "rm", "-f", cls.name + "-state", check=False)

    def sup(self, cmd, **kw):
        out = docker("exec", "-e", "XDG_RUNTIME_DIR=/tmp/xdg", self.name, "python3", "-c",
                     "import json, socket, sys\n"
                     "s = socket.socket(socket.AF_UNIX); s.connect('/tmp/xdg/couchmix.sock')\n"
                     "s.sendall((sys.argv[1] + '\\n').encode())\n"
                     "for l in s.makefile():\n"
                     "    m = json.loads(l)\n"
                     "    if m.get('reply_to') == json.loads(sys.argv[1])['cmd']: print(l); break\n",
                     json.dumps(dict(kw, cmd=cmd))).stdout
        return json.loads(out)

    def events(self):
        out = docker("exec", self.name, "cat", "/home/couch/couchmix/results/events.jsonl").stdout
        return [json.loads(l) for l in out.splitlines() if l.strip()]

    def scratch_on_screen(self, color, timeout=15):
        """The first frame with the game in this color on it."""
        want = scratch.rgb(color)
        f = self.vnc.wait(lambda f: scratch.color_of(f) == want and scratch.counter(f) is not None,
                          timeout=timeout, every=0.02)
        self.assertIsNotNone(f, f"{color} never on screen; it shows {scratch.color_of(self.vnc.last)}")
        return f

    def counter_now(self):
        return scratch.counter(self.vnc.frame())

    def test_1_up_shows_the_library(self):
        self.assertIsNotNone(self.vnc.wait(is_library, timeout=30), "the library isn't on screen")
        out = self.tool("up", "--no-open")
        self.assertIn("is up already", out)
        self.assertNotIn("pins", out, "the console's runner is the one the checkout pins")
        sys.stderr.write(f"\n  up (image build included): {self.up_s:.1f} s ")

    def test_2_run_builds_and_plays(self):
        out = self.tool("run")
        self.assertRegex(out, r"scratch\.wasc launched on the sim .*: built in [\d.]+ s, first frame [\d.]+ s later")
        f = self.scratch_on_screen("3050c0")
        time.sleep(0.5)
        self.assertGreater(self.counter_now(), scratch.counter(f), "the game is running")
        self.assertEqual(self.sup("status")["cart"], "scratch.wasc")

    def test_3_watch_puts_each_edit_on_screen_with_the_save(self):
        w = self.bg("run", "--watch")
        w.wait_for(r"watching src/\*\*/\*, build\.py \(2 files\)")
        times = []
        for i, color in enumerate(self.COLORS):
            time.sleep(1.0)
            before = self.counter_now()
            self.assertIsNotNone(before)
            m = w.mark()
            t0 = time.monotonic()
            scratch.set_color(self.dir, color)
            f = self.scratch_on_screen(color)
            seen = time.monotonic() - t0
            built = float(w.wait_for(r"restarted on the sim .*: built in ([\d.]+) s", m).group(1))
            times.append((seen, built))
            # The counter carried on from the save the restart wrote: a
            # fresh save would start it again from 0.
            self.assertGreaterEqual(scratch.counter(f), before, "the save didn't carry over")
            self.assertLess(seen - built, 5.0)
            if i == 0:
                self.failed_build_leaves_it_running(w, color)
        sys.stderr.write("\n  edit to screen, s (build): " + ", ".join(f"{s:.2f} ({b:.2f})" for s, b in times) + " ")
        rc = w.interrupt()
        self.assertEqual(rc, 130)
        self.assertIn("the game is still running", w.lines[-1])
        self.assertEqual(self.sup("status")["state"], "running")

    def failed_build_leaves_it_running(self, w, color):
        pid = self.sup("status")["pid"]
        m = w.mark()
        scratch.set_color(self.dir, "zz")
        w.wait_for(r"the build failed \([\d.]+ s\); the game keeps running", m)
        w.wait_for(r"color must be six hex digits \(rrggbb\), not 'zz'", m)
        a = self.counter_now()
        time.sleep(0.5)
        f = self.vnc.frame()
        self.assertEqual(scratch.color_of(f), scratch.rgb(color))
        self.assertGreater(scratch.counter(f), a)
        st = self.sup("status")
        self.assertEqual((st["state"], st["pid"]), ("running", pid))

    def test_3b_a_broken_start_keeps_watching_and_the_same_cart_carries_on(self):
        scratch.set_color(self.dir, "zz")
        w = self.bg("run", "--watch")
        w.wait_for(r"the build failed \([\d.]+ s\):")
        w.wait_for(r"watching")
        m = w.mark()
        scratch.set_color(self.dir, self.COLORS[-1])
        w.wait_for(r"scratch\.wasc restarted on the sim", m)
        self.scratch_on_screen(self.COLORS[-1])
        pid = self.sup("status")["pid"]
        m = w.mark()
        scratch.set_color(self.dir, self.COLORS[-1])  # saved again, unchanged
        w.wait_for(r"built in [\d.]+ s, the same cart, so the game carries on", m)
        self.assertEqual(self.sup("status")["pid"], pid)
        self.assertEqual(w.interrupt(), 130)

    def test_4_reset_save_starts_afresh(self):
        time.sleep(1.0)
        self.assertGreater(self.counter_now(), 120)
        out = self.tool("run", "--reset-save")
        self.assertIn("the old save is saves/default/dev-scratch.sav.reset now", out)
        self.assertLess(self.counter_now(), 100, "the game started from no save")
        ls = docker("exec", self.name, "ls", "/home/couch/couchmix/saves/default").stdout.split()
        self.assertIn("dev-scratch.sav.reset", ls)

    def test_5_logs(self):
        out = self.tool("logs", "--no-follow", "-n", "50")
        self.assertRegex(out, r"== \d+-scratch\.log")
        self.assertIn(f"scratch: color {self.COLORS[-1]}", out)
        # Followed into the next run.
        f = self.bg("logs", "-n", "0")
        f.wait_for(r"== \d+-scratch\.log")
        scratch.set_color(self.dir, "123456")
        self.tool("run")
        f.wait_for(r"wasmcart \[cart\]: scratch: color 123456")
        self.assertEqual(len([line for line in f.lines if line.startswith("== ")]), 2, f.lines)
        f.interrupt()
        time.sleep(0.5)
        ps = docker("exec", self.name, "ps", "-eo", "args").stdout
        self.assertNotIn("couchmix/results/runs", ps, "the follower outlived ^C")

    def test_6_stats(self):
        time.sleep(1.0)
        s = json.loads(self.tool("stats", "--once", "--json"))
        self.assertEqual((s["state"], s["cart"]), ("running", "scratch.wasc"))
        self.assertGreater(s["fps"], 20)
        self.assertGreater(s["p99_ms"], s["p50_ms"] * 0.9)
        self.assertEqual(s["memory"]["source"], "rss")  # the sim runs games without a scope
        self.assertGreater(s["memory"]["current"], 10 << 20)
        out = self.tool("stats", "--once")
        self.assertRegex(out, r"^scratch\.wasc running: [\d.]+ fps, frame time p50 [\d.]+ ms, p99 [\d.]+ ms")
        sys.stderr.write(f"\n  stats: {out.strip()} ")

    def test_7_push(self):
        before = len(self.events())
        out = self.tool("push", os.path.join(REPO, "spike", "carts", "out", "probe.wasc"))
        self.assertIn("pushed probe.wasc", out)
        # The launcher heard, and listed the carts again.
        deadline = time.monotonic() + 5
        while True:
            cmds = [e.get("cmd") for e in self.events()[before:] if e.get("kind") == "cmd"]
            if "carts_changed" in cmds and "list" in cmds[cmds.index("carts_changed"):]:
                break
            self.assertLess(time.monotonic(), deadline, cmds)
            time.sleep(0.1)
        self.assertEqual(self.sup("status")["cart"], "scratch.wasc", "push alone doesn't launch")
        out = self.tool("push", os.path.join(REPO, "spike", "carts", "out", "probe.wasc"), "--launch")
        self.assertRegex(out, r"probe\.wasc launched: first frame")
        self.assertIsNotNone(self.vnc.wait(is_probe, timeout=10))

    def test_7b_push_an_abi_3_cart(self):
        # Milestone 009: the console plays ABI 4 only. The v3 probe whose
        # manifest says so is refused before it runs; a copy whose manifest
        # doesn't say, by the runner. Either way push says why, and nothing
        # is left running.
        v3 = os.path.join(REPO, "spike", "tests", "fixtures", "probe-v3.wasc")
        d = tempfile.mkdtemp(prefix="couchmix-dev-v3-")
        self.addCleanup(shutil.rmtree, d, True)
        quiet = os.path.join(d, "probe-v3-noabi.wasc")
        with zipfile.ZipFile(v3) as src, zipfile.ZipFile(quiet, "w") as out:
            for item in src.infolist():
                data = src.read(item)
                if item.filename == "manifest.json":
                    manifest = json.loads(data)
                    del manifest["abi"]
                    data = json.dumps(manifest)
                out.writestr(item.filename, data)
        why = "abi_unsupported (built for wasmcart ABI 3; this console plays ABI 4)"
        try:
            for path, said in ((v3, "was refused"), (quiet, "ended before its first frame")):
                r = self.run_tool(["push", path, "--launch"])
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"{os.path.basename(path)} {said}: {why}", r.stderr)
                self.assertEqual(self.sup("status")["state"], "idle")
        finally:
            docker("exec", self.name, "rm", "-f", "/home/couch/couchmix/carts/probe-v3.wasc",
                   "/home/couch/couchmix/carts/probe-v3-noabi.wasc", check=False)
            # test_8 expects the probe running
            self.tool("push", os.path.join(REPO, "spike", "carts", "out", "probe.wasc"), "--launch")

    def test_8_check(self):
        r = self.run_tool(["check"], timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("malformed", "hang", "home_resume_coop"):
            self.assertRegex(r.stdout, rf"\| {name} \| PASS \|")
        self.assertIn("quitting probe.wasc first", r.stdout)
        carts = docker("exec", self.name, "ls", "/home/couch/couchmix/carts").stdout.split()
        self.assertEqual(carts, ["probe.wasc", "scratch.wasc"], "hang.wasc was taken away again")

    def test_8b_check_puts_the_pause_mode_back(self):
        self.assertEqual(self.sup("status")["pause_mode"], "coop")
        r = self.run_tool(["check", "--only", "home_resume_sigstop"], timeout=300)
        self.assertIn("home_resume_sigstop", r.stdout, r.stderr)
        self.assertEqual(self.sup("status")["pause_mode"], "coop", "the bench left it sigstop")

    def test_9_a_watch_outlives_down_and_up(self):
        w = self.bg("run", "--watch")
        w.wait_for(r"scratch\.wasc launched on the sim")
        f = self.scratch_on_screen("123456")
        time.sleep(1.0)
        before = self.counter_now()
        self.vnc.close()
        self.assertIn("down (a game that was running saved first", self.tool("down"))
        w.wait_for(r"lost (touch with the sim|the supervisor).*; still watching")
        self.tool("up", "--no-open")
        type(self).vnc = rfb.RFB(port=self.port)
        m = w.mark()
        scratch.set_color(self.dir, "3050c0")
        w.wait_for(r"scratch\.wasc launched on the sim", m)
        f = self.scratch_on_screen("3050c0")
        self.assertGreaterEqual(scratch.counter(f), before, "down saved it, and up kept it")
        self.assertEqual(w.interrupt(), 130)


FAKEPI_IMAGE = os.environ.get("COUCHMIX_DEV_FAKEPI_IMAGE", "couchmix-dev-fakepi")


@need_console
class FakePi(ToolCase):
    """--target pi against a container that plays the Pi over ssh
    (fakepi/Dockerfile): push --launch with the probe, run --watch, logs,
    stats and check, all through ssh. The ssh client gets its own config,
    key and known_hosts through COUCHMIX_DEV_SSH; ~/.ssh isn't touched."""
    name = "couchmix-dev-tooltest-pi"

    @classmethod
    def setUpClass(cls):
        cls.cleanup()
        cls.tmp = tempfile.mkdtemp(prefix="couchmix-dev-fakepi-")
        key = os.path.join(cls.tmp, "key")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "couchmix-dev-test", "-f", key],
                       check=True)
        cls.ssh_port, cls.port = free_port(), free_port()
        cfg = os.path.join(cls.tmp, "ssh_config")
        with open(cfg, "w") as f:
            f.write(f"Host fakepi\n  HostName 127.0.0.1\n  Port {cls.ssh_port}\n  User couch\n"
                    f"  IdentityFile {key}\n  IdentitiesOnly yes\n  UserKnownHostsFile {cls.tmp}/known_hosts\n"
                    "  GlobalKnownHostsFile /dev/null\n  StrictHostKeyChecking no\n  LogLevel ERROR\n")
        cls.env = dict(os.environ, COUCHMIX_DEV_SSH=f"-F {cfg}")
        if not have_image(IMAGE):
            cmdev.build_images(cmdev.Sim(image=IMAGE))
        docker("build", "-q", "-t", FAKEPI_IMAGE, "--build-arg", f"BASE={IMAGE}",
               os.path.join(REPO, "dev", "tests", "fakepi"), timeout=900)
        with open(key + ".pub") as f:
            pub = f.read().strip()
        docker("run", "-d", "--rm", "--name", cls.name, "-p", f"127.0.0.1:{cls.ssh_port}:22",
               "-p", f"127.0.0.1:{cls.port}:5900", "-e", f"FAKEPI_KEY={pub}",
               "-v", f"{cls.name}-state:/home/couch/couchmix", FAKEPI_IMAGE)
        deadline = time.monotonic() + 60
        while subprocess.run(["ssh", "-F", cfg, "fakepi", "test -S /run/user/$(id -u)/couchmix.sock"],
                             capture_output=True, stdin=subprocess.DEVNULL).returncode != 0:
            assert time.monotonic() < deadline, docker("logs", cls.name, check=False).stdout
            time.sleep(0.3)
        cls.vnc = rfb.RFB(port=cls.port)
        cls.dir = os.path.join(cls.tmp, "game")
        scratch.make(cls.dir, "3050c0")
        r = cls.run_tool(["init", "--name", "scratch", "--build", scratch.build_command(IMAGE),
                          "--cart", "out/scratch.wasc", "--watch", "src/**/*", "--target", "pi", "--pi", "fakepi"])
        assert r.returncode == 0, r.stderr

    @classmethod
    def tearDownClass(cls):
        cls.vnc.close()
        cls.cleanup()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def cleanup(cls):
        docker("rm", "-f", cls.name, check=False)
        docker("volume", "rm", "-f", cls.name + "-state", check=False)

    scratch_on_screen, counter_now = Sim.scratch_on_screen, Sim.counter_now

    def test_1_up_and_down(self):
        self.assertRegex(self.tool("up"), r"the Pi \(fakepi\) is up: idle")
        r = self.run_tool(["down"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("the Pi's console isn't stopped from here", r.stderr)

    def test_2_push_launch_the_probe(self):
        probe = os.path.join(REPO, "spike", "carts", "out", "probe.wasc")
        out = self.tool("push", probe, "--launch")
        self.assertIn(f"pushed probe.wasc ({os.path.getsize(probe)} bytes) to the Pi (fakepi)", out)
        self.assertRegex(out, r"probe\.wasc launched: first frame")
        self.assertIsNotNone(self.vnc.wait(is_probe, timeout=10))

    def test_3_run_watch(self):
        w = self.bg("run", "--watch")
        w.wait_for(r"scratch\.wasc launched on the Pi \(fakepi\)")
        w.wait_for(r"watching src/\*\*/\* \(1 files\)")
        self.scratch_on_screen("3050c0")
        time.sleep(1.0)
        before = self.counter_now()
        m = w.mark()
        t0 = time.monotonic()
        scratch.set_color(self.dir, "c05030")
        f = self.scratch_on_screen("c05030")
        seen = time.monotonic() - t0
        built = float(w.wait_for(r"restarted on the Pi \(fakepi\): built in ([\d.]+) s", m).group(1))
        self.assertGreaterEqual(scratch.counter(f), before, "the save didn't carry over")
        self.assertLess(seen - built, 5.0)
        sys.stderr.write(f"\n  over ssh, edit to screen: {seen:.2f} s (build {built:.2f}) ")
        self.assertEqual(w.interrupt(), 130)

    def test_4_logs(self):
        out = self.tool("logs", "--no-follow", "-n", "20")
        self.assertIn("scratch: color c05030", out)

    def test_5_stats(self):
        s = json.loads(self.tool("stats", "--once", "--json"))
        self.assertEqual((s["state"], s["cart"]), ("running", "scratch.wasc"))
        self.assertGreater(s["fps"], 20)
        self.assertGreater(s["memory"]["current"], 10 << 20)

    def test_6_check(self):
        r = self.run_tool(["check"], timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("malformed", "hang", "home_resume_coop"):
            self.assertRegex(r.stdout, rf"\| {name} \| PASS \|")


PI = os.environ.get("COUCHMIX_DEV_PI")


@unittest.skipUnless(PI, "COUCHMIX_DEV_PI=user@host checks couchmix-dev against a Pi")
class OnThePi(ToolCase):
    """Milestone 008's task 4, against a real Pi with the console deployed
    (spike/pi/deploy.sh), from a Mac with Docker (the scratch project
    builds in it). Nothing to see here, so the save's counter is read off
    the Pi instead of the screen. From the repo root:

      COUCHMIX_DEV_PI=couchmix@couchmix.local \\
        python3 -m unittest discover -s dev/tests -p test_tool.py -k OnThePi -v

    It plays the probe, then the scratch game, quits it, and takes its
    cart and saves away again. COUCHMIX_DEV_SSH passes ssh options;
    COUCHMIX_DEV_PI_NO_SCOPE=1 is for a Pi stand-in without systemd."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="couchmix-dev-pi-")
        cls.dir = os.path.join(cls.tmp, "game")
        scratch.make(cls.dir, "3050c0")
        if not have_image(IMAGE):
            cmdev.build_images(cmdev.Sim(image=IMAGE))
        cls.env = dict(os.environ)
        r = cls.run_tool(["init", "--name", "scratch", "--build", scratch.build_command(IMAGE),
                          "--cart", "out/scratch.wasc", "--watch", "src/**/*", "--target", "pi", "--pi", PI])
        assert r.returncode == 0, r.stderr

    @classmethod
    def tearDownClass(cls):
        agent = cmdev.Agent(cmdev.Pi(PI))
        try:
            if agent.sup("status").get("state") != "idle":
                cmdev.stop_game(agent)
            for path in ("carts/scratch.wasc", "saves/default/dev-scratch.sav",
                         "saves/default/dev-scratch.sav.reset"):
                agent.op("rm", path=path)
            agent.sup("carts_changed")
        finally:
            agent.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def counter(self):
        """The scratch game's counter in its save on the Pi."""
        r = subprocess.run(cmdev.Pi(PI).ssh() + [PI, "cat couchmix/saves/default/dev-scratch.sav"],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(len(r.stdout), 8, r.stderr)
        magic, n = struct.unpack("<II", r.stdout)
        self.assertEqual(magic, 0x5C7A7C40)
        return n

    def test_1_push_launch_and_stats(self):
        out = self.tool("push", os.path.join(REPO, "spike", "carts", "out", "probe.wasc"), "--launch")
        self.assertRegex(out, r"probe\.wasc (launched|restarted): first frame")
        time.sleep(4.0)
        s = json.loads(self.tool("stats", "--once", "--json"))
        sys.stderr.write(f"\n  probe on the Pi: {s} ")
        self.assertEqual((s["state"], s["cart"]), ("running", "probe.wasc"))
        self.assertGreater(s["fps"], 20)
        self.assertEqual(s["memory"]["source"], "rss" if os.environ.get("COUCHMIX_DEV_PI_NO_SCOPE") else "scope")

    def test_2_run_watch_keeps_the_save(self):
        w = self.bg("run", "--watch", "--reset-save")
        w.wait_for(r"scratch\.wasc launched on the Pi")
        w.wait_for(r"watching")
        time.sleep(3.0)
        m = w.mark()
        scratch.set_color(self.dir, "c05030")
        line = w.wait_for(r"restarted on the Pi .*: built in ([\d.]+) s, first frame ([\d.]+) s later, "
                          r"([\d.]+) s after the change", m)
        built, after = float(line.group(1)), float(line.group(3))
        sys.stderr.write(f"\n  on the Pi, edit to first frame: {after:.2f} s (build {built:.2f}) ")
        self.assertLess(after - built, 5.0)
        written = self.counter()  # by the restart, as the old build quit
        self.assertGreater(written, 60, "three seconds of frames")
        time.sleep(3.0)
        self.assertEqual(w.interrupt(), 130)
        agent = cmdev.Agent(cmdev.Pi(PI))
        try:
            cmdev.stop_game(agent)  # it saves
        finally:
            agent.close()
        # Carried over: the new build counted on from where the old one
        # stopped, not from zero.
        self.assertGreater(self.counter(), written + 60)

    def test_3_logs(self):
        self.assertIn("scratch: color c05030", self.tool("logs", "--no-follow", "-n", "30"))

    def test_4_check(self):
        r = self.run_tool(["check"], timeout=300)
        sys.stderr.write("\n" + r.stdout)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
