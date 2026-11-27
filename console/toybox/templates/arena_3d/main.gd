extends Node3D
## Code-first 3D Couch Arena Brawler (1-4P) using CouchmixSDK.
## Fighters are Toybox characters (shared rig + animations, a weapon in the
## hand_r socket); without the Toybox they fall back to primitive-mesh rigs.

const ARENA_RADIUS := 9.0
const MOVE_SPEED := 7.5
const DASH_IMPULSE := 16.0
const WIN_SCORE := 5
const HEROES := ["knight", "barbarian", "mage", "rogue"]
const WEAPONS := ["props/weapons/sword.glb", "props/weapons/axe.glb", "props/weapons/staff.glb", "props/weapons/knife.glb"]
const BANNERS := ["env/dungeon/banner_red.glb", "env/dungeon/banner_blue.glb", "env/dungeon/banner_green.glb", "env/dungeon/banner_yellow.glb"]

var _players: Array = []
var _scores: Array = [0, 0, 0, 0]
var _cam: Camera3D
var _score_label: Label
var _banner_label: Label
var _round_timer: float = 0.0


func _ready() -> void:
	_build_environment()
	_build_arena()
	_build_dressing()
	_build_hud()
	var count := Couchmix.connected_player_count(2, 4)
	_spawn_players(count)
	_update_hud()
	Couchmix.play_music("music/battle.ogg")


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
	# A Toybox dusk sky behind the ring (lights it too); without the Toybox
	# set_sky() leaves the plain dark background.
	if Couchmix.set_sky("dusk", 0.8, self) != null:
		env.ambient_light_energy = 0.8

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
	# Toybox PBR cobblestone (triplanar, 2 tiles per m), else the flat color.
	var stone := Couchmix.load_material("cobblestone", 0.5)
	floor_inst.material_override = stone if stone != null else floor_mat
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


func _build_dressing() -> void:
	# Player-colored banners and columns behind the ring (Toybox models; the
	# arena still works without them).
	for k in range(BANNERS.size()):
		var banner := Couchmix.load_model(BANNERS[k])
		if banner == null:
			return
		banner.position = Vector3(-7.5 + 5.0 * k, -1.0, -ARENA_RADIUS - 2.2)
		add_child(banner)
	for x in [-10.0, 10.0]:
		var col := Couchmix.load_model("env/arena/column.glb")
		if col != null:
			col.scale = Vector3.ONE * 2.2
			col.position = Vector3(x, -1.0, -ARENA_RADIUS + 1.0)
			add_child(col)


func _make_fighter(i: int) -> Dictionary:
	# A node that steers like the primitive rig (facing -Z), holding either a
	# Toybox character or the primitive fallback.
	var root := Node3D.new()
	var hero := Couchmix.load_character(HEROES[i % HEROES.size()])
	if hero == null:
		root.add_child(Couchmix.build_character_rig(Couchmix.player_color(i), Color("#F8FAFC"), "hero"))
		return {"node": root, "hero": null}
	hero.scale = Vector3.ONE * 0.7
	hero.rotation.y = PI  # Toybox characters face +Z.
	Couchmix.attach_to_socket(hero, "hand_r", Couchmix.load_model(WEAPONS[i % WEAPONS.size()]))
	root.add_child(hero)
	var ring := MeshInstance3D.new()
	var ring_mesh := TorusMesh.new()
	ring_mesh.inner_radius = 0.5
	ring_mesh.outer_radius = 0.66
	ring.mesh = ring_mesh
	var mat := StandardMaterial3D.new()
	mat.albedo_color = Couchmix.player_color(i)
	mat.emission_enabled = true
	mat.emission = Couchmix.player_color(i)
	ring.material_override = mat
	ring.position.y = 0.04
	root.add_child(ring)
	return {"node": root, "hero": hero}


func _anim(p: Dictionary, anim: String, then: String = "", lock: float = 0.0) -> void:
	# Plays a clip on a Toybox fighter; `lock` keeps run/idle from cutting a
	# one-shot (dodge, hit) short.
	if p["hero"] == null:
		return
	if lock <= 0.0 and p["lock"] > 0.0:
		return
	p["lock"] = maxf(p["lock"], lock)
	Couchmix.play_anim(p["hero"], anim, then)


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
		var fighter := _make_fighter(i)
		var rig: Node3D = fighter["node"]
		rig.position = Vector3(cos(angle) * 4.5, 0.0, sin(angle) * 4.5)
		add_child(rig)
		_players.append({
			"idx": i,
			"node": rig,
			"hero": fighter["hero"],
			"lock": 0.0,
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
		p["lock"] = maxf(0.0, p["lock"] - delta)
		var move := _read_move(p)
		var vel: Vector3 = p["vel"]
		vel.x = lerpf(vel.x, move.x * MOVE_SPEED, delta * 8.0)
		vel.z = lerpf(vel.z, move.y * MOVE_SPEED, delta * 8.0)
		if _wants_dash(p) and p["dash_cd"] <= 0.0 and move.length() > 0.1:
			vel += Vector3(move.x, 0.0, move.y).normalized() * DASH_IMPULSE
			p["dash_cd"] = 0.85
			_anim(p, "dodge", "run", 0.5)
			Couchmix.play_sfx("jump")
			Couchmix.rumble(p["idx"], 0.25, 0.4, 0.1)
		var node: Node3D = p["node"]
		node.position += vel * delta
		if move.length() > 0.15:
			node.rotation.y = atan2(-move.x, -move.y)
			_anim(p, "run")
		else:
			_anim(p, "idle")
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
				_anim(a, "punch", "idle", 0.3)
				_anim(b, "hit", "idle", 0.35)
				Couchmix.play_sfx("hit")
				Couchmix.shake_camera(_cam, 0.16, 0.12)
				Couchmix.rumble(a["idx"], 0.4, 0.6, 0.12)
				Couchmix.rumble(b["idx"], 0.4, 0.6, 0.12)

	if alive_list.size() <= 1 and _players.size() > 1:
		if alive_list.size() == 1:
			var w: int = alive_list[0]["idx"]
			_anim(alive_list[0], "dance", "", 2.0)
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
