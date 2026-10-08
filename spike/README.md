# Milestone 001 spike

Throwaway code for [MILESTONE_001](../docs/MILESTONE_001.md): the Pi display
model, a stand-in launcher, a supervisor, a patched runner, and test carts.
What survives is the measurements, the decisions, the carts, and the Pi config.

## Layout

| Path | What |
|---|---|
| (runner) | Not in this tree: the `couchmix` branch of [criccomini/wasmcart-native](https://github.com/criccomini/wasmcart-native/tree/couchmix), pinned in `pi/setup.sh` and `sim/Dockerfile`: upstream's `main` at `afce86b` with our commits replayed on it, no merges (the merge-based branch before it is kept as `couchmix-pre-rebase`). It is upstream plus our open PRs (EGL crash, lifecycle, native Wayland GL, KMSDRM GL) plus Couchmix's hooks: heartbeat fd, SIGUSR1/SIGUSR2 suspend, resume input guard, audio fades, Home kept from the cart. It plays ABI 4 carts only, and refuses v1-v3 at load. |
| `supervisor/couchmix_supervisor.py` | Launches games in systemd scopes, runs the heartbeat watchdog, pauses (SIGSTOP or cooperative), switches focus with `wlrctl`, rejects bad carts, logs everything to `events.jsonl`. |
| `launcher/couchmix_launcher.py` | The pygame stand-in launcher, now the fallback for the Qt one in the repo's `launcher/`. |
| `bt/couchmix_bt.py` | Milestone 002's Bluetooth manager (`couchmix-bt` user service): pairs every gamepad in pairing mode while the launcher's pairing screen is open (milestone 012), forgets pads, and passes BlueZ's authorization requests on as prompts. Own socket, same JSON-lines style as the supervisor. |
| `bench/couchmix_bench.py` | Runs the milestone checks, perf, and audio tests against a live supervisor, with an optional uinput virtual gamepad. |
| `bench/soak.py` | Milestone 010's soak: hours of play and kills against the live console, sampled every minute, and its summary (below). |
| `bench/task_count.py` | Milestone 011's TasksMax check: `measure` plays each v4 cart through launch, play, Home, Restart and Quit and samples the runner's threads and its scope's `pids.peak` every 5 ms; `limit --tasks-max N` launches one cart through a second supervisor at a low limit and says how it ended. |
| `bench/boot_time.py` | Milestone 011's boot profile: `profile`, run on the Pi after a boot, lists when each stage was reached (systemd's units, the autologin, labwc, each couchmix service, the launcher's first frame), from the kernel's start, and the time before it when the restart was pressed with `system/pi/check_restart.py press`. |
| `carts/` | Test carts in Zig (`probe`, `hang`, `crash`, `memhog`); packed carts in `carts/out/`. |
| `pi/` | Pi setup (its steps in `pi/steps/`, which the SD card image, `../image/`, runs too), deploy, the claim that keeps sessions from running on the Pi at once (`claim.sh`), labwc config, systemd user units, the full run script, and the bare-KMS baseline. |
| `sim/` | Docker images that stand in for the Pi: headless labwc, software GL, and optionally systemd. |

## On a Pi 5

1. Flash 64-bit Raspberry Pi OS Lite with Raspberry Pi Imager (under
   "Raspberry Pi OS (other)"). Set the hostname, user, Wi-Fi, and SSH key in
   Imager's settings. Ethernet is better than Wi-Fi for measurements.
2. Boot it on the TV with a controller attached. On Trixie, Imager doesn't
   give the user passwordless sudo, which setup and the KMS baseline need;
   for a dedicated test Pi:

   ```sh
   ssh -t pi@couchmix.local 'echo "$USER ALL=(ALL) NOPASSWD: ALL" | sudo tee /etc/sudoers.d/010-$USER-nopasswd'
   ```

3. From the Mac, in `spike/`:

   ```sh
   pi/deploy.sh pi@couchmix.local
   ```

   That copies the repo's `launcher/` too, and setup installs it: the Pi
   boots straight into labwc and the Qt launcher. Reboot if setup says so.
   The stand-in (`launcher/couchmix_launcher.py`) is the fallback:
   `bash ~/couchmix-launcher/install-pi.sh --standin` on the Pi.
4. Pair a Bluetooth controller (`bluetoothctl`, then press the pad's pair button).
5. Run everything (about 15 minutes; the console blanks for the KMS baseline).
   Claim the Pi first (Sharing the Pi, below), and run it detached so a
   dropped SSH connection doesn't kill it. A detached run doesn't see your
   shell's `COUCHMIX_WHO`, so give it `--who`, or it waits for your own
   claim to run out:

   ```sh
   pi/claim.sh pi@couchmix.local "<who>" "milestone 001 run" 30
   ssh pi@couchmix.local 'systemd-run --user --unit=couchmix-milestone --collect \
     -p StandardOutput=file:$HOME/couchmix/results/milestone.log \
     bash couchmix-spike/pi/run-milestone.sh --who "<who>"'
   pi/collect.sh pi@couchmix.local    # once milestone.log ends with "done"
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
launcher's first frame comes about 8 s after the kernel starts. To see
where a boot's time went:

```sh
ssh pi@couchmix.local python3 couchmix-spike/bench/boot_time.py profile
```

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
bench, the soak (`run` and `clean`), the cart sweep and
`pi/run-milestone.sh` say who and what and wait; `--no-wait` gives up
instead, with exit 75. They go ahead under your own claim when they know
your name: `--who "<who>"`, or `COUCHMIX_WHO` in their environment (on
the Pi's side of an ssh, for the bench, the soak and the sweep; a
`systemd-run` unit doesn't get your shell's, so put `--who` on its command
line). `<who>` has to be yours alone: two agents under one name don't
wait for each other, and either one's release ends the claim for both.
`claim.sh` and the deploy scripts wait on the Mac, one short ssh call
every 15 s (`COUCHMIX_CLAIM_POLL`), so stopping them leaves nothing on the
Pi that would take it later. `task_count.py`, `pi_shots.py` and
`system/pi/check_restart.py` (which restarts the Pi) don't look at the
claim: hold yours while you run them. `pi/claim.py` has the rest, and
`tests/test_pi_claim.py` tries it all against a fake ssh.

## In Docker (no Pi)

```sh
docker build -t couchmix-sim -f sim/Dockerfile .
docker run --rm -u root --privileged -v /dev:/dev --memory=1536m --memory-swap=1536m \
  -v "$PWD":/spike couchmix-sim sh /spike/sim/run-checks.sh

docker build -t couchmix-sim-systemd -f sim/Dockerfile.systemd .
docker run -d --name cm-sd --privileged --cgroupns=private -v /dev:/dev \
  -v "$PWD":/spike couchmix-sim-systemd
docker exec cm-sd /spike/sim/systemd-run-checks.sh
```

The supervisor tests that need real scopes (TasksMax, milestone 011) run
in the systemd image with `tests/run-scope-tests.sh`, and so do
`test_boot`'s, which run setup.sh's boot changes on a fake root and try
getty's restarts.

The sim checks behavior, not performance: it renders in software.

## Sweeping carts

`bench/cart_sweep.py` puts each cart in `bench/carts.json` through the
console as a player would: added to the library by its URL (so the download
and the validator run), launched, then its first frame, fps, memory, sound,
a pad press showing on screen, Home and Resume, and the save on Quit. Carts
the list expects refused must be refused with a sentence. In the sim, with
the network for the downloads and `/dev` for the pad:

```sh
docker run --rm -u root --privileged -v /dev:/dev --memory=2g --memory-swap=2g \
  -v "$PWD":/spike -v "$PWD/../launcher":/launcher -e COUCHMIX_LAUNCHER=/launcher \
  m5-sim sh /spike/sim/run-checks.sh sweep --pad uinput
```

`run-checks.sh sweep` sends the games' sound to a file through SDL's disk
driver, which the sweep reads. On the Pi, with the console up:

```sh
python3 couchmix-spike/bench/cart_sweep.py --pad uinput --sound pipewire
```

`--sound pipewire` records the HDMI sink's monitor (not tried on the Pi
yet). `--only a,b` sweeps some of the list; `--source file` pushes the
carts as dev carts instead of adding them by URL. The table is in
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
`~/couchmix/soak-cache`; fill that once, while the Pi has the network
(about 40 MB):

```sh
python3 couchmix-spike/bench/soak.py fetch
```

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
  python3 couchmix-spike/bench/soak.py run --hours 8 --seed 1 --kill-until 0.5'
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
python3 couchmix-spike/bench/soak.py summarize ~/couchmix/results/soak-<time>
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
failure's snapshot (the first 100); the installed carts take about 35 MB in
`~/couchmix/library`, besides the cache. The services' own logs stay inside
milestone 007's 230 MB, which the summary checks. `--scale 12` makes the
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
  -v "$PWD":/spike -v "$PWD/../launcher":/launcher -v "$PWD/../system":/system m5-sim-systemd
docker exec -e COUCHMIX_LAUNCHER=/launcher -e COUCHMIX_SYSTEM=/system cm-sd \
  sh /spike/sim/systemd-run-checks.sh soak --hours 0.34 --scale 12 --play 10,40 --plant-leak 1
```

## Bluetooth manager

`bt/couchmix_bt.py` keeps a NoInputNoOutput agent registered as BlueZ's
default and the adapter pairable, and takes commands on
`$XDG_RUNTIME_DIR/couchmix-bt.sock`: `list`, `pair_start`, `scan`,
`pair_cancel`, `forget` and `answer` (for prompts). Its docstring has the
full protocol. Everything it sees, including every RSSI reading during a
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
bt=couchmix-spike/bt/couchmix_bt.py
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

Needs Zig 0.16, and wasmcart 0.31 or later to pack (it writes `"abi": 4`):

```sh
cd carts && zig build --release
npx wasmcart pack --wasm zig-out/bin/probe.wasm --name probe --version 0.1.0 --output out/probe.wasc
npx wasmcart pack --wasm zig-out/bin/probe.wasm --name probe4 --version 0.1.0 --players 4 --output out/probe4.wasc
```

`hang`, `crash` and `memhog` pack like `probe`. `src/wasmcart.zig` and
`src/wasmcart_gl.zig` are [wasmcart-zig](https://github.com/wasmcart/wasmcart-zig)'s
ABI v4 bindings (`999e45d`), and `out/hello_gl.wasc` is that commit's
`examples/hello_gl`, packed the same way.

`carts/thirdparty/` isn't committed: put `blocks4-wat.wasc` and `apitest.wasc`
there for the sim (`pi/setup.sh` has where it fetches them from on the Pi).
