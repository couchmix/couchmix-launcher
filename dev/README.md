# Developing games with Couchmix Launcher

## Standalone development kit

The development kit builds Linux arm64 games on your computer and deploys them
over SSH to a Raspberry Pi 5 or ROCK 5C. The first build downloads Zig and a
Debian arm64 sysroot and verifies both against the CLI's pinned SHA-256 values.
The hardware path uses no container or VM. The supported development hosts
are Apple Silicon macOS, Linux x64, Linux ARM64 and Windows x64. Pre-release
installers, the standalone CLI, the sysroot and the console image are published
on GitHub Releases (starting with `v0.1.0-alpha.1`) and can also be assembled
locally. The acceptance report records the tested kits, checksums
and remaining device checks. [Release acceptance report](spikes/RELEASE.md)

With the CLI on PATH, create a project and start the development loop:

```sh
couchmix new my-game
cd my-game
couchmix dev
```

`couchmix new` gives coding agents a headless simulator playtest sequence in
`AGENTS.md` and gives Claude Code a `CLAUDE.md` import of those instructions.
Use `couchmix init --agents` to refresh the Couchmix section in an existing
project. Existing `CLAUDE.md` files keep their project-specific instructions.

Use `couchmix --version` to identify the installed kit and `couchmix upgrade`
to install the latest stable release from the same GitHub repository. Run `couchmix doctor`
from any directory to check host virtualization, the pinned microsandbox
runtime, the SDK cache, the local console image, the viewer port (5901 by
default) and disk usage on the SDK and simulator volumes. Paths sharing a
filesystem appear together. On Linux and macOS, doctor warns when the
simulator volume runs below the 256 MiB reserve for cart installs. On macOS,
doctor also reports whether the CLI runs natively on Apple Silicon or under Rosetta.
Each failed check includes diagnostic details. `couchmix doctor --json`
returns one object with an `ok` boolean and per-check results. Both formats
exit 0 when the host is ready and 1 when a check fails. On a fresh host,
`ON FIRST USE` (JSON `"status": "pending"`) identifies downloads that the
first session will perform automatically. Run `couchmix doctor --install`
to cache the runtime, toolchain, sysroot and image before working offline.
Both modes leave the VM powered as they found it.

With no TV configured, `couchmix dev` selects the local browser simulator
on hosts with supported virtualization. On other hosts it looks for a hardware TV
and offers to pair. On first run the simulator runtime and console image
download alongside the starter's Arm64 toolchain and sysroot. Compilation
starts as soon as the SDK is ready, while the simulator continues booting. The terminal
shows transfer rates and build progress. The TV opens when the game produces
its first frame. Later runs reuse the cached downloads.

To develop on a hardware TV instead,
enable Developer mode on the TV and run `couchmix dev --target console` (or
`couchmix pair`, or press `t` while `couchmix dev` is running). With one
discoverable console, enter the six-digit code shown on that TV and
confirm **Allow** there. The CLI keeps its dedicated SSH identity and the
pinned host key under `~/.config/couchmix-dev/`. Use `--console ID` if several
TVs are available.

The SDL3 starter supports a gamepad or keyboard, Home pause and resume,
and saving on quit. Put C and C++ sources in `src/` and game resources in
`assets/`. The dev loop watches both directories. The starter mirrors assets
into `build/cart/assets/`, including renames and deletions. Dotfiles, OS
metadata, and files excluded by the watcher's Git ignore rules stay out of
the cartridge. Asset, manifest and cover edits skip compilation and linking
when the code is up to date. For custom builds, keep generated files outside
the configured watch globs or list them in the project’s `.gitignore`. Saves
to watched inputs during a build trigger a follow-up build.

The starter compiles changed sources in parallel and links the math library.
`couchmix dev` and `couchmix run` (including `--watch`) use `-O1 -g`.
For smaller uploads over Wi-Fi, set `COUCHMIX_DEV_DEBUG=line-tables`
to keep source file and line information for stack traces. Release builds
use `-O2`, and the stock starter strips debug sections when linking the release binary. Each profile keeps its own object files, so switching back can
reuse previously compiled sources. Custom builds can read
`COUCHMIX_BUILD_PROFILE` (`dev` or `release`) from their environment.

