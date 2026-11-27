extends Node
## CouchmixSDK (autoload: Couchmix) — Godot 4.7 living-room game helper.
## Provides 1-4P controller input, rumble, camera shake, safe-area TV HUD,
## SFX, music, /save JSON persistence, primitive-mesh 3D character rigs, and
## runtime loaders for the Console Toybox's CC0 asset library.
##
## The Toybox (assets/ under /run/couchmix/toybox, or $COUCHMIX_TOYBOX) holds
## .glb models, rigged characters sharing one humanoid Skeleton3D and one
## AnimationLibrary, sprites, tilesets, UI art, fonts, SFX and music. There's
## no editor import step on the console, so everything is loaded at runtime
## (GLTFDocument, Image, AudioStream*.load_from_file, FontFile). Every loader
## returns null (and warns once) when the Toybox isn't mounted or the file is
## missing: always keep a primitive-mesh / _draw() fallback.

const PLAYER_COLORS := [
	Color("#FF5A2C"),  # P1 Signal Orange
	Color("#38BDF8"),  # P2 Sky Cyan
	Color("#34D399"),  # P3 Emerald
	Color("#FBBF24"),  # P4 Amber Gold
]

const SOCKET_NAMES := ["hand_r", "hand_l", "head", "back"]

const TOYBOX_MOUNT := "/run/couchmix/toybox"
const ANIM_LIBRARY := "animations/humanoid.glb"
# Every Toybox character shares one 41-bone KayKit humanoid rig.
const CHARACTERS := ["knight", "barbarian", "mage", "rogue", "rogue_hooded",
	"skeleton_minion", "skeleton_warrior", "skeleton_mage", "skeleton_rogue"]
# Socket -> bone of that rig. The Toybox's props/ were cut from characters
# holding or wearing them, so they sit right with no offset.
const SOCKET_BONES := {"hand_r": "handslot.r", "hand_l": "handslot.l", "head": "head", "back": "chest"}
const LOOPING_ANIMS := ["idle", "idle_combat", "walk", "walk_back", "run", "strafe_left",
	"strafe_right", "jump_air", "block", "dance", "drive", "sit", "taunt"]
const ANIM_ALIASES := {"cheer": "dance", "attack": "slash", "roll": "dodge", "death": "die",
	"jog": "run", "sprint": "run", "fall": "jump_air", "sitting": "sit", "hurt": "hit"}
# play_sfx kind -> the Toybox sample it plays when the Toybox is mounted.
const SFX_SAMPLES := {
	"jump": "sfx/game/jump.ogg",
	"hit": "sfx/impact/punch.ogg",
	"score": "sfx/game/score.ogg",
	"explosion": "sfx/game/explosion.ogg",
	"win": "music/jingles/nes_00.ogg",
	"click": "sfx/ui/click.ogg",
}

# Players 1 and 2 have keyboard keys, so they're sampled even without a pad.
const KEYBOARD_PLAYERS := 2
const ACTION_BITS := {"a": 1, "b": 2, "x": 4, "y": 8, "start": 16}

# kind -> [duration_s, start_hz, end_hz, noise_mix]
const SFX_PARAMS := {
	"jump": [0.14, 280.0, 760.0, 0.0],
	"hit": [0.12, 180.0, 70.0, 0.45],
	"score": [0.18, 520.0, 1040.0, 0.0],
	"explosion": [0.28, 120.0, 32.0, 0.75],
	"win": [0.32, 440.0, 880.0, 0.0],
	"click": [0.07, 600.0, 720.0, 0.0],
}
const SFX_RATE := 22050
const SFX_VOICES := 6
# The same sound started again within this window (several hits in one
# frame, say) plays once instead of stacking up.
const SFX_REPEAT_MS := 40

var _buttons_now := PackedInt32Array()
var _buttons_prev := PackedInt32Array()
var _phys_buttons_now := PackedInt32Array()
var _phys_buttons_prev := PackedInt32Array()

var _sfx_players: Array[AudioStreamPlayer] = []
var _sfx_cache: Dictionary = {}
var _sfx_last_ms: Dictionary = {}
var _sfx_next: int = 0
var _music: AudioStreamPlayer = null

# Absolute path -> loaded Texture2D / AudioStream / Font, or PackedScene (.glb).
var _asset_cache: Dictionary = {}
var _anim_library: AnimationLibrary = null
var _warned: Dictionary = {}
var _assets_dir: Variant = null

