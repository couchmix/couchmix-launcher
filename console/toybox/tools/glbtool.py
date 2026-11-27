"""Small lossless glTF/GLB rewriter: pack .gltf(+.bin+images) into .glb, drop
or rename animations, drop meshes, and prune everything left unreferenced.
Pure stdlib; it only moves bytes and JSON indices around."""
import json
import mimetypes
import os
import struct

JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942


def load(path):
    """Returns (gltf_json, [buffer bytes...]) with every buffer resolved."""
    data = open(path, "rb").read()
    base = os.path.dirname(path)
    glb_bin = None
    if data[:4] == b"glTF":
        _, _, length = struct.unpack_from("<4sII", data, 0)
        off = 12
        j = None
        while off < length:
            clen, ctype = struct.unpack_from("<II", data, off)
            chunk = data[off + 8:off + 8 + clen]
            if ctype == JSON_CHUNK:
                j = json.loads(chunk)
            elif ctype == BIN_CHUNK:
                glb_bin = chunk
            off += 8 + clen
    else:
        j = json.loads(data)
    bufs = []
    for b in j.get("buffers", []):
        uri = b.get("uri")
        if uri is None:
            bufs.append(bytes(glb_bin or b""))
        elif uri.startswith("data:"):
            raise ValueError("data: uris not supported")
        else:
            bufs.append(open(os.path.join(base, uri), "rb").read())
    j["_base"] = base
    return j, bufs


def _views_to_blobs(j, bufs):
    blobs = []
    for v in j.get("bufferViews", []):
        buf = bufs[v.get("buffer", 0)]
        off = v.get("byteOffset", 0)
        blobs.append(buf[off:off + v["byteLength"]])
    return blobs


def embed_images(j, blobs):
    """Turn image uris into bufferViews (appended blobs)."""
    for img in j.get("images", []):
        uri = img.get("uri")
        if uri is None:
            continue
        p = os.path.join(j["_base"], uri.replace("%20", " "))
        blobs.append(open(p, "rb").read())
        j.setdefault("bufferViews", []).append({"buffer": 0, "byteLength": len(blobs[-1])})
        img["bufferView"] = len(j["bufferViews"]) - 1
        img["mimeType"] = img.get("mimeType") or mimetypes.guess_type(p)[0] or "image/png"
        del img["uri"]


def filter_animations(j, keep):
    """keep: dict source_name -> new_name (order = output order); None drops all."""
    anims = j.get("animations", [])
    if not keep:
        j.pop("animations", None)
        return []
    by_name = {a.get("name"): a for a in anims}
    out, missing = [], []
    for src, new in keep.items():
        a = by_name.get(src)
        if a is None:
            missing.append(src)
            continue
        a = json.loads(json.dumps(a))
        a["name"] = new
        out.append(a)
    j["animations"] = out
    return missing


def drop_meshes(j, keep_names=None):
    keep_names = keep_names or set()
    for n in j.get("nodes", []):
        if "mesh" in n and n.get("name") not in keep_names:
            del n["mesh"]
            n.pop("skin", None)


def hide_nodes_meshes(j, names):
    """Drop the mesh of the named nodes (e.g. a character's built-in gear)."""
    for n in j.get("nodes", []):
        if n.get("name") in names and "mesh" in n:
            del n["mesh"]
            n.pop("skin", None)


def _remap(lst, used):
    order = sorted(used)
    m = {old: new for new, old in enumerate(order)}
    return [lst[i] for i in order], m


