# Couchmix console services

The supervisor launches a native ARM64 or AMD64 game from its installed folder in
a systemd scope using bubblewrap, seccomp, and a dedicated Wayland proxy. The
library manages public GitHub releases and developer builds. Input and
Bluetooth services route controllers and handle the Home button.
[Making games for Couchmix](../docs/DEVELOPING.md)

The supervisor's data directory defaults to `~/couchmix` and can be set
with `--home`. A local build at `dev/<slug>` has the ID `dev:<slug>`.
A GitHub installation lives under `github/<owner>/<repo>` and has the ID
`github:<owner>/<repo>`. Each profile's progress lives under
`saves/<profile>/dev/<slug>` or `saves/<profile>/github/<owner>/<repo>`.
Shared game downloads live under `data/` with the same source and game path.

Each game scope requests `TasksMax=15%` of the system-wide task limit.
Each thread in the game, bubblewrap, and their helper processes counts
toward it. To set an absolute limit, pass a positive integer with
`--tasks-max N`.

## Failure evidence

Launch replies and events include a `launch_id` and a source fingerprint. The
fingerprint covers the named Python files in `supervisor/`, `runner/`, and
`library/`, the native sources in `runner/`, and the optional developer crash tracer. The identity also records the shim path and digest. When no shim is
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
The `kill` event includes the thread sample in `diagnostics.threads`.
Its identity includes the launch, game ID, profile, wrapper PID, game PID, and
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
   ssh -t couchmix@couchmix.local 'echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/010-$USER-nopasswd'
   ```

3. From the Mac, in `console/`:

   ```sh
   pi/deploy.sh couchmix@couchmix.local
   ```

   That copies the repo's `launcher/` too, and setup installs it: the Pi
   boots straight into labwc and the Qt launcher. Reboot if setup says so.
4. Pair a Bluetooth controller: press the pad's pair button. The launcher's
   pairing screen opens by itself while no controller is connected.

The reboot fallback only logs while `~/.config/couchmix/reboot-dry-run`
exists: setup.sh makes it on the dev Pi. A console from the image has none,
so a launcher or supervisor that keeps failing reboots it; developer mode's
system access (from the card's `couchmix-system-dev`) puts the file there
while it's on.

Setup also trims the boot for a console: cloud-init off
after the Imager's first boot, the autologin no longer waits for idle jobs
or for NetworkManager, and `quiet` on the kernel command line. The
launcher's first frame comes about 8 s after the kernel starts.

## On a Radxa ROCK 5C

Couchmix supports the standard **Radxa ROCK 5C** (`RK3588S2`, Mali-G610 MC4 GPU,
2 GB – 32 GB RAM). The cost-down **ROCK 5C Lite** (`RK3582`) fuses off the Mali
GPU and has no hardware 3D acceleration; `pi/steps/devices.sh` and runner
diagnostics require `/dev/dri/renderD*` and reject GPU-less boards.

Hardware setup before booting a ROCK 5C:
- **External IPEX antenna (mandatory)**: ROCK 5C has no PCB trace antenna for
  its soldered AIC8800D80 Wi-Fi 6 / Bluetooth chip. Attach a 2.4/5 GHz IPEX
  antenna, or Wi-Fi scans and Bluetooth pairing (`-85 dBm` floor) will fail.
- **USB-C power**: Use a **fixed 5V / 3A–5A** USB-C supply (ROCK 5C does not
  negotiate higher PD voltages; never attach a dumb fixed 9V/12V adapter).
- **Cooling**: Attach a heatsink (and PWM fan on the 2-pin header for sustained
  3D play).

To provision a development ROCK 5C (or another of these boards):
1. Flash **Armbian Debian 13 (Trixie) Minimal** (`vendor` 6.1 LTS kernel) for
   the board (or build a ready-to-boot image with
   `image/build.sh --board rock5c`, or the board's own profile).
   Create your console user (`couchmix`) with SSH key access and passwordless sudo:

   ```sh
   ssh -t couchmix@<host> 'echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/010-$USER-nopasswd'
   ```

2. From the Mac, in `console/`:

   ```sh
   pi/deploy.sh couchmix@<host>
   ```

   `pi/setup.sh` finds the board, and with it the `armbian-rk3588` family,
   from `/etc/couchmix-release` or `/proc/device-tree/compatible`, enables
   `overlays=panthor-gpu` in `/boot/armbianEnv.txt`, ensures Mali-G610 CSF
   firmware (`mali_csffw.bin` from `armbian-firmware` or
   `firmware-misc-nonfree`) and upstream Debian Trixie Mesa (`panfrost` +
   `panvk`, without proprietary `libmali`), disables USB autosuspend for the
   ROCK 5C's AIC8800D80 wireless module, and sets up `labwc` and the Qt launcher. Reboot
   when `setup.sh` asks so the `panthor-gpu` overlay and kernel args take
   effect.
3. The supervisor automatically scales each game scope's `MemoryMax` from
   `/proc/meminfo` by reserving 512 MiB for the console and assigning the
   remaining whole MiB to the game. The limit includes the game's
   GPU buffers: the kernel charges them to the game's scope. The supervisor
   adds the GPU driver memory that the kernel does not charge (panthor's
   tiler heaps). `couchmix-lsto` uses
   standard Bluetooth Core Spec HCI opcodes (`0x0c36`/`0x0c37`) and works
   without vendor-specific HCI commands.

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
soak (`run` and `clean`) say who and what
and wait; `--no-wait` gives up
instead, with exit 75. They go ahead under your own claim when they know
your name: `--who "<who>"`, or `COUCHMIX_WHO` in their environment (on
the Pi's side of an ssh, for the soak; a
`systemd-run` unit doesn't get your shell's, so put `--who` on its command
line). `<who>` has to be yours alone: two agents under one name don't
wait for each other, and either one's release ends the claim for both.
`claim.sh` and the deploy scripts wait on the Mac, one short ssh call
every 15 s (`COUCHMIX_CLAIM_POLL`), so stopping them leaves nothing on the
Pi that would take it later. `system/pi/check_restart.py` (which restarts
the Pi) doesn't look at the claim: hold yours while you run it. `pi/claim.py` has the rest, and
`tests/test_pi_claim.py` tries it all against a fake ssh.

## Native diagnostics

The test projects in `carts/` exercise SDL2 input, sound and saves
(`probe`), GLES rendering (`hello-gl`), and SDL3 (`hello-sdl3`). Build them
with the ARM64 simulator from the repository root. The output is three
ordinary game folders, each containing `couchmix.json` and `bin/game`.

```sh
docker build --platform linux/arm64 -t couchmix-sim -f console/sim/Dockerfile console
mkdir -p "$HOME/couchmix-diagnostics"
docker run --rm --platform linux/arm64 --user "$(id -u):$(id -g)" \
  -v "$PWD/console/carts":/src:ro -v "$HOME/couchmix-diagnostics":/out \
  couchmix-sim make -C /src OUT=/out
