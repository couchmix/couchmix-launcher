# Couchmix Launcher console services and console tooling

This directory holds Couchmix Launcher's supervisor, sandboxed runner, library, input and
Bluetooth services, device setup (`pi/`, supporting both Raspberry Pi 5 and Radxa ROCK 5C), and test infrastructure. See the [repository overview](../README.md) for the
Launcher, Engine, and Studio product boundaries.

## Layout

| Path | What |
|---|---|
| `library/` | Cartridge validation (`validate.py`), resumable HTTP/HTTPS download & unpacking (`fetch.py`), URL normalization (`urls.py`), durable library/profile store (`store.py`), dev-cart staging & retirement (`dev_install.py`, `dev_retirement.py`), and catalog/storefront/streaming integrations (`itch.py`, `gog.py`, `homebrew_hub.py`, `tic80_surf.py`, `portmaster.py`, `lan_drop.py`, `moonlight.py`, `retroachievements.py`). |
| `runner/` | The sandboxed runner: executes native `couchmix-1` carts and the built-in runtime adapters (`runtimes/adapters.list`: `couchmix-libretro`, `couchmix-tic80`, `couchmix-love`, `couchmix-web`, `couchmix-godot`, `couchmix-ruffle`, `couchmix-portmaster`, `couchmix-moonlight`) in a bubblewrap jail. Includes `manifest.py` (manifest & ELF checks), `jail.py` (bwrap command & seccomp filter), `network*.py` (per-launch `pasta` namespace, managed DNS, nftables endpoint policy, and Moonlight `lan_stream` firewall), `wayland.py` (Wayland security-context socket), `saves.py` (save watcher), `diagnostics.py` (thread sampler), `pack.py` (`.cmx` packer), `run.py` (`couchmix-run`), and `shim.c` / `shim_pulse.c` (`couchmix-shim.so`: heartbeat, pause, audio fade, fullscreen). |
| `supervisor/couchmix_supervisor.py` | Launches games in systemd scopes (with dynamic `MemoryMax` scaled across 2 GB – 32 GB RAM boards), runs the launch watchdog and DRM display-loss auto-pause (`--drm`, `--display-loss-pause`), pauses (`SIGSTOP` or cooperative with `SIGSTOP` fallback), coordinates per-launch networking, Moonlight PC wake/pairing, and RetroAchievements sessions, switches focus with `wlrctl`, rejects bad carts, and logs everything to `events.jsonl`. |
| `input/` | `couchmix_input.py`: virtual gamepad slot router (`uinput`), Guide/Home chord detection, rumble forwarding, and mid-game pad-loss detection (`pads_ready`, `pad_lost`). |
| `bt/couchmix_bt.py` | Milestone 002's Bluetooth manager (`couchmix-bt` user service): pairs every gamepad in pairing mode while the launcher's pairing screen is open (milestone 012), forgets pads, and passes BlueZ's authorization requests on as prompts. Own socket, same JSON-lines style as the supervisor. Honors `COUCHMIX_BT_ADAPTER` when `--adapter` isn't passed. |
| `bench/couchmix_bench.py` | Runs the milestone checks, perf, and audio tests against a live supervisor, with an optional uinput virtual gamepad. |
| `bench/sbc_bench.py` | Cross-SBC engine benchmark and comparison harness (`SBC_BENCH.md`, `ROCK5C_BENCHMARK.md`) for evaluating Godot and Defold cartridges across Raspberry Pi 5 and Radxa ROCK 5C. |
| `bench/soak.py` | Milestone 010's soak: hours of play and kills against the live console, sampled every minute, and its summary (below). |
| `carts/` | Test carts in C (`probe`, `hang`, `crash`, `memhog`, `hello_gl`, `hello_sdl3`, `static`), packed carts in `carts/out/`, plus engine qualification and benchmark builders (`carts/godot/`, `carts/godot_bench/`, `carts/defold_bench/`). |
| `pi/` | Console setup for Raspberry Pi 5 and Radxa ROCK 5C (its steps in `pi/steps/`, which the SD card image, `../image/`, runs too; paths stay `pi/` per `CLAUDE.md`), deploy, the claim that keeps sessions from running on a shared console at once (`claim.sh`), labwc config, and systemd user units. |
| `sim/` | Docker images that stand in for the console: headless labwc, software GL, the runner's jail and the couchmix-1 runtime (`PKGS_RUNTIME`, from `pi/steps/packages.sh`), and optionally systemd. |
| `tests/` | Unit and integration suites for `library/`, `supervisor/`, `runner/`, `pi/`, and `bench/` (`run-library-tests.sh`, `run-scope-tests.sh`, `fake_library_supervisor.py`, `fake_bt.py`, `fault_server.py`, and `fixtures/`). |