var _shake_target: Node = null
var _shake_time: float = 0.0
var _shake_duration: float = 0.0
var _shake_strength: float = 0.0
# Camera2D.offset, or Camera3D (h_offset, v_offset), from before the shake.
var _shake_origin: Vector2 = Vector2.ZERO


func _ready() -> void:
	# Keep sampling input (and playing menu sounds) while the game is paused.
	process_mode = Node.PROCESS_MODE_ALWAYS
	for i in range(SFX_VOICES):
		var voice := AudioStreamPlayer.new()
		add_child(voice)
		_sfx_players.append(voice)
	# Synthesize (or load) every sound once at boot, so play_sfx never does it mid-game.
	for kind in SFX_PARAMS:
		_sfx_stream(kind)
		_kind_stream(kind)


func _exit_tree() -> void:
	# Stop sounds still playing at quit, so their playbacks don't leak.
	for voice in _sfx_players:
		voice.stop()
		voice.stream = null
	if _music != null:
		_music.stop()
		_music.stream = null


# The autoload sits before the game's scene in the tree, so these run before
# the game's own _process/_physics_process in every frame.
func _process(delta: float) -> void:
	_buttons_prev = _buttons_now
	_buttons_now = _sample_buttons()
	_update_shake(delta)


func _physics_process(_delta: float) -> void:
	_phys_buttons_prev = _phys_buttons_now
	_phys_buttons_now = _sample_buttons()


func toybox_root() -> String:
	var env_path := OS.get_environment("COUCHMIX_TOYBOX")
	if env_path != "" and DirAccess.dir_exists_absolute(env_path):
		return env_path
	if DirAccess.dir_exists_absolute("/run/couchmix/toybox"):
		return "/run/couchmix/toybox"
	return ""


func player_color(player_idx: int) -> Color:
	return PLAYER_COLORS[posmod(player_idx, PLAYER_COLORS.size())]


func connected_player_count(minimum: int = 1, maximum: int = 4) -> int:
	var pads := Input.get_connected_joypads().size()
	return clampi(maxi(pads, minimum), minimum, maximum)


func get_move_vector(player_idx: int, deadzone: float = 0.22) -> Vector2:
	var v := Vector2.ZERO
	var pads := Input.get_connected_joypads()
	if player_idx < pads.size():
		var dev := pads[player_idx]
		var x := Input.get_joy_axis(dev, JOY_AXIS_LEFT_X)
		var y := Input.get_joy_axis(dev, JOY_AXIS_LEFT_Y)
		if absf(x) >= deadzone:
			v.x += x
		if absf(y) >= deadzone:
			v.y += y
		if Input.is_joy_button_pressed(dev, JOY_BUTTON_DPAD_LEFT):
			v.x -= 1.0
		if Input.is_joy_button_pressed(dev, JOY_BUTTON_DPAD_RIGHT):
			v.x += 1.0
		if Input.is_joy_button_pressed(dev, JOY_BUTTON_DPAD_UP):
			v.y -= 1.0
		if Input.is_joy_button_pressed(dev, JOY_BUTTON_DPAD_DOWN):
			v.y += 1.0
	# Keyboard fallback for desktop/headless testing (P1: WASD, P2: Arrows).
	if player_idx == 0:
		if Input.is_key_pressed(KEY_A):
			v.x -= 1.0
		if Input.is_key_pressed(KEY_D):
			v.x += 1.0
		if Input.is_key_pressed(KEY_W):
			v.y -= 1.0
		if Input.is_key_pressed(KEY_S):
			v.y += 1.0
	elif player_idx == 1:
		if Input.is_key_pressed(KEY_LEFT):
			v.x -= 1.0
		if Input.is_key_pressed(KEY_RIGHT):
			v.x += 1.0
		if Input.is_key_pressed(KEY_UP):
			v.y -= 1.0
		if Input.is_key_pressed(KEY_DOWN):
			v.y += 1.0
	if v.length() > 1.0:
		v = v.normalized()
	return v


func _canonical_action(action: String) -> String:
	match action:
		"b", "back", "dash":
			return "b"
		"x", "attack":
			return "x"
		"y", "special":
			return "y"
		"start", "pause":
			return "start"
		_:
			# "a", "confirm", "jump", "action", and anything unknown.
			return "a"


