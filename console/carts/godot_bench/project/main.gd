extends Node

const LOGICAL_W := 1920.0
const LOGICAL_H := 1080.0
const SETTLE_SECONDS := 0.25
const CLEAR_COLOR := Color(0.04, 0.05, 0.08, 1.0)
const OVERDRAW_SHADER := preload("res://overdraw_post.gdshader")
const SPRITE_CHECKER_PATH := "res://assets/sprite_checker.png"
const OVERDRAW_GLOW_PATH := "res://assets/overdraw_glow.png"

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
var batching: String = "multimesh"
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
var entity_count: int = 0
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
var overdraw_container: SubViewportContainer
var overdraw_viewport: SubViewport
var sprite_tex: Texture2D
var overdraw_tex: Texture2D
var multimesh_inst_2d: MultiMeshInstance2D
var multimesh_2d: MultiMesh
var mm2d_buf := PackedFloat32Array()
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
var multimesh_inst_3d: MultiMeshInstance3D
var multimesh_3d: MultiMesh
var mm3d_buf := PackedFloat32Array()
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

	get_viewport().disable_3d = (workload != "lit3d")
	RenderingServer.set_default_clear_color(CLEAR_COLOR)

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
		"batching": batching,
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
			"--batching":
				batching = val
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
	if batching not in ["multimesh", "nodes"]:
		emit_bench({"event": "error", "message": "invalid --batching", "value": batching})
		return false
	if lighting not in ["pbr", "lambert", "vertex"]:
		emit_bench({"event": "error", "message": "invalid --lighting", "value": lighting})
		return false
	return true


func _setup_workload() -> void:
	if workload == "sprite2d":
		_setup_2d_base()
		if ResourceLoader.exists(SPRITE_CHECKER_PATH):
			sprite_tex = ResourceLoader.load(SPRITE_CHECKER_PATH, "Texture2D") as Texture2D
		if sprite_tex == null:
			sprite_tex = _build_checker_circle_texture(32)
		if batching == "multimesh":
			_setup_2d_multimesh(sprite_tex, Vector2(32.0, 32.0))
	elif workload == "overdraw":
		_setup_overdraw_scene()
		if ResourceLoader.exists(OVERDRAW_GLOW_PATH):
			overdraw_tex = ResourceLoader.load(OVERDRAW_GLOW_PATH, "Texture2D") as Texture2D
		if overdraw_tex == null:
			overdraw_tex = _build_radial_overdraw_texture(256)
		if batching == "multimesh":
			_setup_2d_multimesh(overdraw_tex, Vector2(384.0, 384.0))
	elif workload == "lit3d":
		_setup_lit3d_scene()


func _setup_2d_base() -> void:
	root_2d = Node2D.new()
	add_child(root_2d)
	sprite_layer = Node2D.new()
	root_2d.add_child(sprite_layer)


func _setup_overdraw_scene() -> void:
	overdraw_container = SubViewportContainer.new()
	overdraw_container.position = Vector2.ZERO
	overdraw_container.size = Vector2(LOGICAL_W, LOGICAL_H)
	overdraw_container.stretch = false
	overdraw_container.mouse_filter = Control.MOUSE_FILTER_IGNORE
	overdraw_container.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	overdraw_container.texture_repeat = CanvasItem.TEXTURE_REPEAT_DISABLED
	var smat := ShaderMaterial.new()
	smat.shader = OVERDRAW_SHADER
	overdraw_container.material = smat
	add_child(overdraw_container)

	overdraw_viewport = SubViewport.new()
	overdraw_viewport.size = Vector2i(int(LOGICAL_W), int(LOGICAL_H))
	overdraw_viewport.disable_3d = true
	overdraw_viewport.transparent_bg = false
	overdraw_viewport.use_hdr_2d = false
	overdraw_viewport.msaa_2d = Viewport.MSAA_DISABLED
	overdraw_viewport.render_target_update_mode = SubViewport.UPDATE_ALWAYS
	overdraw_container.add_child(overdraw_viewport)

	sprite_layer = Node2D.new()
	overdraw_viewport.add_child(sprite_layer)


