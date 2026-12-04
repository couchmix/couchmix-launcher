# Developing games with Couchmix Launcher

## Standalone development kit

The development kit runs, audits, packs and deploys Linux arm64 games from your
computer to the local browser simulator or over SSH to a Raspberry Pi 5 or
ROCK 5C. Bring your own engine or toolchain (such as Godot, LÖVE, Defold,
Cargo, or CMake) to produce a Linux `aarch64` cartridge tree or `.cmx` archive.
The hardware path uses no container or VM. The supported development hosts are
Apple Silicon macOS, Linux x64, Linux ARM64 and Windows x64. Pre-release
installers, the standalone CLI and the console image are published on GitHub
Releases (starting with `v0.1.0-alpha.1`) and can also be assembled locally.

With the CLI on PATH, start a new game and play it:

```sh
couchmix new my-game
cd my-game
couchmix dev
```

`couchmix new [DIR]` (default `my-game`) writes a starter project into a new
or empty directory: a small SDL3 game in C (`src/main.c`) where every
connected controller is a player that moves, hops on A and changes colour on
B, its `build.py`, and its cart (`cart/`) with the program already built for
the console. The first `couchmix dev` plays it with no compiler installed.
The project's `build` command is `python3 build.py`. It rebuilds
`cart/bin/game` only once `src/` changes (`.build-stamp` records the
sources it was built from), and then uses the first way it finds: a native
compiler with SDL3 on Linux aarch64, an aarch64 cross compiler with SDL3 for
arm64 on Linux, or Docker or Podman, where it makes a small Debian image with
both the first time. The project's README says how to install each.
`couchmix new --agents` also writes `AGENTS.md`, as `init --agents` does.

For a game you already have, initialize a game project and start the
development loop:

```sh
cd my-game
couchmix init --cart build/cart --agents
couchmix dev
```

`couchmix init --agents` writes a headless simulator playtest sequence in
`AGENTS.md` (and refreshes the Couchmix section in an existing project).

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

With no console configured and no `--target`, `couchmix dev` looks for
consoles on the network before it starts the simulator: about two seconds,
or until the first console answers when there's a card to pair by. With
nobody at the keyboard (a script, an agent) and no card it doesn't look,
and starts the simulator at once. The console with your card proves it
holds the card's secret (and this computer proves it does too), so it pairs
with no code to type: its SSH host key is pinned as `couchmix pair` pins
it, it becomes your default console, and the game plays on the TV. The
first time a card's console hasn't come up yet, `couchmix dev` waits up to
two minutes for it (Ctrl-C uses the simulator instead). A console that
answers but won't take the card says why (for example, that it only pairs
with a computer on its own network). The kit keeps each card it prepared, secret
included and readable by you only, until its console pairs, for at most 30
days; the console drops its copy once paired, when developer mode goes off,
or after 30 days.

Without a card, one console found that isn't paired is offered once:
`Found Living room on your network. Play on the TV? [Y/n]`. Yes pairs with
the six-digit code on the TV, then develops there (if that pairing doesn't
work out, it says why and uses the simulator); no uses the simulator and is
remembered for that console (`couchmix pair` still pairs with it). With
several, `couchmix dev` lists them with the simulator to choose from. With
nobody at the keyboard it uses the simulator. A console still in first-time
setup pairs too, the TV asking over the setup screens, as long as its
developer mode is on (it is from first boot); `couchmix find` says
`finish_setup` for one that can't pair yet.

### Everyday use

Use `couchmix --version` to identify the installed kit, `couchmix upgrade`
to install the latest stable release from the same GitHub repository, and
`couchmix uninstall` to remove the installed CLI, PATH entry, caches, local
simulator resources, paired console config and pending cards (pass `-y` /
`--yes` to skip confirmation).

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

Run `couchmix doctor` from any directory to check host virtualization, the pinned
microsandbox runtime, the local console image, the viewer port (5901 by
default) and disk usage on the cache and simulator volumes. Paths sharing a
filesystem appear together. On Linux and macOS, doctor warns when the
simulator volume runs below the 256 MiB reserve for cart installs. On macOS,
doctor also reports whether the CLI runs natively on Apple Silicon or under Rosetta.
Each failed check includes diagnostic details. `couchmix doctor --json`
returns one object with an `ok` boolean and per-check results. Both formats
exit 0 when the host is ready and 1 when a check fails. On a fresh host,
`ON FIRST USE` (JSON `"status": "pending"`) identifies downloads that the
first session will perform automatically. Run `couchmix doctor --install`
to cache the runtime and image before working offline.
Both modes leave the VM powered as they found it.

