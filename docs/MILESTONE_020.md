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

## The image pipeline (2026-10-08)

One command builds the image from the repo, in Docker on the Mac:

```sh
image/build.sh [--out DIR] [--cache DIR]
image/check-rootfs.sh DIR/couchmix-<date>-<rev>.img.xz     # read-only; compares with the dev Pi
image/test-firstboot.sh DIR/couchmix-<date>-<rev>.img.xz   # its first boot, in a container
python3 -m unittest discover -s image/tests                # the scripts, no Docker
```

`image/README.md` has the details. The base is Raspberry Pi OS Lite
trixie arm64 of 2026-10-06 (kernel 6.18.50), pinned in `build.sh` by its
URL on downloads.raspberrypi.com and its sha256. The build grows the root
filesystem, customizes it in an arm64 chroot, shrinks it back to what it
holds plus 256 MiB (Raspberry Pi OS grows it to the card on first boot),
zeroes the free blocks and compresses it with xz. Packages come from the
live apt archives, upgraded at build time; every package and version goes
into the output's records.

### setup.sh's steps, shared

`setup.sh`'s sections are now functions in `spike/pi/steps/*.sh`.
`setup.sh` sources them and calls them in its old order; the image's
`customize.sh` calls the same ones with `CM_MODE=image`, in the same order,
leaving out the development console's own (`steps/dev.sh`: the test carts,
the bench's extras, restarting services). In image mode a step writes its
files and skips what needs the running console (udev reloads, `systemctl
--user`, `nmcli`, `iw`, `couchmix-lsto --check`); linger goes to the
first-boot unit.
The packages split three ways (`steps/packages.sh`): the console's, the
build's (removed after the runner is built, its libraries kept) and the
bench's (developer mode's). `install-pi.sh` has an `--image` mode for the
same reason. Image mode refuses to run anywhere but as root in a chroot.

On the dev Pi nothing changes. Under stubs that log every privileged or
networked command, the old and new `setup.sh` make the same 58 calls in
the same order (only the apt package list is in a different order). No
step touches SSH or sudo, and `image/tests` checks that they don't.

### What's only the image's (`image/customize.sh`)

- **The user:** `couchmix`, uid 1000, made by renaming Raspberry Pi OS's
  placeholder `pi` with its own `userconf` (which also turns its rename
  wizard off). No password, not in `sudo` or `adm`, no SSH keys.
- **SSH off:** `ssh.service` and `ssh.socket` disabled, `sshswitch` (a
  file named `ssh` on the boot partition) masked. `openssh-server` stays
  installed for developer mode; the host keys are made on the first boot.
- **The first boot enables nothing by preset**
  (`/etc/systemd/system-preset/00-couchmix.preset`, `disable *`): see
  below.
- **The Wi-Fi radio on with no country:** Raspberry Pi OS ships
  NetworkManager's Wi-Fi off (`WirelessEnabled=false`) until a country is
  set; the image turns it on, so it starts in the world regulatory domain.
  No country in `cmdline.txt`, no connections.
- **The first-time setup's marker** (`~/couchmix/first-setup`) and
  `/etc/couchmix-release` (the image's name, revision, runner and base).
- **`couchmix-firstboot.service`:** on the first boot it turns linger on
  for the user, logs to `/var/log/couchmix-firstboot.log` and disables
  itself. The machine ID, SSH host keys, the disk ID and growing the root
  filesystem are Raspberry Pi OS's own first-boot work, left as they are.
- **Clean:** the build's packages removed, no apt lists or caches, the
  build's logs emptied, no Imager or cloud-init seed files on the boot
  partition (cloud-init stays installed and off, as on the dev Pi), no
  machine ID, host keys, random seed or linger.

### The layout, for updates later

Couchmix's code is the console user's, in its home, laid out as
`deploy.sh` lays out the dev Pi: `~/couchmix-spike`, `~/couchmix-launcher`
and `~/couchmix-system` (each with a `REVISION`), the runner in
`~/couchmix/bin` with its stamp, and the runner's pad mappings at
`~/couchmix/src/wasmcart-native/deps/gamecontrollerdb.txt` (couchmix-input
reads them; the rest of the source and libnode are dropped). State is in
`~/couchmix` and `~/.config`. The user can replace all of it without root,
so an update can write a new tree beside the old one and swap it in. What's
root's changes only with the image: the udev and polkit rules,
`couchmix-lsto` and its capability, the two root helpers
(`/usr/local/libexec/couchmix-devmode` and `couchmix-wifi-country`, their
units, `/etc/couchmix/devmode.conf`), the getty and systemd drop-ins, the
watchdog and NetworkManager config, the first-boot unit. A root helper
never runs anything from the user's directories, so replacing Couchmix's
code can't change what runs as root.

### First build

Built from `c011f55` (`couchmix-20261008-c011f550a044.img.xz`) on the
Mac (Apple silicon, Docker Desktop 4.83), in 200 s with the base image
already downloaded:

| | |
|---|---|
| `.img.xz` | 683,455,308 bytes (652 MiB) |
| raw | 4,051,697,664 bytes (boot 512 MiB, root 3.3 GiB with 2.2 GiB used) |
| sha256 | `1765f231c913f07c88ee00ace1b67ab59269884f9b1a4b7b1af42f3a6bc85de1` |
| packages | 838; of the 85 the build brought in, all but `libarchive13t64` (which systemd and e2fsprogs ask for) removed |

- `check-rootfs.sh`: 117 checks pass, one warning. Against the dev Pi
  (read over ssh, under the claim): no package in the image that the Pi
  lacks; of the 106 on the Pi only, 86 are the build's, the bench's or
  `-dev`, and the warning lists the other 20 (see Left). Couchmix's files
  match but for the expected ones: the uhid rule, the bench's venv, the
  libnode cache, linger and the SSH key on the Pi only; the first-boot
  unit, `/etc/couchmix-release` and the setup's marker in the image only.
- `test-firstboot.sh`, the root filesystem booted twice under systemd in a
  container: the first boot ran `couchmix-firstboot` once (linger on, the
  user manager up, the unit disabled), enabled nothing and disabled only
  its own unit and Raspberry Pi OS's `rpi-resize`; SSH stayed off with
  nothing on port 22, host keys and a machine ID were made, the rename
  wizard didn't run, the marker stayed, `sudo` didn't work for `couchmix`.
  The second boot ran nothing again. All 17 checks pass. Units that would
  reach the Docker VM's kernel from a privileged container (swap, sysctls,
  modules, AppArmor, the clock, consoles) are masked for the run.
