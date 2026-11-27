extends Node3D
## Code-first 3D Couch Arena Brawler (1-4P) using CouchmixSDK.

const ARENA_RADIUS := 9.0
const MOVE_SPEED := 7.5
const DASH_IMPULSE := 16.0
const WIN_SCORE := 5

var _players: Array = []
var _scores: Array = [0, 0, 0, 0]
var _cam: Camera3D
var _score_label: Label
var _banner_label: Label
var _round_timer: float = 0.0


func _ready() -> void:
	_build_environment()
	_build_arena()
	_build_hud()
	var count := Couchmix.connected_player_count(2, 4)
	_spawn_players(count)
	_update_hud()


func _build_environment() -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color("#12151C")
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color("#CBD5E1")
	env.ambient_light_energy = 0.55
	var world_env := WorldEnvironment.new()
	world_env.environment = env
	add_child(world_env)

	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-52, 34, 0)
	sun.light_energy = 1.25
	add_child(sun)

	_cam = Camera3D.new()
	add_child(_cam)  # look_at only works once the node is in the tree.
	_cam.look_at_from_position(Vector3(0, 14.5, 13.5), Vector3.ZERO, Vector3.UP)


func _build_arena() -> void:
	var floor_mesh := CylinderMesh.new()
	floor_mesh.top_radius = ARENA_RADIUS
	floor_mesh.bottom_radius = ARENA_RADIUS + 0.6
	floor_mesh.height = 1.0
	var floor_mat := StandardMaterial3D.new()
	floor_mat.albedo_color = Color("#242B38")
	floor_mat.roughness = 0.6
	var floor_inst := MeshInstance3D.new()
	floor_inst.mesh = floor_mesh
	floor_inst.material_override = floor_mat
	floor_inst.position = Vector3(0, -0.5, 0)
	add_child(floor_inst)

	var ring_mesh := TorusMesh.new()
	ring_mesh.inner_radius = ARENA_RADIUS - 0.15
	ring_mesh.outer_radius = ARENA_RADIUS + 0.12
	var ring_mat := StandardMaterial3D.new()
	ring_mat.albedo_color = Color("#FF5A2C")
	ring_mat.emission_enabled = true
	ring_mat.emission = Color("#FF5A2C")
	ring_mat.emission_energy_multiplier = 1.4
	var ring := MeshInstance3D.new()
	ring.mesh = ring_mesh
	ring.material_override = ring_mat
	ring.position = Vector3(0, 0.05, 0)
	add_child(ring)


func _build_hud() -> void:
	var hud := Couchmix.make_hud_layer(48)
	add_child(hud["layer"])
	var box := VBoxContainer.new()
	hud["root"].add_child(box)
	_score_label = Couchmix.make_label("", 34, Color("#F4F6FA"))
	_banner_label = Couchmix.make_label("KNOCK RIVALS OUT OF THE RING!  A: Dash", 26, Color("#94A3B8"))
	box.add_child(_score_label)
	box.add_child(_banner_label)


func _spawn_players(count: int) -> void:
	for p in _players:
		if is_instance_valid(p["node"]):
			p["node"].queue_free()
	_players.clear()
	for i in range(count):
		var angle := TAU * float(i) / float(count)
		var rig := Couchmix.build_character_rig(Couchmix.player_color(i), Color("#F8FAFC"), "hero")
		rig.position = Vector3(cos(angle) * 4.5, 0.0, sin(angle) * 4.5)
		add_child(rig)
		_players.append({
			"idx": i,
			"node": rig,
			"vel": Vector3.ZERO,
			"dash_cd": 0.0,
			"alive": true,
			"bot": i >= Input.get_connected_joypads().size() and i >= 1,
		})


