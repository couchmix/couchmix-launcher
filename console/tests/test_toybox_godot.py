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

from test_toybox_assets import ASSETS, creature_names, expand, manifest_paths

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOYBOX = os.path.join(CONSOLE, "toybox")
SDK = os.path.join(TOYBOX, "sdk", "couchmix_sdk.gd")
TEMPLATES = os.path.join(TOYBOX, "templates")
GODOT_VERSION = "4.7"
ERROR_TOKENS = ("SCRIPT ERROR:", "Parse Error:", "ERROR:")

SERVICE = os.path.join(CONSOLE, "studio", "service.py")
SPEC_ANIMS = ("idle", "run", "jump", "slash", "punch", "dodge", "dance", "hit", "die", "drive",
              "swim", "climb", "crouch", "sneak", "wave", "cheer", "sit")
# Clips where the head must stay above the hips, and (a subset) where the
# feet must stay on the ground: the retarget/merge checks in Godot.
UPRIGHT_CLIPS = ["idle", "walk", "run", "dance", "drive", "wave", "cheer", "talk", "sprint", "carry",
                 "zombie_walk", "fold_arms", "yes", "no", "crouch", "sneak", "sit_chair", "taunt", "idle_combat",
                 "swim_idle", "push"]
# Clips retarget.py made from Quaternius's library (see tools/build.py).
RETARGETED_CLIPS = ["dance", "swim", "swim_idle", "drive", "talk", "push", "roll", "sprint", "climb", "carry",
                    "zombie_walk", "slide", "fold_arms", "yes", "no"]
STANDING_CLIPS = ["idle", "dance", "wave", "cheer", "talk", "fold_arms", "yes", "no", "idle_combat", "taunt"]