func _setup_2d_multimesh(tex: Texture2D, quad_size: Vector2) -> void:
	var quad := QuadMesh.new()
	quad.size = quad_size
	multimesh_2d = MultiMesh.new()
	multimesh_2d.transform_format = MultiMesh.TRANSFORM_2D
	multimesh_2d.use_colors = true
	multimesh_2d.mesh = quad
	multimesh_2d.custom_aabb = AABB(
		Vector3(-512.0, -512.0, -1.0),
		Vector3(LOGICAL_W + 1024.0, LOGICAL_H + 1024.0, 2.0)
	)
	multimesh_inst_2d = MultiMeshInstance2D.new()
	multimesh_inst_2d.texture = tex
	multimesh_inst_2d.multimesh = multimesh_2d
	sprite_layer.add_child(multimesh_inst_2d)


func _build_checker_circle_texture(size_px: int) -> ImageTexture:
	var bytes := PackedByteArray()
	bytes.resize(size_px * size_px * 4)
	var half := float(size_px - 1) * 0.5
	var max_r := float(size_px) * 0.46
	var idx := 0
	for y: int in size_px:
		var dy := float(y) - half
		var dy2 := dy * dy
		var y_cell := y >> 2
		for x: int in size_px:
			var dx := float(x) - half
			var dist := sqrt(dx * dx + dy2)
			if dist <= max_r + 0.8:
				var edge_alpha := clampf(max_r + 0.8 - dist, 0.0, 1.0)
				var cell := ((x >> 2) + y_cell) & 1
				var lum := 0.96 if cell == 0 else 0.58
				if dist > max_r - 1.8:
					lum = 1.0
				var c_byte := roundi(lum * 255.0)
				bytes[idx] = c_byte
				bytes[idx + 1] = c_byte
				bytes[idx + 2] = c_byte
				bytes[idx + 3] = roundi(edge_alpha * 255.0)
			idx += 4
	var img := Image.create_from_data(size_px, size_px, false, Image.FORMAT_RGBA8, bytes)
	return ImageTexture.create_from_image(img)


func _build_radial_overdraw_texture(size_px: int) -> ImageTexture:
	var bytes := PackedByteArray()
	bytes.resize(size_px * size_px * 4)
	var half := float(size_px - 1) * 0.5
	var inv_half := 1.0 / maxf(1.0, half)
	var idx := 0
	for y: int in size_px:
		var ny := (float(y) - half) * inv_half
		var ny2 := ny * ny
		for x: int in size_px:
			var nx := (float(x) - half) * inv_half
			var r2 := nx * nx + ny2
			# Peak alpha ~0.18 with non-zero soft tail across the full quad so fragments blend heavily
			var alpha := clampf(0.168 * exp(-2.4 * r2) + 0.012, 0.012, 0.18)
			var core := clampf(1.0 - r2 * 0.42, 0.45, 1.0)
			var c_byte := roundi(core * 255.0)
			bytes[idx] = c_byte
			bytes[idx + 1] = c_byte
			bytes[idx + 2] = c_byte
			bytes[idx + 3] = roundi(alpha * 255.0)
			idx += 4
	var img := Image.create_from_data(size_px, size_px, false, Image.FORMAT_RGBA8, bytes)
	return ImageTexture.create_from_image(img)


