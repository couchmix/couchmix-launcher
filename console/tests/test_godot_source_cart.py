"""Tests for source-included Godot 4.7 .zip carts, couchmix-godot, jail Toybox RO mount, and Toybox templates."""

import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail, manifest as mf, pack, renderer  # noqa: E402
from studio import verify  # noqa: E402


def _make_inner_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            if isinstance(data, tuple):
                mode, raw = data
                zi = zipfile.ZipInfo(name)
                zi.external_attr = mode << 16
                z.writestr(zi, raw)
            else:
                z.writestr(name, data)
    return buf.getvalue()


def _make_source_cmx(tmpdir, inner_bytes, *, manifest_extra=None):
    tree = os.path.join(tmpdir, "tree")
    os.makedirs(os.path.join(tree, "payload"), exist_ok=True)
    with open(os.path.join(tree, "payload", "game.zip"), "wb") as f:
        f.write(inner_bytes)
    man = {
        "couchmix": 1,
        "name": "Source Test",
        "version": "0.1.0",
        "creator": "Tester",
        "players": 2,
        "runtime": "couchmix-godot",
        "adapter": "godot-4",
        "payload": "payload/game.zip",
    }
    if manifest_extra:
        man.update(manifest_extra)
    with open(os.path.join(tree, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f)
    out = os.path.join(tmpdir, "game.cmx")
    pack.pack(tree, out)
    return out, tree, man


def _run_at(argv, run):
    """Where run starts in argv as consecutive words, or -1."""
    for i in range(len(argv) - len(run) + 1):
        if argv[i:i + len(run)] == run:
            return i
    return -1


def _has_run(argv, run):
    return _run_at(argv, run) >= 0


def source_countcart(options="", name="Source Count Cart"):
    """A source .zip cart (as the Studio packs one) for the Godot test
    template: a stored entry carries its test mode, which the stub reads
    from the pack the jail made from the zip (game.pck beside it)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("project.godot", 'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n')
        z.writestr("main.tscn", '[gd_scene format=3]\n[node name="Main" type="Node2D"]\n')
        if options:
            z.writestr(zipfile.ZipInfo("stub_options.txt", (2026, 1, 1, 0, 0, 0)),
                       f"couchmix-stub-options:{options}\n", compress_type=zipfile.ZIP_STORED)
    with tempfile.TemporaryDirectory() as d:
        out, _, _ = _make_source_cmx(d, buf.getvalue(), manifest_extra={"name": name})
        with open(out, "rb") as f:
            return f.read()


class GodotSourceCartTests(unittest.TestCase):
    def test_manifest_accepts_source_zip_and_sets_flag(self):
        m = mf.Manifest({
            "couchmix": 1, "name": "ZipGame", "runtime": "couchmix-godot",
            "adapter": "godot-4", "payload": "payload/game.zip",
            "parent_id": "abc123", "catalog_id": "cat999",
        })
        self.assertTrue(m.is_source_zip)
        self.assertEqual(m.payload, "payload/game.zip")

        m_pck = mf.Manifest({
            "couchmix": 1, "name": "PckGame", "runtime": "couchmix-godot",
            "adapter": "godot-4", "payload": "payload/game.pck",
        })
        self.assertFalse(m_pck.is_source_zip)

    def test_validate_accepts_valid_source_zip_and_propagates_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            inner = _make_inner_zip({
                "project.godot": b'config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n',
                "main.tscn": b'[gd_scene format=3]\n[node name="Main" type="Node2D"]\n',
                "main.gd": b"extends Node2D\n",
            })
            cmx, _, _ = _make_source_cmx(d, inner, manifest_extra={
                "parent_id": "orig42", "prompt": "space sumo", "template": "arena_3d",
            })
            res = validate.validate(cmx, full=True)
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["program"]["source_zip"])
            self.assertEqual(res["meta"]["parent_id"], "orig42")
            self.assertEqual(res["meta"]["prompt"], "space sumo")
            self.assertEqual(res["meta"]["template"], "arena_3d")

    def test_validate_rejects_bad_inner_source_zips(self):
        with tempfile.TemporaryDirectory() as d:
            # Missing project.godot
            cmx, _, _ = _make_source_cmx(d, _make_inner_zip({"main.gd": b"extends Node\n"}))
            res = validate.validate(cmx, full=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "bad_exec")

        with tempfile.TemporaryDirectory() as d:
            # Embedded ELF binary
            cmx, _, _ = _make_source_cmx(d, _make_inner_zip({
                "project.godot": b"config_version=5\n",
                "evil.so": b"\x7fELF\x02\x01\x01\x00",
            }))
            res = validate.validate(cmx, full=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "bad_tree")

        with tempfile.TemporaryDirectory() as d:
            # Symlink inside inner zip
            cmx, _, _ = _make_source_cmx(d, _make_inner_zip({
                "project.godot": b"config_version=5\n",
                "link": (stat.S_IFLNK | 0o777, b"/etc/passwd"),
            }))
            res = validate.validate(cmx, full=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["reason"], "bad_tree")

    def test_jail_argv_mounts_game_zip_and_toybox_ro(self):
        with tempfile.TemporaryDirectory() as d:
            inner = _make_inner_zip({"project.godot": b"config_version=5\n"})
            _, tree, man_obj = _make_source_cmx(d, inner)
            rdir = os.path.join(d, "rt")
            os.makedirs(os.path.join(rdir, "bin"), exist_ok=True)
            with open(os.path.join(rdir, "couchmix-godot"), "wb") as f:
                f.write(b"x")
            with open(os.path.join(rdir, "bin", "godot4-template"), "wb") as f:
                f.write(b"x")
            toybox = os.path.join(CONSOLE, "toybox")
            j = jail.Jail(tree, os.path.join(d, "save"), mf.Manifest(man_obj),
                          require_shim=False, runtimes_dir=rdir,
                          environ={"COUCHMIX_TOYBOX_DIR": toybox})
            argv = j.argv(10, 11, 12, 13)
            # The Toybox bound read-only, never --bind: a game that could
            # write it would poison the SDK and assets for every cart.
            self.assertTrue(_has_run(argv, ["--ro-bind", toybox, jail.JAIL_TOYBOX]), argv)
            self.assertFalse(_has_run(argv, ["--bind", toybox, jail.JAIL_TOYBOX]), argv)
            # The official template loads only game.pck beside it (no
            # --main-pack): the jail binds the Godot pack made from game.zip
            # there, and /run/couchmix/game is read-only once both are.
            at = argv.index("/run/couchmix/game/game.pck")
            self.assertEqual(argv[at - 2], "--ro-bind")
            pck = argv[at - 1]
            self.assertEqual(pck, j.source_pck())
            with open(pck, "rb") as f:
                self.assertEqual(f.read(4), b"GDPC")
            self.assertNotIn("/run/couchmix/game/game.zip", argv)
            self.assertEqual(argv[at + 1:at + 3], ["--remount-ro", "/run/couchmix/game"])
            self.assertEqual(j.env()["COUCHMIX_TOYBOX"], jail.JAIL_TOYBOX)

    def test_couchmix_godot_binary_never_passes_main_pack(self):
        with tempfile.TemporaryDirectory() as d:
            payload_root = os.path.join(d, "payload")
            os.makedirs(payload_root, exist_ok=True)
            zpath = os.path.join(payload_root, "game.zip")
            with open(zpath, "wb") as f:
                f.write(b"PK\x03\x04stub")
            fake_godot = os.path.join(d, "fake-godot")
            with open(fake_godot, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
            os.chmod(fake_godot, 0o755)
            adapter_bin = os.path.join(d, "couchmix-godot-test")
            src = os.path.join(CONSOLE, "runner", "runtimes", "couchmix_godot.c")
            subprocess.run([
                "cc", "-O2", "-Wall", "-Wextra",
                f'-DCOUCHMIX_PAYLOAD_ROOT="{payload_root}"',
                f'-DCOUCHMIX_GODOT4_BIN="{fake_godot}"',
                "-o", adapter_bin, src,
            ], check=True)
            r = subprocess.run([adapter_bin, "--adapter", "godot-4", zpath, "--renderer", "mobile"],
                               capture_output=True, text=True, check=True)
            args = r.stdout.strip().splitlines()
            self.assertEqual(args, [
                "--display-driver", "wayland",
                "--rendering-method", "mobile", "--rendering-driver", "vulkan",
                "--fullscreen",
            ])

    def test_all_toybox_templates_pack_and_validate(self):
        tpl_root = os.path.join(CONSOLE, "toybox", "templates")
        for name in ("arena_3d", "arcade_2d", "party_4p"):
            with self.subTest(template=name), tempfile.TemporaryDirectory() as d:
                ws = os.path.join(d, name)
                import shutil
                shutil.copytree(os.path.join(tpl_root, name), ws)
                shutil.copyfile(os.path.join(CONSOLE, "toybox", "sdk", "couchmix_sdk.gd"),
                                os.path.join(ws, "couchmix_sdk.gd"))
                out = os.path.join(d, f"{name}.cmx")
                rep = verify.verify_workspace(ws, out, run_sandbox=False)
                self.assertTrue(rep["ok"], f"{name} failed: {rep}")
                self.assertTrue(os.path.isfile(out))
                self.assertTrue(os.path.isfile(rep["cover_path"]))


sys.path.insert(0, os.path.join(CONSOLE, "tests"))
from fault_server import FaultServer  # noqa: E402
from test_library_kit import Supervisor, countcart_count, jail_works  # noqa: E402


@unittest.skipUnless(jail_works(), "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, "
                                   "and cc with SDL2 (the sim, as run-library-tests.sh starts it)")
class SourceCartInTheRealJail(unittest.TestCase):
    """A source .zip cart through the whole production path: the library's
    install, the real bwrap and shim, couchmix-godot's argv, the jail's
    game.pck made from the zip and the read-only Toybox, with the test template
    standing in for Godot."""

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.srv.put("/source.cmx", source_countcart("--save-every 0"))
        tpl = os.path.join(CONSOLE, "toybox", "templates", "arcade_2d")
        if os.path.isdir(tpl):
            with tempfile.TemporaryDirectory() as d:
                ws = os.path.join(d, "arcade_2d")
                shutil.copytree(tpl, ws)
                shutil.copyfile(os.path.join(CONSOLE, "toybox", "sdk", "couchmix_sdk.gd"),
                                os.path.join(ws, "couchmix_sdk.gd"))
                out = os.path.join(d, "arcade_2d.cmx")
                rep = verify.verify_workspace(ws, out, run_sandbox=False)
                if rep.get("ok"):
                    with open(out, "rb") as f:
                        cls.srv.put("/template.cmx", f.read())

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cmx-source-")
        self.sup = Supervisor(self.root, runner="bwrap")
        self.c = self.sup.start()

    def tearDown(self):
        self.sup.cleanup()
        if os.environ.get("COUCHMIX_TEST_VERBOSE"):
            print(self.sup.output())
        shutil.rmtree(self.root, ignore_errors=True)

    def install(self, path):
        m = self.c.mark()
        r = self.c.call("add", url=self.srv.url(path))
        self.assertTrue(r["ok"], r)
        ev = self.c.wait(lambda e: e.get("event") == "download" and e.get("id") == r["id"]
                         and e.get("state") in ("installed", "failed", "cancelled", "interrupted"), m, 30)
        self.assertIsNotNone(ev, self.sup.output())
        self.assertEqual(ev["state"], "installed", ev)
        self.assertTrue(self.c.call("sync")["ok"])
        return r["id"]

    def run_it(self, gid, seconds, inside=None):
        m = self.c.mark()
        self.assertTrue(self.c.call("launch", game=gid).get("ok"))
        self.assertIsNotNone(self.c.wait_event("state", m, 20, state="running"), self.sup.output())
        deadline = time.monotonic() + 5
        while not (self.sup.pidfile() or {}).get("game") and time.monotonic() < deadline:
            time.sleep(0.05)
        p = self.sup.pidfile()
        self.assertTrue(p and p.get("game"), self.sup.output())
        if inside:
            inside(p["game"])
        time.sleep(seconds)
        self.c.call("quit")
        term = self.c.wait_event("terminated", m, 15)
        self.assertIsNotNone(term, self.sup.output())
        self.assertEqual(term["reason"], "quit", self.sup.output())
        self.c.wait_event("state", m, 5, state="idle")
        return m

    def test_a_source_cart_runs_and_saves(self):
        gid = self.install("/source.cmx")
        seen = {}

        def look(pid):
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                seen["argv"] = f.read().rstrip(b"\0").split(b"\0")
            with open(f"/proc/{pid}/mountinfo") as f:
                seen["mounts"] = {line.split()[4]: line.split()[5].split(",") for line in f}
            with open(f"/proc/{pid}/root{jail.JAIL_GODOT_OVERRIDE}", "rb") as f:
                seen["override"] = f.read()

        m = self.run_it(gid, 1.5, inside=look)
        # Beside the template: a Vulkan that won't start falls back to GL.
        self.assertEqual(seen["override"], jail.GODOT_OVERRIDE)
        # The renderer the jail picks for this box (compatibility in the sim).
        flags = [f.encode() for f in renderer.godot_args(renderer.decide(None, self.sup.env)[0])]
        self.assertEqual(seen["argv"], [b"/run/couchmix/game/game", b"--display-driver", b"wayland", *flags,
                                        b"--fullscreen"])
        self.assertIn("ro", seen["mounts"].get(jail.JAIL_TOYBOX, []), seen["mounts"])
        n = countcart_count(self.sup.save_path(gid))
        self.assertIsNotNone(n, "no save:\n" + self.sup.output())
        # --save-every 0 came out of the zip: its only save is the one on quit.
        self.assertGreater(n, 30)
        self.assertEqual(len(self.c.events("saved", m, game=gid)), 1, self.sup.output())
        # And a second run starts from it.
        self.run_it(gid, 0.3)
        self.assertGreater(countcart_count(self.sup.save_path(gid)), n)

    def test_a_toybox_template_cart_runs(self):
        if "/template.cmx" not in self.srv.files:
            self.skipTest("the arcade_2d template didn't pack")
        gid = self.install("/template.cmx")
        self.run_it(gid, 1.0)
        self.assertGreater(countcart_count(self.sup.save_path(gid)) or 0, 0, self.sup.output())


if __name__ == "__main__":
    unittest.main()
