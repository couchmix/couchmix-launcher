shader_type spatial;
render_mode unshaded, fog_disabled;

varying vec3 face_color;

void vertex() {
	// Object-space normals give each axis a stable color while the cube rotates.
	face_color = vec3(0.1) + abs(NORMAL) * vec3(0.65, 0.8, 0.9);
}

void fragment() {
	ALBEDO = face_color;
}
