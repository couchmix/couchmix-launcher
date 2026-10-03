# Milestone 001 spike

Throwaway code for [MILESTONE_001](../docs/MILESTONE_001.md): the Pi display
model, a stand-in launcher, a supervisor, a patched runner, and test carts.
What survives is the measurements, the decisions, the carts, and the Pi config.

## Layout

| Path | What |
|---|---|
| (runner) | Not in this tree: the `couchmix` branch of [criccomini/wasmcart-native](https://github.com/criccomini/wasmcart-native/tree/couchmix), pinned in `pi/setup.sh` and `sim/Dockerfile`. It is upstream plus our open PRs (EGL crash, lifecycle, native Wayland GL, KMSDRM GL) plus Couchmix's hooks: heartbeat fd, SIGUSR1/SIGUSR2 suspend, resume input guard, audio fades. It stays on the pre-ABI-v4 base until v4 carts exist. |
| `supervisor/couchmix_supervisor.py` | Launches games in systemd scopes, runs the heartbeat watchdog, pauses (SIGSTOP or cooperative), switches focus with `wlrctl`, rejects bad carts, logs everything to `events.jsonl`. |
| `launcher/couchmix_launcher.py` | pygame launcher: cart list, Home menu, catches Home while the game has focus. |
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

   Reboot if setup says so. The Pi boots straight into labwc and the launcher.
4. Pair a Bluetooth controller (`bluetoothctl`, then press the pad's pair button).
5. Run everything (about 15 minutes; the console blanks for the KMS baseline).
   Run it detached so a dropped SSH connection doesn't kill it:

   ```sh
   ssh pi@couchmix.local 'systemd-run --user --unit=couchmix-milestone --collect \
     -p StandardOutput=file:$HOME/couchmix/results/milestone.log bash couchmix-spike/pi/run-milestone.sh'
   pi/collect.sh pi@couchmix.local    # once milestone.log ends with "done"
   ```

   The labwc session sets 1080p60 (`COUCHMIX_OUTPUT_MODE` in
   `pi/labwc/environment`); TVs often prefer 4K at 30 Hz.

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

## Rebuilding the carts

Needs Zig 0.16:

```sh
cd carts && zig build --release
npx wasmcart pack --wasm zig-out/bin/probe.wasm --name probe --version 0.1.0 --output out/probe.wasc
npx wasmcart pack --wasm zig-out/bin/probe.wasm --name probe4 --version 0.1.0 --players 4 --output out/probe4.wasc
```
