# Godot probe

The sample game: a stock Godot 4.7 project, packed as a Couchmix cart the
way any Godot game is. It uses the unmodified official Godot 4.7.2 Linux
ARM64 editor and release export template, with no engine patches, native
extensions or substituted libraries. It uses native Wayland, Compatibility
rendering through GLES3 or Mobile/Forward+ through Vulkan, and PulseAudio.

From the repository root, with Docker and the Couchmix simulator image
(arm64) built:

```sh
python3 console/carts/godot/build.py
# /tmp/couchmix-godot/4.7.2-stable/compatibility/release/probe.cmx
python3 console/carts/godot/build.py --renderer mobile
# /tmp/couchmix-godot/4.7.2-stable/mobile/release/probe.cmx
python3 console/carts/godot/build.py --renderer forward_plus --scene lit --lighting vertex
# /tmp/couchmix-godot/4.7.2-stable/forward_plus/release/lit/vertex/probe.cmx
```

The builder fetches the pinned ARM64 editor and export templates, verifies
their digests, and runs Godot headlessly to export a PCK. The cart holds:

```
manifest.json
bin/probe             the official linux_release.arm64 export template
bin/probe.pck         the exported project, which the template loads from beside itself
gamebox-build.json    what it was built from
```

and its manifest runs `bin/probe --display-driver wayland
--rendering-method <method> --rendering-driver <driver> --fullscreen`.
Your own Godot game ships the same way: export for Linux arm64 (or copy
the template and export a pack, as this does), and name the renderer you
want on the command line. The console doesn't pick one for you.

`COUCHMIX_GODOT_CACHE` overrides `/tmp/couchmix-godot`. The `--image` and
`--output` options select the build container and output cart. Renderer,
lighting and thread settings are baked into the project during export.

The probe draws a rotating cube and a moving bar, plays a steady tone,
reports controller input, and requests rumble on A. It logs JSON lines
prefixed with `GODOT_PROBE` and stores launch, frame and close counts in
`user://probe-save.json` (under `/save`, the game's `$HOME`). A
`probe-mode.txt` at the cart's root puts it in an idle or hung mode, for
testing how the console treats such games.