- `image/tests`: 12 pass. `test_boot` (with a new test that image mode
  makes the same files) and `test_couchmix_lsto` pass in the sim.

### Found on the way

- **systemd's first boot would have turned SSH on.** With the machine ID
  `uninitialized` (Raspberry Pi OS keeps it so, for its own first-boot
  units), systemd enables every unit its presets allow, and Debian's allow
  anything they don't name. In the container that enabled `ssh.service`,
  `ssh.socket`, `userconfig.service` (the rename wizard, which would have
  asked for a user name on the TV) and `systemd-networkd` beside
  NetworkManager. On the dev Pi those are disabled, so a real boot likely
  skips it (its root is still read-only at that point), but the image
  doesn't depend on that: the preset file allows nothing.
- systemd's ssh generator binds sshd to a local socket,
  `/run/ssh-unix-local/socket`, whenever `openssh-server` is installed.
  It isn't on the network, and with no password or keys nobody gets in.
  The dev Pi has the same.
- `systemd-firstboot` fails in the container for want of a console. On a
  Pi it runs as on any Raspberry Pi OS first boot, with nothing to ask
  (locale, keymap and timezone are set).

## Results (2026-10-08)

The image pipeline, developer mode and the Wi-Fi country were built side
by side, with an audit of what at runtime still needs root, then merged
on `claude/repo-overview-648ee9`, with the image using both helpers.

In short:
- `image/build.sh` makes the image in 189 s with the base downloaded:
  `couchmix-20261008-2fe93ecf22c7.img.xz`, 684,272,304 bytes (raw
  4,051,697,664), sha256
  `17d869747bd9f3ec67be902016fedb28acf7abba49c06cb6b6ee0f5b2d2c6edc`.
- Its check passes (141 of 142, the warning the dev Pi's hand-installed
  GTK), and its root filesystem boots in a systemd container: the first
  boot does its work and disables itself, no SSH, no sudo, the setup's
  marker there. Then developer mode on the image itself: on from a key
  on the boot partition, a second key enrolled from another container
  that found the console over mDNS, the bench's extras, and off taking
  it all away, still off after a boot. 57 checks, all pass.
- The dev Pi is on `2fe93ec` through `deploy.sh`, with SSH and sudo as
  before, and Settings > About says "Developer mode on"; its screen says
  "On, set up by setup.sh", with no Turn off.
- No hardware boot yet: no spare card.

### What was built

- **The image** (`image/`), as above under The image pipeline.
- **Root helpers, one shared step:** `spike/pi/steps/helpers.sh` runs
  each helper's own install script, in setup.sh and in the image, after
  the Wi-Fi polkit rule. setup.sh installs developer mode with
  `--setup-sh`, which marks its console a dev console before anything
  else; the image installs it without, so it's off and can be turned on
  and off. `image/tests` checks only setup.sh's call marks.
- **Developer mode** (`system/devmode/`, `couchmix_system/devhelper.py`,
  `devmode.py`, `mdns.py`; the launcher's `devmode.py` and `DevMode.qml`;
  `couchmix-dev enroll`):
  - Settings > About, A 7 times on the version line, a count-down toast
    from the third press; once it's on, one A opens it, and About's entry
    says "Developer mode on".
  - The root helper is root's own copy (`/usr/local/libexec/couchmix-devmode`),
    run as `couchmix-devmode@on.service` or `@off.service`; polkit lets
    the console's user start those two and nothing else. The verb is the
    unit's name and the user is in root's `/etc/couchmix/devmode.conf`:
    the helper takes no input from the user.
  - On: an sshd drop-in for keys only and the console's user only
    (checked with `sshd -t`), SSH enabled and started, and
    `/etc/sudoers.d/couchmix-dev` (checked with `visudo -cf`); half on is
    rolled back. Then the bench's extras in the background: iperf3,
    evtest and python3-venv from apt, the uinput and uhid rules, hid-tools
    in `~/couchmix/venv`, and the reboot fallback's dry run, only what
    wasn't there, written down. Off takes away the keys, the rule, SSH
    (and its open sessions) and exactly those extras.
  - Enrolling: a 6-digit code for 5 minutes, TCP 7979, advertised as
    `_couchmix-dev._tcp` through avahi's D-Bus API. One key line, written
    as parsed; 3 tries a code, 4 codes, one try a second, only from this
    network; the code is never logged. `couchmix-dev enroll CODE` finds
    the console with a one-shot mDNS query, else tries `couchmix.local`.
  - Recovery: `couchmix-dev.pub` on the boot partition turns it on at
    boot with that key (`couchmix-devmode-boot.service`), and is renamed
    `.used` (`.bad` without a key).
  - A console marked by setup.sh, or whose user is in `sudo`, counts as
    on for good: the helper changes nothing of its SSH or sudo and
    refuses off, couchmix-system refuses off, and the launcher has no
    Turn off.
