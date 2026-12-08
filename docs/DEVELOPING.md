# Making games for Couchmix

Couchmix Launcher turns a Raspberry Pi 5 or a Radxa ROCK 5C into a game
console for the TV. It doesn't come with games: you make them, with any
engine that builds for 64-bit ARM Linux, and put them on the console
yourself. This guide is the contract between your game and the console:
what a cartridge is, what the game can count on, what it can't do, and
how to get it onto the TV while you work on it.

## The short version

1. Build your game for **aarch64 Linux**, with any engine (or start
   from `couchmix new`, below).
2. Put it in a directory with a `manifest.json` (below), and pack it:
   `couchmix pack DIR --no-build -o dist/game.cmx`.
   This writes both `dist/game.cmx` (the installable game) and `dist/game.cmx.json`
   (the manifest with `cart.url`, `cart.sha256`, and `cart.size`), plus any
   local cover image beside it.
3. Get it onto the console, by either:
   - **A link.** Host `game.cmx` on an HTTP(S) server. To publish a checksum or
     edit the listing separately, also host `game.cmx.json` and its cover. On the TV: **Add a game** — scan the QR code on your
     phone (same Wi-Fi) to paste a link to `.cmx.json` or `.cmx`, or choose
     **Type a game link** to enter it with the on-screen keyboard.
   - **Wi-Fi upload.** On the TV: **Add a game** — scan the QR code or open the
     local address in any browser on the same Wi-Fi, then choose or drop a
     `.cmx` file to upload it straight to the console. Re-uploading a `.cmx`
     with the same `id` updates it in place and keeps its saves.
   - **Developer mode**, on from the console's first boot. On your
     computer, on the same network, run `couchmix find` and `couchmix pair`
     (choose Allow on the TV), then `couchmix push game.cmx --launch`. From
     a project, use `couchmix dev` to rebuild and relaunch on every change
     ([dev/README.md](../dev/README.md)).
4. Press Home on the controller at any time to come back to the launcher.

## The cart

