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
  - no build caches or apt lists;
  - the first-time setup's marker written, so the console boots into it.
- **Laid out for updates later:** Couchmix's own code where the console's
  user can replace it, apart from the OS. Auto-update itself (signed
  bundles, rollback, when to apply) is a later milestone.

## First boot, for a household

TV and power plugged in, no keyboard, no network, no computer:

1. The console boots straight to "Connect a controller" (setup step 1),
   within a time we measure and write down.
2. Wi-Fi (step 2).
   - **The Wi-Fi country:** Raspberry Pi OS keeps Wi-Fi blocked until a
     regulatory country is set, and there's no IP to look up before Wi-Fi.
     So the console starts Wi-Fi in the world regulatory domain (the most
     restrictive), scans, and takes the country nearby access points
     announce in their beacons (the country IE, which Linux already reads:
     `REGDOM-CHANGE init=COUNTRY_IE`).
   - A narrow root helper sets it, with no password.
   - Only if no access point announces one does the step ask, US first
     and the rest in a list.
   - Not in Settings: a console that moves takes the new country the same
     way.
3. Who's playing, then the TV check, then home, as in milestone 018.

## One image, and a developer mode

Every console runs the same image. By default it has no SSH, and the
console's user can't sudo. Nothing at runtime needs root:
- couchmix-system works through polkit and logind;
- `couchmix-lsto` uses a capability;
- the Wi-Fi country goes through its helper.

**Developer mode** (decided 2026-10-07) turns a console into today's dev
Pi, and back:
- **Turning it on:** press A on the version line in Settings > About 7
  times, and a Developer mode screen appears. Turning it on starts SSH,
  accepting keys only, and shows a 6-digit code on the TV, valid for a few
  minutes.
- **Enrolling a key:** on the Mac, `couchmix-dev enroll <code>` finds the
  console over mDNS and sends the user's SSH public key with the code. The
  console installs that key only.
- **What it gives:** passwordless sudo for the console's user, so
  `deploy.sh`, `setup.sh` and the bench work as now. The bench's extras
  (iperf3, hid-tools, evtest, the uhid rule) are installed then too.
- **Who can turn it on:** only someone holding the controller in front of
  the TV, since the code is only on the screen.
- **Turning it off:** removes the keys, the sudo rule and the extras, and
  stops SSH.
- **Settings > About** says when it's on.
- **Recovery:** a public key in a file on the card's boot partition turns
  developer mode on at boot, with that key. This covers a console that
  can't reach the screen.

Root work is done by a narrow root helper that couchmix-system starts
through polkit, never by the console's user.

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
- **On hardware, with the user and a spare card** (none yet on 2026-10-07, so everything else comes first; the console's own card
  isn't touched):
  - flash with Imager's "Use custom", boot the Pi from it, and time power
    to "Connect a controller";
  - pair the 8BitDo, pick the country, join Azule (the user types the
    password), name the profile, keep the TV mode, and reach home;
  - install and play a cart from a URL;
  - reboot, and the setup doesn't come back;
  - then put the console's own card back.

## Decided (2026-10-07)

- One image: SSH off and no sudo by default, and developer mode as above.
- Auto-update: a later milestone.
- The Wi-Fi country from access points' beacons, a picker only if none,
  not in Settings.
- The hardware boot test waits for a spare card.

## Success criteria

- One command builds the image from the repo.
- A freshly flashed household card boots a Pi 5 into the first-time setup,
  and gets to home with only a pad and the household's Wi-Fi password.
- The image holds no secrets, no Imager leftovers and no per-device state.
- With developer mode on and a key enrolled, the bench runs against it as
  it does against the current dev Pi. With it off, no SSH and no sudo.