func _button_for(canonical: String) -> int:
	match canonical:
		"b":
			return JOY_BUTTON_B
		"x":
			return JOY_BUTTON_X
		"y":
			return JOY_BUTTON_Y
		"start":
			return JOY_BUTTON_START
		_:
			return JOY_BUTTON_A


func _key_for(player_idx: int, canonical: String) -> Key:
	if player_idx == 0:
		match canonical:
			"a":
				return KEY_SPACE
			"b":
				return KEY_SHIFT
			"x":
				return KEY_E
			"y":
				return KEY_Q
			"start":
				return KEY_ENTER
	elif player_idx == 1:
		match canonical:
			"a":
				return KEY_ENTER
			"b":
				return KEY_CTRL
			"x":
				return KEY_SLASH
	return KEY_NONE


func _raw_pressed(pads: Array[int], player_idx: int, canonical: String) -> bool:
	if player_idx < pads.size():
		if Input.is_joy_button_pressed(pads[player_idx], _button_for(canonical)):
			return true
	var key := _key_for(player_idx, canonical)
	return key != KEY_NONE and Input.is_key_pressed(key)


func _sample_buttons() -> PackedInt32Array:
	# One button bitmask per player that has a pad or keyboard keys; anyone
	# past the end has nothing pressed.
	var pads := Input.get_connected_joypads()
	var masks := PackedInt32Array()
	masks.resize(maxi(KEYBOARD_PLAYERS, pads.size()))
	for p in range(masks.size()):
		var mask := 0
		for canonical in ACTION_BITS:
			if _raw_pressed(pads, p, canonical):
				mask |= int(ACTION_BITS[canonical])
		masks[p] = mask
	return masks


func is_action_pressed(player_idx: int, action: String) -> bool:
	return _raw_pressed(Input.get_connected_joypads(), player_idx, _canonical_action(action))


## True only in the frame the button went down, like Input.is_action_just_pressed:
## the SDK samples every player's buttons once per frame (and once per physics
## frame), so any number of checks in the same frame all see the same press.
func is_action_just_pressed(player_idx: int, action: String) -> bool:
	var now: PackedInt32Array = _buttons_now
	var prev: PackedInt32Array = _buttons_prev
	if Engine.is_in_physics_frame():
		now = _phys_buttons_now
		prev = _phys_buttons_prev
	if player_idx < 0 or player_idx >= now.size():
		return false
	var bit := int(ACTION_BITS[_canonical_action(action)])
	var was_down := player_idx < prev.size() and (prev[player_idx] & bit) != 0
	return (now[player_idx] & bit) != 0 and not was_down


func rumble(player_idx: int, weak: float = 0.35, strong: float = 0.55, duration: float = 0.14) -> void:
	var pads := Input.get_connected_joypads()
	if player_idx < pads.size():
		Input.start_joy_vibration(pads[player_idx], clampf(weak, 0.0, 1.0), clampf(strong, 0.0, 1.0), duration)


## Shakes a Camera2D (offset) or Camera3D (h_offset/v_offset), easing out over
## `duration`, then puts the offset back where it was. Calling it again while
## the same camera shakes restarts the shake without moving that origin.
func shake_camera(cam: Node, strength: float = 0.25, duration: float = 0.18) -> void:
	if not (cam is Camera2D or cam is Camera3D) or duration <= 0.0:
		return
	if not is_instance_valid(_shake_target) or cam != _shake_target:
		_end_shake()
		_shake_target = cam
		_shake_origin = _camera_offset(cam)
		_shake_strength = strength
	else:
		var remaining := _shake_strength * (_shake_time / maxf(0.001, _shake_duration))
		_shake_strength = maxf(strength, remaining)
	_shake_time = duration
	_shake_duration = duration


func _camera_offset(cam: Node) -> Vector2:
	if cam is Camera2D:
		return (cam as Camera2D).offset
	if cam is Camera3D:
		var c3 := cam as Camera3D
		return Vector2(c3.h_offset, c3.v_offset)
	return Vector2.ZERO


func _set_camera_offset(cam: Node, off: Vector2) -> void:
	if cam is Camera2D:
		(cam as Camera2D).offset = off
	elif cam is Camera3D:
		var c3 := cam as Camera3D
		c3.h_offset = off.x
		c3.v_offset = off.y


