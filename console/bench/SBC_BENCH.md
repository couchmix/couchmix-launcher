# SBC Engine Benchmark Harness (`sbc_bench.py`)

`console/bench/sbc_bench.py` is a standard-library-only benchmark and side-by-side comparison harness for evaluating **Godot** and **Defold** `.cmx` cartridges on **Radxa ROCK 5C** (`rock5c`) and **Raspberry Pi 5** (`pi5`) under the live `couchmix-supervisor`. See [`ROCK5C_BENCHMARK.md`](ROCK5C_BENCHMARK.md) for the full Defold `1.14.1` and Godot `4.7.2` ROCK 5C vs. Pi 5 benchmark results and analysis.

It honors `console/pi/claim.py` / `console/pi/claim.sh` (`--who`, `--no-wait`) whenever driving a live console so parallel sessions never step on each other.

---

## Subcommands & Quick Start

### 1. Run Locally on a Console (`run`)

Claim the console first with `claim.sh`, then run the benchmark matrix directly against `couchmix-supervisor` (note: if `wlr-randr` is installed and reports zero active Wayland display outputs—e.g. HDMI TV asleep—`sbc_bench.py` aborts immediately unless `--allow-headless` is passed, preventing false `wl_surface.frame` VSync hangs):

```bash
python3 console/bench/sbc_bench.py run \
  --cart godot-compat=/tmp/couchmix-godot-bench/compatibility/godot-bench.cmx \
  --cart godot-mobile=/tmp/couchmix-godot-bench/mobile/godot-bench.cmx \
  --cart defold-gles=/tmp/couchmix-defold-bench/opengles/defold-bench.cmx \
  --cart defold-vk=/tmp/couchmix-defold-bench/vulkan/defold-bench.cmx \
  --workloads sprite2d,overdraw,lit3d \
  --modes cold_fixed,warm_fixed,warm_uncapped,warm_ramp,soak \
  --soak-seconds 180 \
  --out-dir ~/couchmix/results/sbc-rock5c \
  --who "$USER/rock5c-bench" \
  --no-wait
```

### 2. Run Remotely from macOS (`remote`)

`remote` claims the target console via `console/pi/claim.sh`, stages `sbc_bench.py`, `claim.py`, and your `.cmx` carts into `~/couchmix-bench-staging/` on the device (on the root filesystem rather than `tmpfs` `/tmp`), runs `sbc_bench.py run` on the device, pulls back the complete output directory (`summary.json`, `summary.md`, and `raw/*.frames` / `raw/*.log` / `raw/*.hw.jsonl`), and releases the claim in `finally`. Pass `--transport ssh` when only `ssh` and `claim.sh` are pre-approved (streams `tar.gz` directly over `ssh` without invoking `rsync`/`scp`):

```bash
python3 console/bench/sbc_bench.py remote \
  --host couchmix@couchmix.local \
  --transport ssh \
  --cart godot-compat=/tmp/couchmix-godot-bench/compatibility/godot-bench.cmx \
  --cart godot-compat-gl=/tmp/couchmix-godot-bench/compatibility_gl/godot-bench.cmx \
  --cart defold-gles=/tmp/couchmix-defold-bench/opengles/defold-bench.cmx \
  --cart defold-vk=/tmp/couchmix-defold-bench/vulkan/defold-bench.cmx \
  --workloads sprite2d,overdraw,lit3d \
  --modes cold_fixed,warm_fixed,warm_uncapped,warm_ramp,soak \
  --soak-seconds 180 \
  --out-dir /tmp/results-rock5c \
  --who "$USER/mac-bench"
```

### 3. Generate a Side-by-Side Comparison (`compare`)

Compare two `summary.json` files (e.g. Raspberry Pi 5 vs Radxa ROCK 5C, or two runs across renderers/configs) into a single Markdown report:

```bash
python3 console/bench/sbc_bench.py compare \
  /tmp/results-pi5/summary.json \
  /tmp/results-rock5c/summary.json \
  -o /tmp/pi5-vs-rock5c.md
```

The comparison report includes:
1. **System & Hardware Comparison**: Board model, kernel, Mesa version, RAM, and active Wayland display mode/scale (`wlr-randr`).
2. **Frame Rate & Pacing Speedups**: Presentation FPS, p95 frame time, and speedup multipliers (`B / A`).
3. **60 FPS Entity Knee Ratios**: Highest entity step sustaining 60 FPS on each target and knee ratio (`B / A`).
4. **Cold-Start & Shader Compilation Deltas**: Cold vs warm first-frame times, shader compile penalty (`cold - warm`), and cold-start speedup.
5. **Memory Footprint & Thermal / Clock Comparison**: cgroup `memory.peak` deltas, peak SoC temperatures, and GPU clock/load summaries, followed by a unified **Cross-Engine & Cross-Renderer Matrix**.

---

## Architecture & Measurement Methodology

### Shared Cart Telemetry Contract (`ENGINE_BENCH <json>`)