- **The Wi-Fi country** (`couchmix_system/wificountry.py`, `system/root/`,
  the launcher's `netsetup.py` and `SetupWifi.qml`):
  - A console with a country (on `cmdline.txt`, or in the kernel's
    domain) is left alone. With none, the helper unblocks Wi-Fi in the
    world domain, NetworkManager scans, and the country most access
    points announce (the strongest breaks a tie) is set, up to 4 scans.
  - None announced: setup step 2 shows "Choose your country", US first,
    then by name, four rows at a time, LB/RB a letter. "Finding Wi-Fi..."
    shows for at most 60 s meanwhile. Nothing in Settings.
  - A console that's offline, with none of its saved networks nearby,
    takes a different country when at least 2 access points, and most
    nearby, announce it. An online console is never changed.
  - `couchmix-wifi-country@<XX|world>.service`: a sandboxed oneshot
    (`ProtectSystem=strict`, only `CAP_NET_ADMIN`) doing what raspi-config's
    `do_wifi_country` does; polkit lets the console's user start it for
    two capital letters or `world`, nothing else. `world` refuses a
    console with a country.

### What the audit changed

The audit walked every piece of root, group and capability work at
runtime on the dev Pi (with `pkcheck` against the live services). Most of
it was already narrow:

| Work | With no sudo |
|---|---|
| Restart, shut down, the power button's inhibitor | logind and polkit, for the autologin's seat session |
| Joining, forgetting and scanning Wi-Fi | the polkit rule, with the console's user's name in it |
| The Wi-Fi country | its helper, through polkit |
| Developer mode on and off | its helper, through polkit |
| A pad's link supervision timeout | `couchmix-lsto`'s `cap_net_raw`, group the console's user's |
| Pads, LEDs, Switch rumble, motion sensors, `vcgencmd` | the `input` and `video` groups and the udev rules |
| Game scopes | the user manager, with `cgroup_enable=memory` on the image's cmdline unconditionally |
| Linger | the first-boot unit, once, as root |

What it changed:
- **The uinput rule is the bench's**, and so developer mode's extras: with
  it, any process in `input` can make a keyboard, and nothing but the
  bench and the tests uses it. `step_uinput` is now `step_input_group`
  (the group only); setup.sh writes the uinput rule with the uhid one in
  `step_bench_extras`.
- **The image's user isn't in `adm`** (the system's logs), nor `sudo`.
- **The reboot fallback is real on the image**: `couchmix-reboot@` stays
  up within 5 minutes of boot, so a unit broken at boot can't loop, and a
  launcher that keeps failing later reboots the console instead of
  leaving a blank screen. The dry run is setup.sh's, and developer mode's
  extras put it back (the bench's `reboot_fallback` check refuses to run
  without it).
- **`iw` by its path**, `/usr/sbin/iw`: Debian's login PATH has no sbin.
  The Pi's user manager's has, so this changed nothing there.
- **Bluetooth at first boot:** `rfkill default_state=0` blocks every
  radio, but Raspberry Pi OS ships saved unblocked states for its
  Bluetooth adapters (`platform-107d50c000.serial:bluetooth` is 0 on a
  Pi 5), so setup step 1 has Bluetooth. Wi-Fi has none, so it stays
  blocked until the country's helper (or NetworkManager, whose Wi-Fi
  switch the image leaves on) unblocks it, in the world domain.
  `check-rootfs.sh` checks both.

### Tests

| Suite | Where | Result |
|---|---|---|
| `image/tests` (the scripts) | Mac | 13 |
| `image/check-rootfs.sh` | builder container, the dev Pi's lists over ssh | 141, 1 warning |
| `image/test-firstboot.sh` | the image's root filesystem under systemd in Docker | 57: 20 boots, 37 developer mode |
| couchmix-system | Mac | 260, 21 skipped |
| Developer mode end to end (`system/sim/devmode/run.py`) | trixie, systemd, polkit, avahi in Docker | 54 |
| The Wi-Fi country's helper (`system/sim/wificountry`) | trixie, systemd, polkit in Docker | 11 |
| Launcher logic | Mac | 535 |
| Launcher headless | m5-sim | 45, 12, 15, 4 (`test_devmode_ui`), 8 (`test_network_ui`), 5, 11; library 12; `test_power_real` 2 |
| Library | couchmix-sim | 396, 9 skipped |
| Scope (`test_boot`) | couchmix-sim-systemd | 8 |
| `test_couchmix_lsto` | couchmix-sim | 18, 1 skipped |
| couchmix-dev | Mac, Docker | 85, 4 skipped (`COUCHMIX_DEV_PI`) |

- `test_network_ui`'s stand-in knew `iw` by its name; with the path it
  passed the helper's calls through, and the two setup tests failed until
  it matched the base name.
- couchmix-dev's tests found two things older than this milestone: the
  `couchmix-dev-base` image was older than the runner's pin (built again),
  and `dev/Dockerfile` didn't copy `spike/pi/claim.py`, which the bench
  imports since `2906568`, so `couchmix-dev check` failed in the dev
  console and on the fake Pi built from it (it copies it now; `FakePi`
  passed run again on the new image).

### The image in a container

`test-firstboot.sh` imports the image's root filesystem into Docker and
boots it under systemd, on a network of its own, as `couchmix`, with
NetworkManager and what would reach the Docker VM's kernel masked:
- **First boot:** `couchmix-firstboot` ran once (linger on, the user
  manager up) and disabled itself; nothing else was enabled, only
  `rpi-resize` disabled; host keys and a machine ID made; no SSH, nothing
  on port 22; no sudo; the marker there; the five user units loaded, all
  wanted by `couchmix.target`, which labwc's autostart starts on the
  autologin; developer mode installed and off. The second boot ran
  nothing again.
- **The boot key:** with a key in `/boot/firmware/couchmix-dev.pub`, the
  third boot turned developer mode on: the file renamed `.used`, sshd for
  keys only and only `couchmix` (`sshd -T`), that key alone in
  `authorized_keys`, `sudo -n` working, ssh from another container in
  with sudo, no password offered, root refused.
- **Enrolling:** the image's own couchmix-system, started as its user
  unit, said on, `how` boot. A code; `couchmix-dev enroll` from the other
  container found `couchmix.local` over mDNS, a wrong code cost a try, the
  right one added the second key, and ssh with it worked.
- **The extras** came from the network (Raspberry Pi OS Lite has
  python3-venv already, so they left it alone).
- **Off,** from couchmix-system: SSH stopped and disabled, refused from
  the other container, no keys, no sudo rule or drop-in, no extras, and
  enrolling refused. After another boot, still off.

### On the Pi

Under the claim (`repo-overview-648ee9/m20-integrate`), after other
sessions' runs:
- **Before:** `couchmix` in `sudo` and `adm`, `sudo -n` working,
  `010-couchmix-nopasswd`, SSH active and enabled, one key; country US on
  `cmdline.txt`; no `/etc/couchmix`.
- **Deploy** (`spike/pi/deploy.sh`, `2fe93ec`): setup.sh marked the
  console (`/etc/couchmix/devmode-setup-sh`), installed both helpers and
  enabled `couchmix-devmode-boot`, rewrote the uinput and uhid rules in
  the bench's step, and restarted the services; no reboot needed.
- **After:** groups, `sudo -n`, `/etc/sudoers.d`, SSH (active, enabled),
  the key and `sshd_config.d` all as before. couchmix-system says
  developer mode on, locked `setup.sh`, SSH active, 1 key, extras none,
  and the helper's status the same. The Wi-Fi country is `set`, US, and
  nothing was started.
- **Screens** (grim, through a uinput pad: B, the d-pad, A on the gear,
  into About and on the version line, then B out; never A on the
  Developer mode screen): About's entry says "Developer mode on", the
  version line has the focus with "A Developer mode" in the hints, and
  its screen says "This console was set up from a computer, so developer
  mode stays on", "On, set up by setup.sh", SSH `couchmix@couchmix.local`,
  Keys 1, Add a key and Done. The count-down toast only shows while it's
  off, so not on this Pi; `test_devmode_ui` draws it.
- **check-rootfs** read the Pi's packages and files there, read-only.

Nothing was turned off, the network and the pairings weren't touched, the
profile stayed Chris's, and the Pi wasn't rebooted.

### Left

As of the review below (the ones it changed are marked):
- **Developer mode is a path to root from the console's user.** Anything
  running as that user can start the helper through polkit, as the
  launcher does, and get sudo; the code on the TV keeps out the network,
  not code already running on the console.
- **Enrolling is plain JSON on the home network** (changed): the code
  alone no longer adds a key. The TV shows the fingerprint of the key it
  got and adds it only with Add key, and `couchmix-dev enroll` prints the
  fingerprint of the key it sent; a key swapped on the way (by anything
  that answers its mDNS question) shows as a different fingerprint, for
  someone who compares them.
- **Anyone on the home network can stop enrolling** (new): the tries are
  shared (one a second, 3 a code, 4 codes: about 12 s of wrong codes ends
  it), and 4 idle connections make the rest wait. Add a key on the TV
  starts again. Per-address limits would let more addresses buy more
  guesses at the code, so they stay shared.
- **setup.sh on a console from the image** (changed): `deploy.sh` to one
  in developer mode no longer marks it. Off still takes its SSH, keys,
  sudo and extras away; what setup.sh built stays (the runner's build
  packages, the test carts in `~/couchmix/carts`).
- **Whether the Pi's Wi-Fi hears access points' countries in the world
  domain** on a fresh card is for the hardware test.
- **Imager 1's OS customisation** is ignored by `couchmix-no-firstrun`
  (new), checked in a container where systemd takes its own command line
  for the kernel's; on a Pi, the initramfs's `imager_fixup` runs first,
  for the hardware test if anyone has Imager 1.
- **Timezone and locale** are Raspberry Pi OS's, Europe/London and en_GB;
  nothing sets the household's yet. (The time zone: changed, under
  Decided after the review. The locale is still en_GB.)
