// Couchmix Toybox shader (CC0 1.0, by Couchmix): flashes a sprite toward a
// color (hits, pickups). Tween "amount" from 1 to 0.
shader_type canvas_item;

uniform vec4 flash_color : source_color = vec4(1.0);
uniform float amount : hint_range(0.0, 1.0) = 0.0;

void fragment() {
	vec4 c = texture(TEXTURE, UV) * COLOR;
	COLOR = vec4(mix(c.rgb, flash_color.rgb, amount), c.a);
}
