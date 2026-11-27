// Couchmix Toybox shader (CC0 1.0, by Couchmix): inverted-hull outline.
// apply_shader(model, "outline") puts it on top of the model's own look
// (material_overlay): the back faces, pushed out along their normals.
shader_type spatial;
render_mode unshaded, cull_front;

uniform vec4 outline_color : source_color = vec4(0.05, 0.05, 0.08, 1.0);
uniform float width : hint_range(0.0, 0.2) = 0.03;

void vertex() {
	VERTEX += NORMAL * width;
}

void fragment() {
	ALBEDO = outline_color.rgb;
}