func _end_shake() -> void:
	if is_instance_valid(_shake_target):
		_set_camera_offset(_shake_target, _shake_origin)
	_shake_target = null
	_shake_time = 0.0


func _update_shake(delta: float) -> void:
	if not is_instance_valid(_shake_target):
		_shake_target = null
		_shake_time = 0.0
		return
	_shake_time = maxf(0.0, _shake_time - delta)
	if _shake_time <= 0.0:
		_end_shake()
		return
	var mag: float = _shake_strength * (_shake_time / maxf(0.001, _shake_duration))
	_set_camera_offset(_shake_target, _shake_origin + Vector2(randf_range(-mag, mag), randf_range(-mag, mag)))


func make_hud_layer(margin: int = 48) -> Dictionary:
	var canvas := CanvasLayer.new()
	var root := MarginContainer.new()
	root.set_anchors_preset(Control.PRESET_FULL_RECT)
	root.add_theme_constant_override("margin_left", margin)
	root.add_theme_constant_override("margin_right", margin)
	root.add_theme_constant_override("margin_top", margin)
	root.add_theme_constant_override("margin_bottom", margin)
	canvas.add_child(root)
	return {"layer": canvas, "root": root}


func make_label(text: String, font_size: int = 32, color: Color = Color.WHITE, font: Font = null) -> Label:
	var lbl := Label.new()
	lbl.text = text
	if font != null:
		lbl.add_theme_font_override("font", font)
	lbl.add_theme_font_size_override("font_size", font_size)
	lbl.add_theme_color_override("font_color", color)
	lbl.add_theme_color_override("font_outline_color", Color(0, 0, 0, 0.7))
	lbl.add_theme_constant_override("outline_size", 6)
	return lbl


func save_json(filename: String, data: Variant) -> bool:
	var safe := filename.get_file()
	if safe == "":
		return false
	var path := "user://" + safe
	var tmp := path + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		return false
	f.store_string(JSON.stringify(data, "\t"))
	f.flush()
	f.close()
	DirAccess.rename_absolute(ProjectSettings.globalize_path(tmp), ProjectSettings.globalize_path(path))
	return true


func load_json(filename: String, default_value: Variant = {}) -> Variant:
	var safe := filename.get_file()
	var path := "user://" + safe
	if not FileAccess.file_exists(path):
		return default_value
	var raw := FileAccess.get_file_as_string(path)
	var parsed = JSON.parse_string(raw)
	return parsed if parsed != null else default_value


## Plays a short sound on a small voice pool. Kinds: jump, hit, score,
## explosion, click, win (anything else plays click): a Toybox sample when the
## Toybox is mounted, a synthesized blip otherwise. A path with a "/" plays
## that Toybox (or res://) file instead, e.g. play_sfx("sfx/game/coin.ogg").
func play_sfx(kind: String = "click", volume_db: float = -8.0) -> void:
	var stream: AudioStream = null
	var key := kind
	if kind.contains("/"):
		stream = load_sfx(kind)
		if stream == null:
			return
	elif not SFX_PARAMS.has(kind):
		key = "click"
	var now_ms := Time.get_ticks_msec()
	if _sfx_last_ms.has(key) and now_ms - int(_sfx_last_ms[key]) < SFX_REPEAT_MS:
		return
	_sfx_last_ms[key] = now_ms
	if _sfx_players.is_empty():
		return
	if stream == null:
		stream = _kind_stream(key)
	var voice := _next_sfx_voice()
	voice.stream = stream
	voice.volume_db = volume_db
	voice.play()


func _kind_stream(key: String) -> AudioStream:
	# The Toybox sample for a built-in kind, else the synthesized one.
	if SFX_SAMPLES.has(key) and has_toybox():
		var sample := load_sfx(SFX_SAMPLES[key])
		if sample != null:
			return sample
	return _sfx_stream(key)


func _next_sfx_voice() -> AudioStreamPlayer:
	# Take the next idle voice in round-robin order; when all are busy, cut off
	# the one started longest ago.
	var n := _sfx_players.size()
	var pick := _sfx_next
	for i in range(n):
		var idx := (_sfx_next + i) % n
		if not _sfx_players[idx].playing:
			pick = idx
			break
	_sfx_next = (pick + 1) % n
	return _sfx_players[pick]


