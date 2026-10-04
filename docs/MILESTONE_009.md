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

Status: **done**, in the sim and on the Pi (below). The fork's `couchmix`
branch was fast-forwarded to `couchmix-v4` (`d127dc9`) once the Pi passed.
Branch `m009-v4`
is `m009-carts` and `m009-app` merged, plus the sweep and a runner fix the
sweep found. Branch `m009-review` is the review of it (Review, below):
four fixes in Couchmix, a test fix in the runner, and every suite and
sweep run again.

- **The runner** is fork branch `couchmix-v4` at `d127dc9`: upstream's ABI
  v4 `main` merged into `couchmix`, every fix of ours upstream lacks,
  Couchmix's hooks on v4's pads, the clock fix below, and the review's
  `peer_test` fix. The pin moved from `550cc08` to `3540195` for the clock
  fix, then to `d127dc9` (the same runner binary; only a test changed).
  `couchmix` was `894ba13` until the Pi passed, then fast-forwarded.
  Each fix is also a topic branch off upstream `main` (17 `v4-*` branches,
  `v4-peer-test-wait` the newest). No PRs.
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
  save on Quit, saying when each save came. `--source file` pushes the
  carts as dev carts instead.
  `spike/sim/run-checks.sh sweep` runs it in the sim; `spike/README.md`
  has the Pi's command.

### On the Pi

`setup.sh` built the runner at `d127dc9` (the clone and build took about 15
minutes). Everything else ran at Couchmix `4451059`:
- **The full bench:** every check passes except `stale_input_sigstop`,
  known since milestone 005. Home to focus is 2.7 ms at p50 and 17 ms at
  p95. Restart game takes 372 ms. A stuck launch is killed at 15.02 s.
- **The sweep:** every cart added by URL from GitHub, with sound recorded
  from the HDMI sink's monitor (`--sound pipewire`, its first run).

| Cart | First frame | fps | Memory | Sound (HDMI) | Input | Save |
|---|---|---|---|---|---|---|
| apitest | 0.44 s | 60.0 | | yes | none (reads no pad) | while playing |
| breakout | 0.38 s | 60.0 | 84 MB | yes | Start | while playing |
| buffertest | 0.41 s | 60.0 | | none (has none) | none | none |
| exolon | 0.40 s | 60.0 | | yes | Start | none |
| hello_defold | 0.36 s | 60.0 | | yes | Start, in its log | none |
| inputtest | 0.38 s | 60.0 | | none (has none) | Start | none |
| mansion | 0.39 s | 60.0 | 103 MB | yes | A | none |
| particles | 0.41 s | 60.0 | 112 MB | none (has none) | none | none |
| pathfinder | 0.44 s | 60.0 | 144 MB | yes | Start | while playing |
| pixelcrypt | 0.38 s | 60.0 | | yes | A | none |
| planetoid | 0.41 s | 60.0 | | yes | Start | while playing |
| proxytest | 0.38 s | 60.0 | | none (has none) | none | none |
| snowline | 0.39 s | 60.0 | | yes | left stick | none |
| substrike | 0.40 s | 60.0 | 108 MB | yes | none (keys only) | none |
| unit4 | 0.46 s | 60.0 | 116 MB | yes | none (keys only) | none |
| blocks4-wat | 0.32 s | 60.0 | 74 MB | yes | Start | none |
| columns-wat | 0.31 s | 60.0 | | yes | Start | none |
| hello, wasmcart-zig (v3) | refused at install with the sentence | | | | | |
| Chromium B.S.U. (v3) | refused on Play with the sentence | | | | | |

Every cart runs at 60.0 fps, and Home and Resume take about 20 ms. One
exception: pixelcrypt's Resume took 107 ms once.

The blank memory cells are the next finding: those first readings were
wrong.

- **The supervisor recorded its own memory peak as the game's.** For most
  carts the sweep said 19-20 MB. systemd-run starts in the supervisor's
  cgroup and moves itself into the game's scope before it execs the runner,
  and the supervisor looked the cgroup up from the pid once, sometimes too
  early. Fixed (`be7c3ae`, with a test): with a scope, only the scope will
  do. A second sweep of four carts read 84-116 MB.
- **couchmix-dev's Pi checks:** all 4 pass. An edit was on screen 0.58 s
  after saving (0.21 s of it the build). The probe ran at 60.1 fps.