def prune(j, blobs):
    nodes = j.get("nodes", [])
    meshes = j.get("meshes", [])
    # meshes
    used_mesh = {n["mesh"] for n in nodes if "mesh" in n}
    new_meshes, mm = _remap(meshes, used_mesh)
    for n in nodes:
        if "mesh" in n:
            n["mesh"] = mm[n["mesh"]]
    j["meshes"] = new_meshes
    # materials
    used_mat = set()
    for m in new_meshes:
        for p in m["primitives"]:
            if "material" in p:
                used_mat.add(p["material"])
    mats = j.get("materials", [])
    new_mats, matm = _remap(mats, used_mat)
    for m in new_meshes:
        for p in m["primitives"]:
            if "material" in p:
                p["material"] = matm[p["material"]]
    j["materials"] = new_mats
    # textures referenced from materials (any dict with "index" under *Texture keys)
    used_tex = set()

    def walk_tex(o, fn):
        if isinstance(o, dict):
            for k, v in o.items():
                if k.endswith("Texture") and isinstance(v, dict) and "index" in v:
                    v["index"] = fn(v["index"])
                walk_tex(v, fn)
        elif isinstance(o, list):
            for v in o:
                walk_tex(v, fn)

    walk_tex(new_mats, lambda i: (used_tex.add(i), i)[1])
    texs = j.get("textures", [])
    new_texs, tm = _remap(texs, used_tex)
    walk_tex(new_mats, lambda i: tm[i])
    j["textures"] = new_texs
    used_img = {t["source"] for t in new_texs if "source" in t}
    used_smp = {t["sampler"] for t in new_texs if "sampler" in t}
    new_imgs, im = _remap(j.get("images", []), used_img)
    new_smps, sm = _remap(j.get("samplers", []), used_smp)
    for t in new_texs:
        if "source" in t:
            t["source"] = im[t["source"]]
        if "sampler" in t:
            t["sampler"] = sm[t["sampler"]]
    j["images"], j["samplers"] = new_imgs, new_smps
    # accessors
    used_acc = set()
    for m in new_meshes:
        for p in m["primitives"]:
            used_acc.update(p["attributes"].values())
            if "indices" in p:
                used_acc.add(p["indices"])
            for t in p.get("targets", []):
                used_acc.update(t.values())
    for s in j.get("skins", []):
        if "inverseBindMatrices" in s:
            used_acc.add(s["inverseBindMatrices"])
    for a in j.get("animations", []):
        for s in a["samplers"]:
            used_acc.add(s["input"])
            used_acc.add(s["output"])
    accs = j.get("accessors", [])
    new_accs, am = _remap(accs, used_acc)
    for m in new_meshes:
        for p in m["primitives"]:
            p["attributes"] = {k: am[v] for k, v in p["attributes"].items()}
            if "indices" in p:
                p["indices"] = am[p["indices"]]
            p["targets"] = [{k: am[v] for k, v in t.items()} for t in p.get("targets", [])]
            if not p["targets"]:
                del p["targets"]
    for s in j.get("skins", []):
        if "inverseBindMatrices" in s:
            s["inverseBindMatrices"] = am[s["inverseBindMatrices"]]
    for a in j.get("animations", []):
        for s in a["samplers"]:
            s["input"] = am[s["input"]]
            s["output"] = am[s["output"]]
    j["accessors"] = new_accs
    # bufferViews
    used_bv = set()
    for a in new_accs:
        if "bufferView" in a:
            used_bv.add(a["bufferView"])
        sp = a.get("sparse")
        if sp:
            used_bv.add(sp["indices"]["bufferView"])
            used_bv.add(sp["values"]["bufferView"])
    for i in new_imgs:
        if "bufferView" in i:
            used_bv.add(i["bufferView"])
    order = sorted(used_bv)
    bvm = {old: new for new, old in enumerate(order)}
    views = j.get("bufferViews", [])
    out = bytearray()
    new_views = []
    for old in order:
        v = dict(views[old])
        while len(out) % 4:
            out.append(0)
        v["buffer"] = 0
        v["byteOffset"] = len(out)
        v["byteLength"] = len(blobs[old])
        out += blobs[old]
        new_views.append(v)
    while len(out) % 4:
        out.append(0)
    for a in new_accs:
        if "bufferView" in a:
            a["bufferView"] = bvm[a["bufferView"]]
        sp = a.get("sparse")
        if sp:
            sp["indices"]["bufferView"] = bvm[sp["indices"]["bufferView"]]
            sp["values"]["bufferView"] = bvm[sp["values"]["bufferView"]]
    for i in new_imgs:
        if "bufferView" in i:
            i["bufferView"] = bvm[i["bufferView"]]
    j["bufferViews"] = new_views
    j["buffers"] = [{"byteLength": len(out)}]
    for k in ("meshes", "materials", "textures", "images", "samplers", "animations", "skins"):
        if k in j and not j[k]:
            del j[k]
    return bytes(out)


def write_glb(path, j, binary):
    j = {k: v for k, v in j.items() if not k.startswith("_")}
    js = json.dumps(j, separators=(",", ":")).encode("utf-8")
    while len(js) % 4:
        js += b" "
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as f:
        f.write(struct.pack("<4sII", b"glTF", 2, total))
        f.write(struct.pack("<II", len(js), JSON_CHUNK))
        f.write(js)
        f.write(struct.pack("<II", len(binary), BIN_CHUNK))
        f.write(binary)


def rename_nodes(j, names):
    """Renames nodes (old name -> new): a rig family's characters and clip
    library must share the node path their clips' tracks name."""
    for n in j.get("nodes", []):
        if n.get("name") in names:
            n["name"] = names[n["name"]]


