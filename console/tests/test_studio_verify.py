"""Tests for console/studio/verify.py and console/studio/cli.py."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from studio import cli, verify  # noqa: E402


class StudioVerifyTests(unittest.TestCase):
    def _make_valid_workspace(self, d):
        ws = os.path.join(d, "ws")
        os.makedirs(ws, exist_ok=True)
        with open(os.path.join(ws, "project.godot"), "w", encoding="utf-8") as f:
            f.write('config_version=5\n[application]\nrun/main_scene="res://main.tscn"\n')
        with open(os.path.join(ws, "main.tscn"), "w", encoding="utf-8") as f:
            f.write('[gd_scene load_steps=2 format=3]\n'
                    '[ext_resource type="Script" path="res://main.gd" id="1"]\n'
                    '[node name="Main" type="Node2D"]\nscript = ExtResource("1")\n')
        with open(os.path.join(ws, "main.gd"), "w", encoding="utf-8") as f:
            f.write("extends Node2D\n@export var speed: float = 100.0\nfunc _ready() -> void:\n\tpass\n")
        return ws

    def test_static_check_catches_godot3_regressions(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            with open(os.path.join(ws, "main.gd"), "w", encoding="utf-8") as f:
                f.write("extends KinematicBody2D\nexport var speed = 5\nfunc _process(d):\n\tmove_and_slide(Vector2.ZERO)\n")
            errors, _ = verify.static_check_godot_workspace(ws)
            joined = "\n".join(errors)
            self.assertIn("KinematicBody", joined)
            self.assertIn("@export var", joined)
            self.assertIn("move_and_slide", joined)

    def test_verify_workspace_packs_and_generates_png_cover(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            out = os.path.join(d, "out.cmx")
            rep = verify.verify_workspace(
                ws, out,
                manifest_overrides={"name": "Lava Sumo", "players": 4, "parent_id": "p1"},
            )
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["manifest"]["name"], "Lava Sumo")
            self.assertEqual(rep["manifest"]["players"], 4)
            self.assertEqual(rep["manifest"]["parent_id"], "p1")
            with open(rep["cover_path"], "rb") as f:
                self.assertTrue(f.read(8).startswith(b"\x89PNG\r\n\x1a\n"))

    def test_cli_verify_and_toybox(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            out = os.path.join(d, "cli.cmx")
            r = subprocess.run(
                [sys.executable, "-m", "studio.cli", "verify", ws, "-o", out],
                cwd=CONSOLE, capture_output=True, text=True, check=True,
            )
            data = json.loads(r.stdout)
            self.assertTrue(data["ok"])
            r2 = subprocess.run(
                [sys.executable, "-m", "studio.cli", "toybox"],
                cwd=CONSOLE, capture_output=True, text=True, check=True,
            )
            tb = json.loads(r2.stdout)
            self.assertEqual(len(tb["templates"]), 3)


if __name__ == "__main__":
    unittest.main()