func _sfx_stream(key: String) -> AudioStreamWAV:
	if _sfx_cache.has(key):
		return _sfx_cache[key]
	var params: Array = SFX_PARAMS[key]
	var dur: float = params[0]
	var f0: float = params[1]
	var f1: float = params[2]
	var noise: float = params[3]
	var n := int(SFX_RATE * dur)
	var data := PackedByteArray()
	data.resize(n * 2)
	var phase := 0.0
	for i in range(n):
		var t := float(i) / float(maxi(1, n - 1))
		var freq := lerpf(f0, f1, t)
		phase += TAU * freq / float(SFX_RATE)
		var env := (1.0 - t) * minf(1.0, t * 24.0)
		var tone := sin(phase) * (1.0 - noise) + randf_range(-1.0, 1.0) * noise
		data.encode_s16(i * 2, int(clampf(tone * env * 28000.0, -32767.0, 32767.0)))
	var wav := AudioStreamWAV.new()
	wav.format = AudioStreamWAV.FORMAT_16_BITS
	wav.mix_rate = SFX_RATE
	wav.stereo = false
	wav.data = data
	_sfx_cache[key] = wav
	return wav


func build_character_rig(body_color: Color, accent_color: Color = Color.WHITE, style: String = "hero") -> Node3D:
	## Builds a low-poly character from primitive meshes: Torso (capsule),
	## Head (sphere, or a box for "bot") and Visor, plus plain Node3D sockets
	## (hand_r, hand_l, head, back) to parent props to. Styles: hero, heavy
	## (wider torso), bot (box head). There is no Skeleton3D, AnimationPlayer
	## or AnimationLibrary: animate by tweening the rig or its parts. It needs
	## no Toybox, so it's the fallback for load_character(), which gives a
	## rigged, animated character.
	var root := Node3D.new()
	root.name = "CharacterRig"
	var body_mat := StandardMaterial3D.new()
	body_mat.albedo_color = body_color
	body_mat.roughness = 0.45
	var accent_mat := StandardMaterial3D.new()
	accent_mat.albedo_color = accent_color
	accent_mat.roughness = 0.35

	var torso := MeshInstance3D.new()
	torso.name = "Torso"
	var torso_mesh := CapsuleMesh.new()
	torso_mesh.radius = 0.34 if style != "heavy" else 0.44
	torso_mesh.height = 0.9
	torso.mesh = torso_mesh
	torso.material_override = body_mat
	torso.position = Vector3(0, 0.72, 0)
	root.add_child(torso)

	var head := MeshInstance3D.new()
	head.name = "Head"
	if style == "bot":
		var box_mesh := BoxMesh.new()
		box_mesh.size = Vector3(0.5, 0.46, 0.5)
		head.mesh = box_mesh
	else:
		var head_mesh := SphereMesh.new()
		head_mesh.radius = 0.28
		head_mesh.height = 0.56
		head.mesh = head_mesh
	head.material_override = accent_mat
	head.position = Vector3(0, 1.38, 0)
	root.add_child(head)

	var visor := MeshInstance3D.new()
	visor.name = "Visor"
	var visor_mesh := BoxMesh.new()
	visor_mesh.size = Vector3(0.36, 0.12, 0.14)
	visor.mesh = visor_mesh
	var visor_mat := StandardMaterial3D.new()
	visor_mat.albedo_color = Color("#111827")
	visor_mat.emission_enabled = true
	visor_mat.emission = body_color
	visor_mat.emission_energy_multiplier = 0.9
	visor.material_override = visor_mat
	visor.position = Vector3(0, 1.40, -0.26 if style == "bot" else -0.22)
	root.add_child(visor)

	for sname in SOCKET_NAMES:
		var sock := Node3D.new()
		sock.name = sname
		match sname:
			"hand_r":
				sock.position = Vector3(0.45, 0.75, -0.15)
			"hand_l":
				sock.position = Vector3(-0.45, 0.75, -0.15)
			"head":
				sock.position = Vector3(0.0, 1.68, 0.0)
			"back":
				sock.position = Vector3(0.0, 0.85, 0.36)
		root.add_child(sock)
	return root


func load_toybox_glb(rel_path: String) -> Node:
	## Older name for load_model().
	return load_model(rel_path)


# --- Console Toybox assets ----------------------------------------------------

func _warn_once(key: String, msg: String) -> void:
	if _warned.has(key):
		return
	_warned[key] = true
	push_warning(msg)


