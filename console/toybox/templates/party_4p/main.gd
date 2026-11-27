extends Node3D
## Code-first 4P Couch Crown-Chase Party Game using CouchmixSDK.
## Players are one Toybox character tinted in each player's color, animated
## from the shared clips; without the Toybox they're primitive-mesh rigs.

const ARENA_HALF := 8.5
const WIN_POINTS := 100.0
const FLAGS := ["env/platformer/flag.glb", "env/platformer/tree.glb", "env/platformer/flag.glb", "env/platformer/tree.glb"]

var _players: Array = []
var _crown: MeshInstance3D
var _crown_holder: int = -1
var _steal_cd: float = 0.0
var _hud_label: Label
var _cam: Camera3D
var _mascot: Node3D  # a Toybox creature that cheers the crown holder


func _ready() -> void:
	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color("#161B26")
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color("#E2E8F0")
	env.ambient_light_energy = 0.65
	var we := WorldEnvironment.new()
	we.environment = env
	add_child(we)

	var light := DirectionalLight3D.new()
	light.rotation_degrees = Vector3(-55, 25, 0)
	add_child(light)

	_cam = Camera3D.new()
	add_child(_cam)  # look_at only works once the node is in the tree.
	_cam.look_at_from_position(Vector3(0, 15.0, 11.0), Vector3.ZERO, Vector3.UP)

	var floor_inst := MeshInstance3D.new()
	var bm := BoxMesh.new()
	bm.size = Vector3(ARENA_HALF * 2.0, 0.8, ARENA_HALF * 2.0)
	floor_inst.mesh = bm
	var fm := StandardMaterial3D.new()
	fm.albedo_color = Color("#263042")
	floor_inst.material_override = fm
	floor_inst.position = Vector3(0, -0.4, 0)
	add_child(floor_inst)

	_crown = MeshInstance3D.new()
	var cm := TorusMesh.new()
	cm.inner_radius = 0.22
	cm.outer_radius = 0.42
	_crown.mesh = cm
	var cmat := StandardMaterial3D.new()
	cmat.albedo_color = Color("#FBBF24")
	cmat.emission_enabled = true
	cmat.emission = Color("#FBBF24")
	_crown.material_override = cmat
	_crown.position = Vector3(0, 0.7, 0)
	add_child(_crown)

	# Toybox dressing on the corners (skipped without the Toybox).
	for k in range(FLAGS.size()):
		var prop := Couchmix.load_model(FLAGS[k])
		if prop == null:
			break
		var corner := Vector3(1 if k % 2 == 0 else -1, 0, 1 if k < 2 else -1)
		prop.position = corner * (ARENA_HALF - 0.6)
		prop.scale = Vector3.ONE * 1.6
		add_child(prop)

	# A Toybox creature by the arena that dances whenever the crown changes
	# hands (none without the Toybox).
	_mascot = Couchmix.load_creature("penguin")
	if _mascot:
		_mascot.position = Vector3(0, 0, -ARENA_HALF - 1.0)
		_mascot.scale = Vector3.ONE * 0.8
		add_child(_mascot)

	var hud := Couchmix.make_hud_layer(48)
	add_child(hud["layer"])
	_hud_label = Couchmix.make_label("", 32, Color("#F8FAFC"))
	hud["root"].add_child(_hud_label)

	var count := Couchmix.connected_player_count(2, 4)
	for i in range(count):
		var a := TAU * float(i) / float(count)
		var rig := Node3D.new()  # faces -Z, like the primitive rig
		var hero := Couchmix.load_character("skeleton_minion")
		if hero:
			hero.scale = Vector3.ONE * 0.7
			hero.rotation.y = PI  # Toybox characters face +Z.
			Couchmix.tint_model(hero, Couchmix.player_color(i).lightened(0.3))
			rig.add_child(hero)
		else:
			rig.add_child(Couchmix.build_character_rig(Couchmix.player_color(i), Color("#F8FAFC"), "hero"))
		rig.position = Vector3(cos(a) * 5.0, 0.0, sin(a) * 5.0)
		add_child(rig)
		_players.append({"idx": i, "node": rig, "hero": hero, "points": 0.0, "bot": i >= max(1, Input.get_connected_joypads().size())})
	_update_hud()
	Couchmix.play_music("music/party.ogg")


func _physics_process(delta: float) -> void:
	_steal_cd = maxf(0.0, _steal_cd - delta)
	_crown.rotation.y += delta * 3.0

	for p in _players:
		var mv := _input_for(p)
		var spd := 6.6 if p["idx"] == _crown_holder else 7.8
		var node: Node3D = p["node"]
		node.position.x = clampf(node.position.x + mv.x * spd * delta, -ARENA_HALF + 0.7, ARENA_HALF - 0.7)
		node.position.z = clampf(node.position.z + mv.y * spd * delta, -ARENA_HALF + 0.7, ARENA_HALF - 0.7)
		if mv.length() > 0.15:
			node.rotation.y = atan2(-mv.x, -mv.y)
		if p["hero"]:
			Couchmix.play_anim(p["hero"], "run" if mv.length() > 0.15 else "idle")

		if _crown_holder == -1 and node.position.distance_to(_crown.position) < 1.2:
			_crown_holder = p["idx"]
			_steal_cd = 0.6
			Couchmix.play_sfx("score")
			Couchmix.play_anim(_mascot, "dance")
			Couchmix.rumble(p["idx"], 0.3, 0.5, 0.12)

	if _crown_holder >= 0:
		var holder: Dictionary = _players[_crown_holder]
		_crown.position = holder["node"].position + Vector3(0, 1.85, 0)
		holder["points"] += delta * 14.0
		if _steal_cd <= 0.0:
			for p in _players:
				if p["idx"] != _crown_holder and p["node"].position.distance_to(holder["node"].position) < 1.15:
					_crown_holder = p["idx"]
					_steal_cd = 0.65
					Couchmix.play_sfx("hit")
					Couchmix.play_anim(_mascot, "yes", "idle")
					Couchmix.shake_camera(_cam, 0.2, 0.14)
					Couchmix.rumble(p["idx"], 0.4, 0.6, 0.14)
					break
		if holder["points"] >= WIN_POINTS:
			Couchmix.play_sfx("win")
			Couchmix.play_sfx("sfx/voice/you_win.ogg")
			for p in _players:
				p["points"] = 0.0
			_crown_holder = -1
			_crown.position = Vector3(0, 0.7, 0)
	_update_hud()


func _input_for(p: Dictionary) -> Vector2:
	if not p["bot"]:
		return Couchmix.get_move_vector(p["idx"])
	var pos: Vector3 = p["node"].position
	var target: Vector3 = _crown.position
	if _crown_holder == p["idx"]:
		return Vector2(-pos.x, -pos.z).normalized() * -0.75
	return Vector2(target.x - pos.x, target.z - pos.z).normalized() * 0.78


func _update_hud() -> void:
	var parts: PackedStringArray = []
	for p in _players:
		var mark := " [CROWN]" if p["idx"] == _crown_holder else ""
		parts.append("P%d: %d%s" % [p["idx"] + 1, int(p["points"]), mark])
	_hud_label.text = "   |   ".join(parts)
