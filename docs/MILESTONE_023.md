# Milestone 023: Moonlight PC streaming (Sunshine and Steam games)

Milestone 022 brought controller-ready indie and homebrew games directly onto
Couchmix via itch.io and built-in ARM64 runtimes. That gives a fresh console a
great local library, but many players also own PC and Steam games that cannot
run natively on ARM64 SBCs—especially on 2 GB boards or titles with Windows
dependencies, heavy 3D shaders, or anti-cheat.

This milestone integrates **Moonlight** (open-source GameStream/Sunshine client)
directly into Couchmix Launcher in two combined phases—running **native ARM64
Wayland streaming on both Raspberry Pi 5 and Radxa ROCK 5C (including the 2 GB
SKU)** while keeping Couchmix as the only TV UI the player sees:

- **Phase 1 (Core streaming & TV UX)** adds LAN PC discovery (mDNS + manual
  IP), 4-digit PIN pairing with Sunshine, a console-owned `couchmix-moonlight`
  runtime wrapping `moonlight-qt` in headless Wayland mode, narrow paired-host
  LAN networking, live-stream Home-menu handling, and library browsing/pinning
  for *Steam Big Picture* and individual PC apps at **1080p60** on both Pi 5
  and ROCK 5C.
- **Phase 2 (Hardware-accelerated 4K60 & living-room polish)** enables full
  board-specific hardware video decode on both platforms—Pi 5 V4L2 stateless
  HEVC (`rpi-hevc-dec`) and ROCK 5C RK3588 MPP/RGA (`ffmpeg-rockchip`)—plus
  `native_scale` 4K presentation, Wake-on-LAN, automatic DHCP IP re-discovery,
  Home-menu *Disconnect vs. Quit PC Game* actions, stream diagnostics, and
  per-game stream presets.

## Why Moonlight + Sunshine (instead of Steam Link or local FEX/Proton)

- **Works identically on Pi 5 and ROCK 5C:** Valve's official ARM64 `steamlink`
  package targets Raspberry Pi OS (and Flathub's `com.valvesoftware.SteamLink`
  is `x86_64`-only). `moonlight-qt` is open-source (GPLv3) and compiles cleanly
  for ARM64 Wayland on both Pi 5 and Armbian ROCK 5C.
- **Couchmix stays the only UI:** `moonlight-qt` supports headless CLI
  streaming (`moonlight-qt stream <host> "<app>"`), and Sunshine exposes an
  authenticated app list + box art API. Players pair once and launch *Steam Big
  Picture* or individual pinned Steam games straight from Couchmix tiles.
- **Zero hardware-tier fragmentation:** Works on every Couchmix SKU—including a
  2 GB ROCK 5C—and plays 100% of a user's PC/Steam library (AAA, Proton,
  anti-cheat, non-Steam) with multi-controller co-op and rumble.

## Explicitly out of scope

- **Local x86/Windows Steam execution (FEX-Emu, Proton, Box64, Wine).** Running
  local x86 PC games requires 8–16 GB+ RAM, 4 KiB kernels, and breaks
  Couchmix's `bwrap`/seccomp/`couchmix-shim.so` guarantees. If pursued later,
  local ARM64 Steam belongs in a separate hardware-tiered milestone.
- **Running Sunshine on the console.** Sunshine runs on the user's gaming PC
  (Windows, Linux, or macOS); Couchmix is strictly a streaming client.
- **Proprietary streaming clients or closed binaries.** No Valve `steamlink`
  blobs and no NVIDIA GeForce Experience dependencies.
- **Relaxing `public-internet` cart network policy.** Untrusted `.cmx`
  cartridges remain strictly offline or bound to `SCOPE = "public-internet"`
  (`console/runner/network_policy.py` and `network.py`), with RFC1918/LAN
  addresses unconditionally blocked. LAN streaming access is restricted solely
  to the console-owned `couchmix-moonlight` runtime.
