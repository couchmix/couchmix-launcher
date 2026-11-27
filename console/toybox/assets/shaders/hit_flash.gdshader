// Couchmix Toybox shader (CC0 1.0, by Couchmix): a flash of color over a
// model (material_overlay), for hits and pickups. flash_model() tweens
// "amount" from 1 to 0.
shader_type spatial;
render_mode unshaded, blend_mix, depth_draw_never, depth_test_disabled;

uniform vec4 flash_color : source_color = vec4(1.0);
uniform float amount : hint_range(0.0, 1.0) = 0.0;

void fragment() {
	ALBEDO = flash_color.rgb;
	ALPHA = amount * flash_color.a;
}
