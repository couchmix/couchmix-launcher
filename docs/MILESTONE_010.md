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

- **The pin:** the fork's `couchmix` is at `2cc06cd`, a fast-forward from
  `7c41c71` that only merges `v4-quit-fade`'s two new commits; this branch
  pins `7c41c71`. Bump `spike/sim/Dockerfile` and `spike/pi/setup.sh` and
  rebuild the images before the Pi's second run.
- **Planetoid:** a release of the fixed cart on the examples fork and a
  `carts.json` bump. The Pi's 8-hour run uses v0.5.0's and will probably
  hang in it.
- **On the Pi:** none of these fixes has run there; the 150 ms nudge comes
  from sim timings. The second, 2-hour run needs the new pin deployed.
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