- **WAN relay servers or router UPnP/port forwarding.** Couchmix targets local
  LAN streaming (and whatever routes/VPN already exist on the network); it
  never hosts relay infrastructure or modifies router settings.
- **Local saves for streamed games.** Saves live on the host PC; Couchmix
  tracks local playtime and recents only and never creates fake `/save` files
  for streamed titles.

---

## Gate 0: Hardware, decoder, and shim spike (prerequisite)

Before wiring UI or baking image packages, validate four real-hardware facts on
both **Raspberry Pi 5** and **Radxa ROCK 5C (2 GB)** against a live Sunshine
host on the LAN:

1. **Wayland presentation & `couchmix-shim.so` heartbeats:** Confirm
   `moonlight-qt stream` running under `labwc` (`QT_QPA_PLATFORM=wayland`,
   `SDL_VIDEODRIVER=wayland`) with `LD_PRELOAD=couchmix-shim.so` renders into a
   Wayland surface (not DRM master), receives `COUCHMIX_APP_ID`, hides the
   cursor, and emits steady `F` heartbeats via `eglSwapBuffers` /
   `SDL_GL_SwapWindow` at 60 fps.
2. **Controllers & rumble through `/dev/couchmix-pads`:** Verify `couchmix-input`
   virtual evdev clones (`SDL_JOYSTICK_HIDAPI=0`, `SDL_JOYSTICK_DISABLE_UDEV=1`)
   deliver 1–4 simultaneous controllers and rumble to Sunshine without double
   inputs, and that opening Home releases held axes/buttons cleanly on the PC.
3. **Live-stream pause behavior:** Confirm that keeping frames draining while
   Home is open (audio muted/faded via `shim_pulse.c`, pad input diverted to
   the launcher, `S`/`P` heartbeats emitted without blocking `eglSwapBuffers`)
   prevents Sunshine stream timeouts or decode-queue stalls on Resume.
4. **Hardware decode & 2 GB RAM headroom:** Measure CPU load, decode latency,
   and peak RSS inside the 2 GB ROCK 5C `MemoryMax` budget (`~1,199 MiB`) for:
   - Pi 5: V4L2 stateless HEVC (`rpi-hevc-dec`, `/dev/video*` + `/dev/media*`)
     at 1080p60 and 4K60, plus software H.264 1080p60 fallback.
   - ROCK 5C: software H.264 1080p60 (Phase 1 baseline) and `ffmpeg-rockchip`
     `rkmpp` + `rga` (`/dev/mpp_service`, `/dev/rga`, `/dev/dma_heap`) at
     1080p60 and 4K60 HEVC/H.264 (Phase 2).

---

## Architecture: one library, console-owned streaming runtime

Everything players expect from Couchmix—controller-only setup, unified Home
tiles and Game Pages, `couchmix-input` player slots, PipeWire audio routing and
Home fade, supervisor health monitoring, and strict isolation of untrusted
`.cmx` carts—remains intact.

### 1. Host store, identity, and library records (`console/library/`)

- **Paired host & credential store (`console/library/moonlight.py`):**
  - Stores paired PCs and the console's client RSA/TLS certificate + private
    key under `<accounts_root>/moonlight/` (`hosts.json`, `client.pem`,
    `client.key`) with directory mode `0700` and file mode `0600`—strictly
    outside `saves/` so save exports never leak pairing keys (mirroring
    `AccountStore` in `console/library/itch.py`).
  - **Household-shared paired PCs, per-profile history:** A living-room PC
    paired to the console is available to every local profile on that console,
    while each profile keeps its own play history and Home recently-played row.
  - **Server certificate pinning:** On successful pairing, store the host's
    verified TLS certificate (SHA-256 fingerprint + PEM) keyed by Sunshine's
    `uniqueid` UUID. Every subsequent mTLS call (`/applist`, `/appasset`,
    `/cancel`) verifies the pinned server certificate so a rogue device on the
    LAN cannot impersonate a paired PC.
  - **Log redaction:** Scrub pairing PINs, client private keys, TLS challenge
    nonces, and AES pairing secrets from `events.jsonl`, stderr, and exported
    diagnostics.
