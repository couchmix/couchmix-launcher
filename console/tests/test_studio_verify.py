"""Tests for console/studio/verify.py and console/studio/cli.py."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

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
                [sys.executable, "-m", "studio.cli", "verify", ws, "-o", out, "--json"],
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

    def test_cli_verify_prints_a_readable_report_by_default(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            r = subprocess.run([sys.executable, "-m", "studio.cli", "verify", ws],
                               cwd=CONSOLE, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("couchmix-verify: OK", r.stdout)
            self.assertIn("Boot test:", r.stdout)
            with open(os.path.join(ws, "main.gd"), "w", encoding="utf-8") as f:
                f.write("extends KinematicBody2D\n")
            r = subprocess.run([sys.executable, "-m", "studio.cli", "verify", ws],
                               cwd=CONSOLE, capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertIn("couchmix-verify: FAILED", r.stdout)
            self.assertIn("KinematicBody", r.stdout)

    def test_non_object_manifest_is_a_reported_error(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            with open(os.path.join(ws, "manifest.json"), "w", encoding="utf-8") as f:
                f.write('[{"name": "Lava Sumo"}]')
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"),
                                          manifest_overrides={"studio_project": "p", "name": "X"})
            self.assertFalse(rep["ok"])
            self.assertIn("JSON object", " ".join(rep["errors"]))

    def test_packer_leaves_out_agent_control_files(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            for rel in ("CLAUDE.md", "AGENTS.md", "sub/GEMINI.md", ".claude/settings.json",
                        ".codex/config.toml", ".github/workflows/x.yml", ".mcp.json"):
                full = os.path.join(ws, *rel.split("/"))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as f:
                    f.write("x")
            os.makedirs(os.path.join(ws, "sub"), exist_ok=True)
            with open(os.path.join(ws, "sub", "level.gd"), "w", encoding="utf-8") as f:
                f.write("extends Node\n")
            out = os.path.join(d, "o.cmx")
            rep = verify.verify_workspace(ws, out)
            self.assertTrue(rep["ok"], rep)
            with zipfile.ZipFile(out) as outer, outer.open("payload/game.zip") as gz:
                with zipfile.ZipFile(io.BytesIO(gz.read())) as inner:
                    names = inner.namelist()
            self.assertIn("sub/level.gd", names)
            for bad in ("CLAUDE.md", "AGENTS.md", "sub/GEMINI.md", ".claude/settings.json", ".mcp.json"):
                self.assertNotIn(bad, names)
            self.assertFalse(any(n.startswith((".codex/", ".github/")) for n in names))

    def test_hash_in_strings_is_not_a_comment(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            with open(os.path.join(ws, "main.gd"), "w", encoding="utf-8") as f:
                f.write('extends Node2D\nconst C := [Color("#FF5A2C"), Color("#38BDF8")]  # (comment\n'
                        'func _ready() -> void:\n\tprint("a(b")\n')
            errors, warnings = verify.static_check_godot_workspace(ws)
            self.assertEqual(errors, [])
            self.assertEqual(warnings, [])

    def test_boot_is_skipped_not_passed_without_the_runtime(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._make_valid_workspace(d)
            empty_rt = os.path.join(d, "rt")
            os.makedirs(empty_rt)
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"), run_sandbox="auto",
                                          runtimes_dir=empty_rt)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["boot"]["status"], "skipped")
            self.assertTrue(any(w.startswith("boot skipped: runtime unavailable") for w in rep["warnings"]))
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"), run_sandbox=True,
                                          runtimes_dir=empty_rt)
            self.assertFalse(rep["ok"])
            self.assertIn("boot test couldn't run", rep["errors"][0])


def _jail_works():
    if not shutil.which("bwrap") or verify.jail.seccomp is None:
        return False
    try:
        r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--disable-userns",
                            "--assert-userns-disabled", "--ro-bind", "/usr", "/usr",
                            "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
                            *(["--symlink", "usr/lib64", "/lib64"] if os.path.isdir("/usr/lib64") else []),
                            "--proc", "/proc", "--dev", "/dev", "--", "/bin/true"],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class _FakeVPad:
    def __init__(self):
        self.events = []
        self.closed = False

    def forward(self, events):
        self.events.append(events)

    def zero(self):
        pass

    def close(self):
        self.closed = True


@unittest.skipUnless(_jail_works(), "needs bwrap with user namespaces and python3-seccomp")
class SandboxBootTests(unittest.TestCase):
    """The boot test in the real game jail, with a shell script standing in
    for the console's Godot template."""

    def _runtime(self, d, script):
        rt = os.path.join(d, "rt")
        os.makedirs(os.path.join(rt, "bin"))
        with open(os.path.join(rt, "couchmix-godot"), "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\nexit 2\n")
        tpl = os.path.join(rt, "bin", "godot4-template")
        with open(tpl, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + script)
        os.chmod(tpl, 0o755)
        os.chmod(os.path.join(rt, "couchmix-godot"), 0o755)
        return rt

    def _verify(self, d, script, **kw):
        ws = StudioVerifyTests._make_valid_workspace(None, d)
        return verify.verify_workspace(ws, os.path.join(d, "o.cmx"), run_sandbox="auto",
                                       runtimes_dir=self._runtime(d, script), timeout_s=2.0, **kw)

    _FPS_LOOP = 'while true; do echo "Project FPS: 60 (16.66 mspf)"; sleep 0.25; done\n'

    def test_healthy_game_passes_headless_with_its_frame_rate(self):
        with tempfile.TemporaryDirectory() as d:
            rep = self._verify(d, 'echo "args: $*"; ls /app/payload; head -c 4 /run/couchmix/game/game.pck; echo; '
                                  + self._FPS_LOOP)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["boot"]["status"], "passed")
            self.assertEqual(rep["boot"]["fps"], 60)
            log = rep["sandbox"]["log_tail"]
            self.assertIn("--headless", log)
            # The official template refuses --main-pack: it gets the Godot
            # pack the jail made from game.zip, beside it.
            self.assertIn("args: --headless --print-fps\n", log)
            self.assertIn("GDPC", log)
            self.assertIn("game.zip", log)

    def test_script_error_fails_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            rep = self._verify(d, 'echo "SCRIPT ERROR: Parse Error: Expected end of statement."\n'
                                  'echo "   at: GDScript::reload (res://main.gd:3)"\n' + self._FPS_LOOP)
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["boot"]["status"], "failed")
            self.assertIn("res://main.gd:3", rep["errors"][0])

    def test_early_exit_fails_the_build_even_with_code_0(self):
        with tempfile.TemporaryDirectory() as d:
            rep = self._verify(d, "exit 0\n")
            self.assertFalse(rep["ok"])
            self.assertIn("quit after", rep["errors"][0])

    def test_too_slow_fails_the_build(self):
        with tempfile.TemporaryDirectory() as d:
            rep = self._verify(d, 'while true; do echo "Project FPS: 7 (140 mspf)"; sleep 0.25; done\n')
            self.assertFalse(rep["ok"])
            self.assertIn("FPS", rep["errors"][0])

    def test_scripted_pad_is_the_games_dev_input(self):
        with tempfile.TemporaryDirectory() as d:
            pad = _FakeVPad()

            def opener(pads_dir):
                with open(os.path.join(pads_dir, "event0"), "w", encoding="utf-8") as f:
                    f.write("")
                return verify.ScriptedPad(pad), ""

            rep = self._verify(d, "ls /dev/input; " + self._FPS_LOOP, pad_opener=opener)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["boot"]["input"], "on")
            self.assertIn("event0", rep["sandbox"]["log_tail"])
            self.assertTrue(pad.events)
            self.assertTrue(pad.closed)


