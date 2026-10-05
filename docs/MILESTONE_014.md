# Milestone 014: The launcher's design

The user approved a design on 2026-10-05 after four rounds of mockups. This
milestone builds it in the Qt launcher, with the behaviour changes that came
with it. The mockups are the "Final" row of the design canvas,
https://claude.ai/artifact/TmPdKDu5DaJj23bQ5bmnHj: home, home in dark, a
suspended game, options on a tile, all games, pairing and settings. Copies
are in `docs/design/` (task 1).

## The rules the user set

- Simple and unsurprising. No detail that isn't needed. Things only go where
  they appear in normal console layouts.
- Graphite with signal orange, light mode by default, dark as a setting.
- The user's wordmark (`docs/brand/`) is the only logo.
- Top bar: wordmark at left; the time, a profile avatar and a settings gear
  at right. Nothing else: no free space, no controller list.
- A on a game starts it.
- Home suspends the game and shows the home screen, like the Switch.

## The design

- **Palette:** graphite + signal orange.
  - Light: ground `#F4F4F1`, accent `#FF6B2C`, deepened where it's text or a
    ring.
  - Dark: ground `#121316`.
  - Every other colour comes from the theme function in the mockups:
    panels step away from the ground, and text, rings and status colours are
    shifted until they pass contrast.
- **Type:** Figtree (500/600/700), bundled with the launcher (OFL). The
  wordmark is the SVG outlines, white on dark and dark on light.
- **Flat:** no shadows, gradients, blur or grain.
  - Focus is an accent ring with a ground-coloured gap, plus scale.
- **Covers:** generated per game from its id, as in the mockups: a palette
  family, a big shape and a scatter of small ones, with the name on a band.
  The same game always gets the same cover.
- **Badges:** only when something's off (Downloading with its bar, Not
  installed, Can't be played) or for a suspended game.

## The behaviour

- **Home screen.**
  - One row: recently played first, then an **All games** tile. Nothing
    under the row.
  - Up from the row reaches the top bar's avatar and gear. The gear opens
    Settings. The avatar shows the one local profile (no menu yet).
- **A on a game:**
  - **Installed:** it starts. The network question comes first for a game
    that wants the network and hasn't been asked.
  - **Not installed:** download, then it's playable.
  - **Can't be played:** Game info, which says why.
  - **Another game is suspended:** "Close Planetoid and start Breakout?"
    first.
- **Options** (+ on a Nintendo pad, Menu on Xbox, Options on PlayStation, Start
  on a generic pad) on a game tile opens a small menu beside it:
  - Close game (on the suspended game only);
  - Game info;
  - Uninstall, or Download when it isn't installed;
  - Remove from library.

  Game info is the old game page, restyled: the facts, Clear save data, the
  network permission.
- **Home during a game:** the game pauses and the home screen shows, with
  the game's tile first and marked Suspended.
  - A on it, or Home again, resumes.
  - Options on it has Close game: Quit with its save, then a force kill if
  it won't go, as now.
  - The old Home menu list (Resume, Browse library, Restart game, Quit, Force
  quit) goes away. Restart game leaves the launcher; the supervisor's command
  stays.
- **All games:** the whole library as a grid, then **Add a game**. Hints:
  Options, B Back, A Start.
- **Pairing:** milestone 012's behaviour, restyled ("Connect a
  controller").
- **Settings:**
  - Display: the TV mode, plus Appearance (Light or Dark, kept across
    restarts).
  - Sound.
  - Controllers: the paired pads, Pair a controller, Forget.
  - Storage: free space, the reserve.
  - About.
  - Power: Restart and Shut down, with confirm on Cancel.
- **Restyled to match:** toasts, the starting screen, the network question
  and every dialog.
- **Hints** name the pad's own buttons, as since milestone 012.
- **The stand-in pygame launcher stays frozen:** the old look and the old
  model, an emergency fallback only. Bench checks of the new model need the
  Qt launcher, and say so when skipped.

## Tasks

1. The mockups into `docs/design/` (the `.dc.html` sources and screenshots).
   Figtree into `launcher/fonts/` with its licence. The wordmark into the
   launcher.
2. The console model (`console.py`): the home row and focus model, the top
   bar, A plays, Options, suspend on Home, All games, Game info. Logic tests
   for each.
3. The QML screens and the theme, light and dark, matching the mockups.
   Headless UI tests and screenshots of every screen, in both modes, against
   the mockups.
