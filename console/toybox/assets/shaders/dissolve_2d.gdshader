// Couchmix Toybox shader (CC0 1.0, by Couchmix): burns a sprite away. Tween
// "progress" from 0 (whole) to 1 (gone); the edge glows edge_color.
shader_type canvas_item;

uniform float progress : hint_range(0.0, 1.0) = 0.0;
uniform float edge_width : hint_range(0.0, 0.3) = 0.08;
uniform vec4 edge_color : source_color = vec4(1.0, 0.6, 0.1, 1.0);
uniform float noise_scale = 12.0;

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

float noise(vec2 p) {
	vec2 i = floor(p);
	vec2 f = fract(p);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
}

void fragment() {
	vec4 c = texture(TEXTURE, UV) * COLOR;
	float n = noise(UV * noise_scale) * 0.7 + noise(UV * noise_scale * 2.5) * 0.3;
	float cut = progress * (1.0 + edge_width);
	float keep = step(cut - edge_width, n);
	float edge = (1.0 - smoothstep(0.0, edge_width, n - (cut - edge_width))) * step(0.001, progress);
	COLOR = vec4(mix(c.rgb, edge_color.rgb, edge), c.a * keep);
}