## Failure evidence

Launch replies and events include a `launch_id` and a source fingerprint. The
fingerprint covers the named Python files in `supervisor/`, `runner/`, and
`library/`, the shim sources in `runner/`, and the preload shim binary that the
jail uses. The identity also records the shim path and digest. When no shim is
found, `launcher_shim_error` says so. The supervisor computes it once before
accepting launches.
The `game_pid` event and `status` response bind the game PID and process start
ticks to that launch, its wrapper PID, and its scope. Collectors use this
identity instead of searching for another process with the same executable.

One background worker samples the current game's threads every 250 ms. It
retains one bounded sample, including process start time, states, and wait
channels. Samples contain at most 64 threads. Truncation and unreadable threads
remain explicit. The worker never holds the supervisor lock.

Deadline kills use that cached sample. They never read proc files or wait for
sampling. A `tasks_max` kill sends SIGTERM first and has no deadline, so it
takes one bounded sample after the trigger and before the signal. The signal precedes diagnostic serialization and log submission.
The existing `kill` event retains `threads` and adds versioned `diagnostics`.
Its identity includes the launch, cart, profile, wrapper PID, game PID, and
scope. Observation, completion, and signal-request timestamps use monotonic
nanoseconds. `signal_ns` names the signal-request boundary, not kernel delivery.

Only a complete, verified sample observed less than one second ago has status
`ready`. A sample observed before such a trigger has status `cached`.
Stale, missing, truncated, unverified, and wrapper-only evidence remains marked.
Such evidence cannot establish a passing diagnostic capture. Sampling records
save-worker progress when that service provides a nonblocking snapshot.

## On a Pi 5

1. Flash 64-bit Raspberry Pi OS Lite with Raspberry Pi Imager (under
   "Raspberry Pi OS (other)"). Set the hostname, user, Wi-Fi, and SSH key in
   Imager's settings. Ethernet is better than Wi-Fi for measurements.
2. Boot it on the TV with a controller attached. On Trixie, Imager doesn't
   give the user passwordless sudo, which setup needs;
   for a dedicated test Pi:

   ```sh
   ssh -t pi@couchmix.local 'echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/010-$USER-nopasswd'
   ```

3. From the Mac, in `console/`:

   ```sh
   pi/deploy.sh pi@couchmix.local
   ```

   That copies the repo's `launcher/` too, and setup installs it: the Pi
   boots straight into labwc and the Qt launcher. Reboot if setup says so.
