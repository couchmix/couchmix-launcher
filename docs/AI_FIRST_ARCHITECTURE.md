# Couchmix AI-First Console: Design Goals & Architecture

> [!NOTE]
> This document summarizes the product pivot for branch `t3/ai-first-game-sharing`: stripping Couchmix down to a focused, AI-first living-room game console built on **Godot 4.7**, a **localhost T3 Code server**, a **Couchmix-owned TV + Phone Companion UI**, and a **share/remix game catalog**.

---

## 1. Product Vision & Design Goals

**One-liner:** Turn a Raspberry Pi 5 / Radxa ROCK 5C into a TV console where anyone on the couch can link their AI account once, conjure or remix real 2D & 3D controller games right from the TV using **dynamic AI-generated option menus** (no phone or typing needed), play them immediately with up to 4 controllers, and share the best ones with other Couchmix owners.

### Core Design Goals
1. **Best-in-class TV console games (not toy web demos):** Native 2D & 3D rendering, real physics, 4-player split-screen/co-op, rumble, low-latency audio, and 60 fps Wayland presentation on Pi 5 / ROCK 5C via **Godot 4.7**.
2. **100% Controller-Native Creation & Remixing (Zero Phone Needed):** Never force prompt typing or pull people onto their phones mid-session. Fast remote models (e.g., **Claude Haiku**, **Codex Luna (`gpt-6-luna`)**, or OpenRouter fast models) dynamically generate living-room option cards (*Style → Look & World → Gameplay Twists → Playable Pitches*), while **Mix It Up** inspects any game's actual scripts and proposes tailored remix categories (*Arena & Hazards*, *Characters & Moves*, *Physics*, *Visuals*, *Tune & Fix*). Everyone on the couch picks together on the TV.
3. **Remix > Blank Page:** Every shared game is **source-included** and one button away from *"Mix it up"*, dramatically raising the hit rate of genuinely fun games.
4. **BYO AI via T3 server, zero T3 UX leakage:** Fast remote LLM calls drive the ~1s menu options; the local `127.0.0.1` T3 Code server executes the coding agent (Claude Code, Codex, OpenCode) only when the user hits **Build & Play** or **Build Remix**. **Couchmix owns 100% of the TV UI.**
5. **Unbreakable console safety:** Untrusted AI-generated and community-shared games can never brick the console, steal credentials, or freeze the TV. Bubblewrap, zero-network-by-default, `MemoryMax`, and Home-button recovery remain hard guarantees.
6. **Radical simplicity:** Remove all non-Godot runtimes, ROM emulators, PC streaming, and third-party storefronts. Every line in the repo serves *Play, Create, Mix It Up, Share*.

### Explicit Non-Goals
- No retro emulation (Libretro), PortMaster, itch.io, GOG, RetroAchievements, TIC-80, LÖVE, Ruffle, HTML5/WPE WebKit, or Moonlight PC streaming.
- No arbitrary compiled ARM64 binaries from third-party/community games.
- No exposing raw T3 Code terminals, git UIs, or shells on the LAN.
- No mandatory Couchmix-hosted AI subscription required to create games (BYO account first; optional hosted credits can come much later).

---

## 2. High-Level System Architecture

```mermaid
flowchart LR
    subgraph LivingRoom["Living Room"]
        Phone["Phone Browser (QR Companion)"]
        TV["TV (Qt Quick Launcher + Godot 4.7)"]
        Pads["1-4 Bluetooth / USB Controllers"]
    end

    subgraph Box["Couchmix Console (Pi 5 / ROCK 5C)"]
        Companion["Couchmix Companion HTTP Server (LAN, session-token)"]
        Launcher["Couchmix Launcher (Qt Quick)"]
        Supervisor["Couchmix Supervisor (Unix Socket)"]
        Runner["Sandboxed Runner (bwrap + couchmix-godot + godot4-template)"]
        T3["T3 Code Server (127.0.0.1 only, couchmix-studio user)"]
        CLIs["Claude Code / Codex CLI (sandboxed workspace)"]
        Toybox["Console Toybox (pre-imported CC0 2D/3D/SFX/SDK, RO)"]
    end

    subgraph Cloud["External Services"]
        LLM["Anthropic / OpenAI APIs"]
        Catalog["Couchmix Game Catalog (Publish, Popular, Remix)"]
    end

    Phone -->|"QR Token Auth, Prompts, Voice, Tweaks"| Companion
    Pads --> Launcher
    Pads --> Runner
    Launcher <-->|"JSON IPC"| Supervisor
    Companion <-->|"Control & Live Status"| Supervisor
    Companion <-->|"Local RPC (127.0.0.1)"| T3
    T3 --> CLIs
    CLIs -->|"HTTPS (user creds)"| LLM
    CLIs -->|"Pack + Self-Test"| Supervisor
    Supervisor --> Runner
    Toybox -.->|"RO mount"| Runner
    Runner --> TV
    Launcher --> TV
    Supervisor <-->|"Download / Publish .cmx"| Catalog
```

