extends Node
## CouchmixSDK (autoload: Couchmix) — Godot 4.7 living-room game helper.
## Provides 1-4P controller input, rumble, safe-area TV HUD, procedural SFX,
## /save JSON persistence, stylized 3D kitbash rigs, and runtime GLB loading.

const PLAYER_COLORS := [
	Color("#FF5A2C"),  # P1 Signal Orange
	Color("#38BDF8"),  # P2 Sky Cyan
	Color("#34D399"),  # P3 Emerald
	Color("#FBBF24"),  # P4 Amber Gold
]

const SOCKET_NAMES := ["hand_r", "hand_l", "head", "back"]
const ANIM_CLIPS := ["idle", "run", "jump", "attack", "hit", "die", "dance", "drive"]

var _prev_buttons: Dictionary = {}
var _audio_player: AudioStreamPlayer
var _shake_time: float = 0.0
var _shake_strength: float = 0.0
var _shake_target: Node = null
var _shake_origin_2d: Vector2 = Vector2.ZERO
var _shake_origin_3d: Vector3 = Vector3.ZERO


func _ready() -> void:
	_audio_player = AudioStreamPlayer.new()
	add_child(_audio_player)


func _process(delta: float) -> void:
	if _shake_time > 0.0 and is_instance_valid(_shake_target):
		_shake_time = max(0.0, _shake_time - delta)
		var mag := _shake_strength * (_shake_time / max(0.001, _shake_time + delta))
		if _shake_target is Camera2D:
			if _shake_time <= 0.0:
				_shake_target.offset = _shake_origin_2d
			else:
				_shake_target.offset = _shake_origin_2d + Vector2(
					randf_range(-mag, mag), randf_range(-mag, mag)
				)
		elif _shake_target is Camera3D:
			if _shake_time <= 0.0:
				_shake_target.h_offset = 0.0
				_shake_target.v_offset = 0.0
			else:
				_shake_target.h_offset = randf_range(-mag, mag)
				_shake_target.v_offset = randf_range(-mag, mag)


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
	return clampi(max(pads, minimum), minimum, maximum)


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


func _button_for(action: String) -> int:
	match action:
		"a", "confirm", "jump", "action":
			return JOY_BUTTON_A
		"b", "back", "dash":
			return JOY_BUTTON_B
		"x", "attack":
			return JOY_BUTTON_X
		"y", "special":
			return JOY_BUTTON_Y
		"start", "pause":
			return JOY_BUTTON_START
		_:
			return JOY_BUTTON_A


func _key_for(player_idx: int, action: String) -> Key:
	if player_idx == 0:
		match action:
			"a", "confirm", "jump", "action":
				return KEY_SPACE
			"b", "back", "dash":
				return KEY_SHIFT
			"x", "attack":
				return KEY_E
			"y", "special":
				return KEY_Q
			"start", "pause":
				return KEY_ENTER
	elif player_idx == 1:
		match action:
			"a", "confirm", "jump", "action":
				return KEY_ENTER
			"b", "back", "dash":
				return KEY_CTRL
			"x", "attack":
				return KEY_SLASH
	return KEY_NONE


func is_action_pressed(player_idx: int, action: String) -> bool:
	var pads := Input.get_connected_joypads()
	if player_idx < pads.size():
		if Input.is_joy_button_pressed(pads[player_idx], _button_for(action)):
			return true
	var key := _key_for(player_idx, action)
	return key != KEY_NONE and Input.is_key_pressed(key)


func is_action_just_pressed(player_idx: int, action: String) -> bool:
	var k := "%d:%s" % [player_idx, action]
	var now := is_action_pressed(player_idx, action)
	var prev := bool(_prev_buttons.get(k, false))
	_prev_buttons[k] = now
	return now and not prev


func rumble(player_idx: int, weak: float = 0.35, strong: float = 0.55, duration: float = 0.14) -> void:
	var pads := Input.get_connected_joypads()
	if player_idx < pads.size():
		Input.start_joy_vibration(pads[player_idx], clampf(weak, 0.0, 1.0), clampf(strong, 0.0, 1.0), duration)


func shake_camera(cam: Node, strength: float = 0.25, duration: float = 0.18) -> void:
	_shake_target = cam
	_shake_strength = strength
	_shake_time = duration
	if cam is Camera2D:
		_shake_origin_2d = cam.offset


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


func play_sfx(kind: String = "click", volume_db: float = -8.0) -> void:
	var rate := 22050
	var dur := 0.14
	var f0 := 440.0
	var f1 := 660.0
	var noise := 0.0
	match kind:
		"jump":
			dur = 0.14; f0 = 280.0; f1 = 760.0
		"hit":
			dur = 0.12; f0 = 180.0; f1 = 70.0; noise = 0.45
		"score":
			dur = 0.18; f0 = 520.0; f1 = 1040.0
		"explosion":
			dur = 0.28; f0 = 120.0; f1 = 32.0; noise = 0.75
		"win":
			dur = 0.32; f0 = 440.0; f1 = 880.0
		_:
			dur = 0.07; f0 = 600.0; f1 = 720.0
	var n := int(rate * dur)
	var data := PackedByteArray()
	data.resize(n * 2)
	var phase := 0.0
	for i in range(n):
		var t := float(i) / float(max(1, n - 1))
		var freq := lerpf(f0, f1, t)
		phase += TAU * freq / float(rate)
		var env := (1.0 - t) * minf(1.0, t * 24.0)
		var tone := sin(phase) * (1.0 - noise) + randf_range(-1.0, 1.0) * noise
		var sample := int(clampf(tone * env * 28000.0, -32767.0, 32767.0))
		data[i * 2] = sample & 0xFF
		data[i * 2 + 1] = (sample >> 8) & 0xFF
	var wav := AudioStreamWAV.new()
	wav.format = AudioStreamWAV.FORMAT_16_BITS
	wav.mix_rate = rate
	wav.stereo = false
	wav.data = data
	_audio_player.stream = wav
	_audio_player.volume_db = volume_db
	_audio_player.play()


func build_character_rig(body_color: Color, accent_color: Color = Color.WHITE, style: String = "hero") -> Node3D:
	## Creates a stylized low-poly 3D articulated character with standard
	## sockets (hand_r, hand_l, head, back) so AI games get crisp 3D characters
	## with zero external asset import step.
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
	visor.position = Vector3(0, 1.40, -0.22)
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
	## Runtime-loads a rigged or static .glb from the mounted Console Toybox
	## (or res://assets/) using Godot 4's built-in GLTFDocument (zero editor import).
	var full := rel_path
	if not rel_path.begins_with("/") and not rel_path.begins_with("res://"):
		var tb := toybox_root()
		if tb != "":
			full = tb.path_join(rel_path)
	if not FileAccess.file_exists(full):
		return null
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(full, state) != OK:
		return null
	return doc.generate_scene(state)
