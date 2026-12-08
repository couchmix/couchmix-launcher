# Developing games with Couchmix Launcher

## Standalone development kit

The development kit packs, audits and deploys Linux arm64 games from your
computer over SSH to a Raspberry Pi 5 or ROCK 5C running Couchmix.
Playtest in your engine on the desktop; `couchmix dev` runs the cart on
your TV. Bring your own engine or toolchain (such as Godot, LÖVE, Defold,
Cargo, or CMake) to produce a Linux `aarch64` cartridge tree or `.cmx`
archive. The kit uses no container or VM. The supported development hosts
are Apple Silicon macOS, Linux (x64 or ARM64) and Windows (x64 or ARM64).

### Install

Pre-release installers and the standalone CLI are published on GitHub
Releases (starting with `v0.1.0-alpha.1`) and can also be assembled locally
(see [Working on the kit](#working-on-the-kit)). From a release, download
`install.sh` (macOS and Linux) and run `sh install.sh`, or download
`install.ps1` (Windows) and run `. ./install.ps1` in PowerShell. The
installer puts `couchmix` on PATH, sets up tab completion and ends with the
next steps: `couchmix new my-game`, `cd my-game`, `couchmix dev`.

### Start a game

With the CLI on PATH, start a new game:

```sh
couchmix new my-game
cd my-game
couchmix dev
```

`couchmix new [DIR]` (default `my-game`) writes a starter project into a new
or empty directory: a small SDL3 game in C (`src/main.c`) where every
connected controller, and the keyboard (arrows or WASD to move, Space or
Enter to hop), is a player that moves, hops on A and changes colour on B,
its `build.py`, and its cart (`cart/`) with the program already built for
the console. The first `couchmix dev` plays it on your TV with no compiler
installed. The project's `build` command is `python3 build.py`. It rebuilds
`cart/bin/game` only once `src/` changes (`.build-stamp` records the
sources it was built from), and then uses the first way it finds: a native
compiler with SDL3 on Linux aarch64, an aarch64 cross compiler with SDL3 for
arm64 on Linux, or Docker or Podman, where it makes a small Debian image with
both the first time. The project's README says how to install each.
`couchmix new --agents` also writes `AGENTS.md`, as `init --agents` does.
The cart's manifest gets the id `local.<DIR>` (`local.my-game`); give your
game its own with `--id com.example.my-game`, or edit `cart/manifest.json`,
before you publish it.

For a game you already have, initialize a game project and start the
development loop:

```sh
cd my-game
couchmix init --cart build/cart --agents
couchmix dev
```

`couchmix init --agents` writes the TV playtest loop (run, input,
screenshot, logs, stats and check on the paired TV) and the pairing steps
in `AGENTS.md` (and refreshes the Couchmix section in an existing project).

### Playtest on the desktop

Play and tune your game where your engine runs it: in the editor, or a
desktop build. That's the fast loop for gameplay, and the kit doesn't
stand in for it. `couchmix dev` is for what only the console shows: the
cart as the console runs it, its frame rate and memory on the board, the
TV's screen and sound, and real controllers on the couch.

The starter has a desktop build too: `python3 build.py --desktop` builds
`src/` with this computer's C compiler and SDL3 (found by `pkg-config`) into
`build/desktop/` and plays it in a window, with the keyboard or a
controller. It says what's missing when it can't build, and leaves the cart
as it is.

### First run on a TV

From a blank microSD card to your game on the TV:

1. **Flash** the Couchmix image for your board (Raspberry Pi 5 or ROCK 5C)
   with Raspberry Pi Imager, balenaEtcher or `dd`. Take the card out and put
   it back in, so the computer mounts its boot partition.
2. **Prepare the card:**

   ```sh
   couchmix prepare-card --wifi "Home network"
   ```

   It finds the mounted Couchmix boot partition by its `couchmix-boot.txt`
   (with several or none mounted it says so; name the folder to choose,
   `couchmix prepare-card /Volumes/bootfs`), says what it will write and asks
   first (`--yes` doesn't ask, and won't write a folder without
   `couchmix-boot.txt`):
   - `couchmix-dev.pub`: this computer's dedicated Couchmix SSH key, made
     under `~/.config/couchmix-dev/` if it isn't there yet, as `couchmix pair`
     makes it. The console adds it when it starts.
   - `couchmix-dev.secret`: a one-time pairing secret. The console moves it
     off the card at boot and wipes the card's copy.
   - With `--wifi SSID`, `couchmix-wifi.json`: the console joins that network
     at boot, then wipes the file. The password is asked for without echo and
     never goes on a command line; leave it empty for an open network.
     `--wifi-psk-stdin` reads it from standard input, for a script, and
     `--wifi-hidden` is for a network that doesn't announce its name. Without
     `--wifi`, plug in Ethernet or pick Wi-Fi in the console's first-time setup.
   - With `--system`, an empty `couchmix-system-dev`: system access
     (passwordless sudo) for working on Couchmix itself. Developer mode alone
     is key-only SSH as the console's user, which is all a game needs.

   A Raspberry Pi 5 card's boot partition and a ROCK 5C card's small
   `COUCHMIX` partition are both FAT, so macOS, Linux and Windows all mount
   them. A ROCK 5C card flashed before the `COUCHMIX` partition existed has
   nowhere to put these files: flash it again, or pair with the code on the
   TV (`couchmix pair`, or just `couchmix dev`, below).
3. **Boot:** eject the card, put it in the console and turn it on.
4. **Develop:** in your game's folder, run `couchmix dev`.

With no console configured, `couchmix dev` first looks for the console
with a card you prepared: about two seconds, or until the first console
that could hold it answers. That console proves it holds the card's secret
(and this computer proves it does too), so it pairs with no code to type:
its SSH host key is pinned as `couchmix pair` pins it, it becomes your
default console, and the game plays on the TV. The first time a card's
console hasn't come up yet, `couchmix dev` run from a terminal waits up to
two minutes for it (Ctrl-C stops waiting). A console that answers but
won't take the card says why (for example, that it only pairs with a
computer on its own network). The kit keeps each card it prepared, secret
included and readable by you only, until its console pairs, for at most 30
days; the console drops its copy once paired, when developer mode goes off,
or after 30 days.

Without a card, `couchmix dev` run from a terminal looks around the network
as `couchmix pair` does. One console found that isn't paired goes straight
into pairing: enter the six-digit code shown on that TV and choose
**Allow** there, and the game plays on it. With several, `couchmix dev`
lists them by number to choose from. A console still in first-time setup
pairs too, the TV asking over the setup screens, as long as its developer
mode is on (it is from first boot); `couchmix find` says `finish_setup` for
one that can't pair yet.

With nothing found, or with nobody at the keyboard (a script, an agent),
`couchmix dev` doesn't wait or ask: it stops with

```
No Couchmix TV is paired. Playtest in your engine on the desktop; to run it on a TV: couchmix prepare-card (a freshly flashed card) or couchmix pair.
```

### Pairing and choosing a console

Developer mode is on from the console's first boot (and can be toggled in
Settings > About). On the same network, run `couchmix pair` (or just
`couchmix dev`): with one discoverable console, enter the six-digit code
shown on that TV and confirm **Allow** there. The CLI keeps its dedicated
SSH identity and the pinned host key under `~/.config/couchmix-dev/`. Use
`--console ID` if several TVs are available.

