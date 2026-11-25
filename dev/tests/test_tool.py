#!/usr/bin/env python3
"""couchmix-dev (milestone 008, task 3), used as a game developer would.

Without Docker (Offline): the project file, the watched files, and the
agent that runs on the console, run here on the Mac against a fake
~/couchmix: putting carts, moving a save aside, stats from a .frames file,
memory from a scope or the resident set. And run and run --watch against
a fake supervisor (Cycle): a failed build touches nothing on the console,
--reset-save waits for a build that works, an edit saved during the first
build is built, a crash is said and the watch carries on.

Packing a tree (Offline and Cycle): a cart that's a directory is packed
into a .cmx before each copy, the same bytes for the same tree, and one
the console would refuse (a symlink, a program for another machine or
statically linked) isn't sent; push packs a directory too.

Against the dev console (Sim), with a scratch project (scratch.py) whose
build compiles its game in Docker into a tree, and the screen read over
VNC:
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
    a cart for a newer format, or whose program needs a library the
    console doesn't have, is refused and push says why;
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
import stat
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
from devconsole import JAIL_OPTS, REPO, have_image, free_port, rfb, docker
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


def elf(machine=183, interp=True, needed=("libSDL2-2.0.so.0", "libc.so.6"), align=0x10000):
    """A program's ELF header, program headers and dynamic section, as
    console/runner/manifest.py reads them: enough for pack.py's checks, not
    to run. 183 is aarch64, 62 x86-64; no interp is a static program."""
    interp_s = b"/lib/ld-linux-aarch64.so.1\0"
    strtab = b"\0" + b"".join(n.encode() + b"\0" for n in needed)
    offs = [strtab.index(b"\0" + n.encode() + b"\0") + 1 for n in needed]
    nph = 3 if interp else 2
    interp_off = 64 + nph * 56
    str_off = interp_off + len(interp_s)
    dyn = b"".join(struct.pack("<qQ", 1, o) for o in offs)  # DT_NEEDED
    dyn += struct.pack("<qQ", 5, str_off) + struct.pack("<qQ", 10, len(strtab)) + struct.pack("<qQ", 0, 0)
    dyn_off = str_off + len(strtab)
    size = dyn_off + len(dyn)
    head = b"\x7fELF" + bytes([2, 1, 1]) + bytes(9)
    head += struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, nph, 0, 0, 0)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, size, size, align)  # PT_LOAD: the whole file
    if interp:
        ph += struct.pack("<IIQQQQQQ", 3, 4, interp_off, interp_off, 0, len(interp_s), len(interp_s), 1)
    ph += struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off, 0, len(dyn), len(dyn), 8)
    return head + ph + interp_s + strtab + dyn


def make_tree(d, program=None, manifest=None, files=()):
    """A cart's tree in d: manifest.json, bin/game (an executable) and
    files, [(relative path, bytes)]."""
    os.makedirs(os.path.join(d, "bin"), exist_ok=True)
    with open(os.path.join(d, "manifest.json"), "w") as f:
        json.dump(manifest or {"couchmix": 1, "name": "Tree Game", "exec": ["bin/game"]}, f)
    prog = os.path.join(d, "bin", "game")
    with open(prog, "wb") as f:
        f.write(elf() if program is None else program)
    os.chmod(prog, 0o755)
    for rel, data in files:
        os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
        with open(os.path.join(d, rel), "wb") as f:
            f.write(data)
    return d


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

    def test_the_test_consoles_get_the_jails_options(self):
        # devconsole's containers start games too, so they need what
        # couchmix-dev up gives its container for bwrap's jail.
        self.assertEqual(JAIL_OPTS, cmdev.JAIL_OPTS)

    def test_init_writes_the_project(self):
        d = os.path.join(self.dir, "My Game")
        os.makedirs(os.path.join(d, "src"))
        r = self.tool("init", "--build", "make", "--cart", "out/game", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "make",
                                             "cart": "out/game", "watch": ["src/**/*"]})
        self.assertIn("run packs it into My-Game.cmx each time", r.stdout)
        r = self.tool("init", "--build", "make", cwd=d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--force", r.stderr)
        r = self.tool("init", "--cart", "game.cmx", "--target", "console", "--console", "me@pi.local", "--force", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "", "cart": "game.cmx",
                                             "watch": ["game.cmx"], "target": "console", "console": "me@pi.local"})
        # Built elsewhere, a tree: every file in it is watched.
        r = self.tool("init", "--cart", "cart/", "--force", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "", "cart": "cart/",
                                             "watch": ["cart/**/*"]})
        self.assertEqual(scratch.config(d)["cart"], "cart/")
        # A file that isn't a .cmx is neither.
        open(os.path.join(d, "game.zip"), "w").close()
        r = self.tool("init", "--cart", "game.zip", "--force", cwd=d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("game.zip is a file but not a .cmx", r.stderr)

    def test_the_project_is_found_from_inside_it(self):
        scratch.make(self.dir, "123456")
        self.assertEqual(self.tool("init", "--build", "true", "--cart", "out/x.cmx").returncode, 0)
        p = cmdev.find_project(os.path.join(self.dir, "src"))
        self.assertEqual(p.dir, self.dir)
        self.assertEqual((p.name, p.console_cart, p.save, p.tree),
                         (os.path.basename(self.dir), p.name + ".cmx", f"dev-{p.name}", False))
        self.assertIsNone(cmdev.find_project("/"))

    def test_the_watched_files_but_not_the_cart(self):
        scratch.make(self.dir, "123456")
        path = os.path.join(self.dir, "couchmix-dev.json")
        with open(path, "w") as f:
            json.dump({"build": "true", "cart": "out/x.cmx", "watch": ["**/*"]}, f)
        os.makedirs(os.path.join(self.dir, "out"))
        open(os.path.join(self.dir, "out", "x.cmx"), "w").close()
        p = cmdev.Project(path)
        a = p.scan()
        self.assertEqual(sorted(a), ["build.py", "couchmix-dev.json", "src/game.cfg"])
        time.sleep(0.01)
        scratch.set_color(self.dir, "654321")
        open(os.path.join(self.dir, "src", "new.txt"), "w").close()
        os.remove(os.path.join(self.dir, "build.py"))
        with open(os.path.join(self.dir, "out", "x.cmx"), "w") as f:
            f.write("rebuilt")
        self.assertEqual(cmdev.changed(a, p.scan()), ["build.py", "src/game.cfg", "src/new.txt"])
        self.assertNotIn("src/game.cfg", p.scan(skip={"src/game.cfg"}))

    def test_a_trees_program_isnt_watched_but_the_rest_of_it_is(self):
        # The build writes the program; the manifest and the assets are
        # the developer's, and an edit to one is a change.
        make_tree(os.path.join(self.dir, "cart"), files=[("assets/level.txt", b"1")])
        path = os.path.join(self.dir, "couchmix-dev.json")
        with open(path, "w") as f:
            json.dump({"build": "true", "cart": "cart", "watch": ["cart/**/*"]}, f)
        p = cmdev.Project(path)
        self.assertTrue(p.tree)
        self.assertEqual(sorted(p.scan()), ["cart/assets/level.txt", "cart/manifest.json"])
        # Built elsewhere, the program is a change too.
        with open(path, "w") as f:
            json.dump({"cart": "cart"}, f)
        p = cmdev.Project(path)
        self.assertEqual(p.watch, ["cart/**/*"])
        self.assertEqual(sorted(p.scan()), ["cart/assets/level.txt", "cart/bin/game", "cart/manifest.json"])

    def test_a_failed_build_says_why(self):
        scratch.make(self.dir, "123456")
        with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
            json.dump({"build": "echo half; echo broken >&2; exit 3", "cart": "x.cmx"}, f)
        ok, out, _ = cmdev.Project(os.path.join(self.dir, "couchmix-dev.json")).build()
        self.assertFalse(ok)
        self.assertEqual(out.split("\n")[:2], ["half", "broken"])
        self.assertIn("exit 3", out)
        for cart in ("x.cmx", "out/x"):
            with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
                json.dump({"build": "true", "cart": cart}, f)
            ok, out, _ = cmdev.Project(os.path.join(self.dir, "couchmix-dev.json")).build()
            self.assertFalse(ok, "the build worked but made no cart")
            self.assertIn(f"made no {cart}", out)

    def test_a_tree_is_packed_the_same_each_time(self):
        tree = make_tree(os.path.join(self.dir, "cart"), files=[("assets/a.txt", b"a" * 1000)])
        out, tmp = cmdev.pack_tree(tree, "g.cmx")
        self.addCleanup(shutil.rmtree, tmp, True)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.namelist(), ["assets/a.txt", "bin/game", "manifest.json"])
            self.assertEqual(stat.S_IMODE(z.getinfo("bin/game").external_attr >> 16), 0o755)
            self.assertEqual(z.read("bin/game"), elf())
        time.sleep(0.01)
        os.utime(os.path.join(tree, "bin", "game"))  # rebuilt, the same bytes
        again, tmp2 = cmdev.pack_tree(tree, "g.cmx")
        self.addCleanup(shutil.rmtree, tmp2, True)
        self.assertEqual(cmdev.file_digest(again), cmdev.file_digest(out))

    def test_a_tree_the_console_would_refuse_isnt_packed(self):
        cases = [("static", dict(program=elf(interp=False)), "static_binary"),
                 ("x86", dict(program=elf(machine=62)), "bad_elf"),
                 ("4k-page", dict(program=elf(align=0x1000)), "bad_elf"),
                 ("newer", dict(manifest={"couchmix": 2, "exec": ["bin/game"]}), "format_unsupported"),
                 ("no-program", dict(manifest={"couchmix": 1, "exec": ["bin/nothere"]}), "bad_exec")]
        for name, kw, reason in cases:
            tree = make_tree(os.path.join(self.dir, name), **kw)
            with self.assertRaisesRegex(cmdev.Fail, rf"^can't pack {name}: {reason} \(.+\)$"):
                cmdev.pack_tree(tree, "g.cmx", name)
        tree = make_tree(os.path.join(self.dir, "linked"))
        os.symlink("/etc/passwd", os.path.join(tree, "passwd"))
        with self.assertRaisesRegex(cmdev.Fail, r"can't pack linked: bad_tree \(passwd is a symlink\)"):
            cmdev.pack_tree(tree, "g.cmx", "linked")
        with self.assertRaisesRegex(cmdev.Fail, "can't pack empty: manifest_damaged"):
            os.makedirs(os.path.join(self.dir, "empty"))
            cmdev.pack_tree(os.path.join(self.dir, "empty"), "g.cmx", "empty")

    def test_a_tree_that_loads_graphics_at_runtime_is_packed(self):
        program = elf(needed=("libc.so.6",))
        tree = make_tree(os.path.join(self.dir, "runtime-graphics"), program=program)
        out, tmp = cmdev.pack_tree(tree, "g.cmx")
        self.addCleanup(shutil.rmtree, tmp, True)
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.read("bin/game"), program)

    def agent(self):
        a = cmdev.Agent(Here(self.dir))
        self.addCleanup(a.close)
        return a

    def test_the_agent_puts_carts_and_moves_saves_aside(self):
        a = self.agent()
        self.assertEqual(a.hello["home"], self.dir)
        data = os.urandom(3 << 20)
        a.put("carts/big.cmx", data)
        with open(os.path.join(self.dir, "couchmix", "carts", "big.cmx"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(a.op("ls", path="carts")["names"], ["big.cmx"])
        # A game's saves are a directory of its own files.
        save = os.path.join(self.dir, "couchmix", "saves", "default", "dev-big")

        def write(text):
            os.makedirs(os.path.join(save, "slots"))
            with open(os.path.join(save, "slots", "1"), "w") as f:
                f.write(text)
        write("progress")
        r = a.op("aside", path="saves/default/dev-big")
        self.assertEqual((r["moved"], r["to"]), (True, "saves/default/dev-big.reset"))
        self.assertFalse(os.path.exists(save))
        with open(os.path.join(save + ".reset", "slots", "1")) as f:
            self.assertEqual(f.read(), "progress")
        self.assertFalse(a.op("aside", path="saves/default/dev-big")["moved"])
        # Again: the one kept before goes.
        write("more")
        a.op("aside", path="saves/default/dev-big")
        self.assertEqual(os.listdir(save + ".reset"), ["slots"])
        with open(os.path.join(save + ".reset", "slots", "1")) as f:
            self.assertEqual(f.read(), "more")
        a.op("rm", path="saves/default/dev-big.reset")
        self.assertEqual(os.listdir(os.path.dirname(save)), [])
        a.op("rm", path="carts/big.cmx")
        a.op("rm", path="carts/not-there.cmx")
        self.assertEqual(a.op("ls", path="carts")["names"], [])
        with self.assertRaises(cmdev.Fail):
            a.put("../outside", b"x")

    def test_a_cart_is_sent_from_its_file_if_theres_room(self):
        # A big cart isn't read into memory, and one that wouldn't leave
        # the console's reserve free isn't sent at all.
        a = self.agent()
        src = os.path.join(self.dir, "game.cmx")
        data = os.urandom(9 << 20)
        with open(src, "wb") as f:
            f.write(data)
        a.put("carts/game.cmx", src=src)
        with open(os.path.join(self.dir, "couchmix", "carts", "game.cmx"), "rb") as f:
            self.assertEqual(f.read(), data)
        free = a.op("space", path="carts/game.cmx")
        self.assertEqual(free["there"], len(data))
        with self.assertRaisesRegex(cmdev.Fail, "not enough space on here: game.cmx is 9.4 MB"):
            a.put("carts/game.cmx", src=src, reserve=free["free"])
        self.assertEqual(a.op("ls", path="carts")["names"], ["game.cmx"])
        self.assertEqual(cmdev.file_digest(src), hashlib.sha256(data).hexdigest())

    def tmp_files(self):
        d = os.path.join(self.dir, "couchmix", "carts")
        return [n for n in os.listdir(d) if n.endswith(".couchmix-dev-tmp")] if os.path.isdir(d) else []

    def test_a_push_cut_short_leaves_no_temp_file(self):
        # ^C here, or a dropped ssh connection: the agent sees its input
        # end. The temp file used to stay, gigabytes for a big cart that
        # nothing removed or counted.
        p = subprocess.Popen(Here(self.dir).python(cmdev.AGENT), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdin.write(json.dumps({"op": "put", "id": 1, "path": "carts/big.cmx", "size": 10 << 20}).encode()
                      + b"\n" + os.urandom(3 << 20))
        p.stdin.close()
        reply = json.loads(p.stdout.readline())
        self.assertEqual(p.wait(10), 0)
        p.stdout.close()
        self.assertEqual((reply["ok"], reply["error"]), (False, "the cart was cut short"))
        self.assertEqual(self.tmp_files(), [])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "couchmix", "carts", "big.cmx")))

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
            ns["op_put"]({"path": "carts/g.cmx", "size": len(data), "reserve": 256 << 20},
                         io.BytesIO(data + end))
        self.assertEqual(self.tmp_files(), [])
        # With room all along it's put in, and says what it got.
        ns["free_at"] = lambda d: 1 << 40
        r = ns["op_put"]({"path": "carts/g.cmx", "size": len(data), "reserve": 256 << 20}, io.BytesIO(data + end))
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
            return a.put("carts/game.cmx", src=src)
        finally:
            if not a.p.stdin.closed:
                a.p.stdin.write = real

    def test_a_cart_that_shrinks_while_its_sent(self):
        # The agent was left counting bytes that would never come, and
        # read every later command as cart data: a watch timed out on
        # every cycle until couchmix-dev was restarted.
        a = self.agent()
        src = os.path.join(self.dir, "game.cmx")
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
        src = os.path.join(self.dir, "game.cmx")
        old = os.urandom(8 << 20)
        with open(src, "wb") as f:
            f.write(old)
        a.put("carts/game.cmx", src=src)

        def rewrite():
            with open(src, "r+b") as f:
                f.write(os.urandom(8 << 20))
            os.utime(src, ns=(time.time_ns(), time.time_ns() + 10**9))
        with self.assertRaisesRegex(cmdev.Fail, "changed while it was sent; nothing was replaced"):
            self.sending(a, src, rewrite)
        self.assertFalse(a.closed)
        with open(os.path.join(self.dir, "couchmix", "carts", "game.cmx"), "rb") as f:
            self.assertEqual(f.read(), old)
        self.assertEqual(self.tmp_files(), [])
        with open(src, "rb") as f:
            new = f.read()
        self.assertEqual(a.put("carts/game.cmx", src=src)["sha256"], hashlib.sha256(new).hexdigest())

    def test_no_supervisor_is_said(self):
        with self.assertRaisesRegex(cmdev.Fail, "no supervisor at"):
            self.agent().sup("status")

    def test_stats_from_the_newest_run(self):
        # Called here, at a set time. The Mac's python3 (3.9) starts each
        # process's time.monotonic() at its first call, so an agent in a
        # process of its own doesn't read this one's clock. On the console
        # its time.monotonic() is CLOCK_MONOTONIC, the frames' clock.
        ns = agent_namespace()
        ns["CM"] = os.path.join(self.dir, "couchmix")
        now = 1000.0
        ns["time"] = mock.Mock(monotonic=lambda: now)
        ns["screen_now"] = lambda: None
        runs = os.path.join(ns["CM"], "results", "runs")
        os.makedirs(runs)
        with open(os.path.join(runs, "000009-old.frames"), "w") as f:
            f.write("1 1\n")
        # The newest run: 60 fps for 3 s, one 50 ms frame, then the latest.
        ts = [now - 3.1 + i / 60 for i in range(180)]
        ts.append(ts[-1] + 0.05)
        with open(os.path.join(runs, "000010-game.frames"), "w") as f:
            f.writelines(f"{i} {int(t * 1e6)}\n" for i, t in enumerate(ts))
        s = ns["op_stats"]({"window": 5})
        self.assertEqual((s["run"], s["frames"]), ("000010-game.frames", 181))
        self.assertAlmostEqual(s["fps"], 180 / (179 / 60 + 0.05), delta=0.1)
        self.assertAlmostEqual(s["p50_ms"], 16.7, delta=0.2)
        self.assertAlmostEqual(s["max_ms"], 50.0, delta=0.2)
        self.assertLess(s["last_frame_age"], 1.0)
        # A window is the last so many seconds of frames.
        self.assertLess(ns["op_stats"]({"window": 1})["frames"], 70)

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
            f.write("Name:\tgame\nVmHWM:\t  300000 kB\nVmRSS:\t  200000 kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "scope", "current": 52428800, "peak": 62914560,
                                                     "max": 1073741824})
        with open(os.path.join(proc, "42", "cgroup"), "w") as f:
            f.write("0::/\n")  # no scope: the sim's --no-scope
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 200000 * 1024,
                                                     "peak": 300000 * 1024})
        # 42 is the jail (bwrap), and the game is under it: theirs together.
        for pid, ppid, rss in ((42, 1, 2000), (50, 42, 1000), (77, 50, 120000), (90, 1, 5)):
            os.makedirs(os.path.join(proc, str(pid)), exist_ok=True)
            with open(os.path.join(proc, str(pid), "stat"), "w") as f:
                f.write(f"{pid} (a (b) c) S {ppid} 1 1 0\n")
            with open(os.path.join(proc, str(pid), "status"), "w") as f:
                f.write(f"Name:\tx\nVmHWM:\t  {rss * 2} kB\nVmRSS:\t  {rss} kB\n")
        self.assertEqual(game_memory(42, proc, cg), {"source": "rss", "current": 123000 * 1024,
                                                     "peak": 246000 * 1024})
        self.assertIsNone(game_memory(43, proc, cg))

    def test_the_base_images_build_from_their_contexts(self):
        # What up builds them with: every file their Dockerfiles copy is in
        # the context (console/sim's copies the shim's source from runner/,
        # so its context is console/).
        for name, dockerfile, context, _ in cmdev.BASE_IMAGES:
            with open(os.path.join(REPO, dockerfile)) as f:
                copies = re.findall(r"^COPY\s+(.+)\s+\S+$", f.read(), re.M)
            self.assertTrue(copies, dockerfile)
            for src in " ".join(copies).split():
                self.assertTrue(os.path.exists(os.path.join(REPO, context, src)), f"{name}: no {src} in {context}")

    def test_the_hint_to_rebuild_the_base_images(self):
        """What up says when the sim image is from before the jail: it
        unpacked BASE_IMAGES' four fields as three, and up died there."""
        hint = cmdev.rebuild_bases()
        self.assertEqual(hint.count("docker build -t "), len(cmdev.BASE_IMAGES))
        self.assertIn(f"--build-arg BASE={cmdev.SIM_IMAGE} launcher", hint)

    def test_stats_lines(self):
        line = cmdev.stats_line
        self.assertEqual(line({"state": "idle"}, {}), "idle: no game running")
        self.assertEqual(line({"state": "paused", "cart": "g.cmx"}, {"window": 5.0, "fps": 0, "memory": None}),
                         "g.cmx paused: no frames in the last 5 s")
        self.assertEqual(
            line({"state": "running", "cart": "g.cmx"},
                 {"window": 5.0, "fps": 59.94, "p50_ms": 16.68, "p99_ms": 17.2, "max_ms": 18.0,
                  "memory": {"source": "scope", "current": 52428800, "peak": 62914560}}),
            "g.cmx running: 59.9 fps, frame time p50 16.7 ms, p99 17.2 ms, max 18.0 ms; "
            "memory 52.4 MB (scope, peak 62.9 MB)")
        # The size the game draws at, and the screen labwc scales it up to.
        st = {"state": "running", "cart": "g.cmx", "drawn": [1920, 1080]}
        s = {"window": 5.0, "fps": 60.0, "p50_ms": 16.7, "p99_ms": 17.0, "max_ms": 18.0, "memory": None}
        self.assertTrue(line(st, {**s, "screen": {"mode": "3840x2160", "scale": 2.0}}).endswith(
            "; drawn at 1920x1080 on a 3840x2160 screen at scale 2"))
        self.assertTrue(line(st, {**s, "screen": {"mode": "1920x1080", "scale": 1.0}}).endswith(
            "max 18.0 ms; drawn at 1920x1080"))
        self.assertTrue(line(st, {**s, "screen": None}).endswith("max 18.0 ms; drawn at 1920x1080"))

    def test_the_screen_from_couchmix_system(self):
        """What couchmix-system says of the first output as a client
        connects; None with no couchmix-system."""
        screen_now = agent_namespace()["screen_now"]
        path = os.path.join(self.dir, "system.sock")
        self.assertIsNone(screen_now(path, timeout=0.5))
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(1)
        self.addCleanup(srv.close)
        state = {"event": "system", "display": {"outputs": [
            {"name": "HDMI-A-1", "mode": {"id": "3840x2160@60000", "width": 3840, "height": 2160}, "scale": 2.0}]}}

        def serve():
            c, _ = srv.accept()
            c.sendall(b'{"event": "other"}\n' + json.dumps(state).encode() + b"\n")
            time.sleep(0.5)
            c.close()
        t = threading.Thread(target=serve)
        t.start()
        self.assertEqual(screen_now(path), {"mode": "3840x2160", "scale": 2.0})
        t.join()