func _configure_lit_material(mat: StandardMaterial3D) -> void:
	mat.metallic = 0.3
	mat.roughness = 0.45
	mat.disable_receive_shadows = not shadows_enabled
	if not shadows_enabled:
		mat.disable_fog = true
	if lighting == "lambert":
		mat.metallic = 0.0
		mat.diffuse_mode = BaseMaterial3D.DIFFUSE_LAMBERT
		mat.specular_mode = BaseMaterial3D.SPECULAR_DISABLED
		mat.disable_ambient_light = true
		mat.disable_fog = true
	elif lighting == "vertex":
		mat.shading_mode = BaseMaterial3D.SHADING_MODE_PER_VERTEX
		mat.disable_fog = true
	else:
		mat.disable_fog = true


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

	cluster_3d = Node3D.new()
	world_3d.add_child(cluster_3d)

	lit_materials.clear()
	if batching == "multimesh":
		var mm_mat := StandardMaterial3D.new()
		_configure_lit_material(mm_mat)
		mm_mat.albedo_color = Color.WHITE
		mm_mat.vertex_color_use_as_albedo = true
		mm_mat.vertex_color_is_srgb = true

		multimesh_3d = MultiMesh.new()
		multimesh_3d.transform_format = MultiMesh.TRANSFORM_3D
		multimesh_3d.use_colors = true
		multimesh_3d.mesh = sphere_mesh
		multimesh_3d.custom_aabb = AABB(Vector3(-14.0, -14.0, -14.0), Vector3(28.0, 28.0, 28.0))

		multimesh_inst_3d = MultiMeshInstance3D.new()
		multimesh_inst_3d.multimesh = multimesh_3d
		multimesh_inst_3d.material_override = mm_mat
		if not shadows_enabled:
			multimesh_inst_3d.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		cluster_3d.add_child(multimesh_inst_3d)
	else:
		for i in range(PALETTE.size()):
			var mat := StandardMaterial3D.new()
			_configure_lit_material(mat)
			mat.albedo_color = PALETTE[i]
			lit_materials.append(mat)


func _set_entity_count(target: int) -> void:
	if workload == "sprite2d" or workload == "overdraw":
		_set_2d_count(target)
	elif workload == "lit3d":
		_set_3d_count(target)


func _set_2d_count(target: int) -> void:
	var current := entity_count
	if target == current:
		return

	if target < current:
		if batching == "multimesh":
			mm2d_buf.resize(target * 12)
			multimesh_2d.instance_count = target
			if target > 0:
				multimesh_2d.buffer = mm2d_buf
		else:
			for i in range(current - 1, target - 1, -1):
				sprites[i].queue_free()
			sprites.resize(target)
		pos_x.resize(target)
		pos_y.resize(target)
		vel_x.resize(target)
		vel_y.resize(target)
		rot_z.resize(target)
		vel_rot.resize(target)
		entity_count = target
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

	var px := pos_x
	var py := pos_y
	var vx := vel_x
	var vy := vel_y
	var rz := rot_z
	var vrot := vel_rot

	if batching == "multimesh":
		mm2d_buf.resize(target * 12)
		var buf := mm2d_buf
		# QuadMesh (+w, +h) has UV (0,0) at +h/2 (3D +Y up); negating the 2D Y basis column
		# (y_x = sin(r), y_y = -cos(r)) aligns QuadMesh UVs identically with Sprite2D while
		# keeping QuadMesh.size positive for valid AABB bounds.
		for i: int in range(current, target):
			var x := rng.randf_range(margin_x, LOGICAL_W - margin_x)
			var y := rng.randf_range(margin_y, LOGICAL_H - margin_y)
			var angle := rng.randf_range(0.0, TAU)
			var speed := rng.randf_range(70.0, 180.0) if is_overdraw else rng.randf_range(120.0, 320.0)
			var r := rng.randf_range(0.0, TAU)
			var vr := rng.randf_range(-0.6, 0.6) if is_overdraw else rng.randf_range(-2.4, 2.4)
			var col: Color = PALETTE[i % PALETTE.size()]

			px[i] = x
			py[i] = y
			vx[i] = cos(angle) * speed
			vy[i] = sin(angle) * speed
			rz[i] = r
			vrot[i] = vr

			var c := cos(r)
			var s := sin(r)
			var base := i * 12
			buf[base] = c
			buf[base + 1] = s
			buf[base + 2] = 0.0
			buf[base + 3] = x
			buf[base + 4] = s
			buf[base + 5] = -c
			buf[base + 6] = 0.0
			buf[base + 7] = y
			buf[base + 8] = col.r
			buf[base + 9] = col.g
			buf[base + 10] = col.b
			buf[base + 11] = 1.0 if is_overdraw else col.a

		multimesh_2d.instance_count = target
		if target > 0:
			multimesh_2d.buffer = buf
	else:
		var od_scale := Vector2(1.5, 1.5)
		for i: int in range(current, target):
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
				sp.self_modulate = Color(col.r, col.g, col.b, 1.0)
				sp.transform = Transform2D(r, od_scale, 0.0, Vector2(x, y))
			else:
				sp.texture = sprite_tex
				sp.self_modulate = col
				sp.transform = Transform2D(r, Vector2(x, y))

			sprite_layer.add_child(sp)
			sprites.append(sp)

			px[i] = x
			py[i] = y
			vx[i] = cos(angle) * speed
			vy[i] = sin(angle) * speed
			rz[i] = r
			vrot[i] = vr

	entity_count = target