- **`slots_more_pi_test`, with fake Bluetooth pads:**
  - a launcher restart keeps each pad's number;
  - a pad joining during a load gets its own slot;
  - holding Start for 2 s opens Home on a pad without a Home button.

### Suites

The review's run, on `m009-review`, on the final images: `couchmix-sim`
and everything built on it (`couchmix-sim-systemd`, `m5-sim`,
`m5-sim-systemd`, `couchmix-dev-base`, `couchmix-dev`) rebuilt at
`d127dc9`. Everything passes but the one known failure. (On `m009-v4` at
`3540195` the counts were the same less the review's new tests: 14 sweep
tests, 239 library, 44 launcher UI, 58 dev.)

| Suite | Where | Result |
|---|---|---|
| Launcher logic | the Mac's Python 3.13 | 232 |
| couchmix-system | the Mac's Python | 98 (1 skipped) |
| The sweep's own tests (`test_cart_sweep`), the bench's log reader | the Mac's Python | 17, 5 |
| Library: urls, validator, fetch, store, supervisor, crash injection (`run-library-tests.sh`) | `couchmix-sim`, no network | 243 |
| Launcher headless UI and power | `m5-sim` | 45 |
| Launcher end to end, real supervisor and runner | `m5-sim`, no network | 12 |
| The stand-in launcher's UI and library; `test_osk` | `couchmix-sim` | 50, 8; 46 |
| couchmix-system against the real runner (`test_power_real`, `test_settings_info`, `test_sound`) | `m5-sim`, no network | 31 |
| couchmix-input; its uinput tests | `m5-sim`; `couchmix-sim` with `/dev` | 31 (2 skipped); 2 |
| couchmix-bt against python-dbusmock | `cmbt-test` | 66 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests: upstream's, ours, and `wasi_clock_test` | `couchmix-sim`, the `d127dc9` build, `/dev` | 33 |
| The bench without a pad (Qt launcher, couchmix-system) | `m5-sim` | 14 pass; the rest need uinput or systemd |
| The systemd bench, then `drive.py systemd` | `m5-sim-systemd` | 18 pass; the drive passes |
| The uinput bench | `m5-sim` with `/dev` | 20 pass; `stale_input_sigstop` fails, as on v3 |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 59, 4 skipped (they need a Pi); one test fixed, below |
| The sweep | `m5-sim`, the network, `/dev` | 17 v4 carts play; both v3 carts refused |
| Four of the swept carts and Chromium B.S.U., by hand (Review) | `m5-sim`, `/dev` | as the sweep says |

### Compatibility (sim)

The review's sweep, every cart added by URL. The frame rates are software
GL in Docker's VM and say nothing about the Pi; milestone 008 found the sim
at 47-57 fps. Input is a uinput pad's press showing on screen, twice.
Save: the runner writes a save when its region has changed and isn't all
zeros, at the supervisor's periodic save (`--save-every`, 10 s), on Home
and on Quit. "While playing" is the periodic one, with nothing newer for
Home or Quit; "none" means the region stayed zero for the whole visit.
(`m009-v4`'s sweep called these four saves "on Home"; they were all the
periodic one, 10 s in. Review, below.)

