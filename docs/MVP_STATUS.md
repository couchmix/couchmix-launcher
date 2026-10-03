# MVP status

Every item in [mvp.md](mvp.md), checked on 2026-10-03 against the code on
this branch (milestone 007, task 1). A status is one of:

- **done:** code, plus a test, bench check or measurement that shows it;
- **partial:** what's missing is said;
- **missing;**
- **needs hands:** the code is there; the item in [HANDS_ON.md](HANDS_ON.md)
  is what's left.

Measurements from the milestone docs are cited only next to the code or
check that produced them.

## What ran for this audit

All passed.

| Suite | Where | Result |
|---|---|---|
| Launcher logic: `test_console`, `test_console_settings`, `test_osk`, `test_library_ui` | the Mac's Python, standard library only | 187 |
| couchmix-system: `system/tests` | the Mac's Python | 97 (1 skipped, below) |
| Restart over a paused game, real runner: `test_power_real` | `m6-sim` | 1 |
| Library: urls, validator, fetch, store, supervisor (`spike/tests/run-library-tests.sh`) | `couchmix-sim`, no network | 186 |
| Launcher headless UI: `test_launcher_ui`, `test_settings_ui`, `test_power` | `m6-sim` | 36 |
| Launcher end to end against the real supervisor and runner: `test_launcher_library` | `m6-sim`, no network | 8 |
| couchmix-bt against python-dbusmock | `cmbt-test` | 65 |
| couchmix-input | `m6-sim` | 30 (2 skipped: need `/dev/uinput`) |
| couchmix-system's sound against real PipeWire (`system/sim/pipewire/check.sh`) | `m6-pw` | every check ok |

Not run here: the uinput sim bench (it needs `/dev`), crash injection
(`test_library_crash`), the runner's own tests, and anything on the Pi.
Bench results below are from the milestone docs, and name the bench check
in `spike/bench/couchmix_bench.py`.

Milestone 006 has no Results section, so none of its Pi checks (mode
switching, the HDMI recording, Restart timing) is on record. Its items
below rest on tests.

## Summary

