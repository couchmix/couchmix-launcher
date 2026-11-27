"""Writes assets/LICENSES.md and assets/credits.json from assets/sources.json.

Usage: python3 -I gen_licenses.py <assets_dir>

credits.json is what the console's Game asset credits screen shows (see
launcher/couchmix_launcher/credits.py):
  {"version": 1,
   "packs": [{"name", "author", "license" (SPDX), "license_url", "source_url",
              "attribution" (the credit line, shown whole), "categories", "files"}],  sorted by name,
             case-insensitively (str.casefold, as the launcher shows them)
   "license_texts": {"<SPDX>": full text}}  for the licenses that require it (OFL, MIT, ...),
whose texts live in tools/licenses/<SPDX>.txt.
"""
import collections
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
A = sys.argv[1]
# Licenses the Toybox may ship (the user's rule: free/open licenses, no
# ShareAlike, no NonCommercial/NoDerivatives, no custom EULAs).
ALLOWED = {"CC0-1.0", "Unlicense", "CC-BY-3.0", "CC-BY-4.0", "MIT", "Apache-2.0", "BSD-2-Clause",
           "BSD-3-Clause", "Zlib", "ISC", "OFL-1.1"}
# Licenses whose full text must travel with the work.
NEEDS_TEXT = {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "Zlib", "ISC", "OFL-1.1"}
NAMES = {"CC0-1.0": "CC0 1.0 Universal (public domain dedication)", "CC-BY-3.0": "Creative Commons Attribution 3.0",
         "CC-BY-4.0": "Creative Commons Attribution 4.0", "OFL-1.1": "SIL Open Font License 1.1",
         "MIT": "MIT License", "Apache-2.0": "Apache License 2.0", "Unlicense": "The Unlicense",
         "BSD-2-Clause": "BSD 2-Clause License", "BSD-3-Clause": "BSD 3-Clause License", "Zlib": "zlib License",
         "ISC": "ISC License"}

src = json.load(open(os.path.join(A, "sources.json"), encoding="utf-8"))
use = collections.defaultdict(collections.Counter)
only = collections.defaultdict(list)
for rel, f in src["files"].items():
    refs = [f["pack"]] + [x["pack"] for x in ([f["also"]] if "also" in f else []) + f.get("more", [])]
    for i, pid in enumerate(dict.fromkeys(refs)):
        use[pid][os.path.dirname(rel)] += 1 if i == 0 else 0
        only[pid].append(rel)


def attribution(p):
    if p.get("attribution"):
        return p["attribution"]
    lic = NAMES[p["license"]]
    if p["license"] == "OFL-1.1":
        return f"{p['title']}: {p['copyright'].rstrip(".")}. Licensed under the {lic} ({p['license_url']})."
    where = p["page"] if p["page"].startswith("https://") else f"Couchmix repository, {p['page']}"
    return f"{p['title']} by {p['author']}. {lic} ({p['license_url']}). Source: {where}."


packs = []
texts = {}
for pid, p in sorted(src["packs"].items(), key=lambda kv: (kv[1]["title"].casefold(), kv[0])):
    if p["license"] not in ALLOWED:
        raise SystemExit(f"{pid}: license {p['license']} isn't allowed in the Toybox")
    if p["license"] in NEEDS_TEXT and p["license"] not in texts:
        with open(os.path.join(HERE, "licenses", p["license"] + ".txt"), encoding="utf-8") as f:
            texts[p["license"]] = f.read()
    packs.append({"name": p["title"], "author": p["author"], "license": p["license"],
                  "license_url": p["license_url"], "source_url": p["page"], "attribution": attribution(p),
                  "categories": sorted({rel.split("/", 1)[0] for rel in only[pid]}), "files": len(only[pid])})
with open(os.path.join(A, "credits.json"), "w", encoding="utf-8") as f:
    json.dump({"version": 1, "packs": packs, "license_texts": texts}, f, indent=1, ensure_ascii=False)
    f.write("\n")

