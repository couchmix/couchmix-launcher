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

Status: **done.** Run on a Raspberry Pi 5, including a hands-on session with
a real Bluetooth controller. The spike was first built and checked in two
Docker stand-ins on Debian trixie arm64 (labwc on the headless backend with
software GL, with and without systemd as PID 1), then run on the Pi with
`spike/pi/run-milestone.sh`. The Pi results come first.

### Pi 5 (2026-10-02)

Raspberry Pi 5, 4 GB, Pi OS Trixie (kernel 6.18), labwc 0.20.2 on wlroots
0.20, Mesa 26.2 (V3D 7.1), SDL 2.32.4, PipeWire 1.4, Wi-Fi. Samsung TV over
HDMI. 57 °C after the runs, never throttled.

The TV's preferred mode is **3840x2160 at 30 Hz**, so the first run went at
4K30: vsync caps every cart at 30 fps, and under labwc 2D carts managed 21
fps and the GL test cart 16. The rest of these numbers are at **1920x1080 at
60 Hz**, which the spike now sets on purpose (`COUCHMIX_OUTPUT_MODE` in
`spike/pi/labwc/environment`, and `video=` on the kernel command line for the
console and the KMS baseline). Raw results are in `spike/results/pi/` and
`spike/results/pi-4k30/` (not committed).

**Checks.** The same suite as the sim, with the uinput pad:

| Check | Result | Notes |
|---|---|---|
| Home: press to menu painted | Pass | p95 37 ms (cooperative), 40 ms (SIGSTOP); 140 ms at 4K30 |
| Resume: press to next game frame | Pass | p95 34 ms (cooperative), 31 ms (SIGSTOP) |
| No frames while paused | Pass | both modes |
| Launcher sees Home while the game has focus | Pass | 5 of 5 |
| Stale input after resume, SIGSTOP | **Fail** | as in the sim: the press that chose Resume reaches the game |
| Stale input after resume, cooperative | Pass | |
| Quit / force quit | Pass | 213 ms / 37 ms |
| Hang detected and killed | Pass | 2.0 s after the last frame |
| Memory cart killed at `MemoryMax` | Pass | scope OOM kill at 1 GiB; supervisor round trip under 4 ms |
| Three traps in a row block the cart | Pass | |
| Malformed cart rejected | Pass | |
| GL cart through Xwayland | Pass | |
| Launcher / supervisor killed | Pass | back in 0.96 s / 1.5 s; orphaned game stopped |
| Reboot fallback | Pass | fires once at the start limit (dry run) |

**Frame rate, 1080p60** (20 s runs, fps; frame time p95 in ms):

| Cart | Bare KMS, vsync | labwc, vsync | Bare KMS, uncapped | labwc, uncapped |
|---|---|---|---|---|
| probe (2D) | 60.0 (16.7) | 60.0 (17.1) | 503 | 157 |
| blocks4-wat (2D) | 60.0 (16.7) | 56.0 (18.3) | 194 | 56 |
| hello_gl (GL, Xwayland) | n/a | 60.0 (18.4) | n/a | 62 |
| kenney_platformer (Godot 3D, Xwayland) | n/a | 9.2 (144) | n/a | 9.5 |

The runner can't do GL on bare KMS (draft PR wasmcart/wasmcart-native#4), so
GL carts have no baseline.

**Godot.** The 3D platformer runs at 9.8 fps rendering at 1280x720 and only
16 fps at 640x360, with the runner at 115-125% CPU and the clock at 2.4 GHz:
it is mostly CPU-bound, V8 running the Godot engine as wasm on one core. Its
first frame took 9.6 s, and its second more than 2 s.

**Hands-on** with an 8BitDo Ultimate 2C (Bluetooth, Switch mode; Linux sees
a Nintendo Switch Pro Controller through `hid-nintendo`), cooperative pause:
14 of 14 Home presses handled, 11 of them while the game had focus; Home to
the menu on screen p50 25 ms (max 32); Resume to the next game frame p50
15 ms (max 33); no button press leaked into the game across 5 resumes. The
probe, blocks4-wat and the Godot cart launched, paused, resumed and quit
cleanly; the Godot cart's 8.8 s first frame no longer trips the watchdog.

