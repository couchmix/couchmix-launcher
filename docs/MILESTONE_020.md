# Milestone 020: a Couchmix SD card image

Today a console starts as Raspberry Pi OS Lite written with Raspberry Pi
Imager (with Wi-Fi, a user and an SSH key set in its settings), then
`spike/pi/deploy.sh` from a Mac, which runs `setup.sh` over ssh. A household
can't do that. The first-time setup (milestone 018) is ready for a console
that starts from nothing, but nothing makes one. This milestone makes the
card.

## The image

- **Built reproducibly from the repo** in local Docker on the Mac, not on
  the Pi:
  - the official Raspberry Pi OS Lite (Trixie, arm64) image as the base,
    pinned by its URL and checksum;
  - customized in an arm64 chroot (Apple silicon runs it natively);
  - written out as a `.img.xz` that Raspberry Pi Imager flashes with "Use
    custom", with no OS customisation;
  - one command, e.g. `image/build.sh`, with its output and checksum
    recorded.
- **Everything `setup.sh` does today, done at build time where it can be:**
  - packages, the runner at the pin, the launcher's PySide6 and fonts;
  - the labwc session and autologin on tty1, the boot-time changes,
    `cmdline.txt` (memory cgroup, `video=`);
  - the udev rules, polkit, `couchmix-lsto` and its capability, Wi-Fi power
    saving off, the watchdog;
  - the user units enabled.

  What can only happen on the device (per-user systemd state, linger) runs
  once at first boot, from a system unit that then disables itself.
  `setup.sh` keeps working for the dev Pi, sharing the same steps, not a
  second copy of them.
- **Per-device state is made at first boot, never baked in:** machine-id,
  SSH host keys, the root filesystem grown to the card (Raspberry Pi OS
  does both), random seeds.
- **Clean:**
  - no Imager seed files on the boot partition;
  - cloud-init removed or disabled;
  - no Wi-Fi networks or passwords;
  - no build caches, apt lists or bench-only packages (iperf3, hid-tools,
    evtest) in the household image;
  - the first-time setup's marker written, so the console boots into it.

## First boot, for a household

TV and power plugged in, no keyboard, no network, no computer:

1. The console boots straight to "Connect a controller" (setup step 1),
   within a time we measure and write down.
2. Wi-Fi (step 2).
   - **The Wi-Fi country:** Raspberry Pi OS keeps Wi-Fi blocked until a
     regulatory country is set. The step asks for it (US first, the rest
     in a list), sets it without a password through a narrow root helper,
     and then shows networks.
   - Settings > Network can change it later.
3. Who's playing, then the TV check, then home, as in milestone 018.

## Two variants from the same build

- **household:** no SSH. The console's user can't sudo. Only what playing
  needs is installed.
- **dev:** SSH on with only the keys in a local file the build reads (never
  committed), and the bench's extras installed. Otherwise identical, so
  what the bench proves holds for the household image.

## Tests

- **In Docker:** the build runs end to end, and the image's root
  filesystem is checked by a script:
  - units enabled;
  - the marker present;
  - no seed files, no Wi-Fi connections, no SSH in household;
  - the runner's stamp at the pin;
  - the file list against the dev Pi's.
- **First boot without hardware,** as far as Docker allows: the first-boot
  unit run in a container (systemd-nspawn or a systemd container), checking
  what it changes and that it disables itself.
- **On hardware, with the user and a spare card** (the console's own card
  isn't touched):
  - flash with Imager's "Use custom", boot the Pi from it, and time power
    to "Connect a controller";
  - pair the 8BitDo, pick the country, join Azule (the user types the
    password), name the profile, keep the TV mode, and reach home;
  - install and play a cart from a URL;
  - reboot, and the setup doesn't come back;
  - then put the console's own card back.

## Open decisions (for the user, before building)

- SSH off in the household image, as above?
- The console's user without sudo in the household image? That costs
  nothing at runtime: couchmix-system uses polkit and logind, and
  `couchmix-lsto` uses a capability. Check this.
- The Wi-Fi country asked in the setup, as above, or a fixed default?

## Success criteria

- One command builds both variants from the repo.
- A freshly flashed household card boots a Pi 5 into the first-time setup,
  and gets to home with only a pad and the household's Wi-Fi password.
- The image holds no secrets, no Imager leftovers and no per-device state.
- The dev variant passes the bench like the current dev Pi.
