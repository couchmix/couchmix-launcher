"""Toybox checks: the agent-facing manifest and guide, and (when a Godot 4.7
binary is available) the SDK, the asset library and every template, run in
real headless Godot.

The Godot cases look for the editor binary in $COUCHMIX_GODOT, then on PATH
(godot-4.7.2, godot4, godot), then in ~/.local/share/godot-4.7.2/. They skip
when none is found. They fail on any SCRIPT ERROR / Parse Error / ERROR: line,
the same tokens studio.verify's jail smoke boot rejects. Games find the Toybox
through $COUCHMIX_TOYBOX, so each case points it at console/toybox or at an
empty directory (the Toybox not mounted).
"""

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from test_toybox_assets import ASSETS, expand, manifest_paths

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOYBOX = os.path.join(CONSOLE, "toybox")
SDK = os.path.join(TOYBOX, "sdk", "couchmix_sdk.gd")
TEMPLATES = os.path.join(TOYBOX, "templates")
GODOT_VERSION = "4.7"
ERROR_TOKENS = ("SCRIPT ERROR:", "Parse Error:", "ERROR:")

SERVICE = os.path.join(CONSOLE, "studio", "service.py")
SPEC_ANIMS = ("idle", "run", "jump", "slash", "punch", "dodge", "dance", "hit", "die", "drive")


def prompt_limits():
    """How much of the guide and the manifest studio.service._build_agent_prompt
    hands the agent: whatever doesn't fit is cut off mid-file."""
    with open(SERVICE, encoding="utf-8") as f:
        src = f.read()
    guide = re.search(r"\bguide\[:(\d+)\]", src)
    manifest = re.search(r"\btoybox_summary\[:(\d+)\]", src)
    return (int(guide.group(1)) if guide else None, int(manifest.group(1)) if manifest else None)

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