- **Game identity and `source` record (`console/library/store.py`):**
  - Extend `game.json`'s pluggable `source` object alongside `kind: "itch"`:

```json
{
  "source": {
    "kind": "moonlight",
    "host_uuid": "a1b2c3d4-e5f6-4789-abcd-0123456789ab",
    "host_name": "Living Room PC",
    "app_id": 881448767,
    "app_name": "Steam Big Picture",
    "mac": "AA:BB:CC:DD:EE:FF"
  }
}
```

  - **Stable identity across DHCP changes:** Canonical key is
    `moonlight://<host_uuid>/<app_id>`, hashed with the same 16-hex SHA-256
    scheme (`urls.game_id(...)`) used for URL and itch.io games. If the PC's
    LAN IP changes, Couchmix re-resolves it via mDNS (`_nvstream._tcp.local`)
    by `uniqueid` and keeps the same library tile and play history.
  - **Lightweight local install tree:** Pinning a Sunshine app writes a tiny
    synthetic `manifest.json` (`runtime: "couchmix-moonlight"`,
    `adapter: "moonlight"`, `payload: "payload/stream.json"`), `stream.json`
    (containing only `host_uuid` and integer `app_id`—zero secrets, zero IPs,
    zero CLI flags), and the cached `cover.png` into `library/<id>/root.part`,
    fsyncs, and swaps atomically to `library/<id>/root/` with `installed.json`.
  - Records carry `online_only: true` and `no_local_saves: true` so offline
    filtering, storage breakdowns, and Game Page save status stay accurate.

### 2. Built-in runtime adapter and jail boundary (`console/runner/`)

- **Allowlisted runtime (`console/runner/manifest.py`):**
  - Add `"couchmix-moonlight"` to `RUNTIME_ADAPTERS`:
    - binary: `/usr/lib/couchmix/runtimes/couchmix-moonlight`
    - adapter: `"moonlight"` (label `"Stream"`, extension `".json"`)
    - payload: `"payload/stream.json"` (max 16 KiB)
    - `default_save_bytes`: `0`
  - **Never callable by untrusted carts:** `validate.py` and the supervisor
    refuse any URL-downloaded, dev-copied, or itch.io `.cmx` archive that
    declares `"runtime": "couchmix-moonlight"`. Only supervisor-created library
    entries with `source.kind == "moonlight"` matching an actively paired
    `host_uuid` in `HostStore` may launch it.
- **Console-owned C wrapper (`console/runner/runtimes/couchmix_moonlight.c`):**
  - Dynamically linked aarch64 ELF64 (`-Wl,-z,max-page-size=16384`).
  - Reads the validated `app_id` from `/app/payload/stream.json` and the
    supervisor-supplied read-only runtime launch descriptor (resolved host IP,
    ports, resolution, FPS, bitrate, codec, audio config, decoder preference)
    mounted at `/run/couchmix/stream-launch.json` + read-only client cert/key
    at `/run/couchmix/moonlight-creds/`.
  - Constructs a fixed, sanitized argv for
    `/usr/lib/couchmix/runtimes/bin/moonlight-qt` (`stream`, `--fullscreen`,
    `--video-codec`, `--bitrate`, `--fps`, `--resolution`, `--audio-config`,
    `--quit-after` off so Home controls Disconnect vs. Quit) and `execv`s with
    `LD_PRELOAD=/run/couchmix/couchmix-shim.so` intact.
