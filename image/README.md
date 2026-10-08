# The Couchmix SD card image

One image for every console (milestone 020): Raspberry Pi OS Lite (trixie,
arm64) made into a Couchmix console that boots into the first-time setup,
with SSH off and no sudo. Built in Docker on an Apple silicon Mac; nothing
is installed on the Mac and none of its disks is written.

```sh
image/build.sh [--out DIR] [--cache DIR]       # image/out and image/cache by default
image/check-rootfs.sh OUT/couchmix-<date>-<rev>.img.xz          # read-only, plus the dev Pi's lists
image/test-firstboot.sh OUT/couchmix-<date>-<rev>.img.xz        # the first boot and developer mode, in a container
python3 -m unittest discover -s image/tests                     # the scripts, no Docker
```

Flash the `.img.xz` with Raspberry Pi Imager: "Use custom", and no OS
customisation: the console sets itself up. Imager 2 writes none for a
custom image anyway. Imager 1 does, if asked or if its remembered settings
are taken: a `firstrun.sh` on the boot partition, run as root through
`systemd.run=` on `cmdline.txt`, which would rename the console's user (and
lose its autologin), turn SSH on and set passwords. The image ignores it:
`couchmix-no-firstrun.service` (`firstboot/`) takes Imager's words off
`cmdline.txt` early in that boot, deletes `firstrun.sh` unrun, and boots
again. cloud-init's seeds would be ignored too: it's off.

## How it's built

`build.sh` downloads the base image from downloads.raspberrypi.com, pinned
by URL and sha256, and runs `inside.sh` in a privileged arm64 container
(`builder/Dockerfile`). That grows the root filesystem, chroots into it
and runs `customize.sh`, then shrinks it back, zeroes its free space and
compresses it. The output directory gets the `.img.xz`, its `.sha256`, an
`.info` (time, sizes), the log and `NAME.records/` (every package and
version, what was installed for the build only, and Couchmix's files that
went in). Only git's files go in: `build.sh` sends `git archive` of the
checkout (with `git stash create` for changes not committed, which the
name then says with `-dirty`) into the container, never the worktree, so
an untracked or ignored file can't ship. `check-rootfs.sh` compares the
code in the image with `git ls-tree` at its revision.

`customize.sh` runs `spike/pi/setup.sh`'s own steps (`spike/pi/steps`,
with `CM_MODE=image`), in setup.sh's order, without the development
console's (`steps/dev.sh`: test carts, the bench's extras, service
restarts). Around them, only what's the image's:
- the console's user, `couchmix` (Raspberry Pi OS's placeholder `pi`
  renamed by its own `userconf`), with no password and not in `sudo` or
  `adm`;
- Couchmix's code, copied as `deploy.sh` copies it;
- the first-boot unit (`firstboot/`), the first-time setup's marker,
  `/etc/couchmix-release`;
- the time zone's never-chosen marker (`~/couchmix/time-zone-auto`):
  couchmix-system looks the zone up once, the first time the console is
  online (one HTTPS request to GeoJS, 8 at most if it keeps failing), and
  sets it (decided 2026-10-08). Until then it's Raspberry Pi OS's,
  Europe/London. setup.sh writes no marker, so the dev Pi's zone is never
  changed by itself;
- `rpi-connect-lite` purged (Raspberry Pi Connect's remote shell, not
  signed in or enabled in the base), with anything only it brought: none,
  in the 2026-10-06 base. The build stops if purging it would take
  anything else;
- SSH off (`sshswitch` masked too), the Wi-Fi radio on with no country
  (the world regulatory domain), and a preset that stops the first boot
  enabling anything (`00-couchmix.preset`);
- the build's packages removed (the runner's libraries kept), and no
  caches, logs, seed files, Wi-Fi networks or per-device state left.

Among setup.sh's steps are the two narrow root helpers couchmix-system
starts through polkit (`steps/helpers.sh`): the Wi-Fi country's
(`system/root/install.sh`) and developer mode's
(`system/devmode/install.sh`, without setup.sh's `--setup-sh` mark, so
it's off and can be turned on and off). The bench's own (the uinput and
uhid rules, iperf3, evtest, hid-tools, the reboot fallback's dry run) are
developer mode's extras, not the image's. So is the reboot fallback's dry
run: on a console from the image a launcher or supervisor that keeps
failing reboots it (after the first 5 minutes of a boot), where the dev Pi
only logs it. The steps also write the polkit rule that lets the
console's user set the time zone through timedated, and nothing else of
timedated's (`steps/time.sh`).

What only the device can do runs once on the first boot,
`couchmix-firstboot.service`, which then disables itself: linger for the
console's user. Raspberry Pi OS makes the machine ID, SSH host keys and
disk ID and grows the root filesystem to the card itself.

## The layout

Couchmix's code is the console user's, in its home, as on the dev Pi:

| Path | What |
|---|---|
| `~/couchmix-spike`, `~/couchmix-launcher`, `~/couchmix-system` | the code, each with a `REVISION` |
| `~/couchmix/bin/wasmcart-run` (+ `.stamp`) | the runner at the pin |
| `~/couchmix/src/wasmcart-native/deps/gamecontrollerdb.txt` | the runner's pad mappings, which couchmix-input reads |
| `~/couchmix/` (carts, library, saves, results, `first-setup`, `time-zone-auto`, later `time-zone.json`) | state |
| `~/.config/systemd/user`, `~/.config/labwc`, `~/.bash_profile` | the session |

The user can replace any of it without root, so an update (a later
milestone) can write a new tree beside the old and swap it in. What's
root's, and changes only with the image: the udev rules, the polkit rules,
`/usr/local/libexec/couchmix-lsto` (its capability), the root helpers
(`/usr/local/libexec/couchmix-devmode` and `couchmix-wifi-country`, their
units, `/etc/couchmix/devmode.conf`), the getty and systemd drop-ins, the
watchdog and NetworkManager config, the first-boot unit and
`/etc/couchmix-release`. A root helper never runs anything from the
user's directories: an update of Couchmix's code can't change what runs
as root.
