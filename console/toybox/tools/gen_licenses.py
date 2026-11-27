"""Writes assets/LICENSES.md from assets/sources.json."""
import collections
import json
import os
import sys

A = sys.argv[1]
src = json.load(open(os.path.join(A, "sources.json")))
use = collections.defaultdict(collections.Counter)
only = {}
for rel, f in src["files"].items():
    use[f["pack"]][os.path.dirname(rel)] += 1
    only.setdefault(f["pack"], []).append(rel)
    if "also" in f:
        use[f["also"]["pack"]][os.path.dirname(rel)] += 0
        only.setdefault(f["also"]["pack"], []).append(rel)
out = ["""# Console Toybox asset licenses

Every file under `console/toybox/assets/` comes from a pack released under
**CC0 1.0 Universal** (public domain dedication,
<https://creativecommons.org/publicdomain/zero/1.0/>). No attribution is
required; the credits below are a courtesy to the authors. Each pack's license
was checked on its official page and in the license file inside the download.
[`sources.json`](sources.json) is the machine-readable record: every pack's
URL, version, license evidence and archive SHA-256, and for every shipped file
the pack it came from, its path inside the pack and its SHA-256.

## Packs

| Pack | Author | Version | Source | Used for |
|---|---|---|---|---|"""]
for pid, p in sorted(src["packs"].items(), key=lambda kv: kv[1]["title"].lower()):
    if len(only[pid]) == 1:
        used = f"`{only[pid][0]}`"
    else:
        used = ", ".join(f"`{d}/` ({n})" if n else f"`{d}/` (clips)" for d, n in sorted(use[pid].items()))
    out.append(f"| {p['title']} | {p['author']} | {p['version']} | <{p['page']}> | {used} |")
out.append("""
## Changes made to the original files

CC0 allows any modification. So the files load at runtime on the console
(there's no Godot editor import step) and fit the boards' memory, the build:

- packed `.gltf` + `.bin` + `.png` files into self-contained `.glb` files with
  every texture embedded (no external texture paths);
- downsized embedded textures to at most 256 px (512 px for the prototype
  grid texture), and the particle PNGs from 512 px to 128 px;
- stripped the 76-95 animations embedded in every KayKit character, leaving
  mesh, skin and rig (`characters/*.glb`), and collected one set of clips,
  renamed to the Couchmix names, into `animations/humanoid.glb`: the
  Adventurers clips plus `idle_combat`, `taunt` and `spawn` from the Skeletons
  pack, retargeted by bone name onto the same 41-bone rig;
- removed the hand-held gear from the KayKit Adventurers characters and cut
  the gear (weapons, shields, hats, capes) out into `props/` files, each
  keeping its transform relative to the bone it was modelled on;
- renamed files to lowercase snake_case and kept a subset of each pack.

Geometry, UVs, colors, audio and fonts are otherwise unchanged. The scripts
that do this are in [`../tools/`](../tools/README.md).
""")
with open(os.path.join(A, "LICENSES.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(out))
