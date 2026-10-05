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
- Left running: `e522a80` (the head's code; only docs came after),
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

## Review

Branch `m14-review`, from `m14-fixes`. Two read-only reviews, one of the
behaviour and one of the design: 14 findings. I reproduced each (a probe
against `Console`, the supervisor's code, measurements of the sim's and
the Pi's shots), fixed 13 and rejected one.

### The behaviour

- **The suspended game offered what the supervisor refuses** (major). Its
  Options menu had Uninstall and Remove, and its Game info had Allow and
  Deny network, Uninstall, Remove and Clear save data. `store.py` refuses
  every one for the running game with "Quit the game first.", after Clear
  save data had already warned that the game would start over. No save
  was lost, but before milestone 014 the paused game's page had only
  Resume, Restart, Quit and Back, and `test_close_game` asserted the new
  menu. Now its Options menu has Close game and Game info, and its Game
  info has Resume. A refusal that does come says "Close the game first."
  Tests: `test_close_game`, `test_only_what_works_on_a_running_game`, and
  `test_resume_on_the_suspended_game`, which also asserted the old list.
- **Nothing marked a game as closing** (minor). After Close game, or Yes
  to closing it for another, the tile still said Suspended and the hints
  said A Resume. A, or Home from the keyboard, sent `resume`, and the
  supervisor took it: the closing game came back in front for its last
  moments. A pad's Home during a confirmed switch did the same, and the
  chosen game never started. Now:
  - the tile says "Closing..." and the hints are empty;
  - A, Home and Options do nothing until the game is gone;
  - a pad's Home that couchmix-input sent as a resume doesn't clear the
    screen;
  - the supervisor's `resume` refuses a game whose kill is under way ("the
    game is closing (quit)"), so couchmix-input's Home is covered too.

  Tests: three in `Suspend` (`test_nothing_resumes_a_game_that_is_closing`,
  `test_a_pad_s_home_during_a_switch_leaves_it_to_finish`,
  `test_close_game_with_nothing_left_to_close`),
  and `QuitTimeout.test_a_paused_game_on_its_way_out_isnt_resumed` against
  the supervisor, with a game stuck on its way out. In the sim, `drive.py
  screens` closes a game that takes 2.5 s to go: it shoots the Closing
  tile, then presses A and Home, and nothing resumes. The fake supervisor
  has a `quit_seconds` op for this. The bench's `options_close` presses
  Home right after Close game and fails if the game runs again.
- **The Options menu outlived its tile** (minor). When another client
  removed the game, or a suspended dev cart ended, the menu was drawn
  nowhere but still took presses: A opened Game info for a removed game.
  It now closes once there's nothing to show. That check runs after every
  supervisor message and before every press. Tests:
  `test_a_game_removed_elsewhere_takes_its_menu`,
  `test_a_suspended_dev_cart_that_ends_takes_its_menu`.
- **A restart under a suspended game was only unit-tested** (minor). The
  recovery was right. It now has `Place.test_a_restart_under_a_suspended_game`:
  a kept place and dark appearance, then a paused status, and the game
  comes first and focused, still dark, with A resuming it. `drive.py
  systemd` kills the launcher over the paused probe, after moving home's
  place: home is back in 0.90 s and A on the tile resumes.

### The design

- **Every word was a weight lighter than the mockups** (major). The
  mockups were shot by Chrome on the Mac, which thickens stems. Measured
  as the ink of the words on the ground against the mockups' (`drive.py`'s
  new `ink`), the launcher had 87-90% in light and 80-87% in dark. The
  font files and Qt's render types weren't the cause. The user approved
  the look, not the CSS numbers, so the type is now a step heavier: the
  mockups' 500, 600 and 700 are drawn at 600, 700 and 800. It's one
  switch, three tokens in `Theme.qml`, and the new
  `Figtree-ExtraBold.ttf` (the same upstream release as the other three,
  OFL). Now:

  | | Light | Dark |
  |---|---|---|
  | Ink against the mockups | 100-102% | 91-97% |
  | Pixels that differ (`drive.py design`) | 0.35-0.87% | 0.36-0.88% |

  Before, pixels differed by 0.25-0.78%: the heavier outlines differ from
  Chrome's thickened ones at their edges, though their ink matches. The
  design run checks ink between 90% and 110% now. The headless All games
  check went from 0.70% to 1.00% against its 1% limit, which is now
  1.25%. Light-on-dark words are still a little lighter than the mockups,
  as macOS thickens those most. Whether this is right is HANDS_ON's first
  question.
- **Muted text on a focused setting row was 3.97:1 in light** (major).
  This was "Automatic 1920 × 1080 at 60 Hz" and the pads' "Wired",
  "Connected" and "Battery N%". It now uses a muted fitted against the
  panels too, `mutedOnFocus` (#5A5A54: 4.62:1 on the focused row).
- **Coral on raised panels was 3.98:1, and 3.38:1 when focused, in
  light** (major). This was Settings' "Not responding" and low storage,
  and the pairing screen's failures. It now uses `coralOnPanel` (#7D5002:
  5.45:1 and 4.63:1). Both new colours come from the mockups' own `fit()`
  in `theme.py`, against the ground and both panels. In dark they equal
  the mockups' muted and coral, so nothing in dark changed. The mockups
  draw neither case. Tests: `test_text_on_the_panels_clears_it_too`, and
  `test_system_ui`'s `readable`, which checks every word on Settings' and
  the pairing screen's rows against its row's fill and fails on the old
  colours.
- **Text had colour fringes** (minor). Qt Quick antialiases text per
  subpixel with desktop GL, and the Pi does the same: the channels
  differed by up to 137 of 255 in the clock and the hints, against 5 in
  the mockups. `QSG_DISTANCEFIELD_ANTIALIASING=gray` (`app.py`) brings it
  to 5 in the sim and 6 on the Pi.
- **The Add a game caret was 2.82:1** (minor) on its field in light. It's
  the text's colour now.
- **Long toasts wrapped** (minor). A one-word second line could run into
  a screen's title. The blocked game's toast and the save-set-aside one
  are shorter and fit one line: "Save Hog keeps failing. Choose Play
  anyway to try again." A toast takes two lines at most, balanced, and
  ends above 160 px. Tests: `test_toasts`.
- **Dialog bodies left a word alone on the last line** (minor). That
  happened in Uninstall and Restart. `Theme.balanced` picks the narrowest
  width that keeps the fewest lines, by wrapping the words as Qt does, and
  dialogs and toasts use it. Tests: `test_system_ui`'s `balanced`, on
  every dialog.
- **With three pads the pairing screen's Done sat level with the hints**
  (minor). Rows are 104 px up to two pads and 80 px from three, with less
  room between them from five. The page moves up only so far that Done
  ends 32 px above the hints. Tests: `above_the_hints` with three and five
  pads.
- **All games cut a third row flat at 930 px** (minor), through its
  badges, on the Pi's 20 games. It now shows two whole rows, as the
  mockup does, and the view ends under the second row's ring.
  `test_two_whole_rows_and_the_grid_slides_to_the_third`.

**Rejected: home's "Not installed" is "Download" on All games' tiles.**
The difference is real, but the suggested fix doesn't fit. At 28 px in
the badge's weight, "Not installed" is 164 px and "Can't be played" 201
px, and a 246 px tile's badge has 148 px for words. So the short forms
stay. HANDS_ON's question 7 asks the user.

### Suites

| Suite | Where | Result |
|---|---|---|
| Launcher logic | the Mac's Python | 316 (8 new) |
| `test_launcher_ui`, `test_settings_ui`, `test_system_ui`, `test_library_screens`, `test_power`, `test_sockets` | `m5-sim` | 42, 12, 10, 11, 4, 2 |
| Launcher end to end (`test_launcher_library`) | `m5-sim`, no network | 12 |
| Library (`run-library-tests.sh`), with the supervisor's | `couchmix-sim`, no network | 279 (8 skipped) |
| The stand-in's UI, `test_osk`, library (the fake supervisor) | `couchmix-sim` | 58, 46, 8 |
| The soak's, the sweep's and the log reader's | the Mac's Python | 85 (2 skipped) |
| `run.sh screens` light and dark, `real`, `design` | `m5-sim` | 53, 54, 11 and 35 checks pass |
| The bench without a pad | `m5-sim` | 14 pass |
| The uinput bench, Qt launcher | `m5-sim`, `/dev` | 25 pass, `stale_input_sigstop` fails |
| The uinput bench, the stand-in | `couchmix-sim`, `/dev` | 19 pass, `stale_input_sigstop` fails, 6 skipped (the Qt launcher's) |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass; 14 pass |

Not run: couchmix-system, couchmix-input and couchmix-bt, which nothing
here touches. `real`'s Home to painted home p95 is 29.8 ms in the sim's
software GL (32.9 ms before).

### On the Pi

I deployed this branch and restarted all five services. There were no
hands and nothing was paired or forgotten: the 8BitDo slept throughout.

- **The bench's new-model checks** (`checks --pad uinput --only ...`,
  `~/couchmix/results/bench-20261005-145819`): 11 pass, and
  `stale_input_sigstop` fails as before. Home p95 is 18.4 ms (SIGSTOP)
  and 22.5 ms (cooperative). `options_close` goes from Close game to idle
  in 93 ms, with a Home pressed straight after it and no running state
  in between. `network_question`, `play_anyway` and `pad_lost_pairing`
  pass, and `restart_launcher` takes 0.97 s.
- **Performance**, by `m4measure.py q` (`~/couchmix/results/m14r/m4m`).
  The type and the antialiasing changed, so I measured again:

  | | Criterion | Before the review | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,483 | 0 of 5,560 (5 min, 1,183 presses; the longest frame 20.3 ms) |
  | CPU animating / hidden | under 10% / 0 | 5.5% / 0.00% | 5.4% / 0.00% |
  | Home p95 | under 30 ms | 18.9 ms (cooperative, 20 cycles) | 22.7 ms (cooperative, 20 cycles); the bench's 18.4 and 22.5 ms |
  | PSS | under 200 MB | 145 / 154 MB | 145 MB at rest, 155 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.20 s / 1.74 s | 1.20 s (1.17-1.26) / 1.70 s |

  GPU memory is 87 MB at rest and 119 MB after browsing. A game behind
  the launcher runs as fast as with the launcher stopped.
- **The fringes are gone on the Pi too.** Grey text's channels differ by
  at most 6 of 255, against 137 before.
- **Screenshots by grim** (`spike/bench/pi_shots.py`), light, then dark,
  then light again: the 17 screens as before, plus Display with its first
  row focused (the muted fix). They're in `docs/design/pi/`, light beside
  dark, and full size on the Pi in `~/couchmix/results/m14r/shots/`.
  Every screen changed: the type is heavier everywhere.
- **Left running:** `022d188` (this branch's code; only docs came after),
  all five services active, home in light, no game, 20 library games.
  With no pad there, the pairing screen opened by itself: after the
  bench and the shots, and between the measurements' steps. Each time it
  stayed under 70 s before a game, a restart or Escape (`wtype`) closed
  it. It's closed now, and the 8BitDo is still paired.

### Left

- Task 6, the hands-on look. HANDS_ON's list now also asks about the
  heavier type (1) and All games' short badge words (7).
- What the Results section left is still open: "Not provided",
  `stale_input_sigstop`, and the soak on the new model.