| Cart | Validator | First frame | fps | Memory | Sound | Input | Save | Home, Resume | Where it isn't yes |
|---|---|---|---|---|---|---|---|---|---|
| apitest | installed | 0.42 s | 48.2 | 236 MB | yes | none | while playing | 30 ms | Reads no pad: no `on_input` in its scripts. Its results screen comes up on a timer, which once looked like a press; the second round showed nothing. |
| breakout | installed | 0.28 s | 48.1 | 198 MB | yes | Start | while playing | 30 ms | |
| buffertest | installed | 0.26 s | 48.2 | 227 MB | none | none | none | 23 ms | The cart has no sound, input or save. |
| exolon | installed | 0.34 s | 48.7 | 229 MB | yes | Start | none | 27 ms | |
| hello_defold | installed | 0.20 s | 47.8 | 186 MB | yes | Start | none | 26 ms | It shows input in its log only (`hello_defold: INPUT`), which the sweep reads for it. |
| inputtest | installed | 0.25 s | 48.1 | 226 MB | none | Start | none | 28 ms | The cart plays no sound. |
| mansion | installed | 0.31 s | 49.4 | 241 MB | yes | A | none | 30 ms | |
| particles | installed | 0.24 s | 48.2 | 225 MB | none | none | none | 29 ms | The cart has no sound or input. |
| pathfinder | installed | 0.33 s | 48.3 | 242 MB | yes | Start | while playing | 29 ms | |
| pixelcrypt | installed | 0.31 s | 48.3 | 218 MB | yes | A | none | 26 ms | |
| planetoid | installed | 0.31 s | 49.1 | 228 MB | yes | Start | while playing | 29 ms | Silent on `550cc08`: the runner's clocks (Findings). |
| proxytest | installed | 0.31 s | 47.7 | 240 MB | none | none | none | 27 ms | The cart has no sound or input. |
| snowline | installed | 0.32 s | 48.8 | 243 MB | yes | left stick | none | 32 ms | Its title starts on the left stick, not the d-pad or buttons. |
| substrike | installed | 0.32 s | 48.6 | 243 MB | yes | none | none | 30 ms | Keys only: no gamepad bindings. |
| unit4 | installed | 0.28 s | 48.5 | 247 MB | yes | none | none | 27 ms | Keys only: "PRESS SPACE". |
| blocks4-wat | installed | 0.30 s | 45.9 | 186 MB | yes | Start | none | 25 ms | |
| columns-wat | installed | 0.22 s | 45.9 | 179 MB | yes | Start | none | 24 ms | |
| hello, wasmcart-zig v0.1.1 (ABI 3) | refused | | | | | | | | "built for wasmcart ABI 3; this console plays ABI 4" |
| Chromium B.S.U. (ABI 3, no `abi` in its manifest) | installed | | | | | | | | The runner refuses it on Play, same sentence; then it's unplayable. |

`--source file` (dev carts) gave the same for the four it ran:
hello_defold and blocks4-wat played, and both v3 carts were refused, hello
at launch by the validator. A last sweep on the review's final code, after
its launcher and OOM-count fixes, gave the same verdicts but one: Snowline's
stick showed in the first round and not the second. By hand, the stick
starts it and steers (Review).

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
  title screens. The carts', not Couchmix's: a console has no keyboard.
  A keyboard wouldn't help either, even on the dev console: the runner's
  keyboard pad only presses pad 0's buttons, and the runner never writes a
  cart's key state (`keys_ptr`; `wc_host_set_keyboard` is never called),
  so a cart bound to keys hears nothing (the review found this; `m009-v4`
  said the keyboard pad would work). Snowline's title ignores the d-pad
  and the buttons and starts on the left stick, as its upstream bindings
  say.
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
  passed the next two times, once after the full bench. Not the ABI, and
  not a flake either: a race the check didn't allow for (Review).

### Review

Branch `m009-review`, from `m009-v4`. What was checked, and what came of
it.

- **The runner merge holds.** Upstream's v4 is four commits, and
  `couchmix-v4` differs from `couchmix` only by them, the wheel and
  wc_info_t bounds, the early refusal, Home kept from the cart and the
  clock fix: nothing of ours was dropped in the merge. Every v3 topic
  branch upstream lacks has a v4 one with the same commits (`git
  range-diff`); abi-gate and v3-pad-struct are upstream's now. The pads
  are 20 bytes wherever they're touched: the copy into the cart (80 bytes,
  checked), the slot merge (int16 triggers, u32 buttons), the resume mask
  (u32), the keyboard pad (buttons only); rumble and hotplug don't depend
  on the layout. The bounds checks hold on v4's paths: wc_info_t is read
  through `wheel_ptr`, the wheel is checked like the other regions, and
  upstream added no import. The v4 header's new optional imports
  (`wc_pad_name`, `wc_debug_mark`) aren't the runner's, so they're stubbed
  and read no cart memory.
- **A runner refusal came undone at the next start (fixed).** A cart the
  runner refused (Chromium B.S.U., its manifest silent about its ABI) kept
  its file, and the supervisor's next start adopted it again as a cart the
  record didn't know: installed, until Play was refused again. A refusal
  now stays while the cart is the same. One for the ABI keeps the version
  the cart gave, so a console that plays that version takes the cart back;
  one from before milestone 009, which has no version, goes back to the
  runner on Play. `Restart.test_the_runners_abi_refusal_survives_a_restart`,
  `test_the_runners_save_refusal_survives_a_restart`,
  `test_an_older_runners_abi_refusal_is_judged_again`.
