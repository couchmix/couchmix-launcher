extends Node

const LOGICAL_W := 1920.0
const LOGICAL_H := 1080.0
const SETTLE_SECONDS := 0.25
const OVERDRAW_SHADER := preload("res://overdraw_post.gdshader")

const RAMP_STEPS := {
	"sprite2d": [500, 1500, 3000, 6000, 10000, 15000, 22000],
	"overdraw": [25, 75, 150, 300, 500, 800, 1200],
	"lit3d": [50, 150, 300, 600, 1000, 1500, 2500],
}

const DEFAULT_FIXED := {
	"sprite2d": 5000,
	"overdraw": 300,
	"lit3d": 500,
}

const PALETTE := [
	Color("ee6d59"),
	Color("f0cb5a"),
	Color("76cbb0"),
	Color("84b3ed"),
	Color("c77dff"),
	Color("56cfe1"),
]

var workload: String = "sprite2d"
var mode: String = "ramp"
var vsync_enabled: bool = true
var entities_override: int = -1
var step_seconds: float = 2.5
var duration_s: float = 8.0
var lighting: String = "pbr"
var shadows_enabled: bool = false
var keep_open: bool = false
var renderer_name: String = "compatibility"

var steps: Array[int] = []
var current_step: int = 0
var warmup_done: bool = false
var step_active: bool = false
var finished: bool = false
var quitting: bool = false

var step_start_us: int = 0
var last_frame_us: int = 0
var measured_us_sum: int = 0
var frame_ms_samples: Array[float] = []
var total_frames: int = 0
var elapsed_total: float = 0.0

var rng := RandomNumberGenerator.new()

# 2D state (sprite2d / overdraw)
var root_2d: Node2D
var sprite_layer: Node2D
var post_layer: CanvasLayer
var sprite_tex: ImageTexture
var overdraw_tex: ImageTexture
var mix_material: CanvasItemMaterial
var sprites: Array[Sprite2D] = []
var pos_x := PackedFloat32Array()
var pos_y := PackedFloat32Array()
var vel_x := PackedFloat32Array()
var vel_y := PackedFloat32Array()
var rot_z := PackedFloat32Array()
var vel_rot := PackedFloat32Array()

# 3D state (lit3d)
var world_3d: Node3D
var cluster_3d: Node3D
var sphere_mesh: SphereMesh
var lit_materials: Array[StandardMaterial3D] = []
var omni_lights: Array[OmniLight3D] = []
var meshes_3d: Array[MeshInstance3D] = []
var rot3d_x := PackedFloat32Array()
var rot3d_y := PackedFloat32Array()
var vrot3d_x := PackedFloat32Array()
var vrot3d_y := PackedFloat32Array()


func emit_bench(payload: Dictionary) -> void:
	payload["time_ms"] = Time.get_ticks_msec()
	print("ENGINE_BENCH " + JSON.stringify(payload))


func _ready() -> void:
	get_tree().auto_accept_quit = false
	Input.mouse_mode = Input.MOUSE_MODE_HIDDEN
	rng.seed = 0xC00C4D17

	lighting = str(ProjectSettings.get_setting("couchmix/bench/lighting", "pbr"))
	renderer_name = _resolve_renderer_name()

	if not _parse_args():
		get_tree().quit(2)
		return

	Engine.max_fps = 0
	if vsync_enabled:
		DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_ENABLED)
	else:
		DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)

	if mode == "fixed":
		var count: int = entities_override if entities_override > 0 else int(DEFAULT_FIXED[workload])
		steps = [count]
	else:
		steps = []
		for c in RAMP_STEPS[workload]:
			steps.append(int(c))

	_setup_workload()
	_set_entity_count(steps[0])

	var win_size := DisplayServer.window_get_size()
	var active_step_s: float = duration_s if mode == "fixed" else step_seconds
	emit_bench({
		"event": "ready",
		"engine": "godot",
		"engine_version": str(Engine.get_version_info().get("string", "4.7.2")),
		"renderer": renderer_name,
		"graphics_api": _resolve_graphics_api(),
		"workload": workload,
		"mode": mode,
		"vsync": vsync_enabled,
		"entities": steps[0],
		"step_seconds": active_step_s,
		"window_size": [win_size.x, win_size.y],
		"adapter_name": RenderingServer.get_video_adapter_name(),
	})


func _resolve_graphics_api() -> String:
	var drv := RenderingServer.get_current_rendering_driver_name()
	if drv != "" and drv != "dummy":
		return drv
	return str(ProjectSettings.get_setting("couchmix/bench/driver", drv))