4. Pair a Bluetooth controller (`bluetoothctl`, then press the pad's pair button).
5. Run the bench (about 15 minutes).
   Claim the Pi first (Sharing the Pi, below), and run it detached so a
   dropped SSH connection doesn't kill it. A detached run doesn't see your
   shell's `COUCHMIX_WHO`, so give it `--who`, or it waits for your own
   claim to run out:

   ```sh
   pi/claim.sh pi@couchmix.local "<who>" "bench run" 30
   ssh pi@couchmix.local 'systemd-run --user --unit=couchmix-bench --collect \
     -p StandardOutput=file:$HOME/couchmix/results/bench.log \
     python3 couchmix-console/bench/couchmix_bench.py checks --who "<who>"'
   pi/claim.sh pi@couchmix.local release "<who>"
   ```

   couchmix-system (`system/` at the repo root, which `pi/deploy.sh`
   copies too) picks the output mode: 1080p60 when the TV offers it. TVs
   often prefer 4K at 30 Hz.

The reboot fallback only logs while `~/.config/couchmix/reboot-dry-run`
exists: setup.sh makes it on the dev Pi. A console from the image has none
(decided 2026-10-08), so a launcher or supervisor that keeps failing
reboots it; developer mode's extras put the file there while it's on.

Setup also trims the boot for a console (milestone 011): cloud-init off
after the Imager's first boot, the autologin no longer waits for idle jobs
or for NetworkManager, and `quiet` on the kernel command line. The
launcher's first frame comes about 8 s after the kernel starts.

## On a Radxa ROCK 5C

Couchmix supports the standard **Radxa ROCK 5C** (`RK3588S2`, Mali-G610 MC4 GPU,
2 GB – 32 GB RAM). The cost-down **ROCK 5C Lite** (`RK3582`) fuses off the Mali
GPU and has no hardware 3D acceleration; `pi/steps/devices.sh` and runner
diagnostics require `/dev/dri/renderD*` and reject GPU-less boards.

Hardware setup before booting:
- **External IPEX antenna (mandatory)**: ROCK 5C has no PCB trace antenna for
  its soldered AIC8800D80 Wi-Fi 6 / Bluetooth chip. Attach a 2.4/5 GHz IPEX
  antenna, or Wi-Fi scans and Bluetooth pairing (`-85 dBm` floor) will fail.
- **USB-C power**: Use a **fixed 5V / 3A–5A** USB-C supply (ROCK 5C does not
  negotiate higher PD voltages; never attach a dumb fixed 9V/12V adapter).
- **Cooling**: Attach a heatsink (and PWM fan on the 2-pin header for sustained
  3D play).

To provision a development ROCK 5C:
1. Flash **Armbian Debian 13 (Trixie) Minimal** (`vendor` 6.1 LTS kernel) for
   `rock-5c` (or build a ready-to-boot image with `image/build.sh --board rock5c`).
   Create your console user (`couchmix`) with SSH key access and passwordless sudo:

   ```sh
   ssh -t couchmix@<host> 'echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/010-$USER-nopasswd'
   ```

2. From the Mac, in `console/`:

   ```sh
   pi/deploy.sh couchmix@<host>
   ```

   `pi/setup.sh` detects `rock5c` via `/etc/couchmix-release` or
   `/proc/device-tree/compatible`, enables `overlays=panthor-gpu` in
   `/boot/armbianEnv.txt`, ensures Mali-G610 CSF firmware (`mali_csffw.bin`
   from `armbian-firmware` or `firmware-misc-nonfree`)
   and upstream Debian Trixie Mesa (`panfrost` + `panvk`, without proprietary
   `libmali`), disables USB autosuspend for the AIC8800D80 wireless module, and
   sets up `labwc` and the Qt launcher. Reboot when `setup.sh` asks so the
   `panthor-gpu` overlay and kernel args take effect.
3. The supervisor automatically scales each game scope's `MemoryMax` from
   `/proc/meminfo` (`~1.2 GiB` on 2 GB boards, `~3 GiB` on 4 GB boards,
   capped at `3.5 GiB` on 8 GB – 32 GB boards). The cap includes the game's
   GPU buffers: the kernel charges them to the game's scope. The supervisor
   adds the GPU driver memory that the kernel does not charge (panthor's
   tiler heaps). `couchmix-lsto` uses
   standard Bluetooth Core Spec HCI opcodes (`0x0c36`/`0x0c37`) and works
   without vendor-specific HCI commands. See
   [`bench/ROCK5C_BENCHMARK.md`](bench/ROCK5C_BENCHMARK.md) for Defold 1.14.1
   and Godot 4.7.2 hardware benchmark results on ROCK 5C vs. Raspberry Pi 5.

## Sharing the Pi

Several sessions, people's and Claude's, use the same Pi. Claim it before
you deploy to it or run tests on it, and release it after:

```sh
pi/claim.sh couchmix@couchmix.local "<who>" "<what>" <minutes>   # take it, or renew yours
pi/claim.sh couchmix@couchmix.local release "<who>"
pi/claim.sh couchmix@couchmix.local                              # who holds it
```

The claim is `~/couchmix/claim.json` on the Pi: who, what, and until when
(epoch seconds, by the Pi's clock). An expired claim counts as none. While
someone else holds one, `claim.sh`, the three deploy scripts
(`pi/deploy.sh`, `../launcher/deploy.sh`, `../system/deploy.sh`), the
bench, the soak (`run` and `clean`) and the cart sweep say who and what
and wait; `--no-wait` gives up
instead, with exit 75. They go ahead under your own claim when they know
your name: `--who "<who>"`, or `COUCHMIX_WHO` in their environment (on
the Pi's side of an ssh, for the bench, the soak and the sweep; a
`systemd-run` unit doesn't get your shell's, so put `--who` on its command
line). `<who>` has to be yours alone: two agents under one name don't
wait for each other, and either one's release ends the claim for both.
`claim.sh` and the deploy scripts wait on the Mac, one short ssh call
every 15 s (`COUCHMIX_CLAIM_POLL`), so stopping them leaves nothing on the
Pi that would take it later. `system/pi/check_restart.py` (which restarts
the Pi) doesn't look at the claim: hold yours while you run it. `pi/claim.py` has the rest, and
`tests/test_pi_claim.py` tries it all against a fake ssh.

## In Docker (no Pi)

The checks need the launcher, so they run in the launcher's images
(`m5-sim` and `m5-sim-systemd`, built on these; `../launcher/sim/Dockerfile`):

```sh
docker build -t couchmix-sim -f sim/Dockerfile .
docker tag couchmix-sim couchmix-sim:m021
docker build -t m5-sim -f ../launcher/sim/Dockerfile ../launcher
docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
  -v "$PWD":/console -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
  m5-sim sh /console/sim/run-checks.sh

docker build -t couchmix-sim-systemd -f sim/Dockerfile.systemd .
docker build -t m5-sim-systemd --build-arg BASE=couchmix-sim-systemd --build-arg RUN_AS=root \
  -f ../launcher/sim/Dockerfile ../launcher
docker run -d --name cm-sd --privileged --cgroupns=private -v /dev:/dev \
  -v "$PWD":/console -v "$PWD/../launcher":/launcher m5-sim-systemd
docker exec -e COUCHMIX_LAUNCHER=/launcher cm-sd /console/sim/systemd-run-checks.sh
```

The cart, bench cart, ports and Godot builders default to the
`couchmix-sim:m021` tag, hence the `docker tag`.

From `console/`, run `tests/run-library-tests.sh` for the offline library and integration
suites. It uses the `couchmix-sim` image and includes the catalog, storefront, LAN Drop,
Moonlight, RetroAchievements, and runtime adapter tests. To run a single suite, pass its
module name, for example `tests/run-library-tests.sh test_catalogs`.

The supervisor tests that need real scopes (TasksMax, milestone 011) run
in the systemd image with `tests/run-scope-tests.sh`, and so do
`test_boot`'s, which run setup.sh's boot changes on a fake root and try
getty's restarts.

The sim checks behavior, not performance: it renders in software.

## Sweeping carts

`bench/cart_sweep.py` puts each cart in `bench/carts.json` through the
console as a player would: added to the library by its URL (the sweep
serves the list's files on `127.0.0.1:8720`, so the download and the
validator run, with no network), launched, then its first frame, fps,
memory, sound, a pad press showing on screen, Home and Resume, and the save
on Quit. Carts the list expects refused must be refused with a sentence,
and the ones it expects to end (crash, hang, memhog) must end that way.

The list is the test carts in `carts/out`, the library tests' `savecart`,
the bench's cart, and three open games made from Debian's packages
(`bench/ports/README.md`): Chromium B.S.U., OpenTyrian and Neverball.
The ports aren't committed, so build them first, in the sim image (the
first build fetches the packages, about 60 MB):

```sh
docker run --rm -u root -v "$PWD/..":/repo couchmix-sim python3 /repo/console/bench/ports/build.py
```

A cart that isn't there fails the sweep with "build it with
bench/ports/build.py"; one that isn't the list's build (its sha256) gets a
note. Then, in the sim, with `/dev` for the pad:

```sh
docker run --rm -u root --privileged -v /dev:/dev --memory=2g --memory-swap=2g \
  -v "$PWD":/console -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
  m5-sim sh /console/sim/run-checks.sh sweep --pad uinput
```

Without a pad (`--pad none`, no input check) it needs no `/dev`, and the
games' jail needs only the security options instead of `--privileged`:

```sh
docker run --rm -u root --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
  --security-opt systempaths=unconfined --memory=1536m --memory-swap=1536m \
  -v "$PWD":/console -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
  m5-sim sh /console/sim/run-checks.sh sweep --pad none
```

`run-checks.sh sweep` runs the supervisor with SDL's disk audio driver
writing the games' sound to a file, which the sweep reads; Chromium
B.S.U. plays through OpenAL, which the disk driver doesn't hear.

On the Pi, with the console up: `pi/deploy.sh` leaves `carts/thirdparty/`
out, so copy the ports over yourself, then sweep there:

```sh
rsync -a carts/thirdparty/*.cmx couchmix@couchmix.local:couchmix-console/carts/thirdparty/  # from console/
python3 couchmix-console/bench/cart_sweep.py --pad uinput --sound pipewire                   # on the Pi
```

`--sound pipewire` records the HDMI sink's monitor (not tried on the Pi
yet). `--only a,b` sweeps some of the list; `--source file` pushes the
carts as dev carts instead of adding them by URL (the validator runs at
launch then); `--fresh` installs every cart again. The table is in
`<results>/sweep-<time>/summary.md`, with a screenshot of each cart.

