# Milestone 025: Wave 3 & Wave 4 Game Integrations

**Current support.** Moonlight is the only supported game-streaming integration. The PlayStation and cloud sections below describe the original milestone.

Extends Couchmix beyond Wave 1 & Wave 2 (Milestone 024) with commercially clean 3D emulation, live RetroAchievements runtime polling, curated DRM-free GOG native recipes, and unified PlayStation Remote Play + Cloud Gaming—while preserving Couchmix's core invariants (`bwrap --unshare-net` + seccomp + Wayland security-context + `couchmix-shim.so`, real `NetworkSession` firewalling, strict isolation of untrusted `.cmx` carts, `0600` per-profile/household credential stores outside `saves/`, full secret redaction, and controller-only Milestone 014 TV UI).

---

## Shared Contracts & Invariants

### 1. New Built-in Runtimes & Adapters (`console/runner/manifest.py`)

| Runtime | Binary | Adapter(s) | Core / Engine | Extensions | Badge Label | Max Payload | Default Save | Network |
|---|---|---|---|---|---|---|---|---|
| `couchmix-libretro` | `couchmix-libretro` | `libretro-ps1` | `pcsx_rearmed_libretro.so` (commercially clean) | `.chd`, `.cue`, `.pbp`, `.m3u`, `.iso` | `PS1` | 2048 MiB | 32 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-n64` | `mupen64plus_next_libretro.so` (fallback `parallel_n64_libretro.so`) | `.z64`, `.n64`, `.v64` | `N64` | 256 MiB | 32 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-dreamcast` | `flycast_libretro.so` | `.chd`, `.cdi`, `.gdi` | `Dreamcast` | 2048 MiB | 64 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-scummvm` | `scummvm_libretro.so` (native Debian Trixie `scummvm` fallback) | `.scummvm` | `ScummVM` | 4096 MiB | 64 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-dosbox` | `dosbox_pure_libretro.so` (native Debian Trixie `dosbox` fallback) | `.dosz`, `.zip`, `.conf` | `DOS` | 2048 MiB | 64 MiB | Offline |
| `couchmix-chiaki` | `couchmix-chiaki` | `chiaki-ps` | Native ARM64 `chiaki-ng` Wayland stream (`source.kind == "chiaki"` only) | `.json` | `PS Remote` | 1 MiB | 0 | `lan_stream` (`lan_stream_profile="chiaki"`, paired PS IP only) |
| `couchmix-cloud` | `couchmix-cloud` | `cloud-xcloud`, `cloud-gfn` | Chromium Wayland kiosk (`source.kind == "cloud"` only) | `.json` | `xCloud` / `GeForce NOW` | 1 MiB | 0 | `public-internet` (strictly allowlisted Xbox/GFN domains, RFC1918 blocked) |

Notes:
- `libretro-ps1`, `libretro-n64`, and `libretro-dreamcast` set `"hw_render": True` in `RUNTIME_ADAPTERS["couchmix-libretro"]["adapters"]`.
- `couchmix_libretro.c` implements:
  - OpenGL ES 3 / EGL `RETRO_ENVIRONMENT_SET_HW_RENDER` (`cmd == 14`) with FBO management (`get_current_framebuffer`, `get_proc_address`), `RETRO_HW_FRAME_BUFFER_VALID` blit, and `context_reset`/`context_destroy` lifecycle.
  - Analog stick input (`RETRO_DEVICE_ANALOG` = 5, left/right stick X/Y axes) alongside `RETRO_DEVICE_JOYPAD`.
  - Native Debian Trixie `scummvm` and `dosbox` fallbacks when `scummvm_libretro.so` or `dosbox_pure_libretro.so` is absent.
  - Live RetroAchievements RAM snapshotting via `--ra-ram-out /run/couchmix-ra/ram.bin`: writes `RETRO_MEMORY_SYSTEM_RAM` atomically (~1s interval + final snapshot on exit) to a per-launch `0700` temp directory mounted at `/run/couchmix-ra`, while the supervisor polls `<ra_ram_dir>/ram.bin` off-lock and evaluates triggers without ever granting the emulator network access.
