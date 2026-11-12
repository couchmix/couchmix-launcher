# Stock Godot 4.7.2 SBC Benchmark Carts

Reproducible benchmark suite for unmodified official **Godot 4.7.2** (`linux.arm64`) matching the shared Couchmix SBC benchmark workload and telemetry contract (`console/bench/sbc_bench.py` and `console/carts/defold_bench/`). Runs 100% stock Godot 4.7.2 release templates with native `1920×1080` rendering (no 3D resolution scaling, no GDExtensions, and no engine fork changes).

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

# Regenerate deterministic pre-baked PNG textures + .import sidecars standalone:
python3 console/carts/godot_bench/gen_assets.py
```

### Build CLI Flags (`build.py`)

- `--renderer compatibility|compatibility_gl|mobile|forward_plus` (default: `compatibility`)
- `--all` (export and pack all four profiles into `--out-dir/<profile>/godot-bench.cmx`)
- `--thread-model auto|1|2` (default: `auto` — resolves `thread_model=2` + `--render-thread separate` before `--` in `manifest.json` `exec` for Vulkan `mobile`/`forward_plus`, and `thread_model=1` for `compatibility`/`compatibility_gl`)
- `--shader-baker auto|on|off` (default: `auto` — enables Godot 4.7's `shader_baker/enabled=true` on Vulkan `mobile`/`forward_plus` exports, running headless Wayland + Mesa Lavapipe inside `couchmix-sim:m021` so core RD SPIR-V `.godot/shader_cache/*/*.vulkan.cache` entries are pre-baked into `godot-bench.pck`; kept `false` on `compatibility`/`compatibility_gl`)
- `--lighting pbr|lambert|vertex` (default `lit3d` shading profile; default: `pbr`)
- `--variant release|debug` (default: `release`)
- `--out-dir <dir>` / `--output <path.cmx>` / `--stage-only` / `--pack-only`

`build.py` automatically runs `ensure_assets()` from `gen_assets.py` before staging, and `fetch.py` verifies the official Godot 4.7.2 ARM64 editor and export template archives against SHA-256 hashes in `pin.json`. Each cart is packed and validated with `dev/couchmix-pack` (`couchmix-1` runtime, `EM_AARCH64`, `/lib/ld-linux-aarch64.so.1`, 16 KiB ELF segment alignment, 32 MiB `save.max_bytes` for Godot's `user://` shader cache, and `"--"` at the end of `manifest.json` `exec` so supervisor extra args flow directly into `OS.get_cmdline_user_args()`).

## Pre-Baked Assets & Stock Engine Optimizations

- **Build-Time Pre-Baked Assets (`gen_assets.py` + `project/assets/`)**: Pure-Python deterministic RGBA8 PNG generator (`struct` + `zlib`) producing `sprite_checker.png` (`32×32` antialiased checker circle) and `overdraw_glow.png` (`256×256` soft radial glow) plus lossless `CompressedTexture2D` `.import` sidecars (`compress/mode=0`, `mipmaps/generate=false`), eliminating 65,536 GDScript `Image.set_pixel` calls during cold startup.
- **Project & Export Settings (`project.godot`, `export_presets.cfg`)**:
  - `window/stretch/mode="disabled"` (fixed `1920×1080` logical window under `COUCHMIX_HIDE_SCALE=1`, skipping root stretch transforms).
  - `rendering/viewport/hdr_2d=false` (32-bit `RGBA8` 2D render targets instead of 64-bit `RGBA16F`, halving 2D bandwidth).
  - `rendering/gl_compatibility/item_buffer_size=32768` (prevents mid-frame batch flushes/reallocations at 22,000 sprites on GLES3/GL).
  - `driver/threads/thread_model=2` + `--render-thread separate` on Vulkan (`mobile`, `forward_plus`) to overlap scene updates on CPU with Vulkan `RenderingDevice` submission on a dedicated thread.
  - `texture_format/s3tc_bptc=false`, `texture_format/etc2_astc=true`, and Godot 4.7 SPIR-V `shader_baker/enabled=true` on Vulkan profiles.
- **Workload & Batching Optimizations**:
  - Default `MultiMeshInstance2D` (`sprite2d`, `overdraw`) and `MultiMeshInstance3D` (`lit3d`) single-upload `PackedFloat32Array` buffer batching (`--batching=multimesh`), with `--batching=nodes` retained as a diagnostic comparison mode.
  - Direct `1920×1080` `SubViewportContainer` + `SubViewport` 2-pass `overdraw` post-process (`mediump` color ALU, no `hint_screen_texture` / `BackBufferCopy` full-screen resolve blit, no redundant background `ColorRect`).
  - `Viewport.disable_3d = true` on 2D workloads (`sprite2d`, `overdraw`), and `StandardMaterial3D` `disable_receive_shadows = true` + `disable_fog = true` when shadows are disabled.

## Runtime CLI Flags

Passed after `--` (or directly via supervisor `extra_args`, since `manifest.json` `exec` ends with `"--"`):

- `--workload=sprite2d|overdraw|lit3d` (default: `sprite2d`)
- `--mode=ramp|fixed` (default: `ramp`)
- `--batching=multimesh|nodes` (default: `multimesh`; `nodes` uses individual `Sprite2D` / `MeshInstance3D` nodes)
- `--vsync=on|off` (default: `on`; `off` disables window VSync via `DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)` before step timing starts)
- `--entities=<int>` (override entity count in `fixed` mode; defaults: `5000` `sprite2d`, `300` `overdraw`, `500` `lit3d`)
- `--step-seconds=<float>` (default: `2.5`s per ramp step, skipping the initial `0.25`s settle window)
- `--duration=<float>` (default: `8.0`s for `fixed` mode, skipping the initial `0.25`s settle window)
- `--lighting=pbr|lambert|vertex` (`lit3d` shading mode; default: `pbr`)
- `--shadows=on|off` (`lit3d` directional light shadows; default: `off`)
- `--keep-open` (remain open after emitting `done` instead of exiting cleanly)

## Workloads

1. **`sprite2d`**: Pre-baked `32×32` RGBA8 checkerboard-circle texture across `N` bouncing/rotating quads (`MultiMeshInstance2D` by default, or `Sprite2D` with `--batching=nodes`) at `1920×1080`. Ramp steps: `[500, 1500, 3000, 6000, 10000, 15000, 22000]`.
2. **`overdraw`**: Pre-baked `256×256` soft radial RGBA8 gradient (`0.18` peak alpha) rendered as `384×384` px alpha-blended quads inside a `1920×1080` `SubViewport` with a fullscreen `SubViewportContainer` 5-tap chromatic aberration + scanline + vignette post-process shader. Ramp steps: `[25, 75, 150, 300, 500, 800, 1200]`.
3. **`lit3d`**: Fullscreen `1920×1080` `Camera3D` scene with `N` rotating `SphereMesh` (`radial_segments=16, rings=8`, ~256–288 tris) instances (`MultiMeshInstance3D` by default, or `MeshInstance3D` with `--batching=nodes`) lit by 1 `DirectionalLight3D` and 4 orbiting colored `OmniLight3D` lights. Ramp steps: `[50, 150, 300, 600, 1000, 1500, 2500]`.

## Stdout Telemetry (`ENGINE_BENCH <json>`)

Flushed lines (`application/run/flush_stdout_on_print=true`) prefixed with `ENGINE_BENCH `:
- `ready`: engine, engine_version, renderer (`compatibility_gles`|`compatibility_gl`|`mobile`|`forward_plus`), graphics_api (`opengl3_es`|`opengl3`|`vulkan`), workload, mode, batching (`multimesh`|`nodes`), vsync, entities, step_seconds, window_size, adapter_name, time_ms
- `step`: workload, step, entities, time_ms
- `step_summary`: workload, step, entities, duration_s, frames, fps, frame_ms_p50, frame_ms_p95, frame_ms_p99, frame_ms_max, over_16_8ms, over_20ms, time_ms
- `done`: workload, mode, total_frames, time_ms