## The soak

`bench/soak.py` plays the console for hours and watches what time does to
it (milestone 010): a game after another with a uinput pad, Home, Browse
library, Restart, Quit and Force quit, and on their own clocks a cart added
by URL, uninstalled and added again (~20 min), the pad unplugged and
plugged back (~10 min), the launcher SIGKILLed (~30 min) and the
supervisor (~90 min). Every 60 s it samples each service's memory, open
files and threads, the logs' size, free disk, temperature, frame drops,
saves, unit restarts and OOM kills. Its docstring has the details.

The carts come from a server the soak runs on `127.0.0.1:8710`, out of
`~/couchmix/soak-cache`, which it fills from `bench/carts.json`'s files as
it starts (`soak.py fetch` only fills it). It plays `probe`, `probe4` and
`savecart`, and churns `hello_gl`: carts that can't quit themselves under
its random presses, all committed, so it needs no network and no port
built (the comment over `DEFAULT_CARTS` says why the ports are left out).
`--carts a,b` plays others from the list (a port has to be built, and
on the Pi copied over, first). A cart whose file has changed since the
last run is copied and installed again.

Start it detached, so it outlives the ssh session, as a user service: it
needs the user manager's environment, and the kills need the units. The
pad needs `/dev/uinput`, which `pi/setup.sh` gives the `input` group. A
user service has the groups the user manager started with, not the ssh
login's, so check from there first (it prints nothing when the pad works):