func _resolve_renderer_name() -> String:
	var drv := _resolve_graphics_api()
	var method := RenderingServer.get_current_rendering_method()
	var configured := str(ProjectSettings.get_setting("couchmix/bench/renderer", ""))
	if method == "gl_compatibility" or configured in ["compatibility", "compatibility_gles", "compatibility_gl"]:
		if drv == "opengl3" or configured == "compatibility_gl":
			return "compatibility_gl"
		return "compatibility_gles"
	if configured in ["mobile", "forward_plus"]:
		return configured
	if method in ["mobile", "forward_plus"]:
		return method
	return "compatibility_gles"


func _parse_args() -> bool:
	var args := OS.get_cmdline_user_args()
	var i := 0
	while i < args.size():
		var arg := args[i]
		i += 1
		if arg == "--" or arg == "":
			continue
		var key := arg
		var val := ""
		var has_eq := arg.find("=")
		if has_eq >= 0:
			key = arg.substr(0, has_eq)
			val = arg.substr(has_eq + 1)
		elif key == "--keep-open":
			keep_open = true
			continue
		elif i < args.size() and not args[i].begins_with("--"):
			val = args[i]
			i += 1

		match key:
			"--workload":
				workload = val
			"--mode":
				mode = val
			"--vsync":
				if val in ["off", "0", "false"]:
					vsync_enabled = false
				elif val in ["on", "1", "true"]:
					vsync_enabled = true
				else:
					emit_bench({"event": "error", "message": "invalid --vsync", "value": val})
					return false
			"--entities":
				entities_override = int(val)
			"--step-seconds":
				step_seconds = maxf(0.1, float(val))
			"--duration":
				duration_s = maxf(0.1, float(val))
			"--lighting":
				lighting = val
			"--shadows":
				shadows_enabled = val in ["on", "1", "true"]
			"--keep-open":
				keep_open = val == "" or val in ["1", "true", "on"]
			_:
				pass

	if workload not in ["sprite2d", "overdraw", "lit3d"]:
		emit_bench({"event": "error", "message": "invalid --workload", "value": workload})
		return false
	if mode not in ["ramp", "fixed"]:
		emit_bench({"event": "error", "message": "invalid --mode", "value": mode})
		return false
	if lighting not in ["pbr", "lambert", "vertex"]:
		emit_bench({"event": "error", "message": "invalid --lighting", "value": lighting})
		return false
	return true


func _setup_workload() -> void:
	if workload == "sprite2d":
		_setup_2d_base()
		sprite_tex = _build_checker_circle_texture(32)
	elif workload == "overdraw":
		_setup_2d_base()
		overdraw_tex = _build_radial_overdraw_texture(256)
		mix_material = CanvasItemMaterial.new()
		mix_material.blend_mode = CanvasItemMaterial.BLEND_MODE_MIX
		post_layer = CanvasLayer.new()
		post_layer.layer = 10
		add_child(post_layer)
		var post_rect := ColorRect.new()
		post_rect.position = Vector2.ZERO
		post_rect.size = Vector2(LOGICAL_W, LOGICAL_H)
		post_rect.mouse_filter = Control.MOUSE_FILTER_IGNORE
		var smat := ShaderMaterial.new()
		smat.shader = OVERDRAW_SHADER
		post_rect.material = smat
		post_layer.add_child(post_rect)
	elif workload == "lit3d":
		_setup_lit3d_scene()


func _setup_2d_base() -> void:
	root_2d = Node2D.new()
	add_child(root_2d)
	var bg := ColorRect.new()
	bg.position = Vector2.ZERO
	bg.size = Vector2(LOGICAL_W, LOGICAL_H)
	bg.color = Color(0.04, 0.05, 0.08, 1.0)
	bg.mouse_filter = Control.MOUSE_FILTER_IGNORE
	root_2d.add_child(bg)
	sprite_layer = Node2D.new()
	root_2d.add_child(sprite_layer)


func _build_checker_circle_texture(size_px: int) -> ImageTexture:
	var img := Image.create_empty(size_px, size_px, false, Image.FORMAT_RGBA8)
	var half := float(size_px - 1) * 0.5
	var max_r := float(size_px) * 0.46
	for y in range(size_px):
		for x in range(size_px):
			var dx := float(x) - half
			var dy := float(y) - half
			var dist := sqrt(dx * dx + dy * dy)
			if dist > max_r + 0.8:
				img.set_pixel(x, y, Color(0.0, 0.0, 0.0, 0.0))
			else:
				var edge_alpha := clampf(max_r + 0.8 - dist, 0.0, 1.0)
				var cell := ((x >> 2) + (y >> 2)) & 1
				var lum := 0.96 if cell == 0 else 0.58
				if dist > max_r - 1.8:
					lum = 1.0
				img.set_pixel(x, y, Color(lum, lum, lum, edge_alpha))
	return ImageTexture.create_from_image(img)


