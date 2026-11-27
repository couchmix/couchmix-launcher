"""Offline retargeting of humanoid clips from another rig (Quaternius's
Universal Animation Library, a UE-mannequin-style 65-bone rig) onto the
Toybox's KayKit humanoid rig. Pure stdlib, run by build.py.

Both rigs rest in a T-pose facing +Z, with the character's left on +X, so a
bone's motion is carried over as the world-space rotation it makes away from
its rest pose: for a mapped bone,

    target_global(t) = source_global(t) * source_global_rest^-1 * target_global_rest

and its local rotation is that under its (already posed) parent. Bones the
map leaves out keep their rest pose; the hips also get the source pelvis's
offset from rest, scaled by the ratio of hip heights. Only rotations (and
that one translation) are written, so limb lengths can't change.

check() then measures each clip: for every limb segment (upper/lower arm,
upper/lower leg, foot, the torso) it compares the direction the segment
points in the result with the source's at every frame, minus how far apart
they already were at rest. A twisted or flipped limb shows up as tens of
degrees; build.py refuses clips over the limits.
"""
import math
import struct

import glbtool

COMP = {5120: ("b", 127.0), 5121: ("B", 255.0), 5122: ("h", 32767.0), 5123: ("H", 65535.0), 5126: ("f", None)}
NCOMP = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT4": 16}

# UAL bone -> KayKit bone.
UAL_TO_KAYKIT = {
    "pelvis": "hips", "spine_01": "spine", "spine_03": "chest", "Head": "head",
    "upperarm_l": "upperarm.l", "lowerarm_l": "lowerarm.l", "hand_l": "hand.l",
    "upperarm_r": "upperarm.r", "lowerarm_r": "lowerarm.r", "hand_r": "hand.r",
    "thigh_l": "upperleg.l", "calf_l": "lowerleg.l", "foot_l": "foot.l", "ball_l": "toes.l",
    "thigh_r": "upperleg.r", "calf_r": "lowerleg.r", "foot_r": "foot.r", "ball_r": "toes.r",
}
# (source from, source to, target from, target to): the segments check() compares.
SEGMENTS = [
    ("upperarm_l", "lowerarm_l", "upperarm.l", "lowerarm.l"), ("lowerarm_l", "hand_l", "lowerarm.l", "hand.l"),
    ("upperarm_r", "lowerarm_r", "upperarm.r", "lowerarm.r"), ("lowerarm_r", "hand_r", "lowerarm.r", "hand.r"),
    ("thigh_l", "calf_l", "upperleg.l", "lowerleg.l"), ("calf_l", "foot_l", "lowerleg.l", "foot.l"),
    ("thigh_r", "calf_r", "upperleg.r", "lowerleg.r"), ("calf_r", "foot_r", "lowerleg.r", "foot.r"),
    ("foot_l", "ball_l", "foot.l", "toes.l"), ("foot_r", "ball_r", "foot.r", "toes.r"),
    ("pelvis", "Head", "hips", "head"),
]


# --- quaternion / transform math ----------------------------------------------
def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def qinv(q):
    return (-q[0], -q[1], -q[2], q[3])


def qnorm(q):
    n = math.sqrt(sum(c * c for c in q)) or 1.0
    return tuple(c / n for c in q)


def qrot(q, v):
    return qmul(qmul(q, (v[0], v[1], v[2], 0.0)), qinv(q))[:3]


def qslerp(a, b, t):
    d = sum(x * y for x, y in zip(a, b))
    if d < 0:
        b, d = tuple(-c for c in b), -d
    if d > 0.9995:
        return qnorm(tuple(x + (y - x) * t for x, y in zip(a, b)))
    th = math.acos(min(1.0, d))
    s = math.sin(th)
    return tuple((math.sin((1 - t) * th) * x + math.sin(t * th) * y) / s for x, y in zip(a, b))


def vsub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def angle(a, b):
    la, lb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    if la < 1e-9 or lb < 1e-9:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)) / (la * lb)))))


