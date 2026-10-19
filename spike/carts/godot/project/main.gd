extends Node2D

const SAVE_PATH := "user://probe-save.json"
const COLORS := [Color("ee6d59"), Color("f0cb5a"), Color("76cbb0"), Color("84b3ed")]
const UNSHADED_MATERIAL_PATH := "res://unshaded.tres"

var frames: int = 0
var report_at: int = 0
var last_report_frame: int = 0
var started_at: int = 0
var max_delta: float = 0.0
var launches: int = 0
var quits: int = 0
var saved_frames: int = 0
var mode: String = "normal"
var scene: String = "unshaded"
var lighting: String = "pbr"
var transition_after: float = 3.0
var transitioned: bool = false
var quitting: bool = false
var audio: AudioStreamPlayer
var pad_axes: Dictionary = {}
var scene_viewport: SubViewport
var cube: MeshInstance3D


func emit(event: String, fields: Dictionary = {}) -> void:
	fields["event"] = event
	fields["time_ms"] = Time.get_ticks_msec()
	print("GODOT_PROBE " + JSON.stringify(fields))


func _ready() -> void:
	get_tree().auto_accept_quit = false
	Input.mouse_mode = Input.MOUSE_MODE_HIDDEN
	lighting = str(ProjectSettings.get_setting("couchmix/probe/lighting", "pbr"))
	for argument in OS.get_cmdline_user_args():
		if argument.begins_with("--probe-mode="):
			mode = argument.trim_prefix("--probe-mode=")
		elif argument.begins_with("--probe-after="):
			transition_after = float(argument.trim_prefix("--probe-after="))
		elif argument.begins_with("--probe-scene="):
			scene = argument.trim_prefix("--probe-scene=")
	if mode not in ["normal", "idle", "hang"]:
		emit("error", {"message": "unknown mode", "mode": mode})
		get_tree().quit(2)
		return
	if scene not in ["lit", "unshaded"]:
		emit("error", {"message": "unknown scene", "scene": scene})
		get_tree().quit(2)
		return
	if lighting not in ["pbr", "vertex", "lambert"] or (lighting != "pbr" and scene != "lit"):
		emit("error", {"message": "invalid lighting profile for scene", "scene": scene, "lighting": lighting})
		get_tree().quit(2)
		return
	load_save()
	launches += 1
	write_save("startup")
	Input.joy_connection_changed.connect(on_pad_connection)
	for device in Input.get_connected_joypads():
		on_pad_connection(device, true)
	start_audio()
	start_3d_scene()
	started_at = Time.get_ticks_msec()
	report_at = started_at
	emit("ready", {"version": Engine.get_version_info()["string"],
		"display": DisplayServer.get_name(), "render_driver": RenderingServer.get_current_rendering_driver_name(),
		"render_method": RenderingServer.get_current_rendering_method(),
		"video_adapter_name": RenderingServer.get_video_adapter_name(),
		"video_adapter_vendor": RenderingServer.get_video_adapter_vendor(),
		"video_adapter_type": RenderingServer.get_video_adapter_type(),
		"video_adapter_api_version": RenderingServer.get_video_adapter_api_version(),
		"render_thread_model": ProjectSettings.get_setting("rendering/driver/threads/thread_model"),
		"render_on_main_thread": RenderingServer.is_on_render_thread(),
		"audio_driver": AudioServer.get_driver_name(), "save_path": ProjectSettings.globalize_path(SAVE_PATH),
		"launches": launches, "quits": quits, "mode": mode, "scene": scene, "lighting": lighting,
		"force_vertex_shading": ProjectSettings.get_setting_with_override("rendering/shading/overrides/force_vertex_shading"),
		"window_size": [DisplayServer.window_get_size().x, DisplayServer.window_get_size().y],
		"window_mode": DisplayServer.window_get_mode()})