- **Every console is `couchmix.local`**; avahi makes a second
  `couchmix-2.local`.
- **`rpi-connect-lite`** comes with the base, not signed in or enabled;
  it could go. (Changed: it's out of the image, under Decided after the
  review.)
- **The dev Pi has packages the image doesn't:** GTK 3 and libnotify, by
  hand, what they pulled in, and iperf3's libraries (the warning).
- **The image and the dev Pi are compared by package name**, not version:
  the image is upgraded at build time, the dev Pi when someone does it.
  `NAME.records/packages.tsv` has every version in the image.
- **The hardware boot test** waits for a spare card.

## Review (2026-10-08)

A review of the merged branch found 21 things, all minor once checked.
19 are fixed, one is fixed in part and one is left as it was, on purpose.
Each fix has a test that fails without it, where one could be written.

### Developer mode

- **A host on the home network could enroll its own key** (fixed). It
  answers `couchmix-dev enroll`'s mDNS question, gets the code and the
  developer's key, and sends the code with a key of its own. A 6-digit code
  can't bind a key (10^6 tries offline), so the TV now does: the right code
  puts the key's fingerprint on the screen ("Add it only if it's the one
  couchmix-dev shows"), focus on Don't add, no A taken for 0.6 s, and only
  Add key adds it. `couchmix-dev enroll` prints the fingerprint of the key
  it sent, worked out itself, and waits for the TV's answer. Don't add, B,
  leaving the screen or 2 minutes with no answer add nothing and end the
  code. It also listens for every mDNS answer rather than the first, and
  refuses when two machines answer for one console. `mdns.py` now follows
  avahi's group state: another host claiming "Couchmix on couchmix" used to
  take the console's record off the network while the state said
  advertised; now it's published again under avahi's next name. The sim
  checks that against a host answering avahi's probes (`spoof_mdns.py`).
- **Off during the extras left the uinput and uhid rules for good**
  (fixed). The rules, the venv and the dry run were written down only at
  the end. Each is now written down before it's made, so an extras run
  stopped part way (off, a power cut) leaves nothing off doesn't take. The
  dry run goes first.
- **deploy.sh to a console from the image kept developer mode on for
  good** (fixed, two findings; `dev/README.md` says what a deploy leaves
  now). setup.sh marks a console only if it has no
  `/etc/couchmix-release` (only the image writes it). On a console from
  the image, setup.sh also leaves the bench's packages, the uinput and uhid
  rules, the venv and the reboot fallback's dry run to developer mode's
  extras, so off still takes them away. The dev Pi stays marked: it has no
  release file, it's marked already (nothing removes a mark), and its user
  is in sudo.
