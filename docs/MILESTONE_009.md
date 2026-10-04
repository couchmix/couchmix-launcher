# Milestone 009: ABI v4

Move Couchmix to wasmcart ABI v4 and drop v3. The user decided this on
2026-10-03: v3 games don't need to keep working.

## Known going in

- **Our runner is v3.** The fork's `couchmix` branch is upstream from
  before v4 (`6f0581e`) plus our fixes and Couchmix's hooks. Upstream's
  `main` is v4 and refuses v1-v3.
- **The released carts, read on 2026-10-03:** 15 are v4, all of them Defold
  examples. 37 are v3: the Godot, pygame, Lua, mruby, JS and Zig SDKs'
  examples, and OpenTyrian. Chromium B.S.U.'s manifest has no `abi` at all.
  blocks4-wat and columns-wat have v4 builds on their `main` branches.
- **What v4 changes for us:**
  - pads are 20 bytes, with u32 buttons and int16 triggers (v3: 16);
  - a version gate that actually runs (upstream `2adcb95`).
- **A trial merge of upstream `main` into `couchmix`:**
  - 10 of our topic branches apply cleanly: open-pads-once,
    controller-db-platform, atomic-save, peer-host-check, no-net, both
    Wayland/KMS EGL branches, and others.
  - These conflict: v3-pad-struct, abi-gate, save-region-checks,
    info-bounds and import-bounds, all in `cart_host.cpp` or the host
    header; plus the EGL fix, the v3 lifecycle and rumble (a README
    conflict).
- **Our own carts are all v3:**
  - the bench's probe, crash, hang, memhog, hello_gl and probe4, built from
    `spike/carts/src` with v3 Zig bindings;
  - the bench's generated carts (stall, malformed);
  - the test fixtures, and couchmix-dev's scratch project;
  - the Godot platformer we use as a slow-loading cart.

## Tasks

1. **The runner on v4.**
   - Merge upstream `main` into the fork's `couchmix` branch, keeping every
     fix upstream doesn't have.
   - Port Couchmix's hooks to v4's pads: sticky slots, the keyboard pad,
     rumble, the stale-input mask, the heartbeat and the silence watchdog.
   - Pass upstream's tests and ours (saves, pad slots, hotplug, audio flow,
     no-net).
   - Push it as fork branch `couchmix-v4`. `couchmix` is fast-forwarded to
     it once Couchmix passes on it, so no history is rewritten.
   - Where it's cheap, also redo each fix upstream lacks as a topic branch
     off `main` (`v4-<name>`), for a later PR.
2. **Couchmix on v4.**
   - The pin moves, and the sim image is rebuilt.
   - The validator and library accept v4 only. A v1-v3 cart gets a sentence
     saying it was built for an older wasmcart.
   - Every cart of ours is rebuilt for v4: the bench carts, the generated
     ones, the fixtures and couchmix-dev's scratch project.
   - A Defold cart replaces the Godot platformer as the slow-loading cart.
3. **Every suite and bench** in the sim, and the v4 carts swept: each one
   loads, reaches its first frame, makes sound, takes input, and saves on
   Quit. The sweep is a reusable tool, with the cart list as a fixture.
4. **The Pi:**
   - `setup.sh` builds the new runner;
   - the full bench;
   - the v4 carts swept on the Pi;
   - couchmix-dev's Pi checks.

## Success criteria

- Every bench check that passed on v3 passes on v4, in the sim and on the
  Pi.
- The v4 Defold carts play on the Pi, or each has a written reason.
- A v3 cart is refused with a clear sentence, never a crash.

## Out of scope

- v3 carts.
- Porting SDKs or games to v4.

## Results

Status: **done in the sim.** The Pi (task 4) hasn't run. Branch `m009-v4`
is `m009-carts` and `m009-app` merged, plus the sweep and a runner fix the
sweep found.

- **The runner** is fork branch `couchmix-v4` at `3540195`: upstream's ABI
  v4 `main` merged into `couchmix`, every fix of ours upstream lacks,
  Couchmix's hooks on v4's pads, and the clock fix below. The pin moved
  from `550cc08` to `3540195` for that fix. `couchmix` is still `894ba13`,
  to be fast-forwarded once the Pi passes. Each fix is also a topic branch off upstream `main`
  (16 `v4-*` branches, `v4-wasi-clock` the newest). No PRs.
- **Couchmix plays ABI 4 only.** A manifest naming ABI 1-3 is refused at
  install: "This game was made for an older version of wasmcart, which
  this console doesn't play." A v3 cart whose manifest doesn't say
  (Chromium B.S.U.) installs, and the runner refuses it on Play with the
  same sentence. Games installed or refused before the upgrade are judged
  again at start.
