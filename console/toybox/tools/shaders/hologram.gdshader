// Couchmix Toybox shader (CC0 1.0, by Couchmix): see-through hologram with
// scrolling scanlines, a bright rim and a little flicker.
shader_type spatial;
render_mode unshaded, blend_add, cull_back, depth_draw_never;

uniform vec4 color : source_color = vec4(0.2, 0.85, 1.0, 1.0);
uniform float line_density = 60.0;
uniform float scroll_speed = 1.5;
uniform float flicker : hint_range(0.0, 1.0) = 0.15;

varying vec3 world_pos;

void vertex() {
	world_pos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	float rim = pow(1.0 - clamp(dot(NORMAL, VIEW), 0.0, 1.0), 2.0);
	float lines = 0.55 + 0.45 * sin((world_pos.y - TIME * scroll_speed * 0.2) * line_density);
	float f = 1.0 - flicker * step(0.92, fract(sin(floor(TIME * 20.0) * 12.9898) * 43758.5453));
	ALBEDO = color.rgb * (0.25 + rim * 1.2) * lines * f;
	ALPHA = 1.0;
}