func _build_radial_overdraw_texture(size_px: int) -> ImageTexture:
	var img := Image.create_empty(size_px, size_px, false, Image.FORMAT_RGBA8)
	var half := float(size_px - 1) * 0.5
	var inv_half := 1.0 / maxf(1.0, half)
	for y in range(size_px):
		for x in range(size_px):
			var nx := (float(x) - half) * inv_half
			var ny := (float(y) - half) * inv_half
			var r2 := nx * nx + ny * ny
			# Peak alpha ~0.18 with non-zero soft tail across the full quad so fragments blend heavily
			var alpha := clampf(0.168 * exp(-2.4 * r2) + 0.012, 0.012, 0.18)
			var core := clampf(1.0 - r2 * 0.42, 0.45, 1.0)
			img.set_pixel(x, y, Color(core, core, core, alpha))
	return ImageTexture.create_from_image(img)


func _setup_lit3d_scene() -> void:
	world_3d = Node3D.new()
	add_child(world_3d)

	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.04, 0.06, 0.09, 1.0)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(0.55, 0.64, 0.78, 1.0)
	env.ambient_light_energy = 0.35
	var world_env := WorldEnvironment.new()
	world_env.environment = env
	world_3d.add_child(world_env)

	var cam := Camera3D.new()
	cam.position = Vector3(0.0, 2.2, 24.0)
	cam.fov = 55.0
	cam.near = 0.2
	cam.far = 120.0
	world_3d.add_child(cam)
	cam.look_at(Vector3.ZERO, Vector3.UP)
	cam.make_current()

	var dir_light := DirectionalLight3D.new()
	dir_light.rotation_degrees = Vector3(-42.0, -35.0, 0.0)
	dir_light.light_energy = 1.25
	dir_light.light_color = Color(1.0, 0.97, 0.92)
	dir_light.shadow_enabled = shadows_enabled
	world_3d.add_child(dir_light)

	var omni_colors := [
		Color("ff6b6b"),
		Color("ffd166"),
		Color("06d6a0"),
		Color("4cc9f0"),
	]
	for i in range(4):
		var omni := OmniLight3D.new()
		omni.light_color = omni_colors[i]
		omni.light_energy = 2.4
		omni.omni_range = 30.0
		omni.omni_attenuation = 1.1
		omni.shadow_enabled = false
		world_3d.add_child(omni)
		omni_lights.append(omni)
	_update_orbiting_lights(0.0)

	sphere_mesh = SphereMesh.new()
	sphere_mesh.radial_segments = 16
	sphere_mesh.rings = 8
	sphere_mesh.radius = 0.42
	sphere_mesh.height = 0.84

	lit_materials.clear()
	for i in range(PALETTE.size()):
		var mat := StandardMaterial3D.new()
		mat.albedo_color = PALETTE[i]
		mat.metallic = 0.3
		mat.roughness = 0.45
		if lighting == "lambert":
			mat.metallic = 0.0
			mat.diffuse_mode = BaseMaterial3D.DIFFUSE_LAMBERT
			mat.specular_mode = BaseMaterial3D.SPECULAR_DISABLED
			mat.disable_ambient_light = true
			mat.disable_receive_shadows = true
			mat.disable_fog = true
		elif lighting == "vertex":
			mat.shading_mode = BaseMaterial3D.SHADING_MODE_PER_VERTEX
		lit_materials.append(mat)

	cluster_3d = Node3D.new()
	world_3d.add_child(cluster_3d)


func _set_entity_count(target: int) -> void:
	if workload == "sprite2d" or workload == "overdraw":
		_set_2d_count(target)
	elif workload == "lit3d":
		_set_3d_count(target)