On macOS, FSEvents batches saves for 20 ms before delivery, then the dev
loop checks for another 20 ms of quiet. Other backends use a 50 ms quiet
interval. The loop streams game logs and reports
the time from detecting an edit to the first frame. The CLI packs a directory
cart locally on each rebuild. Simulators and paired TVs with delta sync
request only the file contents missing from their install.
The terminal keeps two lines below the scrolling game logs. The first shows
FPS, frame time, memory, resolution and the TV URL when a viewer is available.
The second lists hotkeys, including `q` to end the session. A newline in
game stdout appears in the terminal and the TV’s Logs drawer as soon as
the game prints it. For a fatal signal, the simulator resolves the game’s
stack frames against the executable from that launch. The terminal and
TV crash card show source locations when debug information is available.
Projects created with an older SDL3 starter can add these flags to the dev profile in
`build.py` and rebuild to see callers in the stack. Custom C and C++ builds can also keep frame pointers with
`-fno-omit-frame-pointer -mno-omit-leaf-frame-pointer`.

```sh
couchmix build
couchmix check --static --json
couchmix check --target console --json
couchmix screenshot --target console -o frame.png
couchmix pack build/cart -o dist/my-game.cmx
```

For an unmodified SDL3 starter, `pack` finds the project from the input cart
path and builds it for release, including when invoked from the project's
parent directory. Use `--no-build` to archive exactly the prepared tree.
For a custom builder, choose `--build` or `--no-build` explicitly.
`pack --build` runs the configured build with the managed release toolchain
first and accepts the same repeatable `--bundle-from DIR` option as
`couchmix build`.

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
final save. The simulator stays warm for 25 idle minutes by default on images that support idle shutdown. Run
`couchmix down --target sim` to stop it. Use
`couchmix dev --target sim --ephemeral` to also stop the VM on exit or when
switching away from the simulator. The named volume keeps carts, saves and logs.
To change the warm restart window, use `couchmix dev --target sim --idle-timeout 15`.
Set the timeout to 0 to keep the simulator running indefinitely. Using another CLI command
that retains the simulator cancels the timer. Games, downloads and pack
transfers pause an armed timer. A full idle interval starts when they finish. Leaving a
browser TV open on the idle launcher lets the timer expire. Concurrent dev
sessions keep the VM awake.
A dev session on a paired LAN simulator clears its idle timer. Stop that
simulator from its host with `couchmix down --target sim`.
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

For another build system, set `build` in `couchmix-dev.json`. Set
`"toolchain": "couchmix-1"` to use the managed tools during `run` and
`dev`. `couchmix build` supplies `CC`, `CXX`, `AR`, `LDFLAGS`,
`PKG_CONFIG_LIBDIR`, `PKG_CONFIG_SYSROOT_DIR`, `COUCHMIX_SYSROOT` and
`CMAKE_TOOLCHAIN_FILE`. Use `--bundle-from DIR` for additional shared
libraries that your cart must ship. The audit checks their dependencies
and 16 KiB segment alignment before copying them. The SDK relocates both
pkg-config and CMake package metadata. If the host has no pkg-config, Zig
builds the pinned u-config source included in the sysroot.

To try an unpublished kit, build the sysroot on a Debian release machine,
then assemble the zipapp and render the installers:

```sh
python3 dev/sdk/build-sysroot.py -o dist/couchmix-1-sysroot-0.1.0.tar.zst
python3 dev/build-release.py --tag v0.1.0 --archive dist/couchmix-1-sysroot-0.1.0.tar.zst
```

