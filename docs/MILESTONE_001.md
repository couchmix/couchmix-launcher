# Milestone 001: Pi display and supervisor spike

Prove that the Pi 5 can switch between a running game and the launcher, and recover
from a misbehaving game, using the display model below. This is the riskiest part of
the [MVP](mvp.md). Spike code is throwaway; the output is measurements and decisions.

## Display model under test

- labwc, the Raspberry Pi OS default compositor, owns the display.
- The launcher and the runner (wasmcart-native) are separate fullscreen Wayland
  clients. labwc window rules make both fullscreen and undecorated.
- The runner uses `SDL_VIDEODRIVER=wayland`.
- The supervisor switches focus with the wlr-foreign-toplevel protocol (as `wlrctl`
  does).
- Gamepads are read with evdev in each process, not through Wayland. The launcher
  sees the Home button even while the game has focus.
- Opening Home: the supervisor sends the runner `SIGSTOP` and raises the launcher.
- Resuming: the supervisor raises the runner and sends `SIGCONT`.
- Each game runs in its own systemd scope with `MemoryMax` and `TasksMax`. The
  launcher and supervisor get a higher `CPUWeight`.

## Setup

- Raspberry Pi 5 with current 64-bit Raspberry Pi OS, labwc, and PipeWire.
- A 1080p TV over HDMI.
- One Bluetooth controller with a Home button and one wired controller.
- wasmcart-native built for aarch64.
- Test carts:
  - A 2D cart, e.g. blocks4-wat.
  - A GL cart, e.g. a Godot example or OpenArena.
  - A hang cart: renders normally, then spins forever in `wc_render()` after N
    seconds.
  - A memory cart: declares a large wasm memory maximum and grows until killed.

## Spike components

- **Stand-in launcher:** a minimal SDL2 app with a focusable menu (Resume, Quit to
  library) and a game list. It sets `SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1`;
  SDL ignores gamepad input from unfocused windows by default.
- **Supervisor:** starts and kills the runner and the launcher, switches focus,
  sends `SIGSTOP`/`SIGCONT`, runs the watchdog, and logs every termination reason.
- **Runner patch:** a small wasmcart-native fork that writes a heartbeat to an
  inherited file descriptor once per frame. This is the minimum needed to detect
  hangs.
- **systemd units:** the launcher and supervisor run as user services with
  `Restart=on-failure`. The supervisor launches each game with `systemd-run --scope`.

## Tasks

1. Boot into labwc with the stand-in launcher fullscreen and no desktop shell.
2. Launch a cart from the launcher in its own scope. Confirm the scope limits apply.
3. Press Home in game: stop the runner, raise the launcher. Resume: raise the runner,
   continue it.
4. Quit to library and force quit from the Home menu. Confirm the scope is gone and
   audio and rumble stop.
5. Detect the hang cart through a missed heartbeat. Kill it and return to the
   launcher with the reason shown. Confirm a stopped game is not treated as hung.
6. Run the memory cart. Confirm the kernel kills it at `MemoryMax`, the supervisor
   sees an out-of-memory kill, and the launcher stays responsive.
7. Kill the launcher and the supervisor in turn. Confirm systemd restarts them and
   the console ends up at the launcher.
8. Repeat the frame rate measurements with the runner on bare KMS
   (`SDL_VIDEODRIVER=kmsdrm`, no compositor) as the baseline.

## Questions to answer

- **Frame rate:** does labwc cost the 2D and GL carts anything measurable compared
  with bare KMS? Is the fullscreen runner scanned out directly?
- **Switch latency:** how long from pressing Home to the launcher being visible, and
  from Resume to the game drawing frames again?
- **Audio:** does stopping the runner cause pops, stutter, or errors in PipeWire?
  Does audio resume cleanly?
- **Stale input:** after `SIGCONT`, does the game act on the button presses made
  while the Home menu was open, or on the Home press itself? Evdev buffers events
  for a stopped reader, and an overflow causes a resync.
- **Unresponsive clients:** does labwc react to a stopped client that stops answering
  pings?
- **Background input:** does the launcher reliably receive the Home button from both
  controllers while the runner has focus?
- **Hang detection:** how quickly can a hang be detected without false positives
  during long loads or the first frames?

## Success criteria

- Frame rate under labwc is within 5% of bare KMS for both carts.
- Home to launcher and Resume to game each take under 200 ms.
- No audible glitch beyond the expected silence while paused.
- The game ignores input made while it was paused, with a mitigation if needed.
- The hang cart, the memory cart, and a killed launcher or supervisor all end at the
  launcher without a reboot or keyboard.

If labwc fails these, the fallbacks are a custom wlroots compositor or a layer-shell
overlay for the launcher. gamescope stays out until the Pi 5's Vulkan driver covers
what it needs.

## Out of scope

- The real launcher UI and its stack.
- The Mac flow.
- Bluetooth pairing UI. Pair the test controller with `bluetoothctl`.
- Saves, downloads, and cart validation.

## Deliverables

- Spike code in `spike/`.
- A results section in this doc with the measurements and answers above.
- Decisions that feed the architecture doc:
  - Whether labwc is the display model.
  - How the runner signals heartbeat, pause, and resume, and how it drops stale
    input: a fork, an upstream change, or a supervisor that owns input.
  - The watchdog deadline and the default memory and task limits.

## Results

Status: **the spike is built and passes in simulation; the Pi measurements are
still to run.** No Pi was available, so everything below comes from two Docker
stand-ins on Debian trixie arm64 (the base of current Raspberry Pi OS): labwc
on the headless wlroots backend with software GL, once with plain processes
and once with systemd as PID 1 running the real user units. That checks
behavior, focus, signals, cgroups, and recovery. It says nothing about Pi frame
rates, GPU drivers, HDMI audio, or Bluetooth. Run `spike/pi/run-milestone.sh`
on a Pi to fill those in (see `spike/README.md`).