# Loads every manifest asset through the SDK with the Toybox mounted, then
# plays every shared clip on every character with a prop in each socket.
ASSET_PROBE_GD = r"""extends Node3D

var spec: Dictionary
var failures: PackedStringArray = []
var chars: Array[Node3D] = []
var anims: Array = []
var frame := 0
var hands_before: Array[Vector3] = []


func check(cond: bool, what: String) -> void:
	if not cond:
		failures.append(what)


func _ready() -> void:
	spec = JSON.parse_string(FileAccess.get_file_as_string("res://assets.json"))
	anims = spec["animations"]
	check(Couchmix.has_toybox(), "has_toybox")
	var counts := [0, 0, 0, 0, 0]
	for path in spec["models"]:
		var m := Couchmix.load_model(path)
		check(m != null, "load_model " + path)
		if m != null:
			check(not m.find_children("*", "MeshInstance3D", true, false).is_empty(), "no mesh in " + path)
			m.free()
			counts[0] += 1
	var again := Couchmix.load_model(spec["models"][0])
	check(again != null, "a cached model instances again")
	if again != null:
		again.free()
	for path in spec["textures"]:
		var t := Couchmix.load_texture(path)
		check(t != null and t.get_width() > 0, "load_texture " + path)
		if t != null:
			counts[1] += 1
	for path in spec["audio"]:
		var a := Couchmix.load_sfx(path)
		check(a != null and a.get_length() > 0.0, "load_sfx " + path)
		if a != null:
			counts[2] += 1
	for path in spec["fonts"]:
		var f := Couchmix.load_font(path)
		check(f != null and f.get_height(32) > 0.0, "load_font " + path)
		if f != null:
			counts[3] += 1
	check(Couchmix.atlas_tile("tilesets/tiny_dungeon.png", Vector2i(1, 1), Vector2i(16, 16)) != null, "atlas_tile")
	check(Couchmix.toybox_files("env/arena", "glb").size() > 5, "toybox_files")

	var want := anims.duplicate()
	want.sort()
	for cname in spec["characters"]:
		var ch := Couchmix.load_character(cname)
		check(ch != null, "load_character " + cname)
		if ch == null:
			continue
		counts[4] += 1
		add_child(ch)
		ch.position = Vector3(3.0 * chars.size(), 0, 0)
		var ap := Couchmix.get_anim_player(ch)
		check(ap != null, "AnimationPlayer on " + cname)
		var have := Array(ap.get_animation_list())
		have.sort()
		check(have == want, "clips on %s: %s" % [cname, have])
		var skel := ch.find_children("*", "Skeleton3D", true, false)[0] as Skeleton3D
		check(skel.get_bone_count() == 41, "%s has %d bones" % [cname, skel.get_bone_count()])
		for sock in spec["sockets"]:
			var prop := Couchmix.load_model(spec["socket_props"][sock])
			var node := Couchmix.attach_to_socket(ch, sock, prop)
			var att := node as BoneAttachment3D
			check(att != null and att.bone_name == spec["sockets"][sock] and prop.get_parent() == att,
				"socket %s on %s" % [sock, cname])
			check(Couchmix.get_socket(ch, sock) == node, "socket %s is reused" % sock)
		chars.append(ch)

	var ap0 := Couchmix.get_anim_player(chars[0])
	for clip in anims:
		var looping: bool = spec["looping"].has(clip)
		check((ap0.get_animation(clip).loop_mode == Animation.LOOP_LINEAR) == looping, "loop mode of " + clip)
	for alias in ["cheer", "attack", "roll", "death", "jog"]:
		check(Couchmix.play_anim(chars[0], alias), "alias " + alias)
	var bare := Couchmix.load_character("knight", false)
	check(bare.find_children("*", "BoneAttachment3D", true, false).is_empty(), "gear=false strips the helmet")
	bare.free()
	var geared := Couchmix.load_character("knight")
	check(not geared.find_children("*", "BoneAttachment3D", true, false).is_empty(), "the knight wears its helmet")
	geared.free()
	Couchmix.tint_model(chars[1], Color.RED)
	var rig := Couchmix.build_character_rig(Color.RED)
	var rs := Couchmix.attach_to_socket(rig, "hand_r", Couchmix.load_model("props/weapons/sword.glb"))
	check(rs != null and rs.name == "hand_r", "primitive rig socket")
	rig.free()
	check(Couchmix.play_music("music/party.ogg") != null, "play_music")
	check(Couchmix.play_music("music/party.ogg") != null, "play_music again keeps playing")
	Couchmix.play_sfx("sfx/game/coin.ogg")
	Couchmix.play_sfx("jump")
	print("ASSET LOADED models=%d textures=%d audio=%d fonts=%d characters=%d" % counts)


func _process(_delta: float) -> void:
	frame += 1
	var n := anims.size()
	if frame <= 2 * n:
		if frame % 2 == 1:
			for ch in chars:
				check(Couchmix.play_anim(ch, anims[(frame - 1) / 2], "idle", 0.0), "play_anim " + anims[(frame - 1) / 2])
	elif frame == 2 * n + 1:
		for ch in chars:
			Couchmix.play_anim(ch, "run")
	elif frame == 2 * n + 20:
		for ch in chars:
			hands_before.append(Couchmix.get_socket(ch, "hand_r").global_position)
	elif frame == 2 * n + 35:
		# The shared clips drive every character's own skeleton.
		for i in range(chars.size()):
			var moved := Couchmix.get_socket(chars[i], "hand_r").global_position.distance_to(hands_before[i])
			check(moved > 0.01, "%s: hand_r follows the run animation (moved %f)" % [chars[i].name, moved])
			check(Couchmix.get_anim_player(chars[i]).current_animation == "run", "run keeps looping")
		Couchmix.stop_music()
	elif frame == 2 * n + 50:
		for line in failures:
			print("ASSET FAIL ", line)
		print("ASSET DONE failures=%d" % failures.size())
		get_tree().quit(1 if failures.size() > 0 else 0)
"""