- **Our carts are v4:** the bench's, the generated ones, the fixtures
  (wasmcart v0.31.0's, `sjlj` rebuilt with wasi-sdk 33) and couchmix-dev's
  scratch project. apitest took the Godot platformer's place in the bench
  and on the Pi, and the blocks4-wat there is the v4 build.
- **No Defold cart loads slowly:** all 15 reach their first frame in
  0.2-0.8 s in the sim (the first cart of a run up to 1.6 s). The tests
  that need a slow load use the bench's generated cart, which counts in
  `wc_init`.
- **The sweep:** `spike/bench/cart_sweep.py`, with the list in
  `spike/bench/carts.json` (the 15 Defold carts, blocks4-wat, columns-wat
  and two v3 carts). Through the supervisor's socket it adds each cart by
  URL, so the download and the validator run, then measures the first
  frame, fps over 20 s and the memory peak, listens (SDL's disk driver in
  the sim, `pw-record` on the HDMI sink on the Pi), presses a uinput pad
  and looks for the change on screen, does Home and Resume, and checks the
  save on Quit. `--source file` pushes the carts as dev carts instead.
  `spike/sim/run-checks.sh sweep` runs it in the sim; `spike/README.md`
  has the Pi's command.

### Suites

On the final images: `couchmix-sim` and everything built on it
(`couchmix-sim-systemd`, `m5-sim`, `m5-sim-systemd`, `couchmix-dev-base`,
`couchmix-dev`) rebuilt at `3540195`. Everything passes but the one known
failure.

| Suite | Where | Result |
|---|---|---|
| Launcher logic | the Mac's Python 3.13 | 232 |
| couchmix-system | the Mac's Python | 98 (1 skipped) |
| The sweep's own tests (`test_cart_sweep`), the bench's log reader | the Mac's Python | 14, 5 |
| Library: urls, validator, fetch, store, supervisor, crash injection (`run-library-tests.sh`) | `couchmix-sim`, no network | 239 |
| Launcher headless UI and power | `m5-sim` | 44 |
| Launcher end to end, real supervisor and runner | `m5-sim`, no network | 12 |
| The stand-in launcher's UI and library; `test_osk` | `couchmix-sim` | 50, 8; 46 |
| couchmix-system against the real runner (`test_power_real`, `test_settings_info`, `test_sound`) | `m5-sim`, no network | 31 |
| couchmix-input; its uinput tests | `m5-sim`; `couchmix-sim` with `/dev` | 31 (2 skipped); 2 |
| couchmix-bt against python-dbusmock | `cmbt-test` | 66 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests: upstream's, ours, and `wasi_clock_test` | `couchmix-sim`, the `3540195` build, `/dev` | 33 |
| The bench without a pad (Qt launcher, couchmix-system) | `m5-sim` | 14 pass; the rest need uinput or systemd |
| The systemd bench, then `drive.py systemd` | `m5-sim-systemd` | 18 pass; the drive passes |
| The uinput bench | `m5-sim` with `/dev` | 20 pass; `stale_input_sigstop` fails, as on v3 |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 58, 4 skipped (they need a Pi); one test fixed, below |
| The sweep | `m5-sim`, the network, `/dev` | 17 v4 carts play; both v3 carts refused |

### Compatibility (sim)

The final sweep, every cart added by URL. The frame rates are software GL
in Docker's VM and say nothing about the Pi; milestone 008 found the sim
at 47-57 fps. Input is a uinput pad's press showing on screen, twice.
Save: the runner writes a save when its region has changed and isn't all
zeros, and Home writes one too; "on Home" means Quit had nothing newer to
write, and "none" that the region stayed zero for the whole visit.

| Cart | Validator | First frame | fps | Memory | Sound | Input | Save | Home, Resume | Where it isn't yes |
|---|---|---|---|---|---|---|---|---|---|
| apitest | installed | 1.6 s | 40.5 | 236 MB | yes | none | on Home | 41 ms | Reads no pad: no `on_input` in its scripts. First of the run; 0.33 s and 48.2 fps the run before. |
| breakout | installed | 0.37 s | 48.6 | 198 MB | yes | Start | on Home | 26 ms | |
| buffertest | installed | 0.27 s | 54.9 | 227 MB | none | none | none | 35 ms | The cart has no sound, input or save. |
| exolon | installed | 0.78 s | 54.6 | 227 MB | yes | Start | none | 25 ms | |
| hello_defold | installed | 0.38 s | 54.4 | 184 MB | yes | Start | none | 26 ms | It shows input in its log only (`hello_defold: INPUT`), which the sweep reads for it. |
| inputtest | installed | 0.35 s | 48.2 | 225 MB | none | Start | none | 26 ms | The cart plays no sound. |
| mansion | installed | 0.30 s | 50.2 | 235 MB | yes | A | none | 28 ms | |
| particles | installed | 0.34 s | 48.6 | 227 MB | none | none | none | 24 ms | The cart has no sound or input. |
| pathfinder | installed | 0.42 s | 48.7 | 242 MB | yes | Start | on Home | 25 ms | |
| pixelcrypt | installed | 0.34 s | 49.1 | 218 MB | yes | A | none | 23 ms | |
| planetoid | installed | 0.24 s | 47.4 | 225 MB | yes | Start | on Home | 26 ms | Silent on `550cc08`: the runner's clocks (Findings). |
| proxytest | installed | 0.27 s | 48.6 | 225 MB | none | none | none | 27 ms | The cart has no sound or input. |
| snowline | installed | 0.38 s | 48.6 | 224 MB | yes | left stick | none | 27 ms | Its title starts on the left stick, not the d-pad or buttons. |
| substrike | installed | 0.32 s | 49.0 | 221 MB | yes | none | none | 28 ms | Keyboard only: no gamepad bindings. |
| unit4 | installed | 0.32 s | 49.0 | 231 MB | yes | none | none | 24 ms | Keyboard only: "PRESS SPACE". |
| blocks4-wat | installed | 0.23 s | 47.0 | 186 MB | yes | Start | none | 22 ms | |
| columns-wat | installed | 0.21 s | 47.6 | 179 MB | yes | Start | none | 23 ms | |
| hello, wasmcart-zig v0.1.1 (ABI 3) | refused | | | | | | | | "built for wasmcart ABI 3; this console plays ABI 4" |
| Chromium B.S.U. (ABI 3, no `abi` in its manifest) | installed | | | | | | | | The runner refuses it on Play, same sentence; then it's unplayable. |

`--source file` (dev carts) gave the same for the four it ran:
hello_defold and blocks4-wat played, and both v3 carts were refused, hello
at launch by the validator.

### Findings

- **The runner's WASI clocks counted from the machine's boot.** Every
  `clock_time_get` read `CLOCK_MONOTONIC`. An Emscripten cart's `clock()`
  is a 32-bit count of microseconds, and musl returns -1 from 2^31 on, so
  on a machine up over 35.8 minutes Lua's `os.clock()` never moves.
  Planetoid spaces its sounds out with it (`data.sound` in its
  `main/data.lua`) and was silent on `550cc08`. The runner's bug: the
  reference host counts from its start (`performance.now()`).
  - Fixed on `v4-wasi-clock` (`d42be1c`): MONOTONIC and the CPU-time
    clocks count from the cart's start, REALTIME is the wall clock.
    Merged into `couchmix-v4` as `3540195`.
  - `wasi_clock_test.py` read 4841 s from every clock on `550cc08`, the
    VM's uptime; on `3540195`, 1.4 s after 1.5 s of running, and the wall
    clock.
  - The same five carts swept on both: Planetoid silent, then 6 s of
    sound; the other four unchanged.
  - On the Pi it would have hit every Emscripten cart that times anything
    with `clock()`, from 36 minutes after boot. REALTIME was the uptime
    too, so `math.randomseed(os.time())` (Mystery Mansion, Planetoid)
    seeded from the uptime, not the date.
- **Two Defold carts can't be played with a pad.** Sub Strike and Unit 4
  bind only keys (upstream `benjames-171/defold-games`' `Sub Strike`, and
  the examples' `unit4/input/game.input_binding`). They stay on their
  title screens. The carts', not Couchmix's: the keyboard pad would work,
  but a console has no keyboard. Snowline's title ignores the d-pad and
  the buttons and starts on the left stick, as its upstream bindings say.
- **Some examples have no sound or read no pad, by design:** buffertest,
  particles and proxytest have neither `sound.play` nor `on_input` in their
  scripts, inputtest has no `sound.play`, and apitest no `on_input`. An
  early sweep took apitest's results screen, which comes up on a timer,
  for a press's doing; a press now has to show in two rounds.
- **Planetoid and Snowline peak above full scale** (+2.8 and +1.3 dBFS).
  They write float samples over 1.0; the runner passes floats through at a
  gain of at most 1, and SDL clips them.
- **A dev test knew the v3 probe's size.** `FakePi.test_2` expected
  "pushed probe.wasc (17540 bytes)"; the v4 probe is 17555. It reads the
  file's size now.
- **`drive.py systemd` failed once:** after the full systemd bench, a
  launcher restarted under a game never drew its first frame in 15 s. It
  passed the next two times, once after the full bench. A flake, not the
  ABI.

### Still open

- Task 4, the Pi: `setup.sh` with the new pin, the full bench, the sweep
  (`--sound pipewire` is untried), couchmix-dev's Pi checks, and the
  `slots_more_pi_test` change.
- Fast-forward the fork's `couchmix` to `couchmix-v4` once the Pi passes.
- Upstream PRs for the `v4-*` branches: the user's call.
- Sub Strike and Unit 4 need a gamepad binding upstream.
- `stale_input_sigstop` (cooperative pause is the default).
