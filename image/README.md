# The Couchmix Launcher SD card image

One image per supported board (milestone 020 + ROCK 5C support):
- **`pi5`** (default): Raspberry Pi OS Lite (Debian trixie, arm64) for **Raspberry Pi 5**.
- **`rock5c`**: Armbian Minimal (Debian trixie, arm64, `vendor` 6.1 LTS kernel with `overlays=panthor-gpu` and upstream Debian Trixie Mesa `panfrost`/`panvk`) for **Radxa ROCK 5C** (`RK3588S2`, 2 GB – 32 GB RAM; the GPU-less ROCK 5C Lite `RK3582` is not supported).

Both boot straight into the first-time setup with the shared `couchmix-1` runtime, SSH off, and no sudo. Built in Docker on an Apple silicon Mac; nothing is installed on the Mac and none of its disks is written.

```sh
image/build.sh [--board pi5|rock5c] [--out DIR] [--cache DIR]   # pi5, image/out and image/cache by default
image/check-rootfs.sh OUT/<image>.img.xz                        # read-only, plus the dev console's lists (--devpi USER@HOST / --no-devpi)
image/test-firstboot.sh OUT/<image>.img.xz                      # the first boot and developer mode, in a container
python3 -m unittest discover -s image/tests                     # the scripts, no Docker
```

`--base-url URL` and `--base-sha256 HEX` override the board profile's pinned base image (`image/boards/pi5.conf` and `image/boards/rock5c.conf`).

Flash the `.img.xz` with Raspberry Pi Imager ("Use custom", and no OS
customisation: the console sets itself up), BalenaEtcher, Armbian Imager, or `dd`.
Imager 2 writes no customisation for a custom image anyway. On `pi5`, Imager 1
does, if asked or if its remembered settings are taken: a `firstrun.sh` on the
boot partition, run as root through `systemd.run=` on `cmdline.txt`, which would
rename the console's user (and lose its autologin), turn SSH on and set
passwords. The `pi5` image ignores it: `couchmix-no-firstrun.service`
(`firstboot/`) takes Imager's words off `cmdline.txt` early in that boot,
deletes `firstrun.sh` unrun, and boots again. cloud-init's seeds (and Armbian's
`armbian-firstrun.service` / `/root/.not_logged_in_yet` on `rock5c`) are off too.
On a Radxa ROCK 5C, attach an **external IPEX 2.4/5 GHz Wi-Fi/Bluetooth antenna**
(there is no PCB trace antenna) and power the board with a **fixed 5V / 3A–5A**
USB-C power supply.

## How it's built

`build.sh` loads `image/boards/<board>.conf`, downloads the pinned base image
(`downloads.raspberrypi.com` for `pi5`, `dl.armbian.com/rock-5c/` for `rock5c`)
checked by sha256, and runs `inside.sh` in a privileged arm64 container
(`builder/Dockerfile`). That grows the root filesystem, chroots into it
and runs `customize.sh`, then shrinks it back, zeroes its free space and
compresses it. On `rock5c` GPT images, `inside.sh` preserves Rockchip U-Boot in
raw sectors 64 (`idbloader.img`) and 16384 (`u-boot.itb`) before partition 1
(`>= 32768`) and relocates the secondary GPT header with `sgdisk -e` on both
grow and shrink. The output directory gets the `.img.xz`, its `.sha256`, an
`.info` (time, sizes), the log and `NAME.records/` (every package and
version, what was installed for the build only, Couchmix's files that
went in, and `source-offers.tsv`). Only git's files go in: `build.sh` sends `git archive` of the
checkout (with `git stash create` for changes not committed, which the
name then says with `-dirty`) into the container, never the worktree, so
an untracked or ignored file can't ship. `check-rootfs.sh` compares the
code in the image with `git ls-tree` at its revision.

`customize.sh` runs `console/pi/setup.sh`'s own steps (`console/pi/steps`,
with `CM_MODE=image`), in setup.sh's order, without the development
console's (`steps/dev.sh`: test carts, the bench's extras, service
restarts). Around them, only what's the image's:
- the console's user, `couchmix` (UID 1000 — Raspberry Pi OS's placeholder `pi`
  renamed by `userconf` on `pi5`, or created directly on `rock5c` with Armbian's
  first-login prompt disabled), with no password and not in `sudo` or `adm`;
- Couchmix's code, copied as `deploy.sh` copies it;
- the first-boot unit (`firstboot/`), the first-time setup's marker,
  `/etc/couchmix-release` (recording `BOARD=pi5` or `BOARD=rock5c`);
- the time zone's never-chosen marker (`~/couchmix/time-zone-auto`):
  couchmix-system looks the zone up once, the first time the console is
  online (one HTTPS request to GeoJS, 8 at most if it keeps failing), and
  sets it (decided 2026-10-08). Until then it's the base image's default
  (Europe/London on Pi OS, UTC on Armbian). setup.sh writes no marker, so a dev
  console's zone is never changed by itself;
