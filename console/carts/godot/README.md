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
`--renderer compatibility` is the default; `mobile` and `forward_plus`
select Vulkan and disable fallback to OpenGL. `--thread-model 1` (safe
main-thread rendering) is the default; `--thread-model 2` exports separate
render-thread mode (`--render-thread separate`), supported by the shim's
main-thread and presenting-thread checkpoints. Renderer/variant artifacts have separate cache directories, so
building Vulkan preserves an existing GLES cart. `--scene lit` selects the lit
scene; `--lighting pbr` retains the original materials, `vertex` forces vertex
lighting at renderer startup, and `lambert` simplifies the per-pixel materials.
Nondefault profiles use `RENDERER/VARIANT[/SCENE/LIGHTING][/threads-2]/` cache directories.
The exported `tree/` is retained
for ELF dependency inspection and the native runtime harness.

`manifest.json` uses the existing `couchmix-1` contract, four players, and
a 16 MiB save quota. Godot's renderer also caches shaders under `user://`;
these files count against the quota along with the game's save. The initial
probe cache exceeds 1 MiB, so a quota sized only for the save JSON is too small.
The quota applies normally to every file; the probe has no cache exemption.
`gamebox-build.json` records the editor/template archive
hashes, exported engine/PCK hashes, scene, lighting, and vertex-shading override. Packaging uses the repository's
`dev/couchmix-pack`, including its normal validation.

## Probe behavior

- A moving yellow bar, frame label, and rotating 3D cube make presentation visible.
  The cube and floor exercise mesh/material pipelines on all renderers. The
  default scene uses unshaded materials; `--probe-scene=lit` enables the lit
  metallic material as a separate shader-compilation stress case. The vertex
  profile retains those material properties and applies Godot's global vertex-lighting
  setting. Lambert uses per-pixel diffuse lighting with specular, ambient light,
  shadow reception, and fog disabled on both materials. Four pad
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
| `ready` | `version`, `display`, `render_driver`, `render_method`, adapter name/vendor/type/API version, `render_thread_model`, `audio_driver`, `save_path`, `window_size`, `window_mode`, counters, `mode`, `scene`, `lighting`, `force_vertex_shading` |
| `frame` | `frames`, `interval_frames`, `interval_ms`, `ticks`, `delta`, `max_delta`, `playback_position`, `audio_playing`, `pads`, `draw_calls`, `primitives`, `window_size` |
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
without pumping events or drawing. Running games are not auto-killed for
missing frames; the harness verifies it stays running, pauses on Home via
the 0.3 s `SIGSTOP` fallback, and terminates within `--quit-grace` on Quit.
Normal mode is the default. These modes are fixture controls, not application
requirements.

## Sources