### Checks (sim with systemd, 2026-10-02)

| Check | Result | Notes |
|---|---|---|
| Home: press to menu painted | Pass | p95 38 ms (cooperative), 57 ms (SIGSTOP) |
| Resume: press to next game frame | Pass | p95 23 ms (SIGSTOP), 43 ms (cooperative) |
| No frames while paused | Pass | 0 in both modes |
| Focus follows Home and Resume | Pass | `wlrctl` raises the right window every time |
| Launcher sees Home while the game has focus | Pass | 5 of 5 |
| Paused game outlives the 2 s heartbeat deadline | Pass | both modes |
| Stale input after resume, SIGSTOP | **Fail** | the A press that chose Resume reaches the game |
| Stale input after resume, cooperative | Pass | 0 stale edges |
| Quit to library | Pass | runner saves and exits in 200 ms; scope removed |
| Force quit while paused | Pass | 23 ms |
| Hang detected and killed | Pass | 2.0 s after the last frame; library painted 2.1 s after |
| Memory cart killed at `MemoryMax` | Pass | per-game scope OOM kill at 1 GiB; supervisor round trip stayed under 9 ms |
| Three traps in a row block the cart | Pass | fourth launch rejected |
| Malformed cart rejected before launch | Pass | |
| GL cart (through Xwayland) | Pass | also ran the 16 MB Godot cart `kenney_platformer` |
| Launcher killed | Pass | back in 0.9 s |
| Supervisor killed with a game running | Pass | back in 1.1 to 1.3 s; orphaned game stopped; console at the launcher |
| Reboot fallback | Pass | fires once at the start limit (dry run) |

### Findings

- **GL carts can't use native Wayland in wasmcart-native.** The runner makes
  its EGL display from `EGL_DEFAULT_DISPLAY` before SDL creates the window.
  Mesa then picks X11 (and fails without `DISPLAY`), or with
  `EGL_PLATFORM=wayland` fails `eglChooseConfig` because the runner asks for a
  pbuffer-capable config, and would in any case open its own Wayland
  connection instead of SDL's. GL carts work through Xwayland
  (`SDL_VIDEODRIVER=x11`), and the supervisor now routes any cart importing the
  `gl` module that way. A native fix means creating the SDL window before the
  EGL display and using SDL's `wl_display`: an upstream change.
- **The runner segfaults on every cart when EGL fails to initialize.** It set
  up the GL redirect without a context. Fixed in the spike patch; worth
  upstreaming.
- **SIGSTOP leaks held buttons into the game.** Taps made in the Home menu are
  coalesced away, but a button still held at resume (the press that chose
  Resume) reaches the cart. Cooperative suspend fixes it: the runner stops
  calling `wc_render()`, keeps draining input, and masks any button held at
  resume until it is released. Cooperative resume is about 15 ms slower
  because a suspended runner polls every 16 ms.
- **SDL drops gamepad input for windows without keyboard focus**, and a seat
  with only gamepads has no keyboard to focus. Both the launcher and the
  runner need `SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1`. It also means focus
  events can't be used to tell which window is in front.
- **SDL holds Guide "down" for 250 ms after release** and drops a second press
  inside that window, so a quick double press of Home loses the second press.
  The real launcher should read Home from the raw joystick button.
- **Most carts declare no wasm memory maximum**, including Zig's default and
  blocks4-wat. Rejecting carts whose declared maximum is over budget would
  reject nearly everything. The supervisor now rejects only carts whose
  initial memory is over budget and relies on `MemoryMax` for growth.
- **`OnFailure=` fires on every crash of a `Restart=` unit** on current
  systemd, so the reboot fallback rebooted on the first supervisor crash.
  `RestartMode=direct` (systemd 254+) limits it to the start limit. The reboot
  unit also refuses to reboot within 5 minutes of boot, so a supervisor that
  is broken at boot can't cause a reboot loop.
- **labwc's `skipTaskbar` also hides a window from wlr-foreign-toplevel**, which
  is how the supervisor switches focus. Don't set it.
- **Raspberry Pi kernels may ship with the memory cgroup disabled.**
  `spike/pi/setup.sh` adds `cgroup_enable=memory` when it is missing.

### Still to measure on a Pi

- Frame rate and frame times under labwc compared with bare KMS (2D carts
  only; the runner has no KMS path for GL carts).
- Whether labwc scans the fullscreen game out directly, for Wayland and
  Xwayland windows.
- Home and Resume latency on real hardware, and with a Bluetooth controller.
- Audio pops and gaps through PipeWire over HDMI, in both pause modes.
- Whether a GPU hang is caught by the hardware watchdog.
- Godot cart time to first frame, which sets the launch deadline.

### Decisions so far

- **Display model:** labwc, with GL carts through Xwayland until the runner
  can use SDL's Wayland connection. Pending the Pi frame-rate check.
- **Runner protocol:** a heartbeat on an inherited fd, cooperative suspend on
  SIGUSR1/SIGUSR2 with the input guard, and SIGSTOP only as the fallback for
  a runner that doesn't acknowledge. Upstream the heartbeat, suspend, the EGL
  crash fix, and Wayland EGL to wasmcart-native rather than keep a fork.
- **Limits:** heartbeat deadline 2 s, launch deadline 15 s (revisit after the
  Godot measurement), `MemoryMax=1G`, `MemorySwapMax=0`, `TasksMax=256`,
  game `CPUWeight=50` against 200 for the launcher and supervisor.