- **LAN networking boundary (`console/runner/jail.py` + `network_linux.py`):**
  - `console/runner/network_policy.py` (`SCOPE = "public-internet"`) remains
    strictly unchanged for `.cmx` carts (RFC1918/LAN/loopback always denied).
  - For `couchmix-moonlight` only, `Jail` keeps `--unshare-net` and reuses
    Couchmix's unprivileged **`pasta` (`passt`) + in-namespace nftables**
    backend with a dedicated `lan_stream` scope:
    - Keeps every jail wall intact (`--unshare-user`, `--unshare-pid`,
      `--unshare-net`, `--unshare-ipc`, `--unshare-uts`, `--remount-ro /`,
      seccomp, Wayland security-context, `/dev/couchmix-pads`, and PipeWire
      `pulse/native`).
    - In-namespace nftables drops everything **except** the single paired
      Sunshine PC's IP on Sunshine's exact ports (TCP `47984, 47989, 48010`;
      UDP `47998-48000, 48010`)—blocking `127.0.0.1`, gateway `10.0.2.2`,
      every other LAN host, and the public internet.
    - `pasta` runs locked down (`-t none -T none -u none -U none
      --map-host-loopback none --map-guest-addr none --no-map-gw --no-splice`),
      and Gate 0 verifies `< 1 ms` UDP jitter and 0% drops at 4K60 (45–60 Mbps)
      on both Pi 5 and ROCK 5C.
    - No other runtime (`couchmix-1`, `couchmix-libretro`, `couchmix-tic80`,
      `couchmix-love`, `couchmix-web`) can ever request `lan_stream`.
- **Hardware decoder device mounts (`console/runner/jail.py`):**
  - Exclusively for `couchmix-moonlight`, bind-mount the board's hardware video
    decoder nodes (never exposed to `.cmx` or other built-in runtimes):
    - **Raspberry Pi 5:** `/dev/video*` (V4L2 stateless decoder nodes),
      `/dev/media*`, and `/dev/dma_heap` (when present).
    - **Radxa ROCK 5C:** `/dev/mpp_service`, `/dev/rga`, `/dev/dma_heap`, and
      `/dev/video*` (when present).

### 3. Live-stream Home menu and `couchmix-shim.so` contract

Standard local games pause by blocking their next `eglSwapBuffers` /
`vkQueuePresentKHR` call when `S` arrives on `COUCHMIX_CONTROL_FD`. A live
Moonlight video stream cannot freeze its decode loop without stalling RTSP/ENet
keepalives and dropping the Sunshine session.

- Add `COUCHMIX_LIVE_STREAM=1` (set by `jail.py` only for
  `couchmix-moonlight`, never settable in cart manifests):
  - On `S` (Home opened): `shim.c` ramps audio down to silence via
    `shim_pulse.c` / SDL audio hooks, emits `S` and periodic `P` heartbeats,
    and **continues passing `eglSwapBuffers` / `SDL_GL_SwapWindow` through**
    while `couchmix-input` releases all virtual pad state and diverts input to
    the launcher overlay.
  - On `R` (Resume): audio ramps smoothly back in and pads re-attach with zero
    stream reconnect delay.
  - On `Q` (Disconnect / Quit): audio fades out and `SIGTERM` shuts down
    `moonlight-qt` cleanly.
- **4K TV scaling:** When the selected stream resolution exceeds `1920x1080`
  (e.g. `2560x1440` or `3840x2160`), `jail.py` launches `couchmix-moonlight`
  with `native_scale: true` (omitting `COUCHMIX_HIDE_SCALE=1`) so `labwc`
  presents full native 4K video frames without downscaling to 1080p.

---

## Phase 1: Core Moonlight streaming, discovery, pairing, and UI

### 1. Discovery, pairing, and Sunshine API client (`console/library/moonlight.py`)

Pure Python standard library (+ system `openssl` / `ssl` for X.509/AES pairing,
zero third-party runtime daemons):

- **LAN discovery:** Query Avahi (`avahi-daemon` is already installed on both
  Pi 5 and ROCK 5C in `console/pi/steps/packages.sh`) for `_nvstream._tcp`
  services to list Sunshine PCs on the local network with hostname, IP, and
  port; also accept manual IP/hostname entry for subnets where mDNS is blocked.
- **Host status probing:** Fetch `/serverinfo` (short 2–3 s timeout, parallel
  probing) to read `hostname`, `uniqueid`, `mac`, `PairStatus`, `currentgame`,
  and codec capabilities (`H.264` / `HEVC` / `AV1`).
