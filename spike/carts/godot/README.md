# Stock Godot probe

This project exports with the unmodified official Godot 4.7.2 Linux ARM64
editor and release template. It uses native Wayland, Compatibility rendering
through GLES3, and PulseAudio. There are no engine patches, native extensions,
or substituted SDL libraries.

From the repository root, with Docker and the Couchmix simulator image built:

```sh
python3 spike/carts/godot/build.py
# /tmp/couchmix-godot/4.7.2-stable/probe.cmx
```

The builder downloads the official editor ZIP (77 MB) and standard export
templates (1.28 GB), verifies the SHA-256 digests in `pin.json`, and extracts
only the ARM64 editor and Linux ARM64 release/debug templates. Subsequent
builds reuse the checked downloads. The exporter runs headless in a unique
container without network access. The runtime executable is the release
template, not the editor. The PCK sits beside it, so the standard template
finds its resources without path overrides.

`COUCHMIX_GODOT_CACHE` overrides `/tmp/couchmix-godot`; `--image` or
`GODOT_BUILD_IMAGE` overrides `couchmix-sim:m021`. `--variant debug` exports
a debug template. `--output /path/probe.cmx` changes the packed output.
All generated content stays in the cache. The final `tree/` there is retained
for ELF dependency inspection and the native runtime harness.

`manifest.json` uses the existing `couchmix-1` contract, four players, and
a 16 MiB save quota. Godot's renderer also caches shaders under `user://`;
these files count against the quota along with the game's save. The initial
probe cache exceeds 1 MiB, so a quota sized only for the save JSON is too small.
The quota applies normally to every file; the probe has no cache exemption.
`gamebox-build.json` records the editor/template archive
hashes and exported engine/PCK hashes. Packaging uses the repository's
`dev/couchmix-pack`, including its normal validation.

## Probe behavior

- A moving yellow bar and frame label make presentation visible. Four pad
  markers show connections and left-stick motion; every button event is logged.
- A requests built-in Godot rumble: weak 0.25, strong 0.75, 0.4 seconds.
  The request log proves the API was called; the harness must verify delivery
  to the virtual pad separately.
- The audio is a deterministic 30-second loop: mono, signed 16-bit PCM,
  48 kHz, 440 Hz sine at 8% amplitude. Repeated one-second sample blocks make
  captures comparable, while the longer playback position supports pause checks.
- `user://probe-save.json` records launches, completed closes and cumulative
  frames. Startup writes the incremented launch count. A window-close
  notification writes the quit count and then exits normally. The fixture
  deliberately adds no SIGTERM handler; it exercises stock window-close
  behavior and the console's graceful-close routing.

Each diagnostic line starts with `GODOT_PROBE ` followed by one JSON object
with `event` and monotonic `time_ms`. Events:

| Event | Fields |
| --- | --- |
| `loaded`, `saved` | `launches`, `quits`, `frames`; saved also has `reason` |
| `ready` | `version`, `display`, `render_driver`, `render_method`, `audio_driver`, `save_path`, `window_size`, `window_mode`, counters, `mode` |
| `frame` | `frames`, `interval_frames`, `interval_ms`, `ticks`, `delta`, `max_delta`, `playback_position`, `audio_playing`, `pads`, `draw_calls`, `primitives` |
| `audio` | `frequency`, `sample_rate`, `samples`, `loop_seconds`, `loop` |
| `pad_connection` | `device`, `connected`, `name`, `guid` |
| `pad_button` | `device`, `button`, `pressed` |
| `pad_axis` | `device`, `axis`, `value`; only changed 0.1 buckets are logged |
| `rumble_requested` | `device`, `weak`, `strong`, `duration` |
| `mode`, `close`, `error` | the mode/frame or error detail |

`frame` reports appear about once a second while the normal scene is active.
The project enables `application/run/flush_stdout_on_print` so release-build
diagnostics reach the supervisor immediately. Desktop file logging is disabled.
Playback position is within the looping stream; it is not a count of samples
actually delivered to the speaker. Frame/primitive counters come from Godot,
not the console's presentation measurements or Defold's counters.

Append `-- --probe-mode=idle --probe-after=3` to the cart's `exec` for an
idle control: after three seconds it logs `mode`, enables low processor usage
and stops animation processing/redraw requests. Input and close events still
work. Audio continues. Append `-- --probe-mode=hang --probe-after=3` for
the negative control: after logging `mode`, the main thread spins forever
without pumping events or drawing. The harness must terminate that process.
Normal mode is the default. These modes are fixture controls, not application
requirements.

## Sources

- [Official 4.7.2 release and artifact hashes](https://github.com/godotengine/godot-builds/releases/tag/4.7.2-stable)
- [Linux export](https://docs.godotengine.org/en/stable/tutorials/export/exporting_for_linux.html)
- [Command-line export and runtime flags](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html)

Run the native acceptance suite in a disposable container:

```sh
docker build --platform linux/arm64 --build-arg BASE=couchmix-sim:m021 \
  -f spike/sim/Godot.Dockerfile -t couchmix-godot-sim:m021 spike
spike/sim/run-godot-checks.sh /tmp/couchmix-godot/4.7.2-stable/probe.cmx
```

It checks rendered output, recorded sound, Home/resume timing, clean saves,
idle mode and a main-thread hang using the real jail and stock export.
The container shares no host devices and does not enforce per-game systemd
scopes. Controller routing, rumble and enforced resource limits have a
separate claimed-Pi check, `spike/tests/godot_pi_check.py`; read its setup
requirements before running it. An export alone does not establish runtime
or hardware compatibility.

The stock 4.7.2 release export passed that hardware check on a Raspberry Pi 5
on 2026-10-17, using Broadcom V3D GLES and the existing PipeWire PulseAudio
server. The run verified graphics, recorded audio silence under Home,
resume timing, controller buttons and hotplug, delivered rumble and its
stop on Home, durable saves, and normal and paused clean quits. Kernel
limits were 64 tasks, 1 GiB memory and no swap; the peak was 14 tasks and
155 MiB, with no limit refusals or OOM events. Controller tests used UHID
DS4/DS5 emulation through the real input daemon and jail; physical Bluetooth
radio behavior and analog axes were not part of this check.
