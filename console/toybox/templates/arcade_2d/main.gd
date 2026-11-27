extends Node2D
## Code-first 2D Neon Arcade (1-2P co-op) using CouchmixSDK.

const ARENA := Vector2(1920, 1080)
const SPEED := 620.0

var _ships: Array = []
var _hazards: Array = []
var _star: Vector2 = Vector2(960, 540)
var _score: int = 0
var _best: int = 0
var _spawn_cd: float = 0.8
var _cam: Camera2D
var _hud_label: Label


func _ready() -> void:
	_cam = Camera2D.new()
	_cam.position = ARENA * 0.5
	add_child(_cam)

	var saved: Dictionary = Couchmix.load_json("highscore.json", {"best": 0})
	_best = int(saved.get("best", 0))

	var hud := Couchmix.make_hud_layer(48)
	add_child(hud["layer"])
	_hud_label = Couchmix.make_label("", 36, Color("#F4F6FA"))
	hud["root"].add_child(_hud_label)

	var count := Couchmix.connected_player_count(1, 2)
	for i in range(count):
		_ships.append({"idx": i, "pos": Vector2(760 + i * 400, 540), "dash_cd": 0.0})
	_place_star()
	_update_hud()


func _place_star() -> void:
	_star = Vector2(randf_range(160, ARENA.x - 160), randf_range(160, ARENA.y - 160))


func _process(delta: float) -> void:
	for s in _ships:
		s["dash_cd"] = maxf(0.0, s["dash_cd"] - delta)
		var m := Couchmix.get_move_vector(s["idx"])
		var boost := 1.0
		if Couchmix.is_action_just_pressed(s["idx"], "a") and s["dash_cd"] <= 0.0:
			boost = 2.6
			s["dash_cd"] = 0.6
			Couchmix.play_sfx("jump")
		s["pos"] += m * SPEED * boost * delta
		s["pos"].x = clampf(s["pos"].x, 60.0, ARENA.x - 60.0)
		s["pos"].y = clampf(s["pos"].y, 60.0, ARENA.y - 60.0)
		if s["pos"].distance_to(_star) < 52.0:
			_score += 10
			if _score > _best:
				_best = _score
				Couchmix.save_json("highscore.json", {"best": _best})
			Couchmix.play_sfx("score")
			Couchmix.rumble(s["idx"], 0.25, 0.35, 0.1)
			_place_star()
			_update_hud()

	_spawn_cd -= delta
	if _spawn_cd <= 0.0:
		_spawn_cd = maxf(0.28, 0.9 - float(_score) * 0.002)
		var side := randi() % 4
		var pos := Vector2.ZERO
		var vel := Vector2.ZERO
		var spd := randf_range(260.0, 440.0)
		match side:
			0: pos = Vector2(randf_range(80, ARENA.x - 80), -30); vel = Vector2(randf_range(-80, 80), spd)
			1: pos = Vector2(randf_range(80, ARENA.x - 80), ARENA.y + 30); vel = Vector2(randf_range(-80, 80), -spd)
			2: pos = Vector2(-30, randf_range(80, ARENA.y - 80)); vel = Vector2(spd, randf_range(-80, 80))
			_: pos = Vector2(ARENA.x + 30, randf_range(80, ARENA.y - 80)); vel = Vector2(-spd, randf_range(-80, 80))
		_hazards.append({"pos": pos, "vel": vel})

	var next_hazards: Array = []
	for h in _hazards:
		h["pos"] += h["vel"] * delta
		var hit := false
		for s in _ships:
			if s["pos"].distance_to(h["pos"]) < 40.0:
				hit = true
				_score = 0
				_hazards.clear()
				Couchmix.play_sfx("explosion")
				Couchmix.shake_camera(_cam, 18.0, 0.28)
				Couchmix.rumble(s["idx"], 0.8, 0.9, 0.25)
				_update_hud()
				break
		if hit:
			break
		if h["pos"].x > -80 and h["pos"].x < ARENA.x + 80 and h["pos"].y > -80 and h["pos"].y < ARENA.y + 80:
			next_hazards.append(h)
	if not _hazards.is_empty():
		_hazards = next_hazards
	queue_redraw()


func _draw() -> void:
	draw_rect(Rect2(Vector2.ZERO, ARENA), Color("#0F131C"), true)
	draw_circle(_star, 24.0, Color("#FBBF24"))
	for h in _hazards:
		draw_circle(h["pos"], 18.0, Color("#F43F5E"))
	for s in _ships:
		draw_circle(s["pos"], 26.0, Couchmix.player_color(s["idx"]))


func _update_hud() -> void:
	_hud_label.text = "SCORE: %d    BEST: %d    (A: Dash)" % [_score, _best]