- [Official 4.7.2 release and artifact hashes](https://github.com/godotengine/godot-builds/releases/tag/4.7.2-stable)
- [Linux export](https://docs.godotengine.org/en/stable/tutorials/export/exporting_for_linux.html)
- [Command-line export and runtime flags](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html)

Run the native acceptance suite in a disposable container:

```sh
docker build --platform linux/arm64 --build-arg BASE=couchmix-sim:m021 \
  -f console/sim/Godot.Dockerfile -t couchmix-godot-sim:m021 console
console/sim/run-godot-checks.sh /tmp/couchmix-godot/4.7.2-stable/compatibility/release/probe.cmx
console/sim/run-godot-checks.sh /tmp/couchmix-godot/4.7.2-stable/mobile/release/probe.cmx
```

It checks rendered output, recorded sound, Home/resume timing, clean saves,
idle mode, and Home (`SIGSTOP` fallback) + Close game recovery on a
main-thread hang using the real jail and stock export. Once the first frame
arrives, running and paused games have no two-second frame watchdog.
The container shares no host devices and does not enforce per-game systemd
scopes. Vulkan uses Mesa's CPU driver there; the Pi harness requires the
hardware V3D adapter. Controller routing, rumble and enforced resource
limits are not checked here. An export alone does not establish runtime
or hardware compatibility.

The Vulkan hooks cover the system `libvulkan.so.1` loader, including
`dlopen(..., RTLD_LOCAL)` and nested instance/device proc-address lookups.
Presentation forwards through its queue-dispatching trampoline, preserving
layers and device selection. Failed presentation results do not create a
frame heartbeat. Same-name exports from layers and ICDs pass through.
Swapchain extents are reported after successful presentation and take
precedence over cursor buffers. The shim's idle and cooperative-pause
checkpoints accept both the initial main thread and the presenting thread
(covering `thread_model=2`); Pi hardware qualification runs below used
`thread_model=1`, and private Vulkan loaders, actual window
resizing/swapchain recreation, and advanced Forward+ features remain outside
the hardware qualification profile. Stub tests cover swapchain recreation,
handle reuse, and cursor-buffer interference.

On the tested Pi 5, requesting Forward+ produces a texture-per-stage-limit
warning and Godot selects its internal Mobile renderer. Godot still reports
`render_method=forward_plus` through its public telemetry. The Forward+
results below therefore identify the requested profile and do not establish
that the clustered Forward+ backend ran. The 1920x1080 drawn size describes
the output window; the rotating 3D probe occupies a 660x300 SubViewport.
These checks establish platform and lifecycle behavior, not full-screen 3D
performance.

The optional lit scene is a separate stress case. On the Pi's Mesa
26.2.2 V3DV driver, its Mobile material pipeline did not finish compiling
within a bounded 180-second diagnostic run. A sampled worker was inside
`libvulkan_broadcom.so`; recorded peaks were 18 tasks and 457.6 MiB. Under
the earlier runtime watchdog that run was terminated earlier; under the
current policy post-first-frame shader compilation is not auto-killed, and
Home (`SIGSTOP` fallback) + Close game recovers control if a scene stalls.
The same lit scene in Forward+ also exceeded a ten-second post-splash budget
in those diagnostics (even with `V3D_DEBUG=noloopunroll`), while passing the
full Mobile and Forward+ suites on Lavapipe.

Stock Godot also offers simpler lit Forward+ profiles. Set
`rendering/shading/overrides/force_vertex_shading=true` in the project before
export, or put this in `override.cfg` beside the exported executable:

```ini
[rendering]
shading/overrides/force_vertex_shading=true
```

Vertex lighting moves light calculations to vertices, reducing quality on
coarse geometry and changing supported material effects. It does not require
a custom engine, SDL, or driver. For per-pixel lighting, the probe's Lambert
profile sets `diffuse_mode=DIFFUSE_LAMBERT`, `specular_mode=SPECULAR_DISABLED`,
`disable_ambient_light=true`, `disable_receive_shadows=true`, and
`disable_fog=true` on each StandardMaterial3D. These are content tradeoffs,
not a transparent substitute for the original PBR materials.

Cold-start diagnostics on the stock Pi driver passed with global vertex
lighting (6.821 s to the first scene report), material-level vertex lighting
(7.027 s), simplified Lambert materials (11.143 s), and a minimal lit
ShaderMaterial (11.003 s). Reports arrive about once per second; these times
start at the launch request. Under the earlier runtime watchdog, its
ten-second warmup started at the first presentation, which can be the
splash, so it was not a ten-second total-launch limit. Each diagnostic used
a fresh game/save/Mesa-cache directory, that earlier watchdog, 64 tasks, 1 GiB memory, and no swap. All stayed at 18 tasks
and below 280 MiB with no resource-limit refusals. Vertex lighting had more
startup margin than the per-pixel alternatives.

The final vertex and Lambert exports both passed the complete Pi acceptance
check on the stock driver:

| Requested lit Vulkan profile | Cold ready | First scene report | Peak tasks | Peak memory |
| --- | --- | --- | --- | --- |
| Forward+ / `--scene lit --lighting vertex` | 2.014 s | 6.642 s | 18 | 268.0 MiB |
| Forward+ / `--scene lit --lighting lambert` | 2.386 s | 11.136 s | 18 | 280.0 MiB |

Saved-game relaunches reported the scene in 1.890 s (vertex) and 1.931 s (Lambert).
The harness verified the effective vertex-shading setting, V3D hardware,
1920×1080 presentation, audio silence under Home, resume timing, controller
buttons/hotplug, rumble and its stop on Home, durable saves, normal/paused
clean quits, idle survival, and termination of a busy main-thread hang.
No resource limit was hit; startup and the (then) runtime watchdog policy
were unchanged.

The driver symbols identify repeated liveness calculation during register
spilling as the earlier Mobile stall. A fresh Forward+ capture confirms the
same path: at 15 seconds the fragment compiler had 717 blocks, 12,553
temporaries and 40 spills; at 35 seconds it had 13,869 temporaries and 224
spills. These samples show spill processing continuing.
That bounded 60-second diagnostic still did not reach the first scene report.
Mesa's upstream
[incremental-liveness change](https://gitlab.freedesktop.org/mesa/mesa/-/commit/af333031d549fdfd0b59f611a7fc9165cdac8080)
addresses this compiler path. An isolated ARM64 Mesa 26.2.2 build with that
change and its five prerequisite/compiler optimizations still missed the
normal Forward+ PBR startup allowance. Its Godot engine and PCK matched the
stock-driver control byte for byte; no installed driver was changed.
The captured graphics pipeline `2d9ddc4c74c76066` independently reproduces
the compiler cost: cold `vkCreateGraphicsPipelines` took 72.641 s with the
stock driver and 5.547 s with the patched driver (13.1× faster). Fragment
compilation accounted for 72.592 s and 5.512 s respectively. Spill counts
were similar (676 and 677). These are single-pipeline ARM64 Docker/Fossilize
replays using V3D 7.1 DRM-shim compilation, with Mesa and application caches
disabled; they do not measure Pi rendering or whole-scene startup. Combining
the patched driver with `V3D_DEBUG=noloopunroll` also missed the normal Pi
startup allowance.

With an isolated 60-second diagnostic warmup, the patched driver did render
the original PBR scene on the Pi: ready at 2.176 s, first scene report at
19.822 s, 18 tasks, and 439.8 MiB peak memory. It presented at 1920×1080
and quit cleanly. This is a rendering/startup diagnostic, not the full PBR
acceptance suite or a production-policy qualification. The driver was
selected only inside the test cart; the installed Mesa driver and console
warmup were unchanged. Full PBR still needs a compiler/scene-loading solution
that fits the normal startup policy, or a separately designed startup budget.

A simple probe does not qualify arbitrary lit materials or advanced Forward+
features on V3D; test each game's content. Post-first-frame shader compilation
and level loads are no longer auto-killed after 2 s; Home (`SIGSTOP` fallback)
and Close game recover control when a game stops responding.

On 2026-10-19, both requested stock Vulkan profiles passed the complete Pi 5 check
with the default unshaded 3D scene, native Wayland, safe main-thread
rendering, and V3D 7.1.10.2 (Vulkan 1.3.354):

| Requested renderer | Drawn size | Peak tasks | Peak memory |
| --- | --- | --- | --- |
| Mobile | 1920×1080 | 18 | 253.5 MiB |
| Forward+ (internal Mobile fallback on this Pi) | 1920×1080 | 18 | 254.9 MiB |

Each run enforced 64 tasks, 1 GiB memory and no swap, a stricter memory
limit than the console's current default. Neither hit a resource limit.
Both verified recorded audio silence under Home, resume timing, controller
buttons and hotplug, delivered rumble and its stop on Home, durable saves,
normal and paused clean quits, a still scene that remains alive, and a
busy main thread that the earlier runtime watchdog killed. Controller checks use UHID
DS4/DS5 emulation through the actual input daemon and jail; physical
Bluetooth radio behavior and analog axes were not tested. The full shim
regressions and all three renderer suites also passed in the simulator.

The stock 4.7.2 Compatibility/GLES release export passed the hardware check on a Raspberry Pi 5
on 2026-10-17, using Broadcom V3D GLES and the existing PipeWire PulseAudio
server. The run verified graphics, recorded audio silence under Home,
resume timing, controller buttons and hotplug, delivered rumble and its
stop on Home, durable saves, and normal and paused clean quits. Kernel
limits were 64 tasks, 1 GiB memory and no swap; the peak was 14 tasks and
155 MiB, with no limit refusals or OOM events. Controller tests used UHID
DS4/DS5 emulation through the real input daemon and jail; physical Bluetooth
radio behavior and analog axes were not part of this check.
