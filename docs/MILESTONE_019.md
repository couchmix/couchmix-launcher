# Milestone 019: big games, safe to play

On 2026-10-07 the cart caps went up: 16 GiB to download, 64 GiB unpacked
(MILESTONE_003's Decisions). A 6.17 GB cart installs, launches and plays on
the Pi. But what a game does with that size can still end it. The games
being planned load lots of baked art, so this comes first.

## What goes wrong today (measured on 2026-10-07)

- **A long load looks like a hang.** The runner reports each frame on its
  heartbeat fd ("F <frame> <us>"), and the supervisor ends a running game
  that goes 2 s without one (`--heartbeat-deadline`; the launch deadline
  covers only the first `--warmup` seconds after the first frame).
  `wc_load_asset` runs on the cart's main thread and extracts the whole
  entry before it returns. On the Pi, from a cold card:
  - a deflated 150 MiB asset takes about 2 s;
  - a stored 256 MiB asset about 4 s.

  Any load past that mid-game is a kill, with the game's progress since its
  last save lost. Home also waits for the load to end.
- **Loads from a worker thread cost 2-3.7 times the asset.** A WASI-threads
  cart that loads from a spawned thread goes through
  `thread_worker_js.h`:
  - it reads the compressed bytes into one Node Buffer;
  - it inflates them into a second;
  - it copies that into the cart's memory;
  - it skips the CRC check.

  A stored 600 MiB asset peaked at 1264 MiB, and a deflated one at
  2266 MiB. Both were OOM-killed in the game's 1 GiB scope.
- **`cart.wasm` is held twice for the game's whole life.** The extracted
  bytes (`host->wasm_bytes`) are freed only when the archive closes, and V8
  keeps its own copy. A 100 MiB module costs 200 MiB before the game
  allocates anything.
- **A threaded cart with many assets pays per worker.** `build_thread_cfg`
  makes one V8 object per entry, and each worker gets a structured clone of
  the index:
  - 70,000 entries cost about 290 ms and 40 MiB before `wc_init`;
  - each worker then adds about 60 MiB.

## The work

1. **A load that's making progress isn't a hang.**
   - `wc_load_asset` extracts in chunks (miniz's iterative reader) and
     writes a progress line on the heartbeat fd between chunks, at most a
     few times a second. It needs a new letter, since "L" is the slots'.
   - The supervisor takes progress as life while the bytes keep moving. A
     cart stuck in its own code is still ended at 2 s, exactly as now.
   - A load that stalls (no new bytes) is still a hang.
   - Home during a long load: say what happens and keep it bounded. It
     pauses between chunks or right after the load, whichever the runner
     can do safely.
2. **Worker loads at the asset's size.**
   - A worker's `wc_load_asset` writes straight into the shared memory:
     - stored entries are read in chunks into a view of it;
     - deflated ones are inflated in chunks.

     No whole-entry intermediate buffers.
   - The CRC is checked, as on the main thread.
   - Peak memory is about the asset plus a few MiB.
3. **`cart.wasm` freed once compiled,** unless something still needs the
   bytes (workers get the compiled module, not the bytes).
4. **A threaded cart's asset index isn't copied per worker:** a shared
   lookup, or a lazy one.
5. **Tests:**
   - the runner's own tests for each (chunked loads with progress lines, a
     stalled load still a hang, worker loads' peak memory and CRC, the
     freed module);
   - Couchmix's supervisor tests for the new heartbeat line;
   - a bench check on the Pi: a cart that loads 256 MiB and 600 MiB assets
     mid-game, from a cold cache (`drop_caches`), on the main thread and
     from a worker, staying alive and under the memory limit, with Home
     during a load.

   A synthetic cart like 2026-10-07's (`bigcart.py`) is enough.
6. **Fixes on the fork:** each on its own topic branch, then into
   `couchmix` and the pin, as before. Nothing goes upstream without asking.

## Success criteria

- A 600 MiB asset loaded mid-game from a cold card, on the main thread or a
  worker, doesn't end the game, and the game stays under its 1 GiB limit.
- A cart that hangs in its own code is still ended within the deadline.
- `cart.wasm` costs its size once.
- Everything that passed before still passes: the runner's tests, the
  library suite, the bench, and a short soak on the Pi.

## Results

The runner is the fork's `couchmix-m019` branch at `da27a38`: its
`couchmix` (`02efd2f`) with six commits in a line. The pin points at it.
The fork's `couchmix` itself hasn't moved (see Left). Couchmix's side is
on `claude/repo-overview-648ee9`, with the review's fixes on top.

In short:
- A long load no longer looks like a hang. In the sim, through the
  supervisor, a stored 256 MiB asset loaded mid-game in 1.24 s and a
  deflated 600 MiB one in 3.74 s, from a cold cache, and the game played
  on; the old runner was killed as a hang in the 600 MiB load.
- Memory: the main thread's peak with the 600 MiB buffer was 766 MiB of
  the 1 GiB limit. From a WASI thread, the same two loads peaked at
  765 MiB and frames kept coming (longest gap 29 ms); the old runner was
  OOM-killed at 1352 MiB.
- A cart stuck in its own code is still a hang at 2 s. One stuck in a
  loop that loads is a hang at `--load-deadline`, 30 s (the review's
  blocker, below).
- On the Pi, from a cold card: a stored 256 MiB asset in 2.8 s and a
  deflated 600 MiB one in 7.6 s, mid-game on the main thread, with Home
  during the second; the game played on, its peak 714 MiB. From a WASI
  thread, 6.8 s for both, 721 MiB, frames never more than 22 ms apart.
  The bench passes as before and the sweep is unchanged. The 30-minute
  soak's failures all trace to other use of the console during it and to
  Planetoid's known hang.

### What was built

**The runner** (fork, `couchmix-m019`):
1. `7b3d78e`: assets go into the cart's memory 4 MiB at a time through
   miniz's iterator, CRC checked at the end. While a load holds the
   cart's thread, the runner sends "A <load> <us> <done> <total>" on the
   heartbeat fd every 250 ms instead of frames, and one more when a load
   that sent any is done.
2. `ba37f3a`: a thread's `wc_load_asset` reads or inflates straight into
   the shared memory, with the CRC checked. Two 600 MiB loads from a
   thread went from 1362 MiB (stored) and 2371 MiB (deflated) to 760 MiB.
3. `667701c`: `cart.wasm`'s bytes are freed once the module is compiled.
   A 100 MiB module's game peaked at 349 MiB instead of 448.
4. `1cf6593`: a threaded cart's workers share one asset index.
5. `aed4337`: miniz is built without file times, which cost a `mktime`
   per entry when the index was built.
6. `da27a38` (review): the heartbeat fd is opened, and the progress
   callback attached, before the cart loads, so `wc_init`'s loads send A
   lines too.

**The supervisor:**
- An A line is life when its bytes moved on from the last one (more of
  the same load, or a new load with some in). A load whose bytes stop is
  a hang at the usual 2 s, and the detail says where it stopped
  ("loading stopped at 85 of 256 MiB"). Progress goes to events.jsonl as
  `loading`, at most once a second.
- `--load-deadline` (30 s, review) caps all of that: a game may go at
  most that long without a frame while it loads, counted from its last
  frame. Past it, a hang, "loading for N s without a frame". 30 s is
  about 1.9 GiB at the Pi's cold rate, twice a game's memory.
- A quit, restart, cancel or tasks_max waits for a load whose bytes move
  (the runner quits, and saves, at the end of the frame it's in), up to
  the same deadline. The quit reply says how long that can be
  (`within_s`).
- A launch whose loads move may go past `--launch-deadline` (15 s), up to
  `--load-deadline` from its start (review).
- The run's log is cut during loads as during frames (review).
- `--max-entry-bytes` moves the validator's one-file cap for a console
  that wants bigger files. The default is unchanged (256 MiB).

**couchmix-system** (review): power waits as long as the supervisor's
quit reply says (plus 2 s, at most 60 s), not a flat 10 s.

**The bench's `big_loads`:** a synthetic cart, written byte by byte, with
a stored 256 MiB asset and a deflated one, each with marker words at both
ends, the page cache dropped first.
- Main thread, through the supervisor, after the warm-up, in coop pause
  mode, with Home during the second load and Resume after the suspend.
  The second asset is 600 MiB with `--max-entry-bytes 600M`, and 256 MiB
  on a console with the default cap (review).
- From a WASI thread: the runner run directly (the console refuses
  threaded carts), in a scope with MemoryMax where there are user scopes.
- The `hang` check, held to half a second past the deadline.
- `load_loop` (review): a cart that loads a 1 MiB asset in a loop inside
  `wc_render` must be a hang within a second past `--load-deadline` after
  its last frame.

### Where the build differs from the plan

- "A cart stuck in its own code is still ended at 2 s, exactly as now"
  holds for a cart that sends nothing. A cart stuck in a loop that loads
  sends progress with a new load number four times a second, and is
  ended at `--load-deadline` instead, as is Close game on it.
- Home mid-load doesn't pause between chunks. The cart is mid-call then:
  it can't be told it's suspended, and its save region may be half way
  through the frame's changes. The runner finishes the frame's loads and
  suspends when the frame ends; in the sim that was 4 ms after the load.
  The wait is bounded by `--load-deadline`.
- The success criterion's 600 MiB asset can't be installed on a console
  as shipped: the validator refuses a file over 256 MiB, a milestone 003
  decision (the reference host drops assets over 256 MiB). The main
  thread was measured with `--max-entry-bytes 600M`, and on the default
  cap with a 256 MiB deflated asset.
- The worker half doesn't run on Couchmix today: the validator refuses
  threaded carts (it wants the memory exported, and no "wasi" imports).
  Items 2 and 4 matter once that changes. Worker loads send no A lines
  either, so a main thread that waits on a worker's long load would
  still be a hang.
- Item 6 says "then into `couchmix` and the pin". The pin was on
  `couchmix-m019` until the user's OK on 2026-10-08, when the fork's
  `couchmix` was fast-forwarded to `da27a38`.
- The plan's index cost (40 MiB, plus about 60 MiB per worker) and
  `1cf6593`'s (133 MiB over a one-entry cart, with four workers) measure
  different things and weren't reconciled.

### The review

Twelve confirmed findings, three of them the same blocker from different
reviewers. Fixed (each code fix with a test that fails without it):
- **A cart that loads in a loop was never a hang, and Close game on it
  never ended** (blocker; `runner-endless-loads-never-a-hang`,
  `supervisor-endless-loads`, `regress-load-loop-hang`). The runner
  numbers every load, and a new number with some bytes in was life, so a
  retry loop on a load that fails its CRC (progress reaches done == total
  before the check) kept the game alive for ever. The quit grace ran from
  the last progress, so Close game showed Closing until a power cycle:
  the Qt launcher has no Force quit. Before this milestone it was a hang
  at 2 s. Fixed in the supervisor with `--load-deadline`. With the real
  runner in the sim at the defaults: a hang at 30.0 s after the last
  frame, Close game a quit_timeout at 30 s (within_s said 27.9), and the
  CRC-retry variant a hang at 30 s after 11,651 loads.
- **Close game, Restart, switching games and cancel could wait for ever
  on a game that keeps loading** (major): the same cap, in `quit_by`.
- **The tests missed the risky paths** (major): added endless loads
  (running, paused, Close game, Home then Close game), loads before the
  first frame, restart, Resume and a SIGSTOP pause mid-load, cancel
  mid-load, the log cut, tasks_max mid-load, power-off waits, and the
  real runner on a load-loop cart.
- **Loads in `wc_init` got no grace** (minor): the runner change and the
  launch rule above. A 3 s load before the first frame against a 1.5 s
  launch deadline now launches.
- **The run log wasn't cut during loads** (minor).
- **couchmix-system's power-off wait assumed 3 s** (minor): `within_s`.
- **tasks_max's SIGKILL didn't wait for a load** (minor): it uses
  `quit_by` too, so a game refused a thread mid-load saves and exits 0.
- **The doc's claims** (minor): the section above. Its part (d), the
  index numbers, is noted and not chased: the verifier found the two
  measure different things.

Not fixed:
- **The fork's `couchmix` lacks the m019 commits** (minor): moving it is
  a fast-forward to `da27a38`, and this run's rules don't allow pushing
  to `couchmix`. Until it moves, a new topic branch cut from `couchmix`
  would leave the six commits out, and a pin moved to it would drop them.
- **Nothing ran on the Pi** (minor): it did this time, below.

### Tests

| Suite | Where | Result |
|---|---|---|
| Runner (`couchmix-m019`, `da27a38`) | couchmix-sim | 43 headless, 5 uinput; `load_progress_test`'s new `wc_init` case fails on `aed4337` |
| Library | couchmix-sim | 363 pass, 9 skipped (need systemd); 372 in all |
| Scope (TasksMax, boot) | couchmix-sim-systemd | 22 |
| Bench, soak and sweep tests | couchmix-sim | 87 |
| `test_bench_bigload` | couchmix-sim | 6 |
| couchmix-system | m5-sim | 192, 19 skipped |
| Spike launcher | couchmix-sim | 8 and 58 |
| Launcher logic / headless | m5-sim | 505; 45, 12, 15, 11, 5, 6, 12 |
| `launcher/sim/run.sh real` | m5-sim | passes |
| Sim bench, Qt launcher, uinput pad, `--max-entry-bytes 600M` | m5-sim | 33 pass, 7 skipped, `stale_input_sigstop` fails as always |
| `big_loads` alone, default cap (`91b74eb`) | m5-sim | passes: 256 MiB stored 0.76 s, 256 MiB deflated 1.50 s |

On the old supervisor, with the new tests: the endless-load ones, the two
launch ones, the log cut, the real-runner load loop and tasks_max mid-load
fail. Restart, Resume and cancel mid-load passed before too; they're there
for coverage. The SIGSTOP one fails if the paused time isn't taken out.

### On the Pi

Other sessions were testing their games on the console all evening (a
launch every few minutes from 18:47), so the run waited for ten quiet
minutes, which came at 22:07. Before deploying I saved the Wi-Fi
connections, the devices, the Bluetooth pairings, the profiles, the
settings and the free space.

- **Deploy:** the first one stopped at copying the runner: another
  session launched a game during the build, and `cp` onto a running
  binary fails ("Text file busy"). `1565a61` puts the new one beside it
  and renames it over. The second deploy (22:21, `1565a61`) built
  `da27a38` and restarted all five services; `system_start` says runner
  `da27a38f`, spike, launcher and system `1565a61`, and the supervisor
  started with `load_deadline` 30.
- **The bench** (`checks --pad uinput`, the 37 checks of the last run plus
  `big_loads`, `bench-20261007-222132`): 35 pass, `stale_input_sigstop`
  fails as always, `pairing` and `multi_pair` need the fake backend. Next
  to milestone 018's run (`bench-20261006-231705`): Home to the menu
  painted p95 26.8 ms (SIGSTOP) and 23.5 ms (coop), against 28.8 and
  14.9; the hang ended 2.03 s after its last frame, as before; quit
  176 ms (154); restart_game 402 ms (413); the launcher back in 1.31 s
  (0.98), the supervisor in 1.31 s (1.31).
- **`big_loads`, the console as shipped** (256 MiB cap): its first run
  above counted both 256 MiB loads together, since they're the same size
  (`91b74eb` fixes that). Run again (`bench-20261007-223342`):

  | | Pi | Sim |
  |---|---|---|
  | Stored 256 MiB, cold, main thread | 2.82 s, 4 progress records | 0.76 s |
  | Deflated 256 MiB, cold, main thread | 3.21 s, 4 records | 1.50 s |
  | Home during the second load | 2.92 s before its end; suspended 4 ms after it; resumed, first frame 19 ms later | 1.22 s; 1 ms; 25 ms |
  | Main thread's peak (VmHWM) | 370 MiB | 429 MiB |
  | From a WASI thread, 256 stored + 600 deflated | 6.83 s, 449 frames meanwhile, longest gap 22 ms, 721 MiB, in a scope with MemoryMax=1G | 1.76 s, 29 ms, 765 MiB, no scope |
  | Hang cart | ended 2.05 s after its last frame | 2.02 s |
  | Load-loop cart | a hang 30.01 s after its last frame, "loading for 30.0s without a frame", 9,307 loads | 30.03 s, 11,851 loads |

  Both main-thread loads are past the 2 s heartbeat deadline on the Pi.
  The plan's "stored 256 MiB about 4 s" was the 6 GB cart's whole launch,
  the runner's start included; the load alone is 2.8 s.
- **`big_loads` with 600 MiB:** the supervisor was started once with
  `--max-entry-bytes 600M` (a drop-in, `zz-m019-bench.conf`, removed
  after, with a restart back to the shipped arguments).
  `bench-20261007-223628`: the stored 256 MiB asset in 2.83 s and the
  deflated 600 MiB one in 7.61 s, both cold; Home went in 7.29 s before
  the end of the second, the suspend came 4 ms after it and Resume gave a
  frame in 25 ms; the game ended only at the bench's Quit. The runner's
  peak was 714 MiB. The scope's memory.peak reached 1024 MiB, which is
  the page cache the cold reads filled, taken back at MemoryMax: nothing
  was killed.
- **The sweep** (`sweep-20261007-224025`, `--source url --sound pipewire
  --pad uinput`, Planetoid left out for Chris's save): the same as
  2026-10-06's. 16 carts play at 60 fps, first frames 0.31-0.52 s
  (0.29-0.46 then), Home and Resume 19-24 ms; the two ABI 3 carts are
  refused as expected. snowline's input registered twice this time (once
  then). Its first try was stopped on its first cart: the sweep has no
  list of its own to skip Planetoid, so `--only` names the other 18, as
  the last run must have.
- **The soak** (`soak-20261007-225039`: `soak.py run --hours 0.5 --seed 1
  --pad uinput --scale 3 --kill-until 0.5`, then `soak.py clean`): 309
  actions in 30 min, 31 samples. Less clean than 2026-10-06's (314
  actions, none failed), for two reasons that aren't this milestone's:
  - It played Planetoid. The soak's default list has it; 10-06's run named
    its carts without it, and this one should have. Its one hang (20 min
    in, no frame for 2.0 s, the main thread spinning) is Planetoid
    v0.5.0's own (milestone 010). Chris's Planetoid is the GitHub one
    (`49fe281d`), a different game: its save wasn't touched. The soak's
    copy left a save under Chris's profile, which I removed.
  - The console wasn't the soak's alone. At 17 and 19 min another
    session's script quit the soak's game and launched one of its own
    carts, and from 23 to 27 min the real Pro Controller was connected
    and pressing Home. The 8 failed plays all line up with those.

  Otherwise it matches: launch p50 399 ms (404 on 10-06; milestone 010:
  401), Home p50 22.1 ms and p95 28.6 (19.9 and 27.0), Resume 3.4 ms
  (3.3), Quit 102 ms (103), Restart 532 ms (509). Home's p95 went over
  30 ms in one 8-minute window (31.8; 10-06 had 30.8). Saves: 3 written,
  none failed. No OOM kill, no restart but the soak's own, 50-54 °C,
  never throttled, logs 15 MB against the 230 MB bound.
  - couchmix-input's PSS was flagged, 22.5 to 57.8 MB. It was flat at
    23 MB until the Pro Controller connected at 22.8 min, then grew 8 MB a
    minute for four minutes and stayed at 58-59 MB after the pad left.
    Nothing in couchmix-input changed in this milestone. Worth its own
    look.
  - The launcher's PSS isn't judged (lives of 14 min, as before). It
    started at 200 MB, against 152 MB on 10-06, and I didn't look into
    why.
- **A real cart:** the last thing on the console was another session's
  stackrobats build. It sent progress for a 39 MiB load in `wc_init`
  before its first frame (0.86 s), which is `da27a38` at work.
- **Left as found:** the Wi-Fi connections, the devices, the Bluetooth
  pairing (the Pro Controller), the profiles (Player 1 and Chris, Chris
  active) and the settings are as they were. The supervisor's drop-in is
  gone, and the bench's big carts were deleted after each run. The sweep's
  results (110 MB, mostly its recordings) stay, as every sweep's do.
  104 GB free.
- **Running:** runner `da27a38`, spike, launcher and system `1565a61`
  (its bench file is `91b74eb`'s, copied for the rerun; nothing else
  differs), all five services active, idle, the screen on with its
  15-minute timer, light. The pairing screen is up over home: no
  controller is connected, and the launcher opens it then. Another
  session was launching its carts again by then.

### Left

- **The fork's `couchmix`**: fast-forward it to `da27a38` (six commits, no
  merge), then point the pin's comments at it. Needs the user's go-ahead.
