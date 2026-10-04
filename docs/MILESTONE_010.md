# Milestone 010: A night of play

Every check so far runs for seconds or minutes. A console stays on for
days, so this milestone runs the Pi unattended for 6-8 hours of constant
use and watches for what only time shows: leaks, growing logs, slowdowns,
stuck states and lost saves. Then it fixes what it finds.

## Design under test

**`spike/bench/soak.py`** runs on the Pi under `systemd-run`, against the
real services. It picks actions at random, with fixed seeds so a run can be
repeated:

| Action | Roughly |
|---|---|
| Launch a v4 cart (probe, the Defold examples, the WAT games) and play it 20-120 s, with a uinput pad pressing buttons and sticks | most of the time |
| Home, then Resume | every game, 1-5 times |
| Browse library over the paused game, then Resume from its tile | sometimes |
| Restart game | sometimes |
| Quit, or Force quit | each game ends one way |
| Add a cart by URL from a server on the Pi, uninstall it, add it again | every ~20 minutes |
| Unplug a uinput pad and plug it back, mid-game and in the library | every ~10 minutes |
| Kill the launcher (SIGKILL) | every ~30 minutes |
| Kill the supervisor | every ~90 minutes |

Each action has a deadline. One that misses it is a failure, recorded with
the state of every service.

**Sampled every 60 s:**
- each service's memory (PSS), open files and threads: the supervisor,
  launcher, couchmix-input, couchmix-system, couchmix-bt, labwc and PipeWire;
- the size of `results/` and `runs/`, and free disk;
- temperature and throttling;
- the launcher's dropped frames and the game's frame times;
- save writes and their failures;
- unit restarts and failures, and kernel OOM kills.

**The summary**, `soak.md`:
- a trend for each series, where a slope over the run's last 2/3 above a
  threshold flags a leak;
- every failed action;
- every save that failed or went missing;
- how the action latencies changed between the first and last hour.

## Tasks

1. `soak.py` and its summary.
   - Built and tried in the sim for 20 minutes.
   - It should catch a planted leak: a test service that grows by 1 MB a
     minute.
2. **The run on the Pi:** 6-8 hours, started detached so it outlives the
   ssh session. Each result is cross-checked with the services' own logs.
3. **Fix** what it finds, with a test for each. Runner bugs go on the
   fork's `couchmix` branch, as before.
4. **A second, shorter run** (2 hours) to confirm the fixes.

## Success criteria

- No series grows without bound: memory, open files, threads and logs
  level off.
- No missed deadlines, lost saves or stuck states. Any that happen are
  fixed and gone in the second run.
- Home stays under 30 ms at p95, from the first hour to the last.

## Out of scope

- Real Bluetooth pads: the run uses uinput pads.
- Thermal limits under a heavy 3D game: Defold's examples are light.

## Fixes from the sim trials

Three sim trials of the soak, in the systemd sim with a uinput pad,
found three problems before the Pi's run:

| Trial | Length | Flagged |
|---|---|---|
| base: `--scale 20` | 21 min, 894 actions | a quit that timed out; 3 launcher freezes without a clear frame |
| A: kills every 30 s | 4 min, 129 actions | 3 freezes without a clear frame |
| B: `--scale 1`, the supervisor killed every 15 min | 45 min, 482 actions | Planetoid hung; 2 freezes without a clear frame |

Each was fixed on its own branch, with a test that fails before the fix
(all but the freezes after a supervisor kill, which are the soak's own
doing, below), and the three are merged on `m10-fixes` with milestone 011's items 1 and
2 (see MILESTONE_011.md). The runner's fixes are on the fork's `couchmix`
at `7c41c71`, the new pin.

### The launcher freezing without a clear frame

When a game goes in front, the launcher draws one clear frame and then
freezes, so a later Home raises a clean window. When that frame never
came, a 300 ms fallback froze it anyway (`freeze_without_clear_frame`).
Underneath every case: a frame of the launcher's still waiting for its
frame callback when the game's window covers it never gets one, because
wlroots sends none to a hidden surface, and Qt Wayland holds the next
update request until that callback. Three things put a frame in flight
there:

