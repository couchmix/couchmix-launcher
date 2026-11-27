"""Post-pass: downsize the textures embedded in the built .glb files (256 px,
512 px for the prototype grid) and the particle PNGs (128 px), with Godot's
Lanczos resize. Usage: python3 -I textures.py <out_assets> <work_dir> <godot>"""
import glob
import hashlib
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glbtool
OUT, WORK, GODOT = sys.argv[1], sys.argv[2], sys.argv[3]
PROJ = os.path.join(WORK, "resize_proj")
RESIZE_GD = """extends Node
# args: <in.png> <out.png> <max_size> ...: downsizes so neither side exceeds max_size.
func _ready() -> void:
	var a := OS.get_cmdline_user_args()
	var i := 0
	while i + 2 < a.size():
		var img := Image.load_from_file(a[i])
		var m := int(a[i + 2])
		var w := img.get_width()
		var h := img.get_height()
		if w > m or h > m:
			var f := float(m) / float(maxi(w, h))
			img.resize(maxi(1, int(w * f)), maxi(1, int(h * f)), Image.INTERPOLATE_LANCZOS)
		img.save_png(a[i + 1])
		i += 3
	print("RESIZED ", i / 3)
	get_tree().quit()
"""
os.makedirs(PROJ, exist_ok=True)
with open(os.path.join(PROJ, "project.godot"), "w") as f:
    f.write('config_version=5\n[application]\nconfig/name="resize"\nrun/main_scene="res://main.tscn"\n')
with open(os.path.join(PROJ, "main.tscn"), "w") as f:
    f.write('[gd_scene load_steps=2 format=3]\n\n[ext_resource type="Script" path="res://main.gd" id="1"]\n\n'
            '[node name="Main" type="Node"]\nscript = ExtResource("1")\n')
with open(os.path.join(PROJ, "main.gd"), "w") as f:
    f.write(RESIZE_GD)
os.makedirs(os.path.join(WORK, "in"), exist_ok=True)
os.makedirs(os.path.join(WORK, "out"), exist_ok=True)
def max_size(rel):
    return 512 if rel.startswith("env/prototype/") else 256
todo = {}
glbs = sorted(glob.glob(os.path.join(OUT, "**", "*.glb"), recursive=True))
parsed = {}
for p in glbs:
    rel = os.path.relpath(p, OUT)
    j, bufs = glbtool.load(p)
    blobs = glbtool._views_to_blobs(j, bufs)
    parsed[p] = (j, blobs)
    for im in j.get("images", []):
        data = blobs[im["bufferView"]]
        w, h = struct.unpack(">II", data[16:24])
        m = max_size(rel)
        if max(w, h) <= m:
            continue
        key = hashlib.sha256(data).hexdigest() + f"_{m}"
        if key not in todo:
            src = os.path.join(WORK, "in", key + ".png")
            with open(src, "wb") as f:
                f.write(data)
            todo[key] = (src, os.path.join(WORK, "out", key + ".png"), m)
args = []
for src, dst, m in todo.values():
    if not os.path.exists(dst):
        args += [src, dst, str(m)]
if args:
    r = subprocess.run([GODOT, "--headless", "--path", PROJ, "--", *args], capture_output=True, text=True)
    print(r.stdout[-300:], r.stderr[-300:])
changed = 0
for p, (j, blobs) in parsed.items():
    rel = os.path.relpath(p, OUT)
    dirty = False
    for im in j.get("images", []):
        data = blobs[im["bufferView"]]
        key = hashlib.sha256(data).hexdigest() + f"_{max_size(rel)}"
        if key in todo:
            blobs[im["bufferView"]] = open(todo[key][1], "rb").read()
            dirty = True
    if dirty:
        binary = glbtool.prune(j, blobs)
        glbtool.write_glb(p, j, binary)
        changed += 1
print("textures resized:", len(todo), "glbs rewritten:", changed)
# Plain particle PNGs: 512 px soft shapes, 128 px is plenty on screen and in VRAM.
args = []
for p in sorted(glob.glob(os.path.join(OUT, "particles", "*.png"))):
    w, h = struct.unpack(">II", open(p, "rb").read(24)[16:24])
    if max(w, h) > 128:
        args += [p, p, "128"]
if args:
    r = subprocess.run([GODOT, "--headless", "--path", PROJ, "--", *args], capture_output=True, text=True)
    print("particles:", r.stdout.strip().splitlines()[-1])
