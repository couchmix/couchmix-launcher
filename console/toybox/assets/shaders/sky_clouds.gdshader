// Couchmix Toybox shader (CC0 1.0, by Couchmix): a cartoon sky with a
// gradient, a sun and clouds drifting by. set_sky("clouds") uses it.
shader_type sky;

uniform vec4 top_color : source_color = vec4(0.22, 0.5, 0.95, 1.0);
uniform vec4 horizon_color : source_color = vec4(0.75, 0.88, 1.0, 1.0);
uniform vec4 ground_color : source_color = vec4(0.35, 0.42, 0.5, 1.0);
uniform vec4 cloud_color : source_color = vec4(1.0, 1.0, 1.0, 1.0);
uniform float cloud_cover : hint_range(0.0, 1.0) = 0.45;
uniform float cloud_speed = 0.01;
uniform vec3 sun_direction = vec3(0.3, 0.6, -0.7);
uniform vec4 sun_color : source_color = vec4(1.0, 0.95, 0.8, 1.0);

float hash(vec2 p) {
	return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}

float noise(vec2 p) {
	vec2 i = floor(p);
	vec2 f = fract(p);
	f = f * f * (3.0 - 2.0 * f);
	return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x), mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x), f.y);
}

float fbm(vec2 p) {
	float v = 0.0;
	float a = 0.5;
	for (int i = 0; i < 4; i++) {
		v += a * noise(p);
		p *= 2.03;
		a *= 0.5;
	}
	return v;
}

void sky() {
	vec3 d = normalize(EYEDIR);
	vec3 col = mix(horizon_color.rgb, top_color.rgb, smoothstep(0.0, 0.6, d.y));
	col = mix(col, ground_color.rgb, smoothstep(0.0, -0.15, d.y));
	float sun = smoothstep(0.995, 0.998, dot(d, normalize(sun_direction)));
	col += sun_color.rgb * (sun * 2.0 + pow(max(dot(d, normalize(sun_direction)), 0.0), 64.0) * 0.4);
	if (d.y > 0.0) {
		vec2 uv = d.xz / (d.y + 0.15) * 1.5 + vec2(TIME * cloud_speed * 10.0, TIME * cloud_speed * 3.0);
		float c = smoothstep(1.0 - cloud_cover, 1.0 - cloud_cover + 0.25, fbm(uv));
		col = mix(col, cloud_color.rgb, c * smoothstep(0.0, 0.2, d.y) * 0.9);
	}
	COLOR = col;
}