1. **The refocus race** (base, 840 s and 1208 s). A restarted launcher
   handed the focus back to the game with its own detached `wlrctl`. A
   Home 10-20 ms after its first frame raised the menu, and the `wlrctl`
   landed 150-240 ms later and put the game over it: a frozen game with no
   menu, and the next Resume fell back.
2. **The new-pad bar** (base, 556 s). The sim's window is resized at
   start, which started the hidden new-pad card's 1 s width animation. A
   launch inside that second left it running under the Home menu, a frame
   every refresh.
3. **A Resume during the menu's 220 ms fade-in,** with no restart at all.

The fixes (`m10-launcher-freeze`):
- The supervisor has a `refocus` command: it focuses the game only if it's
  running and not held below the launcher, under the same lock as Home.
  The launcher sends it instead of running `wlrctl`, and falls back to
  `wlrctl` when an older supervisor refuses it.
- If no clear frame has come 150 ms after the game went in front, the
  launcher posts an update request straight to the window, past Qt
  Wayland's hold (`clear_nudged`). Qt draws the frame and swaps it after
  its 100 ms wait, on the render thread. The fallback moved to 450 ms.
- `NewPad.qml` animates the bar only while the card is visible.

Same load, base and fix, in the systemd sim:

| Case | Base | Fix |
|---|---|---|
| Kill under a game, Home 0-10 ms after its first frame, Resume | 17/24 fell back (menu covered 15 times) | 0/24, clear in about 4 ms |
| Kill in the library, launch at once, Home, Resume | 10/20 | 0/20 |
| Resume 50 ms into the menu, no kill | 19/20 | 0/20, about 260 ms |
| Ordinary Home and Resume | 0/20 | 0/20 |

Tests: `test_launcher_ui` (`test_a_restart_under_a_game_asks_the_supervisor_for_the_focus`,
`test_a_resume_under_a_frame_in_flight_freezes_on_a_clear_frame`,
`test_the_new_pad_bar_never_animates_unseen`), the supervisor's `Refocus`
and `RaiseHold.test_refocus_leaves_a_held_game_below`, and a `drive.py
systemd` check that presses Home the moment a restarted launcher draws,
then Resumes.

**Freezes after a supervisor kill, the soak's own** (all five in trials A
and B; 8 of 8 fall back on both base and fix in a focused test). The soak
launches a game from its own socket before the launcher has reconnected
to the new supervisor. The game covers a launcher still showing the
library, Qt marks the window unexposed, and nothing can draw until the
next Home, which may show the stale library for a frame. A player can't
launch while the launcher is disconnected, so the launcher isn't changed
for it: since the review (below), `kill_supervisor` waits for the
launcher's first command to the new supervisor (`list`) before the soak
goes on.

### Planetoid's hang

Planetoid's own bug: three of its enemy scripts can loop forever in Lua
right after the player uses hyperspace. Mutants, baiters and swarmers
pick a point near the player with

```lua
repeat
    r = vmath.vector3(math.random(-ERR, ERR), math.random(-ERR, ERR), 0)
    pos = data.playerpos + r
until data.onscreen(pos, -8)
```

Hyperspace moves the player up to 960 px in one frame on a 240 px screen,
and the camera closes half the gap a frame. A chase that starts in those
frames finds no on-screen point within 48 px of the player, so
`wc_render` never returns. The soak's pad presses X often, and X is
hyperspace.
- **Evidence:** at the hang, the main thread was runnable inside V8's JIT
  code for the cart and all 32 other threads asleep (gdb and
  `/proc/<pid>/task`). In trial B the frames stayed at an even 19.7 ms up
  to the last one. A logging build printed the hyperspace, then "chase
  stuck" with the player 89 px past the screen's edge, and froze. In the
  sim with hyperspace on a key, the release cart hung in 6 of 7 runs
  (61-240 s), on `d127dc9` and on `550cc08` (before the clock change);
  without hyperspace, or with no input, it never did; the fixed cart ran
  480 s five times.