- **Keys in `authorized_keys2` survived off** (fixed): the sshd drop-in
  says `AuthorizedKeysFile .ssh/authorized_keys`, and off removes
  `authorized_keys2` too.
- **`/dev/uinput` and `/dev/uhid` stayed the input group's after off**
  (fixed): off sets them back to root:root 0600, then a change event for
  any other rule. The suggested `udevadm trigger` alone wouldn't have.
- **Off purged anything installed while the extras ran** (fixed): only
  what `apt-get -s install` says the extras bring is written down.
- **The "only from this network" check took Teredo and 6to4** (fixed):
  RFC 1918, unique local, link-local and loopback named, not `is_private`.
- **The image's user couldn't read the journal in developer mode** (fixed,
  two findings): the extras add the user to `systemd-journal` (off takes
  it out), and `boot_time.py` reads it with `sudo -n` if it can't, and says
  so if neither works.
- **deploy.sh just after enrolling failed on apt's lock** (fixed):
  setup.sh waits while `couchmix-devmode@extras` runs, and its apt calls,
  install-pi.sh's and the helper's wait for the lock.
- **Anyone on the network can use up the tries** (left as it is): the
  verifier was right that the shared limit protects the code; per-address
  limits would let more addresses buy more guesses. Now under Left, and a
  test says the limit is everyone's.

### The image

- **Imager 1's OS customisation still ran** (fixed). Imager 2 writes none
  for a custom image, but Imager 1 writes `firstrun.sh` and `systemd.run=`
  on `cmdline.txt`, which would rename the user (losing the autologin) and
  turn SSH on. `couchmix-no-firstrun.service` runs early on such a boot
  only: it takes Imager's words off `cmdline.txt`, deletes `firstrun.sh`
  unrun and boots again. The README's reason was wrong and is fixed.
- **libnode had no checksum** (fixed): `LIBNODE_SHA256` in setup.sh,
  checked before it's unpacked, and in `/etc/couchmix-release`.
- **The image took the working tree** (fixed): `build.sh` sends
  `git archive` into the container (with `git stash create` for changes
  not committed), so untracked and ignored files can't ship;
  `check-rootfs.sh` compares the code in the image with `git ls-tree`.
- **The bench needed setup.sh** (fixed with deploy.sh): the bench's carts
  come with setup.sh, which a console from the image can now run without
  being marked. The container test runs setup.sh on the image in developer
  mode; the bench itself needs a Pi.
- **check-rootfs missed netplan** (fixed in part): no
  `/etc/netplan/90-NM-*` or networks there, no Bluetooth pairings, no
  NetworkManager secret key, and `customize.sh` clears them. Comparing
  package versions with the dev Pi's isn't a defect (it's upgraded at
  build time, and the records have every version): left, under Left.

### The Wi-Fi country

- **One A could pick the United States for good** (fixed): no A taken on
  the Wi-Fi step for 0.6 s after it opens or changes; the focus stays on
  Set up Wi-Fi later when the countries replace "Finding Wi-Fi..." (Down
  goes round to the United States); a country picked in this setup can be
  picked again ("Wi-Fi country" above Set up Wi-Fi later), and
  couchmix-system takes a new pick while the setup's marker is there; a
  radio that heard nothing doesn't put the picker up.
- **The vote counted networks, not routers** (fixed): a router's guest
  network and other band count once, and the find takes all four looks
  before choosing.
