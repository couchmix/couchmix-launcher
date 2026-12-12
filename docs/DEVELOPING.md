# Making games for Couchmix

Couchmix runs [HTML and JavaScript games](#web-games) and [native 64-bit
Linux games](#native-games). One web build runs on both ARM consoles and
AMD or Intel PCs. Native games use `arm64` and `amd64` builds respectively.
Develop on your laptop, playtest a folder over SSH, and publish on GitHub.

## Playtest on the TV

1. Flash the image for your board. Complete controller pairing, Wi-Fi,
   TV fit, and profile setup. [Image guide](../image/README.md)
2. Install the Couchmix development kit on your laptop. On the same network,
   run `couchmix find`. For [game development with parental controls](../dev/README.md#game-development-with-parental-controls),
   run `couchmix pair --development` and approve the laptop on the TV.
   Plain `couchmix pair` requests full console access, including a shell.
3. For an existing game, run `couchmix init` in the game's directory.
   Check that the generated manifest names the right HTML page (`entry`)
   or Linux program (`exec`), then run `couchmix dev`. To start a new
   native game, use the included starter.

   ```sh
   couchmix new my-game
   cd my-game
   couchmix dev
   ```

   `dev` rebuilds, syncs the unpacked game over SSH, and plays it. Use
   `couchmix check` to check a build, and `couchmix push` to keep it in the
   library. During a session, `logs` and `stats` show shared Local Dev
   playtests. Full access also lets you use `input` and `screenshot`.

## Game folder

Every project needs one `couchmix.json` at the repository root, including
for local playtesting. Each game declares one launch target, either
`entry` for a [web game](#web-games) or `exec` for a [native game](#native-games).
Put `cover.png`, `cover.jpg` or `cover.jpeg` in the game folder for its tile.

The manifest holds up to 64 KiB of UTF-8 JSON. The `games` object maps
1 to 64 **slugs** to game entries. Each slug starts with an ASCII letter
or digit and can contain letters, digits, dots, underscores and hyphens,
up to 128 characters. Couchmix lowercases slugs and rejects duplicate
keys, including slugs that differ only by case. `init` and `new` use the
folder name to generate a slug. Changing a slug gives the game a new
identity and separate saves. You can change `title` freely. It defaults
to the slug. Set `players` to a number from 1 to 8 (default 1).

### Content for families

Run `couchmix rate` to add optional content information to a native or web
game. The questionnaire works offline. Include optional features that players
can enable. Type `q` to cancel, or confirm the summary to write the selected
game's `content_rating` in `couchmix.json`.

The field uses [OARS 1.1](https://github.com/hughsie/oars/blob/master/specification/oars-1.1.md)
and accepts `money-advertising` from the [official questionnaire](https://hughsie.github.io/oars/generate.html).
Each value is `unknown`, `none`, `mild`, `moderate` or `intense`. Omitting
the entire field leaves the game unrated. Within a declaration, omitted
attributes mean `none`. Set an attribute to `unknown` when unsure.

Use `couchmix check` to validate your answers. The console identifies this
information as developer-reported. Parents decide which installed releases
can run and which can go online.

### Web games

Export a static site with all the JavaScript, WebAssembly, fonts, sounds
and assets the game needs offline. Couchmix supplies the browser, local
server and controller support. You can use standard browser APIs without
installing an SDK or creating an Electron project.

```text
star-haul/
  index.html
  game.js
  assets/
  couchmix.json
  cover.png
```

Run `couchmix init --template web` in the game folder to generate the
manifest and release workflow. A complete manifest for this game could
look like this.

```json
{
  "games": {
    "star-haul": {
      "title": "Star Haul",
      "description": "A four-player crystal rush.",
      "players": 4,
      "entry": "index.html",
      "internet": false
    }
  }
}
```

Always set `entry`, even for `index.html`. It must name a regular `.html`
file relative to the built game folder, such as `play/start.html`. Omit
`exec` and `env`. Keep native ELF programs, shared libraries and links
out of the web archive.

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
controller events, rumble and saves. Copy it outside this checkout so
the kit reads the probe's own `couchmix.json`. It installs as
`dev:web-probe`. On macOS or Linux, run these commands from the
repository root.

```sh
probe=$(mktemp -d)
cp -R console/web-runtime/probe/. "$probe/"
couchmix push "$probe" --launch
```

#### First install and offline play

The first web game installation downloads a shared Electron runtime to
the console's persistent data partition. The current bundle takes about
105 MiB to download and 295 MiB installed. Allow room for both during
installation, in addition to the game and the 256 MiB free-space reserve.
Other web games reuse the runtime. It changes only when a Couchmix OS
release selects a new version. If the required version is missing after
an OS update, the console downloads it on the next web install or launch.
Connect once to finish that step before playing offline.

With game development access, the console installs the runtime itself.
With full console access, an offline console can receive the runtime from
`couchmix dev`, `run` or `push` over the local network. The kit asks the
console which release, architecture, size and SHA-256 it requires, checks
the laptop cache, and downloads the bundle if needed. The console verifies
the transfer before installation. If both devices are offline, the matching
bundle must already be installed or cached. [Kit cache locations](../dev/README.md#web-games)

### Native games

A single-game repository can keep all the files for its Linux build
together at the root.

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
  "games": {
    "my-game": {
      "title": "Star Haul",
      "description": "A four-player crystal rush.",
      "players": 4,
      "exec": ["bin/game", "--fullscreen"],
      "env": {"GAME_DATA": "/app/assets"},
      "internet": false
    }
  }
}
```

Each native game needs an `exec` array. The first item is the executable's path
relative to the game folder, followed by any startup arguments. Mark
the program executable. A startup script needs a Unix shebang and an
interpreter available on the console. The executable and its bundled
libraries must target the same architecture. Use `env` for game-specific
variables. Couchmix supplies the session, library search paths, display,
sound, and writable directories.

### Several games in one repository

Give each game a key in the same root manifest. Its `path` is a relative
POSIX directory inside the repository and defaults to `.`. In this example,
the first game's executable is `games/pong/bin/play` and its tile uses
`games/pong/cover.png`. The second game starts at `games/snake/index.html`.

```json
{
  "games": {
    "pong":  {"path": "games/pong",  "title": "Pong",  "players": 2, "exec": ["bin/play"]},
    "snake": {"path": "games/snake", "title": "Snake", "players": 4, "entry": "index.html"}
  }
}
```

In an existing Git repository, run `couchmix init` from each game's
directory to add it to the root manifest. Each game keeps its own
`couchmix-dev.json` there for local build and watch settings. A game at
the root skips other games' subdirectories when scanning, syncing, or
packing its source files. Games that use the same directory share its files.

Use `--game <slug>` to select an entry for `dev`, `push`, `check`, `rate`, `pack` or
`release`. Without it, the CLI selects the only game in a single-game
repository. In a multi-game repository, it searches the current directory
and then its parents for the closest game folder. For example, you can
run `couchmix check` from `games/pong/src`. If several games share that
folder, the CLI lists their slugs and asks you to choose one.

```sh
# From the repository root
couchmix check --game pong
couchmix pack --game snake --arch web
couchmix pack --game pong --dir games/pong/dist

# From the game folder
cd games/pong
couchmix dev
couchmix pack --dir dist
```

## Publish on GitHub

Publish `<slug>-web.tar.gz` for both console architectures, or publish
`<slug>-linux-arm64.tar.gz` and `<slug>-linux-amd64.tar.gz` for native
games. Within a release the console prefers its native build and falls
back to the web build for the same slug.

1. Run `couchmix init` in the game's directory. It detects the kind of
   project and writes the manifest entry and a release workflow.
   At the repository root it creates `.github/workflows/release.yml`.
   In a game subdirectory it creates `.github/workflows/release-<slug>.yml`
   at the repository root. `couchmix new` projects already have a workflow
   and manifest.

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
   | Manifest `entry`, `index.html` or `package.json` | Web | One Linux runner packages the static folder or builds with npm and packages `dist/` |
   | anything else | A ready-to-run folder, LÖVE, scripts | Releases the folder as it is, or after `couchmix-dev.json`'s build |

   Choose one with `--template`. For Godot, add Linux export presets named `Linux ARM64` and
   `Linux x86_64`, each configured with its corresponding architecture.
   Unreal Engine is too large for GitHub's free runners, so export locally
   and run `couchmix release v0.1.0 --upload --dir dist` with the packaged folder.
2. Commit the root manifest and each game's cover, push to the default
   branch, and make the repository public. Add the `couchmix-game` topic
   for keyword search and Discover. You can pass `--add-topic` to
   `couchmix release` to do this.
3. Run `couchmix release v0.1.0`. It checks that the work is committed,
   tags the commit, and pushes the tag. The workflow then builds, validates
   and publishes the game. Without a release workflow, or with
   `--upload`, the kit builds and uploads from your computer with the
   [GitHub CLI](https://cli.github.com). `--dry-run` shows what would
   happen.
4. On the TV, enter `owner/repo` in Search for all the repository's games,
   or `owner/repo/slug` for one game. Discover and Search show separate
   tiles for the games in a valid root manifest. Open the game's page to
   install, play or check for updates. The QR code links to the repository.

Keyword search starts with GitHub's results for repositories with the
`couchmix-game` topic. Within each repository, Couchmix shows games whose
slug, title or description matches the search terms. If none match, it
shows all games in that repository. Direct lookups work without the topic.

### What goes into a release

`couchmix pack` builds one game locally without publishing it. By default,
it packages the selected game's files and writes
`build/<slug>-web.tar.gz` or `build/<slug>-linux-<arch>.tar.gz` in that
game's directory. Use `--dir dist` to package a separate build folder.
If that folder has no cover, the kit adds the cover from the game's
directory. A repository that only publishes releases can keep just a cover
in each game's folder and supply the exported builds with `--dir`.

Both the archive and the Local Dev copy contain a root `couchmix.json`
with just the selected entry. The kit drops the repository-relative
`path` and replaces any manifest in the build folder. The unpacked
folder is the game root, so you can run `couchmix check` there directly.
The console checks that the archive contains exactly one game with the
requested slug. Use the exact lowercase filenames shown above.
The console also accepts `<slug>-html5.tar.gz` for a web game. If both
web filenames are present, `<slug>-web.tar.gz` takes precedence.

Packing checks the same files the console will install. It catches a
wrong target architecture, an ARM64 program with only 4 KiB alignment,
or a link outside the game. It writes a reproducible archive with
executable permissions, including from Windows.

Use `--arch web`, `--arch arm64` or `--arch amd64` with `check`, `pack` or
`release --upload` to build and validate a specific target. The default,
`auto`, selects `web` for a manifest with `entry`. For native games, it
inspects the built ELF files or uses `COUCHMIX_ARCH` or the host CPU for
a script-only game. During `couchmix dev`, the CLI sets `COUCHMIX_ARCH`
to the console's CPU architecture for the build.

### Release workflows

Each workflow `couchmix init` writes is a GitHub Actions job that builds
the game and ends with `couchmix/release-action@v1`.

Web workflows run once with `arch: web`. For a `package.json` with a
`build` script, the workflow runs `npm ci` if `package-lock.json` exists
or `npm install` otherwise, then `npm run build`. The action packages
`dist/` by default for these projects. Adjust `dir` if your bundler writes
to another folder. The manifest's `entry` is relative to the contents of
that folder. For example, use `"entry": "index.html"` for `dist/index.html`.

To package a local npm build and then publish it directly from your
computer, run the following commands from the game's folder.

```sh
npm run build
couchmix pack --arch web --dir dist --no-build
couchmix release v0.1.0 --upload --arch web --dir dist --no-build
```

Native workflows build for each CPU. This example uses CMake for a game
at the repository root.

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
          install -D -m 755 build/my-game dist/bin/game
      - uses: couchmix/release-action@v1
        with:
          dir: dist
          arch: ${{ matrix.arch }}
```

The action checks the game as the console does, packs it, and publishes
it on the tag's GitHub Release. It's a Docker action that runs in the
Couchmix SDK image, so it follows any Linux job, whatever built the game.
Its inputs are `game` (the slug), `dir` (defaults to the game's folder),
`arch` (`auto`, `web`, `arm64` or `amd64`), `tag` (the pushed tag by default),
`prerelease` (`auto`, `true`, or `false`), `generate-notes`, and `token`.
Its outputs are `tag`,
`prerelease`, `url`, `asset`, and `sha256`. Re-running a failed job
finishes the same release.

For several games, choose how to tag your releases.

- **Separate versions.** The generated `release-pong.yml` runs on
  `pong/v*` tags and builds in `games/pong`. With that workflow,
  `couchmix release --game pong v0.1.0` pushes `pong/v0.1.0`.
  With `--upload` the CLI uses the tag exactly as supplied, so specify
  `pong/v0.1.0` yourself.
- **Shared versions.** The shared `release.yml` workflow uses `v*` tags.
  Use `couchmix release v1.0.0` with this workflow. The CLI rejects
  scoped tags such as `pong/v1.0.0` before pushing.
  For example, `v1.0.0` can include `pong-linux-arm64.tar.gz`,
  `pong-linux-amd64.tar.gz` and `snake-web.tar.gz`. A game only
  receives an update when the release includes its own matching asset.

Pass `game` explicitly in a multi-game workflow. The action takes the
slug from this input even on a per-game tag. Give `dir` relative to the
repository root when the build runs in a subdirectory.

```yaml
- uses: couchmix/release-action@v1
  with:
    game: pong
    dir: games/pong/dist
    arch: ${{ matrix.arch }}
```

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

By default, a hyphen in the version, as in `v0.2.0-beta.1` or
`pong/v1.0.0-rc.1`, publishes a GitHub pre-release. Hyphens in the slug
have no effect. To choose otherwise when uploading locally, pass
`--prerelease` or `--no-prerelease` to `couchmix release --upload`.
Players on the Stable channel keep getting stable releases. Their game
page mentions a newer pre-release without offering it as an update.
A player opts in for every
game in Settings › Storage › Pre-releases, or for one game with Release
channel on its game page. Switch version on the game page installs any
of the recent releases, including an older one. A game whose only
release is a pre-release can still be found and installed this way.

Couchmix removes the optional `<slug>/` prefix before comparing versions
by [Semantic Versioning](https://semver.org). Keep increasing the version
even when switching tag styles. For example, `pong/v1.0.0` ranks below a
shared `v2.0.0` release of Pong. Use SemVer versions so `v1.0.0` follows
`v1.0.0-rc.2` and a later `v0.1.1` hotfix doesn't outrank `v0.2.0-beta.1`.
If any matching version isn't SemVer, the list uses publication order.
Each game has one installed version. Saves and shared
data are kept across versions and channels, so a pre-release that changes
the save format should still read older saves.

The console checks the repository's 100 most recent releases together.
The version picker shows up to 20 matching releases per game. If 100
newer releases for other games push a game's last release off the list,
it can appear unreleased to new players.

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
game page. For a laptop approved for game development, Local Dev internet
starts off and follows the parent's per-game choice across edits, even
during a temporary unlock. A game should handle offline use and interrupted transfers.

On the console, `dev:<slug>` and `github:<owner>/<repo>/<slug>` identify builds.
Profile saves live under `~/couchmix/saves/<profile>/<source>/…` and
shared data under `~/couchmix/data/<source>/…`. A local build and a
published release have separate identities.

## Targeting different boards

Console GPUs and memory budgets vary by device. A game scope
reserves 512 MiB of system memory for the console and uses the remaining
budget for the game. For native games the supervisor exports
`COUCHMIX_MEMORY_MAX` in bytes, `COUCHMIX_HARDWARE_TIER`, and
`COUCHMIX_PREFERRED_GRAPHICS` so the game can choose quality settings.
The headless simulator uses software rendering.
Check performance on the target board and TV. Web games require hardware
WebGL2. The hardware check understands `gles`, `gl` and `vulkan`. Omit
`hardware.graphics` for web games unless you require a native graphics API.

Optional `hardware` metadata in a game entry declares minimum memory and
graphics APIs. The following game needs 768 MiB and supports either GLES 3.1
or Vulkan 1.2.

```json
{
  "games": {
    "my-game": {
      "exec": ["bin/game"],
      "hardware": {
        "memory_mb": 768,
        "graphics": {"gles": "3.1", "vulkan": "1.2"},
        "tier": "standard"
      }
    }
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