func start_3d_scene() -> void:
	# A small real 3D viewport exercises mesh/material pipelines on every renderer.
	var container := SubViewportContainer.new()
	container.position = Vector2(1150, 345)
	container.size = Vector2(660, 300)
	container.stretch = true
	add_child(container)
	scene_viewport = SubViewport.new()
	scene_viewport.size = Vector2i(660, 300)
	scene_viewport.own_world_3d = true
	scene_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
	container.add_child(scene_viewport)
	var world := Node3D.new()
	scene_viewport.add_child(world)
	var environment := Environment.new()
	environment.background_mode = Environment.BG_COLOR
	environment.background_color = Color("102536")
	if scene == "lit":
		environment.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
		environment.ambient_light_color = Color("b2c8df")
		environment.ambient_light_energy = 0.5
	var world_environment := WorldEnvironment.new()
	world_environment.environment = environment
	world.add_child(world_environment)
	var camera := Camera3D.new()
	camera.position = Vector3(3.5, 2.5, 5)
	camera.fov = 42
	world.add_child(camera)
	camera.look_at(Vector3.ZERO)
	camera.make_current()
	var material: Material
	var floor_material: Material
	if scene == "lit":
		var light := DirectionalLight3D.new()
		light.rotation_degrees = Vector3(-45, -30, 0)
		light.light_energy = 1.5
		world.add_child(light)
		var lit_material := StandardMaterial3D.new()
		configure_lit_material(lit_material)
		lit_material.albedo_color = Color("76cbb0")
		lit_material.metallic = 0.25
		lit_material.roughness = 0.4
		material = lit_material
		var lit_floor_material := StandardMaterial3D.new()
		configure_lit_material(lit_floor_material)
		lit_floor_material.albedo_color = Color("354f67")
		floor_material = lit_floor_material
	else:
		material = load(UNSHADED_MATERIAL_PATH) as Material
		floor_material = material
	var box := BoxMesh.new()
	box.size = Vector3.ONE * 1.8
	box.material = material
	cube = MeshInstance3D.new()
	if scene == "unshaded":
		cube.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	cube.mesh = box
	world.add_child(cube)
	var plane := PlaneMesh.new()
	plane.size = Vector2(7, 7)
	plane.material = floor_material
	var floor_mesh := MeshInstance3D.new()
	if scene == "unshaded":
		floor_mesh.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	floor_mesh.mesh = plane
	floor_mesh.position.y = -1.5
	world.add_child(floor_mesh)


func configure_lit_material(material: StandardMaterial3D) -> void:
	# Vertex lighting uses the global startup override and keeps PBR materials intact.
	if lighting == "lambert":
		material.diffuse_mode = BaseMaterial3D.DIFFUSE_LAMBERT
		material.specular_mode = BaseMaterial3D.SPECULAR_DISABLED
		material.disable_ambient_light = true
		material.disable_receive_shadows = true
		material.disable_fog = true


func start_audio() -> void:
	# A 30-second loop keeps playback position unambiguous during pause tests.
	var period := PackedByteArray()
	period.resize(48000 * 2)
	for sample in range(48000):
		var value: int = roundi(sin(TAU * 440.0 * sample / 48000.0) * 2621.0)
		period.encode_s16(sample * 2, value)
	var samples := PackedByteArray()
	for repeat in range(30):
		samples.append_array(period)
	var stream := AudioStreamWAV.new()
	stream.format = AudioStreamWAV.FORMAT_16_BITS
	stream.mix_rate = 48000
	stream.stereo = false
	stream.data = samples
	stream.loop_mode = AudioStreamWAV.LOOP_FORWARD
	stream.loop_begin = 0
	stream.loop_end = 48000 * 30
	audio = AudioStreamPlayer.new()
	audio.stream = stream
	add_child(audio)
	audio.play()
	emit("audio", {"frequency": 440, "sample_rate": 48000, "samples": 48000 * 30, "loop_seconds": 30, "loop": true})


func load_save() -> void:
	if FileAccess.file_exists(SAVE_PATH):
		var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string(SAVE_PATH))
		if parsed is Dictionary:
			launches = int(parsed.get("launches", 0))
			quits = int(parsed.get("quits", 0))
			saved_frames = int(parsed.get("frames", 0))
		else:
			emit("error", {"message": "invalid save"})
	emit("loaded", {"launches": launches, "quits": quits, "frames": saved_frames})


func write_save(reason: String) -> void:
	var file := FileAccess.open(SAVE_PATH, FileAccess.WRITE)
	if file == null:
		emit("error", {"message": "save open failed", "error": FileAccess.get_open_error()})
		return
	file.store_string(JSON.stringify({"launches": launches, "quits": quits, "frames": saved_frames + frames}))
	file.flush()
	file.close()
	emit("saved", {"reason": reason, "launches": launches, "quits": quits, "frames": saved_frames + frames})