func _set_3d_count(target: int) -> void:
	var current := entity_count
	if target == current:
		return

	if target < current:
		if batching == "multimesh":
			mm3d_buf.resize(target * 16)
			multimesh_3d.instance_count = target
			if target > 0:
				multimesh_3d.buffer = mm3d_buf
		else:
			for i in range(current - 1, target - 1, -1):
				meshes_3d[i].queue_free()
			meshes_3d.resize(target)
		rot3d_x.resize(target)
		rot3d_y.resize(target)
		vrot3d_x.resize(target)
		vrot3d_y.resize(target)
		entity_count = target
		return

	rot3d_x.resize(target)
	rot3d_y.resize(target)
	vrot3d_x.resize(target)
	vrot3d_y.resize(target)

	var rx_arr := rot3d_x
	var ry_arr := rot3d_y
	var vrx_arr := vrot3d_x
	var vry_arr := vrot3d_y
	var golden_angle := PI * (3.0 - sqrt(5.0))

	if batching == "multimesh":
		mm3d_buf.resize(target * 16)
		var buf := mm3d_buf
		for i: int in range(current, target):
			# Deterministic layered golden-spiral shell inside frustum (radius 2.2 .. 11.2)
			var u := fmod(float(i) * 0.6180339887 + 0.13, 1.0)
			var v := fmod(float(i) * 0.3819660113 + 0.29, 1.0)
			var ny := 1.0 - 2.0 * v
			var ring_r := sqrt(maxf(0.0, 1.0 - ny * ny))
			var theta := float(i) * golden_angle
			var radius := 2.2 + 9.0 * pow(u, 0.55)
			var ox := cos(theta) * ring_r * radius
			var oy := ny * radius * 0.68
			var oz := sin(theta) * ring_r * radius

			var rx := rng.randf_range(0.0, TAU)
			var ry := rng.randf_range(0.0, TAU)
			var vrx := rng.randf_range(-1.8, 1.8)
			var vry := rng.randf_range(-2.2, 2.2)
			var col: Color = PALETTE[i % PALETTE.size()]

			rx_arr[i] = rx
			ry_arr[i] = ry
			vrx_arr[i] = vrx
			vry_arr[i] = vry

			var sx := sin(rx)
			var cx := cos(rx)
			var sy := sin(ry)
			var cy := cos(ry)
			var base := i * 16
			buf[base] = cy
			buf[base + 1] = sy * sx
			buf[base + 2] = sy * cx
			buf[base + 3] = ox
			buf[base + 4] = 0.0
			buf[base + 5] = cx
			buf[base + 6] = -sx
			buf[base + 7] = oy
			buf[base + 8] = -sy
			buf[base + 9] = cy * sx
			buf[base + 10] = cy * cx
			buf[base + 11] = oz
			buf[base + 12] = col.r
			buf[base + 13] = col.g
			buf[base + 14] = col.b
			buf[base + 15] = 1.0

		multimesh_3d.instance_count = target
		if target > 0:
			multimesh_3d.buffer = buf
	else:
		for i: int in range(current, target):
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

			rx_arr[i] = rx
			ry_arr[i] = ry
			vrx_arr[i] = rng.randf_range(-1.8, 1.8)
			vry_arr[i] = rng.randf_range(-2.2, 2.2)

	entity_count = target


