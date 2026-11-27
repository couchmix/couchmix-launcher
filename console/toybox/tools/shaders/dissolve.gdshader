// Couchmix Toybox shader (CC0 1.0, by Couchmix): burns a model away. Tween
// "progress" from 0 (whole) to 1 (gone); the edge glows edge_color.
shader_type spatial;

uniform vec4 albedo : source_color = vec4(1.0);
uniform sampler2D albedo_texture : source_color, filter_linear_mipmap, hint_default_white;
uniform float progress : hint_range(0.0, 1.0) = 0.0;
uniform float edge_width : hint_range(0.0, 0.3) = 0.06;
uniform vec4 edge_color : source_color = vec4(1.0, 0.5, 0.1, 1.0);
uniform float noise_scale = 4.0;

varying vec3 local_pos;

float hash(vec3 p) {
	p = fract(p * 0.3183099 + 0.1);
	p *= 17.0;
	return fract(p.x * p.y * p.z * (p.x + p.y + p.z));
}

float noise(vec3 x) {
	vec3 i = floor(x);
	vec3 f = fract(x);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(mix(hash(i), hash(i + vec3(1, 0, 0)), f.x), mix(hash(i + vec3(0, 1, 0)), hash(i + vec3(1, 1, 0)), f.x), f.y),
		mix(mix(hash(i + vec3(0, 0, 1)), hash(i + vec3(1, 0, 1)), f.x), mix(hash(i + vec3(0, 1, 1)), hash(i + vec3(1, 1, 1)), f.x), f.y), f.z);
}

void vertex() {
	local_pos = VERTEX;
}

void fragment() {
	float n = noise(local_pos * noise_scale) * 0.65 + noise(local_pos * noise_scale * 2.7) * 0.35;
	float cut = progress * (1.0 + edge_width);
	if (n < cut - edge_width) {
		discard;
	}
	ALBEDO = albedo.rgb * texture(albedo_texture, UV).rgb * COLOR.rgb;
	float edge = 1.0 - smoothstep(0.0, edge_width, n - (cut - edge_width));
	EMISSION = edge_color.rgb * edge * 3.0 * step(0.001, progress);
}