- **Network Policy & Credential Isolation Guardrails (`console/runner/jail.py`, `network.py`, `couchmix_supervisor.py`):**
  - Every jail ALWAYS runs with `--unshare-net` and `NetworkSession` firewalling; untrusted `.cmx` carts and offline built-in runtimes NEVER gain LAN or ungranted network access.
  - `couchmix-chiaki`, `couchmix-cloud`, `couchmix-portmaster`, and `couchmix-moonlight` are console-only internal runtimes (`manifest.INTERNAL_RUNTIMES`), refused in untrusted `.cmx` cartridges and gated on exact `source.kind` provenance at validation, reconcile, and launch.
  - `couchmix-chiaki` uses `NetworkSession(mode="lan_stream", lan_stream_profile="chiaki", lan_stream_host=<ipv4>)` (TCP 9295, UDP 987/9296/9297/9302 only). `payload/stream.json` stores ONLY non-secret host metadata; pairing secrets (`regist_key`, `rp_key`, `morning`) are injected exclusively via a per-launch `0700` temp directory containing `0600` `creds.json` (never `consoles.json`) mounted read-only at `/run/chiaki-creds` and deleted on exit/failure.
  - `couchmix-cloud` runs Chromium Wayland kiosk inside `NetworkSession(mode="public-internet")` with `network.cloud_stream_endpoints(adapter)` (strictly allowlisted Xbox/Microsoft or NVIDIA GeForce NOW domains, RFC1918/private IP ranges blocked). Browser cookies live in a per-profile `0700` `cloud_profile_dir` mounted at `/run/cloud-profile` (never `/save`), and are wiped cleanly on `cloud_sign_out`.
- `Manifest.host_exec(runtimes_dir)` emits:
  - `couchmix-chiaki`: `[f"{runtimes_dir}/couchmix-chiaki", f"/app/{payload}"]`
  - `couchmix-cloud`: `[f"{runtimes_dir}/couchmix-cloud", "--adapter", adapter, f"/app/{payload}"]`
- Disc archive validation (`console/library/fetch.py`): wrapped `.cue`, `.gdi`, and `.m3u` disc zips validate that every referenced track/disc file exists inside `payload/` without path traversal; bare `.cue`/`.gdi`/`.m3u` files without tracks are rejected.

### 2. Source Kinds & Canonical Identities (`game.json`)

| Source Kind | Canonical Identity | `source` Fields |
|---|---|---|
| `gog` | `gog://<product_id>` | `kind`, `product_id`, `slug`, `recipe_kind` (`scummvm`\|`dosbox`\|`portmaster_bridge`), `target_port_slug` (optional), `page_url`, `adapter`, `updated_at` |
| `chiaki` | `chiaki://<host_id>` (or `chiaki://<host_id>/<slot>`) | `kind`, `host_id`, `host_name`, `host_type` (`ps4`\|`ps5`), `host_ip`, `stream_only: true` |
| `cloud` | `cloud://<provider>/<game_id>` | `kind`, `provider` (`xcloud`\|`gfn`), `game_id`, `title`, `launch_url`, `stream_only: true` |

Streamed games (`source.stream_only == True`, `no_local_saves == True`) never create local `/save` files for gameplay progress (playtime & recents are still tracked per profile) and refuse `download`/`retry` commands cleanly with `stream_only`.

### 3. RetroAchievements (`console/library/retroachievements.py`)

- Per-profile `RetroAchievementsAccountStore` at `<accounts_root>/<profile_id>/retroachievements.json` (`0600` perms, outside `saves/`). Redacts `token`, `password`, `api_key`.
- Sign-in from the TV uses the token-gated LAN companion page (`lan_drop_start(auth_mode="retroachievements")`), letting the player enter their RA username and Web API token from a phone on the local network; direct `ra_login` IPC is also supported.
- `hash_rom_for_ra(path, adapter) -> str | None`: implements rcheevos-compatible ROM MD5 hashing (NES iNES 16-byte strip, SNES 512-byte copier strip, N64 `.v64`/`.n64`->`.z64` byte-swap normalization, Arcade filename-stem MD5, PS1 ISO9660 `SYSTEM.CNF` + boot executable, Dreamcast `IP.BIN` + boot binary, GB/GBC/GBA/Genesis streaming MD5).
- `RetroAchievementsClient`: pure-stdlib Connect API client (`https://retroachievements.org/dorequest.php`, configurable base URL for tests) with `login`, `identify_game`, `fetch_game_data`, `award_achievement` (with offline queue + reconnect flush), `evaluate_ram_snapshot`, and `get_profile_progress`.
- Pure-Python `evaluate_mem_condition(mem_bytes, mem_addr, prev_mem_bytes=None, hit_state=None) -> bool` supporting rcheevos operand sizes (`H`, ` `, `W`, `X`, `M`..`T` Bit0..Bit7, `L`, `U`, `K`), Delta (`d`), `ResetIf` (`R:`), `PauseIf` (`P:`), `AddSource` (`A:`), `SubSource` (`B:`), hit counts (`.N.`/`(N)`), and Alt Groups (`S`).
- Live runtime wiring: when launching an RA-eligible `couchmix-libretro` game while the active profile is linked, `couchmix_supervisor.py` mounts a per-launch `0700` `ra_ram_dir` at `/run/couchmix-ra`, passes `--ra-ram-out /run/couchmix-ra/ram.bin`, polls `ram.bin` every ~1s in a background thread, broadcasts `achievement_unlocked` events, and deletes `ra_ram_dir` on exit/failure.

### 4. GOG Curated Native Recipes (`console/library/gog.py`)