Use `couchmix find` to discover TVs on the local network. If multicast is
unavailable, use `couchmix find --host ADDRESS`. Pairing pins the TV's SSH
host key. `couchmix use ID` selects the default console, and `couchmix forget ID`
removes its local pairing. To use an existing SSH configuration, pass
`--console user@host` or set `COUCHMIX_CONSOLE`. A command picks its console
from `--console`, then `COUCHMIX_CONSOLE`, then the project's, then your
default.

### The dev loop on the TV

Configure `cart`, optional `build`, and `watch` globs in `couchmix-dev.json`.
Without a `build` command, `couchmix dev` watches the cart output directly and
redeploys whenever your engine or external build updates it. With a `build`
command, keep generated files outside the configured watch globs or list them
in the project’s `.gitignore`. Saves to watched inputs during a build trigger a
follow-up build. Custom builds can read `COUCHMIX_BUILD_PROFILE` (`dev` or
`release`) from their environment.

On macOS, FSEvents batches saves for 20 ms before delivery, then the dev
loop checks for another 20 ms of quiet. Other backends use a 50 ms quiet
interval. The loop streams game logs and reports
the time from detecting an edit to the first frame. The CLI packs a directory
cart locally on each rebuild, and the paired TV requests only the file
contents missing from its install.
The terminal keeps two lines below the scrolling game logs. The first shows
FPS, frame time, memory and resolution. The second lists hotkeys,
including `q` to end the session. A newline in game stdout appears in the
terminal as soon as the game prints it, and build errors and crashes print
there too. For a fatal signal in a developer-mode cart, the console
resolves the game’s stack frames against the executable from that launch,
and the terminal shows source locations when debug information is
available. Custom C and C++ builds can keep frame pointers with
`-fno-omit-frame-pointer -mno-omit-leaf-frame-pointer`.