Copy the contents of `dist` to the development computer. On macOS or Linux,
set `export COUCHMIX_ARTIFACT_DIR="$PWD/dist"` and run `sh dist/install.sh`.
`install.sh` verifies SHA-256 checksums without requiring Python first, skips
macOS's `/usr/bin/python3` stub when Xcode Command Line Tools are not
installed, and automatically installs a pinned standalone Python 3.13 runtime
under `~/.local/share/couchmix/` if no suitable Python 3.9+ is on `PATH`.
In PowerShell on Windows x64, set `$env:COUCHMIX_ARTIFACT_DIR = (Resolve-Path dist).Path`
and run `. ./dist/install.ps1`. Keep the variable set for the first build
so it can use the local sysroot. Both installers and the build command
check local artifacts against the same SHA-256 digests as downloads.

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
C and C++ builds on four hosts, embedded Python on Windows x64, the x64 WHP
probes, and browser/game/save tests on both Linux and Windows x64. On hosted
Windows, `COUCHMIX_SIM_ATTACHED=1` keeps the microsandbox process in the runner's
job. The installed `couchmix up` creates the same labeled guest, PID 1, loopback
viewer and ext4 state volume, and `couchmix down` controls shutdown. Switching
startup modes recreates a stopped sandbox using its existing named state volume.

Only a version tag promotes the tested index. Tag builds check anonymous
package visibility before building and again before promotion. On retry they
recover a previously promoted index by digest and verify its source revision.
Publication verifies anonymous access to the version and digest, uploads and
checks every asset on a draft, and verifies the public downloads after publishing.
Rerun the failed job after correcting package access or a transient upload error.

To build a local candidate for that destination, pass
`--repository OWNER/REPO` to `dev/build-release.py`. The manual workflow's
`release_repository` input overrides the variable for a test build. Successful
native jobs retain a `native-build-<runner>` receipt with the build host,
verified kit and SDK digests, and the C and C++ executables' digests and
audited dependencies. The C++ probe uses iostream and SDL3.

### Local simulator

With a full release kit on a virtualization-capable host, `couchmix dev` starts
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
The Halo test runs used disposable private catalogs for their test games.

The release CLI embeds the exact multi-architecture image digest. For local
image development only, a checkout or hardware-only candidate can use
`COUCHMIX_DEV_IMAGE=registry/repository@sha256:<digest>`. The runtime reads
its local image cache and pulls missing images. `COUCHMIX_DEV_CONTAINER`,
`COUCHMIX_DEV_VOLUME` and `COUCHMIX_DEV_PORT` select an isolated sandbox,
named volume and loopback port. [Runtime verification](spikes/M0.md)

### Verification status

On Linux x86_64 and arm64 the installed CLI built the SDL3 starter as both C
and C++ with Zig 0.15.2. The arm64 developer host was the physical ROCK 5C.
Both architectures produced executables that passed the arm64 ELF and 16 KiB
alignment checks. A C++ build using iostream needed only `libSDL3.so.0` and
`libc.so.6` at runtime. Two local builds with Zstandard 1.5.7 produced the same
175,238,203-byte sysroot archive, SHA-256
`7d970f6af447680401f015d02a76516cbaf4f15d9e251c34aae00de5dc1e37bc`.
A CMake build using an SDK cache path with spaces loaded SDL2, SDL2_image,
SDL2_mixer, SDL2_ttf and SDL2_net and linked all five shared libraries.
The CLI streams the verified archive into the SDK cache. Python 3.9–3.13
uses the decoder supplied by the pinned Zig standard library.

On the ROCK 5C, the installed CLI observed the game shim acknowledge Home
and Resume for both SDL3 starters. The C and C++ builds reached their first
frames in 2.116 s and 0.182 s, saved their selected colors, and exited
normally in 0.097 s and 0.029 s after SIGTERM. An x86_64 Linux KVM guest
running the ARM64 `hello_sdl3` cart also acknowledged both transitions.

With HDMI-A-1 connected and powered off, `screenshot` reported that the
output was asleep. A separate active compositor on the same board captured
both starters at 1920×1080. Each image contained 3,600 pixels of the
starter's teal square. The physical output remained asleep throughout.