87 items (J's second points at B).

| Status | Items |
|---|---|
| done | 65 |
| partial | 5 (1 of them the Mac flow) |
| missing | 14 (11 of them the Mac flow) |
| needs hands | 2 |

The Mac flow (T, and B's and Q's Mac items) is out of scope for milestone
007: it needs Python packages on the Mac. Outside it, what's missing or
partial is:
- C: Continue the running game.
- G: launch progress, a test of the launch deadline, and Restart.
- Q: the launcher's reboot fallback, and networking per game.
- S: logs that are overwritten and never rotated.

## A First setup and startup

| Item | Status | Evidence |
|---|---|---|
| Startup directly into the launcher | done | `spike/pi/setup.sh` (tty1 autologin execs labwc), `pi/labwc/autostart` starts `couchmix.target`. M005 on the Pi: cold start 1.87 s; bench `restart_launcher` 1.21 s. |
| Create the default local profile | done | Supervisor `--profile default`; `store.Library` puts saves in `saves/<profile>/`, made at the first launch (`Supervisor.launch`). `test_launch_by_id_writes_the_save_under_saves`. |
| Recover into the launcher after an interrupted session or failed launch | done | `Supervisor.reap_stale`, `Library.reconcile`; `Restart.*` tests in `test_library_supervisor`; bench `restart_supervisor` (M001 Pi: back in 1.5 s, orphan stopped); `test_a_refused_launch_shows_the_page_again`. |
| Remember the selected game and library position | done | `Console.restore_place` / `save_place` (`launcher-state.json`); `Place.test_kept_across_a_restart`, `test_settings_ui.test_the_place_survives_a_restart`. |

## B Navigation and basic interface

| Item | Status | Evidence |
|---|---|---|
| Complete operation with a D-pad, sticks and buttons | done | couchmix-input: stick as d-pad (`test_stick_is_a_dpad_with_hysteresis`); every screen is a `Console.press` handler; `test_add_a_game_with_the_pad_then_play_and_remove_it` runs a whole flow by pad. |
| Consistent confirm, back and Home | done | `HINTS` in `console.py`: A confirms, B backs out everywhere; Home pauses or resumes (`HomeMenu.*`, `test_home_goes_to_the_supervisor_and_toggles`), held 2 s opens Power (`test_home_held_in_the_library`). |
| Clear focus indicators | done | Amber highlight or ring on every list and key (`Menu.qml`, `GamePage.qml`, `AddGame.qml`); the focused tile grows 8% with a white border (`Library.qml`). |
| Readable text from across a room | needs hands | HANDS_ON 10. Text is 28-64 px at 1080p, except the library's status badges (21 px) and a pad's battery line on Controllers (26 px). `test_long_text_fits_at_1080p`. |
| Restore focus after a dialog or a game | done | `test_buttons_wrap_and_back_returns_focus`, `test_confirm_before_uninstall_and_b_keeps_it`; back from a game to its page: `test_clear_first_then_launch`. |
| On-screen keyboard for URLs | done | `osk.py`; `test_osk`, `AddGame.test_type_with_the_pad_and_add`. Whether typing a URL with a pad is quick enough is HANDS_ON 9. |
| Clipboard and keyboard/mouse input on the Mac | missing | The Mac flow. Ctrl+V and the keyboard work under Linux (`Backend.key`, `test_ctrl_v_pastes`); nothing handles a mouse, and the cursor is hidden. |
| Windowed and fullscreen modes | missing | The Mac flow. `--windowed --size` exists (`app.py`) and the runner is fullscreen only through `--runner-arg=--fullscreen`; never run on the Mac. |

## C Home screen and library

| Item | Status | Evidence |
|---|---|---|
| All added games | done | `Library.cmd_library`, `Console.lib_items`; `test_recently_played_first_then_add_controllers_and_settings`. |
| Recently played games | done | Sorted by `last_played` (`store.cmd_library`, `library_ui.sort_games`); `test_recently_played_first`, `Sorting.test_recently_played_first_then_newest_added`. |
| Continue the currently running game | missing | While a game is paused, `Console.look()` is the Home menu: the library can't be reached, and no tile says a game is running. |

## E Individual game pages

| Item | Status | Evidence |
|---|---|---|
| Show what the manifest provides | done | `Console.page_view`: name, version, size, players, network. The v3 manifest has no creator, description or cover (wasmcart v0.28.0 SPEC.md, Manifest; `validate.page_meta`), so those say "Not provided" and the cover is drawn from the ID (`library_ui.cover`). `test_the_page_says_what_the_record_says`, `test_every_game_page_renders`. |
| "Not provided" for missing metadata | done | `library_ui.NOT_PROVIDED`; `Facts.test_unknown_until_downloaded`, `test_manifest_defaults`, validator `test_not_provided_fields`. |
| Download and remove | done | `library_ui.actions`; `test_add_play_uninstall_reinstall_remove_readd` (end to end). |
| A clear explanation when a game can't run | done | `library_ui.UNPLAYABLE`; `test_unplayable_says_why`, `test_v4_and_yield_carts_say_why`. |

## F Adding and downloading games

| Item | Status | Evidence |
|---|---|---|
| Add a game by URL | done | `Library.cmd_add`; `test_add_progress_installed`, `test_type_with_the_pad_and_add`. |
| Download progress | done | `library_ui.progress`; `test_progress`, `test_progress_is_throttled`. |
| Cancel and retry downloads | done | `test_cancel_then_resume`, `test_failed_then_retry`, `test_failed_download_explains_and_retries`. |
| Validate the cart before it's playable | done | `validate.validate` at install; `test_invalid_cart_is_unplayable`; 51 validator tests. |
| Detect unsupported ABI versions or imports | done | `test_abi_above_3_is_refused`, `test_import_modules`, `test_frame_yield`, fetch `test_v4_cart`; the runner's `abi-gate` (`test_abi_mismatch_is_unplayable_not_a_failure`). |
| Redirects, missing files, unavailable publishers | done | `Redirects.*`, `HttpErrors.test_not_found`, `test_server_errors`, `test_redirect_to_a_dead_host`; `ZzCoverage` checks every error kind is produced. |
| Downloaded games stay available offline | done | Launches read only `library/<id>/cart.wasc` (`Supervisor.check_library_game`); the supervisor and end-to-end suites run with no network. |

## G Launching games and the Home menu

| Item | Status | Evidence |
|---|---|---|
| Visible launch progress | missing | `Console.look()` is "clear" from Play until the game's first frame. On the Pi that's 0.5-0.9 s for 2D and GL carts and 9.2-9.6 s for the Godot cart (`first_frame` `launch_s` in the M001 Pi `events.jsonl`), with nothing on screen. |
| A deadline for failed or stuck initialization | partial | `Supervisor.watchdog` kills with `launch_timeout` after `--launch-deadline` (15 s), and the launcher says "took too long to start" (`REASONS`). No test or bench check reaches it: `hang.wasc` hangs after its first frames. |
| Prevent duplicate launches | done | `Supervisor.launch` refuses while a game exists; the launcher ignores presses from Play until the state changes (`test_clear_first_then_launch` counts one launch). |
| Open a Home menu during gameplay | done | Bench `home_resume_coop`; M005 Pi: Home to menu p95 20.3 ms. |
| Resume, restart, return to the library, force quit | partial | `MENU` is Resume, Quit to library, Force quit; no Restart. Bench `quit` (M001 Pi 213 ms), `force_quit_paused` (37 ms). |
| Pause when opening Home | done | SIGUSR1 cooperative pause (`Supervisor.home`); bench `paused_not_hung_coop`, "no frames while paused" (M001 sim and Pi). |
| Restore the launcher after a crash | done | `Supervisor.wait_game` focuses the launcher and says why; bench `hang` (library painted 2.1 s after the last frame), `crash_repeated`; `Toasts.test_a_crash`. |
| Restart a crashed launcher | done | `Restart=always` in `launcher/systemd/couchmix-launcher.service`; bench `restart_launcher` (M005 Pi 1.21 s). |
| Release stuck inputs between game and launcher | done | The runner masks buttons held at resume; bench `stale_input_coop` passes (cooperative is the default; `stale_input_sigstop` fails, M005). couchmix-input: `test_held_direction_stops_repeating_when_home_opens`, `test_the_game_has_the_pads_while_it_runs`. |
| Clean up audio, rumble and resources after exit | done | Each game is its own scope, reset after exit (`Supervisor.wait_game`); rumble stops in 12 ms on quit, 5 ms on SIGKILL (M002, `rumble_pi_test.py`). Quitting still cuts audio without a fade (M001, still open). |

## H Controller management

| Item | Status | Evidence |
|---|---|---|
| Wired controllers and hot plugging | done | couchmix-input hotplug (`HOTPLUG_PUMPS`), the runner's `pad_hotplug_test.py` (M002); bench `pad_slots` with uinput pads. A real USB pad: HANDS_ON 12. |
| Discover, pair, reconnect and forget Bluetooth pads | needs hands | HANDS_ON 1, 2, 4, 5, 7, 8 and 11. couchmix-bt: 65 tests against dbusmock; bench `pairing` and `auto_pair` pass with the fake backend; on the Pi, discovery from the power button (M002). |
| Player slots in connection order | done | `test_connection_order_and_lowest_free`; bench `pad_slots` (M002, sim and Pi). |

## I Display, sound and living room settings

| Item | Status | Evidence |
|---|---|---|
| Use the display's default resolution | done | `display.py` picks 1080p60 if offered, else the largest mode up to 1080p at 50 Hz or more, else the TV's own (its own was 4K30 on the Pi's TV, M001). `test_a_4k30_tv_gets_1080p60` and the rest of `test_display`, on recorded `wlr-randr` output from real TVs. |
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
| A single local profile, always active | done | No profile UI; `--profile default` everywhere. |
| The active profile anchors saves and play history | done | Saves in `saves/<profile>/<id>.sav` (`Library.save_path`); play history (`last_played`, `play_count`, `last_run`) is in the game's record, which is the same thing while there's one profile. |
| Multiple local players joining a session | done | Sticky runner slots (`pad_slots.h`, `pad_slots_test.py`); a pad joining during the Godot cart's 9 s load gets its own slot (M002 Pi, fake pads). Four real pads: HANDS_ON 14. |

## L Saves and progress

| Item | Status | Evidence |
|---|---|---|
| Load and persist each game's save for the anchor profile | done | `--save saves/<profile>/<id>.sav` (`Supervisor.launch`); `test_launch_by_id_writes_the_save_under_saves`, `test_uninstall_reinstall_keeps_playing_from_the_save`. |
| Periodic durable writes | done | `--save-every 10`, temp, fsync, rename (runner `atomic-save`); `test_periodic_save_survives_a_kill`; M003: a save during a 1.5 GB write cost no frame over 50 ms. |
| Save on orderly exit, SIGINT and SIGTERM | done | The runner's `on_quit_signal` handles both (`src/main.c`); Quit sends SIGTERM; `test_the_save_is_on_disk_before_logind`; the runner's `test/save_test.py` (SIGTERM). |
| Never saved vs cleared | done | `Library.save_status`; `test_clearing_no_save_isnt_cleared`, `test_a_save_the_game_zeroed_is_cleared`. |
| Invalid or incompatible save data | done | The runner's `save-region-checks` sets a wrong-size save aside; `test_save_set_aside`, `test_save_region_refusals`. |
| Preserve saves when a game is removed | done | `test_remove_keeps_the_save`, `test_uninstall_keeps_the_record_and_the_save`. |

## M Local multiplayer

| Item | Status | Evidence |
|---|---|---|
| Use wasmcart's player metadata and inputs | done | `players` from the manifest (`validate.page_meta`); one-player carts hear every pad (`pad_slots_test.py`); `probe4.wasc`. |
| Show the declared player count | done | `library_ui.players_text`; `Facts.test_players`. |
| Show controller-to-player assignments | done | The library's players line (`Console.players_view`, `test_repeats_and_the_players_line`); pad LEDs follow slots (M002). |

## P Updates and storage

| Item | Status | Evidence |
|---|---|---|
| Uninstall while keeping saves | done | `Library.cmd_uninstall`; `test_uninstall_keeps_the_record_and_the_save`. |
| Warn when space is insufficient | done | Fetch refuses below the 256 MiB reserve (`test_reserve_checked_before_download`, `test_disk_fills_up`); a toast and a Settings warning under 1 GiB (`LowStorage.test_a_toast_once_and_a_warning`). |
| Show installed component versions | done | `info.py`, Settings > About; `test_versions`, `test_about`. |
| Restart and safely shut down | done | `Service.power_start` quits the game, then calls logind; `test_the_save_is_on_disk_before_logind` (real runner), `test_restart_over_a_paused_game_quits_it_first`. No Pi run on record. |

## Q Safety, permissions and privacy

| Item | Status | Evidence |
|---|---|---|
| A systemd scope per game with `MemoryMax` and `TasksMax` | done | `systemd-run --scope -p MemoryMax -p MemorySwapMax=0 -p TasksMax` in `Supervisor.launch`; bench `oom` (M001 Pi: killed at 1 GiB). Nothing exercises `TasksMax`. |
| Launcher and supervisor above the game's `CPUWeight` | done | `CPUWeight=200` in the supervisor, launcher and input units; games 50 (`--game-cpu-weight`). |
| Kill a game that misses its heartbeat | done | `Supervisor.watchdog`; bench `hang` (M001 Pi: killed 2.0 s after the last frame). |
| Size, memory and save-region caps | done | `test_wasc_size_cap`, `test_memory_budget`, `Supervisor.precheck_limits`, `test_save_region_refusals`. |
| Reject malformed or unsupported carts with a reason | done | Bench `malformed`; `library_ui.UNPLAYABLE`. |
| Record why a game was terminated and show it | done | `terminated` events and `last_run` (`Library.record_run`); `REASONS` toasts (`test_a_crash`). |
| Recover to the launcher after a forced kill | done | Bench `hang`, `oom`, `force_quit_paused`. |
| Stop retrying after repeated launch failures | done | `Supervisor.failures`, 3 in a row; bench `crash_repeated`; `test_play_anyway_after_repeated_failures`. The count is in memory, so a supervisor restart clears it. |
| Reboot when the launcher or supervisor keeps failing | partial | The supervisor's unit has `OnFailure=couchmix-reboot.service` (bench `reboot_fallback`, dry run). The launcher's has none: five crashes in 10 s (systemd's default limit) leave it stopped. `setup.sh` also leaves the Pi in dry run. |
| Show a game's source URL and network destinations | done | Address and Network on the game page (`Console.page_view`); `test_the_page_says_what_the_record_says` checks Network. |
| Allow or deny networking per game | done | The runner's `--no-net` refuses every `wc_peer_open` whatever the manifest grants (fork branch `no-net`, merged into couchmix at `0a834ce`; `test/no_net_test.py` dials a granted host on a local server with and without it). The record keeps `network` (allow, deny, or unset), `set_network` changes it, and a library game runs with `--no-net` unless it's allow; new domains ask again (`test_library_supervisor.Network`, and `RealRunner.test_the_runner_refuses_the_network_until_its_allowed` with the real runner). The game page lists the domains with Allow network / Deny network, and the first Play asks Allow or Not now (`test_console.Network`, `test_library_ui.Network`, `test_launcher_ui.test_the_network_question_before_the_first_play`, end to end `test_the_network_question_reaches_the_runner`). Dev carts get what their manifest grants. |
| Save data isolated by game and profile | done | `saves/<profile>/<id>.sav`; carts have no filesystem access (wasmcart). |
| On the Mac: heartbeat, pre-launch checks, kill on timeout | missing | The Mac flow. The supervisor's `--no-scope` path does exactly this, and the plain Docker sim runs it (`spike/sim/run-checks.sh`). |

## R Notifications and help

| Item | Status | Evidence |
|---|---|---|
| Controller connected and disconnected | done | `Console.pads_changed`; `Toasts.test_pads_coming_and_going`. |
| Download completed or failed | done | `Console.on_download`; `Toasts.test_downloads_done_or_failed`. |
| Friendly errors with Retry or Back | done | `library_ui.ERRORS`, `actions` (Retry, Back); `test_failed_download_explains_and_retries`. |

## S Diagnostics and support

| Item | Status | Evidence |
|---|---|---|
| Launcher, supervisor and game logs on disk | partial | `launcher.jsonl` (`log.py`), `events.jsonl` (`EventLog`), `runs/NNN-<id>.log` and `.frames` per launch, `input.jsonl`, `bt-events.jsonl`. But `launch_seq` starts at 1 in every supervisor, so the first launch after a restart or reboot overwrites `runs/001-<id>.log`, the log most likely to explain a crash. Nothing is rotated: `.frames` alone is a line per frame, about 3 MB an hour of play. |

## T Mac development and testing

All of T but the deploy is the Mac flow, out of scope for milestone 007.

| Item | Status | Evidence |
|---|---|---|
| Register a local development project | missing | The Mac flow. |
| Watch, rebuild, repack and restart | missing | The Mac flow. |
| Preserve or reset saves between runs | missing | The Mac flow. Dev carts keep `saves/<profile>/dev-<name>.sav`; nothing resets it. |
| The full launcher, supervisor and runner flow | missing | The Mac flow (PySide6 in a venv, untried, M004). It runs in the Docker sim. |
| Launch directly into a chosen game | missing | The Mac flow. The supervisor's `launch` takes a dev cart by name. |
| Capture game logs | missing | The Mac flow. On Linux, `runs/NNN-<name>.log` (see S). |
| FPS, frame-time and memory readouts | missing | The Mac flow. `.frames`, `memory.peak` in `last_run`, and the bench's `perf` exist; nothing shows them live. |
| Malformed carts, controlled hangs and Home recovery | missing | The Mac flow. Bench `malformed`, `hang`, `home_resume_*` in the sim and on the Pi. |
| Deploy the launcher and supervisor to the Pi | done | `spike/pi/deploy.sh`, `launcher/deploy.sh`, `system/deploy.sh` (rsync and ssh, no Python on the Mac); used for M005 and M006. |
| Copy a cart to the Pi and launch it remotely | partial | Deploy copies `spike/carts/out` to `~/couchmix/carts`; nothing launches one remotely except the bench. |
