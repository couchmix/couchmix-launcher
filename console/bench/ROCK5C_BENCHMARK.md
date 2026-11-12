# Defold 1.14.1 & Godot 4.7.2 Benchmark Report — Radxa ROCK 5C vs. Raspberry Pi 5

Live hardware benchmark results captured via [`sbc_bench.py`](sbc_bench.py) (`54/54` TV-awake benchmark cells + 180s thermal soaks + lifecycle checks) on **Radxa ROCK 5C** (`couchmix@couchmix.local`), compared against the **Raspberry Pi 5** reference baselines in [`../carts/godot/README.md`](../carts/godot/README.md).

## Hardware & Software Environment Tested

| Property | Radxa ROCK 5C (`couchmix.local`) | Raspberry Pi 5 Reference Baseline |
|---|---|---|
| **SoC & CPU** | Rockchip `RK3588S2` (`4× Cortex-A76 @ 2.35 GHz` + `4× Cortex-A55 @ 1.80 GHz`, `ondemand`) | Broadcom `BCM2712` (`4× Cortex-A76 @ 2.40 GHz`) |
| **GPU & Clocks** | Arm **Mali-G610 MC4** (`200–1000 MHz`, `panthor` CSF FW `v1.5.0`, `simple_ondemand`) | Broadcom **VideoCore VII** (`V3D 7.1`, ~`800–910 MHz`) |
| **Memory & Scope Cap** | **2 GB LPDDR4x** (`1,967.4 MiB` total, `1,416.9 MiB` idle `MemAvailable`, DMC `528–2112 MHz`; dynamic `MemoryMax=1017 MiB`, `TasksMax=64`) | 4 GB / 8 GB LPDDR4x (`1 GiB` qualification cap in [`../carts/godot/README.md`](../carts/godot/README.md)) |
| **OS & Mesa Stack** | Armbian Debian 13.7 (`trixie`), Kernel `6.1.115-vendor-rk35xx`, Mesa **`26.1.6-1~bpo13+1`** (`panfrost` GLES 3.1 + `panvk` Vulkan `1.4.354`) | Raspberry Pi OS Lite (`trixie`), Mesa `26.2.2` (`v3d` GLES 3.1 + `v3dv` Vulkan `1.3.354`) |
| **Display & Compositor** | `labwc 0.8.3` on `HDMI-A-1` (`1920x1080 @ 60.00 Hz`, `Scale: 1.0`, Samsung TV awake) | `labwc 0.8.3` at `1920x1080 @ 60.00 Hz` |

---

## Executive Takeaways

1. **`panvk` (Vulkan) beats `panfrost` (GLES 3.1) across both engines on ROCK 5C:**
   - **Defold 3D (`lit3d`):** `defold-vk` sustained `60.0 FPS` up to **`1,500` lit models** vs. **`150` models** on `defold-gles` (**`10×` higher 60 FPS knee**). Hardware telemetry shows `defold-gles` bottlenecked on a single Cortex-A76 core (`~65 µs/model` in Mesa `panfrost` GLES3 per-draw state validation) while the Mali-G610 GPU idles at `17–24%` load.
   - **Godot 2D (`sprite2d`):** `godot-mobile` (Vulkan) held `60.0 FPS` at **`10,000` sprites** (`141–145 FPS` uncapped) vs. **`3,000` sprites** (`46.6 FPS` uncapped) on `godot-compat` (GLES 3.1)—a **`3.0×` throughput advantage**—while tying `compat` on heavy pixel-shader overdraw (`300` quads @ 60 FPS).
   - **Ship Vulkan carts VSync-on (`swap_interval=1` / `FIFO`):** Under uncapped `vsync=false` (~276 FPS), `defold-vk` experienced a single `38.6 s` `panvk` Wayland swapchain acquire stall; under normal console `vsync=true`, `defold-vk` ran `10,783` consecutive frames over 180 seconds at `59.96 FPS` with zero stalls.
