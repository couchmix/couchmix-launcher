// Couchmix Toybox shader (CC0 1.0, by Couchmix): toon / cel shading with a
// rim light. apply_shader(model, "toon") keeps each mesh's own texture.
shader_type spatial;

uniform vec4 albedo : source_color = vec4(1.0);
uniform sampler2D albedo_texture : source_color, filter_linear_mipmap, hint_default_white;
uniform float bands : hint_range(1.0, 8.0) = 3.0;
uniform float softness : hint_range(0.0, 0.5) = 0.05;
uniform vec4 rim_color : source_color = vec4(1.0);
uniform float rim_strength : hint_range(0.0, 2.0) = 0.35;

void fragment() {
	ALBEDO = albedo.rgb * texture(albedo_texture, UV).rgb * COLOR.rgb;
	float rim = pow(1.0 - clamp(dot(NORMAL, VIEW), 0.0, 1.0), 3.0);
	EMISSION = rim_color.rgb * rim * rim_strength * 0.5;
	ROUGHNESS = 1.0;
}

void light() {
	float ndl = clamp(dot(NORMAL, LIGHT), 0.0, 1.0) * ATTENUATION;
	float stepped = ndl * bands;
	float band = floor(stepped) + smoothstep(0.5 - softness, 0.5 + softness, fract(stepped));
	DIFFUSE_LIGHT += LIGHT_COLOR / PI * clamp(band / bands, 0.0, 1.0);
}
