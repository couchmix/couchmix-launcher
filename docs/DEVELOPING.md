# Making games for Couchmix

Couchmix Launcher turns a Raspberry Pi 5 or a Radxa ROCK 5C into a game
console for the TV. It doesn't come with games: you make them, with any
engine that builds for 64-bit ARM Linux, and put them on the console
yourself. This guide is the contract between your game and the console:
what a cartridge is, what the game can count on, what it can't do, and
how to get it onto the TV while you work on it.

## The short version

1. Build your game for **aarch64 Linux**, with any engine.
2. Put it in a directory with a `manifest.json` (below), and pack it:
   `dev/couchmix-pack DIR -o game.cmx`.
3. Get it onto the console, by any of:
   - **A link.** Host the `.cmx` on any http(s) server. On the TV: **Add a
     game > Enter a game link**.
   - **LAN Drop.** On the TV: **Add a game > Send a file from phone or
     PC**. Scan the QR code, or open the address it shows, and drop the
     `.cmx` on the page.
   - **Developer mode**, on from the console's first boot. On your
     computer, on the same network: `couchmix-dev find`, `couchmix-dev
     pair` (choose Allow on the TV), then `couchmix-dev push game.cmx
     --launch`, or `couchmix-dev run --watch` to rebuild and relaunch on
     every change ([dev/README.md](../dev/README.md)).
4. Press Home on the controller at any time to come back to the launcher.

## The cart

A cart is a zip, stored or deflate, of a directory tree: your game's own
program and whatever it reads. Every engine ships the same way: SDL,
raylib, Bevy, LÖVE, Defold, Godot, or your own.

```
manifest.json
cover.png          optional: shown on the game's tile and page
bin/game           the program: an aarch64 ELF, dynamically linked
lib/*.so*          libraries the game ships (optional)
assets/...         anything else the game reads
```

```json
{
  "couchmix": 1,
  "name": "Blocks",
  "version": "1.2.0",
  "creator": "You",
  "description": "A falling-blocks game for up to four players.",
  "cover": "cover.png",
  "players": 4,
  "exec": ["bin/game", "--fullscreen"],
  "env": {"GAME_DATA": "/app/assets"},
  "save": {"max_bytes": 67108864}
}
```

| Field | Meaning |
|---|---|
| `couchmix` | The cart format. Always `1`. |
| `exec` | The command line. Its first item is the program, a path inside the cart; at most 32 items. |
| `env` | Up to 32 variables of the game's own (below). |
| `runtime` | `"couchmix-1"`, the default: the libraries the game can count on (below). |
| `name`, `version`, `creator`, `description` | The game's page. Without `name`, the link's file name is used. |
| `cover` | A PNG or JPEG in the cart, at most 8 MiB, for the game's tile and its page (a dev cart's tile too). Without one, the tile draws its own. |
| `players` | How many play at once. Over 1 puts the game on the Couch Co-op shelf. |
| `save.max_bytes` | The most `/save` may hold: 64 MiB by default, 256 MiB at most. |
| `native_scale` | `true` to see a 4K TV as 3840x2160 instead of 1920x1080 (below). |

- The program must be an **ELF64 aarch64 executable, dynamically linked**
  with `/lib/ld-linux-aarch64.so.1` as its interpreter. Static binaries
  are refused, because the console sees a game's frames through the
  libraries it loads.
- Every loadable segment must be aligned for **16 KiB pages**, because
  the Pi 5's kernel uses them. Link with `-Wl,-z,max-page-size=16384`;
  aarch64 toolchains default to 64 KiB, which also works. The same rule
  applies to every `lib/*.so*`.
- `lib/` is on the game's `LD_LIBRARY_PATH`, so ship whatever the console
  doesn't have (below) there.
- `env` can't set what the console sets (`LD_*`, `XDG_*`, `WAYLAND_*`,
  `PULSE_*`, `COUCHMIX_*`, `HOME`, `PATH`, the `SDL_*` keys the jail sets,
  Mesa's cache).
- Your game picks its own renderer: GLES, desktop GL or Vulkan are all
  there. The ROCK 5C's Mali-G610 runs Vulkan well; the Pi 5's is better
  with GLES.

[console/carts](../console/carts/) has small examples in C (SDL2, SDL3,
GLES). An engine's Linux arm64 export is packed like any program: its
binary is the program in `exec`, with the files it loads beside it.

## What the game runs in

Every game runs in the same jail (bubblewrap and a seccomp filter):

- **Its files:** the cart's tree at `/app`, read-only. The working
  directory is `/app`.
