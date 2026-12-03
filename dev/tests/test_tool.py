#!/usr/bin/env python3
"""couchmix-dev, used as a game developer would.

Without Docker (Offline): the project file, the watched files, and the
agent that runs on the console, run here against a fake
~/couchmix: putting carts, moving a save aside, stats from a .frames file,
memory from a scope or the resident set. And run and run --watch against
a fake supervisor (Cycle): a failed build touches nothing on the console,
--reset-save waits for a build that works, an edit saved during the first
build is built, a crash is said and the watch carries on.

Packing a tree (Offline and Cycle): a cart that's a directory is packed
into a .cmx before each copy, the same bytes for the same tree, and one
the console would refuse (a symlink, a program for another machine or
statically linked) isn't sent; push packs a directory too.

Which console (Consoles): --console, COUCHMIX_CONSOLE, the project's and
the paired default, in that order; a paired console's ssh, pinned to its
host key and never trusting a new one, and found again by its id when its
address stops answering; use, forget, and init --agents's AGENTS.md block
(the same file however often it runs). Finding and pairing are test_find's
and test_pair's.
"""

import argparse
import contextlib
import importlib.machinery
import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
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
from devconsole import REPO

TOOL = os.path.join(REPO, "dev", "couchmix-dev")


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

    def test_invalid_push_or_screenshot_never_touches_the_guest(self):
        target = mock.Mock()
        for name in ("missing.cmx", "readme.md", "no-sidecar.cmx", "empty-tree"):
            path = os.path.join(self.dir, name)
            if name == "empty-tree":
                os.mkdir(path)
            elif name != "missing.cmx":
                with open(path, "wb"):
                    pass
            with self.subTest(name=name), self.assertRaises(cmdev.Fail):
                cmdev.cmd_push(argparse.Namespace(cart=path, launch=False), target, None)
        with self.assertRaises(FileNotFoundError):
            cmdev.capture_frame(target, os.path.join(self.dir, "absent", "frame.png"))
        target.ready.assert_not_called()

    def test_remote_log_strips_controls_and_preserves_text_layout(self):
        target = mock.Mock()
        target.python.return_value = [sys.executable, "-c",
                                      "import sys; sys.stdout.buffer.write(" +
                                      repr("  game: café\tready\x1b[2J\r\u202e!\n".encode()) + ")"]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cmdev.remote(target, cmdev.FOLLOW, "1", "0"), 0)
        self.assertEqual(output.getvalue(), "  game: café\tready[2J!\n")

    def test_init_managed_toolchain_and_dev_mode(self):
        result = self.tool("init", "--toolchain", "couchmix-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(scratch.config(self.dir)["toolchain"], "couchmix-1")
        with mock.patch.object(cmdev, "cmd_dev") as run:
            cmdev.main(["dev", "--mode", "1280x720"])
        self.assertEqual(run.call_args.args[0].mode, "1280x720")

    def test_init_writes_the_project(self):
        d = os.path.join(self.dir, "My Game")
        os.makedirs(os.path.join(d, "src"))
        r = self.tool("init", "--build", "make", "--cart", "out/game", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "make",
                                             "cart": "out/game", "watch": ["src/**/*"]})
        self.assertIn("run packs it into My-Game.cmx each time", r.stdout)
        os.mkdir(os.path.join(d, "assets"))
        r = self.tool("init", "--build", "make", "--cart", "out/game", "--force", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d)["watch"], ["src/**/*", "assets/**/*"])
        r = self.tool("init", "--build", "make", cwd=d)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--force", r.stderr)
        r = self.tool("init", "--cart", "game.cmx", "--target", "console", "--console", "me@pi.local", "--force", cwd=d)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(scratch.config(d), {"name": "My-Game", "build": "", "cart": "game.cmx",
                                             "watch": ["game.cmx", "game.cmx.json"],
                                             "target": "console", "console": "me@pi.local"})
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
        make_tree(os.path.join(self.dir, "cart"), files=[("payload/assets/level.txt", b"1")])
        path = os.path.join(self.dir, "couchmix-dev.json")
        with open(path, "w") as f:
            json.dump({"build": "true", "cart": "cart", "watch": ["cart/**/*"]}, f)
        p = cmdev.Project(path)
        self.assertTrue(p.tree)
        self.assertEqual(sorted(p.scan()), ["cart/manifest.json", "cart/payload/assets/level.txt"])
        # Built elsewhere, the program is a change too.
        with open(path, "w") as f:
            json.dump({"cart": "cart"}, f)
        p = cmdev.Project(path)
        self.assertEqual(p.watch, ["cart/**/*"])
        self.assertEqual(sorted(p.scan()), ["cart/bin/game", "cart/manifest.json", "cart/payload/assets/level.txt"])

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

    def test_managed_build_environment_is_retried_then_cached_per_project_session(self):
        path = os.path.join(self.dir, "couchmix-dev.json")
        with open(path, "w") as f:
            json.dump({"build": "python3 build.py", "cart": "game.cmx", "toolchain": "couchmix-1"}, f)
        with open(os.path.join(self.dir, "build.py"), "w") as f:
            f.write("from pathlib import Path\nimport os\nPath('game.cmx').write_text(os.environ['SDK_MARK'])")
        with mock.patch.object(cmdev, "build_sdk_environment") as environment, mock.patch.object(cmdev, "cart_audit"):
            environment.side_effect = [OSError("offline"), {"SDK_MARK": "one"}, {"SDK_MARK": "two"}]
            project = cmdev.Project(path)
            self.assertFalse(project.build()[0])
            self.assertTrue(project.build()[0])
            self.assertTrue(project.build()[0])
            self.assertEqual(environment.call_count, 2)
            with open(project.cart) as cart:
                self.assertEqual(cart.read(), "one")
            self.assertTrue(cmdev.Project(path).build()[0])
            with open(project.cart) as cart:
                self.assertEqual(cart.read(), "two")

    def test_delta_upload_uses_digests_from_the_private_pack(self):
        tree = make_tree(os.path.join(self.dir, "cart"), files=[("asset", b"sprites")])
        hashes = cmdev.runner_modules()[1].PackHashes()
        src, tmp = cmdev.pack_tree(tree, "demo.cmx", stored_limit=1 << 20, hashes=hashes)
        self.addCleanup(shutil.rmtree, tmp, True)
        digest = cmdev.cart_digest(src)
        self.assertEqual(hashes.digest, digest)
        asset_sha = hashlib.sha256(b"sprites").hexdigest()
        self.assertEqual(hashes.members["asset"], asset_sha)
        with open(os.path.join(tree, "asset"), "wb") as f:
            f.write(b"edited after packing")

        agent = mock.Mock(cover_signatures={})
        agent.sup.side_effect = [
            {"ok": True, "need_upload": True, "delta_v1": True},
            {"ok": True, "missing": [asset_sha]},
            {"ok": True, "ready": True, "sha256": digest},
        ]
        uploads = {}
        def put(path, *, data=None, src=None, size=None):
            if data is not None:
                uploads[os.path.basename(path)] = data.read() if size is not None else data
        agent.put.side_effect = put
        with mock.patch.object(cmdev, "stream_digest", side_effect=AssertionError("rehashed the pack")):
            installed = cmdev.install_cart(agent, "demo.cmx", src, delta=True, hashes=hashes)
        self.assertEqual(installed["sha256"], digest)
        self.assertEqual(agent.sup.call_args_list[0].kwargs["expected_sha256"], digest)
        self.assertEqual(uploads[asset_sha], b"sprites")
        self.assertEqual(json.loads(uploads["files.json"])["asset"]["sha256"], asset_sha)

    def test_a_tree_is_packed_the_same_each_time(self):
        tree = make_tree(os.path.join(self.dir, "cart"), files=[("payload/assets/a.txt", b"a" * 1000)])
        out, tmp = cmdev.pack_tree(tree, "g.cmx")
        self.addCleanup(shutil.rmtree, tmp, True)
        with zipfile.ZipFile(out) as z:
            self.assertTrue(all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist()))
            self.assertEqual(z.namelist(), ["bin/game", "payload/assets/a.txt"])
            self.assertEqual(stat.S_IMODE(z.getinfo("bin/game").external_attr >> 16), 0o755)
            self.assertEqual(z.read("bin/game"), elf())
        self.assertTrue(os.path.isfile(out + ".json"))
        time.sleep(0.01)
        os.utime(os.path.join(tree, "bin", "game"))  # rebuilt, the same bytes
        again, tmp2 = cmdev.pack_tree(tree, "g.cmx")
        self.addCleanup(shutil.rmtree, tmp2, True)
        self.assertEqual(cmdev.file_digest(again), cmdev.file_digest(out))

    def test_standalone_zipapp_packs_for_distribution(self):
        app = os.path.join(self.dir, "couchmix")
        subprocess.run([sys.executable, os.path.join(REPO, "dev", "build-zipapp.py"), "-o", app],
                       check=True, cwd=self.dir)
        tree = make_tree(os.path.join(self.dir, "cart"))
        output = os.path.join(self.dir, "game.cmx")
        subprocess.run([sys.executable, "-I", app, "pack", tree, "-o", output], check=True, cwd=self.dir)
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.getinfo("bin/game").compress_type, zipfile.ZIP_DEFLATED)
            self.assertEqual(archive.read("bin/game"), elf())
        self.assertTrue(os.path.isfile(output + ".json"))

    def test_pack_preserves_custom_outputs_and_explicitly_rebuilds_with_managed_sdk(self):
        root = Path(self.dir) / "game"
        tree = Path(make_tree(root / "build/cart"))
        (root / cmdev.PROJECT_FILE).write_text(json.dumps({"cart": "build/cart", "build": "python3 build.py"}))
        (root / "build.py").write_text("from pathlib import Path\nimport os\n"
                                      "Path('build/cart/profile').write_text(os.environ['COUCHMIX_BUILD_PROFILE']"
                                      " + os.environ['SDK_MARK'])")
        (tree / "profile").write_text("already bundled")
        output = Path(self.dir) / "game.cmx"
        (Path(self.dir) / cmdev.PROJECT_FILE).write_text("{")
        for cwd in (root, self.dir):
            result = self.tool("pack", tree, "-o", output, cwd=cwd)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("--build", result.stderr)
            result = self.tool("pack", tree, "-o", output, "--no-build", cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            with zipfile.ZipFile(output) as archive:
                self.assertEqual(archive.read("profile"), b"already bundled")
        with mock.patch.object(cmdev, "sdk_module") as sdk, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(cmdev, "build_sdk_environment", return_value={"SDK_MARK": " managed"}):
            self.assertEqual(cmdev.main(["pack", str(tree), "-o", str(output), "--build",
                                         "--bundle-from", "vendor"]), 0)
            sdk.return_value.audit_tree.assert_called_once_with(str(tree), bundle_from=["vendor"])
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.read("profile"), b"release managed")
        standalone = make_tree(Path(self.dir) / "standalone")
        self.assertEqual(self.tool("pack", standalone, "-o", output).returncode, 0)

    def test_stock_release_link_strips_debug_and_preserves_dev_symbols(self):
        root = Path(self.dir) / "game"
        self.assertEqual(self.tool("new", root).returncode, 0)
        make_tree(root / "build/cart")
        project = cmdev.Project(str(root / cmdev.PROJECT_FILE))
        sdk = {"COUCHMIX_LDFLAGS_ARGV": '["-Wl,--as-needed"]'}
        result = subprocess.CompletedProcess([], 0, stdout=b"")
        with mock.patch.object(cmdev, "build_sdk_environment", return_value=sdk), \
                mock.patch.object(cmdev, "run_process", return_value=result) as run, mock.patch.object(cmdev, "cart_audit"):
            for profile in ("release", "dev"):
                self.assertTrue(project.build(profile=profile)[0])
                flags = json.loads(run.call_args.kwargs["env"]["COUCHMIX_LDFLAGS_ARGV"])
                self.assertIn("-Wl,--as-needed", flags)
                self.assertEqual("-Wl,--strip-debug" in flags, profile == "release")

    def test_pack_selects_isolated_starter_build_from_outside_project(self):
        root = Path(self.dir) / "game"
        self.assertEqual(self.tool("new", root).returncode, 0)
        tree = Path(make_tree(root / "build/cart"))
        output = Path(self.dir) / "game.cmx"
        builder = root / "build.py"
        builder.write_bytes(builder.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        (root / "json.py").write_text("raise SystemExit('imported project-local JSON')\n")
        cli = ["pack", str(tree), "-o", str(output)]
        with mock.patch.object(cmdev.Project, "build", autospec=True) as build, contextlib.redirect_stdout(io.StringIO()):
            def check_builder(project, *, command, managed):
                self.assertTrue(managed)
                self.assertEqual(command[:2], [sys.executable, "-I"])
                self.assertNotEqual(Path(command[2]).parent, root)
                self.assertEqual(command[3:], ["--project-dir", str(root)])
                env = os.environ.copy()
                env.pop("COUCHMIX_CC_ARGV", None)
                result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True)
                # The staged script imports its own modules and reaches the compiler lookup.
                self.assertIn("COUCHMIX_CC_ARGV", result.stderr)
                self.assertNotIn("project-local JSON", result.stderr)
                return True, "", 0
            build.side_effect = check_builder
            self.assertEqual(cmdev.main(cli + ["--no-build"]), 0)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cmdev.main(cli + ["--release", "0"])
            build.assert_not_called()
            self.assertEqual(cmdev.main(cli), 0)
            self.assertEqual(build.call_count, 1)
            if os.name == "posix":
                symlink = root / "build/obj/untrusted"
                symlink.parent.mkdir(exist_ok=True)
                symlink.symlink_to(self.dir, target_is_directory=True)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    cmdev.main(cli)
                self.assertEqual(build.call_count, 1)
                symlink.unlink()
            (root / "project_files.py").write_text("raise SystemExit('custom helper')\n")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cmdev.main(cli)
            self.assertEqual(build.call_count, 1)

    def test_a_tree_the_console_would_refuse_isnt_packed(self):
        cases = [("empty-payload", dict(program=b""), "bad_exec"),
                 ("newer", dict(manifest={"couchmix": 2}), "format_unsupported")]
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

    def agent(self):
        a = cmdev.Agent(Here(self.dir))
        self.addCleanup(a.close)
        return a

    def carts(self):
        d = os.path.join(self.dir, "couchmix", "carts")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_the_agent_puts_carts_and_moves_saves_aside(self):
        a = self.agent()
        self.assertEqual(a.hello["home"], self.dir)
        data = os.urandom(3 << 20)
        a.put("carts/big.cmx", data)
        with open(os.path.join(self.dir, "couchmix", "carts", "big.cmx"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(self.carts(), ["big.cmx"])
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
        self.assertEqual(self.carts(), [])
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
        self.assertEqual(self.carts(), ["game.cmx"])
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
        self.assertEqual(a.op("space", path="carts/game.cmx", timeout=5)["there"], 0)
        self.assertEqual(self.carts(), [])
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

        # Concurrent presents can share a microsecond or arrive out of order.
        # A future/corrupt timestamp cannot provide a valid frame-rate sample.
        path = os.path.join(runs, "000010-game.frames")
        with open(path, "w") as f:
            f.write("1 999000000\n2 999000000\n3 9999999999\n4 " + "9" * 5000 + "\n")
        single_time = ns["op_stats"]({})
        self.assertEqual(single_time["frames"], 2)
        self.assertEqual(single_time["last_frame_age"], 1)
        self.assertNotIn("fps", single_time)
        with open(path, "a") as f:
            f.write("5 998500000\n")
        self.assertEqual(ns["op_stats"]({})["fps"], 4.0)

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
        # Every file the standalone legacy image fixtures copy belongs in
        # the context (console/sim's copies the shim's source from runner/,
        # so its context is console/).
        for dockerfile, context in (("console/sim/Dockerfile", "console"), ("launcher/sim/Dockerfile", "launcher")):
            with open(os.path.join(REPO, dockerfile)) as f:
                copies = re.findall(r"^COPY\s+(.+)\s+\S+$", f.read(), re.M)
            self.assertTrue(copies, dockerfile)
            for src in " ".join(copies).split():
                self.assertTrue(os.path.exists(os.path.join(REPO, context, src)), f"{dockerfile}: no {src} in {context}")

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
    active one's id in status."""

    def __init__(self, home):
        self.carts = os.path.join(home, "couchmix", "carts")
        self.profile = "default"
        self.saves = os.path.join(home, "couchmix", "saves", "default")
        self.state, self.cart, self.runs = "idle", None, 0
        self.cmds, self.played, self.clients = [], [], []
        self.prepared = []
        self.fail_prepare = None       # (reason, detail) to refuse staged prepare_dev_cart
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
        self.broadcast({"event": "terminated", "cart": self.cart, "reason": "quit"})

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
                r.update(state=self.state, cart=self.cart, pid=self.runs or None, profile=self.profile)
                if self.cart:
                    r["launch_id"] = str(self.runs)
            elif cmd == "launch":
                if self.state != "idle":
                    r = {"ok": False, "error": "a game is already running"}
                elif not os.path.isfile(os.path.join(self.carts, msg["cart"])):
                    r = {"ok": False, "error": "no such cart"}
                else:
                    self.cart, after = msg["cart"], self.start
                    r["launch_id"] = str(self.runs + 1)
            elif cmd == "quit" and self.state in ("running", "paused"):
                after = self.quit
            elif cmd == "carts_changed":
                after = self.carts_changed
            elif cmd == "prepare_dev_cart":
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
        staged_manifest = msg.get("staged_manifest")
        expected_sha = msg.get("expected_sha256")
        target = os.path.join(self.carts, cart)
        target_manifest = target + ".json"

        def combined(p, mp):
            with open(p, "rb") as f:
                c_sha = hashlib.sha256(f.read()).hexdigest()
            with open(mp, "rb") as f:
                m_sha = hashlib.sha256(f.read()).hexdigest()
            return hashlib.sha256(f"{c_sha}:{m_sha}".encode("ascii")).hexdigest()

        if staged is None:
            if not os.path.isfile(target) or not os.path.isfile(target_manifest):
                if expected_sha is not None:
                    return {"ok": True, "ready": False, "need_upload": True}, None
                return {"ok": False, "error": "no_such_cart"}, None
            actual = combined(target, target_manifest)
            if expected_sha is not None and actual != expected_sha:
                return {"ok": True, "ready": False, "need_upload": True}, None
            self.prepared.append((cart, actual, True))
            return {"ok": True, "ready": True, "reused": True, "sha256": actual, "took_s": 0.001}, None
        staged_path = os.path.join(self.carts, staged)
        staged_mpath = os.path.join(self.carts, staged_manifest) if staged_manifest else staged_path + ".json"
        if not os.path.isfile(staged_path) or not os.path.isfile(staged_mpath):
            return {"ok": False, "error": "no_such_staged"}, None
        if self.fail_prepare:
            for sp in (staged_path, staged_mpath):
                try:
                    os.unlink(sp)
                except OSError:
                    pass
            reason, detail = self.fail_prepare
            return {"ok": False, "reason": reason, "detail": detail}, None
        actual = combined(staged_path, staged_mpath)
        os.replace(staged_path, target)
        os.replace(staged_mpath, target_manifest)
        self.prepared.append((cart, actual, False))
        return {"ok": True, "ready": True, "reused": False, "sha256": actual, "took_s": 0.01}, self.carts_changed

    def quit(self):
        self.end()
        self.cart = None
        self.set_state("idle")

    def carts_changed(self):
        self.broadcast({"event": "carts_changed"})

    def crash(self, backtrace=None, run=None):
        with self.lock:
            self.broadcast({"event": "terminated", "cart": self.cart, "reason": "crashed",
                            "detail": "SIGSEGV", **({"run": run} if run else {}),
                            **({"backtrace": backtrace} if backtrace else {})})
            self.cart = None
            self.set_state("idle")


class HereWithSup(Here):
    """Here, with a FakeSupervisor's socket in home."""

    def python(self, script, *args):
        return ["sh", "-c", 'cd "$0" && exec "$@"', self.home, "env", f"HOME={self.home}",
                "COUCHMIX_SOCKET=sup.sock", sys.executable, "-c", script, *args]

    def ready(self):
        pass


class LocalConsole(HereWithSup, cmdev.Console):
    """Select the hardware CLI path while running the SSH agent locally."""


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
        p = self.project("grep -q good src/x && cp src/x g.cmx && printf '{}' > g.cmx.json", "bad")
        a = self.agent()
        ok, last, reset = cmdev.cycle(a, p, None, reset_save=True)
        self.assertEqual((ok, last, reset), (False, None, True))
        self.assertEqual(self.sup.cmds, [], "a failed build touches nothing on the console")
        self.assertEqual(self.save(), b"progress")
        self.write("src/x", "good")
        ok, last, reset = cmdev.cycle(a, p, last, reset)
        want = cmdev.cart_digest(os.path.join(self.dir, "g.cmx"))
        self.assertEqual((ok, last, reset), (True, want, False))
        self.assertEqual(self.save(".reset"), b"progress", "set aside, as asked, once the build worked")
        self.assertEqual(self.sup.played, [b"good"])
        self.assertIsNone(self.save(), "and the game started without it")

    def test_reset_save_is_the_active_profiles(self):
        default = os.path.join(self.home, "couchmix", "saves", "default")
        self.put_save(default, b"player 1's")
        self.sup.profile = "p0123abcd"
        self.sup.saves = os.path.join(self.home, "couchmix", "saves", self.sup.profile)
        self.put_save(self.sup.saves, b"sam's")
        p = self.project("cp src/x g.cmx && printf '{}' > g.cmx.json", "good")
        ok, last, reset = cmdev.cycle(self.agent(), p, None, reset_save=True)
        self.assertEqual((ok, reset), (True, False))
        self.assertEqual(self.save(".reset"), b"sam's")
        self.assertIn("the old save is saves/p0123abcd/dev-g.reset now", self.lines)
        with open(os.path.join(default, "dev-g", "counter"), "rb") as f:
            self.assertEqual(f.read(), b"player 1's", "another profile's save stays")

    def test_a_failed_build_leaves_the_game_alone(self):
        p = self.project("grep -q good src/x && cp src/x g.cmx && printf '{}' > g.cmx.json", "good 1")
        a = self.agent()
        ok, last, _ = cmdev.cycle(a, p, None)
        self.assertTrue(ok)
        n = len(self.sup.cmds)
        self.write("src/x", "bad")
        self.assertEqual(cmdev.cycle(a, p, last), (False, last, False))
        self.assertEqual(self.sup.cmds[n:], [])
        self.assertEqual(self.sup.state, "running")
        self.write("src/x", "good 2")
        ok2, last2, _ = cmdev.cycle(a, p, last)
        self.assertEqual((ok2, last2), (True, cmdev.cart_digest(os.path.join(self.dir, "g.cmx"))))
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
        make_tree(os.path.join(self.dir, "cart"), files=[("payload/assets/level.txt", b"level 1")])
        p = self.project("", "good", "cart")
        a = self.agent()
        ok, last, _ = cmdev.cycle(a, p, None)
        self.assertTrue(ok, self.lines)
        self.assertEqual(self.sup.cmds[-1], "launch")
        with zipfile.ZipFile(io.BytesIO(self.sup.played[0])) as z:
            self.assertEqual(z.namelist(), ["bin/game", "payload/assets/level.txt"])
            self.assertEqual(z.read("payload/assets/level.txt"), b"level 1")
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "couchmix", "carts"))), ["g.cmx", "g.cmx.json"])
        self.assertEqual(last, cmdev.cart_digest(os.path.join(self.home, "couchmix", "carts", "g.cmx")))
        # Packed again, unchanged: the same bytes, so the game carries on.
        n = len(self.sup.cmds)
        self.assertEqual(cmdev.cycle(a, p, last), (True, last, False))
        self.assertIn("the same cart, so the game carries on", self.lines[-1])
        self.assertNotIn("quit", self.sup.cmds[n:])
        self.assertNotIn("launch", self.sup.cmds[n:])
        # An asset changed: packed, sent and restarted.
        self.write("cart/payload/assets/level.txt", "level 2")
        ok, last2, _ = cmdev.cycle(a, p, last)
        self.assertTrue(ok)
        self.assertNotEqual(last2, last)
        self.assertIn("quit", self.sup.cmds[n:])
        self.assertIn("launch", self.sup.cmds[n:])
        with zipfile.ZipFile(io.BytesIO(self.sup.played[-1])) as z:
            self.assertEqual(z.read("payload/assets/level.txt"), b"level 2")

    def test_push_takes_a_cmx_or_a_tree(self):
        tree = make_tree(os.path.join(self.dir, "My Tree"))
        args = argparse.Namespace(cart=tree, launch=True)
        cmdev.cmd_push(args, HereWithSup(self.home), None)
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "couchmix", "carts"))),
                         ["My-Tree.cmx", "My-Tree.cmx.json"])
        self.assertIn("My-Tree.cmx launched: first frame", self.lines[-1])
        with zipfile.ZipFile(io.BytesIO(self.sup.played[0])) as z:
            self.assertEqual(z.namelist(), ["bin/game"])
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
            shutil.copyfile(src + ".json", cart_path + ".json")
        finally:
            shutil.rmtree(tmp, True)
        cmdev.cmd_push(argparse.Namespace(cart=cart_path, launch=False), HereWithSup(self.home), None)
        self.assertEqual(self.sup.state, "idle")
        self.assertEqual(self.sup.played, [])
        self.assertEqual(len(self.sup.prepared), 1)
        self.assertFalse(self.sup.prepared[-1][2])
        self.assertIn("installed in", self.lines[-1])
        self.assertEqual(sorted(os.listdir(self.sup.carts)), ["reef.cmx", "reef.cmx.json"])

        # Identical repeat push must skip upload and report already installed.
        with mock.patch.object(cmdev.Agent, "put", side_effect=AssertionError("should not re-upload")):
            cmdev.cmd_push(argparse.Namespace(cart=cart_path, launch=False), HereWithSup(self.home), None)
        self.assertEqual(self.sup.state, "idle")
        self.assertIn("(already installed)", self.lines[-1])
        self.assertTrue(self.sup.prepared[-1][2])

    def test_hardware_trees_keep_archive_upload_without_delta_or_when_too_large_to_store(self):
        tree = make_tree(os.path.join(self.dir, "reef"), files=[("world", b"0" * 100000)])
        args = argparse.Namespace(cart=tree, launch=False)
        hw = LocalConsole(self.home)
        sends = self.sup.send
        accepts = self.sup._prepare_dev_cart
        for limit in (None, 4096):
            with self.subTest(limit=limit):
                self.write("reef/level", str(limit))

                def reply(c, msg):
                    if limit and msg.get("reply_to") == "status":
                        msg.update(dev_delta_v1=True, dev_delta_max_bytes=limit)
                    sends(c, msg)

                def prepare(msg):
                    if msg.get("want_delta"):
                        self.assertIsNotNone(limit)
                        return {"ok": True, "need_upload": True, "delta_v1": True}, None
                    return accepts(msg)

                with mock.patch.object(self.sup, "send", reply), \
                     mock.patch.object(self.sup, "_prepare_dev_cart", side_effect=prepare) as requests:
                    cmdev.cmd_push(args, hw, None)
                self.assertEqual(bool(requests.call_args_list[0].args[0].get("want_delta")), bool(limit))
                self.assertIn("staged", requests.call_args_list[-1].args[0])
                with zipfile.ZipFile(os.path.join(self.sup.carts, "reef.cmx")) as installed:
                    self.assertEqual(installed.getinfo("world").compress_type,
                                     zipfile.ZIP_DEFLATED if limit else zipfile.ZIP_STORED)

    def test_invalid_missing_blob_response_leaves_no_stage(self):
        tree = make_tree(os.path.join(self.dir, "reef"))
        src, tmp = cmdev.pack_tree(tree, "reef.cmx", stored_limit=1 << 20)
        self.addCleanup(shutil.rmtree, tmp)
        agent = self.agent()
        with mock.patch.object(agent, "sup", return_value={"ok": True, "missing": ["../outside"]}):
            with self.assertRaisesRegex(cmdev.Fail, "invalid list of missing"):
                cmdev.upload_delta(agent, "reef.cmx", src, cmdev.cart_digest(src), 10)
        self.assertEqual(os.listdir(self.sup.carts), [])

    def test_directory_cart_negotiates_delta_once_per_supervisor_connection(self):
        agent = self.agent()
        send = self.sup.send

        def advertise(c, msg):
            if msg.get("reply_to") == "status":
                msg.update(dev_delta_v1=True, dev_delta_max_bytes=8192, dev_delta_large_first=True)
            send(c, msg)

        with mock.patch.object(self.sup, "send", advertise):
            for _ in range(2):
                self.assertEqual(cmdev.delta_pack_options(agent), {"stored_limit": 8192, "large_first": True})
        self.assertEqual(self.sup.cmds, ["status"])
        mark = agent.mark()
        self.sup.clients[-1].shutdown(socket.SHUT_RDWR)
        self.assertIsNotNone(agent.wait(lambda m: m.get("event") == "disconnected", mark, 5))
        for _ in range(2):
            self.assertEqual(cmdev.delta_pack_options(agent), {})
        self.assertEqual(self.sup.cmds, ["status", "status"])
        agent.abandon()
        with mock.patch.object(self.sup, "send", advertise):
            self.assertEqual(cmdev.delta_pack_options(agent), {"stored_limit": 8192, "large_first": True})
        self.assertEqual(self.sup.cmds, ["status"] * 3)

    def test_delta_sends_external_cover_once_and_updates_it_after_an_edit(self):
        tree = make_tree(os.path.join(self.dir, "reef"),
                         manifest={"couchmix": 1, "exec": ["bin/game"], "cover": "art.png"},
                         files=[("art.png", b"\x89PNG\r\n\x1a\nart")])
        src, tmp = cmdev.pack_tree(tree, "reef.cmx", stored_limit=1 << 20)
        self.addCleanup(shutil.rmtree, tmp)
        agent = self.agent()
        with mock.patch.object(agent, "put", wraps=agent.put) as put, \
                mock.patch.object(agent, "op", wraps=agent.op) as op:
            cmdev.sync_cover(agent, "reef.cmx", src, True)
            op.reset_mock()
            cmdev.sync_cover(agent, "reef.cmx", src, True)
            op.assert_not_called()
            self.assertEqual(put.call_count, 1)
            with open(os.path.join(tmp, "art.png"), "ab") as f:
                f.write(b"2")
            cmdev.sync_cover(agent, "reef.cmx", src, True)
            self.assertEqual(put.call_count, 2)

    def test_cover_only_edits_reach_the_shelf_while_the_game_keeps_running(self):
        png = b"\x89PNG\r\n\x1a\n"
        tree = make_tree(os.path.join(self.dir, "cart"),
                         manifest={"couchmix": 1, "exec": ["bin/game"], "cover": "art.png"},
                         files=[("art.png", png + b"1")])
        project = self.project("", "good", "cart")
        agent = self.agent()
        ok, last, _ = cmdev.cycle(agent, project, None)
        self.assertTrue(ok)
        dest = os.path.join(self.sup.carts, ".covers", project.console_cart + ".png")
        with open(os.path.join(tree, "art.png"), "wb") as f:
            f.write(png + b"2")
        self.assertEqual(cmdev.cycle(agent, project, last), (True, last, False))
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), png + b"2")
        os.unlink(os.path.join(tree, "art.png"))
        # A different client that only has the archive and manifest can reuse it.
        src, tmp = project.packed()
        self.addCleanup(shutil.rmtree, tmp)
        cmdev.install_cart(self.agent(), project.console_cart, src)
        self.assertTrue(os.path.isfile(dest))
        # Reconnect the session that managed the artwork before noticing its
        # deletion. This also reconciles prepacked input on that connection.
        agent.abandon()
        agent.ensure()
        cmdev.install_cart(agent, project.console_cart, src)
        self.assertFalse(os.path.exists(dest))
        self.assertEqual(cmdev.cycle(agent, project, last), (True, last, False))
        self.assertFalse(os.path.exists(dest))
        self.assertEqual(self.sup.runs, 1)

    def test_prepacked_cover_must_stay_beside_its_cart(self):
        directory = os.path.join(self.dir, "packaged")
        os.mkdir(directory)
        art = os.path.join(self.dir, "art")
        os.mkdir(art)
        with open(os.path.join(art, "cover.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nlocal art")
        try:
            os.symlink(art, os.path.join(directory, "covers"), target_is_directory=True)
        except OSError:
            self.skipTest("requires directory symlinks")
        src = os.path.join(directory, "demo.cmx")
        with open(src + ".json", "w") as f:
            json.dump({"cover": "covers/cover.png"}, f)
        agent = self.agent()
        with mock.patch.object(agent, "put") as upload:
            cmdev.sync_cover(agent, "demo.cmx", src, False)
            upload.assert_not_called()
        os.unlink(os.path.join(directory, "covers"))
        os.rename(art, os.path.join(directory, "covers"))
        self.assertEqual(cmdev._local_cover_for_cart(src, src + ".json")[0], ".png")

    def test_failed_push_and_run_preserve_previous_cart_and_running_game(self):
        p = self.project("cp src/x g.cmx && printf '{}' > g.cmx.json", "good 1")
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
        self.assertEqual(sorted(os.listdir(self.sup.carts)), ["g.cmx", "g.cmx.json"])

        # A refused push also leaves the previous cart untouched and cleans up staged files.
        bad = os.path.join(self.dir, "g.cmx")
        with self.assertRaisesRegex(cmdev.Fail, r"g\.cmx was refused: malformed \(bad cart\)"):
            cmdev.cmd_push(argparse.Namespace(cart=bad, launch=False), HereWithSup(self.home), None)
        with open(os.path.join(self.sup.carts, "g.cmx"), "rb") as f:
            self.assertEqual(f.read(), b"good 1")
        self.assertEqual(sorted(os.listdir(self.sup.carts)), ["g.cmx", "g.cmx.json"])

        # A successful update during run prepares BEFORE quitting the old game.
        self.sup.fail_prepare = None
        self.write("src/x", "good 3")
        n = len(self.sup.cmds)
        ok3, _, _ = cmdev.cycle(a, p, last)
        self.assertTrue(ok3)
        cmds = self.sup.cmds[n:]
        self.assertLess(cmds.index("prepare_dev_cart"), cmds.index("quit"))
        self.assertEqual(self.sup.played[-1], b"good 3")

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
        p = self.project('test "$COUCHMIX_BUILD_PROFILE" = dev && cp src/x g.cmx && '
                         "printf '{}' > g.cmx.json && if [ ! -e .edited ]; then touch .edited; "
                         "echo 'good, edited' > src/x; fi", "good v1")
        self.watch(p)
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played, [b"good v1", b"good, edited\n"])

    def test_a_crash_is_said_and_the_watch_carries_on(self):
        p = self.project("cp src/x g.cmx && printf '{}' > g.cmx.json", "v1")
        self.watch(p)
        self.wait_until(lambda: any(line.startswith("watching") for line in self.lines))
        self.sup.crash()
        self.wait_until(lambda: any(line.endswith("g.cmx ended: crashed (SIGSEGV)") for line in self.lines))
        self.write("src/x", "v2, fixed")
        self.wait_until(lambda: len(self.sup.played) == 2)
        self.assertEqual(self.sup.played[-1], b"v2, fixed")
        self.assertEqual(self.sup.cmds[-1], "launch", "launched again: nothing was running")

    def test_viewer_reload_restarts_unchanged_bytes_and_reports_crashes(self):
        project = self.project("cp src/x g.cmx && printf '{}' > g.cmx.json", "v1")
        agent = self.agent()
        ok, digest, _ = cmdev.cycle(agent, project, None)
        self.assertTrue(ok)
        events = []
        self.assertEqual(cmdev.cycle(agent, project, digest, force=True, publish=events.append),
                         (True, digest, False))
        self.assertEqual(self.sup.played, [b"v1", b"v1"])
        self.assertEqual(events, [{"state": "reloading"}])
        events.clear()
        frames = [{"file": "src/game.c", "line": 12, "function": "draw"},
                  {"file": "src/game.c", "line": 47, "function": "main"}]
        stack = "src/game.c:12 in draw\nsrc/game.c:47 in main"
        mark = agent.mark()
        run_dir = Path(self.home) / "couchmix/results/runs"
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "000002-g.log").write_text("renderer failed\n")
        (run_dir / "000003-g.log").write_text("texture is missing\n")
        self.sup.crash(frames, run="000002-g")
        self.assertIsNotNone(agent.wait(lambda m: m.get("event") == "terminated", mark, 2))
        mark = cmdev.report(agent, project, mark, events.append, building=True)
        self.assertEqual(events, [{"state": "crashed", "message": "g.cmx ended: crashed (SIGSEGV)",
                                   "building": True, "file": "src/game.c", "line": 12, "snippet": stack,
                                   "log_tail": "-- the end of 000002-g.log:\nrenderer failed"}])
        self.assertTrue(self.lines[-1].endswith(stack))

        with mock.patch.object(self.sup, "start", lambda: self.sup.crash(frames)):
            self.assertEqual(cmdev.cycle(agent, project, digest, force=True, publish=events.append),
                             (False, None, False))
        self.assertEqual(events[-1], {"state": "crashed", "file": "src/game.c", "line": 12,
                                      "snippet": stack, "log_tail": "-- the end of 000003-g.log:\ntexture is missing",
                                      "message": "g.cmx ended before its first frame: crashed (SIGSEGV)"})
        lines = list(self.lines)
        event_count = len(events)
        cmdev.report(agent, project, mark, events.append)
        self.assertEqual(self.lines, lines)
        self.assertEqual(len(events), event_count)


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
                    self.assertIn(mock.call("launch", cart="test.cmx", async_prepare=True), agent.sup.call_args_list)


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


