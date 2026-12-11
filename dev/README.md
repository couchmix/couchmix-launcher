# Developing games for Couchmix

Build [web games](#web-games) or native Linux ARM64 and AMD64 games on your laptop and sync them to a Couchmix console over SSH.

## Install and pair

Run the release installer with `sh install.sh` on macOS or Linux, or `. ./install.ps1` in PowerShell. The installer adds `couchmix` to PATH and configures shell completion. From this checkout, run `dev/couchmix-dev` directly with Python 3.11 or later.

Open Developer mode in the console’s Settings. On the laptop, run `couchmix find` and `couchmix pair`. Match the codes shown on both screens and select Allow. To pair before first boot, flash an SD card, mount its FAT boot partition, and run `couchmix prepare-card`. Add `--wifi SSID` to configure Wi-Fi.

## Flash a console over USB

```sh
couchmix flash --wifi "Home Wi-Fi"
```

Run this as your usual user. The CLI finds the board, verifies the image and USB tools, shows the target model and capacity, and asks before erasing it. It creates or reuses your Couchmix SSH key and adds its public half and a fresh pairing secret to the boot partition. Enter the Wi-Fi password at the prompt, or omit `--wifi` to use Ethernet. After first boot, run `couchmix dev` from your game folder.

| Board | Connect to the computer | Storage written |
| --- | --- | --- |
| Raspberry Pi 5 | Remove power, hold the Pi’s Power button, and connect a USB-C **data** cable. | An inserted microSD or attached NVMe that the Pi exposes over USB. For NVMe, the Pi firmware must already support booting from it. |
| Radxa ROCK 5C | Remove power and microSD. Install eMMC, short the MaskROM pins, connect the upper blue USB-A OTG port to the computer, and apply USB-C power. Release the short after detection. | The installed eMMC module. Verify the model on the board, since multiple Rockchip boards share its USB ID. |
| [AYN Odin 2 Portal](https://couchmix.github.io/couchmix-launcher/devices/ayn-odin-2-portal/) | On the powered-off Portal, hold Volume Down and Power to enter Fastboot. Connect the bottom USB-C port with a data cable. | Internal storage. Back up Android before the first install, even for dual-boot. Use the [Portal image and bootstrapper](../image/README.md#ayn-odin-2-portal). |

You can also flash a card reader or external enclosure. Supply the **whole drive** and a board or image. Examples below use Linux device names.

```sh
couchmix flash --board rock5c --device /dev/sdX
couchmix flash --board pi5 --image ./couchmix-launcher-pi5.img.xz
```

`--image` accepts local `.img` and `.img.xz` files. Keep the matching `.sha256` beside the file for verification. Without `--image`, the CLI looks up the latest stable published image for the board (pass `--prerelease` to allow weekly snapshots or pre-releases). Pass `--no-prepare` for a stock image, or `--system` to grant the console user passwordless sudo. Scripts can pass `--yes` and read Wi-Fi credentials with `--wifi-psk-stdin`. For direct RK3588 eMMC flashing, pass `--board rock5c` or `--board opi5b`. Both boards report USB ID `2207:350b` in MaskROM mode.

The first flash downloads the USB tool and firmware for your board. The kit verifies their pinned SHA-256 on download and on cache reuse. macOS and Linux store them under `$XDG_CACHE_HOME/couchmix/flash-tools` (default `~/.cache/couchmix/flash-tools`). Windows uses `%LOCALAPPDATA%\couchmix\flash-tools`. After the first download, use `--image` with a local image for an offline flash.

For a mini PC, write its live USB with `couchmix flash --board x86_64 --device /dev/sdX`. Boot the PC from that drive to try Couchmix, install to internal storage, or repair an existing installation while preserving games and saves. [Mini PC hardware and installation](../docs/HARDWARE.md)

Raw disk writes use a scoped sudo or UAC prompt. On Windows, an unbound Pi recovery device uses Raspberry Pi’s signed WinUSB package. Windows can also ask you to trust Raspberry Pi as the package publisher. An unbound ROCK 5C uses the Microsoft WinUSB driver included with Windows. Linux may also request sudo for USB recovery access. RK3588 USB flashing needs temporary space for the **uncompressed image**. Pi and card-reader flashing stream the image and stage its FAT partition for provisioning.

For an offline tool installation, point `COUCHMIX_FLASH_TOOLS_DIR` at a trusted directory with `rpiboot` and `mass-storage-gadget64/{boot.img,bootfiles.bin,config.txt}` for Pi 5, or `rkdeveloptool` and `rk3588_spl_loader_v1.22.114.bin` for either RK3588 board. Windows executable names end in `.exe`; a first-time driver bind also needs `rpiboot-winusb.inf` and its `.cat`, or `bind-rockusb.exe`, respectively. To use a compatible USB tool already installed on PATH with the kit’s verified firmware, set `COUCHMIX_FLASH_USE_PATH=1`.

For board-specific photos and recovery instructions, see the [Raspberry Pi USB boot guide](https://github.com/raspberrypi/usbboot#raspberry-pi-5-pi-500-and-pi-500) and [Radxa’s ROCK 5C MaskROM guide](https://docs.radxa.com/en/rock5/rock5c/low-level-dev/maskrom/linux#enter-to-maskrom).

## Repair an A/B console

Connect the board over USB as above or insert its card into a reader. Select the matching board when starting repair.

```sh
couchmix flash --repair --board pi5
```

Repair installs the latest signed stable release into both system slots, restores slot A as the boot default, and preserves the DATA partition containing games, saves and console settings. Supply `--version vX.Y.Z` to select a specific published release. Choose a version compatible with your saved data. The kit verifies the release before opening the disk writer and checks both GPT copies against the expected A/B layout. Single-root v0.1.0 media require a backup and full flash.

To repair offline, keep the bundle, its matching `-manifest.json` and `-manifest.json.sig` in one directory and pass the bundle to `--image`. For a local test build signed with a development key, explicitly name the trusted OpenSSH allowed_signers file from the candidate build. Public releases use the kit's embedded signing keys.

```sh
couchmix flash --repair --board pi5 --image ./couchmix-ota-pi5-v0.2.0.tar.zst
couchmix flash --repair --board pi5 --image ./couchmix-ota-pi5-v0.2.0-beta.1.tar.zst --repair-signers ./update-signers
```

Repair stages the system images in the Couchmix user cache. To use a different drive, set `TMPDIR` to a directory on it. Repair checks free space before transferring the bundle and falls back to the user cache if `TMPDIR` is too small. For the current layout, allow 8.5 GiB on Pi 5 or 8 GiB on ROCK 5C, plus the compressed download and 16 MiB. ROCK reserves at least 128 MiB for USB card-partition readback in place of the download. The temporary files are removed when repair exits.

The computer needs OpenSSH with `ssh-keygen -Y`. Repair can decompress with Python 3.14's standard zstd module, a `zstd` command on PATH, or a zstd-capable `bsdtar` (including a system `tar` based on libarchive). The kit's bundled Python 3.13 needs an external decoder. If the system tar lacks zstd support, use `brew install zstd` on macOS or add the official `zstd.exe` to PATH on Windows. A Windows machine also needs the OpenSSH Client optional feature. [Zstandard releases](https://github.com/facebook/zstd/releases)

## Start a game

### Web games

For a static web game, put `index.html` and its assets in one folder and run the following commands from that folder.

```sh
couchmix init
couchmix check --arch web
couchmix dev
```

Press `q` to end the session. Use `couchmix push --launch` to keep the game on the TV or `couchmix pack --arch web` to create `build/<game>-web.tar.gz` for both CPU architectures. An existing project can use `"entry": "play.html"` in `couchmix.json` to select a different starting page.

For npm projects with a build script, the generated workflow builds once and releases `dist/`. To pack an existing build locally, run `couchmix pack --arch web --dir dist --no-build`. Local Dev follows the project’s Git ignore rules. To playtest a generated export that Git ignores, copy the contents of `dist/` to a separate game folder outside the repository and run `couchmix dev` there. See the [web game guide](../docs/DEVELOPING.md#web-games) for controller input, saves, media and browser limits.

If the console needs the shared runtime, `dev`, `run` and `push` can install it over SSH even when only the laptop has internet access. The kit verifies the size and SHA-256 specified by the console on both download and cache reuse. To work entirely offline, first sync a web game while connected. A new OS release can require a different bundle.

The cache lives under `$XDG_CACHE_HOME/couchmix/runtimes/web/` on macOS and Linux (default `~/.cache/couchmix/runtimes/web/`) or `%LOCALAPPDATA%\couchmix\runtimes\web` on Windows. Each SHA-256 has its own directory.

### Native games

```sh
couchmix new my-game
cd my-game
couchmix check
couchmix dev
```

The starter builds its SDL3 game for the connected console. `couchmix dev` passes the target to the build as `COUCHMIX_ARCH`. Each player can move with the left stick or D-pad, hop with A, and change color with B. Editing `src/main.c` triggers a rebuild on the laptop. To publish it, push the project to a public GitHub repository and run `couchmix release v0.1.0`. The included workflow builds the game and publishes `<repo>-linux-arm64.tar.gz` and `<repo>-linux-amd64.tar.gz` on the same release. Set the repository topic to `couchmix-game` for discovery on TV.

For an existing game, put the target console’s native executable and its assets in a folder. A single executable or script under the root or `bin/` is detected automatically. With multiple programs, specify the game’s entry point and any arguments in `couchmix.json`.

```json
{
  "title": "Couch Pong",
  "exec": ["bin/pong", "--fullscreen"],
  "players": 2
}
```

### Project configuration

Place `cover.png` or `cover.jpg` at the root. Run `couchmix init` to set up an existing project. It detects web games, the starter, CMake, Make, Rust, Go, Zig, Godot 4, Defold, .NET and plain game folders. It then writes any missing `couchmix-dev.json`, `couchmix.json`, and `.github/workflows/release.yml`. Existing files are kept unless you pass `--force`. Use `--template` to override detection, and `--no-workflow` or `--no-manifest` to skip a file. Optional laptop configuration goes in `couchmix-dev.json`.

```json
{
  "build": "python3 build.py",
  "watch": ["src/**/*", "assets/**/*", "couchmix.json"],
  "console": "couchmix@couchmix.local"
}
```

The build runs on your laptop. Include its output in the game folder and keep the launch files visible to Git’s ignore rules. Each sync sends changed files and atomically publishes a complete directory to the console. Saves persist across updates.

## Playtest and deploy

| Command | Result |
| --- | --- |
| `couchmix dev` | Play on the TV, follow logs and performance, and restart on edits. |
| `couchmix run` | Sync and launch once. Add `--reset-save` to start with a fresh save for the active profile. |
| `couchmix push` | Keep the game in the library. Add `--launch` to play immediately. |
| `couchmix check --json` | Build and validate the native or web entry point locally. |
| `couchmix input --pad 1 a right:500ms` | Send controller input to the console. |
| `couchmix screenshot -o frame.png` | Capture the TV output. |
| `couchmix logs --no-follow` | Print the latest run’s log. The default follows new output. |
| `couchmix stats --once --json` | Report frame times, memory, and display information. |

Use `couchmix use` to choose among paired TVs and `couchmix forget` to remove a local pairing. `couchmix upgrade` updates the installed kit and `couchmix uninstall` removes it.

## Publish a release

| Command | Result |
| --- | --- |
| `couchmix release v0.1.0` | Tag the committed project and push the tag. The release workflow builds the game and publishes it. |
| `couchmix release v0.2.0-beta.1` | The same, as a pre-release. Only players who opt in to pre-releases get it. |
| `couchmix release v0.1.0 --upload` | Build, pack, and publish from this computer with the GitHub CLI (`gh`). This is the default without a release workflow. |
| `couchmix pack --json` | Build, validate, and write the release asset locally in `build/`. Add `--dir dist` for a build output folder. |

`release` warns when the repository is private, lacks the `couchmix-game` topic, or has no `couchmix.json` or cover at its root. `--add-topic` adds the topic. `--dry-run` shows the plan without changing anything. `--notes` and `--notes-file` replace GitHub's generated release notes. In GitHub Actions, `couchmix release --upload --json` publishes an already-pushed tag and reports the result as JSON (the release action does this for you). The [game guide](../docs/DEVELOPING.md#publish-on-github) covers the release workflows, the SDK container, and pre-releases.

### Maintaining the release action

Game repositories release with [`couchmix/release-action`](https://github.com/couchmix/release-action), a separate repository holding one Docker action. It runs `couchmix github-action` (hidden from the help) in `ghcr.io/couchmix/sdk:v1`. `dev/kit/action.py` turns the action's inputs into `couchmix release --upload` flags and writes its outputs. The logic lives here, and the action repository holds little more than `action.yml`, so a change to the CLI reaches game repositories when the SDK image is rebuilt.

`.github/workflows/sdk-image.yml` builds the SDK image for both architectures, smoke-tests it (including `couchmix github-action` against a stand-in `gh`), and publishes it from `main`. The GHCR package must be public so other repositories' workflows can pull it. GitHub passes the action’s optional `arch` input as `INPUT_ARCH`. The CLI accepts `auto` (the default), `arm64`, `amd64` and `web`.

## Verify the kit

```sh
./test dev
python3 dev/build-zipapp.py -o /tmp/couchmix.pyz
python3 /tmp/couchmix.pyz new /tmp/my-game
python3 /tmp/couchmix.pyz -C /tmp/my-game check
```