func _set_2d_count(target: int) -> void:
	var current := sprites.size()
	if target < current:
		for i in range(current - 1, target - 1, -1):
			sprites[i].queue_free()
		sprites.resize(target)
		pos_x.resize(target)
		pos_y.resize(target)
		vel_x.resize(target)
		vel_y.resize(target)
		rot_z.resize(target)
		vel_rot.resize(target)
		return

	if target == current:
		return

	var is_overdraw := workload == "overdraw"
	var margin_x := 120.0 if is_overdraw else 16.0
	var margin_y := 120.0 if is_overdraw else 16.0

	pos_x.resize(target)
	pos_y.resize(target)
	vel_x.resize(target)
	vel_y.resize(target)
	rot_z.resize(target)
	vel_rot.resize(target)

	for i in range(current, target):
		var sp := Sprite2D.new()
		var x := rng.randf_range(margin_x, LOGICAL_W - margin_x)
		var y := rng.randf_range(margin_y, LOGICAL_H - margin_y)
		var angle := rng.randf_range(0.0, TAU)
		var speed := rng.randf_range(70.0, 180.0) if is_overdraw else rng.randf_range(120.0, 320.0)
		var r := rng.randf_range(0.0, TAU)
		var vr := rng.randf_range(-0.6, 0.6) if is_overdraw else rng.randf_range(-2.4, 2.4)
		var col: Color = PALETTE[i % PALETTE.size()]

		if is_overdraw:
			sp.texture = overdraw_tex
			sp.scale = Vector2(1.5, 1.5) # 256 * 1.5 = 384x384 px
			sp.material = mix_material
			sp.self_modulate = Color(col.r, col.g, col.b, 1.0)
		else:
			sp.texture = sprite_tex
			sp.self_modulate = col

		sp.position = Vector2(x, y)
		sp.rotation = r
		sprite_layer.add_child(sp)
		sprites.append(sp)

		pos_x[i] = x
		pos_y[i] = y
		vel_x[i] = cos(angle) * speed
		vel_y[i] = sin(angle) * speed
		rot_z[i] = r
		vel_rot[i] = vr


func _set_3d_count(target: int) -> void:
	var current := meshes_3d.size()
	if target < current:
		for i in range(current - 1, target - 1, -1):
			meshes_3d[i].queue_free()
		meshes_3d.resize(target)
		rot3d_x.resize(target)
		rot3d_y.resize(target)
		vrot3d_x.resize(target)
		vrot3d_y.resize(target)
		return

	if target == current:
		return

	rot3d_x.resize(target)
	rot3d_y.resize(target)
	vrot3d_x.resize(target)
	vrot3d_y.resize(target)

	var golden_angle := PI * (3.0 - sqrt(5.0))
	for i in range(current, target):
		var mi := MeshInstance3D.new()
		mi.mesh = sphere_mesh
		mi.material_override = lit_materials[i % lit_materials.size()]
		if not shadows_enabled:
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF

		# Deterministic layered golden-spiral shell inside frustum (radius 2.2 .. 11.2)
		var u := fmod(float(i) * 0.6180339887 + 0.13, 1.0)
		var v := fmod(float(i) * 0.3819660113 + 0.29, 1.0)
		var ny := 1.0 - 2.0 * v
		var ring_r := sqrt(maxf(0.0, 1.0 - ny * ny))
		var theta := float(i) * golden_angle
		var radius := 2.2 + 9.0 * pow(u, 0.55)
		mi.position = Vector3(cos(theta) * ring_r * radius, ny * radius * 0.68, sin(theta) * ring_r * radius)

		var rx := rng.randf_range(0.0, TAU)
		var ry := rng.randf_range(0.0, TAU)
		mi.rotation = Vector3(rx, ry, 0.0)
		cluster_3d.add_child(mi)
		meshes_3d.append(mi)

		rot3d_x[i] = rx
		rot3d_y[i] = ry
		vrot3d_x[i] = rng.randf_range(-1.8, 1.8)
		vrot3d_y[i] = rng.randf_range(-2.2, 2.2)


func _update_workload(dt: float) -> void:
	elapsed_total += dt
	if workload == "sprite2d" or workload == "overdraw":
		var is_overdraw := workload == "overdraw"
		var min_x := 120.0 if is_overdraw else 16.0
		var max_x := LOGICAL_W - min_x
		var min_y := 120.0 if is_overdraw else 16.0
		var max_y := LOGICAL_H - min_y
		var n := sprites.size()
		for i in range(n):
			var x := pos_x[i] + vel_x[i] * dt
			var y := pos_y[i] + vel_y[i] * dt
			if x < min_x:
				x = min_x
				vel_x[i] = -vel_x[i]
			elif x > max_x:
				x = max_x
				vel_x[i] = -vel_x[i]
			if y < min_y:
				y = min_y
				vel_y[i] = -vel_y[i]
			elif y > max_y:
				y = max_y
				vel_y[i] = -vel_y[i]
			var r := rot_z[i] + vel_rot[i] * dt
			pos_x[i] = x
			pos_y[i] = y
			rot_z[i] = r
			var sp := sprites[i]
			sp.position = Vector2(x, y)
			sp.rotation = r
	elif workload == "lit3d":
		_update_orbiting_lights(elapsed_total)
		cluster_3d.rotation.y = elapsed_total * 0.18
		var n := meshes_3d.size()
		for i in range(n):
			var rx := rot3d_x[i] + vrot3d_x[i] * dt
			var ry := rot3d_y[i] + vrot3d_y[i] * dt
			rot3d_x[i] = rx
			rot3d_y[i] = ry
			meshes_3d[i].rotation = Vector3(rx, ry, 0.0)


