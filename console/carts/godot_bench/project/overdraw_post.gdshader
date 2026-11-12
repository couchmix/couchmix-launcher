shader_type canvas_item;

uniform sampler2D screen_tex : hint_screen_texture, repeat_disable, filter_linear;

void fragment() {
	vec2 uv = SCREEN_UV;
	vec2 px = SCREEN_PIXEL_SIZE;
	vec2 centered = uv - vec2(0.5);
	float dist2 = dot(centered, centered);

	// 5-tap post-process: chromatic aberration (R/B shifted) + vertical taps + center
	vec2 ca_offset = centered * (0.004 + dist2 * 0.008);
	vec3 c_center = texture(screen_tex, uv).rgb;
	float r_shift = texture(screen_tex, clamp(uv + ca_offset, vec2(0.0), vec2(1.0))).r;
	float b_shift = texture(screen_tex, clamp(uv - ca_offset, vec2(0.0), vec2(1.0))).b;
	vec3 c_up = texture(screen_tex, clamp(uv - vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;
	vec3 c_down = texture(screen_tex, clamp(uv + vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;

	vec3 col = vec3(r_shift, c_center.g, b_shift) * 0.65 + (c_up + c_down) * 0.175;

	// 1080p scanline modulation + radial vignette
	float scan = 0.92 + 0.08 * sin(uv.y * 1080.0 * 3.14159265);
	float vignette = clamp(1.0 - dist2 * 1.35, 0.25, 1.0);
	COLOR = vec4(col * (scan * vignette), 1.0);
}
