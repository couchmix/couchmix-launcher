# Milestone 001 spike

Throwaway code for [MILESTONE_001](../docs/MILESTONE_001.md): the Pi display
model, a stand-in launcher, a supervisor, a patched runner, and test carts.
What survives is the measurements, the decisions, the carts, and the Pi config.

## Layout

| Path | What |
|---|---|
| (runner) | Not in this tree: the `couchmix` branch of [criccomini/wasmcart-native](https://github.com/criccomini/wasmcart-native/tree/couchmix), pinned in `pi/setup.sh` and `sim/Dockerfile` (milestone 009 pins `couchmix-v4`, which `couchmix` is fast-forwarded to once Couchmix passes on it). It is upstream plus our open PRs (EGL crash, lifecycle, native Wayland GL, KMSDRM GL) plus Couchmix's hooks: heartbeat fd, SIGUSR1/SIGUSR2 suspend, resume input guard, audio fades, Home kept from the cart. It plays ABI 4 carts only, and refuses v1-v3 at load. |
| `supervisor/couchmix_supervisor.py` | Launches games in systemd scopes, runs the heartbeat watchdog, pauses (SIGSTOP or cooperative), switches focus with `wlrctl`, rejects bad carts, logs everything to `events.jsonl`. |
| `launcher/couchmix_launcher.py` | The pygame stand-in launcher, now the fallback for the Qt one in the repo's `launcher/`. |
| `bt/couchmix_bt.py` | Milestone 002's Bluetooth manager (`couchmix-bt` user service): pairs the first gamepad discovery finds, forgets pads, and passes BlueZ's authorization requests on as prompts. Own socket, same JSON-lines style as the supervisor. |
| `bench/couchmix_bench.py` | Runs the milestone checks, perf, and audio tests against a live supervisor, with an optional uinput virtual gamepad. |
| `carts/` | Test carts in Zig (`probe`, `hang`, `crash`, `memhog`); packed carts in `carts/out/`. |
| `pi/` | Pi setup, deploy, labwc config, systemd user units, the full run script, and the bare-KMS baseline. |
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
   Run it detached so a dropped SSH connection doesn't kill it:

   ```sh
   ssh pi@couchmix.local 'systemd-run --user --unit=couchmix-milestone --collect \
     -p StandardOutput=file:$HOME/couchmix/results/milestone.log bash couchmix-spike/pi/run-milestone.sh'
   pi/collect.sh pi@couchmix.local    # once milestone.log ends with "done"
   ```

   couchmix-system (`system/` at the repo root, which `pi/deploy.sh`
   copies too) picks the output mode: 1080p60 when the TV offers it. TVs
   often prefer 4K at 30 Hz.

The reboot fallback only logs while `~/.config/couchmix/reboot-dry-run` exists.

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

## Bluetooth manager

`bt/couchmix_bt.py` keeps a NoInputNoOutput agent registered as BlueZ's
default and the adapter pairable, and takes commands on
`$XDG_RUNTIME_DIR/couchmix-bt.sock`: `list`, `pair_start`, `scan`,
`pair_cancel`, `forget`, `answer` (for prompts), `auto_pair` and
`auto_pair_drop`. Its docstring has the full protocol. Everything it sees,
including every RSSI reading during a pairing or scan session, goes to
`bt-events.jsonl` in the results directory.

It also pairs a pad in pairing mode by itself, the way a Switch does. While
the supervisor is idle it runs discovery in bursts (5 s, then 10 s off),
pairs a gamepad nobody has paired that's at -70 dBm or stronger, and keeps
it only if A is pressed on it within 30 s (it hears presses from
couchmix-input); otherwise it removes it and leaves it alone for 10
minutes. `--no-auto-pair` starts with that off, and
`--send '{"cmd": "auto_pair", "on": true}'` turns it on or off while it runs.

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

On the Mac, `--backend fake` needs only Python: a pretend adapter with one
paired pad, where every pair or scan session finds a new gamepad after 2 s, and a
`fake` command puts pads in pairing mode (which the watch then finds) and
makes them drop, wake, unplug themselves or ask for authorization.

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