```sh
ssh couchmix@couchmix.local 'systemd-run --user --wait --pipe --quiet \
  python3 -c "import evdev; evdev.UInput().close()"'
```

Then start it:

```sh
ssh couchmix@couchmix.local 'systemd-run --user --unit=soak --collect -p TimeoutStopSec=300 \
  python3 couchmix-console/bench/soak.py run --hours 8 --seed 1 --kill-until 0.5'
ssh couchmix@couchmix.local 'tail -f couchmix/results/soak-*/soak.log'
```

`systemctl --user stop soak` ends it early: it quits the game, unplugs
its pad, takes a last sample and writes the summary,
`~/couchmix/results/soak-<time>/soak.md` (also `samples.jsonl`,
`actions.jsonl`, `failures.jsonl` with a snapshot of every service per
failure, and `run.json`); `TimeoutStopSec` gives it the time, where
systemd's default 90 s could SIGKILL it halfway. If the soak itself
stalls for 5 minutes, it does the same and exits 3. To write the summary
again, or from a run that died:

```sh
python3 couchmix-console/bench/soak.py summarize ~/couchmix/results/soak-<time>
```

The soak's games stay in the library, under `127.0.0.1:8710` URLs, so a
later run reuses them; `soak.py clean` removes them (their saves stay).