func _process(delta: float) -> void:
	frames += 1
	max_delta = maxf(max_delta, delta)
	var now := Time.get_ticks_msec()
	if now - report_at >= 1000:
		var window_size := DisplayServer.window_get_size()
		emit("frame", {"frames": frames, "interval_frames": frames - last_report_frame,
			"interval_ms": now - report_at, "ticks": Engine.get_process_frames(), "delta": delta, "max_delta": max_delta,
			"window_size": [window_size.x, window_size.y],
			"playback_position": audio.get_playback_position(), "audio_playing": audio.playing,
			"pads": Array(Input.get_connected_joypads()),
			"draw_calls": RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_DRAW_CALLS_IN_FRAME),
			"primitives": RenderingServer.get_rendering_info(RenderingServer.RENDERING_INFO_TOTAL_PRIMITIVES_IN_FRAME)})
		report_at = now
		last_report_frame = frames
		max_delta = 0.0
	if mode != "normal" and not transitioned and now - started_at >= transition_after * 1000:
		transitioned = true
		emit("mode", {"mode": mode, "frames": frames})
		if mode == "idle":
			OS.low_processor_usage_mode = true
			set_process(false)
			return
		if mode == "hang":
			var spin: int = 0
			while true:
				spin = (spin + 1) % 1048576
	cube.rotate_y(delta * 0.7)
	cube.rotate_x(delta * 0.3)
	# UPDATE_ONCE becomes disabled after drawing, so idle mode can stop presenting.
	scene_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
	queue_redraw()


func _draw() -> void:
	var size := get_viewport_rect().size
	draw_rect(Rect2(Vector2.ZERO, size), Color("08131e"))
	for stripe in range(6):
		draw_rect(Rect2(0, stripe * size.y / 6.0, size.x, 2), Color("203346"))
	var x: float = fmod(frames * 9.0, maxf(1.0, size.x - 100.0))
	draw_rect(Rect2(x, size.y * 0.18, 100, size.y * 0.16), Color("f0cb5a"))
	var font := ThemeDB.fallback_font
	draw_string(font, Vector2(64, 90), "COUCHMIX / GODOT", HORIZONTAL_ALIGNMENT_LEFT, -1, 44, Color.WHITE)
	draw_string(font, Vector2(64, 145), "Frame %d   Launch %d   Clean exits %d   %s" % [frames, launches, quits, mode], HORIZONTAL_ALIGNMENT_LEFT, -1, 28, Color("bdd0df"))
	var connected := Input.get_connected_joypads()
	for slot in range(4):
		var center := Vector2(size.x * (slot + 0.5) / 4.0, size.y * 0.68)
		var active := slot in connected
		draw_circle(center, 74, COLORS[slot] if active else Color("263a4b"))
		var axis := Vector2(Input.get_joy_axis(slot, JOY_AXIS_LEFT_X), Input.get_joy_axis(slot, JOY_AXIS_LEFT_Y)) if active else Vector2.ZERO
		draw_circle(center + axis * 45, 18, Color.WHITE)
		draw_string(font, center + Vector2(-62, 120), "PAD %d: %s" % [slot, "ON" if active else "OFF"], HORIZONTAL_ALIGNMENT_LEFT, -1, 26, Color.WHITE)
	draw_string(font, Vector2(64, size.y - 70), "Left stick moves each pad marker. A requests rumble. Close game saves.", HORIZONTAL_ALIGNMENT_LEFT, -1, 27, Color("bdd0df"))


func on_pad_connection(device: int, connected: bool) -> void:
	emit("pad_connection", {"device": device, "connected": connected,
		"name": Input.get_joy_name(device) if connected else "",
		"guid": Input.get_joy_guid(device) if connected else ""})
	queue_redraw()


func _input(event: InputEvent) -> void:
	if event is InputEventJoypadButton:
		emit("pad_button", {"device": event.device, "button": event.button_index, "pressed": event.pressed})
		if event.pressed and event.button_index == JOY_BUTTON_A:
			Input.start_joy_vibration(event.device, 0.25, 0.75, 0.4)
			emit("rumble_requested", {"device": event.device, "weak": 0.25, "strong": 0.75, "duration": 0.4})
	elif event is InputEventJoypadMotion:
		var key := "%d:%d" % [event.device, event.axis]
		var value: int = roundi(event.axis_value * 10.0)
		if pad_axes.get(key, -999) != value:
			pad_axes[key] = value
			emit("pad_axis", {"device": event.device, "axis": event.axis, "value": event.axis_value})
	queue_redraw()


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST and not quitting:
		quitting = true
		emit("close", {"frames": frames})
		quits += 1
		write_save("close")
		for device in Input.get_connected_joypads():
			Input.stop_joy_vibration(device)
		get_tree().quit(0)
