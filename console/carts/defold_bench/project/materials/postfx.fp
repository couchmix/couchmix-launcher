#version 140

in highp vec2 var_texcoord0;

out vec4 out_fragColor;

uniform mediump sampler2D screen_tex;
uniform fs_uniforms
{
    highp vec4 screen_params;
};

void main()
{
    highp vec2 uv = var_texcoord0;
    highp vec2 px = screen_params.xy;
    highp vec2 centered = uv - vec2(0.5);
    highp float dist2 = dot(centered, centered);

    // 5-tap post-process matching Godot overdraw_post.gdshader:
    // chromatic aberration (R/B shifted) + vertical taps + center
    highp vec2 ca_offset = centered * (0.004 + dist2 * 0.008);
    mediump vec3 c_center = texture(screen_tex, uv).rgb;
    mediump float r_shift = texture(screen_tex, clamp(uv + ca_offset, vec2(0.0), vec2(1.0))).r;
    mediump float b_shift = texture(screen_tex, clamp(uv - ca_offset, vec2(0.0), vec2(1.0))).b;
    mediump vec3 c_up = texture(screen_tex, clamp(uv - vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;
    mediump vec3 c_down = texture(screen_tex, clamp(uv + vec2(0.0, px.y * 1.5), vec2(0.0), vec2(1.0))).rgb;

    mediump vec3 col = vec3(r_shift, c_center.g, b_shift) * 0.65 + (c_up + c_down) * 0.175;

    // 1080p scanline modulation + radial vignette
    highp float scan = 0.92 + 0.08 * sin(uv.y * 1080.0 * 3.14159265);
    highp float vignette = clamp(1.0 - dist2 * 1.35, 0.25, 1.0);
    out_fragColor = vec4(col * (scan * vignette), 1.0);
}
