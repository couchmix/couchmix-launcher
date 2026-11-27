"""Toybox checks: the agent-facing manifest and guide, and (when a Godot 4.7
binary is available) the SDK and every template booted in real headless Godot.

The Godot cases look for the editor binary in $COUCHMIX_GODOT, then on PATH
(godot-4.7.2, godot4, godot), then in ~/.local/share/godot-4.7.2/. They skip
when none is found. They fail on any SCRIPT ERROR / Parse Error / ERROR: line,
the same tokens studio.verify's jail smoke boot rejects.
"""

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOYBOX = os.path.join(CONSOLE, "toybox")
SDK = os.path.join(TOYBOX, "sdk", "couchmix_sdk.gd")
TEMPLATES = os.path.join(TOYBOX, "templates")
GODOT_VERSION = "4.7"
ERROR_TOKENS = ("SCRIPT ERROR:", "Parse Error:", "ERROR:")

# studio.service._build_agent_prompt hands the agent this much of each file.
PROMPT_MANIFEST_CHARS = 2500
PROMPT_GUIDE_CHARS = 3500

MINIMAL_PROJECT = """config_version=5

[application]
config/name="toybox-check"
{main_scene}
[autoload]
{autoload}
[rendering]
renderer/rendering_method="gl_compatibility"
"""

# Runs as the main scene after the real Couchmix autoload, like a game does.
PROBE_GD = r'''extends Node

var frame := 0
var presses := 0
var phys_presses := 0
var failures: PackedStringArray = []
var cam_a: Camera2D
var cam_b: Camera2D
var cam_3d: Camera3D


func check(cond: bool, what: String) -> void:
	if not cond:
		failures.append("frame %d: %s" % [frame, what])


func key(code: Key, down: bool) -> void:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.physical_keycode = code
	ev.pressed = down
	Input.parse_input_event(ev)


func _ready() -> void:
	cam_a = Camera2D.new()
	cam_a.offset = Vector2(5, 7)
	add_child(cam_a)
	cam_b = Camera2D.new()
	cam_b.offset = Vector2(-3, 2)
	add_child(cam_b)
	cam_3d = Camera3D.new()
	cam_3d.h_offset = 0.5
	cam_3d.v_offset = -0.25
	add_child(cam_3d)


func count_presses(physics: bool) -> void:
	# Every check in the frame the button went down sees the press, and only
	# that frame does.
	var first := Couchmix.is_action_just_pressed(0, "a")
	var second := Couchmix.is_action_just_pressed(0, "a")
	var alias := Couchmix.is_action_just_pressed(0, "jump")
	check(first == second and first == alias, "checks in one frame agree (physics=%s)" % physics)
	check(not Couchmix.is_action_just_pressed(0, "b"), "b not pressed")
	check(not Couchmix.is_action_just_pressed(1, "a"), "other player not pressed")
	if first:
		check(Couchmix.is_action_pressed(0, "a"), "A held when just pressed")
		if physics:
			phys_presses += 1
		else:
			presses += 1


func _physics_process(_delta: float) -> void:
	count_presses(true)


func _process(_delta: float) -> void:
	frame += 1
	count_presses(false)
	match frame:
		3:
			key(KEY_SPACE, true)
		6:
			check(Couchmix.is_action_pressed(0, "a"), "A still held")
			check(not Couchmix.is_action_just_pressed(0, "a"), "held button is not a new press")
			key(KEY_SPACE, false)
		8:
			check(not Couchmix.is_action_pressed(0, "a"), "A released")
			check(not Couchmix.is_action_just_pressed(0, "a"), "released button")
		10:
			# Overlapping shakes on one camera keep its real origin.
			Couchmix.shake_camera(cam_a, 18.0, 0.5)
		12:
			Couchmix.shake_camera(cam_a, 18.0, 0.5)
		36:
			# 24 of the 30 frames of the second shake have passed: eased out.
			var d: Vector2 = cam_a.offset - Vector2(5, 7)
			check(maxf(absf(d.x), absf(d.y)) <= 18.0 * 0.21, "shake eases out (offset %s)" % cam_a.offset)
		50:
			check(cam_a.offset == Vector2(5, 7), "Camera2D origin restored (got %s)" % cam_a.offset)
			Couchmix.shake_camera(cam_a, 18.0, 1.0)
		52:
			# Switching cameras mid-shake puts the first one back at once.
			Couchmix.shake_camera(cam_b, 10.0, 0.2)
			check(cam_a.offset == Vector2(5, 7), "first camera restored on switch (got %s)" % cam_a.offset)
		70:
			check(cam_b.offset == Vector2(-3, 2), "second camera restored (got %s)" % cam_b.offset)
			Couchmix.shake_camera(cam_3d, 0.4, 0.2)
		90:
			check(cam_3d.h_offset == 0.5 and cam_3d.v_offset == -0.25,
				"Camera3D offsets restored (got %s, %s)" % [cam_3d.h_offset, cam_3d.v_offset])
			check(Couchmix._sfx_stream("hit") == Couchmix._sfx_stream("hit"), "SFX streams are cached")
			Couchmix.play_sfx("hit")
			Couchmix.play_sfx("hit")
			Couchmix.play_sfx("hit")
			Couchmix.play_sfx("explosion")
			Couchmix.play_sfx("win")
			var busy := 0
			for voice in Couchmix._sfx_players:
				if voice.playing:
					busy += 1
			check(busy == 3, "three distinct sounds overlap, repeated hits play once (busy=%d)" % busy)
		92:
			check(presses == 1, "one press seen in process frames (got %d)" % presses)
			check(phys_presses == 1, "one press seen in physics frames (got %d)" % phys_presses)
			for line in failures:
				print("PROBE FAIL ", line)
			print("PROBE DONE failures=%d" % failures.size())
			get_tree().quit(1 if failures.size() > 0 else 0)

'''