def prompt_limits():
    """How much of the guide and the Toybox summary studio.service._build_agent_prompt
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
		check(skel.get_bone_count() in [23, 41], "%s has %d bones" % [cname, skel.get_bone_count()])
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
	check_rig_quality()
	check_sequences()
	check_minis()
	check_creatures()
	check_looks()
	print("ASSET LOADED models=%d textures=%d audio=%d fonts=%d characters=%d" % counts)


# Every clip on both rig variants (the 41-bone 1.0 knight, the 23-bone 2.0
# ranger), sampled through each clip, after another clip played: no NaN, the
# retargeted clips keep every limb's length (only rotations, and the hips'
# offset, are keyed; KayKit's own clips squash and stretch on purpose, and a
# clip that follows one mustn't keep its stretch), the head stays above the
# hips in the upright clips and the feet stay on the ground in the standing ones.
func check_rig_quality() -> void:
	for cname in ["knight", "ranger"]:
		var ch := Couchmix.load_character(cname)
		add_child(ch)
		ch.position = Vector3(0, 0, -20)
		var ap := Couchmix.get_anim_player(ch)
		var skel := ch.find_children("*", "Skeleton3D", true, false)[0] as Skeleton3D
		var rest_len := {}
		for b in range(skel.get_bone_count()):
			var par := skel.get_bone_parent(b)
			if par >= 0 and skel.get_bone_name(par) != "root":
				rest_len[b] = skel.get_bone_global_rest(b).origin.distance_to(skel.get_bone_global_rest(par).origin)
		var hips := skel.find_bone("hips")
		var head := skel.find_bone("head")
		var feet := [skel.find_bone("foot.l"), skel.find_bone("foot.r"), skel.find_bone("toes.l"), skel.find_bone("toes.r")]
		var scale_y := skel.global_transform.basis.get_scale().y
		for clip in anims:
			var length := ap.get_animation(clip).length
			for frac in [0.0, 0.3, 0.6, 0.95]:
				ap.play(clip, 0.0)
				ap.seek(length * frac, true)
				var bad := ""
				for b in (rest_len if spec["retargeted"].has(clip) else {}):
					var l := skel.get_bone_global_pose(b).origin.distance_to(skel.get_bone_global_pose(skel.get_bone_parent(b)).origin)
					if is_nan(l) or absf(l - float(rest_len[b])) > 0.01 + 0.02 * float(rest_len[b]):
						bad = "%s %.3f vs %.3f" % [skel.get_bone_name(b), l, rest_len[b]]
				check(bad == "", "%s/%s at %.2f: bone length changed (%s)" % [cname, clip, frac, bad])
				var hy := skel.get_bone_global_pose(head).origin.y * scale_y
				var py := skel.get_bone_global_pose(hips).origin.y * scale_y
				if spec["upright"].has(clip):
					check(hy > py + 0.2, "%s/%s at %.2f: head (%.2f) not above hips (%.2f)" % [cname, clip, frac, hy, py])
				if spec["standing"].has(clip):
					var low := 99.0
					for f in feet:
						low = minf(low, skel.get_bone_global_pose(f).origin.y * scale_y)
					check(low > -0.15 and low < 0.35, "%s/%s at %.2f: feet off the ground (%.2f)" % [cname, clip, frac, low])
		ch.queue_free()


# A clip played after another looks exactly as it does on a fresh model: the
# bones it doesn't key don't keep the last clip's pose (deterministic mixer).
func pose_of(model: Node3D) -> Array:
	var out := []
	for n in model.find_children("*", "Node3D", true, false):
		out.append((n as Node3D).transform.origin)
		if n is Skeleton3D:
			var sk := n as Skeleton3D
			for b in range(sk.get_bone_count()):
				out.append(sk.get_bone_global_pose(b).origin)
	return out


func check_sequence(what: String, fresh: Node3D, used: Node3D, firsts: Array, seconds: Array) -> void:
	add_child(fresh)
	add_child(used)
	var apf := Couchmix.get_anim_player(fresh)
	var apu := Couchmix.get_anim_player(used)
	var worst := 0.0
	var pair := ""
	for a in firsts:
		for b in seconds:
			if a == b:
				continue
			apf.stop()
			apf.play(b, 0.0)
			apf.seek(apf.get_animation(b).length * 0.4, true)
			apu.stop()
			apu.play(a, 0.0)
			apu.seek(apu.get_animation(a).length, true)
			apu.play(b, 0.0)
			apu.seek(apu.get_animation(b).length * 0.4, true)
			var p1 := pose_of(fresh)
			var p2 := pose_of(used)
			for i in range(mini(p1.size(), p2.size())):
				var d: float = (p1[i] as Vector3).distance_to(p2[i] as Vector3)
				if d > worst:
					worst = d
					pair = "%s->%s" % [a, b]
	check(worst < 0.01, "%s: a clip keeps the last clip's pose (%s off by %.3f)" % [what, pair, worst])
	fresh.queue_free()
	used.queue_free()


func check_sequences() -> void:
	var seconds := ["idle", "walk", "dance", "wave", "talk", "swim", "drive", "yes", "cheer", "sit", "block"]
	for cname in ["knight", "ranger"]:
		check_sequence(cname, Couchmix.load_character(cname), Couchmix.load_character(cname), anims, seconds)
	var minis: Array = spec["mini_animations"]
	check_sequence("mini_knight", Couchmix.load_character("mini_knight"), Couchmix.load_character("mini_knight"), minis, minis)
	for cname in spec["creatures"]:
		var clips: Array = spec["creatures"][cname]
		check_sequence(cname, Couchmix.load_creature(cname), Couchmix.load_creature(cname), clips, clips)


func check_minis() -> void:
	var want: Array = spec["mini_animations"].duplicate()
	want.sort()
	for mname in spec["minis"]:
		var m := Couchmix.load_character(mname)
		check(m != null, "load_character " + mname)
		if m == null:
			continue
		add_child(m)
		var have := Array(Couchmix.get_anim_player(m).get_animation_list())
		have.sort()
		check(have == want, "clips on %s: %s" % [mname, have])
		var sock := Couchmix.attach_to_socket(m, "hand_r", Node3D.new()) as BoneAttachment3D
		check(sock != null and sock.bone_name == "arm-right", "mini hand_r socket")
		for clip in want:
			check(Couchmix.play_anim(m, clip, "idle"), "%s plays %s" % [mname, clip])
		m.queue_free()


func check_creatures() -> void:
	for cname in spec["creatures"]:
		var c := Couchmix.load_creature(cname)
		check(c != null, "load_creature " + cname)
		if c == null:
			continue
		add_child(c)
		c.position = Vector3(0, 0, 20)
		var ap := Couchmix.get_anim_player(c)
		var have := Array(ap.get_animation_list())
		var want: Array = spec["creatures"][cname]
		have.sort()
		var w := want.duplicate()
		w.sort()
		check(have == w, "clips on %s: %s" % [cname, have])
		check(ap.autoplay != "", cname + " starts a clip")
		for clip in want:
			check(Couchmix.play_anim(c, clip), "%s plays %s" % [cname, clip])
			ap.seek(ap.get_animation(clip).length * 0.5, true)
		if ap.has_animation("idle"):
			check(ap.get_animation("idle").loop_mode == Animation.LOOP_LINEAR, cname + " idle loops")
		check(not c.find_children("*", "MeshInstance3D", true, false).is_empty(), cname + " has meshes")
		c.queue_free()
	check(Couchmix.load_creature("unicorn") == null, "unknown creature")


# Skies, materials and shaders: they load and parse at runtime, no import.
func check_looks() -> void:
	for sky in spec["skies"]:
		var we := Couchmix.set_sky(sky, 1.0, self)
		check(we != null and we.environment.sky != null, "set_sky " + sky)
		if we != null and sky != "clouds":
			var pano := we.environment.sky.sky_material as PanoramaSkyMaterial
			check(pano != null and pano.panorama.get_width() == 2048, "panorama " + sky)
	check(find_children("*", "WorldEnvironment", true, false).size() == 1, "set_sky reuses its WorldEnvironment")
	var box := MeshInstance3D.new()
	box.mesh = BoxMesh.new()
	add_child(box)
	for mat_name in spec["materials"]:
		var mat := Couchmix.load_material(mat_name, 2.0)
		check(mat != null and mat.albedo_texture != null and mat.albedo_texture.get_width() == 512, "load_material " + mat_name)
		if mat != null:
			check(mat.normal_enabled and mat.roughness_texture != null and mat.uv1_triplanar, "maps of " + mat_name)
			box.material_override = mat
	var model := Couchmix.load_model("env/platformer/coin_gold.glb")
	add_child(model)
	var sprite := Sprite2D.new()
	sprite.texture = Couchmix.load_texture("sprites/space/player_ship1_blue.png")
	add_child(sprite)
	for sh in spec["shaders"]:
		if sh.begins_with("sky_"):
			continue
		var target: Node = sprite if sh.ends_with("_2d") else model
		var m := Couchmix.apply_shader(target, sh, {})
		check(m != null and not m.shader.get_shader_uniform_list().is_empty(), "apply_shader " + sh)
	Couchmix.apply_shader(model, "dissolve", {"progress": 0.5})
	Couchmix.set_shader_param(model, "progress", 0.25)
	var mats: Array = model.get_meta("couchmix_shader_materials")
	check(mats.size() >= 1 and is_equal_approx(float(mats[0].get_shader_parameter("progress")), 0.25), "set_shader_param")
	Couchmix.flash_model(model, Color.RED, 0.05)
	# The replacing shaders keep each surface's own color and texture (the
	# Quaternius creatures are colored by material, not by texture).
	var dragon := Couchmix.load_creature("dragon")
	add_child(dragon)
	Couchmix.apply_shader(dragon, "toon")
	Couchmix.apply_shader(dragon, "dissolve", {"progress": 0.2})
	var colors := {}
	for n in dragon.find_children("*", "MeshInstance3D", true, false):
		var mi := n as MeshInstance3D
		var srcs: Array = mi.get_meta("couchmix_src_mats")
		for i in range(mi.mesh.get_surface_count()):
			var sm := mi.get_active_material(i) as ShaderMaterial
			var src := srcs[i] as BaseMaterial3D
			check(sm != null and sm.shader.code.contains("progress"), "dissolve on every dragon surface")
			if sm != null and src != null:
				check(Color(sm.get_shader_parameter("albedo")).is_equal_approx(src.albedo_color), "the dragon keeps its color")
				check(sm.get_shader_parameter("albedo_texture") == src.albedo_texture, "the dragon keeps its texture")
				colors[src.albedo_color.to_html()] = true
	check(colors.size() > 1, "the dragon has its colors (%s)" % [colors.keys()])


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
	check(Couchmix.load_creature("cat") == null, "load_creature")
	check(Couchmix.load_character("mini_knight") == null, "load_character mini")
	check(Couchmix.set_sky("day") == null, "set_sky")
	check(find_children("*", "WorldEnvironment", true, false).is_empty(), "set_sky leaves the scene alone")
	check(Couchmix.load_material("grass") == null, "load_material")
	var bare := Node3D.new()
	check(Couchmix.apply_shader(bare, "toon") == null, "apply_shader")
	bare.free()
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
	Couchmix.flash_model(rig, Color.WHITE, 0.05)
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

# Every Toybox shader on something drawn, in a real renderer.
SHADER_PROBE_GD = r"""extends Node3D