---

## 3. Core Subsystems

### 3.1 Runtime: Godot 4.7 Only (`couchmix-godot`)
- **Single console-owned engine binary:** Keep `/usr/lib/couchmix/runtimes/bin/godot4-template` (currently pinned to Godot 4.7.2 in [pin.json](../console/carts/godot/pin.json)) invoked by [couchmix_godot.c](../console/runner/runtimes/couchmix_godot.c) inside [jail.py](../console/runner/jail.py).
- **Zero on-box compilation or Godot Editor:** GDScript is parsed at launch in milliseconds. Extend `couchmix-godot` so a `.cmx` cart can carry a plain Godot source archive (`.zip` / directory with `project.godot`, `.gd` scripts, minimal `main.tscn`, optional runtime-loaded assets) in addition to `.pck`.
  - **Why:** Packing a game on ROCK 5C / Pi 5 is just a ~50 ms ZIP operation (no heavy Godot Editor binary or headless `--export-pack` step), downloads stay KB–MB, and every shared game is 100% readable and remixable by any user's AI agent.
- **Renderer presets (from [ROCK5C_BENCHMARK.md](../console/bench/ROCK5C_BENCHMARK.md)):** Default to **`mobile` (Vulkan)** on ROCK 5C (`~240–340 MiB` RAM, 60 fps @ 2,500 PBR spheres / 10,000 sprites), with **`compatibility` (GLES 3.1)** (`~160–190 MiB`) as the low-RAM / universal Pi 5 fallback; avoid `forward_plus` on 2 GB boards (`537 MiB` peak before assets).
- **Code-first GDScript conventions:** Starter templates use a tiny static `main.tscn` root and construct scenes, cameras, physics bodies, lighting, and UI purely in `.gd`. This avoids `.tscn` / `uid://` corruption from LLMs.
- **Automated AI Self-Test Loop:**
  - Give the agent a single local verification tool (`couchmix-verify`) that boots the cart inside the real bubblewrap jail, injects scripted pad inputs via [virtualpad.py](../console/input/virtualpad.py), checks for GDScript errors/crashes/FPS, and captures screenshots for visual inspection before declaring a build ready for the TV.

### 3.2 3D Meshes, Rigging & Animation Pipeline (Zero Blender On-Box)
Never ship Blender or local 3D generation models on the Pi 5 / ROCK 5C. Instead, cover 2D & 3D visuals through a **3-tier pipeline**:
1. **Tier 1 (Day 1 — Pre-Rigged Console Toybox, mounted read-only):**
   - Bundle a curated CC0 stylized library (Kenney / Quaternius / KayKit low-poly 3D kits, 2D sprites/tiles, fonts, shaders, and synthesized/CC0 SFX) **pre-imported into the OS image**, plus a tiny `CouchmixSDK` autoload (4-player joypad `0..3`, screen shake/juice, safe-area HUD, save hooks).
   - **Standardized skeleton + shared `AnimationLibrary`:** Every Toybox character shares a common `Skeleton3D` humanoid bone layout so one shared animation set (`idle`, `run`, `jump`, `slash`, `punch`, `dodge`, `dance`, `hit`, `die`, `drive`) works across every character automatically.
   - **Socket kitbashing (`BoneAttachment3D`):** Weapons, hats, shields, and props attach to standard sockets (`hand_r`, `head`, `back`), while GDScript swaps materials/colors/shaders on the fly.
   - The AI agent receives a concise Toybox manifest + Godot 4.7 cheat sheet so generated games immediately look cohesive and feel tuned for controllers.
