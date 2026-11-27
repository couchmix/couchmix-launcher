# Toybox asset tools

How `console/toybox/assets/` is made from the packs listed in
`assets/sources.json`. Nothing here runs on the console. The scripts only
read the downloads as data: run them with `python3 -I`, from a directory
outside the downloads. They need the Godot 4.7.2 editor (headless: FBX
conversion, sky tonemapping, map and texture resizing, measuring) and
ffmpeg (music and sounds).

```sh
DL=/some/empty/dir            # downloads (untrusted data)
OUT=/some/other/dir/assets    # the new library
WORK=/some/other/dir/work     # scratch
G=~/.local/bin/godot-4.7.2
python3 -I fetch.py "$DL"                     # every pack, checked against its sha256 and license
python3 -I build.py "$DL" "$OUT" "$G" "$WORK" # pick, convert, retarget, rename (writes $OUT/_files.json)
python3 -I textures.py "$OUT" "$WORK/tex" "$G"   # downsize the models' textures with Godot
cp ../assets/sources.json "$OUT"/ && python3 -I update_sources.py "$OUT"
python3 -I gen_licenses.py "$OUT"             # LICENSES.md + credits.json
rsync -a --delete "$OUT"/ ../assets/ && python3 -I gen_manifest.py .. "$G"
```

With the same downloads (and the same Godot and ffmpeg) this reproduces the
committed files byte for byte.

- `fetch.py`: downloads from kenney.nl (signed links), itch.io (free
  name-your-price uploads) and plain URLs; re-checks each pack's license on
  its page (`license_check`) and in the archive's license file. `--record`
  writes the checksums of newly added packs into `sources.json`.
- `glbtool.py`: a small, pure-stdlib glTF/GLB rewriter: packs `.gltf` +
  `.bin` + images into one `.glb`, keeps/renames/drops animations and
  animation channels, renames nodes, cuts one node out into its own file,
  prunes everything left unreferenced.
- `retarget.py`: offline retargeting of Quaternius's Universal Animation
  Library clips onto the KayKit humanoid rig (world-space rotation transfer
  between the two T-poses), with a per-clip check that every limb points
  where the source's does; `build.py` refuses clips over the limits, and
  `console/tests/test_toybox_godot.py` plays every clip on both rig variants
  in Godot (limb lengths, head above hips, feet on the ground).
- `fbx2glb.py`: Godot's FBX importer + glTF exporter for Quaternius's
  FBX-only creature packs, scaled to a height measured on the posed mesh.
- `images.py`: Poly Haven HDRIs tonemapped to 2048x1024 JPEG skies,
  ambientCG maps resized to 512 px JPEGs (both load with `Image.load_from_file`).
- `audio.py`: ffmpeg re-encoding to Ogg Vorbis (optionally cut, with a fade).
- `shaders/`: the `.gdshader` files, written for the Toybox (CC0).
- `licenses/`: full license texts `credits.json` must carry (OFL, ...).
- `build.py`: the curated list (which files, their new names), the
  character/animation split, the socket props, the creatures and clip names.
- `gen_licenses.py`: `LICENSES.md` and `credits.json` (the console's Game
  asset credits screen) from `sources.json`; refuses any license outside the
  allowed set (CC0, Unlicense, CC-BY 3.0/4.0, MIT, Apache-2.0, BSD, zlib,
  ISC, OFL-1.1).
- `gen_manifest.py`: rewrites the asset catalog in `../manifest.json` and its
  compact `summary` (what the studio puts in the agent's prompt) from the
  files that are there; other keys are kept.

To add a pack: check its license on its official page and in the download
(only the licenses above; no ShareAlike, NonCommercial, NoDerivatives or
custom terms), record it in `sources.json` `packs` (page, author, version,
SPDX `license`, `license_url`, `license_evidence`, `license_check`, an
`attribution` line for CC-BY, the `copyright` line for the OFL), run
`fetch.py --record` for it, add its files to `build.py`, and rerun the steps
above. The tests (`console/tests/test_toybox_assets.py`,
`test_toybox_godot.py`) check that every file is sourced and credited, listed
in the manifest and loads in Godot.