## True when the Toybox asset library is mounted.
func has_toybox() -> bool:
	return _assets_root() != ""


func _assets_root() -> String:
	# <toybox>/assets, or "" when it isn't there. Mounts don't change while a
	# game runs, so this is looked up once.
	if _assets_dir == null:
		var root := toybox_root()
		var dir := root.path_join("assets") if root != "" else ""
		_assets_dir = dir if dir != "" and DirAccess.dir_exists_absolute(dir) else ""
	return String(_assets_dir)


## The absolute path of an asset: "characters/knight.glb" (or
## "assets/characters/knight.glb") -> <toybox>/assets/characters/knight.glb.
## res://, user:// and absolute paths (files the game ships) pass through.
## Returns "" (and warns once) when the Toybox isn't mounted or there's no file.
func toybox_path(rel: String) -> String:
	var full := rel
	if not (rel.begins_with("res://") or rel.begins_with("user://") or rel.begins_with("/")):
		var assets := _assets_root()
		if assets == "":
			_warn_once("no-toybox", "Couchmix: the Toybox isn't mounted, so '%s' (and every Toybox asset) loads as null" % rel)
			return ""
		full = assets.path_join(rel.trim_prefix("assets/"))
	if not FileAccess.file_exists(full):
		_warn_once(full, "Couchmix: no asset at %s" % full)
		return ""
	return full


## Asset paths (relative to assets/) in a Toybox folder, e.g.
## toybox_files("env/platformer", "glb"). Empty without the Toybox.
func toybox_files(dir: String, ext: String = "") -> PackedStringArray:
	var out := PackedStringArray()
	var assets := _assets_root()
	var rel := dir.trim_prefix("assets/").trim_suffix("/")
	if assets == "" or not DirAccess.dir_exists_absolute(assets.path_join(rel)):
		return out
	for f in DirAccess.get_files_at(assets.path_join(rel)):
		if ext == "" or f.get_extension() == ext.trim_prefix("."):
			out.append(rel.path_join(f))
	return out


## A new instance of a .glb model (a Node3D), e.g.
## load_model("env/platformer/coin_gold.glb"). Parsed once with GLTFDocument
## and cached, so spawning many copies is cheap. Null if missing or broken.
func load_model(rel: String) -> Node3D:
	var path := toybox_path(rel)
	if path == "":
		return null
	var packed: PackedScene = _asset_cache.get(path) as PackedScene
	if packed == null:
		var doc := GLTFDocument.new()
		var state := GLTFState.new()
		state.handle_binary_image_mode = GLTFState.HANDLE_BINARY_IMAGE_MODE_EMBED_AS_UNCOMPRESSED
		if doc.append_from_file(path, state) != OK:
			_warn_once(path, "Couchmix: couldn't parse the model %s" % path)
			return null
		var scene := doc.generate_scene(state)
		if scene == null:
			_warn_once(path, "Couchmix: the model %s has no scene" % path)
			return null
		for n in scene.find_children("*", "", true, false):
			n.owner = scene
		packed = PackedScene.new()
		var err := packed.pack(scene)
		scene.free()
		if err != OK:
			_warn_once(path, "Couchmix: couldn't instance the model %s" % path)
			return null
		_asset_cache[path] = packed
	var inst := packed.instantiate()
	if not (inst is Node3D):
		inst.free()
		return null
	return inst as Node3D


func _humanoid_animations() -> AnimationLibrary:
	if _anim_library != null:
		return _anim_library
	var src := load_model(ANIM_LIBRARY)
	if src == null:
		return null
	var ap := src.find_child("AnimationPlayer", true, false) as AnimationPlayer
	if ap != null and ap.has_animation_library(&""):
		_anim_library = ap.get_animation_library(&"")
		for clip in _anim_library.get_animation_list():
			var anim := _anim_library.get_animation(clip)
			anim.loop_mode = Animation.LOOP_LINEAR if LOOPING_ANIMS.has(String(clip)) else Animation.LOOP_NONE
	src.free()
	# Only the clips are needed from here on, not the rig they came with.
	_asset_cache.erase(toybox_path(ANIM_LIBRARY))
	return _anim_library