- **The fix:** in a fork of the examples,
  `criccomini/wasmcart-defold-examples`: topic branch
  `planetoid-chase-hang` (`b373e7c`) and `couchmix` (`4548aff`, upstream
  `e7753c6` plus the topic). `data.near_player(err, m)` tries 16 random
  points, then takes the on-screen point nearest the player. The rebuilt
  cart (bob 1.13.2, the release's own engine) has sha256
  `69cc68d59cef361b8e1a7c8d34206d479ba884ffae7d8e84741bcc8ef1a7ab7c`.
  `tests/planetoid_chase_test.lua` runs the three scripts under Lua 5.1
  with stand-ins for Defold: 12 cases never return before, all 30 pass
  after.
- **Not released:** the cart isn't published anywhere, and
  `spike/bench/carts.json` still lists v0.5.0's. It needs a release on the
  fork and a `carts.json` bump. The trial below swapped the rebuilt cart
  into its soak cache by hand.

### The slow quit

Base's `quit_timeout`: one game in 64 took longer than the supervisor's
3 s to exit after SIGTERM, with its save already written. The stall is in
node's teardown at process exit, after the save and every SDL and GL
teardown. Disposing the isolate frees the heap's pages into V8's memory
pool, whose release task, on a worker thread, posts itself again 8 s out
just as node's platform tells its delayed-task thread to stop. If that
post lands after the stop has closed the other timers, the thread's loop
stays up 8 s and `exit()`'s static destructors wait to join it. Caught
once in a sim soak: 8.13 s, main in `uv_thread_join` under
`~NodePlatform`, the delayed-task thread in `epoll_pwait(timeout=8000)`.
V8's wasm code cache re-posts itself 1682-1976 s out (milliseconds read as
seconds), which would stall an exit for half an hour if it raced the same
way. The rate: 1 in 64 in base, about 1 in 520 in sim soaks, 0 in about
2,900 plain Home and Quit loops.
- **The fix, in the runner:** fork topic branch `v4-exit-no-teardown`
  (`ce57cf7`, off upstream `main`), merged into `couchmix` at `7c41c71`.
  `main()` runs the player, flushes stdio and calls `_Exit()`, so node's
  static teardown never runs. The save, audio, GL and `SDL_Quit` all
  happen first, in the same order.
- **Test:** `test/exit_test.py` holds the join of node's delayed-task
  thread for 20 s with an `LD_PRELOAD` shim, SIGTERMs the player, and
  wants an exit within 2 s, code 0, and the save on disk. Before: still
  running after 2 s, in that join. After: 0.016-0.018 s.
- **Sim:** two 1-hour pad-less soaks with the fixed runner: 358 quits,
  the slowest 0.167 s, no `quit_timeout`.
- The node and V8 bugs themselves aren't reported upstream.

### The kill record says what the threads were doing

Both investigations needed gdb to tell whose bug it was, and the Pi has
none. Now a kill for a hang, a launch timeout or a quit timeout carries
`threads` in `events.jsonl` (`threads_of`): the main thread's state, wait
channel and CPU time, the states and wait channels counted, the threads
running, and each thread as "name state wchan" (64 at most). A main
thread running with no wait channel is the cart spinning; one asleep is
the runner or a library waiting. The bench's `hang` check now wants its
spinning cart's main thread running. The two branches each added a
version of this; the merge keeps one. Tests:
`test_library_supervisor.HangThreads`, `ThreadsOf`, `QuitTimeout`, and
`LaunchDeadline` (asleep, not spinning). `soak.md` doesn't show it yet.

### The trial on `m10-fixes`

20 minutes in the systemd sim with a uinput pad, `--hours 0.34 --scale 12
--play 10,40 --plant-leak 1 --sample-every 10 --seed 1`, on the images
rebuilt at `7c41c71`, with the rebuilt Planetoid in the soak's cache: 486
actions, none failed; 7 launcher kills and 2 supervisor kills; 33
launches (Planetoid twice, about 80 s of play); 39 games ended, 31 by
Quit or Restart and 8 by Force quit; 7 saves written, none missing.

- **Flagged:** the planted leak (60 MB/h; it should be) and one
  `freeze_without_clear_frame`. That one is the supervisor-kill case
  above: the new supervisor started at 12738.515, the soak launched at
  12738.694, and the launcher's first `list` to the new supervisor came at
  12739.002, after the launch. The nudge fired at 163 ms and couldn't help
  an unexposed window. The second supervisor kill, with a game running,
  left no freeze.