class Xf:
    """translation, rotation, scale (scale assumed uniform under rotation)."""

    def __init__(self, t=(0.0, 0.0, 0.0), r=(0.0, 0.0, 0.0, 1.0), s=(1.0, 1.0, 1.0)):
        self.t, self.r, self.s = tuple(t), qnorm(tuple(r)), tuple(s)

    def __mul__(self, o):
        st = tuple(a * b for a, b in zip(o.t, self.s))
        return Xf(tuple(a + b for a, b in zip(self.t, qrot(self.r, st))), qmul(self.r, o.r),
                  tuple(a * b for a, b in zip(self.s, o.s)))


# --- glTF access ---------------------------------------------------------------
def read_accessor(j, blobs, idx):
    a = j["accessors"][idx]
    v = j["bufferViews"][a["bufferView"]]
    fmt, norm = COMP[a["componentType"]]
    n = NCOMP[a["type"]]
    size = struct.calcsize("<" + fmt)
    stride = v.get("byteStride", size * n)
    data, off = blobs[a["bufferView"]], a.get("byteOffset", 0)
    out = []
    for i in range(a["count"]):
        vals = struct.unpack_from("<" + fmt * n, data, off + i * stride)
        if norm and a.get("normalized"):
            vals = tuple(max(-1.0, x / norm) for x in vals)
        out.append(vals if n > 1 else vals[0])
    return out


class Rig:
    def __init__(self, path):
        self.j, bufs = glbtool.load(path)
        self.blobs = glbtool._views_to_blobs(self.j, bufs)
        self.nodes = self.j["nodes"]
        self.parent = {}
        for i, n in enumerate(self.nodes):
            for c in n.get("children", []):
                self.parent[c] = i
        self.index = {n.get("name"): i for i, n in enumerate(self.nodes)}
        self.rest = [Xf(n.get("translation", (0, 0, 0)), n.get("rotation", (0, 0, 0, 1)), n.get("scale", (1, 1, 1)))
                     for n in self.nodes]
        self.order = []  # parents before children
        seen = set()

        def visit(i):
            if i in seen:
                return
            if i in self.parent:
                visit(self.parent[i])
            seen.add(i)
            self.order.append(i)
        for i in range(len(self.nodes)):
            visit(i)

    def globals(self, local):
        g = {}
        for i in self.order:
            g[i] = g[self.parent[i]] * local[i] if i in self.parent else local[i]
        return g

    def clip(self, name):
        for a in self.j.get("animations", []):
            if a.get("name") == name:
                return a
        raise KeyError(name)


def sampler_eval(times, values, interp, t):
    """The channel's value at t (CUBICSPLINE: its key values, linearly)."""
    if interp == "CUBICSPLINE":
        values = values[1::3]
    if t <= times[0]:
        return values[0]
    if t >= times[-1]:
        return values[-1]
    lo, hi = 0, len(times) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if times[mid] <= t:
            lo = mid
        else:
            hi = mid
    if interp == "STEP":
        return values[lo]
    f = (t - times[lo]) / max(1e-9, times[hi] - times[lo])
    a, b = values[lo], values[hi]
    if len(a) == 4:
        return qslerp(a, b, f)
    return tuple(x + (y - x) * f for x, y in zip(a, b))


def source_frames(rig, clip_name, fps):
    """[(t, {node: local Xf})] for the clip, resampled at fps."""
    a = rig.clip(clip_name)
    chans = []
    end = 0.0
    for ch in a["channels"]:
        smp = a["samplers"][ch["sampler"]]
        times = read_accessor(rig.j, rig.blobs, smp["input"])
        values = read_accessor(rig.j, rig.blobs, smp["output"])
        chans.append((ch["target"]["node"], ch["target"]["path"], times, values, smp.get("interpolation", "LINEAR")))
        end = max(end, times[-1])
    n = max(2, int(math.ceil(end * fps - 1e-6)) + 1)
    frames = []
    for k in range(n):
        t = min(end, k / fps)
        local = list(rig.rest)
        parts = {}
        for node, path, times, values, interp in chans:
            if path in ("translation", "rotation", "scale"):
                parts.setdefault(node, {})[path] = sampler_eval(times, values, interp, t)
        for node, p in parts.items():
            r = rig.rest[node]
            local[node] = Xf(p.get("translation", r.t), p.get("rotation", r.r), p.get("scale", r.s))
        frames.append((t, local))
    return frames