While the dev loop is running, press `r` to rebuild, `s` to reset the
save and relaunch, `h` for Home, `p` to save a PNG in `build/screenshots/`
and copy it to the macOS clipboard, `c` for the runtime checks, or `q` (or
Ctrl-C) to end the session.
From another terminal, `couchmix input --pad 1 A right:500ms`
exercises the input service on the selected console, and these work on it
too:

```sh
couchmix logs --no-follow -n 100
couchmix stats --once --json
couchmix screenshot -o frame.png
```

`couchmix push game.cmx --console ID` installs a build on a paired TV; add
`--launch` to play it.

Run `couchmix serve` in the project to try **Add a game** and updates on
your paired TV. Open the printed catalog URL in **Add a game** while the
command is running. The paired SSH connection authorizes the project's HTTP
address and path for the session. Reusing the project and port keeps its
catalog URL stable.

### Check, pack and publish

```sh
couchmix check --static --json
couchmix check --json
couchmix pack build/cart --no-build -o dist/my-game.cmx
```

Players can install from a link to `dist/my-game.cmx` alone. The archive
includes the manifest and local cover. Packing also writes `my-game.cmx.json`
and a copy of the artwork for hosts that serve a separate listing. Increase
`release` when publishing a standalone cart with changed game files.

`couchmix check --static` audits the cart locally, with no TV.
Both check modes run the project's configured build before auditing its cart.
The runtime check plays it on the paired TV and reports the game's observed
peak in bytes. It compares that
peak with representative game budgets of 1,433 MiB on a 2 GB board, 3,276 MiB
on a 4 GB board and 7,680 MiB on an 8 GB board. Firmware reservations vary.
On a scoped game, `scope_budget_bytes` reports that console's enforced
`MemoryMax` and `fits_scope_budget` gives the comparison. A console without
a game scope reports an RSS estimate. The check samples after launch and
resume and includes the scope peak from the final supervisor event when available.
The runtime report includes the console's hardware profile. A peak above
the manifest's `hardware.memory_mb` produces a warning. By default the
check fails when the peak exceeds the live game budget. Use `couchmix check --board 2GB` or
`--board 4GB` to require a fit on a smaller board as well.

If a project has a `build` command in `couchmix-dev.json`, choose `--build` or
`--no-build` explicitly when running `couchmix pack`. `pack --build` runs the
configured build with `COUCHMIX_BUILD_PROFILE=release` first and accepts
repeatable `--bundle-from DIR` options to validate and copy additional shared
libraries (checking dependencies and 16 KiB segment alignment) into the cart's
`lib/` directory. Without a `build` command, `couchmix pack` archives the
prepared tree directly.

`couchmix publish --repo OWNER/REPO` uses an authenticated GitHub CLI to
upload the game and its cover. It advances the game's numeric release and
merges the current published catalog, so players can enter `OWNER/REPO` on
the TV to follow every game. If publication is interrupted, rerun from the
same checkout. The CLI rebuilds the game and resumes an identical upload or
starts a draft for the changed assets. Abandoned drafts stay private. If
another publisher wins the same catalog generation, rerun to merge that
release before publishing.

