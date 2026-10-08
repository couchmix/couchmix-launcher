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

- **Developer mode is a path to root from the console's user.** Anything
  running as that user can start the helper through polkit, as the
  launcher does, and get sudo; the code on the TV keeps out the network,
  not code already running on the console.
- **Enrolling is plain JSON on the home network:** someone who can
  intercept traffic there during the 5 minutes could swap in their key.
- **setup.sh on a console from the image** (`deploy.sh` to one in
  developer mode) marks it a dev console, for good, until
  `/etc/couchmix/devmode-setup-sh` is removed by hand. That's the rule
  that keeps the dev Pi's SSH and sudo; it's also a one-way door.
- **Whether the Pi's Wi-Fi hears access points' countries in the world
  domain** on a fresh card is for the hardware test.
- **Timezone and locale** are Raspberry Pi OS's, Europe/London and en_GB;
  nothing sets the household's yet.
- **Every console is `couchmix.local`**; avahi makes a second
  `couchmix-2.local`.
- **`rpi-connect-lite`** comes with the base, not signed in or enabled;
  it could go.
- **The dev Pi has packages the image doesn't:** GTK 3 and libnotify, by
  hand, what they pulled in, and iperf3's libraries (the warning).
- **The hardware boot test** waits for a spare card.