class FakeSupervisor:
    """Just enough of the supervisor's socket for couchmix-dev's cycle:
    status, launch of dev carts (in front at once), quit, reset_failures,
    prepare_dev_cart and carts_changed. A game's quit writes its save, as
    a game does on SIGTERM: the file counter in its directory,
    dev-<name>, in .saves. .cmds is what it was
    asked, and .played the bytes of each cart it started. .profile is the
    active one's id in status, or None for a supervisor from before
    profiles, which says none (its saves are saves/default/)."""

    def __init__(self, home):
        self.carts = os.path.join(home, "couchmix", "carts")
        self.profile = None
        self.saves = os.path.join(home, "couchmix", "saves", "default")
        self.state, self.cart, self.runs = "idle", None, 0
        self.cmds, self.played, self.clients = [], [], []
        self.prepared = []
        self.fail_prepare = None       # (reason, detail) to refuse staged prepare_dev_cart
        self.support_prepare = True    # False to simulate an older supervisor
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

    def end(self):
        d = os.path.join(self.saves, f"dev-{os.path.splitext(self.cart)[0]}")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "counter"), "wb") as f:
            f.write(b"saved by run %d" % self.runs)
        self.broadcast({"event": "terminated", "cart": self.cart, "reason": "quit", "restart": False})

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
            elif cmd == "carts_changed":
                after = self.carts_changed
            elif cmd == "prepare_dev_cart":
                if not self.support_prepare:
                    r = {"ok": False, "error": "unknown command 'prepare_dev_cart'"}
                else:
                    r, after = self._prepare_dev_cart(msg)
            elif cmd != "reset_failures":
                r = {"ok": False, "error": f"can't {cmd} now"}
            r["reply_to"] = cmd
            self.send(c, r)
            if after:
                after()

    def _prepare_dev_cart(self, msg):
        cart = msg.get("cart", "")
        staged = msg.get("staged")
        expected_sha = msg.get("expected_sha256")
        target = os.path.join(self.carts, cart)
        if staged is None:
            if not os.path.isfile(target):
                if expected_sha is not None:
                    return {"ok": True, "ready": False, "need_upload": True}, None
                return {"ok": False, "error": "no_such_cart"}, None
            with open(target, "rb") as f:
                actual = hashlib.sha256(f.read()).hexdigest()
            if expected_sha is not None and actual != expected_sha:
                return {"ok": True, "ready": False, "need_upload": True}, None
            self.prepared.append((cart, actual, True))
            return {"ok": True, "ready": True, "reused": True, "sha256": actual, "took_s": 0.001}, None
        staged_path = os.path.join(self.carts, staged)
        if not os.path.isfile(staged_path):
            return {"ok": False, "error": "no_such_staged"}, None
        if self.fail_prepare:
            try:
                os.unlink(staged_path)
            except OSError:
                pass
            reason, detail = self.fail_prepare
            return {"ok": False, "reason": reason, "detail": detail}, None
        with open(staged_path, "rb") as f:
            actual = hashlib.sha256(f.read()).hexdigest()
        os.replace(staged_path, target)
        self.prepared.append((cart, actual, False))
        return {"ok": True, "ready": True, "reused": False, "sha256": actual, "took_s": 0.01}, self.carts_changed

    def quit(self):
        self.end()
        self.cart = None
        self.set_state("idle")

    def carts_changed(self):
        self.broadcast({"event": "carts_changed"})

    def crash(self):
        with self.lock:
            self.broadcast({"event": "terminated", "cart": self.cart, "reason": "crashed",
                            "detail": "SIGSEGV", "restart": False})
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

    def project(self, build, src, cart="g.cmx", watch=("src/**/*",)):
        """build fails unless src/x says good; it copies src/x to g.cmx."""
        self.write("src/x", src)
        with open(os.path.join(self.dir, "couchmix-dev.json"), "w") as f:
            json.dump({"name": "g", "build": build, "cart": cart, "watch": list(watch)}, f)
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
            with open(os.path.join(self.sup.saves, "dev-g" + suffix, "counter"), "rb") as f:
                return f.read()
        except FileNotFoundError:
            return None

    def put_save(self, saves, text):
        os.makedirs(os.path.join(saves, "dev-g"))
        with open(os.path.join(saves, "dev-g", "counter"), "wb") as f:
            f.write(text)

    def test_the_watched_files_are_found_in_a_directory_named_like_a_glob(self):
        p = self.project("true", "good")
        self.assertEqual(sorted(p.scan()), ["src/x"])

    def test_reset_save_waits_for_a_build_that_works(self):
        self.put_save(self.sup.saves, b"progress")
        p = self.project("grep -q good src/x && cp src/x g.cmx", "bad")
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
        default = os.path.join(self.home, "couchmix", "saves", "default")
        self.put_save(default, b"player 1's")
        self.sup.profile = "p0123abcd"
        self.sup.saves = os.path.join(self.home, "couchmix", "saves", self.sup.profile)
        self.put_save(self.sup.saves, b"sam's")
        p = self.project("cp src/x g.cmx", "good")
        ok, last, reset = cmdev.cycle(self.agent(), p, None, reset_save=True)
        self.assertEqual((ok, reset), (True, False))
        self.assertEqual(self.save(".reset"), b"sam's")
        self.assertIn("the old save is saves/p0123abcd/dev-g.reset now", self.lines)
        with open(os.path.join(default, "dev-g", "counter"), "rb") as f:
            self.assertEqual(f.read(), b"player 1's", "another profile's save stays")

    def test_a_failed_build_leaves_the_game_alone(self):
        p = self.project("grep -q good src/x && cp src/x g.cmx", "good 1")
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
        self.assertIn("quit", self.sup.cmds[n:])
        self.assertIn("launch", self.sup.cmds[n:])
        self.assertEqual(self.save(), b"saved by run 1", "the restart wrote the save first")
        self.assertEqual(self.sup.played, [b"good 1", b"good 2"])

    def test_no_build_and_no_cart_yet(self):
        for cart in ("g.cmx", "cart"):
            p = self.project("", "good", cart)
            ok, out, _ = p.build()
            self.assertFalse(ok)
            self.assertIn(f"there's no {cart}", out)
            self.assertEqual(cmdev.cycle(None, p, None), (False, None, False))
            self.assertIn(f"there's no {cart}", self.lines[-1])

    def test_a_tree_is_packed_and_sent(self):
        make_tree(os.path.join(self.dir, "cart"), files=[("assets/level.txt", b"level 1")])
        p = self.project("", "good", "cart")
        a = self.agent()
        ok, last, _ = cmdev.cycle(a, p, None)
        self.assertTrue(ok, self.lines)
        self.assertEqual(self.sup.cmds[-1], "launch")
        with zipfile.ZipFile(io.BytesIO(self.sup.played[0])) as z:
            self.assertEqual(z.namelist(), ["assets/level.txt", "bin/game", "manifest.json"])
            self.assertEqual(z.read("assets/level.txt"), b"level 1")
        self.assertEqual(last, hashlib.sha256(self.sup.played[0]).hexdigest())
        self.assertEqual(os.listdir(os.path.join(self.home, "couchmix", "carts")), ["g.cmx"])
        # Packed again, unchanged: the same bytes, so the game carries on.
        n = len(self.sup.cmds)
        self.assertEqual(cmdev.cycle(a, p, last), (True, last, False))
        self.assertIn("the same cart, so the game carries on", self.lines[-1])
        self.assertNotIn("quit", self.sup.cmds[n:])
        self.assertNotIn("launch", self.sup.cmds[n:])
        # An asset changed: packed, sent and restarted.
        self.write("cart/assets/level.txt", "level 2")
        ok, last2, _ = cmdev.cycle(a, p, last)
        self.assertTrue(ok)
        self.assertNotEqual(last2, last)
        self.assertIn("quit", self.sup.cmds[n:])
        self.assertIn("launch", self.sup.cmds[n:])
        with zipfile.ZipFile(io.BytesIO(self.sup.played[-1])) as z:
            self.assertEqual(z.read("assets/level.txt"), b"level 2")

    def test_a_tree_the_console_would_refuse_isnt_sent(self):
        make_tree(os.path.join(self.dir, "cart"), program=elf(machine=62))
        p = self.project("", "good", "cart")
        self.assertEqual(cmdev.cycle(self.agent(), p, None), (False, None, False))
        self.assertRegex(self.lines[-1], r"can't pack cart: bad_elf \(the program bin/game is built for another "
                                         r"machine")
        self.assertEqual(self.sup.cmds, [], "nothing reached the console")
        self.assertEqual(os.listdir(os.path.join(self.home, "couchmix", "carts")), [])

    def test_push_takes_a_cmx_or_a_tree(self):
        tree = make_tree(os.path.join(self.dir, "My Tree"))
        args = argparse.Namespace(cart=tree, launch=True)
        cmdev.cmd_push(args, HereWithSup(self.home), None)
        self.assertEqual(os.listdir(os.path.join(self.home, "couchmix", "carts")), ["My-Tree.cmx"])
        self.assertIn("My-Tree.cmx launched: first frame", self.lines[-1])
        with zipfile.ZipFile(io.BytesIO(self.sup.played[0])) as z:
            self.assertEqual(z.namelist(), ["bin/game", "manifest.json"])
        self.write("old.zip", "x")
        with self.assertRaisesRegex(cmdev.Fail, r"old\.zip isn't a \.cmx: push takes a cart, or a directory"):
            cmdev.cmd_push(argparse.Namespace(cart=os.path.join(self.dir, "old.zip"), launch=False),
                           HereWithSup(self.home), None)

    def test_push_prepares_without_launch_and_identical_repeat_skips_upload(self):
        tree = make_tree(os.path.join(self.dir, "Reef"))
        cart_path = os.path.join(self.dir, "reef.cmx")
        src, tmp = cmdev.pack_tree(tree, "reef.cmx")
        try:
            shutil.copyfile(src, cart_path)
        finally:
            shutil.rmtree(tmp, True)
        cmdev.cmd_push(argparse.Namespace(cart=cart_path, launch=False), HereWithSup(self.home), None)
        self.assertEqual(self.sup.state, "idle")
        self.assertEqual(self.sup.played, [])
        self.assertEqual(len(self.sup.prepared), 1)
        self.assertFalse(self.sup.prepared[-1][2])
        self.assertIn("installed in", self.lines[-1])
        self.assertEqual(os.listdir(self.sup.carts), ["reef.cmx"])

        # Identical repeat push must skip upload and report already installed.
        with mock.patch.object(cmdev.Agent, "put", side_effect=AssertionError("should not re-upload")):
            cmdev.cmd_push(argparse.Namespace(cart=cart_path, launch=False), HereWithSup(self.home), None)
        self.assertEqual(self.sup.state, "idle")
        self.assertIn("(already installed)", self.lines[-1])
        self.assertTrue(self.sup.prepared[-1][2])

    def test_failed_push_and_run_preserve_previous_cart_and_running_game(self):
        p = self.project("cp src/x g.cmx", "good 1")
        a = self.agent()
        ok, last, _ = cmdev.cycle(a, p, None)
        self.assertTrue(ok)
        self.assertEqual(self.sup.state, "running")
        self.assertEqual(self.sup.played, [b"good 1"])

        # A refused update during run leaves the running game and cart untouched.
        self.sup.fail_prepare = ("malformed", "bad cart")
        self.write("src/x", "broken 2")
        n = len(self.sup.cmds)
        ok2, last2, _ = cmdev.cycle(a, p, last)
        self.assertEqual((ok2, last2), (False, last))
        self.assertIn("the game keeps running", self.lines[-1])
        self.assertEqual(self.sup.state, "running")
        self.assertNotIn("quit", self.sup.cmds[n:])
        with open(os.path.join(self.sup.carts, "g.cmx"), "rb") as f:
            self.assertEqual(f.read(), b"good 1")
        self.assertEqual(os.listdir(self.sup.carts), ["g.cmx"])

        # A refused push also leaves the previous cart untouched and cleans up staged file.
        bad = os.path.join(self.dir, "g.cmx")
        with self.assertRaisesRegex(cmdev.Fail, r"g\.cmx was refused: malformed \(bad cart\)"):
            cmdev.cmd_push(argparse.Namespace(cart=bad, launch=False), HereWithSup(self.home), None)
        with open(os.path.join(self.sup.carts, "g.cmx"), "rb") as f:
            self.assertEqual(f.read(), b"good 1")
        self.assertEqual(os.listdir(self.sup.carts), ["g.cmx"])

        # A successful update during run prepares BEFORE quitting the old game.
        self.sup.fail_prepare = None
        self.write("src/x", "good 3")
        n = len(self.sup.cmds)
        ok3, _, _ = cmdev.cycle(a, p, last)
        self.assertTrue(ok3)
        cmds = self.sup.cmds[n:]
        self.assertLess(cmds.index("prepare_dev_cart"), cmds.index("quit"))
        self.assertEqual(self.sup.played[-1], b"good 3")

    def test_push_falls_back_on_older_supervisor_without_prepare_dev_cart(self):
        self.sup.support_prepare = False
        cart_path = os.path.join(self.dir, "legacy.cmx")
        with open(cart_path, "wb") as f:
            f.write(b"legacy bytes")
        cmdev.cmd_push(argparse.Namespace(cart=cart_path, launch=False), HereWithSup(self.home), None)
        self.assertIn("didn't prepare", self.lines[-1])
        with open(os.path.join(self.sup.carts, "legacy.cmx"), "rb") as f:
            self.assertEqual(f.read(), b"legacy bytes")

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
        p = self.project("cp src/x g.cmx && if [ ! -e .edited ]; then touch .edited; "
                         "echo 'good, edited' > src/x; fi", "good v1")
        self.watch(p)
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played, [b"good v1", b"good, edited\n"])

    def test_a_crash_is_said_and_the_watch_carries_on(self):
        p = self.project("cp src/x g.cmx", "v1")
        self.watch(p)
        self.wait_until(lambda: any(line.startswith("watching") for line in self.lines))
        self.sup.crash()
        self.wait_until(lambda: any(line.endswith("g.cmx ended: crashed (SIGSEGV)") for line in self.lines))
        self.write("src/x", "v2, fixed")
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played[-1], b"v2, fixed")
        self.assertEqual(self.sup.cmds[-1], "launch", "launched again: nothing was running")