@unittest.skipUnless(shutil.which("bwrap"), "needs bwrap")
class GDScriptParseTests(unittest.TestCase):
    FAKE_GODOT = """#!/bin/sh
for a; do last=$a; done
f=/project/${last#res://}
test -f /project/.godot/global_script_class_cache.cfg || { echo "no class cache"; exit 3; }
if grep -q BROKEN "$f"; then
  echo "SCRIPT ERROR: Parse Error: Expected end of statement."
  echo "          at: GDScript::reload ($last:2)"
  exit 1
fi
exit 0
"""

    def _godot(self, d, body=None):
        p = os.path.join(d, "godot")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body or self.FAKE_GODOT)
        os.chmod(p, 0o755)
        return p

    def test_parse_errors_fail_the_build_before_packing(self):
        with tempfile.TemporaryDirectory() as d:
            ws = StudioVerifyTests._make_valid_workspace(None, d)
            with open(os.path.join(ws, "enemy.gd"), "w", encoding="utf-8") as f:
                f.write("class_name Enemy\nextends Node2D\nfunc f():\n\tBROKEN +\n")
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"), godot_bin=self._godot(d))
            self.assertFalse(rep["ok"])
            self.assertEqual(rep["parse"]["status"], "failed")
            self.assertTrue(rep["errors"][0].startswith("enemy.gd: SCRIPT ERROR: Parse Error"), rep["errors"])
            self.assertIsNone(rep["cart_path"])

    def test_clean_scripts_pass_and_a_godot_that_wont_run_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            ws = StudioVerifyTests._make_valid_workspace(None, d)
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"), godot_bin=self._godot(d))
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["parse"]["status"], "passed")
            broken = self._godot(d, "#!/bin/sh\necho 'cannot open display'\nexit 7\n")
            rep = verify.verify_workspace(ws, os.path.join(d, "o.cmx"), godot_bin=broken)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["parse"]["status"], "skipped")

if __name__ == "__main__":
    unittest.main()
