# Milestone 024: Wave 3 & Wave 4 Game Integrations

Extends Couchmix beyond Wave 1 & Wave 2 (Milestone 023) with console-grade 3D emulation, RetroAchievements, curated DRM-free GOG native recipes, and unified PlayStation Remote Play + Cloud Gaming—while preserving Couchmix's core invariants (`bwrap` + seccomp + Wayland security-context + `couchmix-shim.so`, strict isolation of untrusted `.cmx` carts, `0600` per-profile/household credential stores outside `saves/`, full secret redaction, and controller-only Milestone 014 TV UI).

---

## Shared Contracts & Invariants

### 1. New Built-in Runtimes & Adapters (`console/runner/manifest.py`)

| Runtime | Binary | Adapter(s) | Core / Engine | Extensions | Badge Label | Max Payload | Default Save | Network |
|---|---|---|---|---|---|---|---|---|
| `couchmix-libretro` | `couchmix-libretro` | `libretro-ps1` | `swanstation_libretro.so` (fallback `pcsx_rearmed_libretro.so`) | `.chd`, `.cue`, `.pbp`, `.m3u`, `.iso` | `PS1` | 2048 MiB | 32 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-n64` | `mupen64plus_next_libretro.so` (fallback `parallel_n64_libretro.so`) | `.z64`, `.n64`, `.v64` | `N64` | 256 MiB | 32 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-dreamcast` | `flycast_libretro.so` | `.chd`, `.cdi`, `.gdi` | `Dreamcast` | 2048 MiB | 64 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-scummvm` | `scummvm_libretro.so` | `.scummvm` | `ScummVM` | 4096 MiB | 64 MiB | Offline |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-dosbox` | `dosbox_pure_libretro.so` | `.dosz`, `.zip`, `.conf` | `DOS` | 2048 MiB | 64 MiB | Offline |
| `couchmix-chiaki` | `couchmix-chiaki` | `chiaki-ps` | Native ARM64 `chiaki-ng` Wayland stream | `.json` | `PS Remote` | 1 MiB | 0 | `lan_stream` (paired PS IP only) |
| `couchmix-cloud` | `couchmix-cloud` | `cloud-xcloud`, `cloud-gfn` | Hardware WebRTC cloud runner | `.json` | `xCloud` / `GeForce NOW` | 1 MiB | 64 MiB | `cloud_stream` (allowlisted domain only) |

Notes:
- `libretro-ps1`, `libretro-n64`, and `libretro-dreamcast` set `"hw_render": True` in `RUNTIME_ADAPTERS["couchmix-libretro"]["adapters"]`.
- `couchmix_libretro.c` implements:
  - OpenGL ES 3 / EGL `RETRO_ENVIRONMENT_SET_HW_RENDER` (`cmd == 14`) with FBO management (`get_current_framebuffer`, `get_proc_address`), `RETRO_HW_FRAME_BUFFER_VALID` blit, and `context_reset`/`context_destroy` lifecycle.
  - Analog stick input (`RETRO_DEVICE_ANALOG` = 5, left/right stick X/Y axes) alongside `RETRO_DEVICE_JOYPAD`.
  - Optional `--ra-mem-out <path>` / `RETRO_MEMORY_SYSTEM_RAM` hook (writing periodic memory snapshot / status only inside `/save` or `/run` when enabled) so RetroAchievements evaluation stays cleanly isolated without giving untrusted ROMs network access!
- **Network Policy Guardrail (`console/runner/jail.py` & `manifest.py`):**
  - Untrusted `couchmix-1` carts and offline built-in runtimes (`couchmix-libretro`, `couchmix-tic80`, `couchmix-love`, `couchmix-web`, `couchmix-godot`, `couchmix-ruffle`, `couchmix-portmaster`) NEVER gain LAN or ungranted network access.
  - `couchmix-chiaki` uses `network_mode="lan_stream"` (console-owned runtime only; connects exclusively to the paired PlayStation host).
  - `couchmix-cloud` uses `network_mode="cloud_stream"` (console-owned runtime only; strictly allowlists `xbox.com` for `cloud-xcloud` and `geforcenow.com` for `cloud-gfn`).
- `Manifest.host_exec(runtimes_dir)` emits:
  - `couchmix-chiaki`: `[f"{runtimes_dir}/couchmix-chiaki", f"/app/{payload}"]`
  - `couchmix-cloud`: `[f"{runtimes_dir}/couchmix-cloud", "--adapter", adapter, f"/app/{payload}"]`

### 2. Source Kinds & Canonical Identities (`game.json`)

