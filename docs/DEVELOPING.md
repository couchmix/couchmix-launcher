# Making games for Couchmix

Couchmix runs native Linux aarch64 games on the Raspberry Pi 5 and the
Radxa ROCK 5C. Develop on your laptop, playtest a folder over SSH, and
publish a Linux ARM64 release on GitHub when you're ready for players.

## Playtest on the TV

1. Flash the image for your board. Complete controller pairing, Wi-Fi,
   TV fit, and profile setup. [Image guide](../image/README.md)
2. Install the Couchmix development kit on your laptop. On the same network,
   use `couchmix find` and `couchmix pair` and approve the laptop on the TV.
   [Development kit](../dev/README.md)
3. Start with the native starter or use your own engine's Linux ARM64 export.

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

Put the executable at the root or in `bin/`, mark it executable, and
keep its assets and bundled libraries in the project. Couchmix finds a
single executable automatically. For multiple executables, startup
arguments, or custom metadata, add `couchmix.json` at the root. A
startup script needs a Unix shebang and an interpreter available on the
console. Native binaries must target Linux aarch64.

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

1. Create a public repository. Add the `couchmix-game` topic for Discover.
   Keep the optional cover and `couchmix.json` at the repository root for
   previews.
2. Build a release for Linux aarch64 against Debian trixie's runtime.
   Package the **contents** of the playable folder. For example, with
   the finished build under `dist/game/`, use the following command.

   ```sh
   tar -czf dist/my-game-linux-arm64.tar.gz -C dist/game .
   ```

3. Attach `my-game-linux-arm64.tar.gz` or `my-game-linux-arm64.zip` as
   an asset on a published GitHub Release. Use the release workflow in
   a new starter project to automate the build. Preserve Unix executable
   permissions in the release.
4. On the TV, open Search and enter the repository's `owner/repo`.
   Open its game page, install the release, and play. Keyword search and
   Discover use the anonymous GitHub API. Players can update from the same
   game page when a newer release is available. Profile saves and shared
   data stay with the repository across releases.

The console needs room for both the downloaded archive and the unpacked
game, plus 256 MiB of free space. During an update, the installed version
also stays on disk until the new one is ready. A release can contain up to
32,768 entries, including directories.

## Runtime libraries

Couchmix provides Debian trixie's aarch64 SDL2, SDL3, EGL, GLES, desktop GL,
Vulkan, GBM, OpenAL, PulseAudio, ALSA, and PipeWire libraries. SDL2 image,
mixer, TTF and net and SDL3 image and TTF are included. Bundle additional
libraries your engine needs in `lib/`. The native QA programs are small
working SDL2, SDL3, and GLES examples. [Package list](../console/pi/steps/packages.sh) · [Examples](../console/carts)

Static AArch64 Linux binaries and dynamically linked glibc binaries are both supported.
Keep ELF load segments compatible with the Pi's 16 KiB pages. For a toolchain that
defaults to 4 KiB alignment, link with `-Wl,-z,max-page-size=16384`.

Normal launches use no preload. With developer backtraces enabled, the console
can load its crash tracer into dynamically linked Local Dev games.

## Files, saves, and networking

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

The Pi 5 and ROCK 5C have different GPUs and memory budgets. A game scope
reserves 512 MiB of system memory for the console and uses the remaining
budget for the game. The supervisor exports `COUCHMIX_MEMORY_MAX` in bytes,
`COUCHMIX_HARDWARE_TIER`, and `COUCHMIX_PREFERRED_GRAPHICS` so the game
can choose quality settings. The headless simulator uses software rendering.
Check performance on the target board and TV.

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

- Draw fullscreen through Wayland. On a 4K TV the regular game surface
  is 1920×1080. Draw at the reported window size.
- Up to four controllers appear in player order. The bottom face button
  is A. Use normal SDL controller and rumble APIs. Sound goes to
  PipeWire through its PulseAudio interface.
- Home pauses the game and shows RoomGlass. A controller disconnect also
  pauses play. The console fades game audio and freezes the game processes.
  On resume, allow for time spent paused when computing elapsed time.
- RoomGlass clears the launching screen when the game's first window maps.
  Players can cancel a slow launch with B or close a stalled game from Home.
- On Close game, handle SDL's quit event or a window close, save, and
  exit promptly. Test the save path by closing and relaunching, and test
  Home and Resume with audio playing.