- **4-digit PIN pairing:**
  - Generate a random 4-digit PIN (`secrets.randbelow(10000)`).
  - Run the standard Sunshine HTTPS pairing handshake (`getservercert`,
    `clientchallenge`, `serverchallengeresp`, `clientpairingsecret`,
    `pairchallenge`) on a background worker thread with cancellation support.
  - Persist host metadata + pinned server cert atomically in `hosts.json`.
- **App list & cover art:**
  - Fetch `/applist` over mTLS (short TTL cache + explicit refresh) to list
    apps exposed by Sunshine (such as *Steam Big Picture*, *Desktop*, and any
    individual Steam games configured via `steam://rungameid/<id>`).
  - Fetch box art via `/appasset?appid=<id>`, validating PNG/JPEG magic bytes
    and `COVER_MAX_BYTES` (`8 MiB`) before caching locally.
- **Remote session cancel:** Expose authenticated `/cancel` over mTLS so
  Couchmix can stop a running PC game from the Home overlay or Game Page.

### 2. Supervisor IPC (`console/supervisor/couchmix_supervisor.py`)

Expose controller-driven JSON-lines commands mirroring `itch_*`:

- `moonlight_hosts` — list paired PCs with live online/offline status and
  active `currentgame` (if any).
- `moonlight_discover` — run an mDNS scan and return discovered hosts.
- `moonlight_pair_start` (`host` / `address`, optional `port`) and
  `moonlight_pair_cancel` — manage PIN pairing and emit `moonlight_pair` push
  events (`pin`, `pairing`, `paired`, `failed`, `cancelled`).
- `moonlight_unpair` (`host_uuid`, optional `remove_pinned`) — revoke local
  pairing record and mark/remove associated stream tiles.
- `moonlight_apps` (`host_uuid`, `force`) — list apps and cover status for a
  paired PC.
- `moonlight_pin_app` / `moonlight_unpin_app` — add or remove a Sunshine app as
  a tile in the Couchmix library (`library/<id>/`).
- `moonlight_quit_remote` (`host_uuid`) — send `/cancel` to stop the current
  remote app on the PC.
- `moonlight_settings_get` / `moonlight_settings_set` — persist stream quality
  defaults (`resolution`, `fps`, `bitrate_kbps`, `codec`, `audio_config`,
  `wol_enabled`, `stats_overlay`).

### 3. `moonlight-qt` packaging & build (`console/pi/steps/` + `image/`)

- Add `moonlight-qt` build/install step in `console/pi/steps/runner.sh` (same
  pinned-commit + stamp-file + RAM-capped `-j` pattern used for `TIC-80 v1.4.1`
  so 2 GB boards never OOM during build):
  - Pin an upstream `moonlight-qt` release tag and commit SHA.
  - Build with Qt6 Wayland, SDL2, and `-Wl,-z,max-page-size=16384` on aarch64
    for Pi 5 + ROCK 5C compatibility.
  - Install binary into `/usr/lib/couchmix/runtimes/bin/moonlight-qt` and the
    C adapter into `/usr/lib/couchmix/runtimes/couchmix-moonlight`.
  - Verify both binaries in `image/customize.sh` and
    `image/check/check_rootfs.py`, and remove `-dev` build dependencies from
    the final image via `BUILD_ONLY_LIST`.
- Phase 1 achieves reliable **1080p60** streaming across both Pi 5 and ROCK 5C
  (hardware HEVC on Pi 5; software H.264 baseline on ROCK 5C prior to Phase 2
  MPP).

### 4. Launcher UI (`launcher/qml/` + `launcher/couchmix_launcher/moonlight_ui.py`)

Keep the living-room flow uncluttered and 100% controller-operable:

- **Entry points:**
  - Home top bar / Add Game offers **Stream from PC** alongside **Browse
    itch.io** and **Add by URL**.
  - `Settings > PC Streaming` lists paired PCs, scan/add actions, stream
    quality/bitrate/codec presets, Wake-on-LAN toggle, and Unpair.