def convert(src, dst, *, keep_anims="all", drop_all_meshes=False, drop_mesh_nodes=(), rename=None):
    """keep_anims: "all", None (drop all) or dict src->new."""
    j, bufs = load(src)
    rename_nodes(j, rename or {})
    blobs = _views_to_blobs(j, bufs)
    embed_images(j, blobs)
    missing = []
    if keep_anims != "all":
        missing = filter_animations(j, keep_anims)
    if drop_all_meshes:
        drop_meshes(j)
    if drop_mesh_nodes:
        hide_nodes_meshes(j, set(drop_mesh_nodes))
    binary = prune(j, blobs)
    write_glb(dst, j, binary)
    return missing


def extract_node(src, node_name, dst):
    """A .glb holding only one (rigid, mesh) node, keeping its local
    transform, e.g. a sword relative to the hand bone it was modelled on."""
    j, bufs = load(src)
    blobs = _views_to_blobs(j, bufs)
    embed_images(j, blobs)
    node = [n for n in j["nodes"] if n.get("name") == node_name]
    assert len(node) == 1, (src, node_name)
    node = dict(node[0])
    node.pop("children", None)
    node.pop("skin", None)
    j["nodes"] = [node]
    j["scenes"] = [{"name": node_name, "nodes": [0]}]
    j["scene"] = 0
    j.pop("animations", None)
    j.pop("skins", None)
    binary = prune(j, blobs)
    write_glb(dst, j, binary)


def filter_channels(j, keep_nodes):
    """Drops animation channels whose target node isn't named in keep_nodes
    (e.g. the KayKit rig's IK and control bones, which deform nothing)."""
    for a in j.get("animations", []):
        chans = [c for c in a["channels"] if j["nodes"][c["target"]["node"]].get("name") in keep_nodes]
        used = sorted({c["sampler"] for c in chans})
        remap = {old: new for new, old in enumerate(used)}
        a["samplers"] = [a["samplers"][i] for i in used]
        for c in chans:
            c["sampler"] = remap[c["sampler"]]
        a["channels"] = chans


def _copy_clip(j, blobs, ej, eblobs, a, new_name, by_name):
    a = json.loads(json.dumps(a))
    a["name"] = new_name
    for ch in a["channels"]:
        ch["target"]["node"] = by_name[ej["nodes"][ch["target"]["node"]]["name"]]
    for smp in a["samplers"]:
        for k in ("input", "output"):
            acc = dict(ej["accessors"][smp[k]])
            blobs.append(eblobs[acc["bufferView"]])
            view = dict(ej["bufferViews"][acc["bufferView"]])
            view.pop("byteOffset", None)
            j["bufferViews"].append(view)
            acc["bufferView"] = len(j["bufferViews"]) - 1
            j["accessors"].append(acc)
            smp[k] = len(j["accessors"]) - 1
    j["animations"].append(a)


def build_anim_library(src, keep, extras, dst, keep_nodes=None, retargeted=(), rename=None):
    """A mesh-less .glb with the rig of `src` and its `keep` clips (renamed),
    plus, from each (extra_src, extra_keep) in `extras`, those clips moved
    over by joint name (same rig), plus `retargeted` clips
    [(name, times, {node name: {path: values}})] from retarget.py. With
    keep_nodes, only channels on those nodes are kept. Returns the clips
    asked for that weren't found."""
    import retarget  # noqa: E402  (same dir; only the library build needs it)
    j, bufs = load(src)
    blobs = _views_to_blobs(j, bufs)
    embed_images(j, blobs)
    missing = filter_animations(j, keep)
    rename_nodes(j, rename or {})
    by_name = {n.get("name"): i for i, n in enumerate(j["nodes"])}
    for extra_src, extra_keep in extras:
        ej, ebufs = load(extra_src)
        eblobs = _views_to_blobs(ej, ebufs)
        eanims = {a["name"]: a for a in ej.get("animations", [])}
        for s, new in extra_keep.items():
            if s not in eanims:
                missing.append(s)
                continue
            _copy_clip(j, blobs, ej, eblobs, eanims[s], new, by_name)
    for name, times, chans in retargeted:
        retarget.add_animation(j, blobs, name, times, {by_name[n]: v for n, v in chans.items()})
    if keep_nodes is not None:
        filter_channels(j, set(keep_nodes))
    drop_meshes(j)
    binary = prune(j, blobs)
    write_glb(dst, j, binary)
    return missing