- **The sweep's "on Home" saves were the periodic one (fixed).** All four
  were written 10 s in by `--save-every`; Home had nothing new to write.
  The sweep now says when each save came, and the table above is from the
  review's sweep.
- **A flaky runner test (fixed).** Upstream's `peer_test` pumped its 300
  frames back to back, a few milliseconds, and failed 2 runs in 8 when the
  local WebSocket wasn't open yet. On `v4-peer-test-wait` (`7264de2`) it
  waits 10 ms a frame: 40 runs in 40 passed. Merged into `couchmix-v4` as
  `d127dc9`, the new pin; the runner's code is unchanged, and the images
  were rebuilt at it.
- **`drive.py systemd` failed about one run in two (fixed).** A launcher
  restarted under a running game that heard the supervisor's "running"
  before its window's first expose held that expose (its gate holds
  exposes while a game runs), so the window never mapped: no first frame,
  no focus handed back, and the next Home waited 70-140 ms for a first
  frame. The gate now holds nothing before the first frame, and
  `test_launcher_ui`'s
  `test_starts_clear_when_it_hears_running_before_its_first_expose` checks
  it. Before, the drive failed 2 of the 4 full systemd benches run for
  this milestone, and a launcher stayed unmapped in 2 of 3 drives; after,
  6 drives in 6 fresh consoles passed, each launcher mapped about 1 s
  after its kill, and so did the final systemd bench's. Not the ABI: the
  gate is milestone 007's.
- **A game that failed after another's OOM kill was "out of memory"
  (fixed).** Without a scope (`--no-scope`: the sim, and the dev console)
  a game's cgroup is the supervisor's, and its OOM count covers the
  cgroup's whole life: once any game had been OOM-killed, every later one
  that ended by itself was said to have run out of memory. The bench's
  `gl` check met it once: hello_gl, started while memhog's memory was
  still being reclaimed, failed `eglInitialize` and was reported as `oom`.
  A game's OOM kills now count from its launch (`OomCount` in
  `test_library_supervisor`). The EGL failure is the sim's: one cgroup for
  everything, where the Pi gives each game its own scope. It came up once
  in the 10 runs of the two benches without scopes this milestone, and
  `gl` passed in the final three.
- **Keyboard-only carts** (above, Findings): the runner never hands a
  cart the keyboard's state.
- **Every launch path refuses a v3 cart with the sentence.** The library:
  the validator at install, or the runner on Play when the manifest doesn't
  say. A dev cart: the validator at launch, then the runner. `couchmix-dev
  push --launch`: says "probe-v3.wasc was refused: abi_unsupported (built
  for wasmcart ABI 3; this console plays ABI 4)", or "ended before its
  first frame" with the same reason for a silent manifest
  (`Sim.test_7b_push_an_abi_3_cart`). The bench launches only our v4
  carts. Restart game launches through the same check.
- **By hand, in the sim** (the Qt launcher, a uinput pad, screenshots, the
  game's sound from SDL's disk driver): breakout plays (Start serves, the
  d-pad moves the paddle, sound on every hit, Home and Resume from the
  menu, a save); Planetoid plays with sound (Start, the d-pad scrolls the
  world, the fire button's sound); Sub Strike ignores every pad button, the
  d-pad and the stick; Snowline's title ignores the buttons and the d-pad,
  and the left stick starts it and steers. Chromium B.S.U. as a dev cart:
  refused, and the launcher's toast says "Chromium Bsu was made for an
  older version of wasmcart, which this console doesn't play. (built for
  wasmcart ABI 3; this console plays ABI 4)". The sweep's verdicts stand
  for all five.

### Still open

- Upstream PRs for the `v4-*` branches: the user's call.
- Sub Strike and Unit 4 need a gamepad binding upstream.
- The runner never writes a cart's key state, so a keys-only cart can't be
  played from a keyboard either (the dev console's). Writing it would let a
  TV remote's keys reach games too, so it's a choice, not a fix.
- `stale_input_sigstop` (cooperative pause is the default).