var frame := 0
var compiled := 0


func _ready() -> void:
	print("SHADER PROBE renderer=", RenderingServer.get_current_rendering_method())
	var cam := Camera3D.new()
	add_child(cam)
	cam.position = Vector3(0, 1, 4)
	var light := DirectionalLight3D.new()
	add_child(light)
	var x := -4.0
	for f in Couchmix.toybox_files("shaders", "gdshader"):
		var name := f.get_file().get_basename()
		if name.begins_with("sky_"):
			Couchmix.set_sky("clouds", 1.0, self)
			compiled += 1
			continue
		if name.ends_with("_2d"):
			var s := Sprite2D.new()
			s.texture = Couchmix.load_texture("sprites/space/player_ship1_blue.png")
			s.position = Vector2(100 + compiled * 60, 100)
			add_child(s)
			if Couchmix.apply_shader(s, name) != null:
				compiled += 1
		else:
			var m := Couchmix.load_character("knight") if name == "outline" else Couchmix.load_model("env/platformer/crate.glb")
			add_child(m)
			m.position = Vector3(x, 0, 0)
			x += 1.2
			if Couchmix.apply_shader(m, name) != null:
				compiled += 1
	var lava := MeshInstance3D.new()
	lava.mesh = BoxMesh.new()
	lava.material_override = Couchmix.load_material("lava")
	add_child(lava)
	Couchmix.set_sky("day", 1.0, self)


