# Stock Godot 4.7.2 SBC Benchmark Carts

Reproducible benchmark suite for unmodified official **Godot 4.7.2** (`linux.arm64`) matching the shared Couchmix SBC benchmark workload and telemetry contract (`console/bench/sbc_bench.py` and `console/carts/defold_bench/`).

## Build

From the repository root, with Docker and `couchmix-sim:m021` available:

```sh
# Build all four renderer/API profiles:
python3 console/carts/godot_bench/build.py --all
# -> /tmp/couchmix-godot-bench/compatibility/godot-bench.cmx      (GLES 3.0: gl_compatibility / opengl3_es)
# -> /tmp/couchmix-godot-bench/compatibility_gl/godot-bench.cmx   (Desktop OpenGL 3.3 Core: gl_compatibility / opengl3)
# -> /tmp/couchmix-godot-bench/mobile/godot-bench.cmx             (Vulkan Mobile: mobile / vulkan)
# -> /tmp/couchmix-godot-bench/forward_plus/godot-bench.cmx       (Vulkan Forward+: forward_plus / vulkan)

# Or build a single profile:
python3 console/carts/godot_bench/build.py --renderer compatibility
python3 console/carts/godot_bench/build.py --renderer compatibility_gl
python3 console/carts/godot_bench/build.py --renderer mobile
python3 console/carts/godot_bench/build.py --renderer forward_plus
```

`fetch.py` verifies the official Godot 4.7.2 ARM64 editor and export template archives against SHA-256 hashes in `pin.json` (seeding from `/tmp/couchmix-godot/4.7.2-stable` when already cached). Each cart is packed and validated with `dev/couchmix-pack` (`couchmix-1` runtime, `EM_AARCH64`, `/lib/ld-linux-aarch64.so.1`, 16 KiB ELF segment alignment, 32 MiB `save.max_bytes` for Godot's `user://` shader cache, and `"--"` at the end of `manifest.json` `exec` so supervisor extra args flow directly into `OS.get_cmdline_user_args()`).

## Runtime CLI Flags

Passed after `--` (or directly via supervisor `extra_args`, since `manifest.json` `exec` ends with `"--"`):

- `--workload=sprite2d|overdraw|lit3d` (default: `sprite2d`)
- `--mode=ramp|fixed` (default: `ramp`)
- `--vsync=on|off` (default: `on`; `off` disables window VSync via `DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)` before step timing starts)
- `--entities=<int>` (override entity count in `fixed` mode; defaults: `5000` `sprite2d`, `300` `overdraw`, `500` `lit3d`)
- `--step-seconds=<float>` (default: `2.5`s per ramp step, skipping the initial `0.25`s settle window)
- `--duration=<float>` (default: `8.0`s for `fixed` mode, skipping the initial `0.25`s settle window)
- `--lighting=pbr|lambert|vertex` (`lit3d` shading mode; default: `pbr`)
- `--shadows=on|off` (`lit3d` directional light shadows; default: `off`)
- `--keep-open` (remain open after emitting `done` instead of exiting cleanly)

## Workloads

1. **`sprite2d`**: Procedurally generated 32×32 RGBA checkerboard-circle `ImageTexture` across `N` bouncing/rotating `Sprite2D` nodes at `1920×1080`. Ramp steps: `[500, 1500, 3000, 6000, 10000, 15000, 22000]`.
2. **`overdraw`**: Procedurally generated 256×256 soft radial RGBA gradient (`0.18` peak alpha) scaled to `384×384` px across `N` alpha-blended `Sprite2D` quads plus a fullscreen `1920×1080` `CanvasLayer` `hint_screen_texture` 5-tap chromatic aberration + scanline + vignette post-process shader. Ramp steps: `[25, 75, 150, 300, 500, 800, 1200]`.
3. **`lit3d`**: Fullscreen `1920×1080` `Camera3D` scene with `N` rotating `SphereMesh` (`radial_segments=16, rings=8`, ~256–288 tris) `MeshInstance3D` nodes lit by 1 `DirectionalLight3D` and 4 orbiting colored `OmniLight3D` lights. Ramp steps: `[50, 150, 300, 600, 1000, 1500, 2500]`.

## Stdout Telemetry (`ENGINE_BENCH <json>`)

Flushed lines (`application/run/flush_stdout_on_print=true`) prefixed with `ENGINE_BENCH `:
- `ready`: engine, engine_version, renderer (`compatibility_gles`|`compatibility_gl`|`mobile`|`forward_plus`), graphics_api (`opengl3_es`|`opengl3`|`vulkan`), workload, mode, vsync, entities, step_seconds, window_size, adapter_name, time_ms
- `step`: workload, step, entities, time_ms
- `step_summary`: workload, step, entities, duration_s, frames, fps, frame_ms_p50, frame_ms_p95, frame_ms_p99, frame_ms_max, over_16_8ms, over_20ms, time_ms
- `done`: workload, mode, total_frames, time_ms