- on `pi5`, `rpi-connect-lite` purged (Raspberry Pi Connect's remote shell, not
  signed in or enabled in the base), with anything only it brought: none,
  in the 2026-10-06 base (the build stops if purging it would take anything
  else); on `rock5c`, `armbian-ramlog.service` disabled (preserving RAM on 2 GB
  boards) alongside Mali-G610 CSF firmware (`mali_csffw.bin` for `panthor`,
  bundled in `armbian-firmware`)
  and `overlays=panthor-gpu` in `/boot/armbianEnv.txt` with upstream Debian
  Trixie Mesa (no `libmali`);
- SSH off (`sshswitch` masked on `pi5`), the Wi-Fi radio on with no country
  (the world regulatory domain), and a preset that stops the first boot
  enabling anything (`00-couchmix.preset`);
- the build's packages removed (the couchmix-1 runtime's libraries kept), and no
  caches, logs, seed files, Wi-Fi networks or per-device state left;
- the built-in runtimes checked: setup.sh's runner step (`steps/runner.sh`)
  builds them into the root-owned `/usr/lib/couchmix/runtimes` (the adapters
  in `console/runner/runtimes/adapters.list`, `bin/tic80` and
  `bin/moonlight-qt`, and on `rock5c` the private RKMPP, RGA and
  ffmpeg-rockchip decode libraries in `runtimes/lib`, without their headers
  and static libraries). The build stops if any of them is missing or
  doesn't find its libraries, if `couchmix-web` lacks WPE WebKit, or if
  `rock5c`'s `moonlight-qt` doesn't link the private `libavcodec`;
- the GPL/LGPL/Apache source offers: each built component's record in
  `/usr/share/doc/couchmix/source-offers/*.txt` (`moonlight-qt`, and `mpp`,
  `librga` and `ffmpeg-rockchip` on `rock5c`) must be there, and go into
  `/usr/share/doc/couchmix/source-offers.tsv`, also copied to `NAME.records/`.

Among setup.sh's steps are the two narrow root helpers couchmix-system
starts through polkit (`steps/helpers.sh`): the Wi-Fi country's
(`system/root/install.sh`) and developer mode's
(`system/devmode/install.sh`, without setup.sh's `--setup-sh` mark, so
it's off and can be turned on and off). The bench's own (the uhid rule,
iperf3, evtest, hid-tools) are developer mode's extras, not the image's.
So is the reboot fallback's dry run: on a console from the image a launcher or supervisor that keeps
failing reboots it (after the first 5 minutes of a boot), where the dev Pi
only logs it. The steps also write the polkit rule that lets the
console's user set the time zone through timedated, and nothing else of
timedated's (`steps/time.sh`).

What only the device can do runs once on the first boot,
`couchmix-firstboot.service`, which then disables itself: linger for the
console's user, SSH host keys (`ssh-keygen -A` if none exist yet), and on
`rock5c` GPT-safe root filesystem expansion across the backing SD/eMMC/NVMe
device (`mmcblk1`, `mmcblk0`, or `nvme0n1`) when Raspberry Pi OS's own resize
service isn't present. On a `rock5c` with 4 GB or more (MemTotal at least
3500000 KiB), it also raises the image's `cma=256M` in `/boot/armbianEnv.txt`'s
`extraargs` to `cma=512M`, once; 2 GB boards and a custom `cma=` are left
alone.

## The layout

Couchmix's code is the console user's, in its home, as on the dev Pi:

| Path | What |
|---|---|
| `~/couchmix-console`, `~/couchmix-launcher`, `~/couchmix-system` | the code, each with a `REVISION` |
| `~/couchmix/lib/couchmix-shim.so` (+ `.stamp`) | the runner's shim, preloaded into every game (milestone 021) |
| `~/couchmix/lib/couchmix-runtimes.stamp`, `couchmix-tic80.stamp`, `couchmix-moonlight-qt.stamp` (and on `rock5c` `couchmix-mpp.stamp`, `couchmix-librga.stamp`, `couchmix-ffmpeg-rockchip.stamp`) | what built the root-owned runtimes in `/usr/lib/couchmix/runtimes` |
| `~/couchmix/` (carts, library, saves, results, `first-setup`, `time-zone-auto`, later `time-zone.json`) | state |
| `~/.config/systemd/user`, `~/.config/labwc`, `~/.bash_profile` | the session |

The user can replace any of it without root, so an update (a later
milestone) can write a new tree beside the old and swap it in. What's
root's, and changes only with the image: the udev rules, the polkit rules,
`/usr/local/libexec/couchmix-lsto` (its capability), the root helpers
(`/usr/local/libexec/couchmix-devmode` and `couchmix-wifi-country`, their
units, `/etc/couchmix/devmode.conf`), the getty and systemd drop-ins, the
watchdog and NetworkManager config, the first-boot unit,
`/etc/couchmix-release`, the built-in runtimes in `/usr/lib/couchmix/runtimes`
(the adapters, TIC-80, Moonlight-Qt and, on `rock5c`, their decode
libraries) and the source offers in `/usr/share/doc/couchmix`. A root helper never runs anything from the
user's directories: an update of Couchmix's code can't change what runs
as root.
