# Milestone 023: Wave 1 & Wave 2 Game Integrations

Extends Couchmix's Milestone 022 pluggable-source and console-owned runtime architecture across four cohesive integrations while keeping the exact same living-room console contract (`bwrap` + seccomp + Wayland security-context + `couchmix-shim.so` heartbeat/pause/audio-fade + per-profile `/save` + controller-only TV UI):

- **Wave 1.1 — Homebrew Hub, TIC-80 Surf & 2D Libretro Cores (Genesis + Arcade)**
- **Wave 1.2 — QR LAN Drop (with Auto-Identification & Cover Art)**
- **Wave 2.1 — Godot `.pck` Extractor Runtime & Ruffle Flash `.swf` Runtime**
- **Wave 2.2 — PortMaster (Native QML Catalog, Freeware 1-Click & BYOD Asset Drop)**

---

## Shared Contracts & Invariants

### 1. Built-in Console Runtimes (`console/runner/manifest.py`)

All new runtimes follow the Milestone 022 built-in runtime rules: untrusted cartridges supply data strictly under `payload/` (no `exec`, no custom `env`, no outbound network endpoints, no symlinks).

| Runtime | Binary | Adapter(s) | Core / Engine | Extensions | Badge Label | Max Payload | Default Save |
|---|---|---|---|---|---|---|---|
| `couchmix-libretro` | `couchmix-libretro` | `libretro-genesis` | `genesis_plus_gx_libretro.so` (fallback `picodrive_libretro.so`) | `.md`, `.gen`, `.bin`, `.smd` | `Genesis` | 128 MiB | 16 MiB |
| `couchmix-libretro` | `couchmix-libretro` | `libretro-arcade` | `fbneo_libretro.so` | `.zip`, `.fba` | `Arcade` | 128 MiB | 16 MiB |
| `couchmix-godot` | `couchmix-godot` | `godot-3`, `godot-4` | Pinned ARM64 Godot 3 / Godot 4 export template (`--main-pack`) | `.pck` | `Godot 3` / `Godot 4` | 1024 MiB | 64 MiB |
| `couchmix-ruffle` | `couchmix-ruffle` | `ruffle-swf` | Native ARM64 `ruffle` desktop (`--fullscreen --no-gui`) | `.swf` | `Flash` | 256 MiB | 64 MiB |
| `couchmix-portmaster` | `couchmix-portmaster` | `portmaster` | Verified ARM64 PortMaster entry inside `/app/payload/` | `.sh`, `.json` | `PortMaster` | 2048 MiB | 128 MiB |

Notes:
- `keymap` in `manifest.json` is allowed for both `couchmix-web` and `couchmix-ruffle` using `WEB_KEYMAP_PRESETS`.
- `Manifest.host_exec(runtimes_dir)` emits:
  - `couchmix-godot`: `[f"{runtimes_dir}/couchmix-godot", "--adapter", adapter, f"/app/{payload}"]`
  - `couchmix-ruffle`: `[f"{runtimes_dir}/couchmix-ruffle", "--keymap", keymap or "none", f"/app/{payload}"]`
  - `couchmix-portmaster`: `[f"{runtimes_dir}/couchmix-portmaster", f"/app/{payload}"]`
- `detect_godot_pck_version(head_bytes)` parses the Godot `GDPC` binary pack header (`magic == b"GDPC"`, little-endian `uint32 format_version, ver_major, ver_minor, ver_patch`) and returns `("godot-4" | "godot-3", (ver_major, ver_minor, ver_patch))` or `(None, None)`.

### 2. Source Kinds & Canonical Game Identities (`game.json`)

| Source Kind | Canonical Identity | `source` Fields |
|---|---|---|
| `homebrew_hub` | `hh://<slug>` | `kind`, `slug`, `platform` (`gb`/`gbc`/`gba`), `page_url`, `download_url`, `adapter`, `updated_at` |
| `tic80_surf` | `tic80://<cart_id>` | `kind`, `cart_id`, `page_url`, `download_url`, `adapter` (`tic80`), `updated_at` |
| `portmaster` | `portmaster://<slug>` | `kind`, `slug`, `page_url`, `download_url`, `adapter` (`portmaster`), `ready_to_run` (bool), `byod_instructions` (str), `required_files` (list[str]), `updated_at` |
| `lan_drop` | `landrop://<sha256[:16]>` | `kind`, `sha256`, `filename`, `runtime`, `adapter`, `dropped_at` |

### 3. Unified Catalog Item Schema

Every catalog module (`homebrew_hub.py`, `tic80_surf.py`, `portmaster.py`) exposes a client class with:
- `list_games(force=False, category=None) -> list[dict]`
- `get_game(item_id, force=False) -> dict`

Normalized catalog item dict:
```json
{
  "catalog": "portmaster | homebrew_hub | tic80_surf",
  "item_id": "string slug or id",
  "id": "16-hex urls.game_id(canonical_ident)",
  "canonical_id": "portmaster://<slug> | hh://<slug> | tic80://<id>",
  "title": "Display Title",
  "creator": "Author Name",
  "description": "Short TV-readable description",
  "cover_url": "https://... or null",
  "page_url": "https://...",
  "download_url": "https://...",
  "filename": "game.gba | game.tic | port.zip",
  "runtime": "couchmix-libretro | couchmix-tic80 | couchmix-portmaster | ...",
  "adapter": "libretro-gba | tic80 | portmaster | ...",
  "runtime_label": "GBA | TIC-80 | PortMaster | ...",
  "players": 1,
  "ready_to_run": true,
  "needs_data": false,
  "byod_instructions": "",
  "required_files": [],
  "tags": ["action", "retro"],
  "updated_at": "ISO-8601 or null"
}
```
All three catalog modules:
- Pure Python standard library only.
- TTL caching + graceful offline fallback to curated seed lists (no crashes when offline).
- Never log secrets or leak local paths; enforce HTTPS/HTTP download size & content-type safety.