Both `godot-bench` and `defold-bench` emit line-buffered JSON records prefixed with `ENGINE_BENCH `:
- `ready`: Engine/version, active renderer (`compatibility`, `mobile`, `forward_plus`, `opengl`, `vulkan`), GPU `adapter_name`, `window_size`, `vsync`, and startup `time_ms`.
- `step`: Emitted at the start of each ramp entity step (`step`, `entities`, `time_ms`).
- `step_summary`: Emitted at the end of each step after skipping the `0.25s` settle window (`duration_s`, `frames`, `fps`, `frame_ms_p50`, `frame_ms_p95`, `frame_ms_p99`, `frame_ms_max`, `over_16_8ms`, `over_20ms`, `time_ms`).
- `done`: Emitted right before cart exit (`total_frames`, `time_ms`). Once `done` is observed, `sbc_bench.py` grants a `0.35s` self-exit grace (`POST_DONE_QUIT_GRACE_S`) before issuing supervisor `quit`—preserving `exited` status on fast teardowns while disarming `couchmix-supervisor`'s `2.0s` `no frame` heartbeat watchdog on slower Vulkan/Wayland pipeline-cache teardowns.

When launching carts through `couchmix-supervisor`, `inspect_cart()` inspects `manifest.json` (and optional `gamebox-build.json`):
- If a Godot cart's `manifest.json` `exec` already ends with `"--"`, user flags are appended directly (`arg_prefix = []`); if `"--"` is absent on a Godot cart, `["--"]` is prepended automatically.
- Defold carts use `arg_prefix = []` (reading `--workload=...`, `--mode=...`, `--vsync=...`, `--entities=...`, `--step-seconds=...`, `--duration=...` from `/proc/self/cmdline`).
- Explicit overrides are supported via `--cart-arg-prefix <label>=<prefix>`.

### Cold vs Warm Shader Cache Isolation

`sbc_bench.py` unpacks each staged `.cmx` archive into `<carts-dir>/sbc-<slug>/` up front so zip extraction never pollutes first-frame launch latency. Under `couchmix-supervisor`, dev cart `sbc-<slug>` maps its persistent state to:
- **Save / `HOME` directory**: `~/couchmix/saves/<profile>/dev-sbc-<slug>` (bound to `/save` inside `bwrap`, holding Godot's `user://` Vulkan pipeline/shader caches).
- **Mesa shader cache**: `~/couchmix/caches/dev-sbc-<slug>` (bound to `/var/cache/mesa` via `MESA_SHADER_CACHE_DIR`).

`cmd_run` automatically orders `cold_*` modes ahead of `warm_*` modes per cart:
- **`cold_*` modes** delete **both** `saves/<profile>/dev-sbc-<slug>` and `caches/dev-sbc-<slug>` immediately before `launch`, measuring true cold shader compilation and recording exact cache bytes written.
- **`warm_*` modes** reuse the populated directories from the preceding launch (or run a 2-second prewarm pass if no cold run preceded them).

### Dual Telemetry & 60 FPS Knee Detection

Every benchmark cell records **two independent telemetry streams**:
1. **Supervisor Ground Truth**:
   - `launch_call_to_first_frame_s` and `bwrap_to_first_frame_s` from supervisor `CLOCK_MONOTONIC` `.frames` and `events.jsonl`.
   - Presentation-level `fps`, `frame_ms_p50/p95/p99/max`, `over_16_8ms`, and `over_20ms` computed directly from Wayland/EGL/Vulkan SwapBuffers timestamps in `.frames`.
   - Per-step `.frames` slicing (`slice_frames_by_steps`) aligned to `ENGINE_BENCH` step windows (excluding the `0.25s` settle period), so compositor presentation pacing per entity count is measured independently of engine `_process` / `update` deltas.
   - `cgroup` `memory.peak` (`memory_peak_bytes`, falling back to `/proc/<pid>/status` `VmHWM`), `tasks_peak`, and per-cart **Home / Resume / Clean Quit** lifecycle checks (`--home-cycles`, verifying `0` frames rendered while paused).
2. **Engine Internal Telemetry (`ENGINE_BENCH`)**:
   - Adapter string, window resolution, and engine-measured per-step frame times.

For `warm_ramp` runs, `compute_knee_60fps()` reports `knee_60fps_entities`: the highest `entities` step where **`fps >= 58.0` AND `frame_ms_p95 <= 17.5 ms`**, explicitly flagging `below_min_step` (`step0_missed_60fps`) if step 0 already drops below 60 FPS and `above_max_step` (`highest_step_holds_60fps`) if the maximum tested entity count still holds 60 FPS.

### 1 Hz Hardware & Display Telemetry

During every run, `HardwareSampler` records 1 Hz snapshots written to `raw/<run>.hw.jsonl` and summarized in `summary.json` / `summary.md`:
- **Board & OS**: Auto-detects `rock5c` vs `pi5` via `/etc/couchmix-release` and `/proc/device-tree/compatible`, plus board model, `uname -r`, Mesa package version, RAM total, and `wlr-randr` active mode, scale, and logical resolution.
- **CPU Policies**: Governors and min/avg/max MHz across `policy0` (Cortex-A55) + `policy4`/`policy6` (Cortex-A76) on ROCK 5C, and `policy0` (Cortex-A76) on Pi 5.
- **GPU & Memory Controller Devfreq**: Clock min/avg/max MHz and utilization `%` from `/sys/class/devfreq/*gpu*` / `*panthor*` (ROCK 5C Mali-G610 `fb000000.gpu-panthor`), `/sys/class/devfreq/*dmc*` (ROCK 5C LPDDR4x `dmc`), and `/sys/devices/platform/axi/*.gpu/devfreq/*` (Pi 5 VideoCore VII `v3d`).
- **Thermals & Throttling**: Start/avg/max/end/delta temperatures across `/sys/class/thermal/thermal_zone*/temp` plus passive cooling-device / frequency-cap / `vcgencmd` throttling detection.

---

## Running Unit Tests

```bash
python3 -m unittest console/tests/test_sbc_bench.py
```
