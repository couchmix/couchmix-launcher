"""Converts .fbx models (with their skeletons and animations) to .glb with
Godot's own FBX importer (ufbx) and glTF exporter, run headless, scaling
each so it stands `height` m tall. build.py calls convert(); nothing on the
console runs this.

convert(godot, work_dir, [(in.fbx, out.glb, height), ...]) -> {out: (clips, aabb_size)}
"""
import os
import subprocess

CONVERT_GD = r"""extends SceneTree
# args: <in.fbx> <out.glb> <height> ...
func _init() -> void:
	var a := OS.get_cmdline_user_args()
	var i := 0
	while i + 2 < a.size():
		var doc := FBXDocument.new()
		var st := FBXState.new()
		if doc.append_from_file(a[i], st) != OK:
			print("FBX FAIL ", a[i])
			i += 3
			continue
		var scene := doc.generate_scene(st) as Node3D
		var box := posed_aabb(scene)
		var want := float(a[i + 2])
		if box.size.y > 0.0001 and want > 0.0:
			scene.scale = scene.scale * (want / box.size.y)
		var g := GLTFDocument.new()
		var gs := GLTFState.new()
		var err := g.append_from_scene(scene, gs)
		if err == OK:
			err = g.write_to_filesystem(gs, a[i + 1])
		var ap := scene.find_child("AnimationPlayer", true, false) as AnimationPlayer
		var clips := PackedStringArray()
		if ap != null:
			clips = ap.get_animation_list()
		print("FBX OK ", a[i + 1], " err=", err, " height=", box.size.y, " clips=", ",".join(clips))
		scene.free()
		i += 3
	quit()


# The model's bounds as it stands: skinned meshes by their vertices moved
# by their bones (a skinned mesh's own AABB is in bind space, often cm).
static func posed_aabb(scene: Node3D) -> AABB:
	var box := AABB()
	var first := true
	for node in scene.find_children("*", "MeshInstance3D", true, false):
		var mi := node as MeshInstance3D
		if mi.mesh == null:
			continue
		var skel := mi.get_node_or_null(mi.skeleton) as Skeleton3D
		for surf in range(mi.mesh.get_surface_count()):
			var arr := mi.mesh.surface_get_arrays(surf)
			var verts: PackedVector3Array = arr[Mesh.ARRAY_VERTEX]
			var bones = arr[Mesh.ARRAY_BONES]
			var weights = arr[Mesh.ARRAY_WEIGHTS]
			var skinned := skel != null and mi.skin != null and bones != null and weights != null
			var per := 4
			if skinned and verts.size() > 0:
				per = int(bones.size() / verts.size())
			var xforms: Array[Transform3D] = []
			if skinned:
				for b in range(mi.skin.get_bind_count()):
					var bi := mi.skin.get_bind_bone(b)
					if bi < 0:
						bi = skel.find_bone(mi.skin.get_bind_name(b))
					xforms.append(xform_of(skel) * skel.get_bone_global_pose(bi) * mi.skin.get_bind_pose(b))
			for v in range(0, verts.size(), maxi(1, verts.size() / 4000)):
				var p := verts[v]
				if skinned:
					var acc := Vector3.ZERO
					var wsum := 0.0
					for k in range(per):
						var w: float = weights[v * per + k]
						if w > 0.0:
							acc += (xforms[bones[v * per + k]] * p) * w
							wsum += w
					p = acc / wsum if wsum > 0.0 else xform_of(mi) * p
				else:
					p = xform_of(mi) * p
				if first:
					box = AABB(p, Vector3.ZERO)
					first = false
				else:
					box = box.expand(p)
	return box


# A node's transform in its scene (works outside the tree, unlike global_transform).
static func xform_of(n: Node) -> Transform3D:
	var x := Transform3D.IDENTITY
	var cur := n
	while cur != null and cur is Node3D:
		x = (cur as Node3D).transform * x
		cur = cur.get_parent()
	return x
"""


def convert(godot, work, jobs):
    proj = os.path.join(work, "fbx_proj")
    os.makedirs(proj, exist_ok=True)
    with open(os.path.join(proj, "project.godot"), "w") as f:
        f.write('config_version=5\n[application]\nconfig/name="fbx2glb"\n')
    with open(os.path.join(proj, "convert.gd"), "w") as f:
        f.write(CONVERT_GD)
    args = []
    for src, dst, height in jobs:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        args += [src, dst, str(height)]
    r = subprocess.run([godot, "--headless", "--path", proj, "--script", "res://convert.gd", "--", *args],
                       capture_output=True, text=True, timeout=900)
    out = {}
    for line in r.stdout.splitlines():
        if line.startswith("FBX OK "):
            parts = line.split()
            out[parts[2]] = line
        elif line.startswith("FBX FAIL"):
            raise RuntimeError(line)
    missing = [d for _, d, _ in jobs if d not in out]
    if missing:
        raise RuntimeError(f"fbx2glb: no output for {missing}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return out