| Source Kind | Canonical Identity | `source` Fields |
|---|---|---|
| `gog` | `gog://<product_id>` | `kind`, `product_id`, `slug`, `recipe_kind` (`scummvm`\|`dosbox`\|`portmaster_bridge`), `target_port_slug` (optional), `page_url`, `adapter`, `updated_at` |
| `chiaki` | `chiaki://<host_id>` (or `chiaki://<host_id>/<slot>`) | `kind`, `host_id`, `host_name`, `host_type` (`ps4`\|`ps5`), `host_ip`, `stream_only: true` |
| `cloud` | `cloud://<provider>/<game_id>` | `kind`, `provider` (`xcloud`\|`gfn`), `game_id`, `title`, `launch_url`, `stream_only: true` |

Streamed games (`source.stream_only == True`) never create local `/save` files for gameplay progress (playtime & recents are still tracked per profile).

### 3. RetroAchievements (`console/library/retroachievements.py`)

- Per-profile `RetroAchievementsAccountStore` at `<accounts_root>/<profile_id>/retroachievements.json` (`0600` perms, outside `saves/`). Redacts `token`, `password`, `api_key`.
- `hash_rom_for_ra(path, adapter) -> str | None`: computes standard RetroAchievements MD5 hashes (stripping 16-byte iNES header for NES, 512-byte copier header for SNES, standard full-ROM MD5 for GB/GBC/GBA/Genesis/N64, primary serial/header hash for PS1/Dreamcast).
- `RetroAchievementsClient`: pure-stdlib Connect API client (`https://retroachievements.org/dorequest.php`, configurable base URL for tests) with:
  - `login(username, password_or_token) -> dict` (stores `{username, token}`)
  - `identify_game(rom_hash) -> int | None`
  - `fetch_game_data(username, token, ra_game_id) -> dict` (title, total achievements, points, badge URLs, achievement list with `id`, `title`, `description`, `points`, `mem_addr`, `badge_name`, `unlocked`)
  - `award_achievement(username, token, achievement_id, hardcore=False) -> dict` (queues offline if network unavailable, flushes on reconnect)
  - `get_profile_progress(profile_id, game_id) -> dict`: `{ra_game_id, unlocked_count, total_count, unlocked_points, total_points, achievements: [...]}`
  - Lightweight pure-Python `evaluate_mem_condition(mem_bytes, mem_addr) -> bool` supporting basic `0x<size><addr><op><val>` RetroAchievements triggers (8/16/32-bit `==`, `!=`, `<`, `<=`, `>`, `>=`, `_` AND chains) for live local unlock evaluation & tests!

### 4. GOG Curated Native Recipes (`console/library/gog.py`)

- Per-profile `GogAccountStore` at `<accounts_root>/<profile_id>/gog.json` (`0600` perms, outside `saves/`). Redacts `access_token`, `refresh_token`, `code`, `client_secret`.
- `GogClient`: pure-stdlib OAuth + GOG library API client (`https://auth.gog.com`, `https://embed.gog.com`, configurable URLs for tests) + curated `GOG_RECIPES` dictionary (15+ verified native ARM64 recipes spanning `scummvm`, `dosbox`, and `portmaster_bridge`, including freeware GOG classics like *Beneath a Steel Sky*, *Flight of the Amazon Queen*, *Tyrian 2000* and commercial bridges like *Stardew Valley*, *Celeste*, *Balatro*, *Shovel Knight*, *Undertale*, *The Secret of Monkey Island*, *Day of the Tentacle*, *Grim Fandango*, *DOOM*, *Quake*, *Heroes of Might and Magic III*, *Diablo*).
- `list_ready_games(profile_id, force=False) -> list[dict]`: filters user's owned GOG products exclusively to recipes supported natively on Couchmix (with curated offline demo/fallback support when unlinked or offline).
- `extract_gog_recipe_payload(archive_path, recipe, dest_payload_dir) -> dict`: safely extracts game assets (zip/tar/inno-payload mockable in tests, rejecting symlinks & path traversal) into ScummVM `.scummvm` layout, DOSBox `.dosz` layout, or PortMaster BYOD asset paths!

### 5. Streaming Unification (`console/library/streaming.py`)