ID_A, ID_B = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
PIN = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


class Consoles(unittest.TestCase):
    """Which console a command goes to, and how: paired consoles by id
    over pinned ssh, the others as the user's own ssh reaches them; use,
    forget, and init --agents."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="couchmix-dev-consoles-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "config")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COUCHMIX_CONSOLE", None)
        os.environ.pop("COUCHMIX_DEV_SSH", None)
        self.state = os.path.join(self.tmp, "config", "couchmix-dev")
        self.key = os.path.join(self.tmp, "id_ed25519")

    def remember(self, cid, name, addrs, default=False):
        store = cmdev.load_consoles()
        store["consoles"][cid] = {"name": name, "user": "couchmix", "addrs": addrs, "port": 7979,
                                  "key": self.key, "paired_at": 1}
        if default:
            store["default"] = cid
        cmdev.save_consoles(store)
        cmdev.pin(cid, PIN)

    def target(self, cfg=None, target=None, console=None):
        return cmdev.make_target(argparse.Namespace(target=target, console=console), cfg or {})

    def test_resolution(self):
        # Nothing paired: the sim, or couchmix@couchmix.local as before.
        self.assertIsInstance(self.target(), cmdev.Sim)
        t = self.target(target="console")
        self.assertEqual((type(t), t.host), (cmdev.Console, cmdev.DEFAULT_CONSOLE))
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        self.remember(ID_B, "Den", ["192.168.1.11"])
        # A default paired console makes console the default target.
        t = self.target()
        self.assertEqual((type(t), t.id, t.host), (cmdev.PinnedConsole, ID_A, "couchmix@192.168.1.10"))
        self.assertIsInstance(self.target({"target": "sim"}), cmdev.Sim)
        # --console > COUCHMIX_CONSOLE > the project's > the default.
        self.assertEqual(self.target({"console": ID_B}).id, ID_B)
        with mock.patch.dict(os.environ, {"COUCHMIX_CONSOLE": "me@pi.local"}):
            t = self.target({"console": ID_B})
            self.assertEqual((type(t), t.host), (cmdev.Console, "me@pi.local"))
            self.assertEqual(self.target({"console": ID_B}, console="den").id, ID_B, "by name, any case")
            self.assertEqual(self.target({"console": ID_B}, console=ID_A).id, ID_A)
        with self.assertRaises(cmdev.Fail) as e:
            self.target(console="cccccccccccc")
        self.assertIn("isn't paired", str(e.exception))
        with self.assertRaises(cmdev.Fail):
            self.target(console="Couchmix cccc")  # not a name it knows, and not a host

    def test_the_ssh_for_a_paired_console(self):
        self.remember(ID_A, "Couchmix aaaa", ["fe80::1", "192.168.1.10", "2001:db8::a"], default=True)
        t = self.target()
        with mock.patch.dict(os.environ, {"COUCHMIX_DEV_SSH": "-v"}), \
                mock.patch.object(cmdev.sys, "stdin", io.StringIO()):
            cmd = t.python("print(1)")
        known = os.path.join(self.state, "known_hosts")
        self.assertEqual(cmd[:cmd.index("--")], [
            "ssh", "-T", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
            "-F", "none", "-o", f"HostKeyAlias=couchmix-{ID_A}", "-o", f"UserKnownHostsFile={known}",
            "-o", "GlobalKnownHostsFile=none", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
            "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", "IdentitiesOnly=yes", "-i", self.key,
            "-o", "ForwardAgent=no", "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", "-v"])
        self.assertEqual(cmd[cmd.index("--") + 1], "couchmix@192.168.1.10", "an IP literal, IPv4 first")
        self.assertFalse(any("accept-new" in a or a.endswith("=no") and "Strict" in a for a in cmd))
        with open(known) as f:
            self.assertEqual(f.read(), f"couchmix-{ID_A} {PIN}\n")
        tty = io.StringIO()
        tty.isatty = lambda: True
        with mock.patch.object(cmdev.sys, "stdin", tty):
            self.assertNotIn("BatchMode=yes", t.ssh())

    def test_local_network_hint_survives_rediscovery(self):
        self.remember(ID_A, "TV", ["192.168.1.10"], default=True)
        with mock.patch.object(cmdev.sys, "platform", "darwin"), \
                mock.patch.object(cmdev.socket, "create_connection", side_effect=OSError(cmdev.errno.EHOSTUNREACH, "unreachable")), \
                mock.patch.object(cmdev, "discover", return_value=([], [], cmdev.new_report())), \
                mock.patch.object(cmdev, "say"), self.assertRaisesRegex(cmdev.Fail, "Privacy_LocalNetwork"):
            self.target().ready()

    def test_no_pin_no_ssh(self):
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        cmdev.unpin(ID_A)
        with self.assertRaises(cmdev.Fail) as e:
            self.target()
        self.assertIn("pair --console", str(e.exception))

    def test_found_again_where_it_moved(self):
        """Its address doesn't answer at all: it's looked for by its id,
        tried at the new address, and remembered there."""
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        t = self.target()
        seen = {"id": ID_A, "addrs": ["192.168.1.99"], "state": "dev", "next": "ready", "conflict": False}
        with mock.patch.object(cmdev, "port_open", lambda a, *k, **kw: a == "192.168.1.99"), \
                mock.patch.object(cmdev, "discover", return_value=([seen], ["multicast"], None)) as d, \
                mock.patch.object(cmdev, "say"):
            t.ready()
            t.ready()  # once: it answered just now
        self.assertEqual(d.call_count, 1)
        self.assertEqual(d.call_args.kwargs["want"], ID_A)
        self.assertEqual(t.host, "couchmix@192.168.1.99")
        self.assertEqual(cmdev.load_consoles()["consoles"][ID_A]["addrs"], ["192.168.1.99", "192.168.1.10"])

    def test_not_found_again(self):
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        for seen, said in (([], "didn't answer on this network"),
                           ([{"id": ID_A, "addrs": ["192.168.1.10"], "state": "off",
                              "next": "turn_on_developer_mode", "conflict": False}], "Developer mode > Turn on"),
                           ([{"id": ID_A, "addrs": ["192.168.1.66"], "state": "dev", "next": "ready",
                              "conflict": False}], "didn't answer on this network")):
            with self.subTest(said=said), mock.patch.object(cmdev, "port_open", return_value=False), \
                    mock.patch.object(cmdev, "discover", return_value=(seen, [], None)), \
                    mock.patch.object(cmdev, "say"), self.assertRaises(cmdev.Fail) as e:
                self.target().ready()
            self.assertIn(said, str(e.exception))
        self.assertEqual(cmdev.load_consoles()["consoles"][ID_A]["addrs"], ["192.168.1.10"])

    def test_a_plain_console_isnt_looked_for(self):
        with mock.patch.object(cmdev, "port_open", side_effect=AssertionError("no probe")):
            self.target(target="console", console="me@pi.local").ready()

    def run_tool(self, *args, cwd):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cmdev.main(["-C", cwd, *args])
            except SystemExit as e:
                rc = e.code
        return rc or 0, out.getvalue() + err.getvalue()

    def test_use_and_forget(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        self.remember(ID_A, "Couchmix aaaa", ["192.168.1.10"], default=True)
        self.remember(ID_B, "Den", ["192.168.1.11"])
        proj = os.path.join(self.tmp, "game")
        os.makedirs(proj)
        with open(os.path.join(proj, "couchmix-dev.json"), "w") as f:
            json.dump({"name": "g", "cart": "g.cmx"}, f)
        rc, said = self.run_tool("use", "den", cwd=proj)
        self.assertEqual(rc, 0, said)
        self.assertEqual(cmdev.load_consoles()["default"], ID_B)
        self.assertEqual(scratch.config(proj), {"name": "g", "cart": "g.cmx", "target": "console", "console": ID_B})
        rc, said = self.run_tool("use", "cccccccccccc", cwd=self.tmp)
        self.assertEqual(rc, 1)
        rc, said = self.run_tool("forget", ID_B, cwd=self.tmp)
        self.assertEqual(rc, 0, said)
        store = cmdev.load_consoles()
        self.assertEqual((store["default"], sorted(store["consoles"])), (None, [ID_A]))
        self.assertEqual(sorted(cmdev.read_pins()), [ID_A])
        rc, said = self.run_tool("forget", ID_B, cwd=self.tmp)
        self.assertEqual(rc, 1)

    def test_init_agents(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        d = os.path.join(self.tmp, "game")
        os.makedirs(d)
        agents = os.path.join(d, "AGENTS.md")
        with open(agents, "w") as f:
            f.write("# My game\n\nUse tabs.\n")
        rc, said = self.run_tool("init", "--cart", "g.cmx", "--agents", cwd=d)
        self.assertEqual(rc, 0, said)
        self.assertTrue(os.path.isfile(os.path.join(d, "couchmix-dev.json")))
        with open(agents) as f:
            first = f.read()
        self.assertTrue(first.startswith("# My game\n\nUse tabs.\n\n" + cmdev.AGENTS_BEGIN + "\n"), first)
        self.assertTrue(first.endswith(cmdev.AGENTS_END + "\n"))
        for words in ("couchmix-dev find --json", "next", "turn_on_developer_mode", "pair --console <id> --json",
                      "Never guess, invent or reuse", "--no-wait", "pair --finish", "Don't allow", "push",
                      "--launch", "logs", "stats", "untrusted",
                      "couchmix-dev build", "check --static --json", "check --json",
                      "screenshot -o frame.png --json", "input --pad 1", "pack <cart dir>",
                      "couchmix-dev serve", "publish --repo OWNER/REPO", "up --target sim --no-open"):
            self.assertIn(words, first)
        # Again: the same file, project file or not.
        rc, said = self.run_tool("init", "--agents", cwd=d)
        self.assertEqual(rc, 0, said)
        self.assertIn("already up to date", said)
        with open(agents) as f:
            self.assertEqual(f.read(), first)
        # An old block is replaced, what's around it kept.
        with open(agents, "w") as f:
            f.write(f"top\n\n{cmdev.AGENTS_BEGIN}\nold words\n{cmdev.AGENTS_END}\n\nbottom\n")
        self.run_tool("init", "--agents", cwd=d)
        with open(agents) as f:
            text = f.read()
        self.assertNotIn("old words", text)
        self.assertTrue(text.startswith("top\n\n" + cmdev.AGENTS_BEGIN))
        self.assertTrue(text.endswith(cmdev.AGENTS_END + "\n\nbottom\n"))
        self.assertEqual(text.count(cmdev.AGENTS_BEGIN), 1)
        # Made if missing.
        os.unlink(agents)
        self.run_tool("init", "--agents", cwd=d)
        with open(agents) as f:
            self.assertEqual(f.read(), cmdev.agents_block())

    def test_init_takes_an_id_for_the_console(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        rc, said = self.run_tool("init", "--cart", "g.cmx", "--console", ID_A, cwd=self.tmp)
        self.assertEqual(rc, 0, said)
        self.assertEqual(scratch.config(self.tmp)["console"], ID_A)


if __name__ == "__main__":
    unittest.main()
