# Couchmix Launcher UI

The Couchmix Launcher UI, in Qt Quick (QML) with Python for the sockets
([milestone 005](../docs/MILESTONE_005.md)).

The full Launcher product also includes the console services, runner, and SD card
image in this repository. See the [repository overview](../README.md).

| Path | What |
|---|---|
| `couchmix_launcher/console.py` | The logic, without Qt: every screen's state, what each press does, what goes to the supervisor, couchmix-input and couchmix-bt. |
| `couchmix_launcher/navigation.py` | `LauncherMenus`: Home shelves (`BrowseShelves.qml`), Library filters/sorting, header tab navigation, and cross-catalog Search. |
| `couchmix_launcher/backend.py` | Feeds `LauncherMenus` socket messages, presses and keys, and hands QML whatever changed. |
| `couchmix_launcher/render.py` | Draws nothing while a game is in front (the gate), and the `painted`, `first_frame` and `frames` records the bench reads. |
| `couchmix_launcher/app.py`, `sockets.py`, `power.py`, `log.py` | The native Wayland fullscreen window (`couchmix-launcher`), reconnecting JSON-line Unix sockets, physical power-button watcher (`pwr_button` / `rk805 pwrkey`), and non-blocking rotating JSONL log. |
| `couchmix_launcher/osk.py`, `library_ui.py`, `profiles.py`, `qr.py` | The on-screen keyboards (a URL, a profile's name, a Wi-Fi password), every sentence/badge the library UI says, profile avatars (`GRID_COLUMNS = 4`), and pure-Python ISO/IEC 18004 QR encoding. |
| `couchmix_launcher/itch_ui.py`, `catalog_ui.py`, `moonlight_ui.py`, `wave34_ui.py` | Mixins into `Console` for itch.io browse/QR auth/purchase polling (milestone 022), Sunshine/Moonlight PC streaming (milestone 023), PortMaster/Homebrew Hub/TIC-80 Surf catalogs and QR LAN Drop (milestone 024), and RetroAchievements toasts + curated GOG native recipes (milestone 025). |
| `couchmix_launcher/netsetup.py` | Settings > Network, joining and forgetting Wi-Fi, and the first-time setup (milestone 018), with its Wi-Fi country ("Finding Wi-Fi...", and the country list when no network says it: milestone 020), mixed into the Console. |
| `couchmix_launcher/devmode.py` | Developer mode (milestone 020): the version line's presses, its screen, and Turn off's question, mixed into the Console. |
| `couchmix_launcher/timezone.py` | The time zone (decided 2026-10-08): Settings > Time zone, its regions and then its cities over Settings (LB and RB a letter at a time), the zone under the setup's last step, mixed into the Console. |
| `couchmix_launcher/theme.py`, `covers.py` | The colours, light and dark, and each game's cover: the milestone 014 mockups' `theme()` and `cover()` ([docs/design](../docs/design)), ported. |
| `assets/covers/` | Illustrated jackets for the design and demo game libraries. The light and dark subfolders hold pre-rendered soft-focus backdrops. The glass subfolder holds blurred art that receives the current pane tint at draw time. Regenerate them with `python3 sim/build_backdrops.py` (Pillow). Other titles use their generated cover. |
| `qml/` | The screens: Home shelves, Library (`AllGames.qml`), Search, Game info, Add a game, itch.io, Catalogs, LAN Drop, GOG, Moonlight PC pairing/browse, Settings and its pickers, pairing, Change player order, the controller test, the Options menu, the power menu, dialogs, toasts, achievement toasts, the starting screen and the veil a sleeping screen dims under. `Theme.qml` has the colours and type. |
| `fonts/` | Figtree 600 to 800, and its licence (OFL): loaded at start, so nothing depends on the system's fonts. The screens draw the mockups' 500, 600 and 700 a step heavier (`Theme.qml`), to match the approved screenshots. |
| `systemd/couchmix-launcher.service` | The user unit, which `couchmix.target` and the bench use. |
| `sim/` | The Docker image (`m5-sim`), a headless run under labwc that screenshots every screen, and `menu_preview.py`, the menus in a desktop window against the fake supervisor's design library. |
| `tests/` | Unit tests for `Console`/`LauncherMenus`, the keyboard and the sentences; the launcher headless against the fake supervisor; the end-to-end library flow against the real one. |

The room behind setup, Home shelves, Library and Search follows the console’s local clock. Game details and the launch screen use the game’s backdrop when available. Dawn starts at 05:00, Midday at 09:00, Golden hour at 16:00, Dusk at 19:00 and Late night at 21:00. Settings → Display → Room background can pin any scene or return to Automatic.

## Tests

The unit tests need only Python:

```sh
PYTHONPATH=launcher:console python3 -m unittest \
  launcher/tests/test_console.py launcher/tests/test_console_settings.py \
  launcher/tests/test_console_living.py launcher/tests/test_console_profiles.py \
  launcher/tests/test_console_network.py launcher/tests/test_console_devmode.py \
  launcher/tests/test_console_timezone.py launcher/tests/test_console_itch.py \
  launcher/tests/test_console_moonlight.py launcher/tests/test_console_wave12.py \
  launcher/tests/test_console_wave34.py launcher/tests/test_audit_fixes.py \
  launcher/tests/test_osk.py launcher/tests/test_library_ui.py \
  launcher/tests/test_theme.py
```

`test_console_devmode` is milestone 020's (developer mode), and
`test_devmode_ui` draws its screens headless, in both modes, against the
real couchmix-system over a pretend root, a key sent to it over TCP.

`test_console_timezone` is the time zone's (decided 2026-10-08), and
`test_timezone_ui` draws Settings > Time zone, its pickers and the
setup's last step against the real couchmix-system, with the zone looked
up from a stand-in on localhost during the setup and set through a
pretend timedated, and checks the clock is drawn again in the new zone at
once.

`test_console_living` is milestone 016's: the screen dimming and going
off, B on the starting screen, playtime in Game info, and the controller
test. `test_console_profiles` is milestone 017's (profiles), and
`test_profiles_ui` draws its screens headless, in both modes.
`test_console_network` is milestone 018's (Wi-Fi and the first-time
setup, and milestone 020's Wi-Fi country in it), and `test_network_ui`
draws them against the real couchmix-system with the sim's pretend nmcli
(and its pretend iw and country helper: the setup with a country
announced, and with none, picked). `test_console_settings` and
`test_settings_ui` (milestone 006: Settings, the power menu, home's place)
use the real couchmix-system from `../system`. `test_theme` checks the
colours and covers against the
mockups' own (`tests/design_reference.json`, made from `docs/design` by
`tests/design_reference.js` with node), and `test_launcher_ui`'s `Design`
compares Home shelves, a suspended game and its Options menu with the Qt
screenshot references, in light and dark. `test_library_screens` does the same for
All games, and draws Game info and Add a game (no mockups of their own)
in both, checking their content and screen bounds.
`test_system_ui` does the same for Settings and the pairing screen, and
draws every Settings section, every dialog, the power menu, toasts and the
starting screen in both. `test_home_shelf_navigation` drives the controller
through Home's shelves and the Home, Library and Search header.
`test_itch_screens`, `test_moonlight_screens` and `test_wave14_qml_screens`
draw the itch.io, Moonlight, Catalogs, LAN Drop and GOG screens and the
achievement toasts. `test_power` checks the power button's scan, and
`test_sockets` checks `LineSocket` against a real Unix socket.

The rest need PySide6, so they run in the sim image. From the repo root,
after building `couchmix-sim` (`console/README.md`):

```sh
docker build -t m5-sim -f launcher/sim/Dockerfile launcher
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_launcher_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_settings_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_system_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_devmode_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_timezone_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest \
  tests.test_library_screens tests.test_home_shelf_navigation tests.test_profiles_ui \
  tests.test_network_ui tests.test_itch_screens tests.test_moonlight_screens \
  tests.test_wave14_qml_screens tests.test_power tests.test_sockets
docker run --rm --network none --security-opt seccomp=unconfined \
  --security-opt apparmor=unconfined --security-opt systempaths=unconfined \
  -e CONSOLE=/repo/console -v "$PWD":/repo -w /repo/launcher m5-sim sh -c \
  '. ../console/sim/start-labwc.sh && python3 -m unittest -v tests.test_launcher_library'
```

`test_launcher_library` plays its games in the real jail (milestone 021),
which bwrap can build in Docker only with those security options, under
labwc; without them its play tests skip.

Outside Docker, a Python with PySide6 (a virtualenv will do) runs the same
suites from `launcher/` on Qt's offscreen platform, for example:

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH=.:../console python3 -m unittest tests.test_launcher_ui tests.test_system_ui
```

`COUCHMIX_SCREENS=<dir>` saves what those tests render.

## In the sim

```sh
docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens   # every screen
docker run --rm -e APPEARANCE=dark -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens
docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh real      # a real game
docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh design    # against the mockups
docker run --rm -e QT_QPA_PLATFORM=offscreen -v "$PWD":/repo m5-sim python3 /repo/launcher/sim/compare.py
```

`screens` goes through every screen against the fake supervisor's demo
library, with presses as couchmix-input sends them: home and its top bar,
All games, the Options menu, Game info in each state, Add a game, every
Settings section, the pairing screen and a BlueZ prompt, toasts, a game
suspended by Home and by a lost pad (with the pairing screen over it), the
starting screen, every dialog and the power menu. With `APPEARANCE=dark`
the launcher starts dark (as from `launcher-state.json`), into
`sim-screens-dark/`. `real` starts probe.cmx from home on the real
supervisor and runner, times Home and A on the suspended game, and closes
it from its Options.

`design` shoots home, All games, a suspended game and its Options menu,
Settings and the pairing screen in light and dark (on the Settings mockup's
TV, `sim/design-tv.json`), each beside its mockup with the difference (`*-vs-mockup.png`), and
says in `summary.json` how much of each differs. `compare.py` then lays
the three runs out beside the mockups in `docs/design/compare/` (not
committed).

Screenshots (grim, 1920x1080) and logs land in `launcher/results/`. The
console's sim checks need this launcher: `console/sim/run-checks.sh` won't
run unless `COUCHMIX_LAUNCHER` points at it, mounted; see `sim/init.sh` for
the systemd sim. In that container, after `systemd-run-checks.sh`,
`drive.py systemd` (the command is in `init.sh`'s header) kills and restarts
the launcher's unit (back in under 2 s, Home's place kept), restarts it under
a running game (nothing drawn over it, the game kept focused) and under a
suspended one, and presses Home the moment a restarted launcher draws its
first frame.

On a desktop with PySide6, `python3 launcher/sim/menu_preview.py` opens
the menus in a 1280x720 window against the fake supervisor's design
library: arrow keys move, Enter selects, Escape goes back and F1 returns
Home.

## On the Pi or ROCK 5C

It's the default on both Raspberry Pi 5 and Radxa ROCK 5C: `console/pi/deploy.sh`
copies `launcher/` to `~/couchmix-launcher` along with the console services, and
`console/pi/setup.sh` runs `install-pi.sh` (path kept stable on both boards),
which installs PySide6 from apt (`packages.txt`) and puts this unit in place. To
update only the launcher, from the Mac:

```sh
launcher/deploy.sh --who "<who>" pi@couchmix.local [--units-only]
```

It restarts the launcher, so it waits while someone else holds the console's
claim (`console/pi/claim.sh`, the repo's `CLAUDE.md`); `--who` is your name
on yours.

## A keyboard

For development: arrows, Enter (A), Escape (B), Backspace (X), Page Up and
Down (LB, RB), F1 or Home (Home), F2 (Y), F3 or the Menu key (Start, the
Options button), and the power key (the power menu, as the Pi 5's `pwr_button`
or ROCK 5C's `rk805 pwrkey` physical power button). On Add a game, typing and
Ctrl+V go into the field and Home and End move the caret.

## Pane layouts

Reuse these layouts for new screens. Add a standard layout when an interaction needs a different arrangement. Each layout supplies the glass surface and padding.

| Layout | Use it for | Examples |
| --- | --- | --- |
| `WidePane` | A single workspace that needs the whole width, such as a grid or keyboard. Supply its content bounds in page coordinates. | Library, Add a game, profile editor, store browsers |
| `SplitPane` | A leading column for navigation or identity and a wider detail column. Supply a Column in each slot. | Settings, Profile |
| `TaskPane` | A centered stack for one task. Add its title, instructions, and controls in reading order. The panel sizes to its contents. | Pair a controller, Wi-Fi setup, TV setup |

The top-level pages share one header row. The pane title aligns with the leading content below. A vertical hairline separates the title from the navigation buttons. The clock, profile avatar, and Settings button sit together on the right. Focus scales around the center and can extend past that margin. The glass extends past the content columns to leave room at full focus pulse. Home shows its shelves inside the shared glass pane. Selecting a main pane resizes the shared glass with a bounce on all four edges while the content holds its size.

## Home and the buttons

Home opens on Continue Playing, with a suspended game first. Down moves through Featured Picks, Couch Co-op and the other shelves. Focus moves between fully visible shelves before the pane scrolls. A on a game starts it (or
downloads it, or opens Game info when it can't be played). Options (+ on a
Nintendo pad, Menu on Xbox, Options on PlayStation, Start on any other)
opens its menu: Game info, Download when it isn't installed, and Delete,
which takes the game and its cart and keeps its save, so adding it again
brings the progress back (milestone 015: one Delete for Uninstall and
Remove from library); on the suspended game, only Close game and Game info
(the supervisor refuses the rest while it runs). Home during a game
suspends it and shows home, the game first; A on it, or Home again,
resumes. Once Close game is chosen its tile says Closing... and nothing
resumes it until it's gone.

The PC Streaming shelf lists paired Sunshine PCs and pinned Moonlight games. Select **Pair a PC** to connect another host.

Up from Continue Playing focuses Home. Up from the first Library row focuses Library. Left and Right move between Home, Library, Search, Profile, and Settings. The focused icon expands into a labeled pill in the room’s accent color. The page heading identifies the open section. Press A
to open the focused tab, Down to return to the visible page, or B to return
to the home row. A focused game tile grows and gently pulses. When focus
moves to the top bar, the game tile returns to its normal size.

Every dialog has two buttons, the action at the left and Cancel at the
right ("Close and start" | "Cancel"): left and right move the focus, A
presses the focused one, B cancels. The focus starts on the action, except
where it can't be taken back (Delete, Clear save data, Forget, Restart,
Shut down), which start on Cancel.

Settings has its sections at the left (Display, Sound, Controllers,
Network, PC Streaming, Storage, Time zone, About, Power) and the focused one's settings
at the right; A or
right goes in among them, B or left comes back out. Display has the TV
mode, one row saying what's in use ("Automatic  1920 × 1080 at 60 Hz"),
whose A opens a picker with every mode the TV offers (Automatic first,
seven at a time). Room background defaults to Automatic and follows local
time. Dawn, Midday and Golden hour use the light palette. Dusk and Late
night use the dark palette. Choosing a room fixes both the artwork and
palette until Automatic is selected again. The launcher saves the room
choice in `launcher-state.json` alongside home's place. Sound's volume plays a
short tick at the new level on each step (couchmix-system). Display also
has Screen off after (5, 15 or 30 minutes, 1 hour, or Never;
15 by default), kept in couchmix-system's `settings.json`. Controllers
has Pair a controller, Change player order (with a pad connected) and the
pads, by player number. A on a connected paired pad offers Test and
Forget; on one that isn't connected it asks to forget it; on one by cable
it opens Test.

Time zone (decided 2026-10-08) is one row, the zone in use ("Los Angeles
United States"), and under it how it came to be: on a console from the
image couchmix-system looks it up the first time it's online (connectivity
full), and says so after a restart too; if it couldn't, choose it here. A
console set up from a computer says nothing there. A opens the
regions as tzdata names them (Americas, Europe, ...), and A on one its
cities, each with its country, seven at a time, LB and RB a letter at a
time, the zone in use ticked; B goes back a level. A city chosen is set
through couchmix-system and never looked up after. The setup's last step
says the zone under its buttons, and the top bar's clock is drawn again as
soon as the zone changes.

The test screen (milestone 016) draws the pad flat, its buttons, sticks
and triggers live from couchmix-input's `test_pad` stream, named as the
pad's own labels. Every press shows and none acts, Home included
(couchmix-input holds it back from the supervisor), B too: held for 2 s it
leaves, with a ring filling round "Hold B to leave" (milestone 018). The
triggers drive the pad's motors, ZL the left and ZR the right, as hard as
they're pulled (couchmix-input does that, through a Switch pad's hidraw
node as the runner does).

## Developer mode

Hidden, as a phone's is (milestone 020): in Settings > About, A on the
version line (its first row, the launcher's version) 7 times, a toast
counting down from the third ("Press A 4 more times for developer
mode."), each taking the last one's place. Presses 4 s apart start again.
The Developer mode screen, laid out as the pairing screen:

- **Off:** what it does, Turn on and Cancel, the focus on Cancel (so the
  presses that got there don't turn it on). Turning on shows the pairing
  screen's spinner, then a code at once.
- **The code:** six digits, big, and `dev/couchmix-dev enroll 482913`
  under them; it works for 5 minutes, and says when a wrong code has been
  sent. A key coming in is ticked ("Added me@mac's key.", its
  fingerprint), a code run out or too many wrong ones say so, with New
  code. Done, B, Home or anything else that leaves the screen ends the
  code: it's only good while it's on the TV.
- **On:** developer mode, SSH (`couchmix@couchmix.local`), the keys and
  the bench's tools, with Add a key and Turn off, which asks first, on
  Cancel.
- **Set up by setup.sh** (the dev Pi): "On, set up by setup.sh", and no
  Turn off.

With it on, Settings says so beside About ("Developer mode on"), and one
A on the version line opens the screen. couchmix-system does the work
(its `devmode.py`). About also shows the board's `Model` (from
`/proc/device-tree/model`, such as Raspberry Pi 5 or Radxa ROCK 5C) when
known, along with uptime, temperature, and throttling on boards that report it.

## Wi-Fi and the first-time setup

Settings > Network (milestone 018) shows Ethernet when it's plugged in, the
Wi-Fi network in use with its signal and Connected (or No internet), and
the networks nearby, strongest first, a lock on the secured ones. A on one
joins it: a saved or open one at once, a secured one after its password
on the password keyboard (every key a US keyboard has, Shift for each
key's other character, the characters dots until Show). The join screen
says how it goes, then Connected or a plain sentence: that password
didn't work, out of range, no internet. couchmix-system does the joining
(its `network.py`): the network in use stays until the new one works, and
if it doesn't the console goes back to it and says so ("Back on X"). A on
the network in use, or Forget on a saved one, asks first on Cancel; the
one in use asks twice. B on the join screen leaves it (so do Home and the
pairing screen), and a toast says how it went; another join waits for it
("Still joining X."). Nothing typed is logged, nor the presses on the
password keyboard: in order they'd spell it, so the launcher only counts
them and couchmix-input logs them unnamed (`quiet`) while it's up.

The first-time setup runs while couchmix-system says so (its marker,
`~/couchmix/first-setup`, which `console/pi/setup.sh` doesn't write): the
pairing screen (A is Next), Wi-Fi (skipped when the console is online
already, by cable or the Imager's settings; "Set up Wi-Fi later" is always
the list's last row in view, and Up from the first network goes to it),
Who's playing (the profile form renaming the first profile), and the TV check
("Does this look right?": Keep, or the TV mode picker), each with "Step N
of 4" in the top bar. Home does nothing meanwhile. It ends on home, and
the marker goes. To run it again, a hidden command:
`python3 -m couchmix_system --send '{"cmd": "setup", "run": true}'` from
`~/couchmix-system`.

## Profiles

Each player gets an illustrated avatar and can pick from 32 designs in
**Choose avatar** during setup or in **Add profile** or **Edit profile**.
The console assigns an unused avatar at random to new and existing profiles
that need one. Players can edit their name (up to 16 characters) and avatar. The supervisor remembers the active player and up to
eight profiles. Each profile has its own saves, playtime and recent games.
The library, settings and player order are shared. The Profile tab shows four avatars per row with player names underneath. A check marks the active player. Press A on a player to switch to that profile, or choose Edit profile in the left column to rename, change avatar, or delete. The final + opens Add profile while there are fewer than eight players.
Choosing another player switches to their profile;
with a game suspended it asks "Close X and switch to Y?" first, as the save
is its profile's. Add profile is its own screen: the name on a keyboard of
letters, digits and a space (a capital starts each word), and Choose avatar
under the name. Edit profile, in the Profile tab's left column, has Name,
Avatar and Delete profile rows, and Delete profile asks "Delete Sam and
Sam's saves?" on Cancel. The last profile has no Delete, and neither has
one whose game is suspended. Home's place is kept
per profile in `launcher-state.json`.

With two or more profiles, Who's playing comes up at boot (a file in the
runtime directory, `couchmix-whos-playing`, says it has this boot, so a
launcher that restarts doesn't ask again) and when the screen wakes from
off, the profile playing focused: one A carries on. B does nothing there
(Home goes home, as the one playing). With one profile it never comes,
and nothing else asks.

## The screen going dark, and a slow start

With nobody pressing anything over the screens (a suspended game counts;
a game that's playing never dims), the screen dims to about 30% a third
of the way into Screen off after (at least 2 minutes in), and at the end
goes black and couchmix-system turns the output off through wlroots'
output power management (`wlopm`), so the TV shows no signal and can
sleep. The launcher freezes on the veil's last frame and draws nothing
until it wakes (`slept` records what it cost). Any press on any pad, the
power button, a key, or a pad connecting wakes it, and that press does
nothing else, nor do its repeats; couchmix-input doesn't send that Home on
to the supervisor. A BlueZ prompt, or a pad starting to pair on the
pairing screen, wakes it too. If the output doesn't come back on (`wlopm`
failing), the launcher asks again after 2, 5, 10 and then every 30
seconds, and on any press. The logs have `screen_dim`, `screen_off`,
`screen_wake` and `slept` (the launcher's) and `output_power`
(couchmix-system's).

On the starting screen, B cancels: the supervisor stops the launch as
Close game does (it doesn't count toward the failure block), and the
screens come back as they were.

Home builds its collections from library metadata. Couch Co-op uses local games
that support two or more players. Old School Classics includes Libretro games and
titles tagged retro, arcade, or puzzle. Indie Gems & Quick Play includes TIC-80
games, Homebrew Hub titles, and games tagged indie, casual, or quick play. Browse
by Genre searches both the library and catalogs using their genre tags.

Library shows six games per row, with Add your own games at the end. X cycles
through All games, Installed, and Streamed. Y cycles through Recently played,
A–Z, and Most played. The selected filter and sort appear above the grid.
Game info, laid out as Settings, has the game's buttons down the left
(what A on its tile does: Play, Download or Pause download; then the
network permission, Delete, Clear save data; for the suspended game,
Resume and, when allowed, Deny network) and only the facts its record has, first how long it's been
played ("3 h 20 min", the supervisor's count of time in front) and when.

Network consent lists each requested host, port and TCP or UDP transport.
Up and Down page through longer lists. Allow connections or Play offline
waits for the supervisor to confirm that the choice was saved before
launching; B goes back without starting the game. Changes to the requested
connections require a new choice. Deny network on a suspended game revokes
its current connections.

## Pads

A is the button that confirms and B the one that goes back, by their
labels: on a Nintendo pad (an 8BitDo in Switch mode is one) A is the right
button, on Xbox and PlayStation pads the bottom one (couchmix-input maps
them). The on-screen instructions use the labels of the pad pressed last,
including × and ○ for PlayStation.

Pads pair on the pairing screen (Settings > Controllers > Pair a controller), which
pairs every pad put in pairing mode while it's up and lists each with its
player number. It opens by itself when no controller has been connected for
3 s, over a game whose last pad dropped too, and stays until B or Done. In
the library a pad that's gone silent still counts as connected: the kernel
drops one that's really gone, within the 5 s link supervision timeout
couchmix-bt gives each gamepad. Mid-game one silent for about 5 s counts as
gone: the game is paused at once, and the pairing screen comes over it
without waiting for the kernel (milestone 015). The console's physical power
button (`pwr_button` on Pi 5, `rk805 pwrkey` on ROCK 5C) opens the power menu
(Restart, Shut down, Cancel), including while a game is in front. Restart and Shut down's
confirm, there and in Settings, opens on Cancel: A presses the focused
button.

Change player order (Settings > Controllers): A on each pad in the order
wanted makes it the next player, and its LEDs follow at once. Done comes,
focused, once every pad has pressed (milestone 018); B leaves at any time,
and the pads that didn't press keep their order after those that did.
couchmix-input keeps the order as the library's numbering, which reaches
games through the supervisor's sticky slots (`COUCHMIX_PAD_SLOTS`); a
suspended game keeps its own until it's started again.