## A rigged Toybox character (see CHARACTERS) with a Skeleton3D and an
## "AnimationPlayer" holding every shared clip, playing "idle". gear=false
## takes off its own hat/helmet and cape. Null without the Toybox.
func load_character(name: String, gear: bool = true) -> Node3D:
	var key := name.to_lower()
	if not CHARACTERS.has(key):
		_warn_once("character:" + key, "Couchmix: no Toybox character '%s' (have %s)" % [name, ", ".join(CHARACTERS)])
		return null
	var ch := load_model("characters/%s.glb" % key)
	if ch == null:
		return null
	ch.name = key
	if not gear:
		for att in ch.find_children("*", "BoneAttachment3D", true, false):
			att.free()
	var lib := _humanoid_animations()
	if lib != null:
		var ap := AnimationPlayer.new()
		ap.name = "AnimationPlayer"
		ch.add_child(ap)
		ap.add_animation_library(&"", lib)
		ap.autoplay = "idle"
	return ch


## The AnimationPlayer of a load_character() character (or of any model), or null.
func get_anim_player(character: Node) -> AnimationPlayer:
	if character == null:
		return null
	var ap := character.get_node_or_null("AnimationPlayer") as AnimationPlayer
	if ap == null:
		ap = character.find_child("AnimationPlayer", true, false) as AnimationPlayer
	return ap


## Plays a shared clip: idle, walk, run, jump, slash, punch, kick, dodge,
## block, hit, die, dance, drive, ... (manifest "animations"), cross-fading
## `blend` s. A looping clip asked for again keeps playing; a one-shot restarts,
## and `then` (e.g. "idle") is queued after it. False if there's no such clip.
func play_anim(character: Node, anim: String, then: String = "", blend: float = 0.15, speed: float = 1.0) -> bool:
	var ap := get_anim_player(character)
	if ap == null:
		return false
	var clip: String = ANIM_ALIASES.get(anim, anim)
	if not ap.has_animation(clip):
		_warn_once("anim:" + clip, "Couchmix: no animation '%s'" % anim)
		return false
	if ap.current_animation == clip and ap.is_playing() and LOOPING_ANIMS.has(clip):
		ap.speed_scale = speed
		return true
	ap.speed_scale = speed
	ap.play(clip, blend)
	if then != "":
		var next: String = ANIM_ALIASES.get(then, then)
		if ap.has_animation(next):
			ap.queue(next)
	return true


## The socket node (hand_r, hand_l, head or back) of a load_character()
## character (a BoneAttachment3D on the shared rig) or of a
## build_character_rig() rig (its Node3D socket). Null if there's none.
func get_socket(character: Node, socket: String) -> Node3D:
	if character == null:
		return null
	if not SOCKET_BONES.has(socket):
		_warn_once("socket:" + socket, "Couchmix: no socket '%s' (use %s)" % [socket, ", ".join(SOCKET_NAMES)])
		return null
	var skels := character.find_children("*", "Skeleton3D", true, false)
	if skels.is_empty():
		return character.get_node_or_null(socket) as Node3D
	var skel := skels[0] as Skeleton3D
	var att := skel.get_node_or_null("Socket_" + socket) as BoneAttachment3D
	if att == null:
		var bone: String = SOCKET_BONES[socket]
		if skel.find_bone(bone) < 0:
			_warn_once("bone:" + bone, "Couchmix: the skeleton has no bone '%s'" % bone)
			return null
		att = BoneAttachment3D.new()
		att.name = "Socket_" + socket
		att.bone_name = bone
		skel.add_child(att)
	return att


## Parents `prop` (e.g. load_model("props/weapons/sword.glb")) to a socket and
## returns the socket, or null. Toybox props need no offset; nudge others with
## prop.position / rotation after attaching.
func attach_to_socket(character: Node, socket: String, prop: Node3D) -> Node3D:
	if prop == null:
		return null
	var sock := get_socket(character, socket)
	if sock == null:
		return null
	if prop.get_parent() != null:
		prop.reparent(sock, false)
	else:
		sock.add_child(prop)
	return sock


## Frees whatever is attached to a socket.
func clear_socket(character: Node, socket: String) -> void:
	var sock := get_socket(character, socket)
	if sock != null:
		for c in sock.get_children():
			c.queue_free()