- **The one-file cap** stays 256 MiB. The plan's 600 MiB criterion holds
  only on a supervisor started with `--max-entry-bytes 600M`; raising the
  cap is the user's call (milestone 003's reason for it, the reference
  host dropping bigger assets, still stands). The user raised it to
  512 MiB on 2026-10-08 (MILESTONE_003's Decisions), and `big_loads`'
  second asset is a deflated 512 MiB one on the console as shipped.
- **Threaded carts** are refused by the validator, so the worker fixes
  wait for that to change. Worker loads send no A lines. Since
  2026-10-08 the validator takes them (MILESTONE_003's Decisions); worker
  loads still send none.
- **Close game on a stuck game** still shows Closing for up to 30 s:
  the launcher has no Force quit (milestone 014).


## Follow-ups, 2026-10-08

The user's calls after this milestone, built on
`claude/repo-overview-648ee9`:

1. **One file in a cart may be 512 MiB** (256 until now): `validate.CAPS`,
   and through it the supervisor's `--max-entry-bytes` default, the fetch
   precheck and `big_loads`' second asset (`578fd6d`; MILESTONE_003's
   Decisions).
2. **Threaded carts are taken**, as the runner runs them (`578fd6d`, then
   `8a7c65e` after the review): `wasi.thread-spawn` with
   `wasi_thread_start`, and an imported memory that's shared, whose
   maximum counts against the budget at install and at launch. A cart
   without threads may import its memory too, under any name. What the
   runner can't run is still refused, each case run against it in
   `ThreadsRealRunner`; the one refusal that's the console's own is a
   second memory beside an imported one.
3. **A claim on the Pi** (`2906568`, `8a7c65e`): `spike/pi/claim.sh`
   writes `~/couchmix/claim.json` (who, what, until). The deploy scripts,
   the bench, the soak, the sweep and `run-milestone.sh` wait while
   someone else holds one; `--who` is yours, `--no-wait` gives up. The
   repo's `CLAUDE.md` tells sessions to claim it.
4. **couchmix-input's memory was a leak** (`c14aa6e`): Debian trixie's
   python3-evdev 1.9.1 keeps about 90 bytes of every event `read_one()`
   returns, and the silence watchdog read every motion-sensor event, about
   1,600 a second from a Pro Controller: 8 MB a minute, never given back.
   It reads the sensor node with `os.read` now, and couchmix-input no
   longer imports evdev, which also saves the 8 MB the import cost.

### The review

Five confirmed findings, all minor. Fixed, with tests that fail without
them:
- **The `env.memory` rule refused threaded carts the runner plays**, and
  so did the rule that only a threaded cart may import its memory (a
  wasm32-wasip1-threads build that never spawns a thread is one). The
  runner builds an imported memory under any name, threads or not, so
  both rules went. The runner on the sim, at `da27a38`: `env.mem`,
  `js.mem` (not exported), and no threads (shared, not shared, no
  maximum, from `wasi`) all play; a threaded cart's memory from `wasi`
  fails to link, since the runner makes that `thread-spawn` alone, and
  is refused. A memory beside one the module defines runs too (V8 has
  multi-memory) and stays refused, as the console's rule.
- **Games refused under the old rules stayed refused**, with the old
  reason and only Delete. At start the supervisor now puts back to
  Download a refusal today's rules may take (`validate.refusal_lifted`):
  a file or cart over a cap that's higher now and under today's, or the
  old texts about imported memory and `wasi`. One refused by today's
  rules isn't, so a game refused again stays refused. None of the Pi's
  20 games needed it.
- **`launcher/deploy.sh` and `system/deploy.sh` didn't wait for a
  claim**, though both restart services: they do now.
- **The suggested `<who>` could be shared** by agents in one worktree,
  who then don't wait for each other: `CLAUDE.md`, the README and
  `claim.py` say it's one agent's alone (branch plus task). `try_take`
  still lets a renewal shorten a claim: with a name of one's own, that's
  yours to do.
- **A detached run had no name**: `systemd-run` doesn't pass the shell's
  `COUCHMIX_WHO`, so README step 5's `run-milestone.sh` would wait out its
  own session's claim and then run unclaimed. `run-milestone.sh` takes
  `--who`, waits before it starts and before the KMS baseline, and passes
  the name to the bench; step 5 shows it. Without a name the tools still
  wait rather than run, as asked.

### Tests

| Suite | Where | Result |
|---|---|---|
| Library | couchmix-sim | 396, 9 skipped (need systemd) |
| Bench, soak, sweep, `test_bench_bigload` | couchmix-sim | 93 |
| `test_pi_claim` | Mac | 27; in the sim 26, the spike's deploy needs git |
| couchmix-input | sim and Mac | 69 on the Mac (5 sim-only skipped), the full suite 16 times in the sim (`c14aa6e`) |

### On the Pi

Claimed as `repo-overview-648ee9/m019-followups` from 04:09 to 04:26,
then released. Before deploying I saved the Wi-Fi connections, the
devices, the Bluetooth pairing, the profiles, the settings, the
supervisor's status and the free space.

- **Deploy** (04:13, `8a7c65e`): the runner was up to date (`da27a38`);
  all five services restarted, and `system_start` says spike, launcher and
  system `8a7c65e`. Reconcile lifted no refusal: the three unplayable
  games are refused for their ABI.
- **couchmix-input:** the old process was at 68 MB RSS, 59 MB PSS (the
  soak's Pro Controller). The new one starts at 24 MB, without evdev
  mapped. The bench's fake Switch pad (uhid through hid-nintendo, its IMU
  streaming about 300 reports a second, more than the real pad's 210)
  connected twice for 60 s: RSS 24,192 to 24,336 kB, where the old code
  grew 8 MB a minute. After everything below, 24,384 kB.
- **A threaded cart through the console:** served from 127.0.0.1, added
  by URL, installed in 5.4 s (`threads`, imported shared memory, 1 GiB
  maximum). Its spawned thread loaded a deflated 128 MiB asset through the
  worker path: "LOAD OK" 1.0 s after the launch. Home painted in 20 ms,
  Resume gave a frame in 19 ms, Quit ended it ("quit", peak 194 MiB, 11
  tasks), and it was deleted with no save left.
- **`big_loads` at the new cap** (`bench-20261008-041810`): the stored
  256 MiB asset in 2.83 s and the deflated 512 MiB one in 6.68 s, both
  cold, on the main thread; Home 6.4 s before the second ended, suspended
  4 ms after it, Resume's frame in 19 ms; VmHWM 623 MiB of the 1 GiB. From
  a WASI thread: 6.83 s, 450 frames meanwhile, longest gap 22 ms,
  717 MiB. The hang cart ended 2.03 s after its last frame, the load-loop
  one 30.04 s.
- **The library and launch checks** (`bench-20261008-042058`, 19 of
  them: Home and Resume both ways, Home over the library, Close game,
  paused not hung, Quit, launch progress, Restart, force quit, hang, the
  crash count and Play anyway, malformed, the launch deadline, OOM, GL,
  cancel, playtime): all pass. Home to home painted p95 26.1 ms (SIGSTOP)
  and 23.9 ms (coop), quit 178 ms, restart 387 ms, the hang 2.02 s.
- **Not the console's alone:** another session launched its
  `stackrobats.wasc` at 04:14, under the claim, and quit it at 04:16,
  during the fake-pad run (which presses nothing). Sessions in other
  worktrees don't have `CLAUDE.md` or the claim until this branch is
  merged.
- **Left as found:** the Wi-Fi connections, the devices, the Bluetooth
  pairing (the Pro Controller), the profiles (Player 1 and Chris, Chris
  active), the settings, the pause mode (coop) and the library's 20
  games. The test cart, the bench's games and carts and my files in
  `/tmp` are gone. Idle, the pairing screen over home as before (no
  controller connected).
- **Not cleaned up:** a `pw-record` left by 2026-10-07's first sweep try
  (`sweep-20261007-223920`, stopped on its first cart) has been recording
  since 22:39 into that directory's `apitest.wav`: 3.6 GB at 04:06, about
  0.7 GB more an hour. Stopping it was refused to this session; it needs
  `kill` on the Pi and the file deleted. `cart_sweep.py` stops its
  recorder on an exception or Ctrl-C, not when it's killed (SIGTERM, or a
  dropped ssh), which is how this one was left.

### Left

- The stray `pw-record` above, and `cart_sweep.py`'s recorder on a kill.
- A thread's asset load still sends no A lines, so a main thread that
  waits on a long one is a hang at 2 s.
- The launcher's power button reader still reads through python-evdev's
  `read_one()`: the same leak, a few events a press.