- **Gone:** no `quit_timeout` (quit p95 178 ms, from Home's menu) and no
  hang. One nudge in the run, the freeze's.
- Home p95 was 26.9-28.4 ms in every 5 minutes, under the 30 ms limit.
- The launcher's and the supervisor's trends aren't judged: the kills
  leave no life long enough (as the README says of `--scale 12`).

### Suites on `m10-fixes`

The runner's merge was tested in a worktree of the fork's `couchmix`
before the push; everything else ran on `m10-fixes`, on `couchmix-sim`,
`couchmix-sim-systemd`, `m5-sim`, `m5-sim-systemd`, `couchmix-dev-base`
and `couchmix-dev` rebuilt at `7c41c71`.

| Suite | Where | Result |
|---|---|---|
| Launcher logic; couchmix-system | the Mac's Python | 232; 98 (1 skipped) |
| The sweep's tests; the bench's log reader | the Mac's Python | 17; 5 |
| The soak's tests (`test_soak`) | the Mac; `couchmix-sim` | 62 (2 skipped); 62, after `RealSampler`'s flat process read 27 MB/h once while the library suite loaded the machine (the same flake the launcher branch saw) |
| Library (`run-library-tests.sh`) | `couchmix-sim`, no network | 259 |
| Launcher headless UI, Settings UI and power; end to end | `m5-sim` | 49; 12 |
| The stand-in's UI, library and `test_osk` | `couchmix-sim` | 50, 8, 46 |
| couchmix-system against the real runner | `m5-sim` | 31 |
| couchmix-input; with uinput | `m5-sim`; `couchmix-sim` with `/dev` | 31 (2 skipped); 2 |
| couchmix-bt | `cmbt-test` | 66 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests, `exit_test` and `quit_fade_test` among them | `couchmix-sim`, the merge's build, `/dev` | 35 |
| The bench without a pad | `m5-sim` | 14 pass, 11 skipped |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass, 7 skipped; passes |
| The uinput bench | `m5-sim` with `/dev` | 20 pass; `stale_input_sigstop` fails, as before |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 63, 4 skipped (they need a Pi) |

### The review of `m10-fixes`

On `m10-fixes-review`. Checked first: each fix's new tests fail on the
code before it (the supervisor's `FailureCount`, `HangThreads`,
`QuitTimeout`, `Refocus`; the three new `test_launcher_ui` cases; the
runner's `quit_fade_test` and `exit_test` on `d127dc9`; Planetoid's chase
test on `e7753c6`, 12 failed), and the fork's `couchmix` at `7c41c71` is
`d127dc9` plus exactly `v4-quit-fade` and `v4-exit-no-teardown` (patch-ids
match). The fade starts after the loop and before the save, so the save
doesn't wait for it, and only a quit fades: Home's pause was silent
already, and Force quit is SIGKILL. The launcher's nudge and refocus keep
the gate's rules (the trials logged no `hidden_frame` and no `slow_swap`).
Three fixes:

- **The soak's supervisor kill** (above): `do_kill_supervisor` now waits
  for the launcher's `list` in the new supervisor's `events.jsonl`, and
  fails the action if the launcher doesn't come back.
  `test_soak.EndingWell.test_a_supervisor_kill_waits_for_the_launcher`
  fails on `m10-fixes`.
- **A dev cart's failure count:** tied to its build (MILESTONE_011, item
  2).
- **The quit fade short of audio:** `quit_fade_test` was flaky, and the
  fade did run dry with too little queued (MILESTONE_011, item 1). The
  runner fix is on the fork's `couchmix` at `2cc06cd`. The pin is not
  bumped: this branch still pins `7c41c71`.

A trial with the supervisor killed every 45 s: the systemd sim with a
uinput pad, `--hours 0.25 --scale 12 --play 10,30 --every
kill_supervisor=45 --seed 2`, the runner from `2cc06cd` copied into the
sim image. 15 minutes, 381 actions, none failed; 16 supervisor kills, 4
of them in the library, each done once the launcher was back (1.44-1.60 s
after the kill); 6 launcher kills. No `freeze_without_clear_frame`, no
nudge, no `hidden_frame`, `slow_swap`, `quit_timeout` or hang. Quit p95
176 ms. One flag: Home p95 45.5 ms in the first 3:47, from three Homes of
37-58 ms just after kills; over the whole run Home p95 was 28.9 ms, and
the trial on `m10-fixes` had Homes up to 64 ms after kills too.

