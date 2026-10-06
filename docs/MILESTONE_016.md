# Milestone 016: Living-room polish

Four things a household notices in the first week. Each follows milestone
014's rules: simple and unsurprising, only where consoles have it, in the
approved design.

## Changes

1. **The screen dims, then sleeps, when nobody's using it.**
   - After 5 minutes with no press, in the launcher only (never over a game
     that's playing), the screen dims to about 30%.
   - After 15 minutes it goes black: the output is turned off through
     wlroots' output power management, so the TV can show "no signal" and
     sleep.
   - Any press on any pad, the power button or a keyboard wakes it. The
     waking press does nothing else, so nothing gets selected by accident.
   - A suspended game counts as idle. Downloads keep going while it's dark.
   - Settings > Display gets one row, "Screen off after": 5, 15 or 30
     minutes, 1 hour, or Never. Default 15 min. Dimming always comes a third
     of the way in, with a floor of 2 minutes.
   - Recorded in the logs, so the soak and bench can see it.
2. **Cancel a slow launch.** On the starting screen ("Starting X..."), B
   cancels: the supervisor stops the launch (as Close game does), and the
   launcher goes back to where it was. The hint shows "B Cancel". It
   doesn't count toward the failure block.
3. **Playtime.**
   - The supervisor adds up each game's time in front: running, not paused
     or suspended. It's kept in the game's record, written through the
     store's writer thread.
   - Game info shows "Played 3 h 20 min" and "Last played yesterday" (or a
     date), and nothing for a game never played.
   - Nothing on the home tiles.
4. **Test a controller.**
   - In Settings > Controllers, A on a pad's row offers **Test** beside
     Forget.
   - The test screen shows the pad's buttons, sticks and triggers live, in
     the design's flat style, plus a rumble button.
   - B leaves, and only B: every other press is shown, not acted on.
   - Uses couchmix-input's existing pad stream.

Also from milestone 015's review: an order set by "Change player order"
while a game is suspended survives a couchmix-input restart (persisted with
the sticky slots).

## Tasks

- Each change with tests: logic, headless UI and the supervisor suite.
- Screenshots in both modes.
- On the Pi:
  - dimming and sleep on a shortened timer, with grim and `wlr-randr`
    showing the output off and back;
  - the bench;
  - milestone 014's performance numbers. Idle dimming must cost nothing:
    no frames while dimmed, beyond the one dim transition.
- A short hands-on later: the dim and wake from the sofa, and the test
  screen with the 8BitDo.

## Success criteria

- The screen dims and sleeps on time, wakes on any press, and the waking
  press does nothing else.
- B on the starting screen cancels the launch, with no failure counted.
- Playtime is right to the minute across Home and suspend, quit, and a
  supervisor restart.
- The test screen shows every input of a uinput pad in the sim.
- Everything that passed before still passes.

## Results

Branch `m16`, from `50e09e6`. All four changes and the carry-over are
built, with tests, and checked in the sim and on the Pi without hands.
Left for the user: dim and wake from the sofa, and the test screen with
the 8BitDo (HANDS_ON.md, "Milestone 016").

In short:
- On the Pi, on a short timer (off at 20 s, dimming at 8), home dimmed at
  8.1 s and went off at 20.1 s: the HDMI connector's DPMS read Off, and a
  uinput press brought it back On. The waking press moved nothing, and the
  launcher swapped no frame while dim (0.0% of a core).
- B on the starting screen ends the bench's slow cart as "cancelled",
  14-32 ms after the press on the Pi. It never comes to the front, and its
  failure count doesn't move.
- Playtime was right to the minute after Home, after a supervisor
  SIGKILL, and after Quit.
- The test screen showed all 20 inputs of the bench's uinput pad, in the
  sim and on the Pi.
- The bench passes as before (33 pass, `stale_input_sigstop` fails as it
  always has, `pairing` and `multi_pair` need the fake backend), with four
  new checks among the passes. Milestone 014's numbers hold.

### What changed, by item

1. **Dim, then off.**
   - **Who does what.** The launcher runs the idle clock, since it sees
     every press. couchmix-system keeps the setting in `settings.json`
     (`display.screen_off_s`, default 900; 0 is Never) and turns the
     output off and on with `wlopm`, through wlroots' output power
     management.
   - **When.** The clock runs only over the screens: idle, or a game
     suspended. A game launching or running stops it, and it counts again
     from when the screens come back. It dims a third of the way in, not
     before 2 minutes, and goes off at the end. Never means neither. A
     tool can also set `dim_s`; the bench does, for a short timer.
   - **Dim.** A black veil fades to 70% over 0.8 s (`Main.qml`). Once its
     last frame is out the window freezes as it does behind a game
     (`backend.sleep_changed`, `render.Frames`' `sleepDrawn`): nothing is
     drawn or handed to QML. Toasts wait.
   - **Off.** The veil goes black (0.4 s), and once that frame is out the
     launcher asks couchmix-system for `screen_power` off. couchmix-system
     turns the output on by itself only when a game comes to the front,
     and reads `wlopm` at start in case an earlier run left it off.
     Without `wlopm` the screen just stays black.
   - **Waking.** Any press on any pad, the power button (its labwc echo
     dropped as before), a key, or a pad connecting wakes it. That press
     does nothing else, nor do its repeats while it's held. The pad
     connecting is my addition: a sleeping 8BitDo's first press
     reconnects it and doesn't arrive as a press, so it would take two.
   - **Home while asleep.** couchmix-input sends Home to the supervisor
     itself, so the launcher tells it the screen is asleep (`{"cmd":
     "screen", "asleep": true}`). Then Home isn't sent on (a suspended game
     stays suspended), and any press clears it.
   - **Settings.** Display has a third group, "Screen off after", one row
     saying what's chosen. A opens the five choices in the TV mode's
     picker, now general (`picker_*`, with a kind).
   - **Logs.** The launcher logs `screen_dim`, `screen_off`, `screen_wake`
     (source, and from which level) and `slept`: what each dark stretch
     cost, frames swapped since the freeze and frames drawn from anything
     after it. couchmix-system logs `output_power`. The bench wakes a dim
     screen before each check (`wake_screen`), so no check's first press
     is swallowed.
   - **A bug the Pi found.** Dimmed over the pairing screen, the launcher
     swapped 1,141 frames in 19 s. The spinner is a RotationAnimator,
     which runs on the render thread and stops only at a sync, and a
     frozen window has none. Now nothing animates while the screen sleeps
     (`root.live`), so the spinner stops while the veil comes down, and
     the freeze waits for any loop still running (`sleep_settled`). Over
     the same screen after: 0 frames in 19 s.
   - **`wlr-randr` doesn't show it.** With labwc 0.20 it says "Enabled:
     yes" and the same mode throughout: power isn't output configuration.
     `wlopm` ("HDMI-A-1 off"), the connector's `dpms` in sysfs ("Off") and
     grim ("failed to copy output") do, and the TV loses its signal.
     `wlopm` is in `setup.sh`'s packages now (installed on the Pi).
2. **Cancel a slow launch.** The starting screen has hints: "B Cancel".
   couchmix-input now passes `back` to clients while a game launches
   (nothing else). B sends `quit`, and the screens come back at once, but
   take no press until the launch is gone (`cancelling`). The supervisor
   takes a quit before the first frame as a cancel:
   - SIGTERM, then SIGKILL after `--quit-grace`, both with reason
     `cancelled`;
   - the failure count neither raised nor reset, and `launch_pending`
     cleared on disk;
   - a first frame after the cancel doesn't make it running or raise it,
     and `raise_game` never raises a game that's being killed;
   - `last_played` and `play_count` put back, so a game never played
     still shows nothing;
   - no toast: `cancelled` is a quiet ending, like quit.
3. **Playtime.** The supervisor counts each library game's time in
   "running" (from the first frame or a resume to a pause, its end, or a
   restart's relaunch) into the record's `playtime_s`, through the store's
   writer.
   - While it runs, the count is written each time the total crosses a
     whole minute, so the minutes on disk survive a supervisor crash; the
     seconds since are lost (on the Pi, 125.1 s played was 120.0 after a
     SIGKILL). It's also written at Home (after the launcher is up, so
     Home isn't slowed), at the end, and at a clean stop.
   - Game info says "Played 3 h 20 min" ("Less than a minute" under one)
     and "Last played Today / Yesterday / Oct 3" (with the year if it
     isn't this one), first among its facts. Neither for a game never
     played; a game from before this milestone has a last played and no
     count, so only that.
   - Nothing on the home tiles.
4. **Test a controller.**
   - **The row.** A on a connected pad paired over Bluetooth opens a small
     list titled with its name: Test, Forget. A on a pad by cable opens
     Test (nothing to forget). A on a paired pad that isn't connected asks
     to forget it, as before.
   - **The screen** draws the pad flat on a raised panel, in the theme:
     the triggers as bars that fill, the bumpers, the d-pad, the face
     buttons by position with the pad's own labels (Nintendo's A on the
     right, PlayStation's symbols), View/Home/Menu, and the sticks as
     wells with a knob that moves and lights when clicked. What's held
     takes the accent.
   - **The data** is couchmix-input's new `test_pad` stream on the
     launcher's socket: SDL's button and axis state, at most 60 a second
     per pad, the latest always sent.
   - **Presses.** B leaves (back on the pad's row), and only B. Home is
     shown, and couchmix-input doesn't send it on while a test runs, so a
     suspended game isn't resumed. **A is also the screen's one button,
     Rumble**: the spec's "a rumble button" and "every other press is
     shown, not acted on" can't both hold to the letter, so A still shows
     on the pad, and only buzzes it. (The uinput pad has no motor; the
     8BitDo's rumble is HANDS_ON's.)
   - **Logs.** It logs `test_input` as what it shows changes (each button,
     a stick or trigger past halfway), which the bench checks.
   - The pad leaving, a game, Home from elsewhere or the pairing screen
     ends it.

**The carry-over.** An order set by Change player order while a game is
suspended survives a couchmix-input restart. couchmix-input also sends it
to the supervisor as `set_pads` with `later: true`. The supervisor keeps
it, returns it in `status` (`later_slots`), and makes it the library's
numbering when the game ends. A restarted couchmix-input reads it back
from `status`.

### Tests

| Suite | Where | Result |
|---|---|---|
| Launcher logic (`test_console`, `test_console_settings`, `test_console_living`, `test_osk`, `test_library_ui`, `test_theme`) | the Mac's Python | 394 (37 new, in `test_console_living`) |
| `test_launcher_ui`, `test_system_ui`, `test_settings_ui`, `test_library_screens`, `test_power`, `test_sockets` | `m5-sim` | 43, 15 (4 new), 12, 11, 4, 2 |
| Launcher end to end (`test_launcher_library`) | `m5-sim`, no network | 12 |
| Library (`run-library-tests.sh`), with the supervisor's | `couchmix-sim`, no network | 291 (8 skipped; 12 new: `CancelLaunch`, `Playtime`, `LaterSlots`) |
| couchmix-system | the Mac | 116 (1 skipped; 10 new) |
| couchmix-input | the Mac; `couchmix-sim` with uinput | 54 (4 skipped); 54 (9 new, one with a uinput pad) |
| The soak's, sweep's and log reader's | the Mac | 85 (2 skipped) |
| `run.sh screens` light and dark, `real`, `design` | `m5-sim` | 76, 77, 11 (and the bench's two Home checks) and 35 checks pass |
| The uinput bench, Qt launcher | `m5-sim`, `/dev` | as before up to `oom`; see below |
| The systemd bench | `m5-sim-systemd` | 19 pass, 17 skipped (no pad) |

- **The sim's uinput bench.** In the full run the container's OOM killer
  took the launcher along with `memhog` at the `oom` check, and with no
  systemd there nothing started it again, so every later check that needs
  it failed. The sim has no per-game cgroup: `memhog` and the launcher
  share one 1.5 GB limit. Run again from `gl` on, all pass
  (`pad_silent_pairing` skips: no uhid). With `oom` between
  `home_resume_sigstop` and `launch_cancel`, the launcher survived. On the
  Pi each game has its own scope, and `oom` left the launcher alone.
- **`drive.py screens`** has a milestone 016 part: B on the starting
  screen, Game info's playtime, Screen off after and its choices, the test
  screen, and a dim and off on a 16 s timer through the stand-in `wlopm`
  (`system/sim/bin`). While dim: no frame drawn, no frame records, 0.0-0.05
  s of CPU in 4 s (the fake's download sends progress four times a second).
- **The headless tests** draw every new screen in both modes and check its
  contrast; `test_dim_then_off_then_awake` checks no frame is swapped while
  dim.
- **Not run:** `drive.py systemd`, the scope and boot tests and
  couchmix-bt's (none of their code changed), and the soak, which still
  hasn't run on the new model.

`docs/design/compare/` has the sim's new screens, light beside dark (58 in
all, ten new).

### On the Pi

I deployed this branch with `deploy.sh` (which installed `wlopm`) and
restarted all five services. There were no hands, and nothing was paired,
forgotten or removed. The 8BitDo was asleep throughout and is still paired.

- **The bench** (`checks --pad uinput`, `bench-20261005-194821`): 33 pass,
  `stale_input_sigstop` fails as it always has, and `pairing` and
  `multi_pair` skip (they need the fake backend). Home p95 is 25.3 ms
  (SIGSTOP) and 16.6 ms (cooperative), and `restart_launcher` takes 0.95 s.
  The new checks:
  - `launch_cancel`: the starting screen at 1.07 s; B; `cancelled` after
    one SIGTERM; idle 32 ms after B; states launching then idle; failures
    0 before and after; no toast.
  - `pad_test`: all 20 inputs (every button, both sticks both ways, both
    triggers) reached the screen; Home and Start did nothing; A asked for
    a rumble; B left.
  - `playtime`: 65.0 s stored after 65.0 s played and Home; 120.0 s stored
    after 125.1 s played and a supervisor SIGKILL (both 2 min); 130.2 s
    against 135.3 s after 10 s more and Quit (both 2 min).
  - `screen_sleep`: dim at 8.1 s, off at 20.1 s; DPMS Off and `wlopm` off,
    then On and on after a pad press that moved nothing (the next one
    did); 0.0% of a core while dim; `slept`: 0 frames in 11 s of dim, and
    1 in 3 s off (the black frame, in flight as it froze), none drawn
    after a freeze.
- **Dim and off over the pairing screen** (`results/m16/sleep`, off at
  30 s, dim at 10, the screen up because no pad was connected):

  | Stage | wlr-randr | wlopm | DPMS | grim |
  |---|---|---|---|---|
  | Awake | Enabled: yes, 1920x1080 at 60 Hz | on | On | ok |
  | Dim (10.1 s) | the same | on | On | ok |
  | Off (30.1 s) | the same | off | Off | failed to copy output HDMI-A-1 |
  | After A on a uinput pad | the same | on | On | ok |

  The waking A acted on nothing. `slept`: 0 frames in 19.1 s of dim
  (1,141 before the fix above).
- **Performance**, by `m4measure.py q` (`results/m16/m4m`):

  | | Criterion | Milestone 015 | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,869 | 0 of 5,843 (5 min, 1,183 presses; longest frame 19.9 ms) |
  | CPU animating / hidden | under 10% / 0 | 5.41% / 0.00% | 5.42% / 0.00% |
  | Home p95 | under 30 ms | 18.7 ms (cooperative, 20 cycles) | 20.2 ms (cooperative, 20 cycles); the bench's 25.3 and 16.6 ms |
  | PSS | under 200 MB | 145.6 / 154.8 MB | 145.9 MB at rest, 157.6 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.19 s / 1.83 s | 1.20 s (1.17-1.21) / 1.64 s |

  GPU memory is 71 MB at rest and 120 MB after browsing. Games behind the
  launcher, hidden against its unit stopped: probe 492 vs 494 fps,
  blocks4-wat 176 vs 175, apitest 151 vs 150.
- **Screenshots by grim** (`spike/bench/pi_shots.py`; light, then dark,
  then light): 27 screens. New: Display on Screen off after and its
  choices, the test screen bare and with LT, LB, X, up and both sticks
  held, the starting screen with B Cancel (then cancelled), and home
  dimmed. Every Settings shot changed too (Display's third group). The
  pad's Test and Forget list isn't among them, as the Pi had no connected
  Bluetooth pad; the sim and the headless tests have it. In
  `docs/design/pi/`, light beside dark, and full size on the Pi in
  `results/m16/shots/`.
- **Left running:** this branch's code, all five services active, home in
  light, Screen off after at 15 minutes, the screen awake, the pairing
  screen closed.

### Left

- **HANDS_ON "Milestone 016"**: dim and wake from the sofa (is 30% right,
  and the fade?), a sleeping 8BitDo waking the screen, the test screen
  with the 8BitDo and its rumble, and B on a slow start.
- **Your calls:**
  - A as Rumble on the test screen.
  - A pad connecting wakes the screen.
  - Never also never dims.
  - After the TV wakes from off, only the first press is held back, so a
    second one pressed into a TV still finding its signal acts. HANDS_ON
    asks whether that matters.
- Playtime across a supervisor crash loses the seconds since the last
  whole minute, each time.
- The sim's uinput bench can lose the launcher at `oom` (above): the sim
  doesn't have the Pi's per-game scopes.
- What earlier milestones left is still open: "Not provided",
  `stale_input_sigstop`, and the soak on the new model.

## Review

A review of `m16` (branch `m16-review`, from `168e645`) fixed four
things, each with tests:
- **A BlueZ prompt over a dark screen.** Someone connecting a pad (a
  DualShock 4 asking to connect, say) gets a prompt with 15 s to answer
  (the Pi's `--prompt-timeout`). Dim or off, nobody could see it, and the
  pad isn't connected yet, so its presses don't reach the launcher. Now a
  prompt wakes the screen, and so does a pad starting to pair on the
  pairing screen (once per pad), so whoever's pairing it can see it go.
- **An output that doesn't come back on.** If `wlopm --on` failed or hung
  as the screen woke, the launcher was awake and the TV stayed dark, and
  nothing asked again: every press went to the screens, unseen, until the
  next sleep. couchmix-system's reply carries the power as `wlopm` reads
  it after the failure; while it says off, the launcher asks again after
  2, 5 and 10 s, then every 30 s, and on any press (at most every 2 s, as
  a `wlopm` that hangs holds couchmix-system for 5 s).
- **A drifting stick on the test screen.** Every `pad_state` counted as
  someone there, and a pad whose sticks wander a count at rest sends one
  every few frames, so the screen never slept with the test screen up.
  Now only what the screen shows changing counts: a button, or a stick or
  trigger past halfway.
- **The bench's new checks depended on the order they ran in.** On the Pi
  `screen_sleep` failed after `pad_test`: its "next press acts" was right,
  and `pad_test` leaves the focus on the gear, where right does nothing.
  `pad_test` failed with the pairing screen left up by an earlier run. And
  `wake_screen` only read the launcher's records from after the bench
  started, so it missed a screen that had gone dark before (hidden so far
  because the bench's pad connecting wakes it). Each now puts home's
  focus where it needs it, closes a pairing screen left up, and reads the
  log's last 2 MB for the screen's state (`Log.recent`).

Tests: six in `test_console_living` (the retries, their back-off, an off
refused, the prompt, pairing, the drift), the clock in
`test_dim_then_off_then_awake` (a stale clock is right in the first frame
awake), `test_an_on_that_fails_says_its_still_off` (couchmix-system),
`test_recent_has_what_came_before_the_bench`, and two more for playtime
in the supervisor's suite (a clean stop keeps the seconds, a crash
counts to the end), which passed as they were.

Checked and left:
- **When it dims.** Never with a game launching or playing: the clock
  stops for both (and while a cancel goes), a game coming to the front
  wakes it, and couchmix-system refuses off with a game in front and turns
  it on when one comes. A download being watched dims, as the spec says.
  Over a dialog it dims as a console does; the only ones with a deadline
  are BlueZ prompts (above) and Keep this mode (15 s from a press, under
  the 2-minute floor).
- **Stuck off.** couchmix-system restarting reads `wlopm` and says off;
  the launcher restarting turns it on; couchmix-system down as it wakes:
  its state on reconnect says off, and the launcher asks. A TV unplugged
  or replugged while off wasn't tried: wlroots should make the output
  afresh, on, showing the frozen black frame until a press, and
  couchmix-system would say off until then.
- **The waking press**, on every path: a pad (and its repeats), Home
  (couchmix-input keeps it from the supervisor; the flag clears on any
  press, the launcher waking, or the launcher's connection going), the
  power button and its labwc echo, a key, a pad connecting.
- **The clock stands still while dim**: up to 10 minutes with the
  defaults, as the spec allows no frames then. It catches up in the first
  frame awake. Toasts wait for the screen, which is right for a TV.
- **Cancel.** The supervisor decides under its lock on the first frame: a
  quit in the moment between the frame and "running" is a Close game,
  which is right, as the game had reached its first frame. No save is
  lost: before the runner's main loop SIGTERM has its default action and
  nothing is written; after, it saves what it loaded. Never a failure, and
  never raised (`kill_reason`). The launcher's raise hold and clear frame
  are untouched: a cancelled game never runs.
- **Playtime**: Home, resume, restart, a switch (the suspended game has
  nothing pending), a crash, a hang (counted to the kill: it was in
  front), a supervisor stop and kill. Every write goes through the store's
  writer. The text's edges are tested (0, under a minute, 1 min, hours).
- **The test screen**: B only; Home kept from the supervisor while a test
  runs; only the tested pad's A rumbles it, for 400 ms, so it stops by
  itself; the pad leaving or a failed `test_pad` ends it.
- **The order for later** goes only to the end of the game it was set
  under (or that game's restart), and is dropped by a plain `set_pads` or
  a supervisor restart (couchmix-input still has it then). A `set_pads`
  refused during a game also drops it, as documented; nothing sends one
  then.

Suites: launcher logic 400 (the Mac); `test_system_ui` 15 and the other
headless suites 72 (`m5-sim`); library and supervisor 293, 8 skipped
(`couchmix-sim`); couchmix-system 117, 1 skipped; the bench's, soak's and
sweep's 86, 2 skipped; `run.sh screens` 76 checks (`m5-sim`).
couchmix-input is unchanged (54, 4 skipped).

On the Pi I deployed `m16-review` and restarted the five services.
`launch_cancel`, `pad_test`, `playtime` and `screen_sleep` pass together
(`bench-20261005-204915`), and `pad_test` alone with the pairing screen
left up. `screen_sleep`: dim at 8.1 s, off at 20.1 s with DPMS Off, back
On after a press that moved nothing, 0.0% of a core while dim. `playtime`:
65.0 s stored after 65.0 played, 120.0 after 125.1 and a supervisor kill.
Nothing was paired or forgotten.