```

For an interactive check, run `couchmix push ~/couchmix-diagnostics/probe --launch`
from a paired laptop. To run the soak, hold the console's claim and copy the
built fixtures and bench to the development console.

```sh
ssh couchmix@couchmix.local 'mkdir -p couchmix-console/carts/out'
rsync -a console/bench couchmix@couchmix.local:couchmix-console/
rsync -a ~/couchmix-diagnostics/ couchmix@couchmix.local:couchmix-console/carts/out/
ssh -t couchmix@couchmix.local 'python3 ~/couchmix-console/bench/soak.py run --who "<who>"'
```

The soak copies each selected build into its own Local Dev folder and calls
`dev_register`. Pass `--games probe,hello-gl,hello-sdl3` to exercise all
three. Afterward, `soak.py clean --who "<who>"` removes the marked copies.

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
network, and most of its packets wait out each burst.
There's no discovery around a connection: a gamepad that
BlueZ says is Connected or Paired ends a burst under way, and the next
waits while its driver sets it up and 15 s after (`--settle`), or until
it disconnects; bt-events logs each `hold` and each burst it holds back
(`bursts_held`). A pad that
fails is tried again a few seconds later, three times at most, and
doesn't end the session. A `pair_start` without `multi` pairs the first
gamepad and ends, for tools and tests.

A gamepad that's connected with no input device 12 s later (its driver's
probe failed, as hid-nintendo's did on a choked radio) is disconnected
once, so it reconnects and gets probed again; it's not done again to the
same pad for a minute, then two, four, up to 16. So is one with a motion
sensor that sends nothing at all in the 5 s after its input devices
appear (`silent_pad`, `--silent-wait`): the 8BitDo can come up like that after
a pairing, while a still pad's sensor reports nonstop.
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