The kills can't trip the reboot fallback: the units allow five starts a
minute, and the soak won't kill either more often than every 30 s.
Anything `couchmix-reboot@` writes to `results/reboot.log` during the run
is flagged all the same, as is a unit that hits its start limit.
`~/.config/couchmix/reboot-dry-run` keeps a real reboot from ending the
run; the soak says so at the start when it's missing.

A run's directory grows by about 0.5 MB an hour, plus up to 60 KB for each
failure's snapshot (the first 100); the installed carts take well under
1 MB in `~/couchmix/library`, besides the cache. The services' own logs
stay inside milestone 007's 230 MB, which the summary checks. `--scale 12` makes the
periodic actions twelve times as frequent, `--play 10,40` shortens the
games, `--plant-leak 1` also runs a process that grows 1 MB a minute, which
the summary must flag. A service's trend compares samples of one process
only, from halfway through its life (5 to 30 minutes in), so the kills
don't hide a leak. The Qt launcher takes about 20 minutes to settle after
a start in the sim, so in the half-hour lives the kills give it, settling
and a leak look the same: with more than one life, a service is judged on
its lives of 45 minutes or more, and one with none says so under "Not
judged". `--kill-until 0.5` stops the kills halfway, leaving the launcher
and the supervisor one long life each for the trends (`--scale 12` leaves
no life long enough). On the Pi the launcher settled over two hours of
play, in steps, so a 3-hour life still flagged it (MILESTONE_010, the run
on the Pi); `--kill-until 0.25` leaves it a longer one. In the systemd
sim, with `/dev` for the pad; one such container at a time, since every
privileged container on the Docker VM sees the pad's input device and its
presses:

```sh
docker run -d --name cm-sd --privileged --cgroupns=private -v /dev:/dev \
  -v "$PWD":/console -v "$PWD/../launcher":/launcher -v "$PWD/../system":/system m5-sim-systemd
docker exec -e COUCHMIX_LAUNCHER=/launcher -e COUCHMIX_SYSTEM=/system cm-sd \
  sh /console/sim/systemd-run-checks.sh soak --hours 0.34 --scale 12 --play 10,40 --plant-leak 1
```

## Bluetooth manager

`bt/couchmix_bt.py` keeps a NoInputNoOutput agent registered as BlueZ's
default and the adapter pairable, and takes commands on
`$XDG_RUNTIME_DIR/couchmix-bt.sock`: `status`, `list`, `pair_start`,
`scan`, `pair_cancel`, `pair_liven` (the pairing screen sends it when
someone wakes the console or plugs in a display: it brings a multi session
back to fast bursts and lets pads that failed try again), `forget` and
`answer` (for prompts). Its docstring has the full protocol. Everything it sees, including every RSSI reading during a
pairing or scan session, goes to `bt-events.jsonl` in the results directory.

Nothing scans unless someone asks. The launcher's pairing screen sends
`{"cmd": "pair_start", "multi": true}` when it opens: couchmix-bt runs
discovery in bursts and pairs, trusts and connects every gamepad in
pairing mode at -85 dBm or stronger, one at a time, until the screen sends
`pair_cancel` (or its connection drops). The bursts are 5 s every 15 s
for 2 minutes after the screen opens, a pad connects or a new one is
heard, and 1.5 s once a minute otherwise. They're for the Pi 5's Wi-Fi,
which shares the chip with Bluetooth: discovery nonstop took it off the
network, and most of its packets wait out each burst (milestone 012).
There's no discovery around a connection (milestone 013): a gamepad that
BlueZ says is Connected or Paired ends a burst under way, and the next
waits while its driver sets it up and 15 s after (`--settle`), or until
it disconnects; bt-events logs each `hold` and each burst it holds back
(`bursts_held`). A pad that
fails is tried again a few seconds later, three times at most, and
doesn't end the session. A `pair_start` without `multi` pairs the first
gamepad and ends, for tools and tests. Milestone 005's background watch, which paired pads
by itself and kept one only if A was pressed on it, is gone (milestone
012): it disturbed connected pads, and the pairing screen replaced it.

