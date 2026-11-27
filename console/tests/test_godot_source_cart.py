"""Tests for source-included Godot 4.7 .zip carts, couchmix-godot, jail Toybox RO mount, and Toybox templates."""

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail, manifest as mf, pack  # noqa: E402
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
            self.assertIn("/run/couchmix/game/game.zip", argv)
            self.assertIn(jail.JAIL_TOYBOX, argv)
            self.assertEqual(j.env()["COUCHMIX_TOYBOX"], jail.JAIL_TOYBOX)

    def test_couchmix_godot_binary_passes_main_pack_for_zip(self):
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
            r = subprocess.run([adapter_bin, "--adapter", "godot-4", zpath],
                               capture_output=True, text=True, check=True)
            args = r.stdout.strip().splitlines()
            self.assertEqual(args, [
                "--display-driver", "wayland",
                "--main-pack", "/run/couchmix/game/game.zip",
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


if __name__ == "__main__":
    unittest.main()