def retarget(src, dst, clip_name, bone_map=UAL_TO_KAYKIT, fps=30, keyed=None):
    """One source clip on the target rig: (times, {target node: {"rotation": [...],
    "translation": [...]}}, report). keyed: target bone names to key (every
    one of them, so switching clips never leaves a bone posed by the last)."""
    s_rest_g = src.globals(src.rest)
    t_rest_g = dst.globals(dst.rest)
    smap = {dst.index[t]: src.index[s] for s, t in bone_map.items()}
    s_hips, t_hips = src.index["pelvis"], dst.index["hips"]
    # Hip height ratio (world space): how much of the pelvis's travel the hips get.
    scale = t_rest_g[t_hips].t[1] / max(1e-6, s_rest_g[s_hips].t[1])
    keyed_idx = [dst.index[n] for n in (keyed or [])] or sorted(smap)
    times, out = [], {i: {"rotation": []} for i in keyed_idx}
    out.setdefault(t_hips, {"rotation": []})["translation"] = []
    worst = []
    for t, s_local in source_frames(src, clip_name, fps):
        sg = src.globals(s_local)
        tl = list(dst.rest)
        tg = {}
        for i in dst.order:
            par = tg.get(dst.parent[i]) if i in dst.parent else None
            if i in smap:
                si = smap[i]
                want = qmul(qmul(sg[si].r, qinv(s_rest_g[si].r)), t_rest_g[i].r)
                prot = par.r if par else (0.0, 0.0, 0.0, 1.0)
                lr = qnorm(qmul(qinv(prot), want))
                lt = dst.rest[i].t
                if i == t_hips:
                    d = vsub(sg[si].t, s_rest_g[si].t)
                    world = tuple(a + b * scale for a, b in zip(t_rest_g[i].t, d))
                    if par:
                        rel = qrot(qinv(par.r), vsub(world, par.t))
                        lt = tuple(x / s for x, s in zip(rel, par.s))
                    else:
                        lt = world
                tl[i] = Xf(lt, lr, dst.rest[i].s)
            tg[i] = tg[dst.parent[i]] * tl[i] if i in dst.parent else tl[i]
        times.append(t)
        for i in out:
            out[i]["rotation"].append(tl[i].r)
            if "translation" in out[i]:
                out[i]["translation"].append(tl[i].t)
        # Segment directions against the source, minus their rest mismatch.
        for sa, sb, ta, tb in SEGMENTS:
            sdir = vsub(sg[src.index[sb]].t, sg[src.index[sa]].t)
            tdir = vsub(tg[dst.index[tb]].t, tg[dst.index[ta]].t)
            rest_gap = angle(vsub(s_rest_g[src.index[sb]].t, s_rest_g[src.index[sa]].t),
                             vsub(t_rest_g[dst.index[tb]].t, t_rest_g[dst.index[ta]].t))
            worst.append(max(0.0, angle(sdir, tdir) - rest_gap))
    report = {"frames": len(times), "mean_deg": sum(worst) / len(worst), "max_deg": max(worst)}
    named = {dst.nodes[i]["name"]: v for i, v in out.items()}
    return times, named, report


def add_animation(j, blobs, name, times, channels):
    """Appends a clip to j: channels {node index: {path: [values]}}."""
    def acc(values, typ):
        flat = [c for v in values for c in (v if isinstance(v, tuple) else (v,))]
        blobs.append(struct.pack("<%df" % len(flat), *flat))
        j.setdefault("bufferViews", []).append({"buffer": 0, "byteLength": len(blobs[-1])})
        a = {"bufferView": len(j["bufferViews"]) - 1, "componentType": 5126, "count": len(values), "type": typ}
        if typ == "SCALAR":
            a["min"], a["max"] = [min(values)], [max(values)]
        j.setdefault("accessors", []).append(a)
        return len(j["accessors"]) - 1
    tin = acc(times, "SCALAR")
    anim = {"name": name, "channels": [], "samplers": []}
    for node, paths in sorted(channels.items()):
        for path, values in sorted(paths.items()):
            anim["samplers"].append({"input": tin, "output": acc(values, "VEC4" if path == "rotation" else "VEC3"),
                                     "interpolation": "LINEAR"})
            anim["channels"].append({"sampler": len(anim["samplers"]) - 1, "target": {"node": node, "path": path}})
    j.setdefault("animations", []).append(anim)