func _process(_delta: float) -> void:
	frame += 1
	if frame == 10:
		print("SHADER PROBE DONE compiled=%d" % compiled)
		get_tree().quit()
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

    def test_manifest_summary_and_guide_fit_in_the_agent_prompt(self):
        guide_limit, summary_limit = prompt_limits()
        summary = json.dumps(self.manifest["summary"], ensure_ascii=False, separators=(",", ":"))
        self.assertIsNotNone(guide_limit)
        self.assertIsNotNone(summary_limit)
        self.assertLessEqual(len(self.guide), guide_limit,
                             "studio/service.py cuts the guide off: raise its guide[:N] slice")
        self.assertLessEqual(len(summary), summary_limit,
                             "studio/service.py cuts the summary off: raise its toybox_summary[:N] slice")
        # Concise either way: they go into every build prompt. The full
        # catalog stays out of it, for the agent to read on demand.
        self.assertLessEqual(len(summary), 6000)
        self.assertLessEqual(len(self.guide), 5000)
        self.assertGreater(len(self.raw), len(summary) * 3)

    def test_the_prompt_carries_the_summary_and_the_catalog_path(self):
        import types
        from studio import service
        stub = types.SimpleNamespace(toybox_dir=TOYBOX)
        prompt = service.StudioService._build_agent_prompt(stub, mode="create", user_prompt="dino race",
                                                           title="Dino", players=2)
        self.assertIn(json.dumps(self.manifest["summary"], ensure_ascii=False, separators=(",", ":")), prompt)
        self.assertIn(os.path.join(TOYBOX, "manifest.json"), prompt)
        self.assertNotIn('"heights"', prompt)  # the catalog itself isn't pasted in
        self.assertIn("load_creature", prompt)

    def test_summary_names_match_the_catalog(self):
        summary, assets = self.manifest["summary"], self.manifest["assets"]
        chars = assets["characters"]
        self.assertEqual(summary["animations"], chars["animations"])
        self.assertEqual(summary["mini_animations"], chars["mini"]["animations"])
        self.assertIn(chars["names"], summary["characters"])
        self.assertIn(chars["mini"]["names"], summary["characters"])
        self.assertEqual(summary["creatures"].split(": ", 1)[1].split(" (")[0].split(), creature_names(self.manifest))
        self.assertEqual(sorted(summary["skies"].split(": ", 1)[1].split()),
                         sorted(assets["skies/*.jpg"]["files"].split() + ["clouds"]))
        self.assertEqual(summary["materials"].split(": ", 1)[1].split(), assets["materials"]["names"].split())
        self.assertEqual(summary["shaders"].split(": ", 1)[1].split(),
                         [s for s in assets["shaders/*.gdshader"]["files"].split() if not s.startswith("sky_")])
        self.assertEqual(summary["sdk"], self.manifest["sdk"]["methods"])
        for key in assets["models"]:
            self.assertIn(key[:-6] + "(", summary["models"])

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
        for anim in ("idle", "walk", "run", "sit", "drive", "crouch", "die"):
            self.assertIn(anim, chars["mini"]["animations"].split())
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
        assets = manifest["assets"]
        chars = assets["characters"]
        creatures = {}
        for clips, names in assets["creatures/*.glb"]["clips"].items():
            for n in (n for pat in names.split() for n in expand(pat)):
                creatures[n] = clips.split()
        return {
            "models": sorted(p for p in paths if p.endswith(".glb") and not p.startswith(("characters/", "creatures/"))),
            "textures": sorted(p for p in paths if p.endswith((".png", ".jpg"))),
            "audio": sorted(p for p in paths if p.endswith(".ogg")),
            "fonts": sorted(p for p in paths if p.endswith(".ttf")),
            "characters": sorted(n for pat in chars["names"].split() for n in expand(pat)),
            "animations": chars["animations"].split(),
            "looping": chars["looping"].split(),
            "sockets": chars["sockets"],
            "socket_props": {"hand_r": "props/weapons/sword.glb", "hand_l": "props/shields/round_offhand.glb",
                             "head": "props/hats/mage_hat.glb", "back": "props/capes/knight_cape.glb"},
            "minis": sorted(n for pat in chars["mini"]["names"].split() for n in expand(pat)),
            "mini_animations": chars["mini"]["animations"].split(),
            "creatures": creatures,
            "skies": assets["skies/*.jpg"]["files"].split() + ["clouds"],
            "materials": assets["materials"]["names"].split(),
            "shaders": assets["shaders/*.gdshader"]["files"].split(),
            "upright": UPRIGHT_CLIPS,
            "retargeted": RETARGETED_CLIPS,
            "standing": STANDING_CLIPS,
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
        # Every clip's tracks find their bones on every character of its family.
        self.assertNotIn("couldn't resolve track", out)
        self.assert_clean(rc, out)

    def test_shaders_compile_in_both_renderers(self):
        # The dummy renderer of a headless run only parses shaders (the asset
        # probe above catches parse errors); a real one compiles them. Under
        # Xvfb with Mesa (llvmpipe GL, lavapipe Vulkan) both console renderers do.
        xvfb = shutil.which("xvfb-run")
        if not xvfb:
            self.skipTest("no xvfb-run: only the headless parse check ran")
        shaders = sorted(f for f in os.listdir(os.path.join(ASSETS, "shaders")) if f.endswith(".gdshader"))
        d = self.project("shaders", main_scene="res://probe.tscn",
                         files={"probe.gd": SHADER_PROBE_GD, "probe.tscn": PROBE_TSCN.replace('"Node"', '"Node3D"')})
        for method in ("gl_compatibility", "mobile"):
            with self.subTest(renderer=method):
                r = subprocess.run([xvfb, "-a", self.godot, "--path", d, "--rendering-method", method,
                                    "--audio-driver", "Dummy", "--quit-after", "30"],
                                   capture_output=True, text=True, timeout=300,
                                   env=dict(self.env, COUCHMIX_TOYBOX=TOYBOX))
                out = r.stdout + r.stderr
                if "SHADER PROBE renderer=" not in out:
                    self.skipTest(f"{method} didn't start under Xvfb: {out[-1500:]}")
                self.assertIn(f"renderer={method}", out)
                self.assertIn(f"SHADER PROBE DONE compiled={len(shaders)}", out, out[-4000:])
                errors = [ln for ln in error_lines(out) if "SHADER ERROR" in ln or "compilation failed" in ln
                          or "SCRIPT ERROR" in ln]
                self.assertEqual(errors, [], out[-4000:])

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