## Multiplies every surface of a model by `color` (per-player tints on
## textured Toybox models). Copies the materials, so other instances keep theirs.
func tint_model(model: Node, color: Color) -> void:
	if model == null:
		return
	for node in model.find_children("*", "MeshInstance3D", true, false):
		var mi := node as MeshInstance3D
		if mi.mesh == null:
			continue
		var surfaces := mi.mesh.get_surface_count()
		for i in range(surfaces):
			var base := mi.get_active_material(i) as BaseMaterial3D
			var mat: BaseMaterial3D = base.duplicate() as BaseMaterial3D if base != null else StandardMaterial3D.new()
			mat.albedo_color = color
			# Most Toybox meshes have one surface: material_override is the
			# cheap path (and surface overrides on animated meshes make the
			# headless renderer log errors).
			if surfaces == 1:
				mi.material_override = mat
			else:
				mi.set_surface_override_material(i, mat)


## A Texture2D from a .png, e.g. load_texture("sprites/platformer/tiles/coin_gold.png"),
## cached; null if missing. Pixel art: set texture_filter = CanvasItem.TEXTURE_FILTER_NEAREST.
func load_texture(rel: String) -> Texture2D:
	var path := toybox_path(rel)
	if path == "":
		return null
	if _asset_cache.has(path):
		return _asset_cache[path] as Texture2D
	var img := Image.load_from_file(path)
	if img == null or img.is_empty():
		_warn_once(path, "Couchmix: couldn't load the image %s" % path)
		return null
	var tex := ImageTexture.create_from_image(img)
	_asset_cache[path] = tex
	return tex


## One cell of a sprite sheet / tileset as an AtlasTexture, e.g.
## atlas_tile("tilesets/tiny_dungeon.png", Vector2i(0, 7), Vector2i(16, 16)). Null if missing.
func atlas_tile(rel: String, cell: Vector2i, tile_size: Vector2i) -> AtlasTexture:
	var tex := load_texture(rel)
	if tex == null:
		return null
	var at := AtlasTexture.new()
	at.atlas = tex
	at.region = Rect2(Vector2(cell * tile_size), Vector2(tile_size))
	return at


func _load_audio(rel: String) -> AudioStream:
	var path := toybox_path(rel)
	if path == "":
		return null
	if _asset_cache.has(path):
		return _asset_cache[path] as AudioStream
	var stream: AudioStream = null
	match path.get_extension().to_lower():
		"ogg":
			stream = AudioStreamOggVorbis.load_from_file(path)
		"wav":
			stream = AudioStreamWAV.load_from_file(path)
		"mp3":
			stream = AudioStreamMP3.load_from_file(path)
	if stream == null:
		_warn_once(path, "Couchmix: couldn't load the sound %s" % path)
		return null
	_asset_cache[path] = stream
	return stream


## An AudioStream from a .ogg/.wav/.mp3, e.g. load_sfx("sfx/game/coin.ogg"),
## cached; null if missing. play_sfx() takes the same path.
func load_sfx(rel: String) -> AudioStream:
	return _load_audio(rel)


## A music AudioStream, e.g. load_music("music/party.ogg"); null if missing.
func load_music(rel: String) -> AudioStream:
	return _load_audio(rel)


## Plays (looping) music on the SDK's music player, replacing what was
## playing; asking for the track already playing does nothing. Returns the
## AudioStreamPlayer, or null when the track is missing.
func play_music(rel: String, volume_db: float = -14.0, loop: bool = true) -> AudioStreamPlayer:
	var stream := load_music(rel)
	if stream == null:
		return null
	if _music == null:
		_music = AudioStreamPlayer.new()
		_music.name = "Music"
		add_child(_music)
	if stream is AudioStreamOggVorbis:
		(stream as AudioStreamOggVorbis).loop = loop
	elif stream is AudioStreamMP3:
		(stream as AudioStreamMP3).loop = loop
	_music.volume_db = volume_db
	if _music.stream == stream and _music.playing:
		return _music
	_music.stream = stream
	_music.play()
	return _music


func stop_music() -> void:
	if _music != null:
		_music.stop()


## A Font from a .ttf/.otf, e.g. load_font("fonts/future.ttf"), cached; null
## if missing. Use it with make_label(text, size, color, font).
func load_font(rel: String) -> Font:
	var path := toybox_path(rel)
	if path == "":
		return null
	if _asset_cache.has(path):
		return _asset_cache[path] as Font
	var font := FontFile.new()
	if font.load_dynamic_font(path) != OK:
		_warn_once(path, "Couchmix: couldn't load the font %s" % path)
		return null
	_asset_cache[path] = font
	return font
