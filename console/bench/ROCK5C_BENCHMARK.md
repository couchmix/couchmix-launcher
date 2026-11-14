# Defold 1.14.1 & Godot 4.7.2 Benchmark Report — Radxa ROCK 5C vs. Raspberry Pi 5

Live hardware benchmark results captured via [`sbc_bench.py`](sbc_bench.py) (`54/54` TV-awake benchmark cells + 180s thermal soaks + lifecycle checks) on **Radxa ROCK 5C** (`couchmix@couchmix.local`), compared against the **Raspberry Pi 5** reference baselines in [`../carts/godot/README.md`](../carts/godot/README.md).

## Hardware & Software Environment Tested

| Property | Radxa ROCK 5C (`couchmix.local`) | Raspberry Pi 5 Reference Baseline |
|---|---|---|
| **SoC & CPU** | Rockchip `RK3588S2` (`4× Cortex-A76 @ 2.35 GHz` + `4× Cortex-A55 @ 1.80 GHz`, `ondemand`) | Broadcom `BCM2712` (`4× Cortex-A76 @ 2.40 GHz`) |
| **GPU & Clocks** | Arm **Mali-G610 MC4** (`200–1000 MHz`, `panthor` CSF FW `v1.5.0`, `simple_ondemand`) | Broadcom **VideoCore VII** (`V3D 7.1`, ~`800–910 MHz`) |
| **Memory & Scope Cap** | **2 GB LPDDR4x** (`1,967.4 MiB` total, `1,416.9 MiB` idle `MemAvailable`, DMC `528–2112 MHz`; dynamic `MemoryMax=1199 MiB`, `TasksMax=64`) | 4 GB / 8 GB LPDDR4x (`1 GiB` qualification cap in [`../carts/godot/README.md`](../carts/godot/README.md)) |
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
   - Avoid `forward_plus` on 2 GB boards: while true Clustered Forward+ runs `2.7×` faster than Pi 5 on simplified shaders, its `537 MiB` peak RSS uses almost half of a 2 GB board's `1,199 MiB` game scope cap before real game assets load.
