"""Skies and PBR maps for the Toybox, made with Godot's own image code
(headless editor): the equirect HDRIs tonemapped to sRGB JPEGs, the
material maps resized. Both load at runtime with Image.load_from_file (no
import step). build.py calls run(); nothing on the console runs this.

run(godot, work, [("sky", in.hdr, out.jpg, width, key), ("map", in, out.jpg, size, quality), ...])
"""
import os
import subprocess

IMAGES_GD = r"""extends SceneTree
# sky <in.hdr> <out.jpg> <width> <key>: auto-exposed (log-average luminance
#   to `key`), ACES-fitted tonemap, sRGB, JPEG.
# map <in> <out.jpg> <size> <quality>: Lanczos-resized to size x size.
func _init() -> void:
	var a := OS.get_cmdline_user_args()
	var i := 0
	while i + 4 < a.size():
		var img := Image.load_from_file(a[i + 1])
		if img == null or img.is_empty():
			print("IMG FAIL ", a[i + 1])
			quit(1)
			return
		if a[i] == "sky":
			_sky(img, a[i + 2], int(a[i + 3]), float(a[i + 4]))
		else:
			var n := int(a[i + 3])
			if img.get_width() != n or img.get_height() != n:
				img.resize(n, n, Image.INTERPOLATE_LANCZOS)
			if img.get_format() != Image.FORMAT_RGB8:
				img.convert(Image.FORMAT_RGB8)
			img.save_jpg(a[i + 2], float(a[i + 4]))
		print("IMG OK ", a[i + 2])
		i += 5
	quit()


func _aces(x: float) -> float:
	return clampf((x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0)


func _srgb(x: float) -> float:
	return 12.92 * x if x <= 0.0031308 else 1.055 * pow(x, 1.0 / 2.4) - 0.055


func _sky(img: Image, out: String, width: int, key: float) -> void:
	img.convert(Image.FORMAT_RGBF)
	if img.get_width() > width:
		img.resize(width, width / 2, Image.INTERPOLATE_BILINEAR)
	var w := img.get_width()
	var h := img.get_height()
	var sum := 0.0
	var n := 0
	for y in range(0, h, 4):
		for x in range(0, w, 4):
			var c := img.get_pixel(x, y)
			sum += log(0.0001 + 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b)
			n += 1
	var exposure := key / exp(sum / float(n))
	var outimg := Image.create(w, h, false, Image.FORMAT_RGB8)
	for y in range(h):
		for x in range(w):
			var c := img.get_pixel(x, y) * exposure
			outimg.set_pixel(x, y, Color(_srgb(_aces(c.r)), _srgb(_aces(c.g)), _srgb(_aces(c.b))))
	outimg.save_jpg(out, 0.85)
"""


def run(godot, work, jobs):
    proj = os.path.join(work, "images_proj")
    os.makedirs(proj, exist_ok=True)
    with open(os.path.join(proj, "project.godot"), "w") as f:
        f.write('config_version=5\n[application]\nconfig/name="images"\n')
    with open(os.path.join(proj, "images.gd"), "w") as f:
        f.write(IMAGES_GD)
    args = []
    for kind, src, dst, size, extra in jobs:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        args += [kind, src, dst, str(size), str(extra)]
    r = subprocess.run([godot, "--headless", "--path", proj, "--script", "res://images.gd", "--", *args],
                       capture_output=True, text=True, timeout=1800)
    done = {ln[len("IMG OK "):] for ln in r.stdout.splitlines() if ln.startswith("IMG OK ")}
    missing = [d for _, _, d, _, _ in jobs if d not in done]
    if missing:
        raise RuntimeError(f"images: no output for {missing}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
