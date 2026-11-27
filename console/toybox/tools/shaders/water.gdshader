// Couchmix Toybox shader (CC0 1.0, by Couchmix): stylized water for a
// subdivided PlaneMesh (subdivide_width/depth ~32): rolling waves, a
// shallow-to-deep color by viewing angle, glints and soft transparency.
shader_type spatial;
render_mode blend_mix, cull_disabled, depth_draw_opaque;

uniform vec4 shallow_color : source_color = vec4(0.25, 0.75, 0.85, 0.75);
uniform vec4 deep_color : source_color = vec4(0.02, 0.2, 0.45, 0.95);
uniform float wave_height : hint_range(0.0, 2.0) = 0.15;
uniform float wave_scale : hint_range(0.01, 4.0) = 0.6;
uniform float wave_speed : hint_range(0.0, 5.0) = 1.0;
uniform float glint : hint_range(0.0, 1.0) = 0.5;

varying float crest;

float wave(vec2 p, float t) {
	return sin(p.x * wave_scale + t) * 0.5 + sin(p.y * wave_scale * 1.3 + t * 1.2) * 0.35
		+ sin((p.x + p.y) * wave_scale * 2.1 + t * 1.7) * 0.15;
}

void vertex() {
	vec2 p = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xz;
	float t = TIME * wave_speed;
	float h = wave(p, t);
	VERTEX.y += h * wave_height;
	float e = 0.1;
	float hx = wave(p + vec2(e, 0.0), t) - h;
	float hz = wave(p + vec2(0.0, e), t) - h;
	NORMAL = normalize(vec3(-hx * wave_height / e, 1.0, -hz * wave_height / e));
	crest = h;
}

void fragment() {
	float facing = clamp(dot(NORMAL, VIEW), 0.0, 1.0);
	vec4 c = mix(deep_color, shallow_color, pow(facing, 1.5));
	ALBEDO = c.rgb + vec3(smoothstep(0.75, 1.0, crest) * 0.25);
	ALPHA = c.a;
	ROUGHNESS = mix(0.4, 0.05, glint);
	SPECULAR = 0.5 + glint * 0.5;
}
