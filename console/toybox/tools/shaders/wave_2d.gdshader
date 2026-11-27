// Couchmix Toybox shader (CC0 1.0, by Couchmix): wobbles a sprite or
// background like a flag, heat haze or water.
shader_type canvas_item;

uniform float amplitude : hint_range(0.0, 0.1) = 0.01;
uniform float frequency = 12.0;
uniform float speed = 2.0;

void fragment() {
	vec2 uv = UV;
	uv.x += sin(uv.y * frequency + TIME * speed) * amplitude;
	uv.y += cos(uv.x * frequency * 0.7 + TIME * speed * 1.3) * amplitude * 0.5;
	COLOR = texture(TEXTURE, uv) * COLOR;
}
