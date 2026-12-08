# Developing games for Couchmix

Build native Linux ARM64 games on your laptop, then sync their game folders over SSH to a Raspberry Pi 5 or ROCK 5C.

## Install and pair

Run the release installer with `sh install.sh` on macOS or Linux, or `. ./install.ps1` in PowerShell. The installer adds `couchmix` to PATH and configures shell completion. From this checkout, run `dev/couchmix-dev` directly with Python 3.11 or later.

Open Developer mode in the TV’s Settings. On the laptop, run `couchmix find` and `couchmix pair`. Match the codes shown on both screens and select Allow. To pair before first boot, flash an SD card, mount its FAT boot partition, and run `couchmix prepare-card`. Add `--wifi SSID` to configure Wi-Fi.

## Flash a console over USB

```sh
couchmix flash --wifi "Home Wi-Fi"
```

Run this as your usual user. The CLI finds the board, verifies the image and USB tools, shows the target model and capacity, and asks before erasing it. It creates or reuses your Couchmix SSH key and adds its public half and a fresh pairing secret to the boot partition. Enter the Wi-Fi password at the prompt, or omit `--wifi` to use Ethernet. After first boot, run `couchmix dev` from your game folder.

| Board | Connect to the computer | Storage written |
| --- | --- | --- |
| Raspberry Pi 5 | Remove power, hold the Pi’s Power button, and connect a USB-C **data** cable. | An inserted microSD or attached NVMe that the Pi exposes over USB. For NVMe, the Pi firmware must already support booting from it. |
| Radxa ROCK 5C | Remove power and microSD. Install eMMC, short the MaskROM pins, connect the upper blue USB-A OTG port to the computer, and apply USB-C power. Release the short after detection. | The installed eMMC module. Verify the model on the board, since multiple Rockchip boards share its USB ID. |

You can also flash a card reader or external enclosure. Supply the **whole drive** and a board or image. Examples below use Linux device names.

```sh
couchmix flash --board rock5c --device /dev/sdX
couchmix flash --board pi5 --image ./couchmix-launcher-pi5.img.xz
```

`--image` accepts local `.img` and `.img.xz` files. Keep the matching `.sha256` beside the file for verification. Without `--image`, the CLI looks up the latest published image for the board. Pass `--no-prepare` for a stock image, or `--system` to grant the console user passwordless sudo. Scripts can pass `--yes` and read Wi-Fi credentials with `--wifi-psk-stdin`. Specify `--board rock5c` when scripting direct eMMC flashing.

The first flash downloads the USB tool and firmware for your board. The kit verifies their pinned SHA-256 on download and on cache reuse. macOS and Linux store them under `$XDG_CACHE_HOME/couchmix/flash-tools` (default `~/.cache/couchmix/flash-tools`). Windows uses `%LOCALAPPDATA%\couchmix\flash-tools`. After the first download, use `--image` with a local image for an offline flash.

Raw disk writes use a scoped sudo or UAC prompt. On Windows, an unbound Pi recovery device uses Raspberry Pi’s signed WinUSB package. Windows can also ask you to trust Raspberry Pi as the package publisher. An unbound ROCK 5C uses the Microsoft WinUSB driver included with Windows. Linux may also request sudo for USB recovery access. ROCK 5C USB flashing needs temporary space for the **uncompressed image**. Pi and card-reader flashing stream the image and stage its FAT partition for provisioning.

For an offline tool installation, point `COUCHMIX_FLASH_TOOLS_DIR` at a trusted directory with `rpiboot` and `mass-storage-gadget64/{boot.img,bootfiles.bin,config.txt}` for Pi 5, or `rkdeveloptool` and `rk3588_spl_loader_v1.22.114.bin` for ROCK 5C. Windows executable names end in `.exe`; a first-time driver bind also needs `rpiboot-winusb.inf` and its `.cat`, or `bind-rockusb.exe`, respectively. To use a compatible USB tool already installed on PATH with the kit’s verified firmware, set `COUCHMIX_FLASH_USE_PATH=1`.

For board-specific photos and recovery instructions, see the [Raspberry Pi USB boot guide](https://github.com/raspberrypi/usbboot#raspberry-pi-5-pi-500-and-pi-500) and [Radxa’s ROCK 5C MaskROM guide](https://docs.radxa.com/en/rock5/rock5c/low-level-dev/maskrom/linux#enter-to-maskrom).

## Start a game

```sh
couchmix new my-game
cd my-game
couchmix check
couchmix dev
```

The starter includes a prebuilt ARM64 SDL3 game. Each player can move with the left stick or D-pad, hop with A, and change color with B. Editing `src/main.c` triggers a rebuild on the laptop. Push the project to GitHub and tag it (for example, `v0.1.0`) to build and publish its `game-linux-arm64.tar.gz` Release asset. Set the repository topic to `couchmix-game` for discovery on TV.

For an existing game, put the ARM64 executable and its assets in a folder. A single executable or script under the root or `bin/` is detected automatically. With multiple programs, specify the game’s entry point and any arguments in `couchmix.json`.

```json
{
  "title": "Couch Pong",
  "exec": ["bin/pong", "--fullscreen"],
  "players": 2
}
```

Place `cover.png` or `cover.jpg` at the root. Optional laptop configuration goes in `couchmix-dev.json`, which `couchmix init` can create.

```json
{
  "build": "python3 build.py",
  "watch": ["src/**/*", "assets/**/*", "couchmix.json"],
  "console": "couchmix@couchmix.local"
}
```

The build runs on your laptop. Include its output in the game folder and keep the executable visible to Git’s ignore rules. Each sync sends changed files and atomically publishes a complete directory to the console. Saves persist across updates.

## Playtest and deploy

| Command | Result |
| --- | --- |
| `couchmix dev` | Play on the TV, follow logs and performance, and restart on edits. |
| `couchmix run` | Sync and launch once. Add `--reset-save` to start with a fresh save for the active profile. |
| `couchmix push` | Keep the game in the library. Add `--launch` to play immediately. |
| `couchmix check --json` | Build and validate the native entry point locally. |
| `couchmix input --pad 1 a right:500ms` | Send controller input to the console. |
| `couchmix screenshot -o frame.png` | Capture the TV output. |
| `couchmix logs --no-follow` | Print the latest run’s log. The default follows new output. |
| `couchmix stats --once --json` | Report frame times, memory, and display information. |

Use `couchmix use` to choose among paired TVs and `couchmix forget` to remove a local pairing. `couchmix upgrade` updates the installed kit and `couchmix uninstall` removes it.

## Verify the kit

```sh
./test dev
python3 dev/build-zipapp.py -o /tmp/couchmix.pyz
python3 /tmp/couchmix.pyz new /tmp/my-game
python3 /tmp/couchmix.pyz -C /tmp/my-game check
```