- **A passing helper failure left Wi-Fi blocked for the boot** (fixed):
  the world helper is tried again at the launcher's scans, 30 s apart;
  "no helper" and "denied", which trying again won't mend, aren't. (The
  other way the finding gave, the picker in failed, wasn't needed.)

### Tests

- **Nothing checked that setup.sh still sets up the dev Pi the same way**
  (fixed): `image/check/setup-calls.sh` runs setup.sh from the checkout
  under stubs in a container, as the dev Pi and as a console from the
  image, and compares every privileged or networked call (with a hash of
  what it writes) with `image/check/setup-calls/{devpi,image}.calls`.
  Against the branch before the review, the dev Pi's calls differ only by
  the extras check and apt's lock option. And `test-firstboot.sh` runs
  setup.sh on the image in developer mode, as `deploy.sh` would.

### The review's results

- **The image,** built from `b4c1a1b` in 189 s with the base downloaded:
  `couchmix-20261008-b4c1a1b75bfc.img.xz`, 684,648,316 bytes (raw
  4,051,697,664), sha256
  `eeb57dc7742b6ed876251fa776a17459d02b8b85411545a295b245b45a5c005e`.
  Its libnode is the pinned file: the build checked it.
- **`check-rootfs.sh`,** against the dev Pi read over ssh under the
  claim: 152 checks, 151 pass, none fail, and the one warning as before
  (GTK 3, libnotify and iperf3's libraries, on the Pi only). New ones: the
  code is git's 377 files at `b4c1a1b` exactly, `/etc/couchmix-release`
  has libnode's version and sha256, `couchmix-no-firstrun` is enabled, and
  `/etc/netplan`, `/var/lib/bluetooth` and NetworkManager's secret key are
  empty or absent.
- **`test-firstboot.sh`:** 70 checks, all pass.
  - The two boots, as before (20).
  - Developer mode on the image (45): now the key is added only by Add key,
    the TV showing the fingerprint `couchmix-dev` printed; the user is in
    `systemd-journal` and reads the journal; and setup.sh, run over ssh as
    `deploy.sh` runs it, works, installs the test carts and leaves the
    console unmarked. Off then takes SSH, the keys, sudo, the extras and
    the group away.
  - Imager 1's `firstrun.sh` (5): a container booted with Imager's words
    as its command line deleted it unrun, took the words off `cmdline.txt`
    and booted again, its user still `couchmix`.
  - A first run stopped before the Imager part, on a temporary directory
    given to the script that didn't exist; the second is the one above.
- **The dev Pi** is on `7dc3833` through `deploy.sh` (`b4c1a1b` after it
  only wraps a line in `image/check`), under the claim
  (`repo-overview-648ee9/m20-review`), released after. setup.sh kept its
  mark (it has no `/etc/couchmix-release`). Groups, `sudo -n`,
  `/etc/sudoers.d` (the same files, the same hashes), SSH (active,
  enabled), the one key, no `authorized_keys2`, and `sshd_config.d` are as
  they were before. couchmix-system says developer mode on, locked
  `setup.sh`, SSH active, 1 key; the helper's copy is the repo's; the
  Wi-Fi country is set, US, and nothing was started. Not rebooted; the
  network, pairings and profile untouched.

| Suite | Where | Result |
|---|---|---|
| `image/tests` | Mac | 22 |
| `image/check/setup-calls.sh` | trixie in Docker | both consoles' calls as written down (dev Pi 50, image 43) |
| couchmix-system | Mac | 279, 21 skipped |
| Developer mode end to end (`system/sim/devmode/run.py`) | trixie, systemd, polkit, avahi in Docker | 69 (new: another host claiming the console's mDNS name, Don't add and Add key, `authorized_keys2`, `systemd-journal`, `/dev/uinput` after off) |
| The Wi-Fi country's helper (`system/sim/wificountry`) | trixie, systemd, polkit in Docker | 11 |
| Launcher logic | Mac | 542 |
| Launcher headless | m5-sim | 45, 12, 15, 4 (`test_devmode_ui`: the key on the TV), 8 (`test_network_ui`: the country row), 5, 11; library 12; `test_power_real` 2 |
| Library | couchmix-sim | 396, 9 skipped |
| Scope (`test_boot`) | couchmix-sim-systemd | 23 (TasksMax and `test_boot`) |
| `spike/tests/test_boot_time` | Mac | 3 |
| couchmix-dev | Mac, Docker | 89, 4 skipped (`COUCHMIX_DEV_PI`) |

Every new test was run against the code before its fix, and fails there.

### The hardware test, step by step (when there's a spare card)

The console's own card isn't touched: it comes out first and goes back
last. You need the spare card (8 GB or more), the Mac with Raspberry Pi
Imager, the 8BitDo, the TV, and Azule's password.

1. **Flash.** Imager, "Use custom", the image's `.img.xz`; pick the spare
   card. When Imager asks about OS customisation, choose No (Imager 2 for a
   custom image doesn't ask). Check the card against the `.sha256` beside
   the image if Imager offers to verify.
2. **Swap the cards.** Turn the console off from Settings (or hold the
   power button), take its card out and keep it aside, put the spare one in.
3. **Time the first boot.** Start a stopwatch (or film the TV with the
   clock in frame) as you plug the power in; stop it at "Connect a
   controller" (Step 1 of 4). Raspberry Pi OS reboots once on a first
   boot to grow the filesystem: count from the power to the screen, both
   boots in. Write the time down.
4. **The setup.** Pair the 8BitDo (it shows the pairing screen's steps).
   Step 2: note whether it went straight to the networks (an access point
   said the country: the open question above) or showed "Choose your
   country". If it asks, Down goes to the United States, then A. Join
   Azule and type the password on the on-screen keyboard. Step 3: name the
   profile. Step 4: keep the TV mode; under its buttons it should say
   "Time zone: Los Angeles, United States" (looked up once Wi-Fi joined),
   and the clock on home should be Pacific time. You should reach home.
5. **A cart from a URL.** Install one from its URL in the library and
   play it.
6. **Reboot** (Settings > restart): home again, not the setup, the zone
   still Los Angeles (Settings > Time zone; it isn't looked up again).
7. **Developer mode.** Settings > About, A on the version line 7 times
   (a toast counts down from the third), Turn on. On the Mac, in the
   checkout: `dev/couchmix-dev enroll <the 6 digits>`. It prints your
   key's fingerprint; the TV shows the one it got. If they're the same,
   choose Add key. Then `ssh couchmix@couchmix.local`, and there
   `sudo -n true && echo sudo`.
8. **The Wi-Fi country, from there:** `iw reg get | head -3`, and
   `cd ~/couchmix-system && python3 -m couchmix_system --send
   '{"cmd": "wifi_country"}'`: its `how` says announced or picked.
9. **The boot's profile:** `sudo reboot`, wait for home, ssh in again and
   run `python3 ~/couchmix-spike/bench/boot_time.py profile`; keep its
   `profile.md`.
10. **Off again.** Settings > About, Developer mode, Turn off, then Turn
    off. `ssh couchmix@couchmix.local` from the Mac should be refused.
11. **Only if Imager 1 is at hand** (optional): flash the spare card again
    with Imager 1 and OS customisation set (a user, SSH, Wi-Fi). The
    console should boot once more by itself and come up in the setup as
    in step 3, with no SSH: Imager's settings ignored.
12. **Put the console's own card back:** off, swap the cards back, power
    on. Then from the Mac `ssh couchmix@couchmix.local 'sudo -n true &&
    echo ok'` should say ok, as before.

## Decided after the review (2026-10-08)

Three of the questions the review left, as the user answered them:

1. **The time zone is looked up once, and chosen in Settings.** After
   Wi-Fi joins (connectivity full), one request to a public
   time-zone-by-IP service over HTTPS, nothing else sent; set without
   sudo, through systemd-timedated and a polkit rule for that action
   only; shown at the setup's last step; Settings gets a Time zone row,
   a region then a city. Only while the zone has never been chosen: a
   console the household set, or one set up by setup.sh (the dev Pi,
   America/Los_Angeles), is never changed by itself.
2. **A real reboot fallback on consoles from the image**: a launcher that
   keeps crashing reboots the console. The dev Pi keeps the dry run
   (setup.sh's `~/.config/couchmix/reboot-dry-run`).
3. **`rpi-connect-lite` out of the image**, with anything only it pulls
   in.

### What changed

- **couchmix-system's `timezone.py`.** (The service, the retries and the
  answers it takes changed after the review: "Decisions built in", below.)
  The zone is the one `/etc/localtime` points to. While `~/couchmix/time-zone-auto` is there (the image's
  `customize.sh` writes it; setup.sh doesn't) and NetworkManager says
  full, it's looked up: one GET of `https://ipapi.co/timezone/`, which
  answers with the zone as plain text. Free, no key, the system's
  certificates checked; the only headers are Host, User-Agent `couchmix`,
  Accept and Connection. worldtimeapi.org, the other one suggested, reset
  the connection when we tried it. An answer counts only if it's a zone
  this console has (a name tzdata has a TZif file for), and it's set with
  `timedatectl --no-ask-password set-timezone`; then the marker goes, so
  it's never looked up again, after a restart either. A look that fails,
  or that timedated refuses, is tried again 1, 5 and 30 minutes later,
  then hourly, while online: one request each time. The household's
  choice goes the same way and takes the marker away too; one made while
  a look is out wins.
- **The polkit rule** (`spike/pi/steps/time.sh`, `step_timezone_polkit`,
  after the Wi-Fi rule, in setup.sh and the image):
  `org.freedesktop.timedate1.set-timezone` for the console's user,
  whatever its session. Not the time, NTP or the RTC's local time.
- **The launcher's `timezone.py`.** Settings has a Time zone section
  between Storage and About (the left column says the city): one row,
  "Los Angeles  United States", and under it how it came to be ("Looked
  up from where the console's internet connection is", or that it will
  be once online). A opens the regions over Settings, as the TV's modes
  are (tzdata's, as people say them: Americas, Indian Ocean), the one in
  use ticked; A on one its cities from `zone.tab`, each with its country
  ("Knox, Indiana  United States"), seven at a time, LB and RB a letter
  at a time; B goes back a level. The setup's TV check says the zone
  under its buttons ("Time zone: Los Angeles, United States. You can
  change it in Settings.", or what it is until it's looked up). The top
  bar's clock is drawn again when the zone changes: Qt reads
  `/etc/localtime` afresh (checked in m5-sim: Qt 6.8's `formatTime` and
  JS `Date` follow a change at once), but the clock only ticked each
  minute.
- **The reboot fallback** needed no change: the image already had no
  dry-run file. It's now checked: in the image (no file, the reboot unit
  as the repo's, `OnFailure=` and the start limits on the launcher's and
  supervisor's units) and in a container, below. Developer mode's extras
  still put the dry-run file there while it's on, as the bench's
  `reboot_fallback` check needs it; off takes it away.
- **`rpi-connect-lite`** is purged by `customize.sh` right after the
  upgrade. The build stops if purging it would take anything else; what
  apt would then leave unneeded that only it needed goes too (nothing,
  in the 2026-10-06 base), written to `NAME.records/removed-from-base.txt`.
  The image has 837 packages, one fewer.
- **check-rootfs.sh** checks the timedate rule (root:polkitd 0640, the
  user's, `set-timezone` its only action), the marker (the user's), the
  zone still Raspberry Pi OS's, no `rpi-connect*` package, file or unit,
  and the reboot fallback as above. Against the dev Pi, a file both
  should have that the image has and the Pi lacks (the timedate rule,
  until the next `deploy.sh`) is a warning, not a failure: the image is
  right and the Pi is behind. `rpi-connect-lite` on the Pi only is
  explained.
- **setup-calls**: the dev Pi's and the image's calls gain exactly one,
  the timedate rule's install (dev Pi 51, image 44).

### Tests

- couchmix-system's `test_timezone` (16): tzdata's zones as the picker
  lists them (against Debian's own tables where there are some), a zone
  this console has (paths, rate-limit JSON and HTML refused), the look-up
  against a server on localhost (one GET, those headers only; a
  certificate nobody signed refused before anything is asked), and the
  flow against a pretend timedated: looked up once online, never without
  the marker, 60/300/1800/3600 s between failed looks, timedated saying
  no, the household's choice, a choice made while a look is out. Then
  over the socket.
- The launcher's `test_console_timezone` (14), and `test_timezone_ui`
  (2, headless): the setup from a console from the image, Wi-Fi joined at
  step 2, the zone looked up from a stand-in on localhost then and said
  under step 4's buttons; Settings > Time zone, the regions, the cities,
  Tokyo chosen and the clock in Tokyo's time at once. Eight sections still
  fit; everything readable in both modes.
- `image/tests` (25): the rule names one action, only the image writes
  the marker and nothing in the steps sets a zone, the purge's guard, and
  the reboot fallback's dry run setup.sh's alone.
- `test-firstboot.sh`, on the image itself: the marker after both boots;
  `couchmix` sets the zone through the real timedated with no seat
  session (systemd 257 lists the user manager as a session of class
  manager, with no seat) and pkcheck refuses it the time, NTP and the RTC;
  the image's couchmix-system says never chosen, lists tzdata's zones and
  takes a choice, after which the marker is gone. The look-up itself
  isn't run there (NetworkManager is masked). In a container of its own,
  the launcher crash-looping (no display): with the dev Pi's dry-run file
  `couchmix-reboot@` only logs, and without it, as the image is, it
  reboots the console and the container stops. polkit lets a Pi's
  autologin session reboot; the container has no seat, so a rule there
  stands in for it. timedated runs without `CAP_SYS_TIME` in these
  containers: setting a zone also tells the kernel its offset, which here
  is the Docker VM's.

### Results

- **The image,** built from `8e684ab` in 415 s with the base downloaded
  (xz took 240 s of it this time, 147 s before):
  `couchmix-20261008-8e684ab46c59.img.xz`, 678,312,484 bytes (raw
  4,030,726,144, 20 MiB less without `rpi-connect-lite`), sha256
  `691323f9e8e124ae0f90f91ad1fd6550125d0b11007f0e605f537077a5219bc1`.
- **`check-rootfs.sh`,** against the dev Pi read over ssh under the claim
  (`repo-overview-648ee9/m20-tz-check`, released after): 162 checks, 160
  pass, none fail, two warnings: GTK 3, libnotify and iperf3's libraries
  on the Pi only, as before, and the timedate rule not on the Pi yet. Of
  the 107 packages on the Pi only, 87 are explained, `rpi-connect-lite`
  now among them; none in the image only. The code is git's 383 files at
  `8e684ab`.
- **`test-firstboot.sh`:** 83 checks, all pass: the two boots (23, three
  new: the marker after each, the zone still London), the time zone (7),
  developer mode (45, as before, setup.sh's run included), Imager 1's
  `firstrun.sh` (5), and the reboot fallback (3: the stand-in rule in,
  "would reboot" under the dry-run file with the container still up,
  "rebooting" without it and the container stopped).
- **The dev Pi** wasn't deployed to: it gets the timedate rule from the
  next `deploy.sh` (setup.sh's one new call). Its zone, network,
  pairings, profile, SSH and sudo weren't touched, and it wasn't
  rebooted.

| Suite | Where | Result |
|---|---|---|
| `image/tests` | Mac | 25 |
| `image/check/setup-calls.sh` | trixie in Docker | as written down: dev Pi 51, image 44 (one new each, the timedate rule) |
| couchmix-system | Mac | 295, 21 skipped (16 new: `test_timezone`) |
| Developer mode end to end (`system/sim/devmode/run.py`) | Docker | 69 |
| The Wi-Fi country's helper (`system/sim/wificountry`) | Docker | 11 |
| Launcher logic | Mac | 556 (14 new: `test_console_timezone`) |
| Launcher headless | m5-sim | 45, 12, 15, 4, 8, 5, 11, and 2 (`test_timezone_ui`); library 12; `test_power_real` 2 |

`test_system_ui`'s comparison with the Settings mockup leaves out the
sections from Network down, as before, now to 1010 px: an eighth section
ends at 998.

## Decisions built in (2026-10-08)

The review of the build above found six things to fix, all fixed in
`73faf9b`:

- **The look-up's service.** ipapi.co's keyless tier is a trial that its
  own pricing page says is "not meant for use in production or
  deployments". The look-up now goes to GeoJS
  (`https://get.geojs.io/v1/ip/geo.json`): free, no key, HTTPS only. Its
  terms ask only that nobody makes excessive requests, and its privacy
  policy says it keeps no access logs. It answers with JSON about the
  address; only `timezone` is read, and nothing else of it is logged.
  The request has no User-Agent now, so nothing says a Couchmix console is
  asking: Host, Accept, Accept-Encoding (http.client's `identity`) and
  Connection. GeoJS is still one person's free service, run "as is": a
  release could point `LOOKUP_URL` (or `--time-zone-url`) at an endpoint
  the project runs instead.
- **Not for ever.** 8 requests at most (after 1, 5 and 30 minutes, then
  hourly: about 5 hours online), then never again, and Settings says to
  choose it there. The failures are kept in the marker (JSON in place of
  customize.sh's line), so a restart neither hurries the next look nor
  starts the count again. An answer timedated refused is kept there too,
  and only the setting is tried again, online or not: no second request.
- **Only the picker's zones.** An answer counts only if it's in
  `zone.tab`. Trixie's tzdata has `localtime` (a link to
  `/etc/localtime`, which, set, would point at itself), `Factory`,
  `posixrules` and `UTC`, and the old check took them all. `zone_ok`
  also refuses a link out of zoneinfo.
- **The setup's last step** said "until the console is online" when it
  was online and the first look had failed. Now it says the console
  couldn't look it up yet and tries again later, or, once it has given
  up, to choose it in Settings. "Online" there and in Settings' note is
  connectivity full, which is when couchmix-system looks it up (Ethernet
  with no way out isn't).
- **How it was set survives a restart**, in `~/couchmix/time-zone.json`
  (`{"how", "zone"}`), and is said only while that zone is still the one
  in use. The dev Pi has none and Settings says nothing there, as before.
- **The sim's screens run and `pi_shots.py`** counted Settings' sections
  by presses and stopped one short of About and Power, so the Restart
  dialog was never shot and the screens run failed. Both go through Time
  zone now: the sim checks the focus on Time zone and Power by its log and
  shoots `31-settings-timezone`, which `compare.py` lays out;
  `pi_shots.py` goes up five to Controllers and notes it when the Restart
  dialog doesn't open.

### Results

- couchmix-system: 302, 21 skipped (7 new in `test_timezone`). Launcher
  logic: 558 (`test_console_timezone` 16). Each fix's test fails on the
  code before it.
- Launcher headless (m5-sim): 45, 12, 15, 4, 8, 5, 11 and 2; library 12;
  `test_power_real` 2. The sim's screens run passes again, with the two
  new section checks.
- `image/tests` 25; `setup-calls.sh` as written down (dev Pi 51, image
  44).
- **The image,** built from `73faf9b` in 227 s (the base cached):
  `couchmix-20261008-73faf9bffd96.img.xz`, 677,810,836 bytes (raw
  4,030,726,144), sha256
  `13f009c927bf5aba5f80ec1b70bd9257d3411b899835bcd9d6a39610805fd5a1`.
- **`check-rootfs.sh`** against the dev Pi after its deploy: 161 checks,
  160 pass, none fail, one warning (GTK 3, libnotify and iperf3's
  libraries on the Pi only, as before). The timedate rule is on the Pi
  now. Without the Pi: 158, all pass.
- **`test-firstboot.sh`:** 85 checks, all pass. Two are new:
  `time-zone.json` is the user's after the choice, and couchmix-system,
  started again, still says the zone was chosen.
- **The dev Pi** was deployed with `73faf9b` under the claim
  (`repo-overview-648ee9/m20-tz-fixes`, released after), and setup.sh put
  in the timedate rule, its one new call. The zone is still
  America/Los_Angeles; couchmix-system says it was never looked up
  (`auto` false: no marker, no `time-zone.json`) and made no request.
  Settings > Time zone shows "Los Angeles  United States" with no note,
  looked at with a uinput pad and nothing chosen. Sudo, sudoers, sshd's
  config, the authorized keys, the Wi-Fi, the pairing, the profiles and
  the en_GB locale are as they were, and the reboot fallback's dry-run
  file is still there (setup.sh touched it). It wasn't rebooted.