- **Its saves:** `/save` is the game's own directory for the active
  profile, writable. It's the game's `$HOME` too (and `COUCHMIX_SAVE_DIR`),
  so an engine that saves under `~/.local/share` (Godot's `user://`, say)
  saves there. The console
  watches it: each change that settles is synced to the card, and going
  over `save.max_bytes` (or 10,000 files) ends the game. Clear save in the
  game's options moves it aside.
- **Caches:** `/tmp` is a 256 MiB tmpfs that's emptied after every run.
  Mesa's shader cache persists between runs on its own, so don't
  duplicate it into `/save`.
- **No network:** the game has no network interfaces but its own loopback.
- **No other files:** nothing from the console's home directory, no other
  game's files, and no devices but the GPU, the game's pads and sound.
- **Memory:** each game gets a systemd scope whose `MemoryMax` scales with
  the board's RAM: about 1.2 GiB on 2 GB boards, about 3 GiB on 4 GB
  boards, and at most 3.5 GiB above that. A game that goes over is killed.

## What a cart can count on

The console has Debian trixie's aarch64 libraries (the `couchmix-1`
runtime, `PKGS_RUNTIME` in
[console/pi/steps/packages.sh](../console/pi/steps/packages.sh)):

- SDL2 2.32 with SDL2_image, SDL2_mixer, SDL2_ttf and SDL2_net; SDL3 with
  SDL3_image and SDL3_ttf;
- Mesa's EGL, GLES 1 and 2/3, desktop GL with GLU, Vulkan, and GBM;
- OpenAL, PulseAudio's and ALSA's client libraries, and PipeWire's;
- Wayland's EGL, libdecor and xkbcommon, and the X11 client libraries
  GLFW links (`libX11`, `libXext`, `libXi`);
- glibc 2.41 and libstdc++.

Anything else goes in your cart's `lib/`. The easiest way to build against
exactly these is in a `debian:trixie` arm64 container, which runs natively
on Apple silicon. [console/carts](../console/carts/) has small C examples
(SDL2, SDL3, GLES) and the `Makefile` that builds them in the sim image.

## Display, input and sound

- **Display:** a Wayland compositor (labwc), fullscreen. On a 4K TV the
  console runs at scale 2, and a game sees a **1920x1080** screen unless
  its manifest sets `native_scale`. Draw at your window's size.
  `couchmix-dev stats` shows the size you draw at.
- **Controllers:** up to four, as evdev devices that SDL, GLFW and Godot
  see as ordinary pads, in player order: pad index 0 is player 1. The
  bottom face button is A, whatever is printed on it. Rumble works through
  the usual force-feedback calls. Keyboards reach the game through the
  compositor.
- **Home is the console's.** Home pauses the game and shows the launcher
  over it, and the game never sees the button. A pad that disconnects
  pauses the game too.
- **Sound:** PulseAudio (through PipeWire). SDL2, SDL3, OpenAL and Godot
  all use it as they are.

## Lifecycle

- **Launch:** the game has 15 s to show its first frame, or it's ended as
  a failed launch. A game that loads for longer can report progress on
  `COUCHMIX_HEARTBEAT_FD` (`A <load> <us> <done> <total>`, about four times
  a second).
- **Alive:** the console counts the game's frames through
  `eglSwapBuffers`, `vkQueuePresentKHR`, `SDL_GL_SwapWindow` and SDL's
  renderer, and its event pumping while it waits on a still screen. A game
  that does neither for 2 s is ended as hung.
- **Pause:** at Home, the game's next present (or event pump) blocks until
  it's resumed. Its sound fades out and back in. A game doesn't need to do
  anything for this.
- **Quit:** Close game sends SIGTERM, which SDL turns into `SDL_QUIT`. Save
  and exit as you would on a closed window. A game that ignores it is
  killed after 3 s. A game with no SIGTERM handler (GLFW-based engines)
  has its window closed instead.
- **Exit:** when the game exits, the launcher comes back. A non-zero exit
  or a crash is shown on the game's page, with the reason.

## Working on a game

Developer mode is the fast loop, and it's on from a console's first boot
(Settings > About > **Developer mode** turns it off, and on again). Plug the
console in, go through first-time setup on the TV and join it to your
Wi-Fi, then use `couchmix-dev` from your computer (macOS or Linux, with
`python3` 3.9 or later), on the same network:

```sh
couchmix-dev find             # the consoles on this network, and what to do next with each
couchmix-dev pair             # the TV asks to allow this computer: type its code here, then Allow
couchmix-dev init --build ./build.sh --cart build/cart   # once, in your project
couchmix-dev run --watch      # build, push, play; again on every change
couchmix-dev logs             # what the game prints, and the console's lines about it
couchmix-dev stats            # fps, frame time, memory, size drawn at
```