func _update_orbiting_lights(t: float) -> void:
	for i in range(omni_lights.size()):
		var phase := t * (0.85 + float(i) * 0.15) + float(i) * (TAU * 0.25)
		var orbit_r := 13.5
		var lx := cos(phase) * orbit_r
		var lz := sin(phase) * orbit_r
		var ly := sin(t * 1.1 + float(i) * 1.4) * 5.0
		omni_lights[i].position = Vector3(lx, ly, lz)


func _begin_step(index: int) -> void:
	current_step = index
	var count := steps[index]
	emit_bench({
		"event": "step",
		"workload": workload,
		"step": index,
		"entities": count,
	})
	var now_us := Time.get_ticks_usec()
	step_start_us = now_us
	last_frame_us = now_us
	measured_us_sum = 0
	frame_ms_samples.clear()
	step_active = true


func _percentile(sorted_vals: Array[float], p: float) -> float:
	var n := sorted_vals.size()
	if n == 0:
		return 0.0
	if n == 1:
		return sorted_vals[0]
	var rank := (p / 100.0) * float(n - 1)
	var lo := int(floor(rank))
	var hi := mini(lo + 1, n - 1)
	var frac := rank - float(lo)
	return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


func _finish_current_step() -> void:
	var sorted_ms: Array[float] = frame_ms_samples.duplicate()
	sorted_ms.sort()
	var n: int = sorted_ms.size()
	var dur_s: float = float(measured_us_sum) / 1000000.0
	var fps: float = (float(n) / dur_s) if dur_s > 0.0 else 0.0
	var p50: float = _percentile(sorted_ms, 50.0)
	var p95: float = _percentile(sorted_ms, 95.0)
	var p99: float = _percentile(sorted_ms, 99.0)
	var max_ms: float = sorted_ms[n - 1] if n > 0 else 0.0
	var over_16_8 := 0
	var over_20 := 0
	for ms in frame_ms_samples:
		if ms > 16.8:
			over_16_8 += 1
		if ms > 20.0:
			over_20 += 1

	emit_bench({
		"event": "step_summary",
		"workload": workload,
		"step": current_step,
		"entities": steps[current_step],
		"duration_s": snappedf(dur_s, 0.001),
		"frames": n,
		"fps": snappedf(fps, 0.01),
		"frame_ms_p50": snappedf(p50, 0.001),
		"frame_ms_p95": snappedf(p95, 0.001),
		"frame_ms_p99": snappedf(p99, 0.001),
		"frame_ms_max": snappedf(max_ms, 0.001),
		"over_16_8ms": over_16_8,
		"over_20ms": over_20,
	})


func _process(delta: float) -> void:
	if quitting:
		return

	# Allow one rendered frame before starting step 0 timing so cold shader compilation
	# happens during initial presentation rather than distorting step 0 frame stats.
	if not warmup_done:
		_update_workload(minf(delta, 0.05))
		warmup_done = true
		return

	if not step_active:
		_begin_step(0)
		_update_workload(minf(delta, 0.05))
		return

	if finished:
		_update_workload(minf(delta, 0.05))
		return

	var now_us := Time.get_ticks_usec()
	var dt_us := maxi(1, now_us - last_frame_us)
	var frame_ms := float(dt_us) / 1000.0
	last_frame_us = now_us
	total_frames += 1

	_update_workload(minf(float(dt_us) / 1000000.0, 0.1))

	var step_target_s: float = duration_s if mode == "fixed" else step_seconds
	var settle_s: float = minf(SETTLE_SECONDS, step_target_s * 0.5)
	var elapsed_s: float = float(now_us - step_start_us) / 1000000.0
	if elapsed_s > settle_s:
		frame_ms_samples.append(frame_ms)
		measured_us_sum += dt_us

	if elapsed_s >= step_target_s and frame_ms_samples.size() >= 1:
		_finish_current_step()
		if current_step + 1 < steps.size():
			var next_step := current_step + 1
			_set_entity_count(steps[next_step])
			_begin_step(next_step)
		else:
			finished = true
			emit_bench({
				"event": "done",
				"workload": workload,
				"mode": mode,
				"total_frames": total_frames,
			})
			if not keep_open and not quitting:
				quitting = true
				get_tree().quit(0)


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST and not quitting:
		quitting = true
		get_tree().quit(0)