2. **Godot `mobile` is the clear default preset for ROCK 5C:**
   - Launches in `1.61 s` cold / `0.41 s` warm and runs stock `StandardMaterial3D` PBR 3D at a **locked `60.0 FPS` past `2,500` spheres** (`148.9 FPS` uncapped @ 500, `275–283 MiB` warm RAM)—a scene that stalled >180 s in `v3dv` fragment register-spill liveness on Raspberry Pi 5.
   - Use `compatibility` (GLES 3.1) only when targeting sub-`0.6 s` cold 2D startup, tighter 2D memory (`~200 MiB`), or a single universal `.cmx` binary across both Pi 5 and ROCK 5C.
   - Avoid `forward_plus` on 2 GB boards: while true Clustered Forward+ runs `2.7×` faster than Pi 5 on simplified shaders, its `537 MiB` peak RSS consumes over half of a 2 GB board's `1,017 MiB` game scope ceiling before real game assets load.
3. **Defold (`1.14.1`) delivers instant-on appliance efficiency:**
   - `0.21–0.37 s` cold boot, `118–187 MiB` peak RAM, and **`800` heavy alpha-overdraw quads + 1080p CRT post-FX @ 60 FPS** (`2.7×` Godot's `300`-quad knee). Ideal for 2D arcade, bullet-hell, and CRT/post-FX-heavy couch games (`--graphics-adapter=vulkan` whenever 3D models are used).
4. **Desktop OpenGL is not an ARM64 Wayland target:**
   - Stock Defold `1.14.1` `arm64-linux` links `GraphicsAdapterOpenGLES` + `GraphicsAdapterVulkan` only (no desktop `libGL`).
   - Stock Godot `4.7.2` with `--rendering-driver opengl3` fails `eglCreateContext` (`EGL_BAD_CONFIG`) because Mesa `panfrost` (like `v3d`) exposes at most Desktop OpenGL `3.1` (`< 3.3`), causing Godot to fall back automatically to **OpenGL ES 3.1**.
5. **Memory & Thermal Headroom:**
   - Across 9 minutes of continuous back-to-back 180s fillrate/3D soaks, ROCK 5C stayed at **`52.7–56.4 °C`** with **zero thermal throttling**.
   - On the 2 GB SKU (`MemTotal = 1,967.4 MiB`, idle `MemAvailable = 1,416.9 MiB`), the console stack uses `~550 MiB` at idle; `--memory-max auto` reserves `950 MiB` (`MemoryMax = 1,017 MiB`), leaving `~400 MiB` of headroom for uncharged kernel DRM GEM / DMA-BUF GPU allocations and paced background library downloads (while 4 GB / 8 GB+ boards scale automatically to `~3.0 GiB` / `3.5 GiB`).

---

## 1. Master Profile Comparison (`1920x1080 @ 60 Hz`)

Fixed workload entity counts:
- **`sprite2d`:** `5,000` moving/rotating 32×32 textured sprites updated every frame in Lua / GDScript.
- **`overdraw`:** `300` (`Defold`) / `400` (`Godot` fixed default; ramp knees below compare identical step counts) 384×384 translucent radial-gradient quads (`alpha ~0.18`) + fullscreen 1920×1080 5-tap chromatic-aberration / scanline / vignette post-FX pass.
- **`lit3d`:** `500` rotating ~270-tri spheres shaded by 1 directional light + 4 orbiting colored point lights (PBR metallic/roughness by default).

| Profile (`Engine / API`) | Cold 1st Frame (`2D` / `3D`) | Warm 1st Frame | Peak RAM (Warm / Cold) | Peak Tasks | `sprite2d` 60Hz VSync (`p50`/`p95` ms) | `sprite2d` Uncapped (`p50`/`p95` ms) | `overdraw` 60Hz VSync (`p50`/`p95` ms) | `overdraw` Uncapped (`p50`/`p95` ms) | `lit3d` 60Hz VSync (`p50`/`p95` ms) | `lit3d` Uncapped (`p50`/`p95` ms) |
|---|---|---|---|---:|---|---|---|---|---|---|
| **`defold-gles`** (`Defold 1.14.1 / GLES 3.1`) | **`0.208 s`** / `0.300 s` | `0.195–0.359 s` | **`146.0 MiB`** (`131.4`) | `18` | **59.7 FPS** (`16.7`/`16.7`) | **123.2 FPS** (`7.7`/`9.7`) | **60.0 FPS** (`16.7`/`16.8`) | **148.4 FPS** (`6.7`/`6.9`) | `29.3 FPS` (`33.5`/`35.1`) | `30.0 FPS` (`33.3`/`34.1`) |
| **`defold-vk`** (`Defold 1.14.1 / Vulkan 1.4`) | `0.369 s` / **`0.317 s`** | `0.252–0.537 s` | `187.1 MiB` (`162.7`) | `21` | **60.0 FPS** (`16.7`/`16.9`) | **118.6 FPS** (`8.1`/`10.0`) | **60.0 FPS** (`16.7`/`17.2`) | **145.6 FPS** (`6.9`/`7.5`) | **60.0 FPS** (`16.7`/`17.1`) | **~276 FPS med\*** (`3.6`/`6.0`) |
| **`godot-compat-gles`** (`Godot 4.7.2 / GLES 3.1`) | `4.622 s` / `1.825 s` | `0.502–0.839 s` | `199.3 MiB` (`182.9`) | `17` | `45.0 FPS` (`22.1`/`23.1`) | `46.6 FPS` (`20.9`/`23.7`) | `58.0 FPS` (`16.7`/`21.5`) | `66.7 FPS` (`15.0`/`15.5`) | **59.7 FPS** (`16.7`/`17.1`) | **142.0 FPS** (`6.9`/`7.1`) |
| **`godot-compat-gl`** (`Godot 4.7.2 / GL->GLES 3.1`) | `1.820 s` / `1.852 s` | `0.558–0.702 s` | `199.2 MiB` (`182.7`) | `17` | `45.4 FPS` (`21.9`/`23.8`) | `48.5 FPS` (`20.6`/`20.9`) | **59.2 FPS** (`16.7`/`17.2`) | `66.7 FPS` (`15.0`/`15.4`) | **59.1 FPS** (`16.7`/`17.5`) | **141.6 FPS** (`6.9`/`7.2`) |
| **`godot-mobile`** (`Godot 4.7.2 / Vulkan Mobile`) | `2.192 s` / `1.609 s` | `0.408–0.572 s` | `283.0 MiB` (`353.8`) | `19` | **59.8 FPS** (`16.7`/`16.9`) | **141.3 FPS** (`7.1`/`7.2`) | **59.9 FPS** (`16.6`/`17.2`) | **85.1 FPS** (`11.7`/`12.1`) | **59.8 FPS** (`16.7`/`17.5`) | **148.9 FPS** (`6.9`/`7.0`) |
| **`godot-fplus`** (`Godot 4.7.2 / Vulkan Forward+`) | `4.301 s` / `4.029 s` (`lambert`) | `0.535–0.789 s` | `333.5 MiB` (`537.1` PBR) | `19` | **60.1 FPS** (`16.7`/`17.1`) | **140.3 FPS** (`7.1`/`7.2`) | **59.8 FPS** (`16.7`/`17.1`) | **87.1 FPS** (`11.4`/`11.8`) | `43.2 FPS` (`lambert`) / `51.0 FPS` (`vertex`) | `>10s PBR cold compile` |

*\*Footnote on `defold-vk` `lit3d` `warm_uncapped`: Frames `1..318` rendered in `1.394 s` (`p50 = 3.62 ms` = **276 FPS** median, `p95 = 6.04 ms`, zero frames >16.8 ms), followed by a single `panvk` Wayland `vsync=false` swapchain image-acquire stall on frame 319. With normal console `vsync=true`, `defold-vk` rendered `10,783` consecutive frames in the 180s soak at `59.96 FPS` (`p99 = 17.38 ms`) with zero stalls.*

---

## 2. 60 FPS Ramp Knees & Step-by-Step Scaling (`1920x1080 @ 60 Hz` VSync)

Knee definition: highest entity step sustaining **`>= 58.0` presented FPS** and **`p95 <= 18.5 ms`**.

| Profile | `sprite2d` 60 FPS Knee | `overdraw` 60 FPS Knee | `lit3d` 60 FPS Knee |
|---|---:|---:|---:|
| **`defold-gles`** | **`6,000` sprites** | **`800` alpha quads + CRT** | `150` models |
| **`defold-vk`** | `3,000` *(57.4 FPS @ 10,000)* | **`800` alpha quads + CRT** | **`1,500` models** *(57.7 FPS @ 2,500)* |
| **`godot-compat-gles`** | `3,000` sprites | `150` *(59.3 FPS @ 300, p95 19.3 ms)* | **`1,500` spheres** *(54.5 FPS @ 2,500)* |
| **`godot-compat-gl`** | `3,000` sprites | `300` alpha quads + CRT | `150` *(59.4 FPS @ 600, 57.5 @ 1,500)* |
| **`godot-mobile`** | **`10,000` sprites** | `300` *(60.0 FPS @ 500, p95 18.9 ms)* | **`>= 2,500` PBR spheres** *(max step!)* |
| **`godot-fplus`** | **`10,000` sprites** | **`500` alpha quads + CRT** | `< 50` (`lambert`: *57.7 FPS @ 50*) |

### Step-by-Step Presented FPS (`p95 ms` in parentheses)

#### A. `sprite2d` (`500 → 22,000` animated 2D sprites)
| Profile | `500` | `1,500` | `3,000` | `6,000` | `10,000` | `15,000` | `22,000` |
|---|---|---|---|---|---|---|---|
| **`defold-gles`** | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | **`60.0` (16.8)** | `52.2` (24.2) | `33.1` (38.0) | `22.2` (57.9) |
| **`defold-vk`** | `60.0` (17.1) | `60.0` (17.0) | **`60.0` (17.0)** | `57.1` (28.5) | `57.4` (21.2) | `37.2` (32.6) | `24.7` (50.3) |
| **`godot-compat-gles`** | `59.8` (17.2) | `55.9` (33.0) | **`59.4` (17.1)** | `38.0` (26.6) | `24.3` (42.1) | `16.2` (62.2) | `11.3` (89.0) |
| **`godot-compat-gl`** | `60.0` (16.8) | `57.7` (24.6) | **`60.0` (16.9)** | `37.9` (26.8) | `23.9` (42.4) | `16.4` (61.7) | `11.2` (89.5) |
| **`godot-mobile`** | `60.1` (17.3) | `59.8` (17.5) | `60.0` (17.1) | `60.0` (17.1) | **`60.0` (17.0)** | `47.9` (24.5) | `34.8` (29.1) |
| **`godot-fplus`** | `60.0` (17.3) | `60.0` (17.1) | `60.0` (17.1) | `55.4` (27.8) | **`60.0` (17.2)** | `48.6` (23.7) | `35.3` (29.0) |

#### B. `overdraw` (`25 → 1,200` 384×384 blended quads + 1080p 5-tap CRT post-FX)
| Profile | `25` | `75` | `150` | `300` | `500` | `800` | `1,200` |
|---|---|---|---|---|---|---|---|
| **`defold-gles`** | `60.0` (16.8) | `60.0` (16.7) | `60.0` (16.8) | `60.0` (16.8) | `59.3` (16.8) | **`60.2` (16.8)** | `41.6` (24.1) |
| **`defold-vk`** | `59.9` (17.2) | `60.0` (17.2) | `60.0` (17.2) | `60.0` (17.3) | `60.0` (17.1) | **`60.0` (17.0)** | `44.7` (33.6) |
| **`godot-compat-gles`** | `59.9` (17.1) | `60.0` (17.8) | **`59.9` (17.0)** | `59.3` (19.3) | `40.7` (27.7) | `27.3` (51.7) | `19.2` (58.0) |
| **`godot-compat-gl`** | `60.0` (17.0) | `58.7` (17.0) | `60.0` (16.9) | **`58.8` (17.2)** | `32.0` (45.0) | `23.4` (54.5) | `16.4` (82.1) |
| **`godot-mobile`** | `60.0` (17.5) | `60.0` (17.6) | `59.9` (17.3) | **`60.0` (17.2)** | `60.0` (18.9) | `41.7` (34.2) | `28.5` (50.1) |
| **`godot-fplus`** | `60.0` (17.1) | `59.9` (18.0) | `60.0` (17.1) | `60.1` (17.2) | **`59.9` (17.5)** | `41.9` (33.8) | `29.8` (34.7) |

#### C. `lit3d` (`50 → 2,500` lit 3D meshes + directional & 4 point lights)
| Profile | `50` | `150` | `300` | `600` | `1,000` | `1,500` | `2,500` |
|---|---|---|---|---|---|---|---|
| **`defold-gles`** | `60.0` (16.9) | **`60.0` (16.8)** | `44.4` (23.9) | `26.7` (38.1) | `16.0` (65.7) | `9.3` (118.2) | `5.9` (174.6) |
| **`defold-vk`** | `60.0` (17.2) | `60.0` (17.2) | `60.0` (17.1) | `60.0` (17.1) | `60.1` (17.1) | **`60.0` (17.1)** | `57.7` (27.6) |
| **`godot-compat-gles`** | `59.9` (17.2) | `60.1` (17.0) | `60.0` (17.1) | `57.7` (20.2) | `59.4` (20.8) | **`60.0` (16.9)** | `54.5` (22.5) |
| **`godot-compat-gl`** | `59.8` (17.2) | **`60.0` (17.2)** | `58.3` (18.4) | `59.4` (17.6) | `58.3` (23.3) | `57.5` (18.6) | `55.5` (22.5) |
| **`godot-mobile`** (`pbr`) | `60.0` (16.9) | `60.1` (17.0) | `59.9` (17.0) | `60.0` (17.1) | `59.5` (18.5) | `60.0` (17.1) | **`60.0` (17.1)** |
| **`godot-fplus`** (`lambert`) | `57.7` (18.0) | `50.5` (34.2) | `45.3` (33.8) | `42.6` (34.2) | `36.8` (34.1) | `33.9` (39.6) | `28.9` (49.9) |

---

## 3. ROCK 5C (`panvk`) vs. Raspberry Pi 5 (`v3dv`) — Godot 4.7.2 Comparison

Comparing directly against the Pi 5 benchmarks recorded in [`../carts/godot/README.md`](../carts/godot/README.md):

| Test Case (Stock Godot 4.7.2 ARM64) | Raspberry Pi 5 (`V3D 7.1` / `v3dv`) | Radxa ROCK 5C 2 GB (`Mali-G610 MC4` / `panvk`) |
|---|---|---|
| **`mobile` + Lit PBR 3D (`--lighting=pbr`)** | **FAILED** — Stalled **>180 s** in fragment register-spill liveness (`457.6 MiB` RAM) | **PASSED** — **`1.61 s` cold** / **`0.41 s` warm**, **`60.0 FPS`** through **`2,500` spheres** (`148.9 FPS` uncapped @ 500), `275–354 MiB` RAM |
| **`forward_plus` Backend Selection** | Hit per-stage texture limit warning; **silently fell back to Mobile** | **True Clustered Forward+** (`Vulkan 1.4.354 - Forward+`) with zero warnings |
| **`forward_plus` + `--lighting=vertex` Cold / Warm** | `6.64 s` cold / `1.89 s` warm (`268 MiB`) | **`4.10 s` cold** / **`0.65 s` warm** (`334–443 MiB`) — **`1.6×` cold / `2.9×` warm speedup** |
| **`forward_plus` + `--lighting=lambert` Cold / Warm** | `11.14 s` cold / `1.93 s` warm (`280 MiB`) | **`4.03 s` cold** / **`0.64–0.79 s` warm** (`313–420 MiB`) — **`2.8×` cold / `2.7×` warm speedup** |
| **`forward_plus` + Full PBR Uber-Shader Cold** | Stalled >60 s (`72.6 s` single-pipeline compile) | Exceeded `10.0 s` post-splash compile budget (`537 MiB` RAM) |
| **Desktop OpenGL 3.3 (`--rendering-driver opengl3`)** | Mesa `v3d` caps at Desktop GL 3.1 | Mesa `panfrost` caps at Desktop GL 3.1 → Godot auto-switches to **OpenGL ES 3.1** |

---

## 4. Console Lifecycle (`Home` Pause / `Resume` / `Quit`) & 180s Thermal Soak

### A. Supervisor Lifecycle (`2` Cycles per Profile, TV Awake)
| Profile | Passed | `Home → Paused` (`p50` / `p95`) | `Resume → 1st Frame` (`p50` / `p95`) | Frames While Paused | Clean `Quit` Latency |
|---|---|---:|---:|---:|---:|
| **`defold-gles`** | `true` | `2.52` / `5.09 ms` | `57.07` / `104.52 ms` | **`0`** | `167.2 ms` |
| **`defold-vk`** | `true` | `2.58` / `2.87 ms` | `58.57` / `90.64 ms` | **`0`** | `160.8 ms` |
| **`godot-compat-gles`** | `true` | `4.75` / `5.81 ms` | `47.91` / `76.47 ms` | **`0`** | `227.8 ms` |
| **`godot-compat-gl`** | `true` | `4.55` / `5.83 ms` | `50.90` / `123.83 ms` | **`0`** | `290.1 ms` |
| **`godot-mobile`** | `true` | `3.70` / `4.03 ms` | **`24.83` / `25.36 ms`** | **`0`** | `293.9 ms` |
| **`godot-fplus`** | `true` | `4.22` / `5.39 ms` | **`22.81` / `44.44 ms`** | **`0`** | `340.9 ms` |

### B. 180-Second Thermal & DVFS Soak (`lit3d` @ 500 Entities, `1920x1080 @ 60 Hz`)
| Profile | Total Frames | Mean FPS (`p50` / `p95` / `p99` ms) | Early → Late FPS Drift | Peak RAM | GPU Clock (Avg / Max Load) | SoC Temp (`Start → Max / End`) | Throttled |
|---|---:|---|---:|---:|---|---|---|
| **`defold-vk`** | `10,783` | **59.96 FPS** (`16.70` / `17.13` / `17.38`) | `+0.17%` | `155.0 MiB` | `638 / 1000 MHz` (`38% / 53%`) | `55.5 → 55.5 / 52.7 °C` | **`false`** |
| **`defold-gles`** | `5,443` | **30.25 FPS** (`33.01` / `33.67` / `34.03`) | `-0.23%` | `118.3 MiB` | `461 / 1000 MHz` (`30% / 57%`) | `52.7 → 54.5 / 54.5 °C` | **`false`** |
| **`godot-mobile`** | `10,785` | **59.90 FPS** (`16.66` / `17.34` / `20.78`) | `+0.23%` | `274.9 MiB` | `737 / 1000 MHz` (`39% / 51%`) | `53.6 → 56.4 / 55.5 °C` | **`false`** |

---

## Reproducing These Runs

Build the benchmark carts and run the harness via [`SBC_BENCH.md`](SBC_BENCH.md):
- Godot 4.7.2 carts: [`../carts/godot_bench/build.py`](../carts/godot_bench/build.py) (`compatibility`, `compatibility_gl`, `mobile`, `forward_plus`)
- Defold 1.14.1 carts: [`../carts/defold_bench/build.py`](../carts/defold_bench/build.py) (`opengles`, `vulkan`)
- Runner & comparison CLI: [`sbc_bench.py`](sbc_bench.py)