4. The bench and the end-to-end tests moved to the new model:
   - Home suspends, A resumes, Options closes;
   - the network question;
   - the failure block and Play anyway;
   - a pad lost mid-game, and the pairing screen over a suspended game.

   The milestone 004/005 numbers must hold:
   - no dropped frames browsing;
   - under 10% of a core animated, 0 hidden;
   - Home under 30 ms p95;
   - under 200 MB PSS;
   - restart under 2 s.
5. On the Pi: the full bench, screenshots by grim in both modes, and the
   performance numbers.
6. A hands-on look with the user.

## Success criteria

- Every screen matches its mockup in both modes, by screenshot.
- Home, A, Options and the suspended game behave as above, by test.
- Every bench check that passed still passes, and the performance numbers
  hold on the Pi.

## Results

Branch `m14-fixes`: `m14-core` (tasks 1 and 2; home, the top bar, Options
and suspend on Home), `m14-library` (All games, Game info, Add a game) and
`m14-system` (Settings, pairing, dialogs, the power menu, toasts, the
starting screen) merged, then task 4's sim and bench work, one fix to the
launcher, and the Pi (task 5). Not done yet: task 6, the hands-on look
(HANDS_ON.md has a list for it).

In short:
- Every screen is in the new design, light and dark. The six the mockups
  draw match them within 0.25-0.78% of pixels in the sim.
- The sim's `screens` and `real` runs, the bench and the soak drive the
  new model. Four new bench checks: `options_close`, `network_question`,
  `play_anyway`, `pad_lost_pairing`.
- On the Pi the full bench passes as before (28 pass, `stale_input_sigstop`
  fails as it always has, `pairing` and `multi_pair` need the fake
  backend), and the performance numbers hold: 0 dropped frames in 5
  minutes of browsing, 5.5% of a core animating and 0 hidden, Home p95
  18.9-20.8 ms, 145-154 MB PSS, 1.20 s back after a kill.
- One fix the Pi called for: Home over a game that wasn't on home's row
  rebuilt the whole row, 40-65 ms on the Pi. Now 24 ms at worst.

### Integration

- `m14-library` merged cleanly onto `m14-core`. `m14-system` conflicted in
  three places: `Main.qml`'s list of screens with the top bar (both kept),
  `drive.py`'s design run docstring and the README. The library branch's
  `Pairing.qml` still used `PadIcon`, which the system branch removed, but
  the system branch's own `Pairing.qml` replaced it.
- `Main.qml` lost the old screens' colours (`cBg`, `cFg`, ... and
  `tone()`): nothing used them after the merge. Its header no longer says
  some screens have the old layout. `ground` stays, for
  `test_settings_ui`.

### Home over a game that isn't on home's row

The first Pi bench painted home 65.3 ms (SIGSTOP) and 43.7 ms
(cooperative) p95 after Home, against 30 ms. Per press, the first Home
after each launch took 40-65 ms and the rest 10-20 ms. The bench's probe is
a dev cart, and with the Pi's 20 library games, dev carts come after the
twelve games on home's row. Suspended, it comes first, so the row's set of
tiles changed, and `Tiles.set_rows` reset the model: every tile and its
cover made again. The same happens to any game started from All games past
the twelfth.

`set_rows` now removes and inserts the tiles that leave and come, and moves
the rest, as it already did for a new order. It still resets from empty or
when more than half the tiles change.
`test_home_over_a_game_off_the_row_rebuilds_nothing` (a dev cart past the
twelve: one insert and one remove, every other tile the same object) fails
without it. On the Pi after: p95 20.8 ms (SIGSTOP) and 20.7 ms
(cooperative) over 20 cycles, and 24 ms for the first Home after a launch.

### The sim

- **`drive.py screens`** is milestone 014's model now. Against the fake
  supervisor's demo library it goes through home and its top bar, All
  games, a game's Options, Game info in eight states (installed,
  downloading, failed, can't be played, a long name, uninstalled with a
  save, wanting the network, blocked), Add a game (typed on the pad, and
  refused), Settings' six sections, the pairing screen with two pads and a
  BlueZ prompt, toasts, a game suspended by a lost pad with the pairing
  screen over it, B back to home and A resuming, Home and the suspended
  game's Options, the switch question, Close game, the network question
  (Not now plays offline), the starting screen and the power menu: 52
  checks, 46 shots. With `APPEARANCE=dark` the launcher starts dark (as
  from `launcher-state.json`): 53 checks, the same shots. All pass.
- **`drive.py real`**: probe started from home with the keyboard, Home and
  A on the suspended game 10 times (painted p95 32.9 ms, under the sim's
  software GL), Close game from Options (F3), and the bench's two
  `home_resume` checks. All pass.