func _physics_process(delta: float) -> void:
	if _round_timer > 0.0:
		_round_timer -= delta
		if _round_timer <= 0.0:
			_spawn_players(_players.size())
			_banner_label.text = "NEXT ROUND — A: Dash"
		return

	var alive_list: Array = []
	for p in _players:
		if not p["alive"]:
			continue
		p["dash_cd"] = maxf(0.0, p["dash_cd"] - delta)
		var move := _read_move(p)
		var vel: Vector3 = p["vel"]
		vel.x = lerpf(vel.x, move.x * MOVE_SPEED, delta * 8.0)
		vel.z = lerpf(vel.z, move.y * MOVE_SPEED, delta * 8.0)
		if _wants_dash(p) and p["dash_cd"] <= 0.0 and move.length() > 0.1:
			vel += Vector3(move.x, 0.0, move.y).normalized() * DASH_IMPULSE
			p["dash_cd"] = 0.85
			Couchmix.play_sfx("jump")
			Couchmix.rumble(p["idx"], 0.25, 0.4, 0.1)
		var node: Node3D = p["node"]
		node.position += vel * delta
		if move.length() > 0.15:
			node.rotation.y = atan2(-move.x, -move.y)
		p["vel"] = vel

		var dist := Vector2(node.position.x, node.position.z).length()
		if dist > ARENA_RADIUS + 0.5:
			p["alive"] = false
			node.visible = false
			Couchmix.play_sfx("explosion")
			Couchmix.shake_camera(_cam, 0.35, 0.25)
			Couchmix.rumble(p["idx"], 0.7, 0.9, 0.25)
		else:
			alive_list.append(p)

	# Player-to-player knockback collisions.
	for i in range(alive_list.size()):
		for j in range(i + 1, alive_list.size()):
			var a: Dictionary = alive_list[i]
			var b: Dictionary = alive_list[j]
			var diff: Vector3 = b["node"].position - a["node"].position
			diff.y = 0.0
			var d := diff.length()
			if d > 0.001 and d < 1.1:
				var n := diff / d
				var push := maxf(8.0, (a["vel"] - b["vel"]).length() * 1.1)
				a["vel"] -= n * push
				b["vel"] += n * push
				Couchmix.play_sfx("hit")
				Couchmix.shake_camera(_cam, 0.16, 0.12)
				Couchmix.rumble(a["idx"], 0.4, 0.6, 0.12)
				Couchmix.rumble(b["idx"], 0.4, 0.6, 0.12)

	if alive_list.size() <= 1 and _players.size() > 1:
		if alive_list.size() == 1:
			var w: int = alive_list[0]["idx"]
			_scores[w] += 1
			Couchmix.play_sfx("win")
			_banner_label.text = "PLAYER %d WINS THE ROUND!" % (w + 1)
			if _scores[w] >= WIN_SCORE:
				Couchmix.save_json("stats.json", {"last_winner": w + 1, "scores": _scores})
				_scores = [0, 0, 0, 0]
				_banner_label.text = "PLAYER %d IS CHAMPION!" % (w + 1)
		_update_hud()
		_round_timer = 1.6


func _read_move(p: Dictionary) -> Vector2:
	if not p["bot"]:
		return Couchmix.get_move_vector(p["idx"])
	var pos: Vector3 = p["node"].position
	var to_center := Vector2(-pos.x, -pos.z)
	if to_center.length() > ARENA_RADIUS * 0.65:
		return to_center.normalized()
	for other in _players:
		if other["idx"] != p["idx"] and other["alive"]:
			var d: Vector3 = other["node"].position - pos
			return Vector2(d.x, d.z).normalized() * 0.78
	return Vector2.ZERO


func _wants_dash(p: Dictionary) -> bool:
	if not p["bot"]:
		return Couchmix.is_action_just_pressed(p["idx"], "a")
	return randf() < 0.012


func _update_hud() -> void:
	var parts: PackedStringArray = []
	for i in range(_players.size()):
		parts.append("P%d: %d" % [i + 1, _scores[i]])
	_score_label.text = "   |   ".join(parts)
