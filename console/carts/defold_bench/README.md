# Defold 1.14.1 ARM64 Benchmark Cart (`defold_bench`)

Reproducible stock **Defold 1.14.1** (`arm64-linux`) Couchmix `.cmx` benchmark cart builder matching `console/carts/godot_bench/` and `console/bench/sbc_bench.py`.

## Pinned Upstream Artifacts (`pin.json`)

- **Defold Release**: `1.14.1` (`ee283d4dad9fa451dd6399d83602e1dc25133681`)
- **`bob.jar`**: `https://github.com/defold/defold/releases/download/1.14.1/bob.jar`
  - SHA-256: `f47e0d21fee84c3c1f56adfe5feb1c328f83df9e4fe26f2616a5392b9b710b45`
- **`dmengine_release` (`arm64-linux`)**: `https://d.defold.com/archive/ee283d4dad9fa451dd6399d83602e1dc25133681/engine/arm64-linux/dmengine_release`
  - SHA-256: `8420cb21bf28279a7aec6e178a725a0bacde4c0f9364f378d616aaa480b88fa8`
  - ELF properties: `EM_AARCH64` (`183`), `/lib/ld-linux-aarch64.so.1`, `PT_LOAD` `p_align = 0x10000` (64 KiB >= 16 KiB Couchmix page-alignment requirement).

## Graphics Backends on `arm64-linux`

Stock `dmengine_release` on `arm64-linux` links **both**:
1. **OpenGL ES (`opengles`)**: `GraphicsAdapterOpenGLES` (`libgraphics_opengles.a` -> `libEGL.so.1` + `libGLESv2.so.2` via native Wayland GLFW 3.4).
   - Note: Defold's `arm64-linux` SDK (`defoldsdk/extender/build.yml`) ships `libgraphics_opengles.a` + `libgraphics_vulkan.a` and does **not** ship desktop `libgraphics_opengl.a` (`libGL`). Both `--renderer opengl` and `--renderer opengles` select `--graphics-adapter=opengles`, compile GLSL ES shaders (`--debug-output-glsl=true --debug-output-spirv=false`), and explicitly report `"renderer": "opengl_es"` and `"graphics_api": "opengles"` in `gamebox-build.json` and `ENGINE_BENCH` `ready` telemetry so GLES is never conflated with desktop OpenGL.
2. **Vulkan (`vulkan`)**: `GraphicsAdapterVulkan` (`libgraphics_vulkan.a` -> `libvulkan.so.1` via `VK_KHR_wayland_surface`).
   - Selected via `--graphics-adapter=vulkan` in `manifest.json` `exec` with SPIR-V shaders (`--debug-output-glsl=false --debug-output-spirv=true`), reporting `"renderer": "vulkan"` and `"graphics_api": "vulkan"`.
   - At startup, `bench.script` checks `graphics.get_adapter_info().family` against `bench.expected_family` and exits with code `2` on mismatch so Vulkan never silently falls back to GLES.

## Building Carts

`build.py` bundles offline (`--network none`) inside an ARM64 Linux Java 25 container (`couchmix-defold-bob:25`, auto-built from [Dockerfile](Dockerfile) on `eclipse-temurin:25-jdk-noble` + `libx11-6 libxext6 libxi6` required by `bob.jar`'s native `libmodelc_shared.so` / `libshaderc_shared.so` / `libtexc_shared.so`).

```bash
# Build all carts (/tmp/couchmix-defold-bench/{opengl,opengles,vulkan}/defold-bench.cmx)
python3 console/carts/defold_bench/build.py --all

# Build a single backend
python3 console/carts/defold_bench/build.py --renderer opengl
python3 console/carts/defold_bench/build.py --renderer vulkan
```

## Shared CLI Flags & Telemetry (`ENGINE_BENCH <json>`)

Parsed from `/proc/self/cmdline` (with `--config=bench.*` fallbacks):
- `--workload=sprite2d|overdraw|lit3d` (default `sprite2d`)
- `--mode=ramp|fixed` (default `ramp`)
- `--vsync=on|off` (default `on`; `off` sets `sys.set_vsync_swap_interval(0)`, `msg.post("@system:", "set_vsync", { swap_interval = 0 })`, and `sys.set_update_frequency(0)`)
- `--entities=<int>` (override `fixed` entity count)
- `--step-seconds=<float>` (default `2.5`s per ramp step, first `0.25`s settle excluded from samples)
- `--duration=<float>` (default `8.0`s for `fixed` mode)
- `--lighting=pbr|lambert|vertex` (default `pbr` for `lit3d` GGX + Schlick-GGX + Fresnel across 1 directional + 4 orbiting point lights)
- `--keep-open` (stay open after `done` until closed by supervisor)
