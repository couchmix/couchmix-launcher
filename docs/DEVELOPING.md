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
   This writes both `dist/game.cmx` (the game payload) and `dist/game.cmx.json`
   (the manifest with `cart.url`, `cart.sha256`, and `cart.size`), plus any
   local cover image beside it.
3. Get it onto the console, by either:
   - **A link.** Host `game.cmx.json`, `game.cmx`, and any cover image on any
     http(s) server. On the TV: **Add a game** — scan the QR code on your
     phone (same Wi-Fi) to paste a link to `.cmx.json` or `.cmx`, or choose
     **Type a game link** to enter it with the on-screen keyboard.
   - **Developer mode**, on from the console's first boot. On your
     computer, on the same network, run `couchmix find` and `couchmix pair`
     (choose Allow on the TV), then `couchmix push game.cmx --launch`. From
     a project, use `couchmix dev` to rebuild and relaunch on every change
     ([dev/README.md](../dev/README.md)).
4. Press Home on the controller at any time to come back to the launcher.

## The cart

A published game is a `.cmx` zip archive (stored or deflate) paired with a
sibling `.cmx.json` manifest outside the archive, and an optional cover image
hosted at the path or URL named in `cover`. Every engine ships the same way:
SDL, raylib, Bevy, LÖVE, Defold, Godot, or your own.

```
game.cmx.json      manifest, display metadata, cover URL/path, and cart checksum
cover.png          optional: hosted beside game.cmx.json (or on a CDN URL)
game.cmx           zip of the game's tree (no manifest.json inside):
  bin/game         the program: an aarch64 ELF, dynamically linked
  lib/*.so*        libraries the game ships (optional)
  assets/...       anything else the game reads
```

