# @TITLE@

A Couchmix game, started by `couchmix new`. Every controller that's
connected is a little blob on the TV: move with the left stick or the
D-pad, **A** hops (with confetti and a boing), **B** changes colour. A
keyboard is a player too: the arrow keys or WASD move, **Space** or
**Enter** hops, **X** changes colour.

## Play it on the TV

```sh
couchmix dev
```

That plays the game on your paired TV. No TV yet? [First run on a
TV](https://github.com/couchmix/couchmix-launcher/blob/main/dev/README.md#first-run-on-a-tv)
goes from a blank microSD card to this: flash the image, run
`couchmix prepare-card`, boot the console, `couchmix dev`.

Then open `src/main.c`, change something (the title, the colours, how high
they hop) and save: `couchmix dev` rebuilds the game and starts it again.

## Play it on this computer

```sh
python3 build.py --desktop
```

That builds the game for this computer, into `build/desktop/`, and plays it
in a window, with the keyboard or a controller. It needs a C compiler and
SDL3 with pkg-config (on a Mac, `brew install sdl3 pkgconf`; on Debian or
Ubuntu, `sudo apt install gcc libsdl3-dev pkgconf`); it says what's missing
if they aren't there. It's for trying a change quickly: the TV runs the
cart, built for the console as below.

## What's here

| Path | What it is |
|---|---|
| `src/main.c` | The game: C and SDL3 |
| `build.py` | The build: `src/` into `cart/bin/game`, or with `--desktop` into `build/desktop/` |
| `cart/` | The cart: `manifest.json` (its id and name, and the program to run) and `bin/game` |
| `.build-stamp` | Which sources `cart/bin/game` was built from |
| `couchmix-dev.json` | For `couchmix`: the build command, the cart, and what to watch |

## Building

The console runs Linux on 64-bit ARM (aarch64), so the game is built for
that, whatever your computer is. The cart comes with the game built
already, so it plays on the TV before you install anything. Once you change `src/`,
`build.py` needs one of these, and uses the first it finds:

- **Docker or Podman** (on a Mac, Windows or Linux). The first build makes
  a small Debian image with the compiler and SDL3, which takes a minute or
  two. Later builds take a second or so.
- **An aarch64 cross compiler on Linux**, with SDL3 for arm64. On Debian or
  Ubuntu:

  ```sh
  sudo dpkg --add-architecture arm64
  sudo apt update
  sudo apt install gcc-aarch64-linux-gnu libsdl3-dev:arm64 pkgconf
  ```

- **A Linux aarch64 computer** (a Raspberry Pi, say), with `gcc`,
  `libsdl3-dev` and `pkg-config`.

`python3 build.py` builds by hand; `--force` builds even when nothing
changed, and `--with container` (or `native`, or `cross`) picks the way.
The container's image is `couchmix-sdl3-build:1`; `podman rmi
couchmix-sdl3-build:1` (or `docker rmi`) removes it.

## What next

- `couchmix check --static` audits the cart the way the console will.
- `couchmix pack cart --build -o dist/game.cmx` packs it for sharing.
  Before you share it, give it an `id` of its own in `cart/manifest.json`
  (it starts as `local.<directory>`): add-ons find the game by it, and it
  can't change once players have the game.
- [Making games for Couchmix](https://github.com/couchmix/couchmix-launcher/blob/main/docs/DEVELOPING.md)
  is what a game can count on: the screen, controllers, sound and saves.
  The console has SDL2 and SDL3 (with their image and TTF libraries), GLES
  and Vulkan, so this can grow into anything; or start again with any
  engine that exports for Linux arm64.
