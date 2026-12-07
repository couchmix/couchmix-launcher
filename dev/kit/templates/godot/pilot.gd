extends Node2D

func _ready():
    position = get_viewport_rect().size / 2

func _process(delta):
    position += Input.get_vector("ui_left", "ui_right", "ui_up", "ui_down") * 320.0 * delta
    position = position.clamp(Vector2.ZERO, get_viewport_rect().size)

func _draw():
    draw_circle(Vector2.ZERO, 24, Color.CORAL)