An add-on (a manifest with `"addon": {"for": "<the game's id>"}` in place
of `exec`; see [Add-ons](../docs/DEVELOPING.md#add-ons)) is a project like
any other: `pack`, `check --static`, `serve` and `publish` take it, and
`pack` warns about any game-only field it sets (`runtime`, `env`, `save`,
`players`, `native_scale`), which the console ignores on an add-on.
`dev`, `run`, `push` and the runtime `check` can't run one yet: serve or
publish it, and add it on the TV by its link with its game installed.

### Everyday use

Use `couchmix --version` to identify the installed kit, `couchmix upgrade`
to install the latest stable release from the same GitHub repository (it
runs that release's installer, which sets up tab completion again, so it
offers only the new kit's commands), and `couchmix uninstall` to remove the
installed CLI, PATH entry, paired console config and pending cards
(pass `-y` / `--yes` to skip confirmation).

The installers set up tab completion for detected shells. Open a new shell and
type `couchmix ch` and press Tab to complete `check`. Type a space after
`couchmix check --board` and press Tab to see the supported boards. `--console`, `use`, and `forget`
also complete IDs and unique names from your locally paired consoles, and
`prepare-card` completes folders.

Run `couchmix completion --install bash` to enable completion for a specific
shell. Supported shell names are `bash`, `zsh`, `fish`, and `powershell`.
For manual setup, `couchmix completion bash` (or another shell name) prints
the script. From a checkout, use `dev/couchmix-dev completion SHELL` to
generate a script for `couchmix-dev`. The installed CLI removes its completion
files and profile entries during `couchmix uninstall`.

### If you used the simulator (kit 0.1.x)

Kits up to 0.1.x could run the console image in a local microsandbox VM
with a browser TV. That simulator is gone: playtest in your engine on the
desktop, and pair a TV for `couchmix dev`.

To clean up an old simulator, run its cached `msb` before deleting its
files. Older kits stored the binary in the Couchmix cache:
`~/.cache/couchmix/microsandbox/<hash>/msb` on Linux,
`~/Library/Caches/couchmix/microsandbox/<hash>/msb` on macOS and
`%LOCALAPPDATA%\Couchmix\Cache\microsandbox\<hash>\msb.exe` on Windows (or
under `COUCHMIX_CACHE_DIR` if you set it).

```sh
msb --local list               # the kit's sandbox: couchmix-dev, labelled io.couchmix.dev-console
msb --local stop couchmix-dev
msb --local remove couchmix-dev
msb --local volume remove couchmix-dev-state
msb image list                 # then msb image remove each .../dev-console image
```

If you set `COUCHMIX_DEV_CONTAINER` or `COUCHMIX_DEV_VOLUME`, use those
names instead (`msb --local inspect NAME` shows a sandbox's
`io.couchmix.dev-console` labels, including its volume and image). If
nothing else on the computer uses microsandbox, delete `~/.microsandbox`
(or your `MSB_HOME`) too. Then delete the `microsandbox` folder in the
Couchmix cache. On Windows you
can turn off Windows Hypervisor Platform if nothing else needs it.

## Working on the kit

The starter project lives in `dev/kit/starter`, with its cart committed
prebuilt. After changing its sources or build flags, run
`python3 dev/build-starter.py` (it needs Podman or Docker) to rebuild
`cart/bin/game` and its `.build-stamp` in a container and audit the cart, and
commit them together; `dev/tests/test_new.py` fails while the stamp and the
sources disagree.

To try an unpublished kit, assemble the zipapp and render the installers:

```sh
python3 dev/build-release.py --tag v0.1.0
```

Copy the contents of `dist` to the development computer. On macOS or Linux,
set `export COUCHMIX_ARTIFACT_DIR="$PWD/dist"` and run `sh dist/install.sh`.
`install.sh` verifies SHA-256 checksums without requiring Python first, skips
macOS's `/usr/bin/python3` stub when Xcode Command Line Tools are not
installed, and automatically installs a pinned standalone Python 3.13 runtime
under `~/.local/share/couchmix/` if no suitable Python 3.9+ is on `PATH`.
In PowerShell on Windows, set `$env:COUCHMIX_ARTIFACT_DIR = (Resolve-Path dist).Path`
and run `. ./dist/install.ps1`. Both installers check local artifacts against
the same SHA-256 digests as downloads.

Public releases publish to `couchmix/couchmix-launcher` by default. To publish
to a separate public GitHub repository instead, set the Actions repository
variable `COUCHMIX_RELEASE_REPOSITORY` to an existing public `OWNER/REPO`. Both
installers and the CLI embed the selected repository's versioned release URLs.
Publishing checks that the destination is public before creating a draft. For a
separate destination, set the Actions secret `COUCHMIX_RELEASE_TOKEN` to a token
with **Contents: write** on that repository. The source tag triggers the
workflow and GitHub creates the matching release tag in the artifacts
repository. A release into the source repository uses its existing tag.

Manual release builds and pushes to `verify/release-candidate` assemble the
kit and test the installed CLI. The gates cover installation and static cart
auditing on five hosts, and embedded Python on Windows x64 and ARM64. No
gate plays a game, so try a candidate against a paired TV (`couchmix new`,
then `couchmix dev`) before tagging it.

Publication uploads and checks every asset on a draft, and verifies the
public downloads after publishing. Rerun the failed job after correcting a
transient upload error.

To build a local candidate for that destination, pass
`--repository OWNER/REPO` to `dev/build-release.py`. The manual workflow's
`release_repository` input overrides the variable for a test build. Successful
install-smoke jobs retain an `install-smoke-<runner>` receipt with the host,
verified kit digest, and static cart audit results.