- Per-profile `GogAccountStore` at `<accounts_root>/<profile_id>/gog.json` (`0600` perms, outside `saves/`). Redacts `access_token`, `refresh_token`, `code`, `client_secret`.
- `GogClient`: pure-stdlib OAuth + GOG library API client (`https://auth.gog.com`, `https://embed.gog.com`) + `GOG_RECIPES` containing **14 live-verified native ARM64 product IDs** spanning `scummvm`, `dosbox`, and `portmaster_bridge`.
- Sign-in flow: `gog_auth_start` starts a GOG OAuth session AND spins up a token-gated LAN companion page (`LanDropServer(auth_mode="gog")`), returning `companion_url` and `lan_url` alongside `auth_url`/`verification_uri` so the player can complete GOG OAuth on their phone and paste the redirect URL/code back to the console. The companion server stops automatically on completion, cancel, or `lan_drop_stop`.
- `extract_gog_recipe_payload(archive_path, recipe, dest_payload_dir) -> dict`: safely extracts plain `.zip` archives, Linux makeself/MojoSetup `.sh` installers (embedded ZIP stripping `data/noarch/game/`), and Windows Inno Setup `.exe` installers via `innoextract --silent --output-dir` while rejecting symlinks, path traversal, and zip bombs.
- **Managed GOG->PortMaster bridge:** Bridge downloads route through `store.py`'s managed `fetch.py` download pipeline (uniform progress, cancel, resume, disk-space reserve, and `--front-flag` pacing) and commit via atomic `payload.part-<hex>` staging with `sup.lock` record re-verification before swap.

### 5. Streaming Unification (`console/library/streaming.py`)

- Household-shared PlayStation host store at `<accounts_root>/streaming/consoles.json` (`0700`/`0600` perms, outside `saves/`). Redacts `regist_key`, `rp_key`, `morning`, `psn_token`, `pin`.
- Per-profile Cloud browser session store at `<accounts_root>/<profile_id>/cloud-profile/<provider>` (`0700` perms, outside `saves/`) + optional metadata at `<accounts_root>/<profile_id>/cloud.json` (`0600`).
- `ChiakiManager`:
  - `discover(timeout_s=1.5) -> list[dict]` (UDP discovery probe on PS4 port 987 / PS5 port 9302).
  - `pair_host(host_ip, host_type, pin, psn_account_id, host_name=None, mac=None) -> dict` (real TCP 9295 RP-Regist handshake with AES-128-CFB encryption or configured `chiaki` CLI; never fabricates local keys).
  - `build_stream_descriptor(host_id, preset="1080p60") -> dict` (non-secret descriptor for `payload/stream.json`).
  - `build_launch_credentials(host_id, preset="1080p60") -> dict` (transient launch-time secrets written only to `0600` `/run/chiaki-creds/creds.json`).
- `CloudGamingManager`:
  - Supports providers `"xcloud"` (Xbox Cloud Gaming) and `"gfn"` (GeForce NOW) with curated gamepad-verified catalogs and strictly allowlisted HTTPS origins.
  - Honest on-console browser sign-in: `cloud_auth_start` returns `{"ok": true, "provider": ..., "mode": "on_console_browser", "signed_in": bool, "profile_dir": ..., "message": "Sign in inside the browser on first launch."}` (no fake QR OAuth). `cloud_sign_out` wipes the per-profile browser directory off `sup.lock`.

### 6. Supervisor Wire Protocol Additions

Added to `LIBRARY_COMMANDS` and `ASYNC_LIBRARY_COMMANDS` in `console/supervisor/couchmix_supervisor.py` and implemented in `console/library/store.py` (with all disk-sync sign-out/unpair commands running off `sup.lock`):

- **RetroAchievements:**
  - `ra_status`, `ra_login`, `ra_sign_out` (async), `ra_game_progress`
  - Companion auth: `lan_drop_start` with `auth_mode="retroachievements"` -> broadcasts `ra_auth` (`state="linked"`) and `lan_drop_auth`
  - Live unlock broadcast: `{"event": "achievement_unlocked", "profile": pid, "game_id": gid, "achievement": {"id": int, "title": str, "description": str, "points": int, "badge_url": str|null, "hardcore": bool}}`
- **GOG:**
  - `gog_status`, `gog_auth_start` (includes `companion_url` & `lan_url`), `gog_auth_cancel`, `gog_sign_out` (async), `gog_library`, `gog_add`
- **Streaming (PlayStation Remote Play & Cloud Gaming):**
  - `streaming_status`, `chiaki_discover`, `chiaki_pair`, `chiaki_unpair` (async), `chiaki_pin`, `chiaki_wake`
  - `cloud_auth_start` (returns `mode="on_console_browser"`), `cloud_auth_cancel`, `cloud_sign_out` (async, wipes `/run/cloud-profile` backing dir), `cloud_catalog`, `cloud_pin`