A 67,176,854-byte cart took a median of 9.33 s to push
and prepare over Wi-Fi, triggering delta sync. With delta sync, changing a
32,787-byte asset sent only that asset and protocol metadata. The update took
4.18 s, including 3.23 s of supervisor preparation. These tests used a disposable
checkout supervisor because the board's installed version expects the older
cart format. The same board installed and updated a game and its content pack
over Wi-Fi from the installed CLI's local catalog. See the [measurements and setup](spikes/PUSH.md).

The ROCK 5C has run C and C++ carts built on each supported development
host. Pi 5 hardware verification was deferred for this milestone. The tag workflow verifies
the image index, native SDK and installed browser console before publishing
the kit. [Per-host board results](spikes/NATIVE-CARTS.md)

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

To attach a viewer that is already running, start the dev session in the game
project with `couchmix dev --console ID --viewer-port 5901`. Use the local
port of your SSH forward if it differs. After the first successful build and
launch, **Push to paired TV** installs that build and leaves the TV's running
game alone. The CLI keeps the cart, SSH identity and pinned host key on the
developer’s computer. A failed transfer can be retried from the HUD. Closing
the dev session or forgetting its pairing removes the button.

On Linux, Chromium displayed the live labwc compositor through wayvnc,
and played distinct left and right tones sent through the game's PulseAudio
socket. Both display modes produced screenshots at their physical resolutions
(1920×1080 and 3840×2160). Home and reset ran against a live supervisor.
The browser gamepad tests inject Gamepad API state. A private OpenSSH test
console verified viewer-triggered transfer, retries and rejection of a
changed host key. The installed release candidate subsequently passed the packaged-image
checks on Linux x64, Linux ARM64 and Windows x64. Physical Bluetooth
controller testing was deferred for this milestone. [Installed Linux browser checks](spikes/SIM.md)
· [Packaged image results](spikes/M0.md#packaged-console-verification)
· [Native Windows results](spikes/WHP.md)

## Legacy checkout entrypoint

The checkout entrypoint `dev/couchmix-dev` and the installed `couchmix`
accept the same project configuration, targets, commands and JSON schemas.
For example, run `dev/couchmix-dev up --target sim --no-open` with a
digest-pinned image to start the browser TV from a checkout.

## Your game

Build it for aarch64 Linux, with any engine, into a cartridge tree with a
`manifest.json`: [Making games for Couchmix](../docs/DEVELOPING.md) has
the format and what the console gives a game. From the checkout, run
`dev/couchmix-pack TREE -o game.cmx` and `dev/couchmix-dev push game.cmx --launch`.
See [console/carts](../console/carts/) for small examples in C.

## While it runs

- `couchmix-dev logs` follows your game's log: what it prints, and the
  console's own lines about it. It moves on to each new run.
- `couchmix-dev stats` shows frames per second, frame time (p50 and p99),
  memory and the size the game draws at (`drawn at 1920x1080 on a
  3840x2160 screen at scale 2`) every second. The dev console measures functional behavior under software rendering.
  Memory there is the game's resident set; on hardware it's the game's
  systemd scope, whose `MemoryMax` scales automatically from system RAM
  (`~1.2 GiB` on 2 GB boards, `~3 GiB` on 4 GB boards, and capped
  at `3.5 GiB` on 8 GB – 32 GB boards). `couchmix-dev up
  --mode 3840x2160` gives the dev console a 4K screen; its labwc scales
  the game up in software, so a game there runs slower at 4K than at
  1080p though it draws 1920x1080 either way.
- `couchmix-dev push some.cmx [--launch]` copies any cart over, prepares and
  installs it durably on the console before reporting success, and with
  `--launch` starts it afterwards. Give it a tree and it packs it first. An
  identical repeat push skips re-uploading and confirms the existing install.
  On simulators and hardware TVs that advertise file-based updates, a tree
  push sends a file index, the sibling manifest, and the payloads the console needs. Editing one
  file sends just that file's bytes plus metadata. The console rebuilds the
  stored archive and hardlinks verified, mode-matching files into a fresh
  installation. Prepacked carts keep their exact archive bytes. Older consoles
  and trees that exceed the stored archive limit use the full archive transfer.
  A failed update leaves any previous version playable, and pushing while the
  old version is running lets that session finish on its existing tree while
  making the update ready for the next launch. `couchmix-dev run` prepares
  staged updates the same way before restarting the game.

Manually copied dev archives that were not prepared during push still validate
and install in the background on first launch, with up to 120 seconds for
preparation. Status and Cancel stay responsive. Cancellation prevents the
pending request from starting a game.
The installation identity includes the SHA-256 of both the archive and its
sibling manifest, along with the installation format. Validated installations survive supervisor restarts and Pi reboots.
An unchanged archive reuses its installed tree without extracting or hashing
its complete payload again. Packed developer launches verify file and parent
metadata on the preparation worker. Status and Cancel remain available during
that verification. Creating or retiring a hardlink changes inode change time.
File-based installations can verify that change against the recorded content
digest. Earlier stat-only installations retain their strict metadata checks.
The game receives a read-only installed tree through
the normal jail. Its launch deadline starts when its process does.

Developer installations reside below `dev-trees/.installed-v1/`. Each archive
identity has a complete `root/`, an `installed.json` validation receipt, and a
`published.json` commit receipt. Publication follows file and parent directory
synchronization. A renamed candidate without its commit receipt requires repair.
Startup snapshots abandoned staging trees and temporary source receipts before
accepting requests. A background worker removes only that snapshot. Source
locators retain the archive digest and freshness fields, including change time.
A cancelled or interrupted request cannot publish an incomplete installation.
An undo record covers promotion of the archive, sibling manifest, and source
locator. After a supervisor crash, startup restores an interrupted promotion
before accepting commands. Interrupting a client transfer keeps a running game
on its existing tree. Restarting the supervisor retains its usual behavior of
reaping orphaned games, and the recovered cart is available to launch again.
Existing installations remain usable if replacement runs out of storage.
Saved player data remains outside these installation directories.

Replacing an archive at the same source path retires its previous installation
after the new source locator becomes durable. Other source references, active
games, and preparation borrowers keep shared content installed. Retirement
uses a guarded trash rename; synchronization and deletion stay off the control
loop. A durable ticket records only that source's previous content identity.
Restart recovery resumes known tickets and reclaims owned abandoned trash.
A failed or cancelled locator commit keeps the previous installation usable.
Candidate ownership tickets also precede publication. Cancellation and restart
recovery reclaim unreferenced candidates through the same guarded trash path.
Referenced candidates retain their content and remove known repair leftovers.

Supervisor `dev_install` events separate reuse, required storage, and completed
installation. Completed events record validation, hashing, extraction, file
creation, writes, and synchronization costs. Extraction reports CPU time and
compressed input bytes. These input counts describe archive content, not
physical storage reads. Reused installations report zero asset installation
bytes.

## On a hardware console (Raspberry Pi 5 or Radxa ROCK 5C)

A console from the Couchmix image has developer mode on from its first
boot, and always says on its network that it's there (over mDNS, as a
`_couchmix._tcp` service: its id and whether it's in setup, has developer
mode off, or is ready to pair). From your computer, on the same network:

1. **Plug it in** to the TV and power, and go through first-time setup on
   the TV. Join it to your Wi-Fi there (or plug in Ethernet).
2. **Find it:** `couchmix-dev find` lists each console that answers, with
   its id, address and what to do next with it.
3. **Pair:** `couchmix-dev pair`. The TV asks **Allow this computer?** and
   shows a 6-digit code; type that code at the `Code on the TV:` prompt.
   When it matches the code worked out here, `pair` says **Codes match.
   Choose Allow on the TV.**: choose Allow, and it's done.
4. **Push:** `couchmix-dev push game.cmx --launch`, `couchmix-dev run
   --watch`, `logs` and `stats` now go to that console: the first one you
   pair is the default, so there's no `--target` to give.

Pairing creates or reuses a dedicated key in `~/.config/couchmix-dev/id_ed25519` and sends its public half. Pass `--key some.pub` to use your own key. The console
adds it, with SSH for keys only and sudo without a password, when someone
chooses Allow on the TV, and not before. The code is how you know the
console you paired with is the one on your TV: it's worked out on both
sides from both keys and a random number each, so something else on the
network that answers in the console's place can't make the TV's code and
this computer's come out the same. If they don't match, `pair` says so and
pins nothing: choose **Don't allow** on the TV. (A mistyped code ends the
same way; choose Don't allow and pair again.) `pair` never shows its own
code: you read the TV's.