```json
{
  "couchmix": 1,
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
| `release` | Optional positive whole number for monotonic downgrade protection on updates. |
| `exec` | The command line. Its first item is the program, a path inside the `.cmx`; at most 32 items. |
| `env` | Up to 32 variables of the game's own (below). |
| `runtime` | `"couchmix-1"`, the default: the libraries the game can count on (below). |
| `name`, `version`, `creator`, `description` | The game's page. Without `name`, the link's file name is used. |
| `cover` | Optional relative path or absolute http(s) URL to a PNG or JPEG image (at most 8 MiB), resolved against the `.cmx.json` base URL (supports CDNs). Without one, the tile draws its own. |
| `players` | How many play at once. Over 1 puts the game on the Couch Co-op shelf. |
| `save.max_bytes` | The most `/save` may hold: 64 MiB by default, 256 MiB at most. |
| `native_scale` | `true` to see a 4K TV as 3840x2160 instead of 1920x1080 (below). |
| `cart.sha256` | Required 64-character hex SHA-256 checksum verified against the downloaded `.cmx`. |
| `cart.url` | Optional relative path or absolute URL to the `.cmx` archive (defaults to stripping `.json` from a `.cmx.json` URL). An HTTPS manifest cannot point to an HTTP cartridge. |
| `cart.size` | Optional positive byte length checked against the server and download size. |
| `packs` | Optional inline catalog of downloadable files. See [Content packs](#content-packs). |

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
ARM64), or Windows x64. To start from scratch, make a new game and play it:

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

## Updating a published game (`.cmx.json`)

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
leaves `/save` untouched. If anything fails, the previous version stays
installed and playable.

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
Each game has a `manifest` link. The catalog's `description` and each
game's `note` are optional plain text. The game manifest supplies the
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

## Content packs

A game can ship its first chapter in the base cart and download later chapters
while the player is playing. Each pack is a single file in whatever format
your engine reads. Couchmix verifies the entire file's byte length and
SHA-256 before making it visible to the game. For an archive, the pack cache
accounts for the downloaded archive's bytes. Your engine can read its entries
directly or unpack them into memory or the game's temporary directory.

Add this top-level field to your manifest, substituting the size from
`wc -c < chapters/two.pck` and digest from `sha256sum chapters/two.pck`.

```json
{
  "packs": {
    "soft_max_bytes": 1073741824,
    "items": [
      {
        "id": "chapter-2.pck",
        "name": "Chapter 2",
        "url": "chapters/two.pck",
        "sha256": "<64 hex characters>",
        "size": 310000000,
        "delivery": "prefetch"
      }
    ]
  }
}
```

Each entry needs a stable `id`, a `url`, a positive `size` in bytes, and
a `sha256`. IDs start with an ASCII letter or digit, may also contain
`.`, `_` and `-`, and can be up to 64 characters. Include the extension
in the ID if your engine uses the filename to choose a loader. `name` is
the player-facing label and defaults to the ID. Pack URLs resolve against
the published manifest URL and follow the same HTTPS rules as the cart.

For a relative URL such as `chapters/two.pck`, you can put the file at
that path in the source game tree. `couchmix pack` verifies it, leaves
it out of the base cart, and copies it to the corresponding path beside
the output manifest. To test the full workflow on a paired TV without a
public server, run `couchmix serve` (which serves the cart, cover, packs,
and `catalog.json` over your LAN); for players, publish the output
directory on a publicly reachable HTTPS server and use **Add a game** with
the `.cmx.json` URL. Direct developer-mode cart launches use local files
and have no pack catalog endpoint.

| Delivery | When the pack downloads |
|---|---|
| `essential` | During install. The Play action becomes available when all compatible essential packs are ready. |
| `prefetch` | In the background after install, including while the game is running. |
| `on_demand` (default) | When the game requests the pack. |

Use optional `order` to set download order within a delivery priority
(smaller comes first, defaulting to the position in the array). Set
`min_release` if a pack requires newer game code. Use the game's numeric
`release` for this check.

Publish pack files first, then update the `packs.items` array at the
game's existing `.cmx.json` URL. Couchmix periodically rechecks installed
games, using conditional HTTP requests when the host supports them. A new
ID gives each player a **New content** badge. Players can open **Game info
→ Content packs** to see available chapters and their download states.
Changes confined to `packs` take effect independently of base-cart updates,
so a new chapter can ship with the same game release. To replace an existing
chapter, keep its ID, upload its new bytes at a versioned URL, and update its
size and digest. If you publish a base update at the same time, players can
see its new chapters immediately. The installed game keeps its current pack
files and catalog until the base update succeeds.

### Game API

In a published library game, `COUCHMIX_PACKS_DIR` points to the read-only
`/packs` directory. Connect to the Unix stream socket named by
`COUCHMIX_PACKS_SOCK`. Send one UTF-8 JSON object per line. Replies carry
`reply_to` (the command name) and `ok`. A failed command includes `error`.
Events arrive on the same socket and carry an `event` field. Keep reading
the socket while downloads are in progress.

| Command example | Result |
|---|---|
| `{"cmd":"list"}` | Returns `packs`. Each entry includes its ID, display name, size, delivery mode, state, nullable local path, progress, priority and pin status. |
| `{"cmd":"mark_seen","ids":["chapter-2.pck"]}` | Acknowledges chapters displayed in your game's menu for the player who launched the game. Send just the IDs the player saw. |
| `{"cmd":"request","ids":["chapter-2.pck"],"urgent":true}` | Queues the requested packs. Use `urgent` when the player is waiting. |
| `{"cmd":"pin","id":"chapter-2.pck"}` | Protects a cached pack from eviction for this game session and marks that chapter seen for the player. Wait for success before opening it. |
| `{"cmd":"unpin","id":"chapter-2.pck"}` | Releases that protection after the engine has closed or unmounted the file. All pins expire when the game exits. |
| `{"cmd":"set_priority","id":"chapter-2.pck","priority":0.1}` | Sets this profile's retention preference from 0 (evict first) to 1 (keep longest). |
| `{"cmd":"cancel","id":"chapter-2.pck","discard":true}` | Stops an optional download. Set `discard` to release its partial bytes. |
| `{"cmd":"remove","id":"chapter-2.pck"}` | Deletes an unpinned optional pack from the shared cache and suppresses automatic re-download until the game requests it. |

On startup or reconnect, send `list` to get the current state. A successful
`request` queues any missing files. Check `list` after the reply in case
the pack is already installed. Track `pack_progress` (`id`, `got`, `total`)
and handle `pack_ready` (`id`, `path`) or `pack_failed` (`id`, `error`). For
example, pin `chapter-2.pck` and pass its reported path to your engine's
pack loader. If the pin fails because the file was evicted, request the
pack again. A `requires_update` state means the pack needs a newer game
release. When a replacement is queued or fails verification, the previous
verified file can still be opened. Compare `installed_sha256` with `sha256`
to identify which revision the local path contains. An offline console can
use a compatible pack already in the cache.

Essential and prefetch downloads retry transient network failures with
backoff. On a failed pack, a non-null `retry_at` gives the scheduled retry
as Unix time in seconds. Your game can request a pack again explicitly.

With storage pressure, the running game receives `storage_pressure` with
`reclaim_bytes` and a grace period in `deadline_ms`. Close packs the player
has finished, then unpin and remove them. The console can evict unpinned
optional packs after that grace period. Games above their optional
`soft_max_bytes` are trimmed first. This limit counts shared pack files and
only applies under pressure. If a download still cannot fit, Couchmix
reports a space error for that pack and continues with other downloads.
Put player progress in the profile's `/save`
directory so a chapter can be downloaded again later.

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
| `manifest_damaged` | `.cmx.json` isn't valid, exceeds 64 KiB, or has an invalid `cart.url` / `cart.sha256` / `release` / field. |
| `hash_mismatch` | The downloaded `.cmx` byte count or SHA-256 didn't match `.cmx.json`. |
| `rollback` | `.cmx.json` specifies a `release` older than the installed copy. |
| `missing_library` | The program needs a library neither the console nor `lib/` has. |
| `save_too_large` | `/save` went over `save.max_bytes`. |
| `file_too_large`, `too_large` | A file over 512 MiB (the program over 256 MiB), or a cart over 16 GiB. |
