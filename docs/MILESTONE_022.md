# Milestone 022: itch.io integration and built-in runtimes

Today a player adds a game to Couchmix by typing the URL of a `.cmx` file into
`AddGame.qml`. That works for development and self-hosted carts, but it leaves a
fresh household console with nothing to play because nobody is publishing `.cmx`
files yet.

This milestone connects Couchmix to **itch.io** in two phases—not as a desktop
PC launcher running arbitrary x86 `.exe`s, but as a curated, controller-first
game source built around **architecture-independent formats that run natively on
ARM64** (Pi 5 and Radxa ROCK 5C) inside Couchmix's existing bubblewrap jail,
plus first-class distribution for native `.cmx` cartridges.

- **Phase 1** adds itch.io OAuth login (QR code), curated collections and user
  library browsing, `.cmx` downloads from itch.io, and three console-native
  ARM64 runtimes (modern indie homebrew ROMs via libretro, TIC-80, and LÖVE) so
  a fresh console has dozens of verified, 60 fps, gamepad-first games on day one.
- **Phase 2** adds a sandboxed ARM64 HTML5/WebGL runner (WPE WebKit) for
  gamepad-compatible itch.io web uploads, an optional signed curation metadata
  overlay (controller maps and verified badges), and in-place update checks.

## Explicitly out of scope

- **Arbitrary x86/Windows PC builds (Box64, Wine, Proton, `butlerd`).** Most
  itch.io desktop uploads target x86 Windows or x86_64 Linux with desktop
  windowing and keyboard/mouse assumptions. Running them on Pi 5 / ROCK 5C
  breaks the console contract (unreliable boot, desktop prompts, fighting the
  `bwrap`/seccomp/`couchmix-shim.so` boundary). We use itch.io's OAuth + REST
  API directly in Python instead of shipping `butlerd`.
- **Scraping or bypassing itch.io.** No HTML scraping, no ripping
  `itch.zone` web-embed iframes for non-downloadable browser games, no reusing
  the official itch desktop app's OAuth client credentials.
- **Mirroring or re-hosting creator content.** Every game upload and cover image
  is fetched directly from itch.io per authenticated user session onto the
  user's console. Couchmix servers never host or redistribute creator binaries
  or artwork.
