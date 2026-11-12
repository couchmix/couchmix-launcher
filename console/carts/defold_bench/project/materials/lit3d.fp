#version 140

in highp vec3 var_world_pos;
in mediump vec3 var_world_normal;
in mediump vec2 var_texcoord0;
in mediump vec3 var_vertex_light;
in mediump vec3 var_inst_color;

out vec4 out_fragColor;

uniform mediump sampler2D tex0;

uniform fs_uniforms
{
    highp vec4 camera_and_mode; // xyz = camera pos, w = mode (0=pbr, 1=lambert, 2=vertex)
    highp vec4 dir_light;       // xyz = dir toward light, w = energy (1.25)
    highp vec4 point_pos0;      // xyz = pos, w = range (30.0)
    highp vec4 point_pos1;
    highp vec4 point_pos2;
    highp vec4 point_pos3;
};

const mediump float PI = 3.14159265;

mediump vec3 eval_light_pbr(
    mediump vec3 N,
    mediump vec3 V,
    mediump vec3 L,
    mediump vec3 radiance,
    mediump vec3 albedo,
    mediump vec3 F0,
    mediump float roughness,
    mediump float metallic
)
{
    mediump float NdotL = max(dot(N, L), 0.0);
    if (NdotL <= 0.0) {
        return vec3(0.0);
    }
    mediump vec3 H = normalize(V + L);
    mediump float NdotV = max(dot(N, V), 0.001);
    mediump float NdotH = max(dot(N, H), 0.0);
    mediump float VdotH = max(dot(V, H), 0.0);

    // GGX normal distribution + Schlick-GGX geometry + Schlick Fresnel (matching Godot StandardMaterial3D PBR ALU)
    mediump float a = roughness * roughness;
    mediump float a2 = a * a;
    mediump float denom = (NdotH * NdotH) * (a2 - 1.0) + 1.0;
    mediump float D = a2 / max(PI * denom * denom, 0.0001);

    mediump float k = ((roughness + 1.0) * (roughness + 1.0)) * 0.125;
    mediump float G_V = NdotV / (NdotV * (1.0 - k) + k);
    mediump float G_L = NdotL / (NdotL * (1.0 - k) + k);
    mediump float G = G_V * G_L;

    mediump float omv = 1.0 - VdotH;
    mediump float omv2 = omv * omv;
    mediump float omv5 = omv2 * omv2 * omv;
    mediump vec3 F = F0 + (vec3(1.0) - F0) * omv5;
    mediump vec3 specular = (D * G * F) / max(4.0 * NdotV * NdotL, 0.001);
    mediump vec3 kD = (vec3(1.0) - F) * (1.0 - metallic);
    return (kD * albedo / PI + specular) * radiance * NdotL;
}

mediump vec3 eval_point_pbr(
    highp vec3 wpos,
    mediump vec3 N,
    mediump vec3 V,
    highp vec4 lpos_range,
    mediump vec3 lcol,
    mediump vec3 albedo,
    mediump vec3 F0,
    mediump float roughness,
    mediump float metallic
)
{
    highp vec3 to_l = lpos_range.xyz - wpos;
    highp float dist = length(to_l);
    highp float range_m = max(lpos_range.w, 0.01);
    if (dist >= range_m) {
        return vec3(0.0);
    }
    mediump vec3 L = to_l / max(dist, 0.0001);
    highp float norm_d = clamp(1.0 - dist / range_m, 0.0, 1.0);
    mediump float atten = pow(norm_d, 1.1) * 2.4;
    return eval_light_pbr(N, V, L, lcol * atten, albedo, F0, roughness, metallic);
}

mediump vec3 eval_point_lambert(highp vec3 wpos, mediump vec3 N, highp vec4 lpos_range, mediump vec3 lcol)
{
    highp vec3 to_l = lpos_range.xyz - wpos;
    highp float dist = length(to_l);
    highp float range_m = max(lpos_range.w, 0.01);
    if (dist >= range_m) {
        return vec3(0.0);
    }
    mediump vec3 L = to_l / max(dist, 0.0001);
    highp float norm_d = clamp(1.0 - dist / range_m, 0.0, 1.0);
    mediump float atten = pow(norm_d, 1.1) * 2.4;
    return lcol * (max(dot(N, L), 0.0) * atten / PI);
}

void main()
{
    mediump vec3 albedo = texture(tex0, var_texcoord0).rgb * var_inst_color;
    mediump float mode = camera_and_mode.w;

    if (mode > 1.5) {
        // Vertex lighting mode
        mediump vec3 vcol = albedo * var_vertex_light;
        out_fragColor = vec4(vcol / (vcol + vec3(1.0)), 1.0);
        return;
    }

    mediump vec3 N = normalize(var_world_normal);
    mediump vec3 L_dir = normalize(dir_light.xyz);
    mediump vec3 dir_col = vec3(1.0, 0.97, 0.92) * dir_light.w;

    mediump vec3 c0 = vec3(1.0, 0.4196, 0.4196);
    mediump vec3 c1 = vec3(1.0, 0.8196, 0.4);
    mediump vec3 c2 = vec3(0.0235, 0.8392, 0.6275);
    mediump vec3 c3 = vec3(0.298, 0.7882, 0.9412);

    if (mode > 0.5) {
        // Lambert diffuse-only per-pixel mode (ambient disabled, matching Godot lambert)
        mediump vec3 diff = dir_col * (max(dot(N, L_dir), 0.0) / PI);
        diff += eval_point_lambert(var_world_pos, N, point_pos0, c0);
        diff += eval_point_lambert(var_world_pos, N, point_pos1, c1);
        diff += eval_point_lambert(var_world_pos, N, point_pos2, c2);
        diff += eval_point_lambert(var_world_pos, N, point_pos3, c3);
        mediump vec3 col = albedo * diff;
        out_fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
        return;
    }

    // Default PBR mode: metallic = 0.3, roughness = 0.45, 1 directional + 4 orbiting point lights
    mediump vec3 V = normalize(camera_and_mode.xyz - var_world_pos);
    mediump float metallic = 0.3;
    mediump float roughness = 0.45;
    mediump vec3 F0 = mix(vec3(0.04), albedo, metallic);

    mediump vec3 lo = vec3(0.55, 0.64, 0.78) * (0.35 * (1.0 - metallic * 0.5)) * albedo;
    lo += eval_light_pbr(N, V, L_dir, dir_col, albedo, F0, roughness, metallic);
    lo += eval_point_pbr(var_world_pos, N, V, point_pos0, c0, albedo, F0, roughness, metallic);
    lo += eval_point_pbr(var_world_pos, N, V, point_pos1, c1, albedo, F0, roughness, metallic);
    lo += eval_point_pbr(var_world_pos, N, V, point_pos2, c2, albedo, F0, roughness, metallic);
    lo += eval_point_pbr(var_world_pos, N, V, point_pos3, c3, albedo, F0, roughness, metallic);

    // Reinhard tone curve + subtle gamma polish
    mediump vec3 mapped = lo / (lo + vec3(0.85));
    out_fragColor = vec4(mapped, 1.0);
}