Suites on `m10-fixes-review`: the runner's 35 tests on `2cc06cd`'s build
(32, then the 3 uinput ones with `/dev`); library 262; `test_soak` 63 on
the Mac (2 skipped) and in `couchmix-sim`; launcher logic 232,
couchmix-system 98 (1 skipped), sweep and bench log reader 22, on the Mac; launcher
UI, Settings and power 49 and end to end 12 in `m5-sim`; the systemd
bench 19 pass, 7 skipped (`crash_repeated_restart` `[1, 2, 3]`, refused,
0; `restart_supervisor` counted 1) and `drive.py systemd`, all ok, in the
sim image with `2cc06cd`'s runner; `couchmix-dev` 63 (4 skipped) against
a dev image built from this branch.

### Still open

- **The pin:** bumped to `2cc06cd` on `main` (`7b27551`), after the review.
- **Planetoid:** a release of the fixed cart on the examples fork and a
  `carts.json` bump. The Pi's run (below) used v0.5.0's and hung in it
  eight times.
- **On the Pi:** none of these fixes has run there; the 150 ms nudge comes
  from sim timings. The second, 2-hour run needs them deployed. It can't
  judge the launcher's memory, though: that takes a life well past its
  first two hours of play, as in an 8-hour run with `--kill-until 0.25`.
- **Smaller:** `soak.md` doesn't show the kill record's threads. The bug
  is in upstream's `wasmcart-defold-examples` and probably the original
  Planetoid; nothing is filed, nor the node and V8 bugs behind the slow
  quit. Under `wtype`, SDL2's Wayland key handling segfaulted in about
  half the Planetoid runs on the first virtual key
  (`keyboard_handle_enter`); not looked at on the Pi. `drive.py`'s
  `place_kept_across_a_kill` fails when run twice in one container, base
  too. Not tested: the new-pad card closing (its bar sweeping to full) less
  than a second before a launch may still leave the bar's animation
  running, since disabling a Behavior doesn't stop an animation already
  under way; it would take a pad kept and a game launched within that
  second.

## The run on the Pi

`soak-20261004-013445`: `soak.py run --hours 8 --seed 1 --kill-until 0.5`
with the uinput pad, from 01:34, stopped after 6:38:48. It ran `main` as it
was when the soak was merged (`ec3d977`): the runner at `d127dc9` and
Planetoid v0.5.0, so none of the fixes above. 4,179 actions: 311 launches
of 12 carts and 6 hours of play, 1,252 Homes, 801 Resumes, 103 Browse
library, 46 Restarts, 218 Quits and 84 Force quits, 38 pad replugs, 19
rounds of add, uninstall and add again, and 7 launcher and 2 supervisor
kills, all before 4:30. 400 samples, a minute apart.

- **Trends:** one flag, the launcher's PSS at 3.38 MB/h (below). Every
  other service was flat: the supervisor 0.12 MB/h over three lives,
  couchmix-input, couchmix-system, couchmix-bt, labwc and PipeWire 0.00.
  Open files, threads and processes didn't move anywhere.
- **Failures:** 8, every one Planetoid v0.5.0's hang (above): 7 games
  ended by the supervisor with no frame for 2 s, and a Resume at 3:55:12
  with no frame after it. That game had hung too: the soak's recovery
  quit it, and it was killed 3 s after SIGTERM (`quit_timeout`, the run's
  only one). A cart spinning in Lua never gets back to its SIGTERM
  handler, so that's the hang, not node's slow teardown. Planetoid ran 28
  times for 28 minutes, and hung in 8 of them.
- **The launcher's freezes:** 3 `freeze_without_clear_frame`, the cases
  `m10-launcher-freeze` is for: one 2.2 s after a launcher kill (the
  refocus race), and two on a Resume from the game's page after Browse
  library, a frame in flight as the game covered the window. None made an
  action fail. Also 8 `slow_swap`, a frame drawn under the game on a
  Resume.
- **Saves:** 20 written, none failed, none missing or the wrong size.
- **Logs and disk:** the services' logs and `runs/` 17.8 MB at the end,
  0.35 MB/h (the bound is 230 MB); `runs/` held its 40; free disk fell
  0.8 MB/h. 48-53 °C, never throttled. No OOM kill, and no restart but the
  soak's own kills.