func _update_workload(dt: float) -> void:
	elapsed_total += dt
	if workload == "sprite2d" or workload == "overdraw":
		var is_overdraw := workload == "overdraw"
		var min_x := 120.0 if is_overdraw else 16.0
		var max_x := LOGICAL_W - min_x
		var min_y := 120.0 if is_overdraw else 16.0
		var max_y := LOGICAL_H - min_y
		var n := entity_count
		var px := pos_x
		var py := pos_y
		var vx := vel_x
		var vy := vel_y
		var rz := rot_z
		var vrot := vel_rot

		if batching == "multimesh":
			var buf := mm2d_buf
			for i: int in n:
				var x := px[i] + vx[i] * dt
				var y := py[i] + vy[i] * dt
				if x < min_x:
					x = min_x
					vx[i] = -vx[i]
				elif x > max_x:
					x = max_x
					vx[i] = -vx[i]
				if y < min_y:
					y = min_y
					vy[i] = -vy[i]
				elif y > max_y:
					y = max_y
					vy[i] = -vy[i]
				var r := rz[i] + vrot[i] * dt
				px[i] = x
				py[i] = y
				rz[i] = r
				var c := cos(r)
				var s := sin(r)
				var base := i * 12
				buf[base] = c
				buf[base + 1] = s
				buf[base + 3] = x
				buf[base + 4] = s
				buf[base + 5] = -c
				buf[base + 7] = y
			if n > 0:
				multimesh_2d.buffer = buf
		else:
			var sp_arr := sprites
			if is_overdraw:
				var od_scale := Vector2(1.5, 1.5)
				for i: int in n:
					var x := px[i] + vx[i] * dt
					var y := py[i] + vy[i] * dt
					if x < min_x:
						x = min_x
						vx[i] = -vx[i]
					elif x > max_x:
						x = max_x
						vx[i] = -vx[i]
					if y < min_y:
						y = min_y
						vy[i] = -vy[i]
					elif y > max_y:
						y = max_y
						vy[i] = -vy[i]
					var r := rz[i] + vrot[i] * dt
					px[i] = x
					py[i] = y
					rz[i] = r
					sp_arr[i].transform = Transform2D(r, od_scale, 0.0, Vector2(x, y))
			else:
				for i: int in n:
					var x := px[i] + vx[i] * dt
					var y := py[i] + vy[i] * dt
					if x < min_x:
						x = min_x
						vx[i] = -vx[i]
					elif x > max_x:
						x = max_x
						vx[i] = -vx[i]
					if y < min_y:
						y = min_y
						vy[i] = -vy[i]
					elif y > max_y:
						y = max_y
						vy[i] = -vy[i]
					var r := rz[i] + vrot[i] * dt
					px[i] = x
					py[i] = y
					rz[i] = r
					sp_arr[i].transform = Transform2D(r, Vector2(x, y))
	elif workload == "lit3d":
		_update_orbiting_lights(elapsed_total)
		cluster_3d.rotation.y = elapsed_total * 0.18
		var n := entity_count
		var rx_arr := rot3d_x
		var ry_arr := rot3d_y
		var vrx_arr := vrot3d_x
		var vry_arr := vrot3d_y

		if batching == "multimesh":
			var buf := mm3d_buf
			for i: int in n:
				var rx := rx_arr[i] + vrx_arr[i] * dt
				var ry := ry_arr[i] + vry_arr[i] * dt
				rx_arr[i] = rx
				ry_arr[i] = ry
				var sx := sin(rx)
				var cx := cos(rx)
				var sy := sin(ry)
				var cy := cos(ry)
				var base := i * 16
				buf[base] = cy
				buf[base + 1] = sy * sx
				buf[base + 2] = sy * cx
				buf[base + 4] = 0.0
				buf[base + 5] = cx
				buf[base + 6] = -sx
				buf[base + 8] = -sy
				buf[base + 9] = cy * sx
				buf[base + 10] = cy * cx
			if n > 0:
				multimesh_3d.buffer = buf
		else:
			var m_arr := meshes_3d
			for i: int in n:
				var rx := rx_arr[i] + vrx_arr[i] * dt
				var ry := ry_arr[i] + vry_arr[i] * dt
				rx_arr[i] = rx
				ry_arr[i] = ry
				m_arr[i].rotation = Vector3(rx, ry, 0.0)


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
