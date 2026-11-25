# Couchmix Launcher MVP status

Every item in the [Couchmix Launcher MVP](mvp.md), checked on 2026-10-03 against
the code on this branch (milestone 007, task 1), then updated for the gaps built after
it: networking per game, the launcher's reboot fallback, the launch
deadline's tests, Restart game, Browse library over a paused game, the
starting screen, and bounded logs. The Mac flow (T, and B's and Q's Mac
items) was updated in milestone 008, for the dev console and
`couchmix-dev` (branch `m008-tool`, reviewed on `m008-review`). Milestone
009 moved the console to wasmcart ABI 4 and dropped ABI 3 (branch
`m009-v4`, reviewed on `m009-review`, the runner at fork `couchmix-v4`
`d127dc9`). Milestone 021 replaced wasmcart with a runner of our own,
native programs in a bubblewrap jail (branch
`claude/remove-wasmcart-couchmix-aeb552`): every row a game touches says
what the console does now, and every suite and the Pi's bench ran again
on it. Post-MVP milestones 022–025 added itch.io and built-in ARM64
runtimes ([MILESTONE_022.md](MILESTONE_022.md)), Moonlight PC streaming
([MILESTONE_023.md](MILESTONE_023.md)), Wave 1–2 catalogs/LAN Drop/runtimes
([MILESTONE_024.md](MILESTONE_024.md)), and Wave 3–4 3D cores/RetroAchievements/GOG
([MILESTONE_025.md](MILESTONE_025.md)); their offline test suites are
recorded below while the 90 rows track the core MVP. Moonlight is the only streaming system in the current launcher. A status is one of:

- **done:** code, plus a test, bench check or measurement that shows it;
- **partial:** what's missing is said;
- **missing;**
- **needs hands:** the code is there; the item in [HANDS_ON.md](HANDS_ON.md)
  is what's left.

Measurements from the milestone docs are cited only next to the code or
check that produced them.

## What ran

On Milestones 023–025 (updated after migrating game networking from
`slirp4netns` to `pasta` / `passt`, merging Wave 1–4 integrations, and narrowing
streaming to Moonlight PC streaming), offline unit, supervisor, image-pipeline,
and headless PySide6 QML suites in the repository cover 242 tests across
16 suites. On-device Pi 5 and ROCK 5C hardware verification (Moonlight
Gate 0 4K60 V4L2/RKMPP and GLES `HW_RENDER` 3D cores) is still pending.

| Suite | Milestone | Result |
|---|---|---|
| `console/tests/test_moonlight.py`; `console/runner/tests/test_moonlight_runner.py`; `test_network_linux.py` | 023 | 21; 15; 13 |
| `launcher/tests/test_console_moonlight.py`; `image/tests/test_pipeline.py` | 023 | 14; 42 |
| `console/tests/test_catalogs.py`; `test_lan_drop.py`; `test_wave12_runtimes.py`; `test_wave12_store.py` | 024 | 19; 33; 13; 13 |
| `launcher/tests/test_console_wave12.py` | 024 | 14 |
| `console/tests/test_ra_gog.py`; `test_wave34_runtimes.py`; `test_wave34_store.py` | 025 | 13; 9; 7 |
| `launcher/tests/test_console_wave34.py` | 025 | 11 |
| Headless PySide6 QML screens (`test_moonlight_screens.py`, `test_wave14_qml_screens.py`, `QT_QPA_PLATFORM=offscreen`) | 023–025 | 1; 4 |

On the native runner (milestone 021), in the sim and on the Pi: the
Pi's bench checks passed (39, 2 skipped for want of couchmix-bt's fake
backend), and so did the cart sweep's 13 carts, the Pi's pad, rumble and
library tests, couchmix-dev's Pi tests and every suite in the sim. The
tables are in [MILESTONE_021.md](MILESTONE_021.md), Results.

On ABI 4 (milestone 009, branch `m009-review`), all in the sim, on images
rebuilt at the `d127dc9` pin. All passed but `stale_input_sigstop`, as
before. The details are in [MILESTONE_009.md](MILESTONE_009.md), Results.

| Suite | Where | Result |
|---|---|---|
| Launcher logic; couchmix-system | the Mac's Python | 232; 98 (1 skipped) |
| Library (`run-library-tests.sh`) | `couchmix-sim`, no network | 243 |
| Launcher headless UI and power; end to end against the real supervisor and runner | `m5-sim` | 45; 12 |
| couchmix-system against the real runner (`test_power_real` and two more) | `m5-sim` | 31 |
| couchmix-input; with uinput | `m5-sim`; `couchmix-sim` with `/dev` | 31 (2 skipped); 2 |
| couchmix-bt | `cmbt-test` | 66 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's own tests | `couchmix-sim` | 33 |
| The bench: no pad; systemd (and `drive.py systemd`); uinput | `m5-sim`, `m5-sim-systemd` | 14; 18; 20, `stale_input_sigstop` fails |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 59 (4 skipped: they need a Pi) |
| The cart sweep (`console/bench/cart_sweep.py`): 15 Defold carts, blocks4-wat, columns-wat, two ABI 3 carts | `m5-sim`, the network, `/dev` | every v4 cart plays; both v3 carts refused |

