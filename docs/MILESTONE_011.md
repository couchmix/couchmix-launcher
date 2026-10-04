# Milestone 011: Loose ends

Four items milestones 001-007 left open. Each one is small, but each is
something a player would notice or a console should do.

## 1. Sound fades on quit

Quitting a game cuts its sound mid-sample: an audible click, often with a
pop on HDMI (milestone 001, still open in MVP_STATUS G).
- **Fade:** on SIGTERM (Quit, Restart, Shut down), the runner fades its
  output to silence over about 50 ms before it closes SDL's audio device.
  Same on Force quit when the game is paused and silent anyway: nothing to
  fade.
- **Save first:** the fade must not delay the save, which is written first.
- **Proof:** a recording of the HDMI sink (milestone 006's method) shows no
  step at the end. So does the runner's audio-flow test, with SDL's disk
  driver.
- **Where:** a fork topic branch, merged into `couchmix`.

## 2. The failure count survives a restart

After three failed launches in a row, a game is blocked until the player
chooses Play anyway. That count is in the supervisor's memory, so a
supervisor restart (or a reboot) clears it, and a game that crashes the
supervisor's host can loop.
- **Store:** the count goes in the game's library record, written through
  the store's writer thread like everything else. Dev carts get a small
  state file.
- **Clear:** a successful launch (a first frame plus 10 s running) clears
  it, as Play anyway does.
- **Tests:** the supervisor's tests, plus a bench check that kills the
  supervisor between failures.

## 3. TasksMax that something exercises

Each game's scope sets `TasksMax`, but nothing has checked it is right.
- **Measure:** the runner's thread count under load, from V8's platform
  threads, SDL's audio and the save writer, on the Pi with the heaviest v4
  cart.
- **Set:** the limit with headroom.
- **Test it holds:** a test runner build or helper that spawns threads
  until refused, and the supervisor records `tasks_max` as the reason (or
  the crash), with the launcher's sentence.

## 4. Boot time

Restart takes about 33 s from the press to the launcher, 18.4 s of it
after the kernel starts (milestone 006).
- **Profile:** `systemd-analyze` and `critical-chain`, the console's own
  marks (labwc up, services up, first frame), and the getty wait for network
  addresses suspected in milestone 006.
- **Cut** what isn't needed: waits for network, unused services, slow units
  before the user session.
- **Target:** the launcher on screen within 12 s of the kernel starting.
- **Measure** with two real restarts on the Pi.

## Success criteria

- No click on quit, by recording.
- The failure block survives a supervisor restart and a reboot.
- TasksMax is set from a measurement, and hitting it ends in a reason, not
  a hang.
- Boot to launcher at 12 s or less after the kernel, or the reason it can't
  be.

## Results so far

Items 1 and 2 are done in the sim, on branch `m10-fixes` with milestone
010's fixes (`m11-fade` needed no Couchmix change; `m11-failures` is
merged). Neither has run on the Pi yet: the Pi was busy with milestone
010's long soak. Items 3 and 4 wait for the Pi, since both are
measurements there.

### 1. Sound fades on quit

- **What already faded:** Home, then Quit, Restart, Shut down or Force
  quit. Home pauses the game first (SIGUSR1, the default pause mode), and
  the pause code fades over 10 ms, so the game is silent before SIGTERM or
  SIGKILL arrives. Milestone 001's click predates that fade.
- **What clicked:** SIGTERM while the game is playing. A supervisor `quit`
  without Home (the bench, the sweep), `couchmix-dev` stopping a game,
  systemd stopping the scope, the supervisor reaping an orphan after a
  restart, and the runner's own exits (Escape, window close, a crash).
  `main.c` saved and then closed SDL's audio device mid-wave.
- **The fix, in the runner:** fork topic branch `v4-quit-fade`
  (`3f5f808`, off `couchmix`, where the pause fade lives), merged into
  `couchmix` at `58c3367`. A stop step in `src/audio_mix.h` fades over
  50 ms, then plays 25 ms of silence for whatever the device still holds.
  The fade starts as the main loop exits, before the save, so it plays
  while the save is written; after the save, the runner waits for it (275
  ms at most) and closes the device. The save lands 4-19 ms after SIGTERM,
  as before. A playing game now exits 150-165 ms after SIGTERM, up from
  about 70 ms; the supervisor allows 3 s.
- **Proof, by recording the last 200 ms** (the step is the largest jump
  between samples; a clean 480 Hz tone moves 0.0157 at most):

| Case | Before | After |
|---|---|---|
| SIGTERM while playing, SDL's disk driver | step 0.219, at full level to the end | 0.0157, to silence in 47.5 ms |
| Supervisor `quit` without Home, sim | 0.232 | 0.0157, 50 ms fade |
| Real PipeWire, a null sink named like the Pi's HDMI sink, its monitor recorded | 0.242 | 0.0157, 50 ms fade |
| Home, then Quit, Restart or Force quit | silent | unchanged |

- **Tests:** `test/quit_fade_test.py` (new) records a sine cart that also
  changes its save every frame, ends it three ways, and checks the step,
  a silent last block, a fade of at least 30 ms when it was playing, and
  the save on disk within 50 ms of SIGTERM. It fails on the old runner
  (step 0.219). `test/audio_fade_test.c` covers the stop step. Both pass
  in the merged runner's 35 tests.
- **Left for the Pi:** the bench's `audio` check ends by quitting a
  playing game, so its HDMI recording after the pin bump should show no
  step. Whether the TV pops when PipeWire suspends the idle HDMI sink a
  few seconds later needs ears; a monitor recording can't hear it, and
  the runner can't fix it. SIGKILL of a playing game still cuts, but in
  practice that's a hung game, already silent, or one that ignored SIGTERM
  for 3 s.

### 2. The failure count survives a restart

- **Cause:** `Supervisor.failures` was a dict made empty at start. Also, a
  game that took the supervisor or the console down never reached
  `wait_game`, so it was never counted at all.
- **The fix** (`couchmix_supervisor.py`, `library/store.py`): a library
  game's count is in its record (`failures`, `launch_pending`), written by
  the store's writer thread; a dev cart's is in
  `<results>/dev-failures.json`, written atomically by the same thread.
  Counts are read at start, after the library is reconciled, before the
  first reply. Each launch is marked pending on disk until it works or the
  game exits, and a pending launch found at start counts as a failure.
  The count clears after a first frame plus 10 s (`--launched-after`), a
  clean quit or exit after a first frame, or Play anyway. A quit before
  the first frame leaves it as it was.
- **Tests:** `test_library_supervisor.FailureCount`, 7 tests, all failing
  on the old supervisor (`0 != 1`). Bench `crash_repeated_restart` (new,
  systemd sim) kills the supervisor after each trap: the count reads 1,
  2, 3 after the restarts, the fourth launch is refused, and a reset
  survives a restart. `restart_supervisor` checks that the game it kills
  mid-launch is counted. On `m10-fixes`: `[1, 2, 3]`, refused, 0 after
  the reset; `unfinished_launch_counted: 1`. The bench's `Ctx.launch`
  resets a cart's count first, so `hang` and `oom` don't block their carts
  after three runs.
- **Left:** run both checks on the Pi, and one real reboot. A game that
  crashes the console within moments of starting may beat its pending
  mark to the disk. A supervisor stopped in a game's first 10 s counts
  one failure. The launcher shows Play anyway only after a refused Play;
  it could read `failures` from the record.

### 3 and 4

Not started: both are measurements on the Pi (the runner's threads under
the heaviest cart, two real restarts).
