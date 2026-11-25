# Stock Godot probe

This project exports with the unmodified official Godot 4.7.2 Linux ARM64
editor and release template. It uses native Wayland, Compatibility rendering
through GLES3 or Mobile/Forward+ through Vulkan, and PulseAudio. There are no engine patches, native extensions,
or substituted SDL libraries.

From the repository root, with Docker and the Couchmix simulator image built:

```sh
python3 console/carts/godot/build.py
# /tmp/couchmix-godot/4.7.2-stable/compatibility/release/probe.cmx
python3 console/carts/godot/build.py --renderer mobile
# /tmp/couchmix-godot/4.7.2-stable/mobile/release/probe.cmx
python3 console/carts/godot/build.py --renderer forward_plus --scene lit --lighting vertex
# /tmp/couchmix-godot/4.7.2-stable/forward_plus/release/lit/vertex/probe.cmx
```

The builder fetches the pinned ARM64 editor, verifies its digest and runs
Godot headlessly to export a PCK. The cart contains the PCK and its build
metadata under `payload/`. Each console supplies its own export template.

`COUCHMIX_GODOT_CACHE` overrides `/tmp/couchmix-godot`. The `--image` and
`--output` options select the build container and output cart. Renderer,
lighting and thread settings are baked into the project during export.

Run the Wayland, audio, save and Home-menu checks in the Godot simulator:

```sh
console/sim/run-godot-checks.sh /path/to/probe.cmx
```

The probe draws a rotating cube and a moving bar, plays a steady tone,
reports controller input, and requests rumble on A. It logs JSON lines
prefixed with `GODOT_PROBE` and stores launch, frame and close counts in
`user://probe-save.json`. The runtime test suite writes a mode into
`payload/probe-mode.txt` to exercise idle or hung games through the same
fixed launcher command.