# The Toybox isn't mounted: every loader returns null, nothing errors, and
# the built-in fallbacks still work.
DEGRADE_PROBE_GD = r"""extends Node

var failures: PackedStringArray = []
var frame := 0


func check(cond: bool, what: String) -> void:
	if not cond:
		failures.append(what)


func _ready() -> void:
	check(not Couchmix.has_toybox(), "has_toybox")
	check(Couchmix.toybox_path("characters/knight.glb") == "", "toybox_path")
	check(Couchmix.toybox_files("env/arena").is_empty(), "toybox_files")
	check(Couchmix.load_model("env/platformer/coin_gold.glb") == null, "load_model")
	check(Couchmix.load_character("knight") == null, "load_character")
	check(Couchmix.load_character("nobody") == null, "load_character unknown")
	check(Couchmix.load_texture("ui/star.png") == null, "load_texture")
	check(Couchmix.atlas_tile("tilesets/tiny_town.png", Vector2i.ZERO, Vector2i(16, 16)) == null, "atlas_tile")
	check(Couchmix.load_sfx("sfx/game/coin.ogg") == null, "load_sfx")
	check(Couchmix.load_music("music/party.ogg") == null, "load_music")
	check(Couchmix.play_music("music/party.ogg") == null, "play_music")
	check(Couchmix.load_font("fonts/future.ttf") == null, "load_font")
	check(not Couchmix.play_anim(null, "run"), "play_anim(null)")
	check(Couchmix.get_anim_player(null) == null, "get_anim_player(null)")
	check(Couchmix.attach_to_socket(null, "hand_r", null) == null, "attach_to_socket(null)")
	Couchmix.tint_model(null, Color.RED)
	Couchmix.clear_socket(null, "head")
	Couchmix.stop_music()
	Couchmix.play_sfx("sfx/game/coin.ogg")
	check(Couchmix._kind_stream("jump") is AudioStreamWAV, "built-in sounds fall back to synth")
	Couchmix.play_sfx("jump")
	var rig := Couchmix.build_character_rig(Color.RED)
	add_child(rig)
	var prop := Node3D.new()
	check(Couchmix.attach_to_socket(rig, "head", prop) == rig.get_node("head"), "primitive rig sockets")
	check(Couchmix.make_label("hi", 32, Color.WHITE, Couchmix.load_font("fonts/future.ttf")) != null, "make_label")


func _process(_delta: float) -> void:
	frame += 1
	if frame == 30:
		for line in failures:
			print("DEGRADE FAIL ", line)
		print("DEGRADE DONE failures=%d" % failures.size())
		get_tree().quit(1 if failures.size() > 0 else 0)
"""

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
        guide_limit, manifest_limit = prompt_limits()
        if guide_limit is not None:
            self.assertLessEqual(len(self.guide), guide_limit,
                                 "studio/service.py cuts the guide off: raise its guide[:N] slice")
        if manifest_limit is not None:
            self.assertLessEqual(len(self.raw), manifest_limit,
                                 "studio/service.py cuts the manifest off: raise its toybox_summary[:N] slice")
        # Concise either way: they go into every build prompt.
        self.assertLessEqual(len(self.raw), 12000)
        self.assertLessEqual(len(self.guide), 4500)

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
        # Every asset path the manifest names exists (test_toybox_assets checks
        # the reverse, and the sources), and the old "no assets" claims are gone.
        for rel in manifest_paths(self.manifest):
            self.assertTrue(os.path.isfile(os.path.join(ASSETS, rel)), rel)
        for text in (self.raw, self.guide, self.sdk):
            self.assertNotIn("procedural-only", text)
            self.assertNotIn("No asset files", text)
            self.assertNotIn("ships no", text)

    def test_spec_animations_and_sockets_are_advertised(self):
        chars = self.manifest["assets"]["characters"]
        for anim in SPEC_ANIMS:
            self.assertIn(anim, chars["animations"].split())
        self.assertEqual(sorted(chars["sockets"]), sorted(self.manifest["character_rig"]["sockets"]))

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
        # An empty dir: the Toybox isn't mounted unless a case says so.
        self.no_toybox = os.path.join(self.tmp, "no-toybox")
        os.makedirs(self.no_toybox)
        self.env = dict(os.environ,
                        XDG_DATA_HOME=os.path.join(xdg, "data"),
                        XDG_CONFIG_HOME=os.path.join(xdg, "config"),
                        XDG_CACHE_HOME=os.path.join(xdg, "cache"),
                        COUCHMIX_TOYBOX=self.no_toybox)

    def run_godot(self, project, *args, timeout=180, toybox=None):
        env = dict(self.env, COUCHMIX_TOYBOX=toybox) if toybox else self.env
        r = subprocess.run([self.godot, "--headless", "--path", project, *args],
                           capture_output=True, text=True, timeout=timeout, env=env)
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
            for mounted in (True, False):
                with self.subTest(template=name, toybox=mounted):
                    ws = os.path.join(self.tmp, "tpl", f"{name}-{mounted}")
                    shutil.copytree(os.path.join(TEMPLATES, name), ws)
                    shutil.copyfile(SDK, os.path.join(ws, "couchmix_sdk.gd"))
                    # About 4 s of play: the bots move, dash, collide and score,
                    # with Toybox models, sprites and sounds or with the fallbacks.
                    rc, out = self.run_godot(ws, "--fixed-fps", "60", "--quit-after", "240",
                                             toybox=TOYBOX if mounted else None)
                    self.assert_clean(rc, out)
                    if not mounted:
                        self.assertIn("the Toybox isn't mounted", out)

    def asset_spec(self):
        with open(os.path.join(TOYBOX, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        paths = manifest_paths(manifest)
        chars = manifest["assets"]["characters"]
        return {
            "models": sorted(p for p in paths if p.endswith(".glb") and not p.startswith("characters/")),
            "textures": sorted(p for p in paths if p.endswith(".png")),
            "audio": sorted(p for p in paths if p.endswith(".ogg")),
            "fonts": sorted(p for p in paths if p.endswith(".ttf")),
            "characters": sorted(n for pat in chars["names"].split() for n in expand(pat)),
            "animations": chars["animations"].split(),
            "looping": chars["looping"].split(),
            "sockets": chars["sockets"],
            "socket_props": {"hand_r": "props/weapons/sword.glb", "hand_l": "props/shields/round_offhand.glb",
                             "head": "props/hats/mage_hat.glb", "back": "props/capes/knight_cape.glb"},
        }

    def test_every_toybox_asset_loads_at_runtime(self):
        spec = self.asset_spec()
        d = self.project("assets", main_scene="res://probe.tscn",
                         files={"probe.gd": ASSET_PROBE_GD, "probe.tscn": PROBE_TSCN.replace('"Node"', '"Node3D"'),
                                "assets.json": json.dumps(spec)})
        frames = 2 * len(spec["animations"]) + 60
        rc, out = self.run_godot(d, "--fixed-fps", "60", "--quit-after", str(frames + 120),
                                 timeout=600, toybox=TOYBOX)
        self.assertIn("ASSET DONE failures=0", out, out[-6000:])
        loaded = re.search(r"ASSET LOADED models=(\d+) textures=(\d+) audio=(\d+) fonts=(\d+) characters=(\d+)", out)
        self.assertIsNotNone(loaded, out[-3000:])
        self.assertEqual([int(x) for x in loaded.groups()],
                         [len(spec[k]) for k in ("models", "textures", "audio", "fonts", "characters")])
        self.assert_clean(rc, out)

    def test_loaders_degrade_without_the_toybox(self):
        d = self.project("degrade", main_scene="res://probe.tscn",
                         files={"probe.gd": DEGRADE_PROBE_GD, "probe.tscn": PROBE_TSCN})
        rc, out = self.run_godot(d, "--fixed-fps", "60", "--quit-after", "120")
        self.assertIn("DEGRADE DONE failures=0", out, out)
        self.assert_clean(rc, out)

    def test_sdk_input_shake_and_sfx_behaviour(self):
        d = self.project("probe", main_scene="res://probe.tscn",
                         files={"probe.gd": PROBE_GD, "probe.tscn": PROBE_TSCN})
        rc, out = self.run_godot(d, "--fixed-fps", "60", "--quit-after", "600")
        self.assertIn("PROBE DONE failures=0", out, out)
        self.assert_clean(rc, out)


if __name__ == "__main__":
    unittest.main()