by_lic = collections.Counter(p["license"] for p in src["packs"].values())
out = [f"""# Console Toybox asset licenses

Every file under `console/toybox/assets/` comes from a pack under a free,
open license that allows commercial use and changes, with no ShareAlike
terms: {", ".join(f"**{NAMES[k]}** ({n} packs)" for k, n in sorted(by_lic.items()))}.
CC0 needs no credit (the credits below are a courtesy to the authors); CC-BY
and the OFL do, and the console shows every pack's credit line under
Settings > About > Game asset credits, from [`credits.json`](credits.json)
(which also carries the full text of the licenses that require it). Each
pack's license was checked on its official page and, where there is one, in
the license file inside the download. [`sources.json`](sources.json) is the
machine-readable record: every pack's URL, version, license (SPDX id),
license evidence and download SHA-256, and for every shipped file the pack
it came from, its path inside the pack and its SHA-256.

## Packs

| Pack | Author | License | Version | Source | Used for |
|---|---|---|---|---|---|"""]
for pid, p in sorted(src["packs"].items(), key=lambda kv: kv[1]["title"].lower()):
    if len(only[pid]) == 1:
        used = f"`{only[pid][0]}`"
    else:
        used = ", ".join(f"`{d}/` ({n})" if n else f"`{d}/` (clips)" for d, n in sorted(use[pid].items()))
    page = f"<{p['page']}>" if p["page"].startswith("https://") else f"`{p['page']}`"
    out.append(f"| {p['title']} | {p['author']} | {p['license']} | {p['version']} | {page} | {used} |")
out.append("""
## Credits required by the license

""" + "\n".join(f"- {attribution(p)}" for p in sorted(src["packs"].values(), key=lambda p: p["title"].lower())
                if p["license"] != "CC0-1.0") + """

## Changes made to the original files

So the files load at runtime on the console (there's no Godot editor import
step) and fit the boards' memory, the build (every license above allows
changes; the CC-BY credits say what changed):

- packed `.gltf` + `.bin` + `.png` files into self-contained `.glb` files with
  every texture embedded (no external texture paths);
- converted Quaternius's FBX creatures to `.glb` with Godot's own FBX
  importer, scaled to a set height, and renamed their clips (`idle`, `walk`,
  `attack`, `die`, ...);
- downsized embedded textures to at most 256 px (512 px for the prototype
  grid texture), and the particle PNGs from 512 px to 128 px;
- stripped the animations embedded in every KayKit character, leaving mesh,
  skin and rig (`characters/*.glb`), and collected one set of clips, renamed
  to the Couchmix names, into `animations/humanoid.glb`: the Adventurers
  clips, `idle_combat`, `taunt` and `spawn` from the Skeletons pack and more
  from KayKit Character Animations 1.1, all on the same rig, plus `dance`,
  `swim`, `drive`, `climb` and others retargeted from Quaternius's Universal
  Animation Library onto that rig (`tools/retarget.py`); only the 23 bones
  the skins use are keyed. The Kenney Mini Characters' clips are likewise in
  `animations/mini.glb`;
- removed the hand-held gear from the KayKit Adventurers characters and cut
  the gear (weapons, shields, hats, capes) out into `props/` files, each
  keeping its transform relative to the bone it was modelled on;
- tonemapped the Poly Haven HDRIs to 2048x1024 sRGB JPEGs (`skies/`) and
  resized the ambientCG maps to 512 px JPEGs (`materials/`);
- re-encoded music and sounds to Ogg Vorbis, cutting a few long tracks and
  sounds short (with a fade);
- renamed files to lowercase snake_case and kept a subset of each pack.

Geometry, UVs, colors, audio and fonts are otherwise unchanged. The scripts
that do this are in [`../tools/`](../tools/README.md); the shaders in
`shaders/` were written for the Toybox (CC0).
""")
with open(os.path.join(A, "LICENSES.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(out))