- Household-shared PlayStation host store at `<accounts_root>/streaming/consoles.json` (`0700`/`0600` perms, outside `saves/`). Redacts `regist_key`, `rp_key`, `psn_token`, `pin`.
- Per-profile Cloud account store at `<accounts_root>/<profile_id>/cloud.json` (`0600` perms, outside `saves/`). Redacts `access_token`, `refresh_token`, `session_token`.
- `send_wol(mac_address, broadcast="255.255.255.255", port=9) -> bool`: validates MAC and sends UDP Wake-on-LAN magic packet.
- `ChiakiManager`:
  - `discover(timeout_s=1.5) -> list[dict]` (UDP discovery probe on PS4 port 987 / PS5 port 9302, mockable transport).
  - `pair_host(host_ip, host_type, pin, psn_account_id, host_name=None, mac=None) -> dict` (validates 8-digit PIN, stores paired console with `host_id`, `host_ip`, `host_type`, `mac`, redacted `regist_key`).
  - `list_hosts() -> list[dict]`, `remove_host(host_id) -> bool`, `wake_host(host_id) -> bool`.
  - `build_stream_descriptor(host_id, preset="1080p60") -> dict` (safe JSON payload for `couchmix-chiaki`).
- `CloudGamingManager`:
  - Supports providers `"xcloud"` (Xbox Cloud Gaming) and `"gfn"` (GeForce NOW).
  - Curated gamepad-verified catalog (12+ xCloud + 10+ GeForce NOW controller-native titles with live fetch + offline fallback).
  - Per-profile QR auth start/poll/cancel/unlink, `list_games(provider, force=False)`, `build_stream_descriptor(provider, game_id, preset="1080p60")` (strictly allowlisted origin URL).

### 6. Supervisor Wire Protocol Additions

Added to `LIBRARY_COMMANDS` and `ASYNC_LIBRARY_COMMANDS` in `console/supervisor/couchmix_supervisor.py` and implemented in `console/library/store.py`:

- **RetroAchievements:**
  - `ra_status`: `{"cmd": "ra_status"}` -> `{"ok": true, "linked": bool, "username": str|null}`
  - `ra_login`: `{"cmd": "ra_login", "username": ..., "token": ...}` -> `{"ok": true, "linked": true, "username": ...}`
  - `ra_sign_out`: `{"cmd": "ra_sign_out"}` -> `{"ok": true, "linked": false}`
  - `ra_game_progress`: `{"cmd": "ra_game_progress", "id": gid}` -> `{"ok": true, "id": gid, "ra_game_id": int|null, "unlocked_count": int, "total_count": int, "unlocked_points": int, "total_points": int, "achievements": [...]}`
  - Broadcast event: `{"event": "achievement_unlocked", "profile": pid, "game_id": gid, "achievement": {"id": int, "title": str, "description": str, "points": int, "badge_url": str|null, "hardcore": bool}}`
- **GOG:**
  - `gog_status`: `{"cmd": "gog_status"}` -> `{"ok": true, "linked": bool, "username": str|null}`
  - `gog_auth_start` / `gog_auth_cancel` / `gog_sign_out`
  - `gog_library`: `{"cmd": "gog_library", "force": false}` -> `{"ok": true, "linked": bool, "games": [...]}`
  - `gog_add`: `{"cmd": "gog_add", "product_id": ..., "game": {...}}` -> `{"ok": true, "id": gid, "started": bool, "bridged_portmaster": bool}`
- **Streaming (PlayStation Remote Play & Cloud Gaming):**
  - `streaming_status`: `{"cmd": "streaming_status"}` -> `{"ok": true, "consoles": [...], "cloud_accounts": {"xcloud": {...}, "gfn": {...}}}`
  - `chiaki_discover`: `{"cmd": "chiaki_discover"}` -> `{"ok": true, "discovered": [...]}`
  - `chiaki_pair`: `{"cmd": "chiaki_pair", "host_ip": ..., "host_type": "ps5"|"ps4", "pin": "12345678", "psn_account_id": ..., "host_name": ..., "mac": ...}` -> `{"ok": true, "host": {...}}`
  - `chiaki_unpair`: `{"cmd": "chiaki_unpair", "host_id": ...}` -> `{"ok": true}`
  - `chiaki_pin`: `{"cmd": "chiaki_pin", "host_id": ..., "preset": "1080p60"}` -> `{"ok": true, "id": gid, "host_id": ...}`
  - `chiaki_wake`: `{"cmd": "chiaki_wake", "host_id": ...}` -> `{"ok": true, "sent": bool}`
  - `cloud_auth_start` / `cloud_auth_cancel` / `cloud_sign_out` (`provider`: `"xcloud"` | `"gfn"`)
  - `cloud_catalog`: `{"cmd": "cloud_catalog", "provider": "xcloud"|"gfn", "force": false}` -> `{"ok": true, "provider": ..., "linked": bool, "games": [...]}`
  - `cloud_pin`: `{"cmd": "cloud_pin", "provider": "xcloud"|"gfn", "game_id": ..., "game": {...}, "preset": "1080p60"}` -> `{"ok": true, "id": gid}`