- **`MoonlightPair.qml`:**
  - Displays discovered LAN PCs (plus **Enter IP manually** via on-screen
    keyboard).
  - Shows a large, room-readable **4-digit PIN**, clear instructions (*"Open
    Sunshine on your PC → PIN → enter this code"*), a QR code linking to
    Sunshine's setup guide for first-time setup, and live pairing progress.
  - Right after pairing succeeds, offers a one-press **"Pin Steam Big Picture
    to Home"** prompt (when a Steam app is present in `/applist`).
- **`MoonlightBrowse.qml`:**
  - Host switcher (when multiple PCs are paired) + tile grid of apps exposed by
    Sunshine with cached box art.
  - Supports **Play Now**, **Pin to Library / Unpin**, **Refresh apps**, and a
    **Resume active session** highlight when `currentgame != 0`.
- **`GamePage.qml` updates:**
  - Shows a `Stream · <PC Name>` badge, live PC status (`Online`, `Asleep`, or
    `Unreachable`), **Play on \<PC\>** action, and **Saves live on your PC** in
    place of local save-size details.
- **Home overlay during a stream:**
  - Offers **Resume**, **Disconnect** (returns to Couchmix while keeping the
    game running on the PC), and **Quit PC Game** (calls `moonlight_quit_remote`
    + closes Moonlight).

---

## Phase 2: Hardware-accelerated 4K60, Wake-on-LAN, and polish

### 1. Radxa ROCK 5C hardware decode (`ffmpeg-rockchip` + MPP/RGA)

Stock Debian Trixie FFmpeg cannot drive the RK3588S2 VPU (`rkvdec`), so Phase 2
adds a self-contained Rockchip hardware decode stack exclusively for the
`rock5c` board profile:

- **Pinned build in `console/pi/steps/runner.sh` (`board == rock5c` only):**
  - Build pinned commits of **`mpp` (`librockchip_mpp`)**, **`librga`**, and
    **`ffmpeg-rockchip`** (`--enable-rkmpp --enable-rga --enable-libdrm`,
    minimal decoder-only config: `h264_rkmpp`, `hevc_rkmpp`, `av1_rkmpp` +
    audio codecs needed by Moonlight—keeping image size small).
  - Install shared libraries into `/usr/lib/couchmix/runtimes/lib/` and link
    ROCK 5C's `moonlight-qt` with `RPATH=/usr/lib/couchmix/runtimes/lib` so
    system Debian FFmpeg and Mesa packages remain completely untouched.
- **CMA memory configuration (`console/pi/steps/boot.sh` + `image/customize.sh`):**
  - Ensure `armbianEnv.txt` allocates enough Contiguous Memory Allocator (CMA)
    space for 4K decode surfaces without starving 2 GB boards (verify exact
    floor during Gate 0—target `cma=256M` on 2 GB SKUs and `cma=512M` on
    4 GB+ SKUs, or document the exact tested values).
- **Zero-copy DRM/PRIME + EGL presentation under `labwc`:**
  - Bind-mount `/dev/mpp_service`, `/dev/rga`, and `/dev/dma_heap` for
    `couchmix-moonlight` in `jail.py`.
  - Unlocks smooth **4K60 HEVC / H.264 / AV1** decoding on ROCK 5C with low CPU
    usage and zero thermal throttling.

### 2. Raspberry Pi 5 hardware 4K60 HEVC decode

- Verify and pin the V4L2 stateless `rpi-hevc-dec` + DRM/PRIME path in
  `moonlight-qt` on Raspberry Pi OS Trixie with `/dev/video*` and `/dev/media*`
  bind-mounts in `jail.py`.
- Default Pi 5 codec selection to **HEVC** (hardware-accelerated up to 4K60 on
  Pi 5, reserving H.264 for compatibility fallback at <= 1080p60).

### 3. Adaptive defaults, 4K scaling, and stream diagnostics

- **Automatic board + display presets (`Auto` mode):**
  - Query `couchmix-system` for the active TV mode (1080p vs. 4K) and link type
    (Ethernet vs. Wi-Fi):
    - 4K TV + hardware decode + Ethernet -> `3840x2160 @ 60 fps`, HEVC,
      `45 Mbps`, `native_scale: true`.
    - 4K TV + Wi-Fi or 1080p TV -> `1920x1080 @ 60 fps`, HEVC (or H.264 on SW
      fallback), `20 Mbps`.
  - Per-game stream preset overrides available from `GamePage.qml`'s Options
    menu (e.g. forcing 1080p60 on a demanding PC game while keeping 4K60
    elsewhere).
- **Optional stream telemetry overlay & diagnostics:**
  - Toggleable compact performance readout (decoder backend `rkmpp`/`v4l2`/`sw`,
    decode ms, network RTT/jitter, packet drop %, presented FPS, bitrate).
  - Record last-session disconnect reason (clean disconnect, PC closed game,
    host unreachable, network lost, decoder init failure) in supervisor
    diagnostics (with private host details redacted on export).

### 4. Wake-on-LAN (WoL), DHCP re-discovery, and graceful reconnect

- **Wake-on-LAN:**
  - When a player launches a pinned game whose PC is offline and has a stored
    MAC address, Couchmix sends a UDP port 9 WoL magic packet on the active LAN
    interface and displays *"Waking \<PC Name\>..."* in `Launching.qml` while
    polling `/serverinfo` for up to 45 s (cancellable at any time with Back),
    then connects automatically once Sunshine answers.
- **Automatic IP re-discovery:**
  - If the cached IP doesn't answer `/serverinfo`, automatically trigger a
    brief mDNS lookup for `_nvstream._tcp` matching `host_uuid` and update the
    stored address transparently after verifying the pinned server certificate.
- **Friendly disconnect recovery:**
  - Distinguish normal exits, remote game exits, and mid-stream network loss;
    on unexpected drops show a clear toast/dialog (*"Lost connection to
    \<PC\>"*) with **Reconnect** and **Back to Library** instead of treating it
    as a game crash or incrementing `failures`.

---

## Tests and verification

### Unit tests (offline, fake Sunshine server)

- `console/tests/test_moonlight.py`:
  - mDNS parser and manual IP/host validation;
  - full Sunshine PIN pairing challenge-response handshake (pending, approved,
    wrong PIN, cancelled, timeout);
  - server certificate pinning (rejects a mismatched cert on `/applist` or
    `/cancel` after pairing);
  - `moonlight://<host_uuid>/<app_id>` stable identity across changing LAN IPs
    and mDNS re-discovery;
  - `/applist` XML parsing, cover art magic-byte and `COVER_MAX_BYTES`
    enforcement, Wake-on-LAN magic packet generation;
  - log and diagnostics redaction (zero PINs, private keys, or pairing secrets
    in `events.jsonl` or stderr).
- `console/runner/tests/`:
  - **Security walls:** verify an untrusted `.cmx` or itch.io package declaring
    `"runtime": "couchmix-moonlight"` is refused at validation and launch;
    verify `couchmix-1` and other built-in runtimes never receive
    `network_mode="lan_stream"`, `/dev/video*`, `/dev/mpp_service`, `/dev/rga`,
    or `/dev/dma_heap`, and still cannot reach RFC1918 LAN IPs.

### Simulator tests (`m5-sim`, `m5-sim-systemd`, `launcher/tests/`)

- Fake Sunshine HTTPS server + lightweight Wayland/SDL2 `couchmix-moonlight`
  test double presenting 60 fps test frames with audio.
- `launcher/tests/test_console_moonlight.py` + end-to-end controller-only sim:
  1. Discover fake PC -> 4-digit PIN pair -> pin *Steam Big Picture* to Home;
  2. Launch -> first-frame `F` heartbeat -> open Home overlay (verify frames
     continue without timeout, audio fades to silence, virtual pads release) ->
     Resume -> audio restores;
  3. Open Home -> **Disconnect** (Moonlight exits cleanly, fake PC keeps
     `currentgame` active) -> relaunch resumes session;
  4. Open Home -> **Quit PC Game** (verifies `/cancel` called on fake Sunshine
     + clean exit);
  5. Offline PC -> Wake-on-LAN flow -> PC comes online -> auto-connects;
  6. Simulated mid-stream disconnect -> friendly reconnect dialog without
     incrementing game crash count.
- Visual regression screenshots of `MoonlightPair.qml`, `MoonlightBrowse.qml`,
  Settings PC Streaming, streamed `GamePage.qml`, and Home stream overlay in
  dark and light themes.

### Hardware checks (Raspberry Pi 5 and Radxa ROCK 5C 2 GB)

- Live Sunshine host (Steam Big Picture + at least one 2D and one 3D Steam
  game):
  - **Pi 5:** verify `rpi-hevc-dec` hardware decode active at 1080p60 and 4K60
    with smooth frame pacing (`>= 59.5 FPS` presented).
  - **ROCK 5C (2 GB):** verify `rkmpp` hardware decode active at 1080p60 and
    4K60, peak RSS well inside `MemoryMax`, and a 180 s soak with zero thermal
    throttling and zero OOM kills.
- Multi-controller couch test: 2 paired Bluetooth controllers playing a local
  co-op Steam game with rumble, mid-game pad disconnect, Home menu pause/resume
  with audio fade, Disconnect vs. Quit PC Game, and Wake-on-LAN from sleep.
- Image pipeline checks (`image/tests/test_pipeline.py`, `check_rootfs.py`) for
  both `--board pi5` and `--board rock5c`, including GPL/LGPL source-offer
  records.

---

## Decisions

- **LAN isolation for `couchmix-moonlight` (decided):** Keep `--unshare-net`
  and use Couchmix's unified `pasta` (`passt`) transport with in-namespace
  nftables pinned solely to the paired Sunshine PC's IP and streaming ports
  (Option B), validated in Gate 0 at 4K60 (45–60 Mbps) on Pi 5 and ROCK 5C.
- **Household-shared vs. per-profile paired PCs (to confirm):** Proposed
  default is **household-shared paired PCs** (pair the living-room PC once for
  the whole console, with per-profile playtime and Home recents—matching the
  Switch model used in Milestone 022). Switch to per-profile pairing only if
  household members need isolated PC access.

---

## Success criteria

### Phase 1
- A player with only a controller discovers a Sunshine PC on the LAN, pairs it
  with a 4-digit PIN, pins *Steam Big Picture* (or individual Steam games) to
  their Couchmix Home screen, and plays at smooth **1080p60** with
  multi-controller support and rumble on both Pi 5 and ROCK 5C.
- Pressing Home during a stream opens Couchmix's overlay smoothly with audio
  faded and controller input diverted, without disconnecting the PC stream, and
  supports **Resume**, **Disconnect**, and **Quit PC Game**.
- Untrusted `.cmx` and itch.io cartridges retain 100% of their existing
  `bwrap`, seccomp, and `public-internet`-only network boundaries, and zero
  pairing PINs or private keys appear in logs or exported diagnostics.

### Phase 2
- **Hardware-accelerated 4K60** streaming runs with low CPU usage and smooth
  frame pacing on both Raspberry Pi 5 (`rpi-hevc-dec` HEVC) and Radxa ROCK 5C
  (`ffmpeg-rockchip` `rkmpp`, including the 2 GB SKU within `MemoryMax`), using
  `native_scale: true` on 4K TVs.
- Wake-on-LAN wakes a sleeping paired PC directly from `Launching.qml` and
  connects automatically; DHCP IP changes re-resolve transparently via mDNS
  with pinned server cert verification.
- Mid-stream network drops recover cleanly into Couchmix with a friendly
  reconnect option.
- Everything from Milestones 001–022 continues to pass on both boards.
