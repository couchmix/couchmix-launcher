extends Node
## CouchmixSDK (autoload: Couchmix) — Godot 4.7 living-room game helper.
## Provides 1-4P controller input, rumble, camera shake, safe-area TV HUD,
## procedural SFX, /save JSON persistence, primitive-mesh 3D character rigs,
## and runtime .glb loading for files the game ships itself.
##
## The Console Toybox ships no art or audio assets yet: no CC0 kits, sprites,
## fonts, .glb files, Skeleton3D or AnimationLibrary. Everything here is built
## procedurally in code.

const PLAYER_COLORS := [
	Color("#FF5A2C"),  # P1 Signal Orange
	Color("#38BDF8"),  # P2 Sky Cyan
	Color("#34D399"),  # P3 Emerald
	Color("#FBBF24"),  # P4 Amber Gold
]

const SOCKET_NAMES := ["hand_r", "hand_l", "head", "back"]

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
	# Synthesize every sound once at boot, so play_sfx never does it mid-game.
	for kind in SFX_PARAMS:
		_sfx_stream(kind)


func _exit_tree() -> void:
	# Stop sounds still playing at quit, so their playbacks don't leak.
	for voice in _sfx_players:
		voice.stop()
		voice.stream = null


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


func make_label(text: String, font_size: int = 32, color: Color = Color.WHITE) -> Label:
	var lbl := Label.new()
	lbl.text = text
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


## Plays a short synthesized sound. Kinds: jump, hit, score, explosion, click,
## win (anything else plays click). Sounds overlap on a small voice pool.
func play_sfx(kind: String = "click", volume_db: float = -8.0) -> void:
	var key := kind if SFX_PARAMS.has(kind) else "click"
	var now_ms := Time.get_ticks_msec()
	if _sfx_last_ms.has(key) and now_ms - int(_sfx_last_ms[key]) < SFX_REPEAT_MS:
		return
	_sfx_last_ms[key] = now_ms
	if _sfx_players.is_empty():
		return
	var voice := _next_sfx_voice()
	voice.stream = _sfx_stream(key)
	voice.volume_db = volume_db
	voice.play()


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
	## or AnimationLibrary: animate by tweening the rig or its parts.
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
	## Runtime-loads a .glb with Godot 4's GLTFDocument (no editor import step).
	## A path starting with res:// or / is used as is; anything else is looked up
	## under the mounted toybox. The toybox ships no .glb files yet, so in
	## practice this only loads a .glb the game ships under res://. Returns null
	## when the file is missing or fails to parse: always check the result.
	var full := rel_path
	if not rel_path.begins_with("/") and not rel_path.begins_with("res://"):
		var tb := toybox_root()
		if tb == "":
			return null
		full = tb.path_join(rel_path)
	if not FileAccess.file_exists(full):
		return null
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(full, state) != OK:
		return null
	return doc.generate_scene(state)