PROBE_TSCN = """[gd_scene load_steps=2 format=3]

[ext_resource type="Script" path="res://probe.gd" id="1"]

[node name="Probe" type="Node"]
script = ExtResource("1")
"""


def find_godot():
    env = os.environ.get("COUCHMIX_GODOT", "").strip()
    if env:
        return env
    for name in ("godot-4.7.2", "godot4", "godot"):
        path = shutil.which(name)
        if path:
            return path
    pinned = os.path.expanduser("~/.local/share/godot-4.7.2")
    for path in sorted(glob.glob(os.path.join(pinned, "**", "Godot_v4.7.2*"), recursive=True)):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def error_lines(output):
    return [ln.strip() for ln in output.splitlines() if any(t in ln for t in ERROR_TOKENS)]


class ToyboxManifestTests(unittest.TestCase):
    """The manifest and guide are what the agent builds from: keep them true."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(TOYBOX, "manifest.json"), encoding="utf-8") as f:
            cls.raw = f.read()
        cls.manifest = json.loads(cls.raw)
        with open(SDK, encoding="utf-8") as f:
            cls.sdk = f.read()
        with open(os.path.join(TOYBOX, "GODOT_AI_GUIDE.md"), encoding="utf-8") as f:
            cls.guide = f.read()

    def test_manifest_and_guide_fit_in_the_agent_prompt(self):
        self.assertLessEqual(len(self.raw), PROMPT_MANIFEST_CHARS)
        self.assertLessEqual(len(self.guide), PROMPT_GUIDE_CHARS)

    def test_every_advertised_sdk_method_exists(self):
        for sig in self.manifest["sdk"]["methods"]:
            name = sig.split("(", 1)[0].strip()
            with self.subTest(method=name):
                self.assertRegex(self.sdk, rf"(?m)^func {re.escape(name)}\(")

    def test_every_advertised_sfx_is_synthesized(self):
        for kind in self.manifest["sfx"]:
            with self.subTest(kind=kind):
                self.assertIn(f'"{kind}": [', self.sdk)

    def test_no_assets_are_advertised_that_do_not_ship(self):
        rig = self.manifest["character_rig"]
        # build_character_rig makes no AnimationPlayer, so no clips to promise.
        self.assertNotIn("animations", rig)
        for style in rig["styles"]:
            if style != "hero":
                self.assertIn(f'"{style}"', self.sdk, f"style {style} does nothing")
        for sock in rig["sockets"]:
            self.assertIn(f'"{sock}"', self.sdk)
        # Any asset path the manifest names has to exist in the toybox.
        shipped = {os.path.relpath(p, TOYBOX) for p in glob.glob(os.path.join(TOYBOX, "**", "*"), recursive=True)}
        for path in re.findall(r'"([\w./-]+\.(?:glb|gltf|png|ogg|wav|ttf|tres))"', self.raw):
            self.assertIn(path, shipped)
        if not any(p.endswith((".glb", ".gltf")) for p in shipped):
            self.assertIn("procedural", self.manifest["assets"]["status"])

    def test_templates_match_the_template_dirs(self):
        ids = [t["id"] for t in self.manifest["templates"]]
        dirs = sorted(d for d in os.listdir(TEMPLATES) if os.path.isdir(os.path.join(TEMPLATES, d)))
        self.assertEqual(sorted(ids), dirs)
        for t in self.manifest["templates"]:
            with open(os.path.join(TEMPLATES, t["id"], "manifest.json"), encoding="utf-8") as f:
                cart = json.load(f)
            self.assertEqual(cart["name"], t["name"])
            self.assertEqual(cart["players"], t["players"])

    def test_guide_tells_the_agent_to_run_couchmix_verify(self):
        self.assertIn("couchmix-verify", self.guide)


@unittest.skipUnless(find_godot(), "no Godot 4.7 binary (set COUCHMIX_GODOT)")
class ToyboxGodotTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.godot = find_godot()
        out = subprocess.run([cls.godot, "--version"], capture_output=True, text=True, timeout=60)
        version = out.stdout.strip().splitlines()[-1] if out.stdout.strip() else ""
        if not version.startswith(GODOT_VERSION + "."):
            raise unittest.SkipTest(f"{cls.godot} is Godot {version!r}, not {GODOT_VERSION}")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="couchmix-toybox-godot-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # Keep Godot's editor settings and user:// data out of the real $HOME.
        xdg = os.path.join(self.tmp, "xdg")
        self.env = dict(os.environ,
                        XDG_DATA_HOME=os.path.join(xdg, "data"),
                        XDG_CONFIG_HOME=os.path.join(xdg, "config"),
                        XDG_CACHE_HOME=os.path.join(xdg, "cache"))

    def run_godot(self, project, *args, timeout=120):
        r = subprocess.run([self.godot, "--headless", "--path", project, *args],
                           capture_output=True, text=True, timeout=timeout, env=self.env)
        return r.returncode, r.stdout + r.stderr

    def project(self, name, *, main_scene=None, autoload=True, files=None):
        d = os.path.join(self.tmp, name)
        os.makedirs(d)
        shutil.copyfile(SDK, os.path.join(d, "couchmix_sdk.gd"))
        with open(os.path.join(d, "project.godot"), "w", encoding="utf-8") as f:
            f.write(MINIMAL_PROJECT.format(
                main_scene=f'run/main_scene="{main_scene}"\n' if main_scene else "",
                autoload='Couchmix="*res://couchmix_sdk.gd"\n' if autoload else ""))
        for rel, text in (files or {}).items():
            with open(os.path.join(d, rel), "w", encoding="utf-8") as f:
                f.write(text)
        return d

    def assert_clean(self, rc, out):
        self.assertEqual(error_lines(out), [], out)
        self.assertEqual(rc, 0, out)

    def test_harness_catches_a_parse_error(self):
        # The SDK's old shake line: := from max() is a parse error in 4.7.
        d = self.project("broken", autoload=False, files={
            "broken.gd": "extends Node\n\nfunc f(t: float) -> float:\n"
                         "\tvar mag := 2.0 * max(0.001, t)\n\treturn mag\n"})
        rc, out = self.run_godot(d, "--check-only", "--script", "res://broken.gd")
        self.assertTrue(error_lines(out), out)

    def test_sdk_parses(self):
        d = self.project("sdk", autoload=False)
        rc, out = self.run_godot(d, "--check-only", "--script", "res://couchmix_sdk.gd")
        self.assert_clean(rc, out)

    def test_every_template_boots_without_errors(self):
        names = sorted(n for n in os.listdir(TEMPLATES) if os.path.isdir(os.path.join(TEMPLATES, n)))
        self.assertTrue(names)
        for name in names:
            with self.subTest(template=name):
                ws = os.path.join(self.tmp, "tpl", name)
                shutil.copytree(os.path.join(TEMPLATES, name), ws)
                shutil.copyfile(SDK, os.path.join(ws, "couchmix_sdk.gd"))
                # About 4 s of play: the bots move, dash, collide and score.
                rc, out = self.run_godot(ws, "--fixed-fps", "60", "--quit-after", "240")
                self.assert_clean(rc, out)

    def test_sdk_input_shake_and_sfx_behaviour(self):
        d = self.project("probe", main_scene="res://probe.tscn",
                         files={"probe.gd": PROBE_GD, "probe.tscn": PROBE_TSCN})
        rc, out = self.run_godot(d, "--fixed-fps", "60", "--quit-after", "600")
        self.assertIn("PROBE DONE failures=0", out, out)
        self.assert_clean(rc, out)


if __name__ == "__main__":
    unittest.main()