- **In-console payment processing.** All purchases and pay-what-you-want tips
  happen on itch.io (via QR code on the user's phone).
- **Proprietary runtimes in the base image.** Official PICO-8 is commercial
  software and cannot be bundled without a license from Lexaloffle. (An
  open-source runner such as MIT-licensed `fake-08`, or a user-supplied PICO-8
  binary, can be evaluated in a follow-up.)

## Gate 0: itch.io OAuth and policy approval (prerequisite)

Before writing UI or shipping anything, verify the API and policy path directly
with itch.io:

1. Register a dedicated **Couchmix** OAuth 2.0 application on itch.io to obtain
   our own `client_id`.
2. Apply to itch.io support for written approval of the **Device Authorization
   Grant (`urn:itchio:poll`)** for QR login on living-room hardware, being
   transparent that Couchmix is a Linux TV console running `.cmx` cartridges and
   local open-source runtimes for itch.io uploads.
3. Verify against a real test account that our `client_id` is granted the needed
   scopes: `profile:me`, `profile:owned`, `profile:collections`, and
   `game:view:uploads` (confirming upload download URLs do not return `403` and
   verifying behavior on free vs. pay-what-you-want vs. paid uploads).
   - **Live Gate 0 findings (verified with `dev/itch-oauth-smoke.py` and OAuth PKCE):**
     - `collection:view` is rejected by `https://itch.io/user/oauth` as `invalid scope`, and `GET /collections/:id/collection-games` returns `403 api key does not permit collection:view` on third-party OAuth tokens. `cmd_itch_picks` therefore combines live collection results with the bundled picks, preferring live metadata for matching game IDs. When collection access is denied, it serves the metadata-only curated seed list (backed by `console/library/curation.py`; zero download URLs, all uploads/downloads fetched live per-user via `game:view:uploads`).
     - OpenResty/Lua `cjson` serializes empty arrays (such as `owned_keys` for accounts with 0 purchases) as `{}` instead of `[]`; `itch.py` normalizes `{}` to `[]`.
     - `profile:me`, `profile:owned`, `profile:collections`, `game:view:uploads`, and cross-host Cloudflare R2 `GET Range` downloads (`206 Partial Content`, `Authorization` stripped) all passed live.
   - Seed test collection created and verified:
     **Couchmix Test Picks** (`https://itch.io/c/8552871/couchmix-test-picks`,
     collection ID `8552871`, 10 games spanning `.gba`, `.gb`, `.nes`, zipped
     ROMs, `.tic.zip`, `.love`, HTML5 `.zip`, and a paid `$9.99` game).

### Terms of Service guardrails baked into the design

- **Own credentials, per-user tokens:** Each linked account uses its own OAuth
  token obtained via the official flow. Tokens and signed download URLs are
  never shared across consoles or users.
- **Keep itch.io in the attribution and monetization loop:** Every itch.io game
  page shows **"Source: itch.io"**, creator attribution, and a QR code/link to
  the game's itch.io page. Paid games (`min_price > 0`) and unowned
  pay-what-you-want titles send the player to itch.io to buy/claim/tip instead
  of silently bypassing creator monetization.
- **API-only, rate-limit friendly:** Never spider all uploads across a user's
  entire owned/bundle library on startup. Fetch owned-game lists with pagination
  and caching; inspect `/games/{id}/uploads` lazily when a player opens a game
  page or from curated collection entries.
- **Local execution only:** Wrapping a downloaded `.gba`, `.tic`, `.love`, or
  HTML5 `.zip` into a local launch layout happens strictly on the user's own
  console at install time, equivalent to running a downloaded file in a local
  emulator or browser.
- **Clear branding:** Use *"Connect your itch.io account"* / *"From itch.io"*,
  never implying official itch.io endorsement.

---

## Architecture: one jail, one library, multiple runtimes

Everything Couchmix guarantees today—`bwrap` isolation, seccomp, Wayland
security-context, `couchmix-input` cloned pads, `couchmix-shim.so` heartbeat and
audio fade, cooperative pause with `SIGSTOP` fallback, save watching, dynamic
`MemoryMax` scopes, and offline play—stays intact.

### 1. Game identity and source records (`console/library/`)

Extend `game.json` (`console/library/store.py`) with a pluggable `source`
object while keeping existing URL games unchanged:

```json
{
  "source": {
    "kind": "itch",
    "game_id": 123456,
    "page_url": "https://creator.itch.io/slug",
    "upload_id": 789012,
    "build_id": 345678,
    "adapter": "libretro-gba",
    "updated_at": "2026-10-15T12:00:00Z"
  }
}
```

- **Stable identity:** An itch.io game's canonical key is `itch://<game_id>`,
  hashed with the same 16-hex SHA-256 scheme (`urls.game_id("itch://123456")`)
  used for URL carts. Every existing on-disk path (`library/<id>/`,
  `saves/<profile>/<id>/`, `caches/<id>/`, `downloads/<id>.part`) works with
  zero layout changes, and saves survive updates and re-downloads even if the
  creator changes the upload filename or CDN URL.
- **Direct URL resolution:** Pasting an `https://<creator>.itch.io/<slug>` URL
  into `AddGame.qml` recognizes the itch.io host and resolves it through the
  itch.io source flow rather than rejecting it as a non-`.cmx` file.

### 2. Built-in runtimes and the security boundary (`console/runner/`)

Native `.cmx` carts remain `runtime: "couchmix-1"` with `exec[0]` inside `/app`.
Non-`.cmx` itch.io uploads are **not** allowed to name arbitrary host binaries
in `manifest.json`. Instead:

- Console-owned runtime adapters live read-only under
  `/usr/lib/couchmix/runtimes/` (installed by `console/pi/steps/packages.sh` and
  baked into `image/build.sh` and `console/sim/`).
- Every built-in runtime is a **dynamically linked aarch64 ELF64** linked with
  `-Wl,-z,max-page-size=16384` (for Pi 5's 16 KiB pages and ROCK 5C), using
  Wayland/EGL/SDL2+PulseAudio so **`couchmix-shim.so` works unmodified**.
- `console/runner/manifest.py` defines an explicit allowlist of built-in
  adapters (`RUNTIME_ADAPTERS`), each specifying:
  - the fixed read-only host binary path (e.g., `/usr/lib/couchmix/runtimes/couchmix-libretro`),
  - fixed argv template pointing at a validated payload file inside `/app/payload/`,
  - allowed payload file extensions and size caps,
  - default save cap and network policy (offline by default: `net.endpoints = []`).
- At install time, `console/library/fetch.py` downloads the itch.io upload via a
  short-lived signed download URL, validates the payload (magic bytes, zip
  safety/decompression-bomb limits, extension match), and writes a local
  synthetic `manifest.json` + `/app/payload/...` into `library/<id>/root.part`,
  fsyncs, and renames atomically to `library/<id>/root/` with `installed.json`.
- At launch time, `console/runner/jail.py` validates that only adapter-backed
  installs (never an untrusted `.cmx` attempting to set `exec` outside `/app`)
  bind-mount `/usr/lib/couchmix/runtimes` read-only and exec the fixed adapter
  binary inside the identical `bwrap` + seccomp + Wayland + PipeWire + shim
  jail. An untrusted `.cmx` declaring a built-in runtime can only supply data
  under `/app/payload/`—never arbitrary native code or CLI flags.

---

## Phase 1: itch.io account, curated picks, `.cmx`, and native ARM64 runtimes

### 1. Account linking and token storage (`console/library/itch.py` + supervisor RPC)

- **OAuth Device Grant (`urn:itchio:poll`):**
  - Supervisor exposes `itch_auth_start`, `itch_auth_poll` (or background
    polling with push events), `itch_auth_cancel`, `itch_status`, and
    `itch_sign_out` over its existing JSON-lines socket.
  - Launcher draws a clean QR code + short verification URL + user code on the
    TV (`Profile > Linked accounts > itch.io`, and reachable inline from Browse / Add
    Game when unlinked).
  - Fallback for dev/Mac: standard OAuth PKCE redirect on `127.0.0.1` or pasting
    an API key in developer mode for automated/manual testing.
- **Per-profile itch.io login, household-shared installed games (Switch model):**
  - Each local profile links its own itch.io account independently (one person
    per itch.io account, no shared credentials). Profiles without a linked
    itch.io account still work normally.
  - Tokens live in `~/.local/share/couchmix/accounts/<profile_id>/itch.json`
    with mode `0600` (outside `saves/` so save exports never leak tokens).
  - Switching profiles switches the active **Your itch.io Library** tab,
    personal itch.io collections, and purchase/ownership checks to that
    profile's linked account.
  - Once a game is downloaded onto the console (`library/<id>/root/`), it is
    available to every local profile on that console—just like URL carts and
    physical cartridges—with each profile keeping its own isolated saves
    (`saves/<profile>/<id>/`) and play history (so each profile's Home row
    naturally surfaces its own recently played games). Signing out removes that
    profile's token and stops refreshing private entitlements while leaving
    already-installed games playable offline.
  - All OAuth tokens, `download_key_id` values, and signed CDN URLs are
    explicitly scrubbed from `events.jsonl`, fetch worker logs, and diagnostics.
- **API client & caching:**
  - Standard-library HTTP client (`urllib`/`http.client`, matching `fetch.py`)
    with strict timeouts, `User-Agent: Couchmix-console/<ver>`, and `429`
    backoff.
  - **Cross-origin redirect handling (verified live):**
    `GET /uploads/{id}/download` responds with a `302` redirect to a
    `GET`-signed CDN/R2 URL. `fetch.py` must **strip the `Authorization`
    header** on cross-host redirects (forwarding `Bearer` to R2 triggers
    `400 Missing x-amz-content-sha256`), use `GET` with `Range` rather than
    `HEAD` (which R2 rejects with `403`), and surface suspended/unavailable
    uploads cleanly instead of crashing.
  - Local SQLite/JSON metadata cache (ETag + TTL, e.g. 15 min for collections,
    on-demand refresh) so browsing feels instant and respectful of itch.io rate
    limits.

### 2. Phase 1 runtimes

All four run cleanly on both **Raspberry Pi 5** and **Radxa ROCK 5C** at 1080p60:

1. **Native `.cmx` (`couchmix-1`)**
   - Any itch.io upload ending in `.cmx` is downloaded and validated through the
     exact existing `validate.py` + `manifest.py` pipeline.
   - Makes itch.io immediately usable as a storefront for Couchmix Studio and
     indie `.cmx` developers (following the Playdate `.pdx` on itch.io model).
2. **Modern Indie Homebrew ROMs (`couchmix-libretro`)**
   - A thin Couchmix-owned C host (~600 LOC, SDL2 + EGL/GLES2 + PipeWire/Pulse)
     that loads one allowlisted libretro `.so` core based on the ROM extension:
     - `.gb` / `.gbc` -> **SameBoy** (MIT)
     - `.gba` -> **mGBA** (MPL-2.0)
     - `.nes` -> **Nestopia UE** (GPLv2)
     - `.sfc` / `.smc` -> **bsnes / Snes9x-free** (GPLv3; avoid any core with a
       non-commercial license clause)
     - `.md` / `.bin` / `.gen` -> **BlastEm** (GPLv3) or **PicoDrive** (BSD/MIT-style)
   - *License check:* Avoid cores with non-commercial restrictions (e.g.
     Genesis Plus GX, stock Snes9x). Ship GPL source-offer notices alongside the
     image build records for any GPL core binary.
   - Features built into `couchmix-libretro`: integer/aspect-preserving scaling
     on 1080p, 1–4 player controller mapping straight from `/dev/couchmix-pads`,
     automatic SRAM persistence to `/save/sram.bin` on periodic dirty checks,
     Home pause, and clean `SIGTERM` exit, with zero RetroArch UI chrome.
   - Supports `.zip` uploads containing a single supported ROM file (common on
     itch.io).
3. **TIC-80 (`couchmix-tic80`, MIT)**
   - Native aarch64 build of TIC-80 launched in play-only fullscreen mode
     (`--fullscreen --skip` / cartridge boot, editor disabled so players stay in
     console mode) with persistent cart memory redirected into `/save`.
   - Matches `.tic` uploads (or `.zip` containing a single `.tic`).
4. **LÖVE (`couchmix-love`, zlib)**
   - Native aarch64 build of LÖVE 11.x (Wayland/SDL2) invoked on the validated
     `.love` archive with `XDG_DATA_HOME=/save` so `love.filesystem` writes
     straight into Couchmix's save directory.
   - Matches `.love` uploads.

### 3. Discovery, library, and purchase UX (`launcher/qml/` + `launcher/couchmix_launcher/`)

Keep the launcher uncluttered and TV-readable from across the room:

- **Entry point:** Home top bar / Add Game offers **Browse itch.io** alongside
  **Add by URL** (URL entry stays intact for developers and self-hosted carts).
- **Two clean tabs in `ItchBrowse.qml`:**
  1. **Couchmix Picks** — Backed by curated itch.io collection IDs configured in
     Couchmix (e.g. *Couchmix Verified*, *Couch Co-op*, *Modern Homebrew*, *Made
     for Couchmix*). Every title in these collections is tested on Pi 5 / ROCK
     5C with a gamepad. Works even before linking an account for browsing
     (linking prompts on download if required by itch.io API).
  2. **Your itch.io Library** — Shown once linked. Lists the user's owned games
     and personal itch.io collections. Inspects `/games/{id}/uploads` lazily
     when a tile is focused/opened and tags each upload as **Playable** (`.cmx`,
     ROM, `.tic`, `.love`) or **Not supported on Couchmix** (e.g. Windows `.exe`
     only) with a clear, friendly sentence.
- **Game Page (`GamePage.qml`) integration:**
  - Displays itch.io cover art (cached locally per game), title, creator,
    description, runtime badge (`Cartridge`, `GBA`, `GB`, `NES`, `TIC-80`,
    `LÖVE`), download size, and **"From itch.io"** attribution with a QR code to
    open the creator's itch.io page.
  - **Free or already owned:** Press **A -> Download** -> existing download
    progress bar, cancel/resume, and space check -> **Play**.
  - **Paid / unowned PWYW:** Press **A -> Get on itch.io** -> opens a clean QR
    code modal pointing to the game's itch.io purchase page. While the modal is
    visible, Couchmix polls ownership every ~5 s (plus a manual **Check now**
    button). The moment the purchase completes on the user's phone, the modal
    dismisses and the download starts automatically.
  - **Offline behavior:** Once installed, itch.io games live in the normal Home
    row and All Games grid and launch with zero network access.

---

## Phase 2: Sandboxed HTML5 gamepad runner and curation overlay

Phase 2 unlocks the largest pool of modern indie and game-jam titles on itch.io
(Godot, Construct, GDevelop, Phaser, Pixi, PICO-8 web exports) while keeping the
console illusion intact.

### 1. Sandboxed ARM64 Web Runtime (`couchmix-web`)

- **Engine choice: WPE WebKit (`libwpe` + `wpebackend-fdo` + thin SDL2/EGL host)**
  rather than full Chromium:
  - Chromium's nested Linux sandbox conflicts with `bwrap`, spawns dozens of
    processes against `TasksMax`, and complicates `LD_PRELOAD` of
    `couchmix-shim.so`.
  - With `wpebackend-fdo`, a Couchmix-owned SDL2/EGL host process receives
    WPE's DMA-BUF / EGL frames and presents them on its own Wayland surface.
    That keeps **`couchmix-shim.so` frame heartbeats, `COUCHMIX_APP_ID`,
    cooperative Home pause, PipeWire audio fade, and `bwrap`/seccomp walls**
    working cleanly on both Pi 5 (v3d) and ROCK 5C (panthor).
  - *(Fallback spike check before committing: verify WPE WebKit WebGL2 +
    WebAudio + W3C Gamepad API performance on Debian Trixie arm64 for both Pi 5
    and ROCK 5C; if a Trixie packaging gap blocks WPE WebGL2, evaluate a
    minimal Wayland/Ozone Chromium runner with cgroup freeze pause as Plan B.)*
- **In-jail loopback HTTP server:**
  - `couchmix-web` serves the extracted `/app/payload/` directory over
    `http://127.0.0.1:<ephemeral>/` inside the jail's private network namespace
    with `Cross-Origin-Opener-Policy: same-origin` and
    `Cross-Origin-Embedder-Policy: require-corp` headers so ES modules, WASM,
    and Godot 4 `SharedArrayBuffer` web exports work out of the box.
  - **Offline by default:** The jail's network namespace has no external route;
    no external fonts, trackers, or API calls can leave the console.
- **Saves inside `/save`:**
  - Point WebKit's website data directory (`localStorage`, `IndexedDB`,
    `CacheStorage`) at `/save/webdata/` so saves are profile-isolated, watched
    by `saves.py`, bounded by `save.max_bytes`, and cleared/exported like any
    other game.
- **Controller input & keyboard-only jam games:**
  - Native W3C Gamepad API driven from `/dev/couchmix-pads` clones (1–4
    players).
  - Auto-unlock WebAudio on first gamepad press (since browsers block audio
    until a "user gesture" and a TV has no mouse click).
  - Support an optional **controller-to-key mapping** preset (e.g., D-pad ->
    Arrow keys, A -> `Z`/`Space`, B -> `X`, Start -> `Enter`) injected by the
    host for curated HTML5 jam games that listen to keyboard events instead of
    the Gamepad API.

### 2. HTML5 upload rules and ToS boundary

- Only install HTML5 `.zip` uploads explicitly returned by itch.io's
  authenticated `/games/{id}/uploads` API (containing an `index.html` at root
  or one top-level folder deep).
- Never scrape or load live `html-classic.itch.zone` web embeds.
- In **Your itch.io Library**, uncurated HTML5 uploads are clearly badged:
  - **Gamepad supported** when itch.io metadata includes controller/gamepad tags
    or a curation entry exists;
  - **May need keyboard/mouse** warning dialog before downloading unverified
    personal-library HTML5 zips, so players are never surprised on the couch.

### 3. Curation metadata overlay and updates

- **Signed curation index (metadata only):**
  - A small, versioned, Ed25519-signed JSON index (fetched over HTTPS and cached
    locally) that maps `itch_game_id` -> verified runtime adapter, preferred
    upload matching rule, controller-to-key preset (Phase 2), local player
    count, and tested board status (`pi5`, `rock5c`).
  - Contains **zero** game files, **zero** download URLs, and **zero** re-hosted
    artwork—it only enriches games fetched directly from itch.io.
- **In-place game updates (`GamePage.qml` + `store.py`):**
  - Compare `installed.json`'s `upload_id`/`build_id`/`updated_at` against the
    live itch.io upload metadata when opening a Game Page or pressing **Check
    for updates**.
  - Downloading an update stages into `root.part`, validates, and swaps `root/`
    atomically while keeping `saves/<profile>/<id>/` untouched.

---

## Tests and verification

### Unit tests (offline, fake HTTP server)

- `console/tests/test_itch.py`:
  - OAuth Device Grant state machine (pending, slow_down, expired, authorized,
    revoked, sign-out);
  - `itch://<game_id>` stable identity across changing filenames/CDN URLs;
  - upload classifier (`.cmx`, ROM + zipped ROM, `.tic`, `.love`, HTML5 `.zip`,
    unsupported Windows `.exe`/macOS `.dmg`);
  - PWYW / paid gating (never attempts unauthenticated/unowned bypass when
    `min_price > 0`);
  - log & diagnostic redaction (zero OAuth tokens, download keys, or signed URLs
    in `events.jsonl` or stderr);
  - Phase 2 signed curation index signature verification and rejection of
    tampered/oversized indexes.
- `console/runner/tests/`:
  - **Walls:** verify an untrusted `.cmx` cannot invoke `/usr/lib/couchmix/runtimes/*`
    with arbitrary flags or read host paths; verify a Phase 2 HTML5 payload
    cannot reach external IPs/DNS or write outside `/save` and `/tmp`; verify
    decompression-bomb zips are rejected before unpacking.

### Simulator tests (`m5-sim` and `m5-sim-systemd`)

- Fake itch.io API server serving sample `.cmx`, `.gb`/`.gba`, `.tic`, `.love`,
  and (Phase 2) HTML5 `.zip` fixtures.
- Drive end-to-end with controller input only:
  1. QR auth flow -> linked status;
  2. Browse curated collection -> download -> verify -> launch -> first-frame
     heartbeat -> Home pause -> audio silence -> Resume -> save written -> Close
     game -> relaunch offline and verify save persisted (for every runtime);
  3. Paid game flow -> QR modal -> fake purchase webhook/flip -> automatic
     download starts;
  4. Update flow -> new `build_id` -> atomic swap -> saves preserved.
- Screenshots of `ItchBrowse.qml`, QR auth modal, paid "Get on itch.io" QR modal,
  and updated `GamePage.qml` in dark/light themes.

### Hardware checks (Raspberry Pi 5 and Radxa ROCK 5C)

- 60.0 fps with vsync and clean audio fade on Home pause for:
  - `couchmix-libretro` (GBC + GBA + NES homebrew),
  - `couchmix-tic80`,
  - `couchmix-love`,
  - Phase 2 `couchmix-web` (including a real Godot 4 or Construct HTML5 gamepad
    game with WebGL2 + WebAudio).
- Bluetooth pad hot-plug and mid-game disconnect pause on every runtime.
- Hands-on living-room test: scan QR with a phone to link a real itch.io
  account, download a free curated game, buy a real paid/PWYW homebrew game on
  the phone and watch it auto-download on the TV, play with two controllers,
  unplug Ethernet/turn off Wi-Fi, and verify offline launch and saves.

---

## Decided

- **Per-profile itch.io login + household-shared installed games:** Each local
  profile links its own itch.io account (isolated `0600` OAuth token, own
  *Your itch.io Library* tab and collections), while games downloaded onto the
  console live once in `library/<id>/root/` and are playable by all local
  profiles with separate saves and play history (Switch / physical-cartridge
  model). Per-profile visibility/age filtering stays orthogonal under
  [launcher-features.md](launcher-features.md) Section K.
- **Phase 1 runtime scope:** Ship all Phase 1 runtimes together in one pass
  (`.cmx`, `couchmix-libretro`, `couchmix-tic80`, and `couchmix-love`) rather
  than splitting Phase 1 into sub-phases.

## Verified implementation status (ROCK 5C + offline suite)

- **Gate 0 (`dev/itch-oauth-smoke.py`):** OAuth PKCE verified live against `@Weldloop` (`profile:me`, `profile:owned`, `profile:collections`, `game:view:uploads`, cross-host R2 `206 Partial Content`, and unowned paid gating on `415749`). Awaiting `support@itch.io` approval of `urn:itchio:poll` for TV QR Device Grant.
- **Native ARM64 runtimes verified on Radxa ROCK 5C (Armbian Debian Trixie, 16 KiB `PT_LOAD` aligned, `bwrap` + seccomp + `couchmix-shim.so` Wayland frame heartbeats):**
  - `couchmix-libretro` (`libretro-mgba`, `libretro-gambatte`, `libretro-nestopia`, `libretro-bsnes-mercury-performance`),
  - `couchmix-tic80` + pinned `TIC-80 v1.4.1` (`b3dbd597eecfe6742f64001c2fe5ba6c1afe55d9`) built against system dynamic `libSDL2-2.0.so.0`,
  - `couchmix-love` (`/usr/bin/love-11.5`),
  - `couchmix-web` (WPE WebKit `2.48.3-1` + `wpebackend-fdo-1.0` `1.16.0-1` + in-jail loopback COOP/COEP HTTP server with `WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1` inside Couchmix's outer `bwrap` jail).

- The controller-driven launcher test checks the two rendered QR matrices, navigates the game page, and observes the automatic install request after a simulated purchase. Run `python3 -m unittest tests.test_itch_screens` from `launcher/` with PySide6 installed. The eight 1920×1080 captures are in `docs/design/shots/itch/`.
- Run `python3 console/runner/tests/acceptance/run.py libretro` for the virtual pad, frame pacing, and two-launch SRAM fixture. Run the same command with `web` under a Wayland compositor with EGL for the two-launch localStorage, key release, and web process termination checks. Both fixtures passed on the ROCK 5C using temporary saves. The web fixture used a headless labwc output.
- The built-in Picks catalog contains 34 games and supplements the live itch.io collection. The first signed index matches 25 creator-listed Game Boy uploads by filename and adapter. Each entry records whether the individual upload has passed console testing. Unknown player counts are null and untested boards are omitted. [Published curation index](https://gist.github.com/criccomini/9579a90c77a4da0af97e6184f4d859ee)
- The console verifies the bundled index at startup and refreshes it over HTTPS when Picks opens. A failed refresh preserves the last verified copy. The release signing seed is kept outside the repository. A custom index path and public key continue to select a local index.

---

## Success criteria

### Phase 1
- Couchmix has an approved itch.io OAuth `client_id` with Device Grant working
  end to end.
- A player with only a controller and a phone links their itch.io account via QR
  code, browses a curated collection of 25+ verified games, installs and plays a
  free game in under a minute, and buys a paid game on their phone that
  automatically downloads on the TV.
- Native `.cmx`, homebrew ROMs (`couchmix-libretro`), TIC-80, and LÖVE uploads
  all pass the existing runner contract (heartbeat, Home pause + audio fade,
  Close game, saves, offline relaunch, `bwrap` walls) on both Pi 5 and ROCK 5C.
- Zero OAuth tokens, download keys, or signed URLs appear in logs or exported
  diagnostics.

### Phase 2
- Gamepad-compatible HTML5 `.zip` uploads from itch.io run offline inside the
  sandboxed `couchmix-web` runner at smooth TV frame rates with WebAudio,
  persistent saves in `/save`, and working Home pause/recovery on Pi 5 and
  ROCK 5C.
- Curated controller-to-key mappings let selected keyboard-only HTML5 couch
  games play seamlessly with a gamepad.
- Installed itch.io games can be updated in place without losing profile saves.
- Everything from Milestones 001–021 continues to pass.
