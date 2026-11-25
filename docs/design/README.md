# The launcher's design

The approved mockups for milestone 014: the "Final" row of the design
canvas linked from [MILESTONE_014.md](../MILESTONE_014.md). Each screen is drawn at
1920x1080, in light (the default) and dark.

- `G-Home.dc.html`: home, one row of recently played games, then All games.
- `G-Home-dark.dc.html`: the same in dark.
- `G-Suspended.dc.html`: home with a game suspended (Home pressed mid-game).
- `G-Options.dc.html`: the Options menu beside the suspended game's tile.
- `G-AllGames.dc.html`: All games, the whole library and Add a game.
- `G-Pairing.dc.html`: Connect a controller.
- `G-Settings.dc.html`: Settings, on Display.

The `.dc.html` files preserve the original milestone 014 designs: the markup and inline styles
give every size and position, and the script at the bottom of each holds
`theme()` (every colour, from the ground) and `cover()` (a game's cover
from its id). The launcher ports both: `launcher/couchmix_launcher/theme.py`
and `covers.py`, checked against the mockups' own output in
`launcher/tests/test_theme.py`.

They use a small template language (`sc-for`, `sc-if`, `{{...}}`).
`support.js` is a local stand-in for its runtime, enough to open them: serve
this folder (`python3 -m http.server`) and open a file, with `?mode=dark`
for dark.

`shots/` has the screenshot comparison references at 1920x1080 in both
modes. The Home, Library, Suspended, Options, Settings and Pairing references use
the current Qt UI with the design library, a fixed clock, and the Midday
or Late night room. The HTML files preserve the original milestone 014 layouts.

`shots/itch/` holds eight 1920x1080 captures of the itch.io auth, browse,
game-page and purchase screens from [MILESTONE_022.md](../MILESTONE_022.md),
saved by `launcher/tests/test_itch_screens.py` with `COUCHMIX_SCREENS` set.
No test compares against them.

`launcher/sim/compare.py` writes `compare/` (the launcher beside them, from
the Docker sim, with a README of how much each differs). It is generated and
not committed.