Milestone 012 (branch `m12-fixes`: the labels, the power menu, the
pairing screen and couchmix-bt's multi-pad sessions, the runner at the
fork's `couchmix` `d3707c5`), in the sim on images rebuilt at that pin,
all passed but `stale_input_sigstop`, as before. On the Pi: the bench, the
sweep, `couchmix-dev`'s `OnThePi` and the pairing screen's checks. The
details are in [MILESTONE_012.md](MILESTONE_012.md), Results.

| Suite | Where | Result |
|---|---|---|
| Launcher logic; couchmix-system; couchmix-input | the Mac's Python | 250; 98 (1 skipped); 40 (3 skipped) |
| The soak's, the sweep's and the log reader's tests | the Mac's Python | 85 (2 skipped) |
| Library; the scope and boot tests | `couchmix-sim`, no network; the systemd sim | 278 (8 skipped); 21 |
| Launcher headless UI, Settings and power; end to end | `m5-sim` | 57; 12 |
| couchmix-input with uinput (an Xbox 360 pad and a Switch Pro Controller) | `couchmix-sim`, `/dev` | 40 |
| The stand-in's UI, `test_osk`, library | `couchmix-sim` | 55, 46, 8 |
| couchmix-bt | `m12-cmbt-test` | 55 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests, `cursor_test` and `rumble_rate_test` among them | `couchmix-sim`, `/dev` | 37 |
| The bench: no pad; systemd (and `drive.py systemd`); uinput | `m5-sim`, `m5-sim-systemd` | 14; 19; 21, `stale_input_sigstop` fails |
| The bench's `pairing`, `multi_pair`, `no_discovery` with the stand-in | `couchmix-sim`, `/dev` | pass |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 63 (4 skipped: they need a Pi) |
| On the Pi: the bench (uinput); the sweep; `OnThePi` | the Pi | 25, `stale_input_sigstop` fails; every v4 cart plays, both v3 refused; 4 |

Then on `m12-wifi` (the pairing screen's discovery in bursts, and a pad
left with no input device disconnected): couchmix-bt 67; the bench's
`pad_slots`, `pairing`, `multi_pair` and `no_discovery` with both
launchers; `run.sh screens`; the Qt launcher's `test_launcher_ui` 41 and
the stand-in's UI 55; the soak's, sweep's and log reader's 85, all
passing. On the Pi, the Wi-Fi measured with the screen open
([MILESTONE_012.md](MILESTONE_012.md), Results, "The Wi-Fi").

Then on `m12-review` (milestone 012's review: a silent pad still counts
as connected, Restart and Shut down's confirm opens on Cancel, the pairing
screen comes back after couchmix-bt or the launcher restarts, and
discovery waits while a pad that just connected is set up), in the sim:
launcher logic 258; couchmix-system 98 (1 skipped); couchmix-input 40 (3
skipped), and 40 with uinput; the soak's, sweep's and log reader's 85 (2
skipped); library 278 (8 skipped); scope and boot 21; the Qt launcher's
headless UI, Settings, power and `test_sockets` 59, end to end 12; the
stand-in's UI 58, `test_osk` 46, library 8; couchmix-bt 71; `run.sh
screens` and `real`, `drive.py systemd`: pass; the bench without a pad 14,
systemd 19, uinput 21 with `stale_input_sigstop` failing as before, and
`pairing`, `multi_pair`, `no_discovery` and `pad_slots` with the stand-in.
On the Pi, its hands-free checks ([MILESTONE_012.md](MILESTONE_012.md),
Results, "The review").

Milestone 013 (branch `m13-fixes`: no discovery around a gamepad's
connection, a silent pad disconnected once, one record per power-button
press, and Switch pads' rumble written to their hidraw node by the runner,
at the fork's `couchmix` `e046724`), in the sim on images rebuilt at that
pin: launcher logic 260; couchmix-system 98; couchmix-input 41, and 41
with uinput; couchmix-bt 82; the soak's, sweep's and log reader's 85;
library 278; scope and boot 21; the Qt launcher's headless UI, Settings,
power and `test_sockets` 59, end to end 12; the stand-in's UI 58,
`test_osk` 46, library 8; the runner's tests 39; `run.sh screens` and
`real`, `drive.py systemd`: pass; the bench without a pad 14 (on a rerun:
`launch_progress` failed once on a slow swap), systemd 19, uinput 21 with
`stale_input_sigstop` failing as before, and `pairing`, `multi_pair`,
`no_discovery` and `pad_slots` with the stand-in; `couchmix-dev` 63. On
the Pi, without hands: the bench, the sweep, the power button, and the
silent-pad check and the rumble test on fake pads
([MILESTONE_013.md](MILESTONE_013.md), Results). The real 8BitDo's rumble
and pairing are HANDS_ON 6 and 8. Its review (branch `m13-review`, three
fixes to the hold): couchmix-bt 86; the Qt launcher's headless UI,
Settings, power and `test_sockets` 59; the stand-in's UI 58; `run.sh
screens` and `real`: pass; the bench's `pairing`, `multi_pair`,
`no_discovery` and `pad_slots` with both launchers: pass. On the Pi, the
hold ending when a pad drops, with the fake backend, and a restart with
the screen open (MILESTONE_013.md, "The review").

Milestone 014 (branch `m14-fixes`: the launcher's new design and model,
light and dark; Home shows home with the game suspended, A plays, Options
has Close game), in the sim on the images as they were: launcher logic
308; the Qt launcher's headless UI, Settings, the new screens, power and
`test_sockets` 81, end to end 12; couchmix-system 98; couchmix-input 41,
and 41 with uinput; couchmix-bt 86; the soak's, sweep's and log reader's
85; library 278; the stand-in's UI 58, `test_osk` 46, library 8; `run.sh
screens` (light and dark), `real` and `design` (every mocked-up screen
within 0.25-0.78% of its mockup), `drive.py systemd`: pass; the bench
without a pad 14, systemd 19, uinput 25 with the Qt launcher and 19 with
the stand-in, `stale_input_sigstop` failing as before. On the Pi: the
bench, the performance numbers (0 dropped frames browsing, 5.5% of a core
animating and 0 hidden, Home p95 18.9-20.8 ms, 145-154 MB PSS, 1.20 s
after a kill) and grim screenshots in both modes
([MILESTONE_014.md](MILESTONE_014.md), Results). The hands-on look is
HANDS_ON's "Milestone 014".

Milestone 014's review (branch `m14-review`) changed several things:
- The suspended game offers only what works on it.
- Close game shows Closing... and nothing resumes the game meanwhile. The
  supervisor refuses that resume too.
- The Options menu goes with its tile.
- The type is a step heavier, matching the approved shots' ink.
- Text edges are grey, and muted and coral text holds 4.5:1 on panels.
- Dialogs and toasts balance their lines. The pairing screen keeps Done
  clear of the hints, and All games shows two whole rows.

All tests pass: launcher logic 316, the headless UI 81, end to end 12,
library 279, and the stand-in's 58, 46 and 8. The `screens`, `real` and
`design` runs pass, and the design run now also weighs the ink. Bench
results:
- the sim's bench: 14, 25, 19 and 19 pass, `stale_input_sigstop` failing
  as before;
- `drive.py systemd`: 14 pass;
- on the Pi, the new-model checks and the performance numbers hold: 0
  dropped frames, 5.4% / 0.00% CPU, Home p95 18.4-22.7 ms, 145-155 MB
  PSS, 1.20 s after a kill.

Milestone 015 (branch `m15`) made the ten changes from the user's first
session with the new launcher:
- one Delete for Uninstall and Remove (the save is kept);
- dialogs whose buttons have a focus;
- the TV mode as one row with a picker;
- All games' next row peeking in;
- the top bar's focus shrinks the game tile;
- a tick on each volume step;
- Change player order;
- a 5 s link supervision timeout on every gamepad (couchmix-bt, through a
  helper with `cap_net_raw`), and the pairing screen about 5 s into a
  pad's silence mid-game (5.1 s on the Pi, against about 15-23 s before).

Every suite passes as before (launcher logic 356, couchmix-bt 91). On the
Pi the bench passes as before plus `pad_silent_pairing`, and milestone
014's numbers hold ([MILESTONE_015.md](MILESTONE_015.md), Results).
HANDS_ON's "Milestone 015" is the hands-on part.

Before ABI 4, on the code with the gaps built (branch `m007-gaps`), all
passed:

| Suite | Where | Result |
|---|---|---|
| Launcher logic: `test_console`, `test_console_settings`, `test_osk`, `test_library_ui` | the Mac's Python, standard library only | 224 |
| couchmix-system: `system/tests` | the Mac's Python | 98 (1 skipped, below) |
| Restart over a paused game, real runner: `test_power_real` | `m7-net-sim` | 1 |
| Library: urls, validator, fetch, store, supervisor (`console/tests/run-library-tests.sh`) | `couchmix-sim`, no network | 212 |
| Crash injection: `test_library_crash`, default loops | `couchmix-sim`, no network | 4 |
| Launcher headless UI: `test_launcher_ui`, `test_settings_ui`, `test_power` | `m7-net-sim` | 41 |
| Launcher end to end against the real supervisor and runner: `test_launcher_library` | `m7-net-sim`, no network | 12 |
| couchmix-bt against python-dbusmock | `cmbt-test` | 66 |
| couchmix-input | `m7-net-sim` | 31 (2 skipped: need `/dev/uinput`) |
| couchmix-system's sound against real PipeWire (`system/sim/pipewire/check.sh`) | `m6-pw` | every check ok |
| The bench without a pad, Qt launcher and couchmix-system (`console/sim/run-checks.sh checks --pad none`) | `m7-net-sim` | every check that runs passes; pad and systemd checks skip |
| The bench without a pad in the systemd sim (`console/sim/systemd-run-checks.sh checks --pad none`) | `m7-gaps-sd` (couchmix-sim + systemd + the launcher's packages) | every check that runs passes, including `restart_launcher`, `restart_supervisor`, `reboot_fallback`, `reboot_fallback_launcher` |
| The launcher's sim drives (`launcher/sim/run.sh screens`, `run.sh real`) | `m7-net-sim` | pass |

Not run here: the uinput sim bench (it needs `/dev`, which another task's
container had mounted the whole time), the runner's own tests (the runner
is unchanged since networking per game), and anything on the Pi. Bench
results below are from the milestone docs unless they name a check added
in milestone 007, which ran in the sim.

Milestone 006's Pi checks (mode switching, the HDMI recording, Restart
timing) are in its Results, which landed after this audit; the I and P
items below cite tests only.

The review afterwards ran the uinput sim bench too: every check passed but
`stale_input_sigstop` (known since milestone 005; cooperative pause is the
default), `home_library_resume` included.

For the Mac flow (milestone 008, branches `m008-tool` and its review,
`m008-review`), all passed:

| Suite | Where | Result |
|---|---|---|
| `couchmix-dev` without Docker, the RFB client and vnc-proxy (`dev/tests`: `test_tool.Offline`, `test_tool.Cycle` against a fake supervisor, `test_tool.Ssh`, `test_rfb`, `test_vnc_proxy`) | the Mac's Python 3.13, and `python:3.9-slim` | 30 |
| `couchmix-dev` against the dev console, with a scratch project built in Docker and the screen read over VNC (`test_tool.Sim`) | the dev image | 11 |
| `couchmix-dev --target pi` over ssh, against a container that plays the Pi (`test_tool.FakePi`, and `test_tool.OnThePi` pointed at it) | the dev image with sshd | 10 |
| The dev console from the keyboard over VNC, the clipboard, and its state across down and up (`test_console`) | the dev image | 11 |
| Launcher logic, with `carts_changed` | the Mac's Python | 227 |
| Launcher headless UI and power (`test_launcher_ui`, `test_settings_ui`, `test_power`); the library end to end (`test_launcher_library`) | the launcher's sim image | 41; 12 |
| The library suite (`run-library-tests.sh`), the supervisor's 79 with `carts_changed` among them | `couchmix-sim`, no network | 217 |
| The sim bench without a pad (`run-checks.sh checks --pad none`, the Qt launcher and couchmix-system) | the launcher's sim image | 14 pass; the rest need uinput or systemd |

`test_tool.OnThePi` hasn't run on a Pi: it is milestone 008's task 4.

## Summary

90 items (J's second points at B).

| Status | Items |
|---|---|
| done | 78 |
| partial | 9 |
| missing | 0 |
| needs hands | 2 |

What's partial:
- **The Mac flow (B):** a mouse, and nobody has looked at the console in
  Screen Sharing's window or full screen.
- **Game info (E):** `Console.page_view` shows `Creator`, `Source`, `Runtime`
  and cached store/catalog covers, while an installed `.cmx` manifest's
  `description` and embedded `cover` path aren't shown on `GamePage`, and
  missing fields are omitted rather than saying "Not provided".
- **Profiles (K):** every setting is shared, as milestone 017 decided.
- **What milestone 021's native runner leaves to the game, or hasn't
  re-validated on hardware yet (L, Q):** a game saves when and how it chooses,
  so periodic saves, a save it can't read and SIGINT are its own. Opt-in
  per-game networking (`pasta` and namespace-local `nftables`,
  [NETWORK.md](NETWORK.md)) is implemented, with live `pasta` hardware load and
  full launch-flow measurements still pending.
After milestone 007: 72 done, 1 partial, 11 missing, all the Mac flow. At
the audit, before the gaps were built: 65 done, 5 partial, 14 missing.

## A First setup and startup

| Item | Status | Evidence |
|---|---|---|
| Startup directly into the launcher | done | `console/pi/setup.sh` (tty1 autologin execs labwc), `pi/labwc/autostart` starts `couchmix.target`. M005 on the Pi: cold start 1.87 s; bench `restart_launcher` 1.21 s. Milestone 011 trimmed the boot (cloud-init off, the autologin waiting for neither idle jobs nor NetworkManager, `quiet`): on the Pi the launcher's first frame comes 8.0-9.0 s after the kernel starts, from 17.2 s (milestone 011's boot profile, three restarts). labwc now starts within a second of the display's driver, so getty retries it for about 40 s rather than five times at once (`pi/boot/getty-tty1.conf`, `test_boot`). |
| Create the default local profile | done | Supervisor `--profile default`; with no `profiles.json`, `Library.load_profiles` makes it Player 1 and active, and a game's `saves/default/<id>/` is made at its first launch (`Supervisor.launch`). `Profiles.test_the_list_and_status`, `KeepsSaves.test_a_game_that_saved_nothing_has_no_save`, `Launch.test_launch_by_id_runs_the_tree_in_its_jail` (the jail's `/save` is `saves/default/<id>/`). |
| Recover into the launcher after an interrupted session or failed launch | done | `Supervisor.reap_stale`, `Library.reconcile`; `Restart.*` tests in `test_library_supervisor`; bench `restart_supervisor` (M001 Pi: back in 1.5 s, orphan stopped); `test_a_refused_launch_shows_home_again`. |
| Remember the selected game and library position | done | `Console.restore_place` / `save_place` (`launcher-state.json`); `Place.test_kept_across_a_restart`, `test_settings_ui.test_the_place_survives_a_restart`. |

## B Navigation and basic interface

| Item | Status | Evidence |
|---|---|---|
| Complete operation with a D-pad, sticks and buttons | done | couchmix-input: stick as d-pad (`test_stick_is_a_dpad_with_hysteresis`); every screen is a `Console.press` handler; `test_add_a_game_with_the_pad_then_play_and_remove_it` runs a whole flow by pad. |
| Consistent confirm, back and Home | done | `Console.press` and `press_dialog` in `console.py`: A confirms, B backs out everywhere. Home during a game suspends it and shows home with the game first and focused; A on it, or Home again, resumes; Home with nothing suspended goes back to home from any screen (milestone 014: `Console.suspended`, `go_home`; `test_console`'s Home tests, `test_home_and_resume_rebuild_nothing`, bench `home_resume_*`, `home_library_resume`). Since milestone 012, A and B are the pad's labels: on a Nintendo-layout pad (SDL's Switch types, or vendor 057E, so the 8BitDo in Switch mode) A, the right button, confirms and B, the bottom one, goes back (couchmix-input's `LAYOUT_BUTTONS`; `Layouts`, `test_confirm_and_back_follow_a_nintendo_pads_labels`, and uinput copies of a Switch Pro Controller and an Xbox 360 pad in the sim: `test_a_nintendo_pad_confirms_with_a_and_an_xbox_pad_with_its_bottom_button`). Each pad's layout is in couchmix-input's pads, and dialogs and controller prompts name the buttons of the pad pressed last (× and ○ on a PlayStation pad, and Options as +, ≡ or Start; `glyph`, `FACE_LABELS` and `PAD_LABELS` in `console.py`, `ButtonNames`). Home held no longer opens Power (it's how an 8BitDo turns off); the Pi's power button does (`PowerMenu`, below in P). Not yet on the 8BitDo itself: milestone 012's second session, and the new UI is HANDS_ON's milestone 014 list. |
| Clear focus indicators | done | Milestone 014: an accent ring with a ground-coloured gap on the focused tile, row, key or button, and the focused tile on home grows (`Tile.qml`, `Ringed.qml`, the mockups in `docs/design/`); screenshots of every screen in both modes come from `launcher/sim/compare.py`. |
| Readable text from across a room | needs hands | HANDS_ON 16. Text is 28-64 px at 1080p, except the library's status badges (21 px) and a pad's battery line on Controllers (26 px). `test_long_text_fits_at_1080p`. |
| Restore focus after a dialog or a game | done | `test_delete_asks_first_on_cancel` (Cancel or B keeps the focus on the game), `test_b_goes_back_to_its_tile`; back from a game to its page: `test_clear_first_then_launch`. |
| On-screen keyboard for URLs | done | `osk.py`; `test_osk`, `AddGame.test_type_with_the_pad_and_add`. Whether typing a URL with a pad is quick enough is HANDS_ON 9. |
| Clipboard and keyboard/mouse input on the Mac | partial | The Mac plays the dev console (`dev/`) over VNC. Keyboard: the launcher's keys, and F1 or Escape for Home over a game, a labwc keybind (`dev/console/rc.xml`). Keyboard input for games is out of scope (decided 2026-10-06): the console maps no keys to pads, though a game that reads the keyboard gets it over Wayland, and the probe maps keys onto its own pad 0 (`console/carts/src/probe.c`), which is how `test_console.Keyboard` plays it. Clipboard: a viewer's clipboard reaches the console's (wayvnc puts it on the Wayland clipboard), and Ctrl+V pastes it into Add a game, which sends the URL to the supervisor (`test_console.Clipboard`, with `rfb.py`'s ClientCutText). Missing: a mouse (nothing handles one, and the cursor is hidden); whether Screen Sharing itself sends its clipboard to wayvnc, and which key its Command+V arrives as, is untried. |
| Windowed and fullscreen modes | partial | The console is a Screen Sharing window (`couchmix-dev up` opens it), which Screen Sharing also shows full screen and scales. Screen Sharing connected and got whole 1080p frames (milestone 008, task 1), but nobody has looked at either mode. The native `--windowed` path is out of scope (M008). |

## C Home screen and library

| Item | Status | Evidence |
|---|---|---|
| All added games | done | Library (via the top bar's Home / Library / Search destinations in `LauncherMenus`, `navigation.py`, or Home's All games tile): the whole library, six across, then Add a game (`Console.all_items`, `AllGames.qml`); `test_console`'s All games tests, `test_library_screens`. Home displays curated shelves (`BrowseShelves.qml`) and `row_items` (the suspended game first, up to twelve recently played games, and All games). |
| Recently played games | done | Sorted by `last_played` (`store.cmd_library`, `library_ui.sort_games`); `test_recently_played_first`, `Sorting.test_recently_played_first_then_newest_added`. |
| Continue the currently running game | done | Milestone 014: Home during a game shows home, the game's tile first, focused and marked Suspended; A on it resumes (`Console.choose`, `resume`). Its Options menu has Close game (the supervisor's Quit: SIGTERM, or a close of its window for a game with no SIGTERM handler, such as Defold's, so the game can save as it quits, with a force kill if it won't go) and Game info, which has Resume: nothing the supervisor refuses on a running game (milestone 014's review). Once Close game is chosen the tile says Closing... and nothing resumes it; the supervisor refuses a resume while a game is on its way out (`test_nothing_resumes_a_game_that_is_closing`, `QuitTimeout.test_a_paused_game_on_its_way_out_isnt_resumed`, `drive.py screens`). A on another game asks "Close X and start Y?", then quits the suspended one and plays the other once the state is idle (`ask_switch`, `switched`). `test_console`, `test_launcher_ui.test_home_and_resume_rebuild_nothing`, `test_home_over_a_game_off_the_row_rebuilds_nothing`, end to end `test_home_suspends_and_another_game_closes_it` (the real jail, savecart's save written as it quits). Bench `home_library_resume`, `options_close` (uinput pad, Qt launcher; on the Pi, milestone 021). |

## E Individual game pages

| Item | Status | Evidence |
|---|---|---|
| Show what the manifest provides | partial | Game info (`Console.page_view`) shows name, source, runtime, creator, version, size, players, save data, played, last played, address and declared network endpoints, plus cached store/catalog cover art when present (`covers.py`; catalog and GOG previews also show `description`). `library_ui.endpoint_labels` reads `endpoints`; the consent dialog pages through every host, port and transport (`test_library_ui.Network`, `test_console.Network`). The .cmx manifest also provides `description` and an embedded `cover` path (`runner/manifest.py`), which the validator and record keep, but installed .cmx pages do not display `description` and .cmx covers fall back to generated ID covers unless cached externally (`covers.py`). Missing: installed .cmx `description` and embedded cart cover on screen. |
| "Not provided" for missing metadata | partial | Since milestone 014 Game info leaves out a fact the record doesn't have, or that isn't known until the game is downloaded, instead of saying "Not provided" (the design's "no detail that isn't needed"; `page_view`). `library_ui.NOT_PROVIDED` is still there (`test_library_ui`'s `test_manifest_defaults`, `test_facts_after_install`); `test_library_screens.test_every_state_in_both_modes` checks Game info shows neither it nor `NOT_KNOWN`. Missing: the words, if the MVP wants them back (the user's call). |
| Download and remove | done | `library_ui.actions`; `test_launcher_library.test_add_play_delete_readd_and_play_on` (end to end). |
| A clear explanation when a game can't run | done | `library_ui.UNPLAYABLE`, a sentence for each refusal reason (`format_unsupported`, `runtime_unsupported`, `bad_elf`, `static_binary`, `no_present`, `missing_library` and the rest, MILESTONE_021; `States.test_a_sentence_for_every_refusal`), and a toast for what ends a launch, a jail the console couldn't build among them (`console.REASONS`, `Toasts.test_a_game_the_console_cant_run`); `test_library_ui.test_unplayable_says_why`, end to end `Errors.test_refused_carts_say_why` (a cart for another format and a static program, through the real validator), `RealJail.test_a_library_the_console_lacks`. The cart sweep's static program is refused as `static_binary` (milestone 021, sim). |

## F Adding and downloading games

| Item | Status | Evidence |
|---|---|---|
| Add a game by URL | done | `Library.cmd_add`; `test_add_progress_installed`, `test_type_with_the_pad_and_add`. |
| Download progress | done | `library_ui.progress`; `test_progress`, `test_progress_is_throttled`. |
| Cancel and retry downloads | done | Cancel keeps what was downloaded and Resume picks it up (`Cancel.test_cancel_then_resume`), whatever stopped the worker (store `KeptDownloads`); Discard download deletes it after a question that says how much (`test_discard_download_gives_the_space_back`, launcher `test_cancel_keeps_it_and_discard_asks_first`). An interrupted download keeps it too (`test_interrupted_then_resume`). `test_failed_then_retry`, `test_failed_download_explains_and_retries`. |
| Validate the cart before it's playable | done | `validate.validate` at install, in the fetch worker, then `validate.extract` unpacks the cart to `library/<id>/root/` (through `root.part`, renamed once whole), with how far it's got: "Checking the cartridge... 45%" (`Verifying.*`, `test_verifying_says_how_far_it_has_got`), paced to 8 MiB/s while a game plays (`test_paced_while_a_game_is_in_front`, `GameFront`). A big cart from a server that takes ranges is checked from there before its body: its directory, its manifest, and its program's ELF header (fetch `Precheck`). A launch checks the tree without reading it whole: `root/` is there, `installed.json` matches the record, and the manifest and the program are regular files (`Library.check_installed`; `Launch.test_launch_checks_the_tree`, `Trees.test_a_launch_reads_nothing_whole`). An install the record doesn't know is adopted from its `installed.json` (`Trees.test_an_install_the_record_doesnt_know_is_adopted`). `test_invalid_cart_is_unplayable`; 84 validator tests. A 200 MB cart validated on the Pi (milestone 021). |
| Detect carts for another format or runtime, or programs it can't run | done | Milestone 021: the format must be `couchmix: 1` and the runtime `couchmix-1` or a supported built-in runtime adapter (`format_unsupported`, `runtime_unsupported`), and for native carts the program must be a 16 KiB page-aligned aarch64 ELF dynamically linked for `/lib/ld-linux-aarch64.so.1` (`bad_elf`, `static_binary`); rendering is enforced by requiring a present through the shim before the launch deadline (`DT_NEEDED` is diagnostic so engines may load EGL or Vulkan via `dlopen`). The rules are `runner/manifest.py`'s, shared by the validator, the supervisor and `couchmix-pack`. Validator `ManifestRules`, `ProgramRules` (`test_another_machine`, `test_static`, `test_another_loader`), `RealPrograms.test_a_static_program` (gcc's `-static` and `-static-pie`), fetch `Invalid.test_an_x86_cart`, `Precheck.test_refused_before_its_body`. A library the console lacks is caught from the loader's line at launch, and the game is unplayable, not a failure (`missing_library`; `Launch.test_a_library_the_console_lacks_is_unplayable_not_a_failure`, `RealJail.test_a_library_the_console_lacks`). A runtime refusal is judged again at start (`validate.runtime_refusal`, `Restart.test_an_installed_game_for_another_runtime_is_refused_at_start`, `test_a_runtime_refusal_this_console_can_play_now_is_lifted`). Dev carts are refused before bwrap runs (`Launch.test_dev_carts_that_cant_run_are_refused_before_bwrap`); `couchmix-dev` won't pack one (`Offline.test_a_tree_the_console_would_refuse_isnt_packed`), and `push` says why (`Sim.test_7b_push_carts_the_console_refuses`). The cart sweep's static program is refused as `static_binary` (milestone 021, sim). |
| Redirects, missing files, unavailable publishers | done | `Redirects.*`, `HttpErrors.test_not_found`, `test_server_errors`, `test_redirect_to_a_dead_host`; `ZzCoverage` checks every error kind is produced. |
| Downloaded games stay available offline | done | Launches use only `library/<id>/root/`, which the jail binds read-only at `/app`, and its `installed.json` (`Supervisor.check_library_game`, `Library.check_installed`), and every game's jail has a network namespace of its own with only loopback (`Offline`, `RealJail.test_the_jail_and_its_pids`). The library, supervisor and crash suites run with no network, the real jail's cases included (`run-library-tests.sh`). |

## G Launching games and the Home menu

| Item | Status | Evidence |
|---|---|---|
| Visible launch progress | done | A starting screen (the cover, "Starting <name>...", a sweeping bar; `Launching.qml`, `Console.launch_view`) once a launch has taken 1 s (`LAUNCH_SHOW_S`), and "Some games take a while to start." from 5 s. Games in front sooner show nothing new (the probe's first frame came 0.2 s after its launch on the Pi, milestone 021). It clears when the supervisor relays the shim's I line, written as the game's first present returns (event `loaded`), before the game's window shows over the launcher's: once covered, Qt draws nothing more there, and the last frame is what a later Home raises, so the launcher freezes only after a clear frame is out (`Backend.refresh`; a clear frame late behind the game is asked for around Qt Wayland's hold at 150 ms, M010, and a 450 ms fallback freezes without one). `test_console.Launching`, `test_launcher_ui.test_a_slow_start_shows_the_starting_screen`, `test_a_launch_by_someone_else_freezes_after_a_clear_frame`, end to end `test_a_slow_start` (a native cart that waits before it starts SDL). Bench `launch_progress` (on the Pi, milestone 021): the starting screen for a cart that takes 3 s to start (benchcart `--slow-start`), the launcher frozen on its clear frame before the game is in front; nothing for probe. |
| A deadline for failed or stuck initialization | done | `Supervisor.watchdog` kills with `launch_timeout` when no frame comes within `--launch-deadline` (15 s; a game's load progress lines can stretch it to `--load-deadline`, 30 s), and the launcher says "took too long to start" (`REASONS`). `test_library_supervisor.LaunchDeadline` (the fake jail's game drawing nothing: killed between 1.5 and 2.5 s with a 1.5 s deadline, counted as a failure, three in a row block it; a 1 s start is left alone), `RealJail.test_a_game_that_never_draws_is_killed_at_the_deadline` (countcart `--stall` in the real jail), `test_console.Launching.test_a_game_that_takes_too_long_to_start`. Bench `launch_deadline` (on the Pi, milestone 021): killed 15.0 s after launch, with the toast. |
| Prevent duplicate launches | done | `Supervisor.launch` refuses while a game exists; the launcher ignores presses from Play until the state changes (`test_clear_first_then_launch` counts one launch). |
| Open a Home menu during gameplay | done | Milestone 014: Home shows the home screen over the suspended game (no Home menu). Bench `home_resume_coop`, `home_resume_sigstop`; M014 Pi: Home to home painted p95 18.9 ms (cooperative, 20 cycles), the bench's 20.7 and 20.8 ms. |
| Resume, restart, return to the library, force quit | done | Milestone 014: A on the suspended game or Home again resumes; its Options' Close game quits it (the supervisor's Quit: SIGTERM to the game in its jail, which SDL turns into SDL_QUIT so the game saves, or for a game with no SIGTERM handler, such as Defold's, a close of its window, which it saves on; then a force kill on timeout). Restart game and Force quit left the launcher with the Home menu; the supervisor's `restart` and `force_quit` stay, for tools. `restart` quits the game as Quit does, then launches the same game or dev cart with the same arguments and pads; the state stays launching from the command to the new game's first frame, so home never shows (`Supervisor.restart`, `relaunch`; the launcher shows the starting screen). `test_library_supervisor.RestartGame` (6), `RealJail.test_restart_saves_then_plays_on_from_the_save`, `test_console`, end to end `test_a_restart_from_elsewhere`. Bench `options_close`, `quit` (125 ms, the scope gone) and `force_quit_paused` and `restart_game` (at the supervisor, never idle between) on the Pi (milestone 021). |
| Pause when opening Home | done | Cooperative pause (`Supervisor.home`): an `S` on the game's control pipe, and the shim stops the game at its next present (on a still screen, its next event pump or main/presenting-thread idle checkpoint). If a busy or frozen game hasn't acknowledged `S` within `--coop-pause-fallback` (0.3 s), `Supervisor.watchdog` automatically escalates the pause to `SIGSTOP` and mutes rumble (`pause_fallback`), so Home is always responsive and quiet; Resume sends `SIGCONT` and unmutes rumble, and Close game cleanly terminates it. Running and paused games are never auto-killed for missing frames or heartbeats (`Pause.test_coop_pauses_through_the_control_pipe`, `RealJail.test_coop_pause_through_the_shim`, `shim_test.c`, `shim_idle_test.c`). Bench `paused_not_hung_coop`, and in SIGSTOP mode `home_resume_sigstop`, on the Pi (milestone 021). Supervisor and input logs write from threads of their own (`SlowLog`), so SD card stalls never block Home. |
| Restore the launcher after a crash | done | `Supervisor.wait_game` focuses the launcher and says why; bench `crash_repeated` and `hang` (Home `SIGSTOP` fallback + Close game returns to the library; M021 Pi also measured automatic return in 2.03 s); `Toasts.test_a_crash`. |
| Restart a crashed launcher | done | `Restart=always` in `launcher/systemd/couchmix-launcher.service`; bench `restart_launcher` (M005 Pi 1.21 s; M014 Pi 1.20 s to the first frame with home on it). Under a running game it maps clear and hands the focus back (`drive.py systemd`, `test_starts_clear_when_it_hears_running_before_its_first_expose`; it could stay unmapped until Home before milestone 009's review). Under a suspended game it comes back to home with the game first and focused, and A resumes it (`Place.test_a_restart_under_a_suspended_game`, `drive.py systemd`, milestone 014's review). |
| Release stuck inputs between game and launcher | done | couchmix-input lets the game's pads go at a pause: every clone's held buttons and moved axes are released (`VirtualPad.zero`), the real pads' motors stop, and nothing more reaches the game until it has the pads again; Home never reaches it (`UinputTest.test_a_game_gets_a_virtual_pad`, `test_a_games_rumble_reaches_the_real_pad`, `ServiceTest.test_held_direction_stops_repeating_when_home_opens`, `test_the_game_has_the_pads_while_it_runs`). Bench `stale_input_coop` and `stale_input_sigstop` pass on the Pi (milestone 021); `stale_input_sigstop` had failed since M005. |
| Clean up audio, rumble and resources after exit | done | Each game is its own scope, reset after exit, and what's left of bwrap's process group is killed as it ends (`Supervisor.wait_game`); bench `quit` (on the Pi, milestone 021: 125 ms, the scope gone). Rumble: couchmix-input stops the real pads' motors when the game loses its pads and destroys the clones when it ends; `rumble_pi_test.py` on the Pi (milestone 021): stopped within 25 ms of a release, Home (cooperative and SIGSTOP), Quit and SIGKILL. A game paused by Home cooperatively (the default) has its sound faded out by the shim (`shim_test.c`, `shim3_test.c`); one that quits has its stream end with its process, and nothing fades it. The bench's audio check on the Pi (milestone 021, once the jail bound PipeWire's PulseAudio socket): five cooperative pauses, each faded out and in, no pops. The old runner's fade at quit went with it: a quitting game's stream ends with its process. |

## H Controller management

| Item | Status | Evidence |
|---|---|---|
| Wired controllers and hot plugging | done | couchmix-input hotplug (`HOTPLUG_PUMPS`). A game gets a uinput clone of each slot's pad, with its name and IDs, in `/dev/couchmix-pads`, which is the jail's `/dev/input` (`virtualpad.py`; `UinputTest.test_a_game_gets_a_virtual_pad`, for a pad there at launch). A pad that arrives mid-game gets a slot and a clone of its own, and one that drops keeps both, with everything let go (`game_pad_added`, `game_pad_removed`; the slots in `ServiceTest.test_game_slots_while_it_runs_then_back_in_the_library`). Bench `pad_slots` with uinput pads, `pad_lost_pi_test.py` (a removed pad pauses the game in 129 ms) and `slots_more_pi_test.py` (a pad joining during a slow load gets its own slot), on the Pi (milestone 021). `pad_midgame_pi_test.py` on the Pi (milestone 021): a DualShock 4 connected mid-game is the game's pad 1 ("PS4 Controller"), its A and B reach the game, and its Home pauses the game and never reaches it. A real USB pad: HANDS_ON 12. |
| Discover, pair, reconnect and forget Bluetooth pads | needs hands | HANDS_ON 2, 4, 5, 8 and 11. Milestone 012: pads pair on the pairing screen (Settings > Controllers > Pair a controller, since milestone 014) and nowhere else; the background watch and its keep-by-A pop-up are gone. While the screen is up the launcher holds one multi session with couchmix-bt (`pair_start` with `multi`, −85 dBm cutoff), which pairs every gamepad in pairing mode, one at a time, with no timeout, until `pair_cancel` when the screen closes. Its discovery runs in bursts, because nonstop discovery took the Pi's Wi-Fi down (M012): 5 s every 15 s for 2 minutes after the screen opens, a pad connects or a new one is heard, otherwise 1.5 s once a minute. A gamepad connecting or pairing ends a burst, and none starts while its driver sets it up nor for 15 s after, unless it disconnects (M013 and its review; bt-events logs each `hold`, `unhold` and `bursts_held`). A gamepad with a motion sensor that sends nothing in the 5 s after its input devices appear is disconnected once and backed off with the no-input check (`silent_pad`, M013: the 8BitDo came up like that after some pairings, and a disconnect cured it; `test_silent_pad_is_disconnected_once`, `test_a_still_pad_with_a_motion_sensor_is_left_alone`; on the Pi, a still fake Pro Controller, DualShock 4 and DualSense were never called silent in 3 minutes, and quiet ones were). A silent pad still counts as connected (the 8BitDo's reports stalled 3.5 s on the Pi with nothing scanning, and the screen came up over it); the kernel drops one that's really gone. The session comes back when couchmix-bt or the launcher restarts mid-session, over a paused game too (`test_couchmix_bt_stopping_mid_session`, `test_a_restarted_couchmix_bt_numbers_its_sessions_from_1_again`, `test_a_launcher_restarted_over_a_game_whose_pad_dropped`, `test_sockets`; on the Pi 8 of 8 restarts of each, M012 review). A pad connected with no input device after 12 s (its driver's probe failed) is disconnected once, then backed off. The screen lists every pad with its player number and stays until B or Done; it opens by itself after 3 s with no controller connected (at start, after the last pad sleeps or is forgotten, and over a game whose last pad dropped, the game paused under it), and the power button no longer opens it. Launchers: `test_console.Pairing`, `NoPad`, the headless `test_two_pads_pair_in_one_visit`, `test_opens_by_itself_with_no_pad`, `test_opens_after_the_last_pad_is_forgotten`, `test_over_a_game_whose_last_pad_dropped`; `drive.py screens` and `real`. couchmix-bt: 86 tests against dbusmock, among them the bursts and their two paces, the settle after a pad connects (`test_multi_waits_while_a_new_pad_is_set_up`, `test_multi_a_pad_waking_ends_the_burst`), no new session while it stops, the no-input check, two pads in one session, a pad that fails three times while another pairs, the cutoff, a paired pad reconnecting without a new pairing, bluetoothd restarting mid-session, the screen's launcher going away, and no discovery without a session. Bench `pairing`, `multi_pair` and `no_discovery` with the fake backend and both launchers. couchmix-input logs each new pad's reports, sensor reports and presses at 5, 10 and 30 s (`pad_reports`; `test_a_new_pads_reports_over_its_first_30_s`). On the Pi, the 8BitDo paired by hand in 1.3 s (M012); without hands, the screen opened by itself with the 8BitDo asleep and over a probe whose only (uinput) pad dropped, stayed when a pad came, and closed on B; with it closed, no discovery in 3 minutes in the library, nor in the bench's `no_discovery` on the real adapter (M012). On the Pi, Mac-to-Pi pings with the screen open and no pad: nonstop 70-98% lost; 5 s every 15 s, 12-30% over 100 ms with ssh always answering; what's deployed, 1.5 s once a minute after the first 2 minutes, 3.1-3.5% over 100 ms, p95 25 ms (M012). Left for hands (M012 task 5): the pairing screen from the sofa in both paces, waking, out of range, a DualSense. |
| Player slots in connection order | done | couchmix-input's slots: connection order, the lowest free (`test_connection_order_and_lowest_free`); a game's clones are made in slot order, the order its SDL numbers them in (`UinputTest.test_pads_ready_once_the_clones_are_there_in_slot_order`). Bench `pad_slots` (M002, sim and Pi; on the Pi again in milestone 021, probe4's presses under each pad's own slot). |

## I Display, sound and living room settings

| Item | Status | Evidence |
|---|---|---|
| Use the display's default resolution | done | `display.py` picks 1080p60 if offered, else the largest mode up to 1080p at 50 Hz or more, else the TV's own (its own was 4K30 on the Pi's TV, M001). `test_a_4k30_tv_gets_1080p60` and the rest of `test_display`, on recorded `wlr-randr` output from real TVs. A 4K mode (the player's choice, or the TV's own when it has nothing up to 1080p at 50 Hz or more) runs at scale 2, and games draw 1920x1080 on it (milestone 021, Games at 1080p on a 4K TV; in the sim, not yet on the Pi). |
| Master volume and mute | done | `sound.py` through `wpctl`; `test_volume_and_mute`, `test_volume_and_mute_through_couchmix_system`; the PipeWire check (5% steps, mute, kept across a PipeWire restart). |
| HDMI audio | done | `Sound.sync` makes the HDMI sink of the display in use the default; `test_hdmi_made_the_default_at_the_players_volume`, the PipeWire check ("sink for HDMI-A-1"). |

## J Accessibility and localization

| Item | Status | Evidence |
|---|---|---|
| English only | done | Every sentence is in `library_ui.py` and `console.py`. |
| Focus and readability | (B) | See B. |

## K Players and household use

| Item | Status | Evidence |
|---|---|---|
| A single local profile, always active | done | Milestone 017: up to eight local profiles, one always active (`profiles.json`, `store.Library`); the first is the old `default`, as Player 1. |
| The active profile anchors saves and play history | done | Each launch's `/save` is the active profile's `saves/<profile>/<id>/`; last played, playtime and play count per profile in each record's `played` (milestone 017). `test_library_supervisor.Profiles`, `test_power_real.test_a_second_profiles_game_saves_to_its_saves` (the real jail; a dev cart's `dev-<name>/`), bench `profiles` (on the Pi, milestone 021). |
| Profile names and avatars | done | Players enter a name with the on-screen keyboard and can choose from 32 illustrated avatars. Add and Edit profile, `test_console_profiles`, `test_profiles_ui`. |
| Quick player switching | done | Milestone 017: the avatar's profile menu, and Who's playing at boot and after the screen was off; a suspended game is closed first. Bench `whos_playing`. |
| Per-profile history, saves, and settings | partial | Saves, playtime, last played and home's recent order and place are per profile; every setting is shared, as milestone 017 decided. |
| Multiple local players joining a session | done | couchmix-input keeps a game's numbering: a pad that joins takes the next free slot and gets a clone of its own, and one that drops keeps its slot and its clone (`game_pad_added`, `game_pad_removed`; `ServiceTest.test_game_slots_while_it_runs_then_back_in_the_library`). `slots_more_pi_test.py` on the Pi (milestone 021, fake pads): a pad that joined during the bench's slow cart's load got its own slot, and the first pad kept its own; bench `pad_slots`: a pad that joins mid-game skips a dropped pad's slot. `pad_midgame_pi_test.py` (milestone 021): a second pad connected while probe4 plays is its pad 1, and its presses reach it. Four real pads: HANDS_ON 14. |

## L Saves and progress

| Item | Status | Evidence |
|---|---|---|
| Load and persist each game's save for the anchor profile | done | `saves/<profile>/<id>/` is bound read-write as the jail's `/save`, which is also its `HOME` (`Supervisor.launch`, `jail.Jail`), with the manifest's `save.max_bytes` as `COUCHMIX_SAVE_MAX`. `Launch.test_launch_by_id_runs_the_tree_in_its_jail`; in the real jail with countcart, `RealJail.test_a_library_game_saves_under_saves` (a second run starts from the first's count) and `test_uninstall_reinstall_keeps_playing_from_the_save`. On the Pi (milestone 021): savecart downloaded, played and saved in its save directory, outside the library. |
| Periodic durable writes | partial | A game writes its own saves, when and how it chooses: the console binds the directory straight in and looks at it four times a second (`Supervisor.watch_saves`, `SaveWatch`), and a change that has settled is a `saved` event. The supervisor makes each settled save durable, as the old runner did, since SDL games and Defold's `sys.save` don't fsync: the files that changed, then their directories, on a thread beside the watcher, so neither the game nor the watcher waits for the card (`save_synced`; `save_sync_failed` for a sync the card fails, done again at the next); what a game saves as it quits is synced before `terminated`, waiting up to `--save-sync-wait` (5 s). `SaveSync` (`test_a_settled_save_is_synced_file_then_directories`, `test_a_save_written_as_it_quits_is_synced_before_terminated`, `test_a_stalled_sync_holds_neither_the_game_nor_the_console`, `test_a_sync_the_card_fails_is_said_and_done_again`); in the sim, padlog (Defold) made no fsync of its own and the supervisor's thread synced each of its saves; not yet on the Pi (MILESTONE_021). The test carts save through a temp file, fsync and rename (savecart every second). `test_library_crash.test_kill_the_game_while_it_saves`: countcart force-quit five times as it saves, its save whole every time and under 0.5 s behind its last frame; `RealJail.test_a_save_survives_a_force_quit`. Missing: the console can't make a game save as it goes, nor check that it does, and a write of the game's own that fails isn't heard of (the old runner's `save_failed`): only a failed sync is. |
| Save on orderly exit, SIGINT and SIGTERM | partial | Quit sends a game that handles SIGTERM (SDL's) SIGTERM, and `Q` on its control pipe so a paused game lets go; SDL turns the SIGTERM into SDL_QUIT, and the game saves as it would on a closed window. A game with no SIGTERM handler, which SIGTERM would kill unsaved (GLFW has none, so Defold's engine), has its window closed instead (wlrctl), then the `Q`, and saves as on any close (MILESTONE_021, The runner contract). What it saves as it quits is synced before `terminated`. `Launch.test_a_save_as_it_quits_is_said_too`; `CloseFirst` (`test_its_window_is_closed_and_it_saves`, `test_a_paused_one_lets_go_and_closes`); in the real jail, `RealJail.test_its_save_on_quit_is_said` and `test_a_game_left_running_saves_as_the_next_supervisor_stops_it`; `test_the_save_is_on_disk_before_logind` (savecart saving only as it quits). In the sim, Defold's hello ran `final()` and saved on Close game, while playing, from a Home pause and in a restart; not yet on the Pi (MILESTONE_021). Missing: SIGINT, which nothing on the console sends and no test does (`couchmix-run` relays it as SIGTERM). Whether a game saves on SDL_QUIT or a closed window is the game's. |
| Never saved vs cleared | done | `Library.save_status`: saved is a save directory with a file in it, cleared is Clear save having moved it aside with nothing saved since. `test_clearing_no_save_isnt_cleared`, `test_clear_save_moves_it_aside`, `test_a_game_that_saved_nothing_has_no_save` (the empty directory made at launch is no save). |
| Invalid or incompatible save data | partial | The console doesn't read a save, only caps it: a manifest asking for more than 256 MiB is refused (`ManifestRules.test_saves`), and a game whose saves pass its `save.max_bytes`, or 10,000 files and directories, is ended as `save_too_large`, its saves left as they are (`Launch.test_saves_past_the_manifests_space_end_the_game`, `test_more_save_files_than_the_cap_end_it_too`). Clear save moves the directory aside and never deletes it (`Library.move_save_aside`, `test_clear_save_moves_it_aside`): the player's way out of a save the game can't use. Missing: anything that notices a save the game can't read, which is the game's to judge now (the old runner set a wrong-size save aside). |
| Preserve saves when a game is removed | done | Saves are in `saves/<profile>/<id>/`, outside the library: uninstall takes the tree (`library/<id>/root/` and its `installed.json`), remove all of `library/<id>/`, and neither touches the save (`test_remove_keeps_the_save`, `test_uninstall_keeps_the_record_and_the_save`; in the real jail, `RealJail.test_uninstall_reinstall_keeps_playing_from_the_save`). |

## M Local multiplayer

| Item | Status | Evidence |
|---|---|---|
| Use the cart's declared player count and the controllers the console gives it | done | `players` from the manifest (`validate.page_meta`). Every slot's pad goes to every game as a clone with the real pad's name, bus, vendor, product, buttons and axes, so a game's SDL maps and names it as that pad, and its rumble comes back (`virtualpad.py`; `UinputTest.test_a_game_gets_a_virtual_pad`, `test_a_games_rumble_reaches_the_real_pad`; `rumble_pi_test.py` on the Pi, milestone 021); couchmix-input keeps Home. `probe4.cmx` (four players) gets each pad's presses under its own slot (bench `pad_slots`). The clones are there before the game starts: couchmix-input says `pads_ready` once it has made them, and the supervisor starts bwrap when their nodes are in `/dev/couchmix-pads`, or after `--pads-wait` (1 s) without them (`PadsBeforeTheGame`, `UinputTest.test_pads_ready_once_the_clones_are_there_in_slot_order`). Neverball, which looks for pads only at `SDL_Init`, had started 22 ms before its clone and never had a pad. The cart sweep presses a uinput pad in each game that reads one, and sees each answer, Neverball and OpenTyrian among them, in the sim and on the Pi (milestone 021). |
| Show the declared player count | done | `library_ui.players_text`; `Facts.test_players`. |
| Show controller-to-player assignments | done | A pad's connect toast names its player, "DualSense (player 2) connected." (`Console.numbered`, `test_repeats_and_the_players_line`); pad LEDs follow slots (M002). |

## P Updates and storage

| Item | Status | Evidence |
|---|---|---|
| Uninstall while keeping saves | done | `Library.cmd_uninstall`; `test_uninstall_keeps_the_record_and_the_save`. |
| Warn when space is insufficient | done | Fetch refuses what's still to download plus the 256 MiB reserve as soon as the server says the size, and the reserve all along (`test_reserve_checked_before_download`, `test_size_plus_reserve_checked_once_known`, `test_disk_fills_up`); a resume that doesn't fit keeps its part (`test_a_resume_that_doesnt_fit_keeps_its_part`). The launcher says it plainly: "Not enough free space: it needs 17.4 GB, and 4.1 GB is free." (`NoSpace`). Settings > Storage shows unfinished downloads, and a total without ext4's root blocks. A toast and a Settings warning under 1 GiB (`LowStorage.test_a_toast_once_and_a_warning`). |
| Show installed component versions | done | `info.py`, Settings > About; `test_versions`, `test_about`. |
| Restart and safely shut down | done | From Settings, or the power menu, which a short press of the Pi's power button opens since milestone 012 (Restart, Shut down, Cancel, on Cancel; over a game it pauses the game first; the confirm after Restart or Shut down, there and in Settings, opens on Cancel and A presses the focused button, `test_its_confirm_opens_on_cancel`; a confirm a pad opened goes if that pad disconnects; `PowerMenu`, `test_power_menu_from_the_power_button`, bench `pairing`'s `power_opens_the_power_menu`; on the Pi, a uinput power button opened it and B cancelled it, with Home held 3 s opening nothing). labwc passes the button on as a key too, so one press came twice; the launcher counts a press that comes both ways within 0.5 s once (`power_button_echo`, `test_one_press_that_comes_both_ways_counts_once`, `test_over_a_game_both_ways_send_one_home`; on the Pi, three presses, three records and three menus, M013). `Service.power_start` quits the game, then calls logind; `test_the_save_is_on_disk_before_logind` (savecart in the real jail), `test_restart_over_a_paused_game_quits_it_first`. On the Pi (milestones 006 and 011), Restart over a running game: the game quit 0.13-0.15 s after the press, and the launcher was back with its place and settings 20.1-20.9 s after it (31.4 s before milestone 011, whose supervisor no longer waits out Quit's 3 s grace when stopped: `StopAfterQuit`). Shut down: logind's dry run only. |

## Q Safety, permissions and privacy

| Item | Status | Evidence |
|---|---|---|
| A systemd scope per game with `MemoryMax` and `TasksMax` | done | `systemd-run --scope -p MemoryMax -p MemorySwapMax=0 -p TasksMax` around bwrap (`Supervisor.spawn_game`); the scope holds bwrap, the jail's first process and the game. The default (`--memory-max auto`) is MemTotal less 768 MiB, from 512 MiB to 3.5 GiB (1199 MiB on the 2 GB ROCK 5C), overridable with --memory-max; swap remains disabled. Bench `oom` (on the Pi, milestone 021: memhog killed at MemoryMax 1024 MiB). Without a scope (the sim, the dev console) a game's OOM kills count from its launch (`OomCount`, milestone 009's review). `TasksMax` is 64, from milestone 011's measurement of the wasm carts (11 tasks at most), not yet taken again on native ones. At its limit the watchdog reads the scope's `pids.events` and ends the game as `tasks_max` (SIGTERM, then SIGKILL at the quit grace), counted through the scope's parent if the game is already gone; the launcher says "tried to run more threads than this console allows". `test_library_supervisor.TasksMax` (a game that plays on, hangs or aborts at its limit), `TasksMaxJail` (the real jail at TasksMax 4), both on real scopes in the systemd sim (`run-scope-tests.sh`), `TasksCount` (on a fake cgroup tree); launcher `test_too_many_threads`. `terminated` and the game's record keep the peak (`tasks_peak`, `tasks_peak_max`). |
| Launcher and supervisor above the game's `CPUWeight` | done | `CPUWeight=200` in the supervisor, launcher and input units; games 50 (`--game-cpu-weight`). |
| Stop stuck launches and recover from frozen games | done | `Supervisor.watchdog` enforces `--launch-deadline` (15 s, extendable up to `--load-deadline` 30 s with `A` load progress lines, plus B-to-cancel) until the first frame (`launch_timeout`). Once running, there is no 2 s runtime frame watchdog—running and paused games can compile shaders or load levels for >2 s without false kills. Pressing Home uses cooperative pause first and falls back to `SIGSTOP` + rumble mute after `--coop-pause-fallback` (0.3 s) if the game is unresponsive (`pause_fallback`), and Close game (`SIGTERM` or window close, escalating to `SIGKILL` after `--quit-grace`) recovers control (`test_library_supervisor`, `test_godot_runtime`, bench `hang` and `loads`). |
| Size cap, and saves past the space a manifest asks for | done | `validate.CAPS` (16 GiB download, 64 GiB unpacked, 512 MiB a file since 2026-10-08, 256 MiB the program; MILESTONE_003's Decisions say why for the download and the unpacked caps, the 512 MiB a file is kept from the wasm runner's, and `CAPS` says why for the program's), the same for downloads and dev carts (fetch `Caps`, `Precheck.test_the_one_file_cap`, `EntryCap`, `ProgramRules.test_the_programs_cap`); zip64 carts over 4 GiB (`Zip64`). Saves: the manifest's `save.max_bytes`, 16 MiB unless it says, 256 MiB at most (`ManifestRules.test_saves`); a game whose saves pass it, or 10,000 files and directories, is ended as `save_too_large` (`SaveWatch`, `Launch.test_saves_past_the_manifests_space_end_the_game`, `test_more_save_files_than_the_cap_end_it_too`). Memory is `MemoryMax`'s, plus the supervisor's check on panthor's tiler heaps, which the kernel does not charge to the scope (bench `oom`; `test_gpu_memory`). |
| Reject malformed or unsupported carts with a reason | done | Every refusal has a reason and a sentence (`validate.validate`; the reasons are in MILESTONE_021), and `library_ui.UNPLAYABLE` has a sentence for each (`test_library_ui.States.test_a_sentence_for_every_refusal`). Bench `malformed` (a .cmx with no program; on the Pi, milestone 021); the cart sweep refuses the static program as `static_binary` (milestone 021, sim). A game refused for a reason no rule gives now (the wasm runner's, `GONE_REASONS`), or by a cap since raised, can be downloaded again (`validate.refusal_lifted`, `RefusalLifted`, `Restart.test_a_cart_refused_by_an_old_rule_can_be_downloaded_now`), and a `cart.wasc` left from before is taken out at start (`Restart.test_a_wasm_cart_from_before_is_taken_out`). |
| Record why a game was terminated and show it | done | `terminated` events and `last_run` (`Library.record_run`); `REASONS` toasts (`test_a_crash`, `tasks_max`'s `test_too_many_threads`, and `test_a_game_the_console_cant_run` for `missing_library` and `jail_failed`). `classify_exit` reads the loader's line for a library the console lacks (`missing_library`) and bwrap's for a jail it couldn't build (`jail_failed`), both only before a first frame, and otherwise the signal or the exit code (`ClassifyExit.test_the_cases`). A kill for a launch timeout, a quit timeout or `tasks_max` also records what each of the game's threads was doing (`threads_of`, M010): a main thread running is the game spinning, one asleep is the game or a library waiting (`QuitTimeout`; bench `hang`). |
| Recover to the launcher after a forced kill | done | Bench `hang` (Home `SIGSTOP` fallback + Close game `SIGKILL`), `oom`, `force_quit_paused`. |
| Stop retrying after repeated launch failures | done | `Supervisor.failures`, 3 in a row; bench `crash_repeated` (on the Pi, milestone 021); launcher `test_a_game_that_keeps_failing_can_be_played_anyway`. A game the console can't run (`missing_library`, the validator's reasons) is unplayable, not a failure, and a jail the console couldn't build (`jail_failed`) isn't the game's failure either (`Launch.test_a_library_the_console_lacks_is_unplayable_not_a_failure`, `test_a_jail_that_couldnt_be_built`). Since milestone 011 the count is on disk, through the store's writer, and read back at start: a game's in its record (`failures`, `launch_pending`), a dev cart's in `<results>/dev-failures.json`. A launch that works clears it (a first frame and 10 s more, `--launched-after`, or a clean quit after a first frame), as Play anyway does. A launch the last supervisor didn't see the end of (it, or the console, went down while the game started) counts as a failure. A dev cart's count is its build's (the file's size and mtime): another build under its name starts from 0, and a count whose file is gone is dropped at start. `test_library_supervisor.FailureCount`; bench `crash_repeated_restart` (the systemd sim, and the Pi in milestone 021: the supervisor killed after each crash, the count 1, 2, 3 after the restarts, the fourth launch refused, the reset kept across a restart) and `restart_supervisor` (the supervisor killed mid-launch: its game reaped and the launch counted; on the Pi too, milestone 021). Not yet run across a real reboot. |
| Reboot when the launcher or supervisor keeps failing | done | Both units (`couchmix-supervisor.service`, and the launcher's in `launcher/systemd/`) have `StartLimitIntervalSec=60`, `StartLimitBurst=5`, `RestartMode=direct` and `OnFailure=couchmix-reboot@%n.service`, a template whose log line names the unit. Bench `reboot_fallback` and `reboot_fallback_launcher` (systemd sim, dry run): six kills 1.5 s apart, exactly one "would reboot: couchmix-launcher.service failed repeatedly", and the launcher back after. `setup.sh` still leaves the Pi in dry run, which is the user's call. |
| Show a game's source URL and network destinations | done | Address and Network appear on Game info (`Console.page_view`, `library_ui.endpoint_labels`). The 2026-10-17 networking follow-up replaces the obsolete `domains` display with canonical host, port and transport entries; first-play consent has pages for all 16 possible endpoints, including long hostnames (`test_library_ui.Network`, `test_console.Network.test_all_requested_endpoints_are_reachable`). [Game networking](NETWORK.md) describes the contract. |
| Allow or deny networking per game | partial | Implemented on 2026-10-17: the library persists consent for an exact policy hash and acknowledges only after file and directory syncs (`test_library_store.NetworkGrants`). Launch requires that committed grant; the supervisor holds the jail while `runner.network` and `network_linux` create managed DNS, namespace-local nftables and `pasta` (`passt`) transport (migrated from `slirp4netns` on 2026-11-24). Default launches stay offline; development grants require explicit `--allow-network HOST:PORT/PROTO` flags. Denial tears down a live session before acknowledgement, and setup failure falls back offline only after cleanup (`test_supervisor_network`; launcher `test_console.Network`). IPv4 TCP/UDP only; no LAN, inbound hosting or arbitrary P2P. Historical Pi jail/worker tests, systemd cleanup and IPv6 denial passed on 2026-10-17 against `slirp4netns`. Missing: live TUN/`pasta` re-validation, full console launch-flow and load/failure measurements, recorded separately in [Game networking](NETWORK.md). |
| Save data isolated by game and profile | done | The jail binds one save directory read-write at `/save` (`saves/<profile>/<id>/`, a dev cart's `dev-<name>/`); the rest is read-only or its own: `/app`, `/usr` and a few `/etc` files read-only, `/tmp` a tmpfs, no `/home` (`Command.test_argv` for `/app`, `/save` and no `/home`; `Profiles.test_two_profiles_keep_their_own_saves_and_history`). The walls cart (`console/runner/tests/walls.c`, `test_runner.Walls`) can't read `/home` or `/etc/shadow`, nor write to `/app`, `/usr` or `/etc` (the sim and the Pi, milestone 021). |
| On the Mac: pre-launch checks, launch deadline, Home recovery | done | The dev console's supervisor runs `--no-scope` (`dev/console/start`), its games in the same jail as the Pi's (`couchmix-dev up` starts the container so bwrap can make one, `JAIL_OPTS`): prechecks, first-frame launch deadline, and Home (`SIGSTOP` fallback) + Close game timeout recovery as on the Pi, without a `MemoryMax` per game. `couchmix-dev check` runs the bench's `malformed`, `hang` and `home_resume_coop` against it (`test_tool.Sim.test_8_check`; `test_tool.Sim` passed in the sim, milestone 021). |

## R Notifications and help

| Item | Status | Evidence |
|---|---|---|
| Controller connected and disconnected | done | `Console.pads_changed`; `Toasts.test_pads_coming_and_going`. |
| Download completed or failed | done | `Console.on_download`; `Toasts.test_downloads_done_or_failed`. |
| Friendly errors with Retry or Back | done | `library_ui.ERRORS`, `actions` (Retry, Back); `test_failed_download_explains_and_retries`. |

## S Diagnostics and support

| Item | Status | Evidence |
|---|---|---|
| Launcher, supervisor and game logs on disk | done | `launcher.jsonl` (`log.py`), `events.jsonl`, `runs/<n>-<id>.log` and `.frames` per launch, `input.jsonl`, `bt-events.jsonl`, `system.jsonl`. A run's `.log` is the game's output through bwrap, with the loader's and bwrap's lines that `classify_exit` reads. Run numbers carry on from the highest in `runs/` (`Supervisor.last_run`), so a restart or reboot overwrites nothing. Bounded: the five JSONL logs rotate to `.1` at 8 MB; a run's `.frames` rotates at 16 MB and its `.log` is cut back to its first 64 KiB (the load) past 16 MB (`cut_run_log`; the game's output appends); only the newest 40 runs are kept, at most 100 MB (`prune_runs`). About 230 MB in all, inside the 256 MiB download reserve. `test_library_supervisor.Logs` (6), and a rotation test in each service's suite. |

## T Mac development and testing

Milestone 008: the Mac runs the console in Docker (the dev console,
`dev/Dockerfile`), shown in Screen Sharing, and `dev/couchmix-dev`, one
standard-library Python file, drives it or the Pi over ssh (`dev/README.md`).
The tests (`dev/tests/test_tool.py`) use a scratch project whose build
packs its cart in Docker; it draws its save's frame counter, so a frame
read over VNC shows both the build and the save.

| Item | Status | Evidence |
|---|---|---|
| Register a local development project | done | `couchmix-dev init` writes `couchmix-dev.json` (build command, cart, watched globs); commands find it from anywhere inside the project. `test_tool.Offline.test_init_writes_the_project`, `test_the_project_is_found_from_inside_it`. |
| Watch, rebuild, repack and restart | done | `couchmix-dev run --watch` polls the watched files, builds on the Mac, copies the cart over (a rename, so the running game keeps its file), quits the old game and launches the replacement through the supervisor. Each launch carries that invocation's explicit network grant. A failed build prints its errors and leaves the game running; the watch says why a game crashed and carries on, and keeps watching through a broken first build and the console going down and up; an edit saved during a build, the first included, is built next. `test_tool.Sim.test_3_*`, `test_3b_*`, `test_9_*`; against a fake supervisor, `test_tool.Cycle`. Timed over six runs of three edits, from saving the file to the new build on screen per VNC: 0.63-3.33 s, of which the build (`docker run`) took 0.22-1.64 s, leaving 0.39-1.69 s (median 0.53) against the 5 s allowed. Over ssh to the Pi stand-in, four runs: 0.42-1.33 s past the build. |
| Preserve or reset saves between runs | done | The restart writes the save before the new build starts: the counter on screen carries on (`test_3`; on the Pi the save's counter carries on, `OnThePi.test_2_run_watch_keeps_the_save`, milestone 021). `--reset-save` quits the game, moves its save directory, `dev-<name>/`, to `dev-<name>.reset`, and the game starts from zero (`test_4`); under a watch it waits for a build that works (`Cycle.test_reset_save_waits_for_a_build_that_works`), and it's the active profile's (`Cycle.test_reset_save_is_the_active_profiles`). Down and up keep it, a game paused with SIGSTOP included (`test_9`, `test_console.Persistence`). |
| The full launcher, supervisor and runner flow | done | The dev console runs labwc, the supervisor, couchmix-input, couchmix-system, the Qt launcher and the games in their jail, with the shim (built by `dev/Dockerfile`), as the Pi does (`dev/console/start`), headless with wayvnc; `couchmix-dev up` builds it from the checkout, starts the container so bwrap can make the jails (`JAIL_OPTS`) and opens Screen Sharing (`test_tool.Sim.test_1`: the library on screen; `test_console.Keyboard`: play, Home, resume, quit from the keyboard; `test_tool.Sim` passed in the sim, milestone 021). Without systemd: no scope per game, no Bluetooth, no sound, no pads (the keyboard plays), software GL. Running the launcher natively on macOS (PySide6) is out of scope (M008), and games need Linux's bwrap, so they run only in the container. |
| Launch directly into a chosen game | done | `couchmix-dev run` and `push --launch` launch a dev cart by name, quitting whatever runs first (`test_tool.Sim.test_2`, `test_7`, `FakePi.test_2`). `push` alone puts a tile in the launcher at once: the supervisor's new `carts_changed` makes it list the carts again (`test_7`; `test_carts_changed_tells_every_client`; launcher `test_a_pushed_cart_gets_a_tile_at_once`). |
| Capture game logs | done | `couchmix-dev logs` prints the newest run's log and follows it into each new run; ^C leaves nothing running on the console (`test_tool.Sim.test_5`, `FakePi.test_4`). |
| FPS, frame-time and memory readouts | done | `couchmix-dev stats` reads the run's `.frames`, from the shim's F lines (fps, frame time p50, p99, max over 5 s), and the game's memory (the scope's `memory.current` on the Pi, the resident set of the jail and the game in the sim), every second (`test_tool.Offline.test_stats_from_the_newest_run`, `test_memory_from_the_scope_or_the_resident_set` on a fake cgroup and /proc tree, `Sim.test_6`). On the Pi, `OnThePi.test_1_push_launch_and_stats` (milestone 021): the probe at 60.06 fps, its memory from the scope (42 MB). |
| Malformed carts, controlled hangs and Home recovery | done | `couchmix-dev check` runs the bench's `malformed`, `hang` and `home_resume_coop` on the target, adding the probe and hang carts if they're missing and taking them away after, and putting back the supervisor's pause mode, which the bench's Home checks change (`test_tool.Sim.test_8`, `FakePi.test_6`; the pause mode, `Sim.test_8b`). `hang` verifies a frozen cart stays running past the old 2 s window, pauses on Home via the `SIGSTOP` fallback, and returns to the library on Quit. With the console claimed (`console/pi/claim.sh`), `COUCHMIX_WHO` is your name on it, or the bench waits for the claim. On the Pi, `OnThePi.test_4_check` (milestone 021): `home_resume_coop`, `hang` and `malformed` passed. |
| Deploy the launcher and supervisor to the Pi | done | `console/pi/deploy.sh`, `launcher/deploy.sh`, `system/deploy.sh` (rsync and ssh, no Python on the Mac); used for M005 and M006. |
| Copy a cart to the Pi and launch it remotely | done | `couchmix-dev push x.cmx --launch --target console` copies it over ssh and launches it (a tree is packed first); `run`, `logs`, `stats` and `check` take `--target console` too. `test_tool.OnThePi` on the Pi (milestone 021): the probe pushed and launched at 60 fps, an edit's first frame 0.78 to 1.09 s after saving with its save kept, `logs`, and `check`. Also against a container that plays the Pi (`test_tool.FakePi`). |