class PreparationWait(unittest.TestCase):
    def test_only_an_acknowledged_preparation_gets_the_separate_wait(self):
        for restarting in (False, True):
            for preparing in (False, True):
                with self.subTest(restarting=restarting, preparing=preparing):
                    agent = mock.Mock()
                    def sup(command, **kwargs):
                        if command == "status":
                            return {"ok": True, "state": "running" if restarting else "idle", "cart": "test.cmx"}
                        return {"ok": True, "preparing": preparing}
                    agent.sup.side_effect = sup
                    agent.mark.return_value = 0
                    agent.wait.return_value = {"event": "state", "cart": "test.cmx", "state": "running", "t_recv": 0}
                    with mock.patch.object(cmdev, "stop_game"):
                        how, _ = cmdev.play(agent, "test.cmx")
                    self.assertEqual(how, "restarted" if restarting else "launched")
                    self.assertEqual(agent.wait.call_args.args[2],
                                     cmdev.LAUNCH_WAIT + (cmdev.PREPARE_WAIT if preparing else 0))
                    self.assertIn(mock.call("launch", cart="test.cmx", network_grant=[], async_prepare=True), agent.sup.call_args_list)


class Ssh(unittest.TestCase):
    def test_a_tilde_in_couchmix_dev_ssh(self):
        with mock.patch.dict(os.environ, {"COUCHMIX_DEV_SSH": "-F '~/.ssh/couchmix config'"}):
            ssh = cmdev.Console("pi").ssh()
        self.assertEqual(ssh[-2:], ["-F", os.path.expanduser("~/.ssh/couchmix config")])

    def test_python_passes_double_dash_before_host(self):
        cmd = cmdev.Console("couchmix@couchmix.local").python("print(1)", "arg1")
        idx = cmd.index("--")
        self.assertEqual(cmd[idx + 1], "couchmix@couchmix.local")

    def test_console_rejects_option_injection_and_bad_hosts(self):
        for good in ("pi", "fakepi", "couchmix@couchmix.local", "pi@192.168.1.42", "couch_1@rock-5c.lan",
                     "[fe80::1%en0]", "couchmix@[2001:db8::1]"):
            self.assertEqual(cmdev.Console(good).host, good)
        for bad in ("", "-oProxyCommand=id", "--help", "user@-oProxyCommand=id", "-user@host",
                    "user@host -oProxyCommand=id", "user@host\tid", "user@host\nid", "user@host\x00",
                    "@host", "user@", "a@b@c", "host..bad", ".bad", "pi@[127.0.0.1]"):
            with self.subTest(bad=bad), self.assertRaises(cmdev.Fail):
                cmdev.Console(bad)
        tmp = tempfile.mkdtemp(prefix="cmdev-init-bad-")
        self.addCleanup(shutil.rmtree, tmp, True)
        with mock.patch("os.path.abspath", return_value=tmp), self.assertRaises(cmdev.Fail):
            cmdev.cmd_init(argparse.Namespace(force=True, name="g", cart="g.cmx", build="", watch=None,
                                              target="console", console="-oProxyCommand=id"), None)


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
                          "--cart", "out/scratch", "--watch", "src/**/*", "--watch", "build.py"])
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
        self.assertNotIn("before the runner's jail", out, "the console's base image has bubblewrap")
        sys.stderr.write(f"\n  up (image build included): {self.up_s:.1f} s ")

    def test_2_run_builds_and_plays(self):
        out = self.tool("run")
        self.assertRegex(out, r"scratch\.cmx launched on the sim .*: built in [\d.]+ s, first frame [\d.]+ s later")
        f = self.scratch_on_screen("3050c0")
        time.sleep(0.5)
        self.assertGreater(self.counter_now(), scratch.counter(f), "the game is running")
        self.assertEqual(self.sup("status")["cart"], "scratch.cmx")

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
        w.wait_for(r"scratch\.cmx restarted on the sim", m)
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
        self.assertIn("the old save is saves/default/dev-scratch.reset now", out)
        self.assertLess(self.counter_now(), 100, "the game started from no save")
        ls = docker("exec", self.name, "ls", "/home/couch/couchmix/saves/default").stdout.split()
        self.assertIn("dev-scratch.reset", ls)

    def test_5_logs(self):
        out = self.tool("logs", "--no-follow", "-n", "50")
        self.assertRegex(out, r"== \d+-scratch\.log")
        self.assertIn(f"scratch: color {self.COLORS[-1]}", out)
        # Followed into the next run.
        f = self.bg("logs", "-n", "0")
        f.wait_for(r"== \d+-scratch\.log")
        scratch.set_color(self.dir, "123456")
        self.tool("run")
        f.wait_for(r"scratch: color 123456")
        self.assertEqual(len([line for line in f.lines if line.startswith("== ")]), 2, f.lines)
        f.interrupt()
        time.sleep(0.5)
        ps = docker("exec", self.name, "ps", "-eo", "args").stdout
        self.assertNotIn("couchmix/results/runs", ps, "the follower outlived ^C")

    def test_6_stats(self):
        time.sleep(1.0)
        s = json.loads(self.tool("stats", "--once", "--json"))
        self.assertEqual((s["state"], s["cart"]), ("running", "scratch.cmx"))
        self.assertGreater(s["fps"], 20)
        self.assertGreater(s["p99_ms"], s["p50_ms"] * 0.9)
        self.assertEqual(s["memory"]["source"], "rss")  # the sim runs games without a scope
        self.assertGreater(s["memory"]["current"], 10 << 20)
        out = self.tool("stats", "--once")
        self.assertRegex(out, r"^scratch\.cmx running: [\d.]+ fps, frame time p50 [\d.]+ ms, p99 [\d.]+ ms")
        sys.stderr.write(f"\n  stats: {out.strip()} ")

    def test_7_push(self):
        before = len(self.events())
        out = self.tool("push", os.path.join(REPO, "console", "carts", "out", "probe.cmx"))
        self.assertIn("pushed probe.cmx", out)
        # The launcher heard, and listed the carts again.
        deadline = time.monotonic() + 5
        while True:
            cmds = [e.get("cmd") for e in self.events()[before:] if e.get("kind") == "cmd"]
            if "carts_changed" in cmds and "list" in cmds[cmds.index("carts_changed"):]:
                break
            self.assertLess(time.monotonic(), deadline, cmds)
            time.sleep(0.1)
        self.assertEqual(self.sup("status")["cart"], "scratch.cmx", "push alone doesn't launch")
        out = self.tool("push", os.path.join(REPO, "console", "carts", "out", "probe.cmx"), "--launch")
        self.assertRegex(out, r"probe\.cmx launched: first frame")
        self.assertIsNotNone(self.vnc.wait(is_probe, timeout=10))

    def test_7b_push_carts_the_console_refuses(self):
        # A cart for a newer format is refused before it runs; one whose
        # program needs a library the console doesn't have, as it starts
        # (the loader says so). Either way push says why, and nothing is
        # left running.
        d = tempfile.mkdtemp(prefix="couchmix-dev-refused-")
        self.addCleanup(shutil.rmtree, d, True)
        scratch.make(d, "3050c0")
        subprocess.run(scratch.build_command(IMAGE, "--needs-missing"), shell=True, cwd=d, check=True,
                       capture_output=True, timeout=120)
        newer = os.path.join(d, "newer.cmx")
        tree = os.path.join(self.dir, "out", "scratch")
        with zipfile.ZipFile(newer, "w") as z:
            for rel in ("manifest.json", "bin/game"):
                with open(os.path.join(tree, rel), "rb") as f:
                    data = f.read()
                if rel == "manifest.json":
                    data = json.dumps(dict(json.loads(data), couchmix=2))
                z.writestr(rel, data)
        try:
            for path, said in ((newer, r"was refused: format_unsupported \(made for cart format 2"),
                               (os.path.join(d, "out", "missing"),
                                r"(was refused|ended before its first frame): missing_library")):
                r = self.run_tool(["push", path, "--launch"])
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertRegex(r.stderr, os.path.splitext(os.path.basename(path))[0] + r"\.cmx " + said)
                self.assertEqual(self.sup("status")["state"], "idle")
        finally:
            docker("exec", self.name, "rm", "-f", "/home/couch/couchmix/carts/newer.cmx",
                   "/home/couch/couchmix/carts/missing.cmx", check=False)
            # test_8 expects the probe running
            self.tool("push", os.path.join(REPO, "console", "carts", "out", "probe.cmx"), "--launch")

    def test_8_check(self):
        r = self.run_tool(["check"], timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for name in ("malformed", "hang", "home_resume_coop"):
            self.assertRegex(r.stdout, rf"\| {name} \| PASS \|")
        self.assertIn("quitting probe.cmx first", r.stdout)
        carts = docker("exec", self.name, "ls", "/home/couch/couchmix/carts").stdout.split()
        self.assertEqual(carts, ["probe.cmx", "scratch.cmx"], "hang.cmx was taken away again")

    def test_8b_check_puts_the_pause_mode_back(self):
        self.assertEqual(self.sup("status")["pause_mode"], "coop")
        r = self.run_tool(["check", "--only", "home_resume_sigstop"], timeout=300)
        self.assertIn("home_resume_sigstop", r.stdout, r.stderr)
        self.assertEqual(self.sup("status")["pause_mode"], "coop", "the bench left it sigstop")

    def test_9_a_watch_outlives_down_and_up(self):
        w = self.bg("run", "--watch")
        w.wait_for(r"scratch\.cmx launched on the sim")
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
        w.wait_for(r"scratch\.cmx launched on the sim", m)
        f = self.scratch_on_screen("3050c0")
        self.assertGreaterEqual(scratch.counter(f), before, "down saved it, and up kept it")
        self.assertEqual(w.interrupt(), 130)


FAKEPI_IMAGE = os.environ.get("COUCHMIX_DEV_FAKEPI_IMAGE", "couchmix-dev-fakepi")


@need_console
class FakePi(ToolCase):
    """--target console against a container that plays the console over ssh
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
        docker("run", "-d", "--rm", "--name", cls.name, *cmdev.JAIL_OPTS, "-p", f"127.0.0.1:{cls.ssh_port}:22",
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
                          "--cart", "out/scratch", "--watch", "src/**/*", "--target", "console", "--console", "fakepi"])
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
        self.assertRegex(self.tool("up"), r"the console \(fakepi\) is up: idle")
        r = self.run_tool(["down"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("a hardware console isn't stopped from here", r.stderr)

    def test_2_push_launch_the_probe(self):
        probe = os.path.join(REPO, "console", "carts", "out", "probe.cmx")
        out = self.tool("push", probe, "--launch")
        self.assertIn(f"pushed probe.cmx ({os.path.getsize(probe)} bytes) to the console (fakepi)", out)
        self.assertRegex(out, r"probe\.cmx launched: first frame")
        self.assertIsNotNone(self.vnc.wait(is_probe, timeout=10))

    def test_3_run_watch(self):
        w = self.bg("run", "--watch")
        w.wait_for(r"scratch\.cmx launched on the console \(fakepi\)")
        w.wait_for(r"watching src/\*\*/\* \(1 files\)")
        self.scratch_on_screen("3050c0")
        time.sleep(1.0)
        before = self.counter_now()
        m = w.mark()
        t0 = time.monotonic()
        scratch.set_color(self.dir, "c05030")
        f = self.scratch_on_screen("c05030")
        seen = time.monotonic() - t0
        built = float(w.wait_for(r"restarted on the console \(fakepi\): built in ([\d.]+) s", m).group(1))
        self.assertGreaterEqual(scratch.counter(f), before, "the save didn't carry over")
        self.assertLess(seen - built, 5.0)
        sys.stderr.write(f"\n  over ssh, edit to screen: {seen:.2f} s (build {built:.2f}) ")
        self.assertEqual(w.interrupt(), 130)

    def test_4_logs(self):
        out = self.tool("logs", "--no-follow", "-n", "20")
        self.assertIn("scratch: color c05030", out)

    def test_5_stats(self):
        s = json.loads(self.tool("stats", "--once", "--json"))
        self.assertEqual((s["state"], s["cart"]), ("running", "scratch.cmx"))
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
    (console/pi/deploy.sh), from a Mac with Docker (the scratch project
    builds in it). Nothing to see here, so the save's counter is read off
    the Pi instead of the screen. From the repo root:

      COUCHMIX_DEV_PI=couchmix@couchmix.local \\
        python3 -m unittest discover -s dev/tests -p test_tool.py -k OnThePi -v

    It plays the probe, then the scratch game, quits it, and takes its
    cart and saves away again. COUCHMIX_DEV_SSH passes ssh options;
    COUCHMIX_DEV_PI_NO_SCOPE=1 is for a Pi stand-in without systemd. With
    the Pi claimed (console/pi/claim.sh), COUCHMIX_WHO is your name on it, or
    check's bench waits for your claim to run out."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="couchmix-dev-pi-")
        cls.dir = os.path.join(cls.tmp, "game")
        scratch.make(cls.dir, "3050c0")
        if not have_image(IMAGE):
            cmdev.build_images(cmdev.Sim(image=IMAGE))
        cls.env = dict(os.environ)
        r = cls.run_tool(["init", "--name", "scratch", "--build", scratch.build_command(IMAGE),
                          "--cart", "out/scratch", "--watch", "src/**/*", "--target", "console", "--console", PI])
        assert r.returncode == 0, r.stderr

    @classmethod
    def tearDownClass(cls):
        agent = cmdev.Agent(cmdev.Console(PI))
        try:
            st = agent.sup("status")
            if st.get("state") != "idle":
                cmdev.stop_game(agent)
            saves = f"saves/{st.get('profile') or 'default'}"
            for path in ("carts/scratch.cmx", f"{saves}/dev-scratch", f"{saves}/dev-scratch.reset"):
                agent.op("rm", path=path)
            agent.sup("carts_changed")
        finally:
            agent.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @staticmethod
    def profile():
        """The Pi's active profile, whose saves a dev cart's are."""
        agent = cmdev.Agent(cmdev.Console(PI))
        try:
            return agent.sup("status").get("profile") or "default"
        finally:
            agent.close()

    def counter(self):
        """The scratch game's counter in its save on the Pi."""
        r = subprocess.run(cmdev.Console(PI).ssh() + ["--", PI, f"cat couchmix/saves/{self.profile()}/dev-scratch/"
                                                      + scratch.SAVE_FILE],
                           capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        n = scratch.read_save(r.stdout)
        self.assertIsNotNone(n, r.stderr)
        return n

    def test_1_push_launch_and_stats(self):
        out = self.tool("push", os.path.join(REPO, "console", "carts", "out", "probe.cmx"), "--launch")
        self.assertRegex(out, r"probe\.cmx (launched|restarted): first frame")
        time.sleep(4.0)
        s = json.loads(self.tool("stats", "--once", "--json"))
        sys.stderr.write(f"\n  probe on the Pi: {s} ")
        self.assertEqual((s["state"], s["cart"]), ("running", "probe.cmx"))
        self.assertGreater(s["fps"], 20)
        self.assertEqual(s["memory"]["source"], "rss" if os.environ.get("COUCHMIX_DEV_PI_NO_SCOPE") else "scope")

    def test_2_run_watch_keeps_the_save(self):
        w = self.bg("run", "--watch", "--reset-save")
        w.wait_for(r"scratch\.cmx launched on the console")
        w.wait_for(r"watching")
        time.sleep(3.0)
        m = w.mark()
        scratch.set_color(self.dir, "c05030")
        line = w.wait_for(r"restarted on the console .*: built in ([\d.]+) s, first frame ([\d.]+) s later, "
                          r"([\d.]+) s after the change", m)
        built, after = float(line.group(1)), float(line.group(3))
        sys.stderr.write(f"\n  on the console, edit to first frame: {after:.2f} s (build {built:.2f}) ")
        self.assertLess(after - built, 5.0)
        written = self.counter()  # by the restart, as the old build quit
        self.assertGreater(written, 60, "three seconds of frames")
        time.sleep(3.0)
        self.assertEqual(w.interrupt(), 130)
        agent = cmdev.Agent(cmdev.Console(PI))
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