**Audio** (a steady 440 Hz tone recorded from PipeWire's HDMI sink across five
1 s pauses): each pause shows up as the expected ~1 s of silence, but there is
an audible discontinuity at every pause and every resume in both modes (12
pops with SIGSTOP, 17 cooperative), and the cooperative run also had a burst
of underruns after one resume.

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
- **The Pi 5 kernel ships with the memory cgroup disabled** (confirmed).
  `spike/pi/setup.sh` adds `cgroup_enable=memory`.

From the Pi:

- **A TV's preferred mode can be the wrong one.** This TV prefers 4K at
  30 Hz; at that mode nothing can reach 60 fps and labwc's compositing at 4K
  costs the rest. The console has to choose its mode (1080p60 here) rather
  than take the preferred one.
- **labwc costs headroom, not the vsync'd frame rate, for simple carts.** At
  1080p60 the probe cart holds 60 fps under labwc as on bare KMS, but
  uncapped throughput drops by about 3x (503 to 157 fps), and the heavier 2D
  cart lands at 56 fps instead of 60. That points to the compositor
  compositing the game rather than scanning it out directly; it wasn't
  confirmed from the compositor itself.
- **Heavy engine carts are CPU-bound on the Pi 5.** A Godot 3D cart runs at
  about 10 fps and is only 1.6x faster at a quarter of the pixels. 2D carts
  and light GL carts are fine. Couchmix needs a performance budget for carts,
  and "Measured Pi performance" on game pages matters.
- **The 2 s heartbeat deadline killed a healthy Godot cart** between its
  first and second frame (shader compilation). The supervisor now keeps the
  15 s launch deadline for 10 s after the first frame.
- **Pausing pops.** The runner cuts audio off at a pause and restarts it at a
  resume with no fade, in both modes. Cooperative suspend can fade out and
  in; SIGSTOP can't.
- **Focus events do work on this Pi**: the TV's HDMI-CEC input gives the seat
  a keyboard. That can't be relied on (it depends on the TV), so the
  background-events hint stays.
- **Setup details:** Imager on Trixie doesn't give the user passwordless sudo,
  and a Wi-Fi drop killed a foreground SSH run, so long runs go detached
  (`systemd-run --user`, with lingering on) and Ethernet is better for
  measurements.

### Success criteria

| Criterion | Result |
|---|---|
| Frame rate under labwc within 5% of bare KMS | Met for the probe cart at vsync (60 vs 60); missed for blocks4-wat (56 vs 60) and for uncapped headroom (about 3x lower). GL carts have no KMS baseline. |
| Home and Resume each under 200 ms | Met: p95 under 40 ms for both, in both modes. |
| No audible glitch beyond silence while paused | **Not met:** a pop at every pause and resume. |
| The game ignores input made while paused | Met with cooperative suspend; SIGSTOP leaks the held button. |
| Hang, memory, launcher and supervisor failures end at the launcher | Met. The reboot fallback works as a dry run. |

### Still open

- Controller reconnects (sleep and wake, out of range), not tried.
- Whether a GPU hang is caught by the hardware watchdog (none happened).
- Confirming direct scanout, or its absence, from labwc itself.

### Decisions so far

- **Display model:** labwc at 1080p60, set explicitly. It holds 60 fps for
  simple carts at a ~3x cost in headroom; look at direct scanout before
  ruling on heavier carts. GL carts go through Xwayland until the runner
  can use SDL's Wayland connection (wasmcart/wasmcart-native#3).
- **Runner protocol:** a heartbeat on an inherited fd, cooperative suspend
  with the input guard and an audio fade, and SIGSTOP only as the fallback
  for a runner that doesn't acknowledge. Upstream PRs are open for the EGL
  crash (#1), lifecycle (#2), native Wayland GL (#3) and KMSDRM GL (#4); the
  heartbeat and the suspend trigger stay Couchmix-side.
- **Limits:** heartbeat deadline 2 s, launch deadline 15 s, still applied for
  10 s after the first frame, `MemoryMax=1G`, `MemorySwapMax=0`,
  `TasksMax=256`, game `CPUWeight=50` against 200 for the launcher and
  supervisor.
- **Carts:** budget for the Pi 5's CPU: 2D and light GL carts, not 3D engine
  carts.
