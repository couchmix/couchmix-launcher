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
