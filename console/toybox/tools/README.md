# Toybox asset tools

How `console/toybox/assets/` is made from the CC0 packs listed in
`assets/sources.json`. Nothing here runs on the console. The scripts only
read the downloads as data: run them with `python3 -I`, from a directory
outside the downloads.

```sh
DL=/some/empty/dir            # downloads (untrusted data)
OUT=/some/other/dir/assets    # the new library
python3 -I fetch.py "$DL"                     # every pack, checked against its sha256 and CC0 license
python3 -I build.py "$DL" "$OUT"              # pick, convert to .glb, rename (writes $OUT/_files.json)
python3 -I textures.py "$OUT" /tmp/work ~/.local/bin/godot-4.7.2   # downsize textures with Godot
cp ../assets/sources.json "$OUT"/ && python3 -I update_sources.py "$OUT"
python3 -I gen_licenses.py "$OUT"
rsync -a --delete "$OUT"/ ../assets/ && python3 -I gen_manifest.py ..
```

With the same downloads this reproduces the committed files byte for byte.

- `glbtool.py`: a small, pure-stdlib glTF/GLB rewriter: packs `.gltf` +
  `.bin` + images into one `.glb`, keeps/renames/drops animations, cuts one
  node out into its own file, prunes everything left unreferenced.
- `build.py`: the curated list (which files, their new names), the
  character/animation split and the socket props.
- `gen_manifest.py`: rewrites the asset catalog in `../manifest.json`
  (what the agent reads) from the files that are there; other keys are kept.

To add a pack: record it in `sources.json` `packs` (page, author, version,
license evidence, archive sha256) after checking its license on its page and
in the archive, add its files to `build.py`, and rerun the steps above. The
tests (`console/tests/test_toybox_assets.py`, `test_toybox_godot.py`) check
that every file is sourced, listed in the manifest and loads in Godot.