A gamepad that's connected with no input device 12 s later (its driver's
probe failed, as hid-nintendo's did on a choked radio) is disconnected
once, so it reconnects and gets probed again; it's not done again to the
same pad for a minute, then two, four, up to 16. So is one with a motion
sensor that sends nothing at all in the 5 s after its input devices
appear (`silent_pad`, `--silent-wait`): the 8BitDo came up like that after
a pairing (milestone 013), while a still pad's sensor reports nonstop.
couchmix-bt reads the pad's event nodes itself, read-only, for those
seconds. A pad without a motion sensor reports nothing while it lies
still, so it's never called silent. bt-events logs every checked
connection (`pad_setup`: when its input device came, and its first
event).

On the Pi it needs `python3-dbus-fast` and runs as `couchmix-bt.service`, part
of `couchmix.target`. To look around without changing anything (no pairing,
trusting, connecting or removing; the agent rejects every request):

```sh
bt=couchmix-console/bt/couchmix_bt.py
python3 $bt --read-only --results /tmp/bt &
python3 $bt --send '{"cmd": "status"}'
python3 $bt --send '{"cmd": "scan", "seconds": 20}' --follow 25
kill %1
```

A multi session lasts as long as the connection that started it, so from a
shell it runs for `--follow`'s seconds:
`python3 $bt --send '{"cmd": "pair_start", "multi": true}' --follow 60`.

On the Mac, `--backend fake` needs only Python: a pretend adapter with one
paired pad, where every pair or scan session finds a new gamepad after 2 s, and a
`fake` command puts pads in pairing mode (an open pairing screen finds them
at once) and makes them drop, wake, unplug themselves or ask for
authorization.

The tests run it against python-dbusmock's `bluez5` template on a private
system bus in Docker, extending the template at runtime with gamepads that
turn up during discovery, `Bonded`, Pair errors and calls into the agent:

```sh
bt/run-tests.sh
```

## Rebuilding the carts

The test carts are native programs in C, `carts/src/`, each with its
manifest in `carts/manifests/`. `carts/Makefile` builds each into a tree
and packs it with `dev/couchmix-pack` into `carts/out/<name>.cmx`, which is
committed. It runs in the sim image, which has the compiler and the
libraries, under its `couchmix-sim:m021` tag (see "In Docker (no Pi)");
from the repo:

```sh
docker run --rm -v "$PWD":/repo -w /repo/console/carts couchmix-sim:m021 make
```

- `probe` plays a 440 Hz tone, logs every button change on every pad
  (`probe: edge pad=0 frame=133 t=2948.8 buttons=0x0001 was=0x0000`, in
  which A is 0x0001), each pad arriving and leaving, and a line every
  60 frames, rumbles a pad while its A is held, and draws the buttons as
  lit cells and a moving bar. A pad's number is the order SDL opened it in,
  a new pad taking the lowest free one; the keyboard is pad 0 too. Frame N
  is the heartbeat's `F N`. As it quits it saves the frames it has drawn,
  over all its runs, to `probe.sav`, in savecart's format. `probe4` is the
  same program with `"players": 4`.
- `hang` plays 15 s or 900 frames, then spins on its main thread without
  presenting.
- `crash` dies of SIGSEGV on frame 10.
- `memhog` takes 16 MiB more a frame, and touches it, until it's killed.
- `hello_gl` draws a GL ES 2 triangle through `SDL_GL_SwapWindow`.
- `hello_sdl3` draws a moving bar and plays a quiet tone through SDL3.
- `static` is linked statically, so the validator refuses it
  (`static_binary`). It's packed with `--no-check-program`.
- `savecart`, the library tests' fixture, is packed into `tests/fixtures/`
  (whose README says what it saves).

`probe`, `hello_gl` and `hello_sdl3` take `--uncapped` (no vsync), which
the bench's perf passes. Each program's comment lists its log lines.

`carts/thirdparty/` isn't committed. `bench/ports/build.py` builds the cart
sweep's ports there (its docstring says how), `sim/run-checks.sh` copies
any `.cmx` in it along with `carts/out`'s, and `pi/deploy.sh` leaves it
out (see Sweeping carts).