A `.cmx` is a ZIP archive containing everything needed to install a game
or an [add-on](#add-ons). Its first local ZIP header starts at byte zero.
The manifest and optional local artwork use stored entries with their sizes
and CRCs in the header. A console can read both in one ordinary GET and close
the response before downloading the game files. A fresh bare-cart install can
continue reading the same response after checking the manifest. Repack older
carts that lack an embedded manifest before distributing them to this console.

```
game.cmx
  manifest.json    first entry, at most 64 KiB
  cover.png        optional second entry, cover.png or cover.jpg, at most 8 MiB
  bin/game         dynamically linked aarch64 ELF (games only)
  lib/*.so*        optional bundled libraries
  assets/...       game or add-on files
```

The packer also writes a sibling `game.cmx.json` and copies local artwork
beside it. The example below shows the sidecar. The embedded manifest omits
`cart`. Both manifests must agree on the format, ID, release, game or add-on
type, command or parent game, runtime, environment, save limit, native
scaling, and hardware requirements. You can revise display fields such as the name or cover in the
sidecar. Catalog previews use the sidecar's artwork when present. If the
image fails to load, the preview tries the embedded cover. Omitting the
sidecar's `cover` field keeps the preview text-only until installation,
when the console can extract artwork from the downloaded cart. Only the
payload files are visible under `/app`.

```json
{
  "couchmix": 1,
  "id": "com.example.blocks",
  "release": 2,
  "name": "Blocks",
  "version": "1.2.0",
  "creator": "You",
  "description": "A falling-blocks game for up to four players.",
  "cover": "cover.png",
  "players": 4,
  "exec": ["bin/game", "--fullscreen"],
  "env": {"GAME_DATA": "/app/assets"},
  "save": {"max_bytes": 67108864},
  "cart": {
    "url": "blocks-1.2.0.cmx",
    "sha256": "<64 lowercase hex chars>",
    "size": 12345678
  }
}
```

| Field | Meaning |
|---|---|
| `couchmix` | The cart format. Always `1`. |
| `id` | Required. The game's name for add-ons and for you, lowercase and dotted: two or more parts of letters, digits and dashes, at most 128 characters (below). |
| `release` | Optional positive whole number for monotonic downgrade protection on updates. |
| `exec` | The command line. Its first item is the program, a path inside the `.cmx`; at most 32 items. An add-on has `addon` instead. |
| `addon` | Only on an add-on: `{"for": "<its game's id>"}` ([Add-ons](#add-ons)). |
| `env` | Up to 32 variables of the game's own (below). |
| `hardware` | Optional game requirements for graphics, memory and performance tier (below). |
| `runtime` | `"couchmix-1"`, the default: the libraries the game can count on (below). |
| `name`, `version`, `creator`, `description` | The game's page. Without `name`, the link's file name is used. |
| `cover` | Optional relative path or absolute http(s) URL to a PNG or JPEG image (at most 8 MiB), resolved against the `.cmx.json` base URL (supports CDNs). Without one, the tile draws its own. |
| `players` | How many play at once. Over 1 puts the game on the Couch Co-op shelf. |
| `save.max_bytes` | The most `/save` may hold: 64 MiB by default, 256 MiB at most. |
| `native_scale` | `true` to see a 4K TV as 3840x2160 instead of 1920x1080 (below). |
| `cart.sha256` | In a sidecar, the required 64-character hex SHA-256 checksum verified against the downloaded `.cmx`. |
| `cart.url` | Optional relative path or absolute URL to the `.cmx` archive (defaults to stripping `.json` from a `.cmx.json` URL). An HTTPS manifest cannot point to an HTTP cartridge. |
| `cart.size` | Optional positive byte length checked against the server and download size. |

- `id` is the game's for good: an update can't change it. Use a domain
  you own, reversed (`com.example.blocks`), or a name that's yours
  (`alice.blocks`). `couchmix new` writes `local.<directory>`: give the
  game its real one before you publish it (`couchmix new --id`, or edit
  the manifest). For links, the console keeps each game by its link, so two
  links to carts with one id are two games. Cartridges uploaded directly over
  Wi-Fi are keyed by their `id`, so re-uploading updates the same game and
  keeps its saves.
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

### Declaring hardware requirements

A game can include this object in its manifest. Each field is optional.

```json
{
  "couchmix": 1,
  "id": "com.example.blocks",
  "exec": ["bin/game"],
  "hardware": {
    "graphics": { "gles": "3.1", "vulkan": "1.2" },
    "memory_mb": 1024,
    "tier": "standard"
  }
}
```

- **Graphics.** List each renderer the game can use and its minimum
  `major.minor` API version. The example can start with OpenGL ES 3.1
  **or** Vulkan 1.2. Use `gl` for desktop OpenGL. Consoles measure
  driver capabilities at startup. A probe failure defers the graphics
  check until a retry succeeds.
- **Memory.** Give the minimum game budget in whole MiB (1–1,048,576).
  The console compares it with the game's actual budget before downloading
  or launching. An update that exceeds the console's capabilities leaves
  the installed release playable.
- **Tier.** Choose `light`, `standard` or `high` to tell players where the
  game performs well. Players can still play on a lower tier. Light consoles
  show an advisory for older games that omit the entire hardware declaration.

At launch the console provides `COUCHMIX_HARDWARE_TIER`,
`COUCHMIX_MEMORY_MAX` (bytes), and `COUCHMIX_PREFERRED_GRAPHICS`
(`gles` or `vulkan`). Use them to select quality settings or a renderer
the game supports. The tier is a heuristic based on the CPU, graphics and
game memory budget. The Pi 5 prefers GLES and the ROCK 5C can prefer Vulkan.

For local testing, pass `--hardware-profile` with a JSON object or a profile
file to the supervisor. Its `graphics` object describes the console's
available APIs. The supervisor's `status` reply contains a full example.
The headless simulator allows software drivers. Developers can explicitly
enable them with `--allow-software-gpu` or `COUCHMIX_ALLOW_SOFTWARE_GPU=1`.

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
- **Downloaded data.** Every game, including a dev cart, gets a writable
  `/data` (`COUCHMIX_DATA_DIR`). All profiles share it. You can download a
  pack to a temporary file there, verify it, rename it into place, and
  load it during the same session. A native game can also execute a
  downloaded binary with the same sandbox permissions. Keep each player's
  progress in `/save`. Your game is responsible for syncing files in
  `/data` that must survive a sudden power loss.
  The supervisor checks `/data` periodically. It ends the game if the
  directory exceeds 16 GiB (`COUCHMIX_DATA_MAX` in bytes) or 100,000
  entries, becomes unreadable, or grows while the filesystem has less
  than 256 MiB free. Downloads survive updates and **Clear save data**.
  Players can use **Clear downloaded data** on the game page to recover
  space for every profile. Deleting the game removes its downloads too.
  A dev cart's downloads live beside the saves tree in
  `data/dev-<cart filename without extension>/`.
- **Its add-ons:** `/addons` (also `COUCHMIX_ADDONS_DIR`), read-only:
  one directory for each add-on the player has added for this game, named
  by the add-on's `id`. It's there, maybe empty, for every game
  ([Add-ons](#add-ons)).
- **Caches:** `/tmp` is a 256 MiB tmpfs that's emptied after every run.
  Mesa's shader cache persists between runs on its own, so don't
  duplicate it into `/save`.
- **Internet access.** Installed games and dev carts can make outbound
  public IPv4 TCP and UDP connections. The jail supplies DNS and the
  system TLS trust store at `/etc/ssl/certs`. Its loopback belongs to the
  game. The console, local network, inbound connections and IPv6 are
  blocked. Players can block internet on an installed game's page before
  its first launch or after closing it. Handle an offline console like an
  ordinary connection failure. The system resolver uses the console's
  configured DNS server. Games can also query a public IPv4 resolver
  directly over UDP or TCP port 53. If a Wi-Fi change introduces a new
  local network or changes the console's resolver, relaunch to use the
  new settings. Pausing can freeze the entire game, so make downloads
  and sign-in polling resumable.
- **No other files:** nothing from the console's home directory, no other
  game's files, and no devices but the GPU, the game's pads and sound.
- **Memory:** the default game scope reserves 512 MiB of Linux `MemTotal`
  for the console and gives the remaining whole MiB to the game. Firmware
  reservations mean a nominal 4 GB board typically gives games about
  3.2 GiB. The default Vulkan heap budget is half the game budget.
  Games require at least 512 MiB of system memory and a positive game budget.
  A game that exceeds its scope limit is killed.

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

Anything else goes in your cart's `lib/`. Build your game for Linux `aarch64`
with your engine or toolchain of choice (for example Godot's Linux arm64 export,
LÖVE, Defold, or a C/C++/Rust cross-build), then use the
[standalone development kit](../dev/README.md#standalone-development-kit) to
test, audit, pack and deploy it. The [console carts](../console/carts/) include
small SDL2, SDL3 and GLES examples.

## Display, input and sound

- **Display:** a Wayland compositor (labwc), fullscreen. On a 4K TV the
  console runs at scale 2, and a game sees a **1920x1080** screen unless
  its manifest sets `native_scale`. Draw at your window's size.
  `couchmix stats` shows the size you draw at.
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

Playtest in your engine on the desktop; `couchmix dev` runs it on your TV.
Gameplay is quickest to tune where your engine runs it, in its editor or a
desktop build. The TV is where you see the cart as the console runs it:
its frame rate and memory on the board, the screen and sound, and real
controllers. Running a cart needs a console: a Pi 5 or ROCK 5C with the
Couchmix image, paired with your computer.

Install the standalone development kit on Apple Silicon macOS, Linux (x64 or
ARM64), or Windows (x64 or ARM64). To start from scratch, make a new game and
play it:

```sh
couchmix new my-game
cd my-game
couchmix dev
```

`couchmix new` writes a small SDL3 game in C where every controller, and
the keyboard, is a player, with its cart already built for the console, so
it plays on your TV before you've installed a cross compiler. Edit
`src/main.c` and save, and `couchmix dev` rebuilds and restarts it; that
build needs Docker or Podman, or an aarch64 compiler with SDL3 (the
project's README says how). `python3 build.py --desktop` builds it for
your computer instead, with its own compiler and SDL3, and plays it in a
window. It's a starting point, not a requirement: any engine works the
same way.

For a game you already have, initialize Couchmix in its project and start
the live development loop:

```sh
cd my-game
couchmix init --cart build/cart --agents
couchmix dev
```

[dev/README.md](../dev/README.md#first-run-on-a-tv) walks through a first
run: flash, `couchmix prepare-card`, boot, `couchmix dev`. `prepare-card`
writes the card's FAT partition from any computer: a Raspberry Pi 5 card's
boot partition, or on a ROCK 5C card the `COUCHMIX` partition the image
adds beside Armbian's ext4 root (a card flashed before the image had it
has none: flash it again). With no TV configured, `couchmix dev` first
looks for the console holding a card `couchmix prepare-card` readied on
this computer (about two seconds, or until a console that could hold it
answers); that console pairs by itself and becomes the default. Otherwise,
run from a terminal, it searches the network as `couchmix pair` does: one
console found that isn't paired goes straight into pairing, and with
several you choose one by number. With none found, or with nobody at the
keyboard, it stops and says how to get one: `couchmix prepare-card` for a
freshly flashed card, or `couchmix pair`. For hardware without a card, join
the console to the development computer's network (Developer mode is on
from first boot and can be toggled in Settings > About), and run
`couchmix pair` or `couchmix dev`.

For an existing game, `couchmix init` records its build command, cart path
and watch globs. `couchmix run --watch` provides the scriptable development
loop. The checkout entrypoint `dev/couchmix-dev` accepts the same commands.

Pairing is once per computer: the TV shows a 6-digit code, `pair` checks
it against its own, and only when they match does it tell you to choose
Allow. After that the console is your default, found by its id wherever
the network puts it. `couchmix init --agents` writes the TV playtest loop
(run, input, screenshot, logs, stats and check on the paired console) and
the pairing steps to `AGENTS.md`.

[dev/README.md](../dev/README.md) covers working on a console.

## Updating a published game

The console identifies each downloaded game by a hash of its canonical
`.cmx.json` URL (pasting either `.cmx.json` or `.cmx` resolves to the same
game ID), and keeps the game's `/save` data under that ID:

- Give players a stable `.cmx.json` URL (such as
  `https://github.com/OWNER/REPO/releases/latest/download/blocks.cmx.json`)
  while `.cmx` files live at immutable versioned filenames (`blocks-1.2.0.cmx`).
- `dev/couchmix-pack` generates both files together:

```sh
dev/couchmix-pack DIR -o dist/blocks-1.2.0.cmx --release 2
```

Pass `--cart-url https://cdn.example.com/blocks-1.2.0.cmx` when hosting the
`.cmx` on a separate URL from the `.cmx.json` (defaults to the `.cmx` basename).

Updating via **Check for updates** -> **Update** fetches the `.cmx.json` with
conditional HTTP headers, verifies `release` monotonicity and `cart.sha256`,
swaps the new tree into place atomically, clears the old shader cache, and
preserves `/save` and `/data`. If anything fails, the previous version stays
installed and playable.

For a direct `.cmx` link without a query, the console checks for a sibling
`.cmx.json` on install and on update checks. If the sidecar is absent, the
console reads the embedded manifest from the start of the cart. HTTP 403,
404 and 410, an HTML landing page, or an unrelated JSON document all
trigger that fallback. A recognizable sidecar with invalid fields reports an
error. Links with a query string go directly to the supplied URL, which
allows signed downloads. Keep the same link when adding a sidecar later.
Both spellings share one save. Once a catalog preview finds a bare cart,
background refreshes go straight to that cart. Installing or checking for
updates checks for a sibling sidecar again.

For bare carts, increment `release` on each build. The console can detect
a higher release or a changed embedded manifest from the prefix alone.
A payload-only rebuild with an identical manifest is invisible to the update
check. A sidecar adds a SHA-256 checksum of the complete download.

An update is the same game: its `id` can't change, and a game can't become
an add-on or the other way (`identity_changed`). A game installed before
`id` was required keeps working; its next release needs an `id`, and may
add one.

## Selling a game

The studio runs the storefront, handles payment, and decides how its
game verifies an entitlement. Couchmix offers catalog distribution for
playable demos and Wi-Fi installation for purchased carts.

- **One-time unlock or DLC.** Show a QR code in the demo for checkout on
  the player's phone. Have the game retrieve the confirmed purchase from
  your service, download the full content to `/data`, and load it right
  away. An in-place unlock keeps the demo's saves.
- **Subscriptions.** Have your service issue a short-lived device code.
  Show the verification URL as a QR code and poll for approval. On the
  phone the player signs in with the studio or Patreon. Your service
  verifies the tier and issues a game credential. Keep that credential,
  downloaded content and any expiring offline entitlement in `/data`.
  All profiles on that console will share the unlock. Support relinking
  and re-downloading after the player clears downloaded data.
- **Standalone paid cart.** Deliver the `.cmx` file so the player can
  upload it through **Add a game**. Re-uploading the same cart ID updates
  that installation. A demo installed by link and a full game uploaded
  as a file have separate library entries and saves, even with the same
  manifest ID. Use an in-place unlock or your own save sync for progress
  carry-over. Expiring download links make poor library links because
  updates need a stable URL.

## Add-ons

An add-on is extra content for a game: levels, tracks, skins, a story
chapter. It's a cart of data, with no program, published and added the
same way as a game, and the game it's for sees its files when it runs.
A studio can distribute paid DLC as an add-on `.cmx` for players to
install and remove individually, or have the running game download it
directly into `/data`.

```json
{
  "couchmix": 1,
  "id": "com.example.winter-levels",
  "release": 1,
  "name": "Winter Levels",
  "version": "1.0.0",
  "creator": "Example Studio",
  "description": "Twenty new ice levels for Blocks.",
  "cover": "cover.png",
  "addon": {"for": "com.example.blocks"},
  "cart": {
    "url": "winter-levels-1.0.0.cmx",
    "sha256": "<64 lowercase hex chars>",
    "size": 48211968
  }
}
```

- `addon` takes the place of `exec`: a manifest with both is refused
  (`bad_addon`). `addon.for` is the `id` of the game it's for. Other keys
  in `addon` are ignored, for later versions of the format.
- `id`, `release`, `name`, `version`, `creator`, `description`, `cover`
  and `cart` mean what they do for a game. `runtime`, `env`, `save`,
  `players` and `native_scale` are a game's: the console ignores them on
  an add-on, and `couchmix pack` warns about them.
- The `.cmx` is the add-on's files, checked as a game's are (no symlinks,
  the same size limits) except that nothing in it runs: there's no program
  to check, and its files are installed without exec bits. It needs at
  least one file.
- Anyone can make an add-on for any game: one names a game by its `id`,
  and there's nothing more to it.

**Making and publishing one.** Lay its files out in a directory with a
`manifest.json`, as for a game, and `couchmix pack DIR --no-build -o
dist/winter-levels.cmx`. A project whose cart is an add-on works with
`couchmix pack`, `check --static`, `serve` and `publish` like a game's.
`couchmix dev`, `run`, `push` and the runtime `check` can't run an add-on
yet (they say so): serve or publish it, and add it on the TV by its link.

**How players add one.** Like a game: **Add a game** with its link (the
QR code, or typed), a Wi-Fi file upload, or from a catalog. The console reads the manifest
before it downloads the cart, and finds the game it's for among the
installed games by `id`. The add-on doesn't get a tile of its own: it
belongs to that game, updates like one (**Check for updates**, with the
same rules for `release` and identity: its `id` and `addon.for` can't
change), and goes when the game is deleted. It can't be updated or
removed while its game is playing, and the game can't be started while
one of its add-ons is downloading. It fails to add when:

- the game isn't installed (`addon_needs_game`): install it, then Retry.
  A game installed before manifests had an `id` doesn't say which game
  it is: an update that adds its `id` fixes that;
- more than one copy of the game is installed, from different links
  (`addon_ambiguous`): delete the extra copy, then Retry;
- the game already has an add-on with the same `id` from another link
  (`addon_id_taken`).

**What the game sees.** Every game runs with a read-only `/addons`, and
`COUCHMIX_ADDONS_DIR=/addons`:

```
/addons/com.example.winter-levels/   the add-on's .cmx, as it was packed
```

The directory names are the add-ons' ids, and that's all the console
says about them: its manifest isn't there. Anything the game needs to
know about an add-on (a display name, a format version) goes in the
add-on's own files.
Each launch checks the game's add-ons again: one whose files are damaged
or whose manifest isn't for this game any more is left out (the game
still starts), and a game gets at most 32. `/addons` is never on
`LD_LIBRARY_PATH`: an add-on is data for the game to read, not code.

- **Scan for add-ons; don't expect them by name.** A game only gets new
  content this way if it already looks through `/addons` and loads what
  it finds in a format it understands. An
  add-on made after the game shipped, by you or anyone else, is found
  only if the game looks for any add-on, not a list of names it knew
  when it was built.
- **Put a format version in the add-on's own data.** The console doesn't
  check that an add-on suits the version of the game that's installed.
  Give your add-on data a version of its own and have the game skip (and
  say so) what it can't read.
- **Being in `/addons` proves nothing about a purchase.** Anyone can make
  or copy an add-on for any game, and the console doesn't sell or check
  anything. Don't use an add-on's presence as a licence.
- **Saves are the game's.** An add-on has no `/save` of its own, no
  shader cache and no playtime. Keep what the player did with an add-on
  in the game's `/save`, and cope when the add-on isn't there next time.
- To try an add-on on your computer, point `COUCHMIX_ADDONS_DIR` at a
  directory laid out the same way when you run the game there. On the
  console, developer mode carts get an empty `/addons`.

## Publishing a catalog

Publish `catalog.json` at a stable HTTP(S) URL to share an ordered list of
games. A developer can link to manifests alongside the catalog, and a
curator can link to other developers' manifests.

```json
{
  "couchmix_catalog": 1,
  "name": "Friday Night Games",
  "description": "Games we play together.",
  "games": [
    { "manifest": "moon-rally.cmx.json" },
    {
      "manifest": "https://games.example.org/tower-twins.cmx.json",
      "note": "Our pick for two players."
    }
  ]
}
```

The UTF-8 JSON document requires the integer `couchmix_catalog: 1`, a
nonempty string `name`, and a `games` array. An empty array is valid.
Each game has a `manifest` link to a `.cmx.json` or a `.cmx`. The catalog's
`description` and each game's `note` are optional plain text. The game manifest supplies the
title, cover, and cartridge download. Unknown fields are ignored.

Relative links resolve against the **URL the player followed**, before
HTTP redirects. On GitHub, players can enter `OWNER/REPO` to follow
`https://github.com/OWNER/REPO/releases/latest/download/catalog.json`.
Use the full catalog URL for a repository whose name ends in `.cmx` or
`.cmx.json`, since those endings also identify game links.
If a catalog there lists `moon-rally.cmx.json`, publish an asset with
that name in each latest release. Its stable URL keeps the same library
entry and saves across releases. The manifest can link to a cartridge
on a specific release. Curators should use the original stable manifest
URL when including that game in their own catalog.

The console keeps the first occurrence of each normalized manifest URL,
preserves publisher order, and skips malformed entries. HTTPS catalogs
can link only to HTTPS manifests. Each catalog is a single file up to
4 MiB, with up to 4,096 bytes per resolved link and 16 MiB of resolved
links in total. Following it makes the list available in the Library. Browsing
loads previews as needed. Players choose individual games to install
and keep those games and their saves when they unfollow the catalog.

The [demo catalog](../console/carts/out/catalog.json) and its two games can
be hosted together by serving the files in `console/carts/out/`.

## Why a cart is refused

The game's page says why, in a sentence. The reasons:

| Reason | What to fix |
|---|---|
| `bad_elf` | Not an aarch64 ELF, the wrong loader, or segments not aligned for 16 KiB pages (in the program or a `lib/*.so*`). |
| `static_binary` | Link dynamically. |
| `bad_id` | `id` is missing, or isn't lowercase and dotted, like `com.example.blocks`. |
| `bad_exec` | `exec` doesn't name a file in the cart. |
| `bad_addon` | The manifest has both `exec` and `addon`, or `addon.for` isn't an id; or an add-on was started on its own, or run as a dev cart. |
| `bad_env` | `env` sets something the console owns. |
| `bad_tree` | A symlink or a special file in the cart, or an add-on with no files. |
| `hardware_graphics` | Supply a renderer the console supports, or play on a console with one of the declared APIs. |
| `hardware_memory` | The game needs more memory than the console can provide. |
| `runtime_unsupported` | A `runtime` other than `couchmix-1`. |
| `manifest_damaged` | Check the embedded manifest and any sidecar for invalid JSON, a size over 64 KiB, or invalid fields. |
| `manifest_mismatch` | The embedded launch or update fields disagree with the sidecar, or the embedded manifest changed during download. |
| `hash_mismatch` | The downloaded `.cmx` byte count or SHA-256 didn't match `.cmx.json`. |
| `rollback` | `.cmx.json` specifies a `release` older than the installed copy. |
| `identity_changed` | An update changes the `id`, turns a game into an add-on or back, or moves an add-on to another game. The installed version stays. |
| `addon_needs_game` | The add-on's game (`addon.for`) isn't installed. Install it and Retry. |
| `addon_ambiguous` | More than one copy of the add-on's game is installed, from different links. |
| `addon_id_taken` | The game already has an add-on with this `id`, from another link. |
| `addon_wrong_game` | The link is a game's where an add-on was expected, or an add-on for another game. |
| `missing_library` | The program needs a library neither the console nor `lib/` has. |
| `save_too_large` | `/save` went over `save.max_bytes`. |
| `file_too_large`, `too_large` | A file over 512 MiB (the program over 256 MiB), or a cart over 16 GiB. |