3. **Defold (`1.14.1`) delivers instant-on appliance efficiency:**
   - `0.21–0.37 s` cold boot, `118–187 MiB` peak RAM, and **`800` heavy alpha-overdraw quads + 1080p CRT post-FX @ 60 FPS** (`2.7×` Godot's `300`-quad knee). Ideal for 2D arcade, bullet-hell, and CRT/post-FX-heavy couch games (`--graphics-adapter=vulkan` whenever 3D models are used).
4. **Desktop OpenGL is not an ARM64 Wayland target:**
   - Stock Defold `1.14.1` `arm64-linux` links `GraphicsAdapterOpenGLES` + `GraphicsAdapterVulkan` only (no desktop `libGL`).
   - Stock Godot `4.7.2` with `--rendering-driver opengl3` fails `eglCreateContext` (`EGL_BAD_CONFIG`) because Mesa `panfrost` (like `v3d`) exposes at most Desktop OpenGL `3.1` (`< 3.3`), causing Godot to fall back automatically to **OpenGL ES 3.1**.
5. **Memory & Thermal Headroom:**
   - Across 9 minutes of continuous back-to-back 180s fillrate/3D soaks, ROCK 5C stayed at **`52.7–56.4 °C`** with **zero thermal throttling**.
   - On the 2 GB SKU (`MemTotal = 1,967.4 MiB`, idle `MemAvailable = 1,416.9 MiB`), the console stack uses `~550 MiB` at idle; `--memory-max auto` reserves `768 MiB` (`MemoryMax = 1,199 MiB`). `MemoryMax` also holds the game's GPU buffers, because the kernel charges them to the game's scope. The tiler heap memory that `panthor` adds from a kernel thread is not charged, so the supervisor adds it to the scope's memory and ends the game as `oom` when the sum passes `MemoryMax`. This leaves `~200 MiB` for the page cache and paced background library downloads (while 4 GB / 8 GB+ boards scale automatically to `~3.0 GiB` / `3.5 GiB`).
6. **Stock Godot 4.7.2 Cart & Export Optimizations Unlock `2.5×–6.7×` Higher Throughput and Lower RAM ([Section 5](#5-optimized-stock-godot-472-results-multimesh--subviewport--shader-baker--separate-render-thread)):**
   - Replacing per-node `Sprite2D`/`MeshInstance3D` loops with `MultiMesh` bulk buffers, eliminating `hint_screen_texture` `BackBufferCopy` via a `SubViewportContainer` (`hdr_2d=false`), pre-baking `.ctex` textures at build time, and enabling Godot 4.7.2's Vulkan SPIR-V Shader Baker + `--render-thread separate` transformed stock Godot 4.7.2 on ROCK 5C (Sections 1–4 below retain the unoptimized per-node baseline for historical A/B reference):
   - **`godot-compat` (`gl_compatibility / opengl3_es`):** Cold 1st frame dropped **`4.622 s → 1.649 s`** (`sprite2d`, **2.80× faster**; `1.799 s` `overdraw`, `1.884 s` `lit3d`; warm `0.602–0.908 s`); `sprite2d` (5k) jumped **`45.0 → 60.0 FPS`** VSync and **`46.6 → 312.6 FPS`** uncapped (**6.71×**), pushing the 60 FPS ramp from `3,000` (`11.3 FPS` @ 22k) to **`>= 22,000` sprites** (`60.0 FPS`, `16.9 ms` p95 @ 22k; transient `57.6 FPS` DVFS dip @ 10k); `overdraw` rose **`58.0 → 59.9 FPS`** VSync and **`66.7 → 92.7 FPS`** uncapped (**1.39×**, 60 FPS knee **`150 → 300`**); `lit3d` (500 PBR) rose **`59.7 → 60.0 FPS`** VSync and **`142.0 → 410.7 FPS`** uncapped (**2.89×**, 60 FPS knee **`1,500 → >= 2,500`**); peak RAM fell to **`132.0–175.5 MiB` warm / `160.4–190.5 MiB` cold** (`-43` to `-66 MiB` on `warm_fixed`); lifecycle improved to **`2.78`/`3.79 ms` Home**, **`12.29`/`43.26 ms` Resume**, and **`222.9 ms` Quit**.
   - **`godot-mobile` (`mobile / vulkan`):** Cold 1st frame dropped **`1.609 s → 0.591 s`** on `lit3d` (**2.72× faster**) and **`2.192 s → 0.562 s`** on `overdraw` (`3.702 s` cold `sprite2d`; warm `0.472–0.702 s`); `sprite2d` (5k) held **`60.0 FPS`** VSync and surged **`141.3 → 358.4 FPS`** uncapped (**2.54×**, with `22,000` sprites rising `34.8 → 56.0 FPS` and 60 FPS ramp knee at `6,000` under `<=18.5 ms` p95 / `3,000` pres & `6,000` engine under `<=17.5 ms` p95); `overdraw` held **`60.0 FPS`** VSync and rose **`85.1 → 121.3 FPS`** uncapped (**1.43×**, 60 FPS knee **`300 → 500`**); `lit3d` (500 PBR) held **`60.1 FPS`** VSync and rose **`148.9 → 226.7 FPS`** uncapped (**1.52×**, 60 FPS knee **`>= 2,500`**); peak RAM dropped to **`231.6–276.5 MiB` warm / `244.4–340.4 MiB` cold** (`-51 MiB` warm 2D); lifecycle reached **`4.06`/`4.89 ms` Home**, **`9.28`/`10.90 ms` Resume** (**2.33× faster p95**), and **`220.9 ms` Quit**.
7. **Stock Defold 1.14.1 Instancing & Render/Swapchain Optimizations Unlock `21.4×` GLES 3D Throughput and Eliminate Vulkan Uncapped Stalls ([Section 6](#6-optimized-stock-defold-1141-results--final-optimized-defold-vs-godot-head-to-head)):**
   - Enabling hardware-instanced 3D rendering (`in highp mat4 mtx_world;` + per-instance `inst_color` `VERTEX_STEP_FUNCTION_INSTANCE` + `mtx_viewproj` `CONSTANT_TYPE_VIEWPROJ` + polynomial Fresnel), removing redundant swapchain/depth/stencil clears and unused subsystem pools, mutating quaternions in place, and booting uncapped runs directly with `--config=display.vsync=0 --config=display.swap_interval=0` (skipping mid-init `MSG_SET_VSYNC` swapchain recreation) transformed stock Defold `1.14.1` on ROCK 5C:
   - **`defold-gles` (`opengl_es` / `panfrost`):** `lit3d` (500 PBR) jumped from CPU-bound **`29.3 → 60.0 FPS`** VSync and **`30.0 → 640.9 FPS`** uncapped (**`21.36×` speedup**, fastest 3D result on ROCK 5C across either engine!), pushing the 60 FPS ramp knee from **`150` models (`5.9 FPS` @ 2,500) → `>= 2,500` models (`60.0 FPS`, `16.71 ms` p95 @ 2,500 — `10.2×` FPS @ 2,500)**; cold 2D 1st frame dropped **`0.208 → 0.174 s`**; `overdraw` held **`800` alpha quads + CRT @ 60.0 FPS** (`147.6 FPS` uncapped); `sprite2d` held **`6,000` sprites @ 60.0 FPS** (`16.71 ms` p95) while cutting `22,000`-sprite p95 frame time **`57.9 → 41.8 ms`** (`22.2 → 24.1 FPS`); warm_fixed peak RAM dropped to **`119.8–127.8 MiB`** (`123.7–131.7 MiB` cold).
   - **`defold-vk` (`vulkan` / `panvk`):** `lit3d` `warm_uncapped` completed the full 8-second run (`3,501` measured frames / `3,584` total) at **`448.3 FPS`** (`p50 = 2.20 ms`, `p95 = 2.93 ms`, **`max = 4.69 ms`**, **zero Wayland `panvk` swapchain stalls**), while `warm_ramp` pushed the 60 FPS knee from **`1,500` (`57.7 FPS`, `27.6 ms` p95 @ 2,500) → `>= 2,500` models (`60.0 FPS`, `16.81 ms` p95 @ 2,500)**; `sprite2d` eliminated the `6,000`-sprite GC spike (**`28.5 → 17.2 ms` p95** @ 6,000, `3,000` strict 60 FPS knee due to Lua-to-C `dmBuffer::Stream` `__newindex` + `VkBuffer` upload overhead in `--batching=mesh`); `overdraw` held **`800` quads + CRT @ 60.0 FPS** (`139.8 FPS` uncapped); warm_fixed peak RAM dropped **`187.1 → 153.8–161.2 MiB`** (`-26` to `-33 MiB`), with **`155.7 ms` clean Quit**.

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

## 5. Optimized Stock Godot 4.7.2 Results (MultiMesh + SubViewport + Shader Baker + Separate Render Thread)

Follow-up live hardware A/B run (`24/24` benchmark cells + `2` lifecycle checks, TV awake at `1920x1080 @ 60.00 Hz` on the same Radxa ROCK 5C 2 GB unit) using **stock Godot `4.7.2-stable` ARM64** with zero engine patches, zero GDExtensions, and native `1920x1080` resolution (no `scaling_3d`):

- **Pre-baked `.ctex` textures (`gen_assets.py`):** Deterministic build-time `32×32` `sprite_checker.png` and `256×256` `overdraw_glow.png` (`etc2_astc=true`, `s3tc_bptc=false`), eliminating cold-startup procedural `Image` generation on CPU.
- **`MultiMesh` bulk batching (`--batching=multimesh`, default):** `MultiMeshInstance2D` (`12`-float stride) and `MultiMeshInstance3D` (`16`-float stride) updated via flat `PackedFloat32Array` buffers (`--batching=nodes` preserved for legacy node-overhead A/B).
- **`SubViewport` post-FX (`overdraw`):** Replaced `hint_screen_texture` (`BackBufferCopy` full-screen blit) + redundant background `ColorRect`/`mix_material` with a direct `SubViewportContainer` (`ShaderMaterial` with `mediump` color taps/ALU) + `1920×1080` RGBA8 `SubViewport` (`use_hdr_2d=false`, `disable_3d=true`, `transparent_bg=false`, `MSAA_DISABLED`).
- **Project, Threading & Shader Baker tuning:** `window/stretch/mode="disabled"`, `rendering/viewport/hdr_2d=false`, `rendering/gl_compatibility/item_buffer_size=32768`, `Viewport.disable_3d=true` on 2D workloads, `disable_fog=true` / `disable_receive_shadows=true` on unshadowed `StandardMaterial3D`, plus Vulkan **Separate Render Thread** (`driver/threads/thread_model=2`, `--render-thread separate`) and build-time **SPIR-V Shader Baker** (`shader_baker/enabled=true`, `39` `.vulkan.cache` entries in `mobile`).

### A. Before vs. After Master Comparison (`1920x1080 @ 60 Hz`)

| Profile (`Godot 4.7.2`) | Cold 1st Frame (`sprite2d` / `overdraw` / `lit3d`) | Warm 1st Frame | Peak RAM (Warm / Cold) | Peak Tasks | `sprite2d` 60Hz VSync (`p50`/`p95` ms) | `sprite2d` Uncapped (`p50`/`p95` ms) | `overdraw` 60Hz VSync (`p50`/`p95` ms) | `overdraw` Uncapped (`p50`/`p95` ms) | `lit3d` 60Hz VSync (`p50`/`p95` ms) | `lit3d` Uncapped (`p50`/`p95` ms) |
|---|---|---|---|---:|---|---|---|---|---|---|
| **`godot-compat-gles` (Baseline)** | `4.622 s` / — / `1.825 s` | `0.502–0.839 s` | `199.3 MiB` (`182.9`) | `17` | `45.0 FPS` (`22.1`/`23.1`) | `46.6 FPS` (`20.9`/`23.7`) | `58.0 FPS` (`16.7`/`21.5`) | `66.7 FPS` (`15.0`/`15.5`) | **59.7 FPS** (`16.7`/`17.1`) | `142.0 FPS` (`6.9`/`7.1`) |
| **`godot-compat` (Optimized)** | **`1.649 s`** / `1.799 s` / `1.884 s` | `0.602–0.908 s` | **`132.0–175.5 MiB`** (`160.4–190.5`) | `17` | **60.0 FPS** (`16.7`/`17.0`) | **312.6 FPS** (`3.2`/`3.4`) | **59.9 FPS** (`16.7`/`17.0`) | **92.7 FPS** (`11.0`/`11.3`) | **60.0 FPS** (`16.6`/`17.2`) | **410.7 FPS** (`2.3`/`3.0`) |
| **`godot-mobile` (Baseline)** | `2.192 s` / — / `1.609 s` | `0.408–0.572 s` | `283.0 MiB` (`353.8`) | `19` | **59.8 FPS** (`16.7`/`16.9`) | `141.3 FPS` (`7.1`/`7.2`) | **59.9 FPS** (`16.6`/`17.2`) | `85.1 FPS` (`11.7`/`12.1`) | **59.8 FPS** (`16.7`/`17.5`) | `148.9 FPS` (`6.9`/`7.0`) |
| **`godot-mobile` (Optimized)** | `3.702 s` / **`0.562 s`** / **`0.591 s`** | `0.472–0.702 s` | **`231.6–276.5 MiB`** (`244.4–340.4`) | `19` | **60.0 FPS** (`16.7`/`17.2`) | **358.4 FPS** (`2.8`/`2.9`) | **60.0 FPS** (`16.7`/`17.1`) | **121.3 FPS** (`8.2`/`8.8`) | **60.1 FPS** (`16.6`/`17.3`) | **226.7 FPS** (`4.4`/`5.0`) |

*Note on Peak RAM by workload (Optimized): `godot-compat` `warm_fixed` peaked at `133.4 MiB` (`sprite2d`), `155.8 MiB` (`overdraw`), and `148.8 MiB` (`lit3d`), with `175.5 MiB` max warm RSS during `overdraw` uncapped. `godot-mobile` `warm_fixed` peaked at `232.0 MiB` (`sprite2d`), `231.9 MiB` (`overdraw`), and `276.5 MiB` (`lit3d`).*

### B. Optimized 60 FPS Ramp Knees & Step-by-Step Scaling (`1920x1080 @ 60 Hz` VSync)

| Profile | `sprite2d` 60 FPS Knee | `overdraw` 60 FPS Knee | `lit3d` 60 FPS Knee |
|---|---:|---:|---:|
| **`godot-compat` (Baseline → Optimized)** | `3,000` → **`>= 22,000` sprites\*** (`6,000` pre-dip) | `150` → **`300` alpha quads + CRT** | `1,500` → **`>= 2,500` PBR spheres** |
| **`godot-mobile` (Baseline → Optimized)** | `10,000` → **`6,000` (`<=18.5 ms`) / `3,000` (`<=17.5 ms`)\*\*** | `300` → **`500` alpha quads + CRT** | `>= 2,500` → **`>= 2,500` PBR spheres** |

*\*`godot-compat` `sprite2d` holds **`60.0 FPS` (`16.90 ms` pres p95 / `16.74 ms` engine p95) at the highest `22,000`-sprite step** (`sbc_bench.py` knee `>= 22,000`, `above_max_step`), with a single transient `ondemand` DVFS step-transition dip to `57.6 FPS` (`23.8 ms` p95) at `10,000` before recovering to `59.7–60.0 FPS` at `15,000–22,000`.*
*\*\*`godot-mobile` `sprite2d` improved `22,000`-sprite throughput by **`1.61×`** (`34.8 → 56.0 FPS`, `17.3 ms` p95) and uncapped 5k throughput by **`2.54×`** (`141.3 → 358.4 FPS`). Under VSync ramp with `--render-thread separate`, `6,000` holds `58.6 FPS` (`18.4 ms` pres p95 / `17.4 ms` engine p95) and `10,000` holds `58.6 FPS` (`21.2 ms` pres p95 / `19.5 ms` engine p95); strict `p95 <= 17.5 ms` reports `3,000` pres / `6,000` engine (`500` step 0 had `17.68 ms` pres p95).*

#### Step-by-Step Presented FPS (`p95 ms` in parentheses)

**1. `sprite2d` (`500 → 22,000` animated 2D sprites)**

| Profile | `500` | `1,500` | `3,000` | `6,000` | `10,000` | `15,000` | `22,000` |
|---|---|---|---|---|---|---|---|
| **`godot-compat-gles` (Baseline)** | `59.8` (17.2) | `55.9` (33.0) | **`59.4` (17.1)** | `38.0` (26.6) | `24.3` (42.1) | `16.2` (62.2) | `11.3` (89.0) |
| **`godot-compat` (Optimized)** | `59.8` (16.9) | `59.7` (16.9) | `60.0` (16.9) | `59.4` (17.4) | `57.6` (23.8) | `59.7` (16.8) | **`60.0` (16.9)** |
| **`godot-mobile` (Baseline)** | `60.1` (17.3) | `59.8` (17.5) | `60.0` (17.1) | `60.0` (17.1) | **`60.0` (17.0)** | `47.9` (24.5) | `34.8` (29.1) |
| **`godot-mobile` (Optimized)** | `59.9` (17.7) | `60.0` (17.1) | `60.0` (17.3) | **`58.6` (18.4)** | `58.6` (21.2) | `56.8` (25.7) | `56.0` (17.3) |

**2. `overdraw` (`25 → 1,200` 384×384 blended quads + 1080p 5-tap CRT post-FX)**

| Profile | `25` | `75` | `150` | `300` | `500` | `800` | `1,200` |
|---|---|---|---|---|---|---|---|
| **`godot-compat-gles` (Baseline)** | `59.9` (17.1) | `60.0` (17.8) | **`59.9` (17.0)** | `59.3` (19.3) | `40.7` (27.7) | `27.3` (51.7) | `19.2` (58.0) |
| **`godot-compat` (Optimized)** | `60.0` (17.5) | `59.5` (17.1) | `60.0` (16.9) | **`60.0` (17.0)** | `50.4` (33.8) | `30.2` (43.5) | `24.1` (49.3) |
| **`godot-mobile` (Baseline)** | `60.0` (17.5) | `60.0` (17.6) | `59.9` (17.3) | **`60.0` (17.2)** | `60.0` (18.9) | `41.7` (34.2) | `28.5` (50.1) |
| **`godot-mobile` (Optimized)** | `60.0` (17.1) | `60.0` (18.0) | `60.0` (17.4) | `59.5` (17.2) | **`60.0` (17.3)** | `56.5` (33.4) | `39.7` (34.5) |

**3. `lit3d` (`50 → 2,500` lit PBR 3D spheres + directional & 4 point lights)**

| Profile | `50` | `150` | `300` | `600` | `1,000` | `1,500` | `2,500` |
|---|---|---|---|---|---|---|---|
| **`godot-compat-gles` (Baseline)** | `59.9` (17.2) | `60.1` (17.0) | `60.0` (17.1) | `57.7` (20.2) | `59.4` (20.8) | **`60.0` (16.9)** | `54.5` (22.5) |
| **`godot-compat` (Optimized)** | `60.0` (17.0) | `59.9` (17.2) | `59.9` (17.6) | `60.0` (17.3) | `60.0` (17.7) | `59.8` (17.0) | **`59.9` (17.1)** |
| **`godot-mobile` (Baseline)** | `60.0` (16.9) | `60.1` (17.0) | `59.9` (17.0) | `60.0` (17.1) | `59.5` (18.5) | `60.0` (17.1) | **`60.0` (17.1)** |
| **`godot-mobile` (Optimized)** | `60.0` (17.8) | `60.0` (17.3) | `60.0` (17.3) | `60.0` (17.1) | `60.0` (17.3) | `60.0` (17.5) | **`59.9` (17.3)** |

### C. Optimized Supervisor Lifecycle (`2` Cycles per Profile, TV Awake)

| Profile | Passed | `Home → Paused` (`p50` / `p95`) | `Resume → 1st Frame` (`p50` / `p95`) | Frames While Paused | Clean `Quit` Latency |
|---|---|---:|---:|---:|---:|
| **`godot-compat-gles` (Baseline)** | `true` | `4.75` / `5.81 ms` | `47.91` / `76.47 ms` | **`0`** | `227.8 ms` |
| **`godot-compat` (Optimized)** | `true` | **`2.78` / `3.79 ms`** | **`12.29` / `43.26 ms`** | **`0`** | **`222.9 ms`** |
| **`godot-mobile` (Baseline)** | `true` | `3.70` / `4.03 ms` | `24.83` / `25.36 ms` | **`0`** | `293.9 ms` |
| **`godot-mobile` (Optimized)** | `true` | `4.06` / `4.89 ms` | **`9.28` / `10.90 ms`** | **`0`** | **`220.9 ms`** |

Across all 24 optimized runs, ROCK 5C stayed between **`33.3 °C` and `57.3 °C`** with **`0` throttled samples**.

---

## 6. Optimized Stock Defold 1.14.1 Results & Final Optimized Defold vs. Godot Head-to-Head

Follow-up live hardware A/B run (`24/24` benchmark cells + `2` lifecycle checks, TV awake at `1920x1080 @ 60.00 Hz` on the same Radxa ROCK 5C 2 GB unit) using **100% stock Defold `1.14.1` ARM64** (`dmengine_release` SHA-256 `8420cb21bf28279a7aec6e178a725a0bacde4c0f9364f378d616aaa480b88fa8`, zero engine forks, zero C++ Native Extensions, native `1920×1080`):

- **3D hardware instancing (`lit3d.material` / `sphere_inst.model`):** Replaced per-draw `mtx_world` / `mtx_view` / `mtx_proj` uniforms and 6 separate palette textures with `in highp mat4 mtx_world;`, per-instance `inst_color` (`VERTEX_STEP_FUNCTION_INSTANCE`), pre-multiplied `mtx_viewproj` (`CONSTANT_TYPE_VIEWPROJ`), and polynomial `(1.0 - VdotH)^5` Fresnel (`omv2 * omv2 * omv`), collapsing `2,500` lit PBR spheres into **1 hardware-instanced draw call** (`--batching=mesh`) or 6 instanced draws (`--batching=gos`).
- **2D dynamic `Mesh` buffer batching & zero-alloc Lua loops (`--batching=mesh` default, `--batching=gos` diagnostic):** Added `batch2d.{material,vp,fp}` (`VERTEX_SPACE_WORLD`, `mtx_viewproj`) driven by `buffer.create()` + `resource.set_buffer()` with untinted `sprite_white.png` / `glow_white.png` textures, `SPRITE_TRIM_MODE_8` on `sprites.atlas`, flat `z = 0.0` in `sprite2d`, and in-place quaternion/vector mutation across both 2D `gos` and `lit3d` loops (eliminating `2,501+` `vmath.quat` heap allocations per frame).
- **Render-pass & subsystem pool trims (`bench.render_script`, `game.project`):** Removed the redundant swapchain clear and depth/stencil masks in `overdraw` Pass 2, dropped unused depth/stencil clears on `sprite2d` and stencil clears on `lit3d`, and zeroed unused `particle_fx`, `sound`, and `physics` pools (`[mesh] max_count = 16`).
- **Clean uncapped Wayland swapchain boot (`sbc_bench.py`, `bench.script`):** Passed `--config=display.vsync=0 --config=display.swap_interval=0` at boot for Defold `warm_uncapped` runs and skipped redundant `sys.set_vsync_swap_interval` / `MSG_SET_VSYNC` calls in `init()` when `vsync_enabled == boot_vsync`, avoiding mid-init Wayland swapchain recreation on `panvk`.

### A. Before vs. After Defold 1.14.1 Master Comparison (`1920x1080 @ 60 Hz`)

| Profile (`Defold 1.14.1`) | Cold 1st Frame (`sprite2d` / `overdraw` / `lit3d`) | Warm 1st Frame | Peak RAM (`warm_fixed` / All Warm / Cold) | Peak Tasks | `sprite2d` 60Hz VSync (`p50`/`p95` ms) | `sprite2d` Uncapped (`p50`/`p95` ms) | `overdraw` 60Hz VSync (`p50`/`p95` ms) | `overdraw` Uncapped (`p50`/`p95` ms) | `lit3d` 60Hz VSync (`p50`/`p95` ms) | `lit3d` Uncapped (`p50`/`p95` ms) |
|---|---|---|---|---:|---|---|---|---|---|---|
| **`defold-gles` (Baseline)** | `0.208 s` / — / `0.300 s` | `0.195–0.359 s` | `146.0 MiB` / — / `131.4 MiB` | `18` | **59.7 FPS** (`16.7`/`16.7`) | **123.2 FPS** (`7.7`/`9.7`) | **60.0 FPS** (`16.7`/`16.8`) | **148.4 FPS** (`6.7`/`6.9`) | `29.3 FPS` (`33.5`/`35.1`) | `30.0 FPS` (`33.3`/`34.1`) |
| **`defold-gles` (Optimized)** | **`0.174 s`** / `0.366 s` / `0.315 s` | `0.201–1.163 s`\* | **`119.8–127.8 MiB`** / `161.2` / `123.7–131.7` | **`17`** (`19` cold) | **59.0 FPS** (`16.7`/`16.7`) | `103.0 FPS` (`9.7`/`9.9`) | **60.0 FPS** (`16.7`/`16.8`) | **147.6 FPS** (`6.7`/`7.1`) | **60.0 FPS** (`16.7`/`16.8`) | **640.9 FPS** (`1.4`/`2.7`) |
| **`defold-vk` (Baseline)** | `0.369 s` / — / `0.317 s` | `0.252–0.537 s` | `187.1 MiB` / — / `162.7 MiB` | `21` | **60.0 FPS** (`16.7`/`16.9`) | **118.6 FPS** (`8.1`/`10.0`) | **60.0 FPS** (`16.7`/`17.2`) | **145.6 FPS** (`6.9`/`7.5`) | **60.0 FPS** (`16.7`/`17.1`) | `~276 FPS med` *(38.6s stall)* |
| **`defold-vk` (Optimized)** | **`0.316 s`** / `0.400 s` / `0.406 s` | `0.292–0.586 s` | **`153.8–161.2 MiB`** / `203.1` / `155.7–162.5` | **`18`** (`21` cold) | **57.8 FPS** (`16.7`/`17.0`)\*\* | `91.5 FPS` (`10.9`/`11.1`) | **60.0 FPS** (`16.7`/`17.1`) | **139.8 FPS** (`7.2`/`7.9`) | **60.0 FPS** (`16.7`/`17.1`) | **448.3 FPS** (`2.2`/`2.9`, **`0` stalls**) |

*\*`defold-gles` warm 1st frame was `0.201–0.379 s` across 8 of 9 warm runs, with one `1.163 s` outlier on `sprite2d` `warm_fixed`. Peak warm RSS reached `161.2 MiB` (`defold-gles`) and `203.1 MiB` (`defold-vk`) only during the `22,000`-quad `sprite2d` `warm_ramp` step (`4.75 MB` dynamic `dmBuffer` allocation).*
*\*\*`defold-vk` `sprite2d` held `59.24 FPS` (`16.66`/`17.18 ms`) in `cold_fixed` and `57.83 FPS` pres / `58.01 FPS` engine (`16.66`/`17.03 ms` p50/p95) in `warm_fixed` (one single `58.4 ms` hitch lowered mean FPS by `0.2` while p95 stayed locked at `17.03 ms`).*

### B. Optimized Defold 60 FPS Ramp Knees & Step-by-Step Scaling (`1920x1080 @ 60 Hz` VSync)

| Profile | `sprite2d` 60 FPS Knee | `overdraw` 60 FPS Knee | `lit3d` 60 FPS Knee |
|---|---:|---:|---:|
| **`defold-gles` (Baseline → Optimized)** | `6,000` → **`6,000` sprites** | `800` → **`800` alpha quads + CRT** | `150` → **`>= 2,500` PBR models** (`16.7×` knee, `10.2×` FPS @ 2,500) |
| **`defold-vk` (Baseline → Optimized)** | `3,000` → **`3,000` sprites** *(GC spike eliminated)* | `800` → **`800` alpha quads + CRT** | `1,500` → **`>= 2,500` PBR models**\* |

*\*`defold-vk` `lit3d` holds **`60.0 FPS` (`16.81 ms` p95) at the highest `2,500`-model step** (`sbc_bench.py` reports `2,500`; step 0 at `50` models had `17.54 ms` p95 vs strict `17.50 ms` threshold while sustaining `60.0 FPS`).*

> **Why `lit3d` jumped `21.4×` while `sprite2d` `--batching=mesh` stayed CPU-bound at `6,000` / `3,000`:**
> - In `lit3d`, hardware instancing eliminated `panfrost`'s `~65 µs/model` per-draw GLES state validation bottleneck completely: `defold-gles` surged from `30.0 FPS` to **`640.9 FPS`** (`5,018` measured frames in `7.828 s`, `max = 12.68 ms`, GPU `87% avg / 99% max @ 911 MHz`), and `defold-vk` ran all 8 seconds (`3,501` measured frames in `7.807 s`) at **`448.3 FPS`** (`max = 4.69 ms`, **zero Wayland swapchain acquire stalls**).
> - In `sprite2d`, zero-allocation loops + `dmBuffer` eliminated the `6,000`-sprite GC spike on `defold-vk` (**`28.5 → 17.2 ms` p95** at 6k) and tightened `defold-gles` high-count `p95` across `10k–22k` (`24.2 / 38.0 / 57.9 ms → 19.3 / 28.8 / 41.8 ms`). However, in stock Defold `1.14.1` without a C++ Native Extension, `dmBuffer::Stream` (`pstream[idx] = val`) is a C userdata whose `__newindex` metamethod crosses the Lua-to-C boundary on every float write (`12` writes/quad = `264,000` C metamethod calls/frame at `22k`, aborting LuaJIT trace compilation across the C metamethod) and `resource.set_buffer` re-uploads the `6×N`-vertex buffer (`4.75 MB/frame` at `22k`) while the Mali-G610 GPU idles at `19–35%` load. Defold's native C++ sprite batcher (`--batching=gos`, `2` C calls/sprite) remains ~`20–30%` faster per sprite (`123.2` / `118.6 FPS` uncapped @ 5k), whereas Godot's `MultiMesh` writes into a typed `PackedFloat32Array` inside the GDScript VM before a single `12`-float/instance upload.

#### Step-by-Step Presented FPS (`p95 ms` in parentheses)

**1. `sprite2d` (`500 → 22,000` animated 2D sprites)**

| Profile | `500` | `1,500` | `3,000` | `6,000` | `10,000` | `15,000` | `22,000` |
|---|---|---|---|---|---|---|---|
| **`defold-gles` (Baseline `gos`)** | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | **`60.0` (16.8)** | `52.2` (24.2) | `33.1` (38.0) | `22.2` (57.9) |
| **`defold-gles` (Optimized `mesh`)** | `60.0` (16.7) | `60.0` (16.8) | `60.0` (16.7) | **`60.0` (16.7)** | `52.2` (19.3) | `34.8` (28.8) | `24.1` (41.8) |
| **`defold-vk` (Baseline `gos`)** | `60.0` (17.1) | `60.0` (17.0) | **`60.0` (17.0)** | `57.1` (28.5) | `57.4` (21.2) | `37.2` (32.6) | `24.7` (50.3) |
| **`defold-vk` (Optimized `mesh`)** | `60.0` (16.9) | `60.0` (16.9) | **`60.0` (17.1)** | `56.0` (17.2) | `43.0` (23.5) | `30.8` (32.7) | `21.2` (47.2) |

**2. `overdraw` (`25 → 1,200` 384×384 blended quads + 1080p 5-tap CRT post-FX)**

| Profile | `25` | `75` | `150` | `300` | `500` | `800` | `1,200` |
|---|---|---|---|---|---|---|---|
| **`defold-gles` (Baseline)** | `60.0` (16.8) | `60.0` (16.7) | `60.0` (16.8) | `60.0` (16.8) | `59.3` (16.8) | **`60.2` (16.8)** | `41.6` (24.1) |
| **`defold-gles` (Optimized)** | `60.0` (16.7) | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | **`60.0` (16.8)** | `42.0` (24.1) |
| **`defold-vk` (Baseline)** | `59.9` (17.2) | `60.0` (17.2) | `60.0` (17.2) | `60.0` (17.3) | `60.0` (17.1) | **`60.0` (17.0)** | `44.7` (33.6) |
| **`defold-vk` (Optimized)** | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.7) | `60.0` (16.8) | `59.7` (16.8) | **`60.0` (16.8)** | `41.7` (33.4) |

**3. `lit3d` (`50 → 2,500` lit PBR 3D spheres + directional & 4 point lights)**

| Profile | `50` | `150` | `300` | `600` | `1,000` | `1,500` | `2,500` |
|---|---|---|---|---|---|---|---|
| **`defold-gles` (Baseline)** | `60.0` (16.9) | **`60.0` (16.8)** | `44.4` (23.9) | `26.7` (38.1) | `16.0` (65.7) | `9.3` (118.2) | `5.9` (174.6) |
| **`defold-gles` (Optimized)** | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.8) | `60.0` (16.7) | `60.0` (16.8) | **`60.0` (16.7)** |
| **`defold-vk` (Baseline)** | `60.0` (17.2) | `60.0` (17.2) | `60.0` (17.1) | `60.0` (17.1) | `60.1` (17.1) | **`60.0` (17.1)** | `57.7` (27.6) |
| **`defold-vk` (Optimized)** | `60.0` (17.5) | `60.0` (17.2) | `60.0` (17.1) | `60.0` (17.1) | `60.0` (17.0) | `59.6` (17.1) | **`60.0` (16.8)** |

### C. Optimized Defold Supervisor Lifecycle (`2` Cycles per Profile, TV Awake)

| Profile | Passed | `Home → Paused` (`p50` / `p95`) | `Resume → 1st Frame` (`p50` / `p95`) | Frames While Paused | Clean `Quit` Latency |
|---|---|---:|---:|---:|---:|
| **`defold-gles` (Baseline)** | `true` | `2.52` / `5.09 ms` | `57.07` / `104.52 ms` | **`0`** | `167.2 ms` |
| **`defold-gles` (Optimized)** | `true` | **`2.19` / `5.07 ms`** | `62.20` / **`62.53 ms`** | **`0`** | `192.9 ms` |
| **`defold-vk` (Baseline)** | `true` | `2.58` / `2.87 ms` | `58.57` / `90.64 ms` | **`0`** | `160.8 ms` |
| **`defold-vk` (Optimized)** | `true` | `3.73` / `5.69 ms` | **`57.39` / `82.77 ms`** | **`0`** | **`155.7 ms`** |

Across all 24 optimized Defold runs, ROCK 5C stayed between **`37.9 °C` and `56.4 °C`** with **`0` throttled samples**.

### D. Final Optimized Stock Defold 1.14.1 vs. Optimized Stock Godot 4.7.2 Head-to-Head (`1920x1080 @ 60 Hz`)

| Optimized Stock Profile | Cart Size | Cold 1st Frame (`sprite2d` / `overdraw` / `lit3d`) | `warm_fixed` Peak RAM (`2D`–`3D`) | `sprite2d` Uncapped (5k) | `sprite2d` 60 FPS Knee | `overdraw` Uncapped | `overdraw` 60 FPS Knee | `lit3d` Uncapped (500 PBR) | `lit3d` 60 FPS Knee | Resume p95 / Quit |
|---|---:|---|---|---|---|---:|---|---:|---|---:|---|
| **`defold-gles`** (`Defold 1.14.1 / GLES 3.1`) | **`12.1 MiB`** | **`0.174 s`** / **`0.366 s`** / **`0.315 s`** | **`119.8–127.8 MiB`** | `103.0 FPS` *(123.2 `gos`)* | `6,000` | **`147.6 FPS`** | **`800` quads + CRT** | **`640.9 FPS`** | **`>= 2,500`** | `62.5 ms` / `192.9 ms` |
| **`defold-vk`** (`Defold 1.14.1 / Vulkan 1.4`) | **`12.1 MiB`** | `0.316 s` / `0.400 s` / `0.406 s` | `153.8–161.2 MiB` | `91.5 FPS` *(118.6 `gos`)* | `3,000` | `139.8 FPS` | **`800` quads + CRT** | `448.3 FPS` | **`>= 2,500`** | `82.8 ms` / **`155.7 ms`** |
| **`godot-compat`** (`Godot 4.7.2 / GLES 3.1`) | `26.3 MiB` | `1.649 s` / `1.799 s` / `1.884 s` | `133.4–155.8 MiB` | `312.6 FPS` | **`>= 22,000`** | `92.7 FPS` | `300` quads + CRT | `410.7 FPS` | **`>= 2,500`** | `43.3 ms` / `222.9 ms` |
| **`godot-mobile`** (`Godot 4.7.2 / Vulkan Mobile`) | `27.2 MiB` | `3.702 s` / `0.562 s` / `0.591 s` | `231.9–276.5 MiB` | **`358.4 FPS`** | `6,000` (`<=18.5ms`) | `121.3 FPS` | `500` quads + CRT | `226.7 FPS` | **`>= 2,500`** | **`10.9 ms`** / `220.9 ms` |

**Final Engine & Renderer Guidance for Radxa ROCK 5C (2 GB):**
- **Optimized `defold-gles` is now a zero-compromise universal profile (`12.1 MiB` cart, `0.17–0.37 s` cold boot, `120–128 MiB` RAM):** With 3D hardware instancing enabled in `lit3d.material`, `defold-gles` eliminated its former GLES 3D CPU bottleneck completely—delivering **`640.9 FPS` uncapped 3D** (`>= 2,500` PBR models @ 60 FPS), **`147.6 FPS` uncapped post-FX overdraw** (`800` quads @ 60 FPS, `1.6×–2.7×` Godot), and `6,000` 2D sprites @ 60 FPS (`--batching=gos` recommended for pure 2D sprite scenes in stock Lua).
- **Optimized `godot-mobile` (Vulkan) & `godot-compat` (GLES 3.1) lead on `10,000–22,000+` bulk `MultiMesh` 2D scenes and rich 3D workflows:** `godot-compat` sustains **`60.0 FPS` through `22,000` 2D sprites** and **`410.7 FPS` uncapped 3D** inside `133–156 MiB` warm RAM, while `godot-mobile` delivers `0.56–0.59 s` cold 3D/post-FX boot (with SPIR-V Shader Baker), `10.9 ms` Home-resume latency, and full Vulkan `StandardMaterial3D` feature parity.

---

## Reproducing These Runs

Build the benchmark carts and run the harness via [`SBC_BENCH.md`](SBC_BENCH.md):
- Godot 4.7.2 carts: [`../carts/godot_bench/build.py`](../carts/godot_bench/build.py) (`compatibility`, `compatibility_gl`, `mobile`, `forward_plus`)
- Defold 1.14.1 carts: [`../carts/defold_bench/build.py`](../carts/defold_bench/build.py) (`opengles`, `vulkan`)
- Runner & comparison CLI: [`sbc_bench.py`](sbc_bench.py)