With no TV configured and none taken up on the network (see
[First run on a TV](#first-run-on-a-tv)), `couchmix dev` selects the local
browser simulator on hosts with supported virtualization. On other hosts it
looks for a hardware TV and offers to pair (a prepared card's console pairs
by itself there too). On first run the simulator runtime and console image
download automatically. If the project defines a `build` command in
`couchmix-dev.json`, the initial build runs in parallel while the simulator
boots. The terminal shows transfer rates and build progress. The TV opens when
the game produces its first frame. Later runs reuse the cached downloads.

To develop on a hardware TV instead,
enable Developer mode on the TV and run `couchmix dev --target console` (or
`couchmix pair`, or press `t` while `couchmix dev` is running). With one
discoverable console, enter the six-digit code shown on that TV and
confirm **Allow** there. The CLI keeps its dedicated SSH identity and the
pinned host key under `~/.config/couchmix-dev/`. Use `--console ID` if several
TVs are available.

Use `couchmix find` to discover TVs on the local network. If multicast is
unavailable, use `couchmix find --host ADDRESS`. Pairing pins the TV's SSH
host key. `couchmix use ID` selects the default console, and `couchmix forget ID`
removes its local pairing. To use an existing SSH configuration, pass
`--console user@host` or set `COUCHMIX_CONSOLE`.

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
cart locally on each rebuild. Simulators and paired TVs
request only the file contents missing from their install.
The terminal keeps two lines below the scrolling game logs. The first shows
FPS, frame time, memory, resolution and the TV URL when a viewer is available.
The second lists hotkeys, including `q` to end the session. A newline in
game stdout appears in the terminal and the TV’s Logs drawer as soon as
the game prints it. For a fatal signal, the simulator resolves the game’s
stack frames against the executable from that launch. The terminal and
TV crash card show source locations when debug information is available.
Custom C and C++ builds can keep frame pointers with
`-fno-omit-frame-pointer -mno-omit-leaf-frame-pointer`.

```sh
couchmix check --static --json
couchmix check --target console --json
couchmix screenshot --target console -o frame.png
couchmix pack build/cart --no-build -o dist/my-game.cmx
```

If a project has a `build` command in `couchmix-dev.json`, choose `--build` or
`--no-build` explicitly when running `couchmix pack`. `pack --build` runs the
configured build with `COUCHMIX_BUILD_PROFILE=release` first and accepts
repeatable `--bundle-from DIR` options to validate and copy additional shared
libraries (checking dependencies and 16 KiB segment alignment) into the cart's
`lib/` directory. Without a `build` command, `couchmix pack` archives the
prepared tree directly.

Both check modes run the project's configured build before auditing its cart.
The runtime check reports the game's observed peak in bytes. It compares that
peak with representative game budgets of 1,177 MiB on a 2 GB board, 3,020 MiB
on a 4 GB board and 3,584 MiB on an 8 GB board. Firmware reservations vary.
On a scoped game, `scope_budget_bytes` reports that console's enforced
`MemoryMax` and `fits_scope_budget` gives the comparison. A console without
a game scope reports an RSS estimate. The check samples after launch and
resume and includes the scope peak from the final supervisor event when available.
By default, the check fails if the peak exceeds the actual scope limit or the
largest reference budget (3,584 MiB). Use `couchmix check --board 2GB` or
`--board 4GB` to require a fit on a smaller board as well.

While the dev loop is running, press `r` to rebuild, `s` to reset the
save and relaunch, `h` for Home, `p` to save a PNG in `build/screenshots/`
and copy it to the macOS clipboard, `t` to switch between
the TV and the simulator, or `c` for the runtime checks. Press `o` to open
the simulator's TV window, including after starting with `--no-open`. On a
hardware TV, `o` opens the loopback viewer configured with `--viewer-port`.
`q` or Ctrl-C in a local simulator dev session asks the game to quit and waits for its
final save. The simulator stays warm for 60 idle minutes (1 hour) by default, whether started
by `couchmix up` or `couchmix dev`. Run `couchmix down --target sim` to stop it now. Use
`couchmix dev --target sim --ephemeral` to also stop the VM on exit or when
switching away from the simulator. The named volume keeps carts, saves and logs.
To change the idle shutdown window, pass `--idle-timeout MINUTES` to `couchmix up` or
`couchmix dev` (for example `couchmix up --target sim --idle-timeout 15`) or set
`COUCHMIX_IDLE_TIMEOUT`. Set the timeout to 0 to keep the simulator running indefinitely.
Games, downloads, pack transfers and active dev sessions pause the idle timer; a full idle
interval starts again when they finish. Browsing the launcher resets the timer, while leaving
a browser TV open and untouched lets it expire, and closing the browser pauses launcher
animations so the idle VM uses minimal CPU.
A dev session on a paired LAN simulator pauses the simulator's idle timer while connected.
Stop that simulator from its host with `couchmix down --target sim`.
From another terminal, `couchmix input --pad 1 A right:500ms`
exercises the input service on the selected console.

Run `couchmix serve` in the project to try **Add a game**, updates and
content packs on a running sim or a paired TV. Open the printed catalog
URL in **Add a game** while the command is running. For a simulator the CLI
copies the staged files into the guest over msb (local) or SSH (paired LAN)
and serves them on guest loopback. On hardware the paired SSH connection authorizes the
project's HTTP address and path for the session. Reusing the project and
port keeps its catalog URL stable.

`couchmix publish --repo OWNER/REPO` uses an authenticated GitHub CLI to
upload the game, its cover and its local content packs. It advances the
game's numeric release and merges the current published catalog, so players
can enter `OWNER/REPO` on the TV to follow every game. If publication is
interrupted, rerun from the same checkout. The CLI rebuilds the game and
resumes an identical upload or starts a draft for the changed assets.
Abandoned drafts stay private. If another publisher wins the same catalog
generation, rerun to merge that release before publishing.

The starter project lives in `dev/kit/starter`, with its cart committed
prebuilt. After changing its sources or build flags, run
`python3 dev/build-starter.py` (it needs Podman or Docker) to rebuild
`cart/bin/game` and its `.build-stamp` in a container and audit the cart, and
commit them together; `dev/tests/test_new.py` fails while the stamp and the
sources disagree.

To try an unpublished kit, assemble the zipapp and render the installers:

```sh
python3 dev/build-release.py --tag v0.1.0 --image-layout /path/to/layout
```

Copy the contents of `dist` to the development computer. On macOS or Linux,
set `export COUCHMIX_ARTIFACT_DIR="$PWD/dist"` and run `sh dist/install.sh`.
`install.sh` verifies SHA-256 checksums without requiring Python first, skips
macOS's `/usr/bin/python3` stub when Xcode Command Line Tools are not
installed, and automatically installs a pinned standalone Python 3.13 runtime
under `~/.local/share/couchmix/` if no suitable Python 3.9+ is on `PATH`.
In PowerShell on Windows x64, set `$env:COUCHMIX_ARTIFACT_DIR = (Resolve-Path dist).Path`
and run `. ./dist/install.ps1`. Both installers check local artifacts against
the same SHA-256 digests as downloads.

Pass `--image-layout /path/to/layout` to `dev/build-release.py` to make a
full candidate from the two native guest images assembled by
`dev/console/image-index.py`. The build verifies the OCI index, both child
manifests and their configs before embedding the same index digest used on
release. For private testing, an OCI archive can be imported into the pinned
microsandbox installation under the immutable reference printed by the image
build. A published kit pulls that index from GHCR on first sim launch.

Public releases publish to `couchmix/couchmix-launcher` by default. To publish
to a separate public GitHub repository instead, set the Actions repository
variable `COUCHMIX_RELEASE_REPOSITORY` to an existing public `OWNER/REPO`. Both
installers and the CLI embed the selected repository's versioned release URLs.
Publishing checks that the destination is public before creating a draft. For a
separate destination, set the Actions secret `COUCHMIX_RELEASE_TOKEN` to a token
with **Contents: write** on that repository. The source tag triggers the
workflow and GitHub creates the matching release tag in the artifacts
repository. A release into the source repository uses its existing tag.

The console image lives at `ghcr.io/<lowercase-release-owner>/dev-console`.
Before the first tag push, a package admin must prepare that public package.
If the package already exists, verify its contents and visibility in GitHub
Packages. For a new package, sign into GHCR with permission to create packages
in the destination account and push a scratch image under a non-release tag:

```sh
image=ghcr.io/example-studio/dev-console  # substitute the release repository's owner
printf 'FROM scratch\nLABEL org.opencontainers.image.description="Couchmix package bootstrap"\n' |
  docker build --tag "$image:visibility-bootstrap" -
docker push "$image:visibility-bootstrap"
```

In the package settings, choose **Change visibility → Public**. Run
`skopeo list-tags --no-creds "docker://$image"` to verify anonymous access.
Grant the workflow's source repository write access under **Manage Actions access**
when using its GitHub token. For a different owner, set the Actions secret
`COUCHMIX_PACKAGE_TOKEN` to a classic PAT with `write:packages` and package
write access, and the variable `COUCHMIX_PACKAGE_USER` to its GitHub username.
These credentials apply only to image promotion. [GitHub package visibility and access](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)

Manual release builds and pushes to `verify/release-candidate` build both native
guest images, assemble the full kit, and test the installed CLI. The gates cover
installation and static cart auditing on four hosts, embedded Python on Windows
x64, and browser/game/save tests on Linux KVM and Windows x64 WHP. On hosted
Windows, `COUCHMIX_SIM_ATTACHED=1` keeps the microsandbox process in the runner's
job. The installed `couchmix up` creates the same labeled guest, PID 1, loopback
viewer and ext4 state volume, and `couchmix down` controls shutdown. Switching
startup modes recreates a stopped sandbox using its existing named state volume.

The `v0.1.0-alpha.1` kit passed a manual simulator startup check on Apple
Silicon with HVF. Scripted save recovery on that host, physical Pi 5 deployment,
and physical Bluetooth input through the viewer still need recorded results.
The [installed simulator check](tests/installed-sim.py) exercises save recovery across a restart.

Only a version tag promotes the tested index. Tag builds check anonymous
package visibility before building and again before promotion. On retry they
recover a previously promoted index by digest and verify its source revision.
Publication verifies anonymous access to the version and digest, uploads and
checks every asset on a draft, and verifies the public downloads after publishing.
Rerun the failed job after correcting package access or a transient upload error.

To build a local candidate for that destination, pass
`--repository OWNER/REPO` to `dev/build-release.py`. The manual workflow's
`release_repository` input overrides the variable for a test build. Successful
install-smoke jobs retain an `install-smoke-<runner>` receipt with the host,
verified kit digest, and static cart audit results.

### Local simulator

With the release kit on a virtualization-capable host, `couchmix dev` starts
the simulator by default when no TV is paired or configured. Select it explicitly with
`couchmix dev --target sim`. When targeting the simulator, `run`, runtime
`check`, `push` and project `serve` also start it on demand. On an interactive
terminal, `run`, `push --launch` and `serve` open the TV when they start a
guest. Logs, stats, input and screenshots operate on the running guest.
To change the image, viewer port or display mode of a running simulator,
stop it first with `couchmix down --target sim`. The next launch downloads
any new image before replacing the stopped sandbox and reuses its named volume.
The simulator reuses a working copy of the pinned
microsandbox runtime or installs it automatically into the Couchmix cache. Use the following
commands for an unattended start and a save-preserving shutdown.

```sh
couchmix up --target sim --no-open
couchmix down --target sim
```

Open the TV link printed by `couchmix up` or `couchmix dev`. The link includes a browser access key and uses loopback port 5901 by default.
`couchmix up` shows progress for the simulator runtime and console image,
then returns when the launcher displays its first frame and the supervisor
responds. The viewer and its regular metrics are accessible
while the launcher loads. To view another development computer over SSH,
forward port 5901 to your own loopback
interface. The named volume survives stopped sandboxes and image upgrades.

To develop on one computer and play on another computer's simulator, start
the TV on the simulator host with `couchmix up --target sim --lan`. Run the
printed `couchmix pair --console ADDRESS` command on the development computer.
Enter the code shown on the TV, then choose **Allow** there. In your game
directory, run `couchmix dev`. If the project already targets another device,
use `couchmix dev --console ID` with the ID printed by pairing.

The TV stays on host loopback. LAN mode publishes pairing on TCP 7979 and
key-only SSH on TCP 7922. The CLI sends game updates and viewer events over
SSH. On the simulator host, `couchmix up --target sim` reuses the saved
LAN settings. To change them, run `couchmix down --target sim` there first.
Starting with `--lan` uses all IPv4 interfaces and the default ports.
Use `--lan-bind ADDRESS` to choose one interface, and set
`COUCHMIX_DEV_PAIR_PORT` or `COUCHMIX_DEV_SSH_PORT` on that invocation
to override either port. Starting with `--no-lan` disables LAN access.
The named volume keeps the simulator identity and paired keys across restarts.

Linux needs read/write access to KVM. macOS requires Apple Silicon and HVF.
Windows x64 needs Windows Hypervisor Platform and a reboot after enabling it.
Its persistent state lives on an 8 GiB ext4 named disk so the jail can use
Unix file modes, hardlinks and free-space checks.
The amd64 simulator runs arm64 games through QEMU and is suitable for functional and UI
testing. Use the physical console for performance measurements.

Microsandbox checks the ownership and permissions of its catalog and its
parent directories. If it rejects a shared or group-writable home, set
`MSB_HOME` to a private persistent location with protected ancestors.

The release CLI embeds the exact multi-architecture image digest. For local
image development only, a checkout can use
`COUCHMIX_DEV_IMAGE=registry/repository@sha256:<digest>`. The runtime reads
its local image cache and pulls missing images. `COUCHMIX_DEV_CONTAINER`,
`COUCHMIX_DEV_VOLUME` and `COUCHMIX_DEV_PORT` select an isolated sandbox,
named volume and loopback port.

### Browser TV in the guest

On macOS, `up` and `dev` open a standalone 1280×720 TV window when
Chrome, Brave, or Edge is installed. The TV uses a dedicated browser profile for
window placement and audio autoplay. Press `o` to bring the TV forward.
Other browsers open the TV at its loopback URL. Repeating the command reuses a connected TV. Use `--no-open`
for an agent session.

The TV targets 60 fps and focuses the game on connect and after toolbar
clicks. Move the pointer to reveal the floating controls. The performance
pill shows measured game FPS and memory while the controls are tucked away.
If another tab owns the TV, **Take over here** moves video, audio, and
controller input to this window.

The TV requests stereo audio on connection. Browsers with stricter autoplay
settings may require a click or keypress. The sound button remembers mute
across reloads. **Virtual gamepad** defaults to Auto. Without a controller,
the keyboard plays as P1. Press a button on a newly connected controller to
take over P1. Choose On in the Dev HUD to use the keyboard alongside a
controller, or Off for raw keyboard input. The virtual gamepad maps WASD or
arrows to the D-pad, Z / X / C / V to A / B / X / Y, Space to A, Enter to
Start, Tab to Back, and Esc to Home. In fullscreen, Esc exits fullscreen.
**Split keyboard for two players**
in the Dev HUD assigns the arrows to P2, with I / O / P / [ as face
buttons, Right Shift for Start and Backspace for Back. Physical and keyboard
controllers share four player slots.

During `couchmix dev`, the TV shows build progress, reload duration, compiler
diagnostics and game crashes. Click a project source location on the error
card to open it in VS Code. Couchmix opens Cursor when it detects a Cursor
terminal or a Mac with only Cursor installed. **Copy error** copies the
diagnostic and its snippet or stack. Dismiss the error to keep using the TV,
or save a fix to clear it on the next successful reload. **Logs** shows the
session's live output, and **Copy logs** copies it. The toolbar also offers Home, Reload, Reset save,
PNG download, 1080p/4K switching, overscan guides and fullscreen. The Dev
HUD has screenshot copy in browsers with clipboard support, frame timing,
and individual controller disconnect/reconnect. **Reset save** restarts
the active development cart with a fresh save.

To test the viewer in a running Linux console session, start
`dev/console/start-audio` as the console user in its private
`XDG_RUNTIME_DIR`. Start wayvnc on `127.0.0.1:5902` and run
`python3 dev/console/viewer_server.py --novnc /path/to/noVNC-1.6.0`
with the same Wayland and runtime environment as the supervisor and
`couchmix-input`. The guest needs aiohttp, PipeWire with its PulseAudio
server, WirePlumber, the PipeWire CLI utilities, D-Bus, grim and wlr-randr.
Open the link printed by the viewer in your terminal. For an SSH forward, use the forwarded loopback port and keep the access fragment from the link.

Use `couchmix dev --console ID --viewer-port PORT` to send build events over
an existing SSH port forward. Use `couchmix push game.cmx --console ID` to
install a build on a paired TV. Add `--launch` to play it.
