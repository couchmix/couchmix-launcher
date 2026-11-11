# The sweep's ports

Open SDL2 games made into carts for the cart sweep (`bench/cart_sweep.py`,
`bench/carts.json`), from Debian trixie's own aarch64 packages. Their
programs are built against trixie's libraries, which is the couchmix-1
runtime, so a cart is the package's program, its data, and the few
libraries the runtime doesn't have. Nothing here is compiled.

`build.py` builds them, in the sim image, as root (it installs the
runtime, `PKGS_RUNTIME`, to see what it has; the sim image has it
already). It needs the network for apt's lists, and for any package or
file not yet in `thirdparty/cache/`. From the repo:

```sh
docker run --rm -u root -v "$PWD":/repo couchmix-sim:m021 \
  python3 /repo/console/bench/ports/build.py            # all of them
docker run --rm -u root -v "$PWD":/repo couchmix-sim:m021 \
  python3 /repo/console/bench/ports/build.py neverball  # one
```

It writes `console/carts/thirdparty/<name>.cmx` and `ports.json` (each
cart's sha256, size and `lib/`), and keeps what it downloaded in
`thirdparty/cache/`. None of it is committed. The sweep takes each cart
from the path `carts.json` gives it (`carts/thirdparty/` for these), and
`sim/run-checks.sh` copies them into the sim's dev carts too. The Pi's
deploy leaves `thirdparty/` out: copy the carts over yourself.

```sh
rsync -a console/carts/thirdparty/*.cmx couchmix@couchmix.local:couchmix-console/carts/thirdparty/
```

## Pins

`pins.txt` has each package's version, sha256 and place in Debian's pool.
The build fetches from deb.debian.org and, once trixie has moved on, from
snapshot.debian.org at the pin's time, and stops on a sha256 that differs.
Tyrian's data is pinned in `build.py` the same way. The same pins and the
same image make the same bytes: `carts.json` keeps each cart's sha256, and
the sweep notes a file that isn't that build.

`build.py --pin` takes trixie's current version of every package, rewrites
`pins.txt` and builds. Then put the new sha256s from `ports.json` in
`carts.json`.

## The runtime

A library the program needs (or a library it ships needs) goes into the
cart's `lib/` when it isn't in the runtime: `PKGS_RUNTIME` in
`console/pi/steps/packages.sh` and what those packages depend on. One that's
in neither the runtime nor the game's own packages stops the build. The
runner puts `/app/lib` on `LD_LIBRARY_PATH`.

## The games

Each tree is `manifest.json`, `cover.png` (the package's icon),
`bin/<program>`, `lib/`, `data/` and `doc/` (each package's copyright
file, a `NOTICE` with the terms of anything fetched from elsewhere, and
`SOURCES.txt`: what it was built from). Debian's links become copies: a
cart has none.

A game reads its data from `/app`, the tree. Debian builds look in
`/usr/share/games`, which a cart can't add to, so each one is pointed at
`/app/data`. Saves and settings go to `$HOME`, which the runner sets to
`/save`. The runner sets no `XDG_CONFIG_HOME` or `XDG_DATA_HOME` (and a
manifest can't), so those default to `/save/.config` and
`/save/.local/share`.

**Chromium B.S.U.** (`chromium-bsu`, `chromium-bsu-data` 0.9.16.1-5):
Clarified Artistic License, some sounds Expat. SDL2 and desktop GL, with
OpenAL for sound. 1.7 MB.
- Sound: OpenAL Soft, through PipeWire on the console (not tried yet). The
  sim has no PipeWire, so there it plays nothing, and SDL's disk driver,
  which the sweep listens to in the sim, never hears OpenAL.
- Data: `CHROMIUM_BSU_DATA=/app/data`.
- Saves: `~/.chromium-bsu` (settings) and `~/.chromium-bsu-score`,
  written as it quits.
- Text: QuesoGLC (`libglc0`, LGPL-2.1+) finds its font, Gothic Uralic
  (`fonts-uralic`, GPL-2), through fontconfig. `FONTCONFIG_FILE` points at
  the cart's `fonts/fonts.conf`, which sees only `/app/fonts` and caches in
  `/tmp`.
- `lib/`: `libGLC.so.0`, `libGLEWmx.so.1.13` (`libglewmx1.13`, BSD-3 and
  Expat), `libalut.so.0` (`libalut0`, LGPL-2), `libfontconfig.so.1`
  (`libfontconfig1`), `libfribidi.so.0` (`libfribidi0`, LGPL-2.1+).
- Pads: none. Debian's build has no joystick code (it links none of
  SDL's joystick or controller calls), so on the console it can't be
  played: keyboard and mouse only. The sweep doesn't look for input.
- It runs `--fullscreen`, in its own 800x600 mode: the shim leaves a
  game's own fullscreen alone, and SDL scales the picture to the screen.
  It sets its GL viewport once, at that size, so in a window the shim
  made desktop fullscreen at the TV's size (as it does a window that asks
  for no fullscreen) it would draw in the bottom-left corner.

**OpenTyrian** (`opentyrian` 2.1.20221123-2, in Debian's contrib):
GPL-2+. SDL2 (and SDL2_net, in the runtime). 4.6 MB.
- Data: Tyrian 2.1, freeware since 2004 ("Tyrian has been released as
  freeware by Jason Emery"), isn't in Debian. Its game-data-packager
  fetches `tyrian21.zip` from camanis.net, and so does the build, Gentoo's
  distfiles second, pinned to the sha256 game-data-packager has
  (`7790d09a...`). The data files go in `data/` as game-data-packager
  installs them: without the DOS programs, their setup files and the
  shareware-era texts (Epic's `license.doc` and `file_id.diz`, which the
  freeware release replaces), and with `netset.pcx` a copy of
  `tyrset.pcx`. The cart's `doc/tyrian21/NOTICE` gives the freeware
  terms. `--data=/app/data`.
- Saves: `$XDG_CONFIG_HOME/opentyrian`, so `/save/.config/opentyrian`:
  `opentyrian.cfg` and `tyrian.sav`. On SDL_QUIT (the console's Quit) it
  exits without writing them.
- `lib/`: nothing.
- It presents only when its picture changes: on its title menu, nothing
  for as long as nobody presses anything. It pumps SDL's events all the
  while, which the shim counts as alive (its H line) and where it pauses
  it, so the supervisor no longer ends it as a hang on a still screen.
  The sweep's entry says `still`: no frames in its fps window, and no
  frame after Resume (the shim's R line is enough), aren't failures.

**Neverball** (`neverball`, `neverball-data`, `neverball-common`
1.6.0+git20180603-3): GPL-2+, its fonts DejaVu's licence and
GPL-3+ with the font exception. SDL2 and desktop GL. 53 MB, 120 MB
unpacked.
- Data: `--data /app/data`. Its two fonts are links into
  `fonts-dejavu-core` and `fonts-wqy-microhei`, copied in.
- Saves: `~/.neverball`: `neverballrc`, `neverball.log`, scores and
  replays. 64 MiB of save space, for the replays.
- `lib/`: `libopenhmd.so.0` (`libopenhmd0`, BSL-1.0),
  `libhidapi-libusb.so.0` (`libhidapi-libusb0`), `libusb-1.0.so.0`
  (`libusb-1.0-0`, LGPL-2.1+), for the VR headsets it can drive.
- Pads: it opens one only as it starts (`SDL_NumJoysticks()` right after
  `SDL_Init`) and ignores any that arrive later. In the sim its SDL looks
  at `/dev/input` about 15 ms after the launch, before couchmix-input has
  made the pad's clone (about 23 ms), so it plays without a pad there.