After pairing, a console is reached by its id at its last address, with
its SSH host key pinned (`~/.config/couchmix-dev/known_hosts`, as
`couchmix-<id>`) and the key you paired, never by trusting whatever key
answers. If it doesn't answer there (DHCP gave it another address), it's
looked for again by its id and tried once where it is now. What's
remembered is in `$XDG_CONFIG_HOME/couchmix-dev` (`~/.config/couchmix-dev`):
`consoles.json`, the pins, and `pairing.json` while a pairing waits for
its code (a salted hash of it, never the code).

- More than one console: `--console ID` (or its name) picks one for a
  command; `couchmix-dev use ID` makes it the default, and inside a project
  also writes `"target": "console"` and `"console": ID` into
  `couchmix-dev.json`. `COUCHMIX_CONSOLE` picks one for a shell.
  `couchmix-dev forget ID` forgets one and its pin.
- Nothing found: `find` says whether it couldn't send at all (on macOS,
  allow Local Network access for your terminal, or the app it runs in, in
  System Settings > Privacy & Security > Local Network; a sandbox or a
  firewall says so too) or sent and heard nothing. When multicast finds
  nothing it asks every address in this computer's /24 by itself;
  `--host ADDR` asks one address (Settings > About on the TV shows it),
  `--subnet CIDR` a range, and `--wait 60` keeps asking while the console
  boots or joins the network.
- `next` in `find --json` is `ready` (paired), `pair`,
  `turn_on_developer_mode` (it was turned off: Settings > About > Developer
  mode > Turn on), `finish_setup`, or `verify`: more than one machine
  answered as that console, so check its address on the TV and give that
  to `pair --console`.
- A coding agent can do all of this for you: `couchmix-dev init --agents`
  writes how (find, act on `next`, ask you for the TV's code, push) into
  the project's `AGENTS.md`. `pair --json` and `pair --code NNNNNN --no-wait
  --json`, then `pair --finish --json`, are its steps.
- ssh by hand: `ssh -o HostKeyAlias=couchmix-ID -o
  UserKnownHostsFile=~/.config/couchmix-dev/known_hosts couchmix@ADDRESS`.

`--console user@host` reaches a console through your own SSH configuration, and with nothing paired, `--target console` means
`couchmix@couchmix.local` as before. The user is the one the console runs
as: the supervisor's socket is in that user's runtime directory.
`COUCHMIX_DEV_SSH` passes more ssh options, such as `-F` and a config file.
`up` and `down` don't apply: a hardware console starts at boot.

Developer mode turned on at first boot is for making games: it doesn't
make the extras (the reboot fallback's dry run, and the user in
systemd-journal), which `console/pi/deploy.sh` and setup.sh need for
working on Couchmix itself. Turn developer mode off and on from the TV
(Settings > About > Developer mode), and it makes them. A deploy doesn't
keep developer mode on for good there, as it does on a console set up
from Raspberry Pi OS: on a console from the image, setup.sh leaves those
to developer mode. Turning developer mode off on the console takes the
keys, sudo and SSH away (and the extras, not what setup.sh built: the
runner's build packages stay), and it stays off across reboots until
it's turned on again on the TV. A console that can't reach its screen:
put the public key on the card's boot partition as `couchmix-dev.pub`
(`/boot/firmware/couchmix-dev.pub` on Pi 5, or `/boot/couchmix-dev.pub`
on ROCK 5C), and it's on at the next boot with that key.