- **`drive.py systemd`**: only home's focus records changed; 12 checks
  pass (back after a kill in 0.79-0.99 s, to first content).
- **`drive.py design`**: 25 checks, all pass after the merge:

  | Screen | Light | Dark |
  |---|---|---|
  | Home | 0.25% | 0.27% |
  | All games | 0.61% | 0.63% |
  | Suspended | 0.31% | 0.33% |
  | Options | 0.37% | 0.39% |
  | Settings | 0.72% | 0.78% |
  | Pairing | 0.72% | 0.75% |

- **`launcher/sim/compare.py`** lays the three runs out in
  `docs/design/compare/`, with a README: one JPEG per screen, 44 in all.
  The six with mockups are a square of four (the mockup at left, the
  launcher at right, light above dark); the other 38 are light beside
  dark. I looked at every one and found nothing visibly off against the
  mockups. What differs is anti-aliasing at text edges, and the clock.
- labwc draws its pointer into the headless output, so it was in every
  sim shot at (100, 100). `run.sh` moves it to the bottom-right corner.
- The fake supervisor has a `launch_seconds` op, for the starting screen.

### The bench

| Check | Now |
|---|---|
| `home_resume_sigstop`, `_coop` | Home paints home, the game first; A on it (Resume on the stand-in's menu) resumes. The metric keeps its old name, `home_to_menu_painted`. |
| `stale_input_*` | The presses on home are X, Y, up (to the top bar) and down (back to the game). The stand-in's menu wraps, so the same presses end on Resume there. |
| `home_library_resume` | Now just the same: Home, along the row and back, A on the game's tile (`resume_press` says `tile`). The stand-in skips it. |
| `options_close` (new) | Home, Options on the suspended game, A on Close game: it quits, and home shows again. |
| `restart_game` | Kept at the supervisor, as a tool sends `restart`: the launcher has no Restart game, the command stays. Nothing of home is painted in between. |
| `force_quit_paused` | The supervisor's force quit, which is what Close game falls back to. |
| `launch_progress` | Unchanged; passes. |
| `network_question` (new) | The probe with a manifest asking for `peer.test`, served on 127.0.0.1 and added by URL. A on its tile in All games asks; Not now starts it with `--no-net` and keeps the answer; the next A asks nothing; Allow network in Game info starts the next one without `--no-net`. Removed after. |
| `play_anyway` (new) | crash.wasc as a library game: three traps from its tile, the fourth A refused with the "Play anyway" toast, A then opens Game info, and Play anyway resets the count and starts it. Removed after. |
| `pad_lost_pairing` (new) | The bench's pad unplugged mid-game: suspended, home painted, the pairing screen over it after 3.1 s and scanning; the pad back, B to home with nothing scanning, A on the tile resumes. Any Bluetooth backend (briefly real on the Pi). |
| `launch_deadline` | The toast is required of the Qt launcher only: the stand-in puts it on its message line, which it doesn't log. It failed with the stand-in on the base commit too. |

The new checks need the Qt launcher and a pad, and skip with a reason
otherwise ("the stand-in keeps the old Home menu"). Two more changes:
- In the sim the bench starts with the launcher, and a launch that beat
  the launcher's first frame with content left all of home to the first
  Home: 230 ms of software rendering, and `home_resume_sigstop` failed.
  The bench now waits for the Qt launcher's `first_content` (up to 20 s)
  before its first check. On the Pi the launcher has long been up.
- A check that returns its results at the top level (`pairing`,
  `pad_slots`, the new ones) shows them in `summary.md` now, not `{}`.

The soak moved too: Resume is A on the suspended game, its "browse" goes
along home's row and back before A, Restart is the supervisor's command,
and Quit is Options then Close game (Force quit is the supervisor's).
`m4measure.py`'s candidate `q` finds Game info through Options and Add a
game through All games, and resets the launcher unit's start limit before
each kill.

### Suites

All on this branch, in the sim's images as they were: `packages.txt` and
the Dockerfiles haven't changed since milestone 013, so nothing needed
rebuilding.

| Suite | Where | Result |
|---|---|---|
| Launcher logic (`test_console`, `test_console_settings`, `test_osk`, `test_library_ui`, `test_theme`) | the Mac's Python | 308 |
| Launcher headless: `test_launcher_ui`, `test_settings_ui`, `test_system_ui`, `test_library_screens`, `test_power`, `test_sockets` | `m5-sim` | 42, 12, 10, 11, 4, 2 |
| Launcher end to end (`test_launcher_library`, the real supervisor and runner) | `m5-sim`, no network | 12 |
| couchmix-system; couchmix-input | the Mac's Python, and `m5-sim` | 98 (1 skipped); 41 (3 skipped) |
| couchmix-input with uinput | `couchmix-sim`, `/dev` | 41 |
| couchmix-bt against python-dbusmock | `m13-cmbt-test` | 86 |
| The soak's, the sweep's and the log reader's tests | the Mac's Python | 85 (2 skipped) |
| Library (`run-library-tests.sh`) | `couchmix-sim`, no network | 278 (8 skipped) |
| The stand-in's UI, `test_osk`, library | `couchmix-sim` | 58, 46, 8 |
| `launcher/sim/run.sh screens` (light, dark), `real`, `design` | `m5-sim` | pass: 52, 53, 11, 25 checks |
| The bench without a pad | `m5-sim` | 14 pass, 17 skipped |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass, 12 skipped; 12 pass |
| The uinput bench (Qt launcher) | `m5-sim`, `/dev` | 25 pass, `stale_input_sigstop` fails, 5 skipped (systemd) |
| The uinput bench (the stand-in) | `couchmix-sim`, `/dev` | 19 pass, `stale_input_sigstop` fails, 11 skipped (6 Qt only, 5 systemd) |

Not run: the runner's tests and `couchmix-dev`'s, which nothing here
touches, and the scope and boot tests (the supervisor is unchanged).

### On the Pi

Deployed this branch, all five services restarted. No hands, and nothing
paired or forgotten: the 8BitDo was asleep throughout. A uinput Xbox 360
pad played the player, and a uinput power button the Pi's.

- **The bench** (`checks --pad uinput`), on the final launcher: 28 pass,
  `stale_input_sigstop` fails as before, `pairing` and `multi_pair` skip
  (they need the fake backend). Home p95 18.4 ms (SIGSTOP) and 22.5 ms
  (cooperative) over 10 cycles; `network_question`, `play_anyway` and
  `pad_lost_pairing` pass on the Pi's real runner, library and BlueZ (the
  pairing screen over the probe 3.1 s after its pad went, scanning, and
  nothing scanning once closed); `restart_launcher` 1.1 s. The run before
  the fix had the same results but for Home's p95 (65.3 and 43.7 ms, still
  under the bench's own 100 ms limit). `~/couchmix/results/bench-20261005-135354`.
- **Performance**, by `m4measure.py q` (`~/couchmix/results/m14/m4m/q`),
  against milestone 005's numbers:

  | | Criterion | Milestone 005 | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,791 | 0 of 5,483 (5 min, 1,183 presses; one 31 ms frame) |
  | CPU animating / hidden | under 10% / 0 | 3.8% / 0.00% | 5.5% (focus moves every 0.5 s) / 0.00%, 0 wakeups/s |
  | Home p95 | under 30 ms | 20.3 ms (coop), 14.7 ms (SIGSTOP) | 18.9 ms (coop, 20 cycles); the bench's 20.7 ms (coop) and 20.8 ms (SIGSTOP) |
  | PSS | under 200 MB | 145-148 MB | 145 MB at rest, 154 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.21 s / 1.87 s | 1.20 s (1.13-1.21) / 1.74 s |

  Home untouched and a static Game info: 0.00% of a core. GPU memory: 86
  MB at rest, 118 MB after browsing.
- **Screenshots by grim** (`spike/bench/pi_shots.py`), in light, then
  dark, then back to light: home, All games, Options on a game, Game info,
  the Uninstall dialog, Settings' six sections, the Restart confirm, the
  pairing screen (from Controllers: a few seconds of real scanning, then
  Done), the power menu, the probe suspended, its Options (a dev cart's:
  Close game only) and the switch question. Every dialog cancelled. 34
  shots, in `docs/design/pi/` light beside dark at half size, and full
  size on the Pi in `~/couchmix/results/m14/shots/`.
- Left running: `e522a80` (the head's code; only this line came after),
  all five services active, home in light, no game. The pairing screen,
  open by itself with no pad, closed with Escape (`wtype`), so it stays
  closed until a pad comes and goes. The bench's library games are
  removed; the 8BitDo is asleep and still paired.

### Left

- Task 6: the hands-on look (HANDS_ON.md, "Milestone 014").
- Game info leaves out facts a game's record doesn't have, where the game
  page said "Not provided" (the library branch's call, from "no detail that
  isn't needed"). MVP_STATUS marks the item partial; say if the words
  should come back.
- `stale_input_sigstop` fails as it has since milestone 004.
- The soak hasn't run on the new model; its tests pass and its pad steps
  are moved.
