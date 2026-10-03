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

**Frame rate, 1080p60, first run** (20 s runs, fps; frame time p95 in ms).
Superseded by the follow-up below: in this run every game went through
Xwayland and the launcher kept redrawing behind it.

| Cart | Bare KMS, vsync | labwc, vsync | Bare KMS, uncapped | labwc, uncapped |
|---|---|---|---|---|
| probe (2D) | 60.0 (16.7) | 60.0 (17.1) | 503 | 157 |
| blocks4-wat (2D) | 60.0 (16.7) | 56.0 (18.3) | 194 | 56 |
| hello_gl (GL, Xwayland) | n/a | 60.0 (18.4) | n/a | 62 |
| kenney_platformer (Godot 3D, Xwayland) | n/a | 9.2 (144) | n/a | 9.5 |

The runner can't do GL on bare KMS (draft PR wasmcart/wasmcart-native#4), so
GL carts have no baseline.

**Godot.** In the first run the 3D platformer managed 9.8 fps at 1280x720
and 16 fps at 640x360, with the runner at 115-125% CPU. Its first frame took
9.6 s, and its second more than 2 s. With the busy launcher out of the way
it runs at 27 fps (follow-up below).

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

### Follow-up on the couchmix runner (2026-10-02)

The runner is now the `couchmix` branch of
[criccomini/wasmcart-native](https://github.com/criccomini/wasmcart-native/tree/couchmix):
upstream plus the four open PRs (#1 EGL crash, #2 lifecycle, #3 native
Wayland GL, #4 KMSDRM GL) plus Couchmix's own commits (heartbeat fd,
SIGUSR1/SIGUSR2 suspend through the lifecycle API, resume input guard, audio
fades). It stays on the pre-ABI-v4 base: upstream moved to ABI v4 on
2026-10-02 and now refuses every v3 cart, and no v4 carts exist yet (the Zig
bindings, the Godot examples and blocks4-wat are all still v3). #2 was
rebased onto v4 to stay mergeable.

Two things were wrong with the first Pi frame-rate numbers:

- **Every game ran through Xwayland.** The supervisor left
  `SDL_VIDEODRIVER` unset, and SDL2 prefers X11 whenever `DISPLAY` is set,
  which labwc exports. It now sets `wayland`.
- **The launcher redrew 1080p at 60 fps behind the game.** That cost games
  two thirds of their frame rate: with the launcher stopped, the Godot cart
  went from 9 to 27 fps. The launcher now draws only when something changes,
  and never while a game is in front.

**Frame rate, 1080p60, corrected** (fps; p95 frame time in ms):

| Cart | Bare KMS, vsync | labwc, vsync | Bare KMS, uncapped | labwc, uncapped |
|---|---|---|---|---|
| probe (2D) | 60.0 (16.7) | 60.0 (16.7) | 488 | 493 |
| blocks4-wat (2D) | 60.0 (16.7) | 60.0 (16.7) | 287 | 173 |
| hello_gl (GL) | 60.0 (16.7) | 60.0 (16.7) | 172 | 173 |
| kenney_platformer (Godot 3D) | 27.2 | 27.1 | 27.8 | 26.9 |

Under labwc, no vsync'd run had a frame over 20 ms. GL carts on bare KMS
run through #4's SDL-owned context (V3D, OpenGL ES 3.1); that is the first
run of #4 on hardware.

**Direct scanout.** With labwc's debug log on, wlroots reports "Direct
scan-out enabled" for a fullscreen game, natively and through Xwayland,
after a frame or two of dmabuf feedback. It only tries when exactly one
surface is visible. Forcing it off (`WLR_SCENE_DISABLE_DIRECT_SCANOUT=1`)
costs 4-15% of uncapped throughput (probe 439 vs 502, blocks4 150 vs 179,
Godot 26.0 vs 27.1), so it helps, but it was never the 3x gap.

**Audio, with the fades:** cooperative pause went from 17 pops to 1 over five
pauses, and that one comes when the cart quits at the end of the recording,
not at a pause or resume. SIGSTOP pause is unchanged at 17; a stopped
process can't fade.

**Checks, rerun** on the couchmix runner: all pass except stale input under
SIGSTOP, as before. Home to menu p95 38 ms; GL carts run on native Wayland.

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
- **labwc costs next to nothing once the launcher gets out of the way.** The
  first run's 3x uncapped gap was the launcher redrawing behind the game
  and every game running through Xwayland, not compositing: wlroots scans
  the game out directly. Corrected, every cart holds 60 fps under labwc, and
  uncapped throughput matches bare KMS within a few percent except
  blocks4-wat (173 vs 287, unexplained).
- **A hidden launcher must go idle.** Whatever the real launcher is built
  with, it can't render while a game is in front.
- **Pin the game's video driver.** SDL2 picks X11 whenever `DISPLAY` is set.
- **Heavy engine carts are CPU-bound on the Pi 5.** A Godot 3D cart runs at
  27 fps, the same on bare KMS, with the runner on one core. 2D carts and
  light GL carts hold 60. Couchmix needs a performance budget for carts, and
  "Measured Pi performance" on game pages matters.
- **The 2 s heartbeat deadline killed a healthy Godot cart** between its
  first and second frame (shader compilation). The supervisor now keeps the
  15 s launch deadline for 10 s after the first frame.
- **Pausing popped.** The runner cut audio off at a pause and restarted it at
  a resume with no fade. The couchmix runner now owns its samples and fades
  over 10 ms (and decays on underruns); cooperative pause is clean. SIGSTOP
  can't fade.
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
| Frame rate under labwc within 5% of bare KMS | Met at vsync for every cart, 2D and GL (60 vs 60; Godot 27.1 vs 27.2). Uncapped also within 5% except blocks4-wat (173 vs 287). |
| Home and Resume each under 200 ms | Met: p95 under 40 ms for both, in both modes. |
| No audible glitch beyond silence while paused | Met with cooperative pause and the fades (1 pop in five pauses, at quit); SIGSTOP still pops. |
| The game ignores input made while paused | Met with cooperative suspend; SIGSTOP leaks the held button. |
| Hang, memory, launcher and supervisor failures end at the launcher | Met. The reboot fallback works as a dry run. |

### Still open

- Controller reconnects (sleep and wake, out of range), not tried.
- Whether a GPU hang is caught by the hardware watchdog (none happened).
- blocks4-wat's lower uncapped throughput under labwc (173 vs 287 fps).
- Moving the couchmix runner to ABI v4 once v4 carts exist.
- Quitting a cart still cuts its audio without a fade.

### Decisions so far

- **Display model:** labwc at 1080p60, set explicitly, with games on native
  Wayland (GL included) and scanned out directly. It costs nothing visible.
  The launcher goes idle while a game is in front.
- **Runner:** the `couchmix` branch of the wasmcart-native fork, pinned:
  upstream plus our open PRs (#1-#4) plus Couchmix's hooks. The protocol is
  a heartbeat on an inherited fd, cooperative suspend on SIGUSR1/SIGUSR2
  with the input guard and audio fades, and SIGSTOP only as the fallback for
  a runner that doesn't acknowledge.
- **Limits:** heartbeat deadline 2 s, launch deadline 15 s, still applied for
  10 s after the first frame, `MemoryMax=1G`, `MemorySwapMax=0`,
  `TasksMax=256`, game `CPUWeight=50` against 200 for the launcher and
  supervisor.
- **Carts:** budget for the Pi 5's CPU: 2D and light GL carts, not 3D engine
  carts.
