shader_type canvas_item;

void fragment() {
	highp vec2 uv = UV;
	highp vec2 px = TEXTURE_PIXEL_SIZE;
	highp vec2 centered = uv - vec2(0.5);
	highp float dist2 = dot(centered, centered);

	// 5-tap post-process: chromatic aberration (R/B shifted) + vertical taps + center
	highp vec2 ca_offset = centered * (0.004 + dist2 * 0.008);
	mediump vec3 c_center = texture(TEXTURE, uv).rgb;
	mediump float r_shift = texture(TEXTURE, clamp(uv + ca_offset, vec2(0.0), vec2(1.0))).r;
	mediump float b_shift = texture(TEXTURE, clamp(uv - ca_offset, vec2(0.0), vec2(1.0))).b;
	mediump vec3 c_up = texture(TEXTURE, clamp(uv - vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;
	mediump vec3 c_down = texture(TEXTURE, clamp(uv + vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;

	mediump vec3 col = vec3(r_shift, c_center.g, b_shift) * 0.65 + (c_up + c_down) * 0.175;

	// 1080p scanline modulation + radial vignette
	highp float scan = 0.92 + 0.08 * sin(uv.y * 1080.0 * 3.14159265);
	highp float vignette = clamp(1.0 - dist2 * 1.35, 0.25, 1.0);
	COLOR = vec4(col * (scan * vignette), 1.0);
}
