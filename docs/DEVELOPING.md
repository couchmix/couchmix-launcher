# Making games for Couchmix

Couchmix Launcher turns a Raspberry Pi 5 or a Radxa ROCK 5C into a game
console for the TV. It doesn't come with games: you make them, with any
engine that builds for 64-bit ARM Linux, and put them on the console
yourself. This guide is the contract between your game and the console:
what a cartridge is, what the game can count on, what it can't do, and
how to get it onto the TV while you work on it.

## The short version

1. Build your game for **aarch64 Linux** (or export a **Godot 4** pack).
2. Put it in a directory with a `manifest.json` (below), and pack it:
   `dev/couchmix-pack DIR -o game.cmx`.
3. Get it onto the console, by any of:
   - **A link.** Host the `.cmx` on any http(s) server. On the TV: **Add a
     game > Enter a game link**.
   - **LAN Drop.** On the TV: **Add a game > Send a file from phone or
     PC**. Scan the QR code, or open the address it shows, and drop the
     `.cmx` on the page.
   - **Developer mode.** `couchmix-dev push game.cmx --launch`, or
     `couchmix-dev run --watch` to rebuild and relaunch on every change
     ([dev/README.md](../dev/README.md)).
4. Press Home on the controller at any time to come back to the launcher.

## The cart

A cart is a zip, stored or deflate, of a directory tree. There are two
kinds.

### Native carts (any engine)

The game is its own program. Use this for SDL, raylib, Bevy, Love2D or
Defold exports, your own engine, or a Godot export template you built
yourself.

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

- `runtime` is `"couchmix-1"`, the default when it's left out.
- `exec` is the command line. Its first item is a path inside the cart,
  and it may have at most 32 items.
- `env` holds up to 32 variables of the game's own. It can't set what the
  console sets (`LD_*`, `XDG_*`, `WAYLAND_*`, `PULSE_*`, `COUCHMIX_*`,
  `HOME`, `PATH`, the `SDL_*` keys the jail sets, Mesa's cache).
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

### Godot carts

A Godot 4 project needs no program of its own: export a `.pck`, and the
console runs it on its own copy of the official Godot 4.7 export template.

```json
{
  "couchmix": 1,
  "name": "Lava Sumo",
  "runtime": "couchmix-godot",
  "adapter": "godot-4",
  "payload": "payload/game.pck",
  "renderer": "mobile",
  "players": 4
}
```

- The cart is `manifest.json`, an optional cover, and `payload/` holding
  the `.pck` (at most 1 GiB). Nothing else is allowed outside `payload/`.
- `renderer` is optional and is only a request: `compatibility` (GLES 3),
  `mobile` (Vulkan) or `forward_plus` (Vulkan). The console grants it up
  to what the board allows ([runner/renderer.py](../console/runner/renderer.py)).
  The ROCK 5C defaults to `mobile`; the Pi 5, boards with less than
  1.5 GiB and unknown boards get `compatibility`. `forward_plus` is only
  granted on Vulkan boards with 3 GiB or more. If a Vulkan renderer can't
  start, Godot falls back to GL.
- Godot's `user://` is under `/save`, so `ConfigFile` and `FileAccess`
  saves just work.
- [console/carts/godot](../console/carts/godot/) is a working project: it
  draws, plays a tone, reads the pads and saves.

### Fields both kinds share

| Field | Meaning |
|---|---|
| `couchmix` | The cart format. Always `1`. |
| `name`, `version`, `creator`, `description` | The game's page. Without `name`, the link's file name is used. |
| `cover` | A PNG or JPEG in the cart, for the tile and the page. |
| `players` | How many play at once. Over 1 puts the game on the Couch Co-op shelf. |
| `save.max_bytes` | The most `/save` may hold: 64 MiB by default, 256 MiB at most. |
| `native_scale` | `true` to see a 4K TV as 3840x2160 instead of 1920x1080 (below). |

No cart can name network endpoints: every game runs offline.

## What the game runs in

Every game, native or Godot, runs in the same jail (bubblewrap and a
seccomp filter):

- **Its files:** the cart's tree at `/app`, read-only. The working
  directory is `/app`.
- **Its saves:** `/save` is the game's own directory for the active
  profile, writable (`$HOME` too, and `COUCHMIX_SAVE_DIR`). The console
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

## What a native cart can count on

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

Developer mode is the fast loop. Turn it on from Settings > About (press A
on the version line 7 times), or from Home's **Get started** tile on a
console with nothing installed. Then use `couchmix-dev` from your computer:

```sh
couchmix-dev init --build ./build.sh --cart build/cart   # once, in your project
couchmix-dev run --watch      # build, push, play; again on every change
couchmix-dev logs             # what the game prints, and the console's lines about it
couchmix-dev stats            # fps, frame time, memory, size drawn at
```

`couchmix-dev up` runs the same console in Docker on a Mac, played over
Screen Sharing with the keyboard as player 1.
[dev/README.md](../dev/README.md) has the details, and covers working on a
hardware console.

## Why a cart is refused

The game's page says why, in a sentence. The reasons:

| Reason | What to fix |
|---|---|
| `bad_elf` | Not an aarch64 ELF, the wrong loader, or segments not aligned for 16 KiB pages (in the program or a `lib/*.so*`). |
| `static_binary` | Link dynamically. |
| `bad_exec` | `exec` (or `payload`) doesn't name a file in the cart. |
| `bad_env` | `env` sets something the console owns. |
| `bad_tree` | A symlink, a special file, or (in a Godot cart) a file outside `payload/`. |
| `runtime_unsupported` | A `runtime` other than `couchmix-1` or `couchmix-godot`. |
| `manifest_damaged` | `manifest.json` isn't valid, or has a field of the wrong kind or of the other runtime's. |
| `missing_library` | The program needs a library neither the console nor `lib/` has. |
| `save_too_large` | `/save` went over `save.max_bytes`. |
| `file_too_large`, `too_large` | A file over 512 MiB (a native program over 256 MiB), or a cart over 16 GiB. |
