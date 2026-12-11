# Making games for Couchmix

Couchmix runs [HTML and JavaScript games](#web-games) and [native 64-bit
Linux games](#native-games). One web build runs on both ARM consoles and
AMD or Intel PCs. Native games use `arm64` and `amd64` builds respectively.
Develop on your laptop, playtest a folder over SSH, and publish on GitHub.

## Playtest on the TV

1. Flash the image for your board. Complete controller pairing, Wi-Fi,
   TV fit, and profile setup. [Image guide](../image/README.md)
2. Install the Couchmix development kit on your laptop. On the same network,
   use `couchmix find` and `couchmix pair` and approve the laptop on the TV.
   [Development kit](../dev/README.md)
3. Run `couchmix dev` in a ready-to-play web or Linux export. To try the
   native starter, run the following commands.

   ```sh
   couchmix new my-game
   cd my-game
   couchmix dev
   ```

   `dev` rebuilds, syncs the unpacked game over SSH, and plays it. Use
   `couchmix check` to check a build, and `couchmix push` to keep it in the
   library. During a session, `logs`, `stats`, `input`, and `screenshot`
   let you inspect the game from the laptop.

## Game folder

### Web games

Export a static site with `index.html` at its root. Include the JavaScript,
WebAssembly, fonts, sounds and assets the game needs offline. No Couchmix
JavaScript SDK, local server or Electron project is required.

```text
my-game/
  index.html
  game.js
  assets/
  couchmix.json
  cover.png
```

`couchmix.json` and the cover are optional. Use `entry` to start on another
page, for example `"entry": "play/start.html"`. The entry must be a regular
`.html` file inside the game folder. Include actual files instead of links.

```json
{
  "title": "Star Haul",
  "description": "A four-player crystal rush.",
  "players": 4,
  "entry": "index.html",
  "internet": false
}
```

Leave `exec`, `env`, native ELF programs and shared libraries out of a
web build. If both a launch program and `index.html` are present, select
the native program with `exec`, or export a separate web folder without
native binaries and set `entry`. Setting both keys is an error.

Run these commands from the exported folder to validate it, play on a
paired TV, and build a portable archive.

```sh
couchmix check --arch web
couchmix dev
# Press q to leave the playtest.
couchmix pack --arch web
```

#### Browser APIs

- **Graphics and sound.** Use Canvas, WebGL2 and Web Audio. The runtime
  requires hardware WebGL2 and refuses software rendering. WebGPU is
  unsupported. Test on the target device, especially for large textures
  and video. Use Ogg Opus or Vorbis, PCM WAV, FLAC or MP3 for sound and
  WebM with VP9 or AV1 for video. The bundled FFmpeg omits H.264 and AAC,
  even if `canPlayType()` suggests otherwise.
- **Controllers.** Make every screen playable with a controller. Poll
  `navigator.getGamepads()` each frame. Slots 0–3 correspond to P1–P4 and
  an empty slot is `null`. The standard mapping puts the bottom face button
  at `buttons[0]`. Listen for `gamepadconnected` and `gamepaddisconnected`.
  Home belongs to the console. Use `vibrationActuator` where available.
  Rumble strength ranges from 0 to 1. The maximum duration is 5,000 ms.

  ```js
  function rumble(playerIndex) {
    const pad = navigator.getGamepads()[playerIndex]
    return pad?.vibrationActuator?.playEffect("dual-rumble", {
      duration: 150, strongMagnitude: 0.6, weakMagnitude: 0.3
    })
  }
  ```

- **Saves.** Write progress to `localStorage` or IndexedDB during play.
  Couchmix keeps the browser profile under `/save/webdata`, separately
  for each game and player profile. The loopback origin stays the same
  across launches, so saves survive closing and updating the game.
  Local Dev and GitHub releases have separate saves.
- **Loading assets.** The runtime serves the read-only game folder over
  private loopback HTTP. Use relative URLs. Internet access defaults to
  off. Responses set `Cross-Origin-Opener-Policy: same-origin` (COOP) and
  `Cross-Origin-Embedder-Policy: require-corp` (COEP) for cross-origin
  isolation. Even with internet enabled, remote resources need suitable
  CORS or Cross-Origin-Resource-Policy headers.
- **Browser restrictions.** The game runs in a single fullscreen window.
  Node globals, popups, external navigation, downloads and file pickers
  are unavailable. Use `console.log()` and `couchmix logs` for debugging.
  Uncaught exceptions and unhandled rejections appear in the game log.

The [web probe](../console/web-runtime/probe/) exercises rendering, sound,
controller events, rumble and saves. To try it from this checkout, run
`couchmix push console/web-runtime/probe --launch`.

#### First install and offline play

The first web game installation downloads a shared Electron runtime to
the console's persistent data partition. The current bundle takes about
105 MiB to download and 295 MiB installed. Allow room for both during
installation, in addition to the game and the 256 MiB free-space reserve.
Other web games reuse the runtime. It changes only when a Couchmix OS
release selects a new version. If the required version is missing after
an OS update, the console downloads it on the next web install or launch.
Connect once to finish that step before playing offline.

A console without internet access can still receive the runtime from
`couchmix dev`, `run` or `push` over the local network. The kit asks the
console which release, architecture, size and SHA-256 it requires, checks
the laptop cache, and downloads the bundle if needed. The console verifies
the transfer before installation. If both devices are offline, the matching
bundle must already be installed or cached. [Kit cache locations](../dev/README.md#web-games)

### Native games

Put the executable at the root or in `bin/`, mark it executable, and
keep its assets and bundled libraries in the project. Couchmix finds a
single executable automatically. For multiple executables, startup
arguments, or custom metadata, add `couchmix.json` at the root. A
startup script needs a Unix shebang and an interpreter available on the
console. The executable and its bundled libraries must target the same architecture.

```text
my-game/
  bin/game
  assets/
  lib/
  couchmix.json
  cover.png
```

```json
{
  "title": "Star Haul",
  "description": "A four-player crystal rush.",
  "players": 4,
  "exec": ["bin/game", "--fullscreen"],
  "env": {"GAME_DATA": "/app/assets"},
  "internet": false
}
```

The manifest is optional and can contain up to 64 KiB of JSON. `exec` is
an argument list whose first element is a path within the game folder.
Use `env` for game-specific variables. Couchmix supplies the session,
library search paths, display, sound, and writable directories. Put
`cover.png` or `cover.jpg` at the root for the game's tile. The title
defaults to the repository or local folder name.

## Publish on GitHub

Publish one `my-game-web.tar.gz` for all consoles, native archives named
`my-game-linux-arm64.tar.gz` and `my-game-linux-amd64.tar.gz`, or a mix on
one public release. Each console prefers its own native build and falls
back to the web build. The store also recognizes `-html5` as a web suffix
and accepts `.zip` in place of `.tar.gz`.

1. Run `couchmix init` in the game's repository. It detects the kind of
   project and writes any missing `couchmix-dev.json`, `couchmix.json`
   and `.github/workflows/release.yml` files. `couchmix new` projects
   already have a manifest and release workflow.

   | Detected by | Project | The release workflow |
   |---|---|---|
   | `build.py` | Couchmix starter | Runs `build.py` in the Couchmix SDK container |
   | `CMakeLists.txt` | CMake (C/C++: SDL, raylib, SFML, ...) | CMake and Ninja in the SDK container |
   | `Makefile` | Make (C/C++) | `make` in the SDK container |
   | `Cargo.toml` | Rust (Bevy, macroquad, SDL, ...) | `cargo build --release` on each native runner |
   | `go.mod` | Go (Ebitengine, raylib-go, ...) | `go build` with cgo on each native runner |
   | `build.zig` | Zig | `zig build` for each Linux GNU target |
   | `project.godot` | Godot 4 | A headless export with the matching Linux export preset |
   | `game.project` | Defold | `bob.jar` with the matching Linux platform |
   | `*.csproj` | .NET (MonoGame, FNA, Raylib-cs) | A self-contained publish for `linux-arm64` and `linux-x64` |
   | `index.html`, `package.json` or manifest `entry` | Web | One Linux runner releases the static folder or builds with npm and releases `dist/` |
   | anything else | A ready-to-run folder, LÖVE, scripts | Releases the folder as it is, or after `couchmix-dev.json`'s build |

   Choose one with `--template`. For Godot, add Linux export presets named `Linux ARM64` and
   `Linux x86_64`, each configured with its corresponding architecture.
   Unreal Engine is too large for GitHub's free runners, so export locally
   and run `couchmix release --upload --dir` with the packaged folder.
2. Commit, push, and make the repository public. Add the `couchmix-game`
   topic so the TV's Search and Discover find it.
   Add `--add-topic` to the release command to do this from the kit.
3. Run `couchmix release v0.1.0`. It checks that the work is committed,
   tags the commit, and pushes the tag. The workflow then builds,
   validates and publishes the release. Without a release workflow, or with
   `--upload`, the kit builds and uploads from your computer with the
   [GitHub CLI](https://cli.github.com). `--dry-run` shows what would
   happen.
4. On the TV, open Search and enter the repository's `owner/repo`, or
   find it by keyword. Open its game page, install the release, and play.
   Players update from the same page when a newer release is available.

`couchmix pack` builds the same asset locally without publishing it.
Use `--dir dist` when the build leaves the game in another folder. The
root's `couchmix.json` and cover are added when that folder has none.
Packing refuses a build the console would refuse, such as one for the
wrong architecture, an ARM64 program with only 4 KiB alignment, or a link
outside the game. It warns when several programs could start the game
and `couchmix.json` doesn't set `exec`, since players then have to
choose one. It writes a reproducible `.tar.gz` that keeps
executable permissions, including from Windows. Keep `couchmix.json`
and `cover.png` at the repository root as well: the TV reads them from
there for its store preview before installing.

Use `--arch web`, `--arch arm64` or `--arch amd64` with `check`, `pack`, or
`release --upload` to build and validate a specific target. The default,
`auto`, detects the HTML entry or inspects the built ELF files. For a script-only game,
it uses `COUCHMIX_ARCH` or the host architecture. During `couchmix dev`,
the CLI reads the console's architecture and sets `COUCHMIX_ARCH` for the build.

### Release workflows

`couchmix init --template web` writes a single-runner workflow ending
in `couchmix/release-action@v1` with `arch: web`. For a project with a
`build` script in `package.json`, it runs `npm ci` with a lockfile or
`npm install` without one, then `npm run build`. The action expects
`dist/index.html`. Adjust `dir` if your bundler uses a different output
folder. Keep paths in `couchmix.json` relative to that folder.

To package a local npm build and then publish it directly from your
computer, use the following commands.

```sh
npm run build
couchmix pack --arch web --dir dist --no-build
couchmix release v0.1.0 --upload --arch web --dir dist --no-build
```

Native workflows run a build for each CPU. This example uses CMake.

```yaml
on:
  push:
    tags: ['v*']
permissions:
  contents: write
jobs:
  release:
    strategy:
      fail-fast: false
      matrix:
        include:
          - {arch: arm64, runner: ubuntu-24.04-arm}
          - {arch: amd64, runner: ubuntu-24.04}
    runs-on: ${{ matrix.runner }}
    container: ghcr.io/couchmix/sdk:v1
    steps:
      - uses: actions/checkout@v4
      - name: Build
        run: |
          cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
          cmake --build build
          install -D -m 755 build/my-game dist/bin/my-game
      - uses: couchmix/release-action@v1
        with:
          dir: dist
          arch: ${{ matrix.arch }}
```

The action checks the game as the console does, packs it, and publishes
it on the tag's GitHub Release. It's a Docker action that runs in the
Couchmix SDK image, so it follows any Linux job, whatever built the game.
Its inputs are `dir` (the built game; the repository root by default),
`arch` (`auto`, `web`, `arm64`, or `amd64`), `asset-name` (a `.tar.gz` name identifying the target),
`tag` (the pushed tag by default), `prerelease` (`auto`, `true`, or
`false`), `generate-notes`, and `token`. Its outputs are `tag`,
`prerelease`, `url`, `asset`, and `sha256`. Re-running a failed job
finishes the same release.

The Couchmix SDK image, `ghcr.io/couchmix/sdk:v1`, holds Debian
trixie's development files for every library the console provides, a C
and C++ toolchain, CMake, Ninja, and the `couchmix` CLI. Its
`linux/arm64` and `linux/amd64` variants use the native compiler by
default. Both include a cross compiler and target libraries for the other CPU.
On an ARM64 laptop, run `python3 build.py --arch amd64` for a PC console.
On AMD64, use `--arch arm64` for an ARM console. For CMake cross builds,
pass `-DCMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/x86_64-linux-gnu.cmake`
or `-DCMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/aarch64-linux-gnu.cmake`
for the desired target. Jobs run as root in the SDK, so a build that needs another
Debian trixie package can `apt-get install` it in a step first. The
starter's `build.py` compiles in this image when Docker or Podman is
installed.

### Pre-releases

A tag with a hyphen, such as `v0.2.0-beta.1` or `v1.0.0-rc.1`, publishes
a GitHub pre-release. To choose otherwise, upload from your computer
with `couchmix release --upload --prerelease` (or `--no-prerelease`).
When a release workflow builds the tag, the hyphen decides. Players on
the Stable channel
keep getting stable releases. Their game page notes a newer pre-release
quietly, without offering it as an update. A player opts in for every
game in Settings › Storage › Pre-releases, or for one game with Release
channel on its game page. Switch version on the game page installs any
of the recent releases, including an older one. A game whose only
release is a pre-release can still be found and installed this way.

Couchmix orders releases by [Semantic Versioning](https://semver.org).
`v1.0.0` follows `v1.0.0-rc.2`, and a later `v0.1.1` hotfix doesn't
outrank `v0.2.0-beta.1`. Use SemVer tags. Other tags fall back to their
publication order. Each game has one installed version. Saves and shared
data are kept across versions and channels, so a pre-release that changes
the save format should still read older saves.

The console needs room for both the downloaded archive and the unpacked
game, plus 256 MiB of free space. During an update, the installed version
also stays on disk until the new one is ready. A release can contain up to
32,768 entries, including directories.

## Runtime libraries

The following libraries are available to native games. Web games use the
[browser APIs](#browser-apis) provided by the shared runtime.

Couchmix provides Debian trixie's native SDL2, SDL3, EGL, GLES, desktop GL,
Vulkan, GBM, OpenAL, PulseAudio, ALSA, and PipeWire libraries. SDL2 image,
mixer, TTF and net and SDL3 image and TTF are included. Bundle additional
libraries your engine needs in `lib/`. The native QA programs are small
working SDL2, SDL3, and GLES examples. [Package list](../console/pi/steps/packages.sh) · [Examples](../console/carts)

Both architectures support static binaries and the native glibc dynamic loader. AMD64 uses 4 KiB pages.
Keep ELF load segments compatible with the Pi's 16 KiB pages. For a toolchain that
defaults to 4 KiB alignment, link with `-Wl,-z,max-page-size=16384`.

Normal launches use no preload. With developer backtraces enabled, the console
can load its crash tracer into dynamically linked Local Dev games.

## Files, saves, and networking

Native games can access these paths directly. Web games load assets by
URL and use browser storage.

| In the game | Lifetime and purpose |
|---|---|
| `/app` | Read-only game files and working directory. `/app/lib` is on the library search path. |
| `/save` | Writable progress for this game and profile. Also `$HOME` and `$COUCHMIX_SAVE_DIR`. |
| `/data` | Writable downloads for this game, shared by its profiles. Also `$COUCHMIX_DATA_DIR`. |
| `/tmp` | Temporary storage for this launch. Mesa's persistent shader cache is managed separately. |

Couchmix syncs settled saves to disk. Store progress in `/save` and downloaded
assets in `/data`. Both can grow with available disk space. Saves have no
file-count limit. Shared downloads can contain up to 100,000 entries per game.
Players can clear saves and shared downloads independently on the game page.

The console stops a game if it detects growth in saves, shared downloads, or
shader cache while less than 256 MiB is free. To budget a download, use
`statvfs("/data")` and subtract that reserve from `f_bavail * f_frsize`.
Downloads should handle interruptions, including the player pressing Home
during a transfer. An oversized shader cache can be cleared after exit.

The game runs in bubblewrap with a seccomp filter. Its internet setting
controls outbound public IPv4 TCP and UDP with isolated DNS. Set `internet`
to select the game's initial preference. Players can change it on the
game page. A game should handle offline use and interrupted transfers.

On the console, `dev:<slug>` and `github:<owner>/<repo>` identify builds.
Profile saves live under `~/couchmix/saves/<profile>/<source>/…` and
shared data under `~/couchmix/data/<source>/…`. A local build and a
published release have separate identities.

## Targeting different boards

Console GPUs and memory budgets vary by device. A game scope
reserves 512 MiB of system memory for the console and uses the remaining
budget for the game. For native games the supervisor exports `COUCHMIX_MEMORY_MAX` in bytes,
`COUCHMIX_HARDWARE_TIER`, and `COUCHMIX_PREFERRED_GRAPHICS` so the game
can choose quality settings. The headless simulator uses software rendering.
Check performance on the target board and TV. The web runtime requires
hardware acceleration. For a web game, omit `hardware.graphics` unless
you need to check a native graphics API. The hardware check understands
`gles`, `gl` and `vulkan`.

Optional `hardware` metadata declares minimum memory and graphics APIs.
For example, the following game needs 768 MiB and supports either GLES 3.1
or Vulkan 1.2.

```json
{
  "hardware": {
    "memory_mb": 768,
    "graphics": {"gles": "3.1", "vulkan": "1.2"},
    "tier": "standard"
  }
}
```

## Display, input, and lifecycle

- Native games draw fullscreen through Wayland. On a 4K TV the regular game surface
  is 1920×1080. Draw at the reported window size.
- Up to four controllers appear in player order. The bottom face button
  is A. Use SDL controller and rumble APIs in native games and the
  Gamepad API in web games. Sound goes to
  PipeWire through its PulseAudio interface.
- Home pauses the game and shows RoomGlass. A controller disconnect also
  pauses play. The console fades game audio and freezes the game processes.
  On resume, allow for time spent paused when computing elapsed time.
- RoomGlass clears the launching screen when the game's first window maps.
  Players can cancel a slow launch with B or close a stalled game from Home.
- On Close game, native games should handle SDL's quit event or a
  window close, save, and exit promptly. Web games should commit progress
  during play. Test the save path by closing and relaunching, and test
  Home and Resume with audio playing.