### 4. Auto-Identification (`console/library/identify.py`) & QR LAN Drop (`console/library/lan_drop.py`)

`identify.identify_file(path, original_name=None) -> dict`:
- Computes `sha256`, `crc32`, `md5`, `size`.
- Sniffs format by magic bytes + extension:
  - `.cmx` (ZIP with `manifest.json`) -> `runtime="couchmix-1"`, extracts `name`, `creator`, `players`, `cover`.
  - `.gb`/`.gbc` (Nintendo logo / 0x0134 header title), `.gba` (0x00A0 12-byte title + 4-byte game code), `.nes` (`NES\x1a` iNES header), `.sfc`/`.smc` (LoROM/HiROM internal title), `.md`/`.gen`/`.smd` (`SEGA MEGA DRIVE` / `SEGA GENESIS` at 0x100 + domestic/overseas title at 0x120/0x150), `.fba` / arcade `.zip`.
  - `.tic` (TIC-80 cart), `.love` (ZIP with `main.lua`, optional `conf.lua` title parse), `.swf` (`FWS`/`CWS`/`ZWS` header), `.pck` (`GDPC` header -> `godot-3` or `godot-4`), HTML5 `.zip` (`index.html`), Godot `.zip` (contains `.pck` -> `couchmix-godot`).
- Returns normalized dict:
  `{"supported": bool, "reason": str|None, "runtime": str|None, "adapter": str|None, "label": str|None, "title": str, "creator": str|None, "players": int, "sha256": str, "crc32": str, "md5": str, "size": int, "wrapped_zip": bool, "cover_url": str|None, "keymap": str|None, "godot_version": list|None}`.
- Includes optional Libretro Thumbnails cover lookup helper `lookup_cover_url(adapter, title, crc32=None)` (safe URL builder + offline fallback).

`lan_drop.LanDropServer`:
- Session-scoped `ThreadingHTTPServer`, started on demand and stopped when leaving the screen or after idle timeout (default 15 minutes).
- Never binds reserved ports (`22, 2222, 3773, 8188, 13305`); binds ephemeral port `0` (or configured safe port) on configured bind address (default `0.0.0.0`, loopback `127.0.0.1` in tests).
- Generates a per-session random URL-safe token (`secrets.token_urlsafe(16)`); URL is `http://<host>:<port>/drop/<token>`.
- Serves a self-contained mobile-friendly HTML5 drag-and-drop page at `GET /drop/<token>` and accepts uploads at `POST /drop/<token>/upload` (multipart/form-data or raw body with `X-Filename` header).
- Rejects missing/invalid tokens (`403`), oversized uploads (`413`, default cap 1 GiB), and path traversal filenames.
- Supports two modes:
  - **General game drop**: stages uploaded file into a temp dir, runs `identify.identify_file`, invokes callback `on_drop(staged_path, ident_info)` to install into the Couchmix library.
  - **Targeted PortMaster BYOD drop** (`target_game_id=<gid>`, `required_files=[...]`, `port_title=...`): displays the port's required filenames in the web UI, accepts single files or `.zip` bundles, validates required files via `portmaster.check_byod_assets`, and invokes `on_byod_drop(target_game_id, staged_paths)`.

### 5. Supervisor Wire Protocol Additions

Added to `LIBRARY_COMMANDS` and `ASYNC_LIBRARY_COMMANDS` in `console/supervisor/couchmix_supervisor.py` and implemented in `console/library/store.py`:

- `catalog_list`: `{"cmd": "catalog_list", "catalog": "portmaster"|"homebrew_hub"|"tic80_surf", "force": false, "category": null}` -> `{"ok": true, "catalog": ..., "games": [...]}`
- `catalog_game_info`: `{"cmd": "catalog_game_info", "catalog": ..., "item_id": ...}` -> `{"ok": true, "game": {...}}`
- `catalog_add`: `{"cmd": "catalog_add", "catalog": ..., "item_id": ..., "game": {...}}` -> `{"ok": true, "id": gid, "started": bool, "duplicate": bool, "needs_data": bool}`
- `lan_drop_start`: `{"cmd": "lan_drop_start", "target_game_id": null}` -> `{"ok": true, "active": true, "url": "http://...", "token_hint": "...", "port": ..., "target_game_id": ..., "target_name": ..., "required_files": [...], "byod_instructions": ..., "drops": [...]}`
- `lan_drop_stop`: `{"cmd": "lan_drop_stop"}` -> `{"ok": true, "active": false}`
- `lan_drop_status`: `{"cmd": "lan_drop_status"}` -> `{"ok": true, "active": bool, "url": ..., "drops": [...]}`
- `portmaster_install_data`: `{"cmd": "portmaster_install_data", "id": gid, "paths": [...]}` -> `{"ok": true, "id": gid, "state": "installed"|"needs_data", "missing_files": [...]}`

Broadcast events pushed to launcher:
- `{"event": "lan_drop", "active": bool, "url": ..., "target_game_id": ..., "target_name": ..., "required_files": [...], "byod_instructions": ..., "drops": [...]}`

Game record state extension:
- A PortMaster BYOD game whose wrapper is installed but still awaiting user-supplied game assets has `rec["state"] == "needs_data"` (with `rec["byod_missing"]` and `rec["byod_instructions"]`). Once assets are supplied and verified via LAN Drop, it transitions cleanly to `rec["state"] == "installed"` and is playable offline on Home.