- **Latencies didn't move:** first hour and last, p50: launch 401 and 411
  ms, Home 15.6 and 16.3, Resume 3.6 and 3.3, Quit 111 and 114, Restart
  509 and 495. Home's p95 was 26.9-28.6 ms in every hour, under the 30 ms
  limit (one Home of 353 ms in the second hour). The launcher dropped 23.5
  frames per 1000 in the first hour and 9.6 in the last. Every game's
  median p99 frame time was 16.8 ms, in the first hour and the last.

### The launcher's memory

Settling, not a leak. The launcher's anonymous memory grows by 4-11 MB
over its first hour or two of play and then stays put.

**The Pi's samples.** The kills left the launcher eight lives. The first
seven (24-35 min) each started at 117-120 MB anonymous and grew 4-8 MB.
The last ran from 3:41 to the end, 2:58 and 1,993 actions without a kill:

| | Anonymous MB | |
|---|---|---|
| 3:41, its start | 117.7 | |
| 4:12 | 121.3 | steps of 1.7, 1.2 and 0.9 MB, each in a minute with a Browse library |
| 5:09 | 126.5 | a step of 3.6 MB: add, uninstall and add again (every tile rebuilt), and a launch |
| 5:35 | 129.0 | a step of 1.6 MB, with a Browse library |
| 6:38, the end | 128.7 | flat for the last 63 minutes |

Those last 63 minutes held 752 actions: 228 Homes, 21 Browse library, 53
launches, 3 add-and-uninstall rounds and 6 pad replugs. The Theil-Sen
slope over them is -0.30 MB/h anonymous and -0.37 MB/h PSS. File-backed
memory stayed at 117.3-117.4 MB throughout. Between the steps it grew
0-200 kB a minute, and not at all after 5:35.