2. **Tier 2 (Day 1 — Procedural 3D & Procedural Animation in GDScript):**
   - For custom arenas, vehicles, bosses, and stylized party games (*Gang Beasts*, *Crossy Road*, *Rocket League*, *Katamari*), the AI generates procedural meshes (`ArrayMesh`, `SurfaceTool`, primitives, noise terrain) and snappy procedural motion (`Tween` arcs, squash-and-stretch, spring/ragdoll limbs, recoil, hit-stop, `GPUParticles3D`).
3. **Tier 3 (Optional Upgrade — Off-Box 3D Mesh + Auto-Rigging → `.glb`):**
   - For bespoke 3D models outside the Toybox, call an off-box Image → 3D mesh → Auto-Rig/Skin → Low-poly decimate service (cloud API or a user's own home GPU host) that drops a ready-to-play rigged `.glb` into the cart's `assets/`.
   - Godot 4's built-in **`GLTFDocument`** loads rigged `.glb` meshes, PBR textures, `Skeleton3D`, and `AnimationPlayer` directly at runtime — still **zero Blender and zero Godot Editor on the console**.

### 3.3 Remove `couchmix-1` Completely (Zero Native Cart Support)
With Godot as the sole runtime, **`couchmix-1` (arbitrary native ARM64 ELF execution) is completely unnecessary** and should be deleted too.

- **What gets eliminated:** ELF header / 16 KiB `PT_LOAD` alignment checks, `check_shared_lib` / `check_bundled_libs`, `/app/lib/*.so*` mounting, arbitrary `exec`/`env` parsing in [manifest.py](../console/runner/manifest.py), and every `if man.is_builtin_runtime:` branch across `jail.py`, `validate.py`, `run.py`, and `store.py`.
- **How fast jail/supervisor tests stay fast without `couchmix-1`:**
  - In production, `couchmix-godot` runs `/usr/lib/couchmix/runtimes/bin/godot4-template`.
  - In fast unit/CI tests (`test_runner.py`, `test_library_supervisor.py`, `test_boot.py`, `test_soak.py`), the test harness swaps in a **tiny stub `godot4-template` binary** inside the test runtime directory that reads the payload to simulate `probe`, `hang`, `crash`, `memhog`, and `savecart` deterministically in milliseconds — testing the **exact** production `couchmix-godot` path with zero native-cart code left anywhere.
  - Real end-to-end Wayland/GPU/audio/4-pad checks continue to run against the real `godot4-template` (like [test_godot_runtime.py](../console/tests/test_godot_runtime.py)).

### 3.4 Local T3 Code Server + Sandboxed Studio Service
- **Loopback only:** Run `t3` server bound strictly to `127.0.0.1` inside a dedicated unprivileged `couchmix-studio` user and memory-capped systemd slice.
- **2 GB vs. 4–8 GB board RAM discipline:** On 2 GB ROCK 5C boards (`~1,417 MiB` free at idle), **park / idle-stop `couchmix-studio` agent subprocesses when a game launches** (and optionally allow zram swap strictly for the `couchmix-studio` slice, never for games) so running Godot games keep full RAM headroom. On 4 GB / 8 GB boards, T3 + agents can stay warm alongside a live game for instant hot-reload tweaks.
- **Strict workspace isolation (Prompt-Injection Defense):**
  - When a user clicks **Remix** on a stranger's shared game, untrusted `.gd` source enters the agent's context.
  - Each agent run is jailed to `/var/lib/couchmix/studio/workspaces/<project-id>` with access **only** to that project, the read-only Toybox manifest, the `couchmix-verify` / `couchmix-launch` CLI bridge, and outbound HTTPS to the configured AI provider. It can **never** read host SSH keys, Wi-Fi passwords, other users' saves, or Couchmix system services.
- **Pinned version:** Pin a known-good T3 Code server release (or thin internal fork) so upstream WS/RPC protocol shifts never break the Couchmix UI.

### 3.5 Couchmix-Owned UI (100% Controller-Native TV Wizard + One-Time AI Setup)

#### TV Launcher (Qt Quick)
Keep the existing frosted-glass living-room design ([Main.qml](../launcher/qml/Main.qml), `Theme.qml`, `WidePane.qml`, `Ringed.qml`, `QrCode.qml`, `WhosPlaying.qml`, `Pairing.qml`, `Settings.qml`), adding controller-native creation and discovery:
1. **Home Shelves:**
   - **Continue Playing / Library / Couch Co-op** — installed games with per-profile saves.
   - **Create & Popular** — **`Make a game`** as the first card, followed by discoverable community Godot games; select to **Download & Play** or **Mix it up**.
   - **Browse by Genre** — quick genre filtering.
2. **Controller-Native Create Wizard ([StudioCreate.qml](../launcher/qml/StudioCreate.qml)):**
   - **No phone required.** Uses fast remote models (**Claude Haiku `claude-haiku-5-5`**, **Codex Luna `gpt-6-luna`**, or OpenRouter fast models) via [options.py](../console/studio/options.py) (with shuffleable curated fallbacks) to present frosted-glass controller option cards:
     - **Step 1 — Style** (instant 0ms deck + `Y` Shuffle)
     - **Step 2 — Look & World** (AI-generated visual themes for that style)
     - **Step 3 — Gameplay Twists** (AI-generated multi-select mechanics, 1–2 picks)
     - **Step 4 — Playable Pitches** (3 crisp pitches + `X` 1P/2P/4P toggle → **`A` Build & Play**)
   - Once you press **Build & Play**, the local `127.0.0.1` T3 coding agent builds, verifies, installs, and shows live 4-step milestones before launching on the TV.
3. **Controller-Native "Mix It Up" Remix Flow:**
   - Opened from any installed or Popular game's page (**Mix it up**).
   - Inspects the game's actual `manifest.json` + `.gd` scripts (fenced as untrusted source data) and asks the fast model for contextual remix categories (*Arena & Hazards*, *Characters & Moves*, *Physics & Pace*, *Look & Atmosphere*, *Rules & Chaos*, *Tune & Fix*).
   - Pick an area → multi-select 1–3 tailored mutations (stackable across areas) → **`Start` / `A` Build Remix**.
4. **Settings → AI Accounts (One-Time Setup):**
   - Keeps a one-time LAN QR code strictly for linking Claude, OpenAI Codex, or OpenRouter credentials (plus optional `.cmx` LAN file drop). Once linked, all game creation and remixing happens purely on the TV controller.

### 3.6 Sharing & Popular Discovery (Couchmix Catalog)
A tiny self-hosted Python + SQLite service (`catalog/`) storing `catalog.db` (WAL mode) + disk blobs for `.cmx` and `cover.png`. **Creator accounts / identity are deferred for now** — skip login/signup plumbing on the catalog side for v1:
- **Publish gate:** Every uploaded `.cmx` is re-validated server-side via [validate.py](../console/library/validate.py) (`couchmix-godot` only, size-capped, valid `manifest.json` + source `.zip`/`.pck`).
- **Silent anti-spam signing:** Each console generates a silent Ed25519 keypair ([device_key.py](../console/library/device_key.py)) on first boot to sign `POST /v1/games`, `POST /v1/games/:id/session`, and `POST /v1/games/:id/report` for rate-limiting and spam prevention without user accounts.
- **Metadata stored per cart:** `id`, `parent_id` (for remix trees), `title`, `creator_name` (from local profile), `players` (1–4), `prompt_summary`, `cover_url`, `cmx_url` (Range-capable), `sha256`, `godot_version`.
- **Anti-slop ranking:** Rank **Popular / Trending** by real anonymous play signals — **unique consoles**, **meaningful sessions (`>= 30s`)**, **median session duration**, **2+ controller couch sessions**, and **remix count** — rather than raw upload volume or easily gamed likes.
- **Moderation & Safety:** Report endpoint with unique-device auto-hide threshold + `GET /v1/takedowns`, and zero-network-by-default on all downloaded community carts.

---

## 4. Repository Strip-Down Map

| Area | Remove | Keep & Evolve |
|---|---|---|
| **Runtimes** (`console/runner/runtimes/`) | `couchmix_libretro.c`, `libretro_abi.h`, `couchmix_love.c`, `couchmix_moonlight.c`, `couchmix_portmaster.c`, `couchmix_ruffle.c`, `couchmix_tic80.c`, `couchmix_web.c`, `portmaster/` | `couchmix_godot.c` (only entry in [adapters.list](../console/runner/runtimes/adapters.list)), `shim.c`, `jail.py`, `saves.py`, `wayland.py` |
| **Library** (`console/library/`) | `itch.py`, `itch_archive.py`, `itch-*.json`, `gog.py`, `retroachievements.py`, `portmaster.py`, `homebrew_hub.py`, `tic80_surf.py`, `moonlight.py`, `curation.py`, `identify.py` (non-Godot heuristics) | `store.py` (simplified), `fetch.py` (simplified), `validate.py` (Godot-only), `dev_install.py`, `dev_retirement.py`, `lan_drop.py` → Phone Companion, new `catalog.py` + `studio_client.py` |
| **Launcher** (`launcher/`) | `itch_ui.py`, `moonlight_ui.py`, `catalog_ui.py`, `wave34_ui.py`, `Itch*.qml`, `GogBrowse.qml`, `Moonlight*.qml`, `AchievementToast.qml`, `CatalogBrowse.qml` | `Main.qml`, `BrowseShelves.qml`, `GamePage.qml`, `Launching.qml`, `QrCode.qml`, `Settings.qml`, `WhosPlaying.qml`, `Pairing.qml`, `PadTest.qml`, new **Create / AI Link / Popular** screens |
| **Pi / Image** (`console/pi/steps/`, `image/`) | `PKGS_MOONLIGHT`, `PKGS_RUNTIMES`, `PKGS_RUNTIMES_OPTIONAL`, `PKGS_BUILD_ROCK5C`, TIC-80 build, RKMPP/RGA/FFmpeg-rockchip build, Moonlight-Qt build, Ruffle hook | `godot4-template` (promoted from optional to required!), `couchmix-shim.so`, `couchmix-godot`, Toybox pack, `couchmix-studio` + pinned T3 server |
| **Tests** (`console/tests/`, `launcher/tests/`) | `test_itch*`, `test_moonlight*`, `test_ra_gog*`, `test_catalogs*`, `test_wave12*`, `test_wave34*`, `test_defold_bench*`, `test_moonlight_runner*` | Core jail, shim, supervisor, `test_godot_runtime`, `dev_install`, BT/input, profiles, Wi-Fi/settings, plus new Studio/Companion/Catalog tests |

---

## 5. Phased Execution Plan

1. **Phase 1 — Strip Down to Godot-Only Foundation:** Remove `couchmix-1` (native ELF execution), all 7 non-Godot adapters, external stores/emulation/Moonlight, and their Pi/image build steps; migrate the fast supervisor/jail unit tests to a stub `godot4-template` so the stripped console + launcher test suite is 100% green.
2. **Phase 2 — Godot AI-Native Cart + Toybox + Self-Test:** Support source-included Godot `.zip`/dir carts in `couchmix-godot`, build the initial pre-imported 2D/3D CC0 Toybox + `CouchmixSDK` (4-pad/save/HUD), create 3–4 starter templates, and wire `couchmix-verify` (sandboxed boot + `virtualpad` + screenshot check).
3. **Phase 3 — Local T3 Server + Phone Companion:** Package sandboxed `127.0.0.1` T3 server under `couchmix-studio`, build the QR Phone Companion for Claude/Codex/API-key linking + voice/text Create & Remix + live TV tweak loop.
4. **Phase 4 — Publish & Popular Discovery:** Build the lightweight Couchmix Catalog service + TV `Popular / Trending` shelf + one-tap Publish & Remix.

---

## 6. Locked v1 Decisions

- **Single runtime:** `couchmix-godot` (Godot 4.7) only; remove `couchmix-1` native ELF execution and all other adapters/stores/emulation/Moonlight.
- **Zero on-box compilation / Blender:** Source-included GDScript `.zip` carts packed in milliseconds; pre-rigged CC0 Console Toybox with shared `AnimationLibrary` + procedural GDScript 3D/animation on day 1; optional off-box 3D mesh/auto-rig `.glb` loaded at runtime via `GLTFDocument`.
- **2 GB ROCK 5C RAM discipline:** Park `couchmix-studio` during active gameplay on 2 GB SKUs; default to `mobile` (Vulkan) on ROCK 5C with `compatibility` (GLES 3.1) as low-RAM fallback.
- **AI orchestration:** Fast remote models (Claude Haiku `claude-haiku-5-5`, Codex Luna `gpt-6-luna`, or OpenRouter) generate controller-selectable menu options; sandboxed `127.0.0.1` T3 Code server executes full Godot game builds/remixes on the box.
- **Zero-phone creation & remixing:** All game creation (**Make a game**) and editing (**Mix it up**) runs natively in the frosted-glass TV controller UI; LAN QR is reserved for one-time AI account setup in Settings (and optional `.cmx` file drop).
- **Creator identity / accounts:** Deferred for now (no Couchmix account/auth system required in v1; silent Ed25519 device-key signing for catalog anti-spam).

---

## 7. Implementation Status (where the code differs from the plan above)

- **Studio sandbox (3.4):** There is no `couchmix-studio` system user and no system slice yet. The supervisor's studio bridge runs `t3 serve` and every agent it starts inside bubblewrap ([t3_bridge.py](../console/studio/t3_bridge.py)), one server per active workspace, under `systemd-run --user --scope -p MemoryMax=1536M` where available. The jail binds:
  - the system dirs, the t3 and agent CLI binaries, the console source and the Toybox read-only;
  - the studio HOME, the T3 state and **only the active job's workspace** read-write.

  It doesn't see the real home dir, SSH keys, `credentials.json`, saves or other workspaces. Still open:
  - The network is shared, with no egress allowlist.
  - The agent can read the active provider's key from its environment. Publish and pack refuse carts that contain API-key-shaped strings.
  - The T3 state dir exposes other projects' thread history.
  - Builds run as the console user, not a separate `couchmix-studio` uid.
  - `couchmix-launch` isn't implemented.
- **Studio tools:** T3 Code 0.1.11, Claude Code 2.1.332, Codex 0.172.0 and Node.js 26.13.1 are pinned with sha256s in [tools_pin.json](../console/studio/tools_pin.json). `step_studio_tools` installs them read-only under `/usr/lib/couchmix/studio`, linked from `/usr/local/bin`. T3 needs Node only to install and run Google Antigravity. OpenRouter builds need T3's disabled-by-default opencode provider plus the opencode CLI, and neither is set up yet.
- **Google Antigravity (3.4, 3.5):** a third build provider, beside Claude and Codex. T3 installs `agy` itself into its state dir, from Google's manifest with a SHA-512 check, and runs the Google sign-in. Couchmix drives both through T3's WebSocket RPC ([t3_rpc.py](../console/studio/t3_rpc.py), [antigravity.py](../console/studio/antigravity.py)), using short-lived, scoped T3 sessions.
  - **Sign-in:** the phone companion shows the Google link and a box for the code it returns, and the TV can show the link as a QR. A Gemini API key works instead of a Google sign-in, and it also powers the fast option cards (`gemini-3.8-flash`).
  - **Isolation:** other providers' build jails see Antigravity's profile as empty.
  - **Hardware:** checked on the ROCK 5C (4 KiB pages) up to the Google sign-in link. A Raspberry Pi 5 needs its 4 KiB-page kernel (`kernel=kernel8.img`).
  - **Leftover key:** a Gemini key used for a build sits in T3's settings for that job.
- **Agent-control files:** `validate.py` rejects source carts that contain `CLAUDE.md`, `AGENTS.md`, `.claude/`, `.codex/` and similar files, so a shared game can't instruct or hook a remixing agent.
- **Self-test (3.1):** Every build runs `couchmix-verify` (static checks, a headless boot in the real game jail, and a GDScript parse when a Godot binary is present). The boot fails on script errors, early exit, or headless FPS below 15. Scripted pad input is used only where uinput is writable. There's no screenshot capture yet: the cover is a generated PNG.
- **Source carts on the real template (3.1):** The official Godot export templates are built without path overrides, so they refuse `--main-pack` and load only `game.pck` beside the executable. A source cart keeps its plain `payload/game.zip`, which is what gets shared, remixed and validated. At launch the jail converts it to a Godot pack (format 4) with [godot_pck.py](../console/runner/godot_pck.py), cached in `~/.cache/couchmix/pck`, and binds it as `game.pck`. It also generates the global script class cache, so `class_name` works.
- **Toybox (3.2):** Tier 1 ships 1,189 curated files, 64 MB, in `console/toybox/assets/`, from 106 packs: 96 CC0-1.0, 5 CC-BY-4.0 and 5 OFL-1.1. The license rule is any permissive license; share-alike, copyleft, non-commercial and no-derivatives terms are excluded. Each pack's source, license evidence and SHA-256 are recorded in `assets/sources.json`, `LICENSES.md` and `credits.json`, and `console/toybox/tools/` rebuilds everything byte for byte. It contains:
  - **Characters:** 10 characters on the shared KayKit humanoid rig, with an 84-clip animation library. It combines KayKit Character Animations with Quaternius UAL clips that were checked and retargeted offline, covering dance, swim, climb, crouch and sneak, drive, wave and sit. There's also a casual rig family of 15 Kenney Mini Characters.
  - **Creatures:** 27 with their own clips (Kenney Cube Pets and monsters, Quaternius dinosaurs and creatures).
  - **Kits:** party-game kits (food, minigolf, racing, furniture, city roads, pirate, castle, holiday, graveyard, boats, board-game bits), plus the earlier platformer, nature, dungeon, arena, space and tower defense kits.
  - **Skies and materials:** 7 Poly Haven skies and 17 ambientCG PBR materials.
  - **Shaders:** 11, written for the console and CC0: toon, outline, water, dissolve, hologram, hit-flash, clouds, and 2D outline, flash, wave and dissolve.
  - **2D:** sprites and tilesets, including cards, emotes, sports, racing, space and 1-Bit.
  - **Fonts, music and SFX:** OFL fonts, 28 music loops plus jingles, and about 80 sound effects.

  The SDK loads everything at runtime: `load_character`, `load_creature`, `play_anim`, `attach_to_socket`, `set_sky`, `load_material`, `apply_shader`, `load_texture`, `play_sfx`, `play_music`, `load_font`, and others. AnimationPlayers are deterministic, so a clip never inherits bones from the last one. The agent prompt carries a compact summary, and the full catalog is readable read-only in the studio jail. Settings → About → **Game asset credits** on the TV shows each pack's credit line, grouped by license, with the full license texts.
- **Renderer presets (3.1):** The jail picks the renderer for each launch ([renderer.py](../console/runner/renderer.py)) and `couchmix-godot` turns it into Godot's `--rendering-method`/`--rendering-driver`:
  - ROCK 5C (RK3588/RK3588S) gets **`mobile` (Vulkan)**.
  - Raspberry Pi 5, the GPU-less RK3582 and unknown boards get **`compatibility`** (`gl_compatibility` on `opengl3_es`).
  - Under 1.5 GiB of RAM, `compatibility` on any board.
  - `forward_plus` only when a cart asks, on a Vulkan board with ≥3 GiB MemTotal. Never on 2 GB boards.

  A cart's optional manifest `"renderer"` is a request, capped at what the board allows. `COUCHMIX_RENDERER` in the supervisor's environment forces a preset. An `override.cfg` beside the template turns on Godot's GL fallbacks, so a board with broken Vulkan still boots.
- **Fast options (3.5):** AI option cards need a linked **API key**: Anthropic (`claude-haiku-5-5`), OpenAI (`gpt-6-luna`), OpenRouter, or Gemini (`gemini-3.8-flash`). Accounts linked only through a CLI, OAuth or Google sign-in get the curated decks.
- **Phone companion (3.5):** Limited to AI account linking and `.cmx` LAN drop, as specified.
- **Catalog (3.6):** The console's catalog address is set in Settings → AI Accounts (saved in `~/couchmix/catalog.json`, overridable with `COUCHMIX_CATALOG_URL`). Taken-down games are kept on the console but marked "Removed by the catalog", and they can't be played, remixed or published. Server-side anti-abuse covers:
  - per-device and per-IP rate limits;
  - remix counts derived on the server;
  - minimum distinct devices before a game ranks;
  - auto-hide that needs reports from multiple older devices and networks.

  Without real identity, auto-hide can still be attacked by many networks and pre-registered keys (it hides a game pending review; it never pushes a takedown).
