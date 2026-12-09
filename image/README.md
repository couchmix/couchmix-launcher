# The Couchmix Launcher SD card image

The build produces a separate image for each supported board.

| Board profile | Hardware | Base OS |
| --- | --- | --- |
| `pi5` (default) | Raspberry Pi 5, Pi 500 and CM5 | Raspberry Pi OS Lite, Debian trixie arm64 |
| `rock5c` | Radxa ROCK 5C with Mali-G610 GPU | Debian trixie arm64, shared Debian Mesa and pinned Armbian kernel |
| `opi5b` | Orange Pi 5B with integrated eMMC and AP6275P radio | Same Debian base, with Orange Pi firmware and U-Boot |
| `x86_64` | UEFI mini PCs, including wo-we H7 and MINISFORUM UM780L Slim | Debian trixie amd64, built with `mmdebstrap` |

The ARM images boot into the launcher's first-time setup. The PC boots a live USB that offers installation and repair. Developer mode turns on
key-only SSH at first boot, with no sudo. A computer pairs through the TV
before it can log in, or through the card: the dev kit's `couchmix
prepare-card` finds the card's boot partition on a computer by its
`couchmix-boot.txt` and leaves files there that the console takes once at
its next boot (a key, a pairing secret, a Wi-Fi network, and with
`--system` system access: sudo, for working on Couchmix itself).

```sh
image/build.sh [--board <board>] [--out DIR] [--cache DIR]      # pi5, image/out and image/cache by default
image/check-rootfs.sh OUT/<image>.img.xz                        # read-only
image/test-firstboot.sh OUT/<image>.img.xz                      # the first boot and developer mode, in a container
./test image                                                    # image and A/B spike scripts, no Docker
```

The [A/B hardware spike](spike/README.md) builds separate test cards from
the released images and describes the physical fallback tests for both boards.

`--base-url URL` and `--base-sha256 HEX` override the legacy Pi profile's pinned base image (`image/boards/<board>.conf`).

The build host needs Bash, Git, curl, a SHA-256 utility and a Docker-compatible
engine capable of running privileged Linux ARM64 containers with loop devices.
The builder image supplies the filesystem tools. Keep room for the compressed
base and output, plus a scratch volume holding the expanded root filesystem.

To build and verify the four profiles on native ARM64 and AMD64 runners, `.github/workflows/images.yml` runs automatically and on demand:

- **Version tags (`v*`)**: called by `.github/workflows/release.yml` so every tagged release ships verified board images alongside the development kit.
- **Pushes to `main`**: path-filtered build, rootfs check, and first-boot verification (no publish) when image or console code changes.
- **Weekly schedule**: rebuilds and publishes a fresh `images-*` prerelease from `main` to pick up Debian trixie security updates, pruning older `images-*` prereleases down to the latest 3.
- **Manual `workflow_dispatch`**:
  - `board`: `all` (default), `pi5`, `rock5c`, `opi5b`, or `x86_64`
  - `publish`: publish images and their SHA-256 files for `couchmix flash` (requires `main` and first-boot verification)
  - `run_firstboot`: `true` (default) to run `image/test-firstboot.sh` after `image/check-rootfs.sh`

The workflow shares the PR base cache across boards of the same architecture and keys vendor inputs by the board lock, writes `.info` and `.check.txt` to the job summary, and uploads `image/out/` as `couchmix-image-<board>` artifacts (retained for 14 days).

Use the dev kit to flash the Pi 5 over USB-C or a ROCK 5C eMMC over its upper USB-A OTG port. The CLI verifies the image, confirms the target, and provisions SSH pairing and optional Wi-Fi before the first boot. Both RK boards enumerate as `2207:350b` in MaskROM. Supply the board explicitly with `--board rock5c` or `--board opi5b`.

```sh
couchmix flash --board pi5 --image ./couchmix-launcher-pi5.img.xz --wifi "Home Wi-Fi"
couchmix flash --board rock5c --image ./couchmix-launcher-rock5c.img.xz
```

For cable setup, removable drive selection and the stock-image option, see the [dev kit flashing instructions](../dev/README.md#flash-a-console-over-usb).

You can also flash the `.img.xz` with Raspberry Pi Imager 2 ("Use custom", and no OS
customisation: the console sets itself up), BalenaEtcher, Armbian Imager, or `dd`.
On a Radxa ROCK 5C, attach an **external IPEX 2.4/5 GHz Wi-Fi/Bluetooth antenna**
(there is no PCB trace antenna) and power the board with a **fixed 5V / 3A–5A**
USB-C power supply.

## How it's built

For `x86_64`, `image/build.sh --board x86_64` bootstraps a Debian root and
adds the PC kernel, firmware and signed EFI loaders. The live USB includes a
compressed copy of the pristine installation slot. The build records the APT
sources, package versions, and base archive checksum in the image's
`.records/` directory.

The shared Debian base requires Mesa 26.1.x from trixie-backports and labwc
0.8.3 from trixie. A backports rotation can remove an older Mesa series.
To reproduce an older image, use `--snapshot YYYYMMDDTHHMMSSZ` with a Debian
snapshot containing the versions listed in that image's `packages.tsv`. To
advance the graphics baseline, update its pin and version check in `base.sh`
together, build both architectures, and verify display and game rendering on
the supported hardware.

Orange Pi 5B factory images and signed OTA candidates can be built and
verified locally. Public release and workflow artifact uploads exclude this
board while the redistribution terms for its calibration files remain
unconfirmed. See `image/boards/opi5b/provenance`.

The two RK3588 boards use the same Debian ARM64 base. Each board's
`image/boards/<board>/bsp.lock` pins the kernel, DTB, bootloader and radio
inputs by version and SHA-256. The builder checks the upstream archive or
release mirror before installing any component. Its `bsp.tsv` records the
source and digest of each input. Raw sectors 64 and 16384 hold the two stages
of that board's U-Boot. A shared FAT selector starts at sector 32768 and
boots either root by its GPT partition UUID. Only DATA grows at first boot.

The legacy Pi image still uses the SHA-256-pinned Raspberry Pi OS Lite
download in `image/boards/pi5.conf` and `inside.sh` for customization.
The output directory gets the `.img.xz`, its `.sha256`, an
`.info` (time, sizes), the log and `NAME.records/` (every package and
version, what was installed for the build only, the Couchmix source files used by the build). Only git's files go in: `build.sh` sends `git archive` of the
checkout (with `git stash create` for changes not committed, which the
name then says with `-dirty`) into the container, never the worktree, so
an untracked or ignored file can't ship. `check-rootfs.sh` compares the
code in the image with `git ls-tree` at its revision.

`customize.sh` runs `console/pi/setup.sh`'s own steps (`console/pi/steps`,
with `CM_MODE=image`), in setup.sh's order, without the development
console's (`steps/dev.sh`: service restarts). Around them, only what's the image's:
- the console's user, `couchmix` (UID 1000 — Raspberry Pi OS's placeholder `pi`
  renamed by `userconf` on `rpi`, or created directly on `armbian-rk3588` with Armbian's
  first-login prompt disabled), with no password and not in `sudo` or `adm`;
- Couchmix's runtime code. Tests, benches, diagnostic games and the container
  test harnesses (`sim/`) stay in the checkout. The deploy scripts apply the same exclusions;
- `couchmix-boot.txt` on the card's FAT partition (`CARD_MNT`), whose first
  line is exactly `couchmix-boot 1`: neither base OS says Couchmix anywhere
  there, and the dev kit's `couchmix prepare-card` finds the card by it. On
  the Pi that's the boot partition. On the ROCK 5C, Armbian's `/boot` is a
  directory of its one ext4 partition, which macOS and Windows can't read
  and Linux mounts as root's, so the image adds a FAT partition of its own
  (below), mounted at `/boot/couchmix-card` by its partition GUID in
  `/etc/fstab` (`nofail`, root's alone, before
  `couchmix-devmode-boot.service`);
- the first-boot unit (`firstboot/`), the first-time setup's marker,
  `/etc/couchmix-release` (recording the board and its family, `BOARD=rock5c`
  and `BOARD_FAMILY=armbian-rk3588`);
- the time zone's never-chosen marker (`~/couchmix/time-zone-auto`):
  couchmix-system looks the zone up once, the first time the console is
  online (one HTTPS request to GeoJS, 8 at most if it keeps failing), and
  sets it. Until then it's the base image's default
  (Europe/London on Pi OS, UTC on Armbian). setup.sh writes no marker, so a dev
  console's zone is never changed by itself;
- on `rpi`, `rpi-connect-lite` purged (Raspberry Pi Connect's remote shell, not
  signed in or enabled in the base), with anything only it brought: none,
  in the 2026-10-06 base (the build stops if purging it would take anything
  else); on `armbian-rk3588`, `armbian-ramlog.service` disabled (preserving RAM on 2 GB
  boards) alongside Mali-G610 CSF firmware (`mali_csffw.bin` for `panthor`,
  bundled in `armbian-firmware`)
  and `overlays=panthor-gpu` in `/boot/armbianEnv.txt` with upstream Debian
  Trixie Mesa (no `libmali`);
- SSH off (`sshswitch` masked on `rpi`), the Wi-Fi radio on with no country
  (the world regulatory domain), and a preset that stops the first boot
  enabling anything (`00-couchmix.preset`);
- the build's packages removed (the couchmix-1 runtime's libraries kept), and no
  caches, logs, seed files, Wi-Fi networks or per-device state left.

Among setup.sh's steps are the two narrow root helpers couchmix-system
starts through polkit (`steps/helpers.sh`): the Wi-Fi country's
(`system/root/install.sh`) and developer mode's
(`system/devmode/install.sh`, without setup.sh's `--setup-sh` mark, so
the image ships it off, the console turns it on at its first boot
(`couchmix-devmode-boot.service`, for want of a state), and it can be
turned off and on again; sudo only with system access, from the card's
`couchmix-system-dev`). The reboot fallback's dry run is one of
system access's extras, not the image's: on a console from the image a launcher or supervisor that keeps
failing reboots it (after the first 5 minutes of a boot), where the dev Pi
only logs it. The steps also write the polkit rule that lets the
console's user set the time zone through timedated, and nothing else of
timedated's (`steps/time.sh`).

What only the device can do runs once on the first boot,
`couchmix-firstboot.service`, which then disables itself: linger for the
console's user, SSH host keys (`ssh-keygen -A` if none exist yet), and on
`armbian-rk3588` GPT-safe root filesystem expansion across the backing SD/eMMC/NVMe
device (`mmcblk1`, `mmcblk0`, or `nvme0n1`) when Raspberry Pi OS's own resize
service isn't present.

## Board profiles

The PC and RK targets each have `image/boards/<board>/board.conf`,
`bsp.sh` and a runtime `device.json` profile. RK builds share a kernel
and DTB package. The ROCK 5C builds its three Radxa USB radio modules against
the matching kernel headers. The Orange Pi 5B uses its own device tree,
PCIe Wi-Fi firmware, and UART9 Bluetooth attach service.

A development console set up by `console/pi/setup.sh` finds its board from
the device tree (`board` in `console/pi/steps/lib.sh`).

## The layout

Couchmix's code is the console user's, in its home, as on the dev Pi:

| Path | What |
|---|---|
| `~/couchmix-console`, `~/couchmix-launcher`, `~/couchmix-system` | the code, each with a `REVISION` |
| `~/couchmix/lib/{couchmix-wlproxy,couchmix-audio-fader}` | game display proxy and PipeWire fader |
| `~/couchmix/lib/{libVkLayer_couchmix_vram.so,VkLayer_couchmix_vram.json}` | Vulkan memory budget layer |
| `~/couchmix/lib/couchmix-shim.so` (+ `.stamp`) | optional developer crash tracer |
| `~/couchmix/` (dev, github, data, saves, results, `first-setup`, `time-zone-auto`, later `time-zone.json`) | state |
| `~/.config/systemd/user`, `~/.config/labwc`, `~/.bash_profile` | the session |

The user can replace any of it without root, so an update can write a
new tree beside the old and swap it in. What's
root's, and changes only with the image: the udev rules, the polkit rules,
`/usr/local/libexec/couchmix-lsto` (its capability), the root helpers
(`/usr/local/libexec/couchmix-devmode` and `couchmix-wifi-country`, their
units, `/etc/couchmix/devmode.conf`), the getty and systemd drop-ins, the
watchdog and NetworkManager config, the first-boot unit,
`/etc/couchmix-release`. A root helper never runs anything from the
user's directories: an update of Couchmix's code can't change what runs
as root.