The flag reads more into it than that. Its "184.7 to 199.1 MB" compares a
sample taken with a game running to one without: with no game, the
launcher's PSS is 5-8 MB higher, since a game shares its libraries
(4:27 and 6:39 are the life's only samples without one, at 194.0 and 199.1).
The slope compares like with like, but the judged window (4:11 on, after
the life's first 30 minutes) holds two steps and only an hour of plateau,
and the median slope of every pair in it is 3.38 MB/h.

The same samples, put through the soak's trend as they were, give 3.39
MB/h. Started at 2:00 instead, the 6-hour life `--kill-until 0.25` leaves
in an 8-hour run, and flat after their last, they give 0.00 MB/h.
Milestone 011's review read these again from the run's `samples.jsonl`:
the last 63 minutes' slopes, the two samples without a game and the last
life's 117.7 to 128.7 MB are as above.

**In the sim, with the launcher as it was on `main`.** Two ways, each
well past the Pi's last life:

- The systemd sim with the uinput pad and every service, the Qt launcher
  on labwc (Qt's GL on llvmpipe), `soak.py run --play 3,8 --scale 6
  --skip kill_launcher,kill_supervisor`, the launcher sampled every 30 s
  (`smaps_rollup`, `mallinfo2`, Python's objects). 2:01 and 5,024
  actions, none failed: 1,496 Homes, 119 Browse library, 365 launches,
  34 add-and-uninstall rounds and 69 pad replugs, 2.5 times the Homes of
  the Pi's last life and 3.8 times its rebuilt libraries. Its anonymous
  memory was 232-235 MB from the fifth minute on (it has 31 threads to
  the Pi's 9, most of them llvmpipe's, and each fills a malloc arena of
  its own in the first minutes), took one more step of 2.7 MB in malloc's
  arenas between 50 and 70 minutes, and was flat for the last 40 (-0.19
  MB/h), 234.7 MB at the end. The run's own summary flagged its PSS (5.87
  MB/h) and its dropped frames, both from the other containers on the
  Docker VM: PSS jumped 52 MB in one sample at 98 minutes, RSS unchanged,
  when two other sims running the same Qt libraries were removed (PSS
  splits a shared page between every process mapping it, across
  containers), and every game's p99 frame time rose with the launcher's
  drops in the last third.
- Headless, in `m5-sim` (the UI tests' driver: offscreen, Qt Quick's
  software renderer, the fake supervisor): 2,400 cycles of a launch, Home
  and Resume twice, Home, Browse library and Resume from the game's page,
  Restart every fourth, Quit or Force quit, a pad replug every fifth and
  a game removed and added back every seventh (every tile rebuilt, twice).
  That's 10,200 Homes, 2,400 Browse library and about 690 rebuilds:
  17 times the Homes of the Pi's last life, 45 times its Browse library.
  QML's GC was forced at each sample, after reading it.

| Cycle | Anonymous MB | brk heap | malloc in use, after GC | malloc free in the heap | JS heap |
|---|---|---|---|---|---|
| 0 | 64.7 | 30.4 | 25.8 | 7.5 | 1.6 |
| 100 | 73.8 | 38.0 | 28.1 | 14.3 | 2.0 |
| 200 | 74.9 | 38.2 | 23.4 | 18.7 | 2.8 |
| 800 | 75.0 | 38.7 | 28.6 | 14.5 | 2.2 |
| 1,600 | 76.4 | 39.1 | 23.7 | 19.1 | 2.8 |
| 2,400 | 76.6 | 39.2 | 28.7 | 14.0 | 2.8 |

**What it is.** Memory malloc keeps after a peak, not objects kept alive.
In the headless run the brk heap grew 7.6 MB in the first 100 cycles
while malloc's live memory grew 2.3 MB; from there to 2,400 cycles live
memory stayed at 23-29 MB (it swings a few MB from sample to sample),
Python's objects at 33,249-33,283, the JS heap at 2-3 MB, and
forcing QML's GC never freed more than 1.8 MB. What's left, 1.7 MB over
2,200 cycles and slowing (0.2 MB in the last 800), is the heap's free
space moving about: on this branch the same run read 74.5 MB at cycle 200
and 73.7 MB at 2,000, between 72.6 and 76.1, its brk heap 36-39 MB. On the
Pi, the steps came with a Browse library or a rebuilt library: the
screens that build the most at once (a tile per game, each with its
cover drawn into a layer, the game page's lists). The memory they free
goes back into the heap, not to the system, and the next peak reuses it.
Once the biggest peaks have been seen, nothing more is needed.

tracemalloc on the launcher, in a pad-less soak in the sim (55 minutes)
and under labwc against the fake supervisor (900 games in front in 11
minutes), found three things of Python's that grew: `toasts_said`
(below); what PySide keeps from `watch_swaps`'s `afterRendering.connect`,
568 blocks and 33 kB after those 900, slowing (0.2 a connect at the end),
and the same whether it connects a new bound method each time or one kept;
and the nudge's posted `QEvent`, about 25 bytes a nudge. The last two are
PySide's, tens of kB, and left as they are.

**Not capped.** `malloc_trim(0)` after 300 headless cycles gave back 4 of
the 11 MB, in 0.4 ms. In the GL sim (the pad-less soak) it gave back 60
MB, llvmpipe's threads' arenas, and 38 MB of it was back within 10
minutes. 11 MB is
0.3% of the Pi's 4 GB, and handing it back would turn the next peak into
page faults, during Home's 30 ms. Not worth it.

**Fixed on the way:**
- `Console.toasts_said` kept every toast the launcher ever showed, for the
  tests. Each pad unplugged, game force quit or game that crashes is one:
  96 in the Pi's last life, about 10 kB, but the list never shrank. It now
  keeps the latest 100 (`TOASTS_KEPT`).
  `test_console.test_the_toasts_kept_are_bounded`.
- The headless tests never ran `deleteLater`: `driver.py`'s pump called
  `processEvents()` outside any event loop, which leaves deferred deletes
  queued, so every delegate a Repeater dropped stayed alive, about 0.4 MB
  a cycle. The launcher itself runs `app.exec()`, where they run. The pump
  now sends them, and `close_launcher` closes each launcher once (a test
  that closed one itself left its cleanup a deleted object).
- `test_launcher_ui.test_hours_of_play_level_off` (new): 20 cycles of what
  the soak does to settle, then 30 more must grow the process's anonymous
  memory by under 3 MB and Python's objects by under 300. It measures
  0.4-0.8 MB and 85-94 objects (the fake supervisor's), and fails at 12.0
  MB with `deleteLater` never run, as a delegate kept alive would. It
  takes 24 s.

Suites on `m11-launcher-mem`: launcher logic 233 on the Mac; the headless
UI, Settings and power 50 and end to end 12 in `m5-sim`.
