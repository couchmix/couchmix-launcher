// Couchmix Toybox shader (CC0 1.0, by Couchmix): an outline around a
// sprite's opaque pixels (leave a pixel or two of transparent margin).
shader_type canvas_item;

uniform vec4 outline_color : source_color = vec4(1.0);
uniform float width : hint_range(0.0, 8.0) = 2.0;

void fragment() {
	vec4 c = texture(TEXTURE, UV);
	vec2 px = TEXTURE_PIXEL_SIZE * width;
	float a = texture(TEXTURE, UV + vec2(px.x, 0.0)).a;
	a = max(a, texture(TEXTURE, UV - vec2(px.x, 0.0)).a);
	a = max(a, texture(TEXTURE, UV + vec2(0.0, px.y)).a);
	a = max(a, texture(TEXTURE, UV - vec2(0.0, px.y)).a);
	a = max(a, texture(TEXTURE, UV + px).a);
	a = max(a, texture(TEXTURE, UV - px).a);
	a = max(a, texture(TEXTURE, UV + vec2(px.x, -px.y)).a);
	a = max(a, texture(TEXTURE, UV + vec2(-px.x, px.y)).a);
	COLOR = mix(vec4(outline_color.rgb, outline_color.a * a), c * COLOR, c.a);
}