Pairing is once per computer: the TV shows a 6-digit code, `pair` checks
it against its own, and only when they match does it tell you to choose
Allow. After that the console is your default, found by its id wherever
the network puts it. `couchmix-dev init --agents` tells a coding agent in
your project how to do all of this (`find --json`, then pair with the code
you read it from the TV, then push).

`couchmix-dev up` runs the same console in Docker, played over VNC (Screen
Sharing on a Mac) with the keyboard as player 1.
[dev/README.md](../dev/README.md) has the details, and covers working on a
hardware console.

## Updating a published game (`game.json`)

The console identifies each downloaded game by a hash of the URL you added
in **Enter a game link**, and keeps the game's `/save` data under that ID:

- **Direct `.cmx` URL:** publish a new cartridge at the same URL with a new
  `ETag` or `Last-Modified`. Choosing **Check for updates** and **Update**
  downloads the new cartridge, validates it, swaps it into place
  atomically, clears the old shader cache, and leaves `/save` untouched.
- **Bundle index (`game.json`):** give players a stable `game.json` URL so
  `.cmx` files themselves can live at immutable versioned filenames:

```json
{
  "couchmix_bundle": 1,
  "release": 2,
  "name": "Blocks",
  "version": "1.2.0",
  "creator": "You",
  "description": "A falling-blocks game for up to four players.",
  "cart": {
    "url": "blocks-1.2.0.cmx",
    "sha256": "<64 lowercase hex chars>",
    "size": 12345678
  }
}
```

| Field | Meaning |
|---|---|
| `couchmix_bundle` | The bundle format. Always `1`. Unknown top-level keys are ignored for forward compatibility. |
| `release` | Optional positive whole number used for monotonic downgrade protection (a smaller `release` than installed is refused). |
| `name`, `version`, `creator`, `description` | Optional display metadata shown when a field is not set in `manifest.json`. |
| `cart.url` | Required URL to the `.cmx` cartridge. A relative URL uses the last URL without a query string in the index's redirect chain, including the requested URL. If every URL has a query string, it uses the final URL. An HTTPS bundle cannot point to an HTTP cartridge. |
| `cart.sha256` | Required 64-character hex SHA-256 checksum verified against the downloaded `.cmx`. |
| `cart.size` | Optional positive byte length checked against the server and download size. |

`dev/couchmix-pack` can generate `game.json` alongside your cartridge:

```sh
dev/couchmix-pack DIR -o dist/blocks-1.2.0.cmx --write-bundle dist/game.json --release 2
```

Pass `--cart-url https://cdn.example.com/blocks-1.2.0.cmx` when hosting the
`.cmx` on a separate URL from `game.json` (defaults to the `.cmx` basename).
An absolute cartridge URL also works when a short link redirects to a CDN
index such as `game.json?rev=2` and the cartridge lives on the CDN.

For GitHub Releases, upload both files to the same release and give players
`https://github.com/OWNER/REPO/releases/latest/download/game.json`.
The relative cartridge name resolves against the tagged release.

Updating via `Check for updates` -> `Update` fails safely if the server
errors, the hash fails, validation fails, or `release` is older than what is
already installed—the previous version stays installed and playable, and `/save`
is never modified.

## Why a cart is refused

The game's page says why, in a sentence. The reasons:

| Reason | What to fix |
|---|---|
| `bad_elf` | Not an aarch64 ELF, the wrong loader, or segments not aligned for 16 KiB pages (in the program or a `lib/*.so*`). |
| `static_binary` | Link dynamically. |
| `bad_exec` | `exec` doesn't name a file in the cart. |
| `bad_env` | `env` sets something the console owns. |
| `bad_tree` | A symlink or a special file in the cart. |
| `runtime_unsupported` | A `runtime` other than `couchmix-1`. |
| `manifest_damaged` | `manifest.json` isn't valid, or has a field of the wrong kind. |
| `bundle_damaged` | `game.json` isn't valid, exceeds 64 KiB, or has an invalid `cart.url` / `cart.sha256` / `release`. |
| `hash_mismatch` | The downloaded `.cmx` byte count or SHA-256 didn't match `game.json`. |
| `rollback` | `game.json` specifies a `release` older than the installed copy. |
| `missing_library` | The program needs a library neither the console nor `lib/` has. |
| `save_too_large` | `/save` went over `save.max_bytes`. |
| `file_too_large`, `too_large` | A file over 512 MiB (the program over 256 MiB), or a cart over 16 GiB. |
