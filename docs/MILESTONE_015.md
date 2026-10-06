# Milestone 015: What the new launcher's first session found

The user tried milestone 014's launcher from the sofa on 2026-10-05. Light
and dark both "look fantastic", and the type weight is right. Home, A plays,
Home suspends, Options, Close game, Game info and Restart's confirm all
worked. The session found ten things to change.

## Changes

1. **Display settings.**
   - TV mode becomes one row showing the current mode, e.g. "Automatic (1920
     × 1080, 60 Hz)". A opens a picker with the full list.
   - Appearance is its own row beside it, reachable without scrolling. The
     TV offers 44 modes, and today the list sits above Appearance.
2. **All games shows there's more.** The next row peeks in at the bottom,
   its top quarter visible. The user couldn't find a game below the first
   two rows.
3. **One Delete.**
   - It replaces Uninstall and Remove from library, everywhere: the Options
     menu, Game info, the stand-in excepted.
   - Delete removes the game and its cart, and keeps the save, so adding it
     again brings the progress back.
   - It asks first, with the focus on Cancel.
   - Download stays for a game that isn't installed.
4. **Dialogs have buttons you select.**
   - Left and right move the focus, A presses the focused button, B
     cancels.
   - The action is on the left and Cancel on the right ("Close and start" |
     "Cancel").
   - The focus starts on the action, except for destructive ones (Delete,
     Clear save data, Restart, Shut down), which start on Cancel.
   - This applies to every dialog: the switch question, the network
     question, BlueZ prompts, power, display-mode keep/revert, Forget.
5. **A tick when the volume changes.** A short sound plays at the new
   level on each step, through the HDMI sink, rate-limited so holding
   left/right doesn't stack them.
6. **The pairing screen's rows:** the "Looking for controllers" row is
   the same height as a pad's row.
7. **Focus in the top bar.** When the avatar or gear has the focus, the
   game tile returns to its normal size and shows no ring. Only what A
   presses is highlighted. Coming back down restores the tile.
8. **A lost pad shows sooner.**
   - couchmix-bt sets each gamepad's link supervision timeout to about 5
     s, instead of Linux's 20 s default. A pad that goes silent (pairing
     mode, power off, out of range) is then disconnected within about 5 s.
     The 8BitDo's own stalls, up to 3.5 s, ride under it.
   - When a pad drops mid-game, the game is paused as now, and the pairing
     screen comes up after about 5 s of silence, without waiting for the
     disconnect.
   - Measure on the Pi how long a pad in pairing mode takes to reach the
     pairing screen: it should be under 10 s, against about 15 today.
9. **Change player order.**
   - An item in Settings > Controllers.
   - "Press A on each controller in the order you want them": the first
     press is Player 1, the next Player 2, and so on. Each pad's light
     updates as it's pressed. B, or Done, ends it. Pads that never press
     keep their order after the others.
   - The order sticks as today's player slots do. It goes to games through
     the existing sticky-slot path (`COUCHMIX_PAD_SLOTS`), and from the next
     launch to a running game too.
10. **Home's 12 recent games** stay as they are. The user didn't object;
    noted here so it's a decision, not an accident.

## Tasks

- The changes above, each with tests: logic, headless UI, and the
  couchmix-bt suite against dbusmock for item 8.
- Screenshots of the changed screens in both modes, beside the mockups'
  style.
- On the Pi:
  - the full bench;
  - the performance numbers from milestone 014;
  - the lost-pad timing with a uinput pad, plus the link timeout read back
    from the 8BitDo's connection if it's on;
  - grim screenshots of the changed screens.
- A short hands-on for the user: the tick, player order with the 8BitDo,
  and a pad into pairing mode mid-game.

## Success criteria

- Every change works as written, by test and screenshot.
- A pad going silent mid-game brings up the pairing screen within 10 s on
  the Pi.
- Everything that passed before still passes, and milestone 014's numbers
  hold.

## Results

Branch `m15`, from `47addf5`. All ten changes are built, with tests, and
checked in the sim and on the Pi without hands. Left for the user: the
tick by ear, player order with the 8BitDo, and the 8BitDo put into pairing
mode mid-game (HANDS_ON.md, "Milestone 015").

In short:
- On the Pi a pad that goes silent mid-game pauses the game in 0.56 s and
  brings the pairing screen over it 5.1 s after the silence began. A 3.5 s
  stall pauses the game but brings no pairing screen.
- Every gamepad's link now drops after 5 s of silence, not 20. couchmix-bt
  sets this through a small helper with `cap_net_raw`, because a user unit
  can't be given the capability. The 8BitDo slept through the run, so its
  link wasn't read back (below).
- The bench passes as before (29 pass, `stale_input_sigstop` fails as it
  always has). Milestone 014's numbers hold: 0 dropped frames in 5 minutes
  of browsing, 5.4% of a core animating and 0 hidden, Home p95 18.7 ms,
  146-155 MB PSS, 1.19 s back after a kill.

### What changed, by item

1. **Display settings.** TV mode is one row showing what's in use:
   "Automatic" with the mode it picks, or the player's own mode. A chevron
   at its right says A opens a list. A opens a picker over Settings,
   built like the power menu: Automatic first, every mode the TV offers,
   the one in use ticked and focused, seven rows at a time, with
   "1–7 of 44" at the title's right. A on a mode puts it on trial, and the
   Keep dialog follows as before. B goes back. Appearance is the next row
   down. (`display_groups`, `picker_*`, `Picker.qml`, the `picker` kind in
   `Settings.qml`.)
2. **All games peeks.** The view now ends a quarter of the way into the
   third row (62 px of a 246 px tile). That row's badges wait until it
   scrolls in, so the clip never cuts one in half, which was milestone
   014's complaint. (`AllGames.qml`.)
3. **One Delete.** Delete replaces Uninstall and Remove from library in the
   Options menu and in Game info. It is the supervisor's `remove`: the game
   and its cart go, and the save stays (`store.cmd_remove` already did
   this). "Delete X?" asks with the focus on Cancel. The toast is "Deleted
   X. Its save data is kept." Download stays for a game that isn't
   installed, and storage notes now say "Delete a game to make room". The
   stand-in is untouched. (`library_ui.actions`, `CONFIRM`,
   `option_items`.) The end-to-end test deletes the real savecart and adds
   it again; its counter carries on from the save.
4. **Dialogs have buttons you select.** Every dialog has its action on the
   left and Cancel (or what stands for it) on the right: "Close and start
   | Cancel", "Allow | Not now", "Pair | Cancel", "Connect | Cancel",
   "Keep | Go back", "Forget | Cancel", "Restart | Cancel". Left and right
   move the focus, A presses the focused button, and B cancels. The hints
   say "B Cancel / A Select", naming the dialog's own cancel. The focus
   starts on the action, except Delete, Clear save data, Forget, Restart
   and Shut down, which start on Cancel. **Forget is my addition to the
   spec's list**, because the pad then has to be paired again; it's one
   word in `DESTRUCTIVE` if you'd rather it start on Forget. A new dialog
   always starts fresh: a focus moved in the last one doesn't carry over.
   A on Keep still doesn't count in the first 2 s. (`dialog_key`,
   `dialog_focus`, `press_dialog`, `Dialog.qml`.)
5. **The tick.** couchmix-system plays `tick.wav` on the HDMI sink with
   `pw-play --target <sink>` after each volume change that moves the
   level. The sound is 40 ms of a soft 1.4 kHz tone at about -10 dBFS;
   `make_tick.py` makes it. It plays at most once every 0.12 s, never over
   one still playing, and not while muted. On the Pi, recorded from the
   sink's monitor: one tick per step, each following the volume. The
   60%-to-45% peak ratio is 2.37, wpctl's cubic scale exactly. Ten steps
   80 ms apart (a held direction) played 6 ticks, none overlapping. The
   volume was put back to 80%. (`Sound.tick`, `system/pi/check_tick.py`.)
6. **The pairing screen's rows.** "Looking for controllers" is as tall as
   a pad's row: 104 px with up to two pads, 80 px from three. It grows
   only for a two-line error. (`Pairing.qml`.)
7. **Focus in the top bar.** With the avatar or gear focused, the selected
   tile shrinks to 368 px with no ring, and the row closes up behind it.
   Down grows it back, animated as moves along the row are. (`Home.qml`;
   `test_up_to_the_top_bar_the_tile_goes_back_to_its_size`.)
8. **A lost pad shows sooner.**
   - **couchmix-bt** sets each gamepad's link supervision timeout to 5 s
     (8000 slots). It does this when the pad connects, after a pairing's
     own connect, and for pads already connected when it starts. Each
     attempt is logged (`link_timeout`: the value before and after, the
     handle and the role, or why not), retried up to 4 times if the
     kernel doesn't have the link yet, and listed in `status`
     (`link_timeouts`). `--link-timeout 0` turns it off, as does
     `--read-only`.
   - **The helper** is `spike/bt/couchmix_lsto.c`, about 230 lines with
     no libbluetooth. It finds the link's handle with `HCIGETCONNINFO`,
     reads the timeout (allowed unprivileged), sends HCI Write Link
     Supervision Timeout (which needs `CAP_NET_RAW`) and reads it back.
     It prints one line of JSON. Only the link's central may write the
     timeout, and on the Pi the 8BitDo's links have the Pi as central
     (`hcitool con` said `lm CENTRAL`).
   - **Why a helper:** a user unit can't be given a capability.
     `AmbientCapabilities=CAP_NET_RAW` in a `systemd-run --user` unit
     failed with 218/CAPABILITIES on the Pi. Rather than move couchmix-bt
     out of the user manager, `setup.sh` builds the helper into
     `/usr/local/libexec/couchmix-lsto`, owned `root:couchmix`, mode
     0750. It writes `security.capability` (cap_net_raw, effective) with
     Python, because `setcap` is in libcap2-bin, which isn't installed.
   - **Checking the helper:** `couchmix-lsto --check` writes to a handle
     no link has. On the Pi the controller answered (0x12), which it can
     only do if the kernel let the command through. An uncapped copy got
     `not_permitted`. The unit file is unchanged except for a comment.
   - **The launcher:** mid-game (launching, running or paused), a pad
     couchmix-input has called silent for 4.5 s (5 s after its last
     report) no longer counts as connected. The pairing screen then comes
     over the paused game with no extra grace. A pad the kernel drops
     after going silent counts from when its silence began. In the
     library a silent pad still counts, as milestone 012's review
     decided; the 5 s link timeout now drops one that's really gone.
     (`connected`, `note_no_pad`, `silence_due`.)
9. **Change player order.** A row under Pair a controller in Settings >
   Controllers, shown when a pad is connected. It opens a screen built
   like the pairing screen: "Press A on each controller in the order you
   want them", each pad with its prospective player number, and "Press
   A" (in that pad's own A, so × on a DualSense) until it has pressed,
   then a check mark. A on a pad that hasn't pressed makes it the next player.
   Each press sends the whole numbering to couchmix-input (`set_slots`),
   so the LEDs follow at once. Pads that never press keep their order
   after the others, and a pad that arrives meanwhile goes last. A again,
   B, Enter or Done ends it. couchmix-input pushes the order to the
   supervisor (`set_pads`), so games get it as `COUCHMIX_PAD_SLOTS`. It
   sticks as slots always have. **With a game suspended**, couchmix-input
   now accepts the order (it used to refuse `set_slots`) and keeps it as
   the library's numbering. The LEDs show it while the screen is up, and
   the game's numbering returns when the game resumes. When the game
   ends, the new order is pushed in place of the game's. The screen says
   "The suspended game keeps its order until it's started again."
   (`order_*`, `Order.qml`, couchmix-input's `order_for_later`.)
10. **Home's twelve.** `HOME_MAX` stays 12, a decision this time; the
    README says so.

### Tests

| Suite | Where | Result |
|---|---|---|
| Launcher logic (`test_console`, `test_console_settings`, `test_osk`, `test_library_ui`, `test_theme`) | the Mac's Python | 356 (40 new: `Dialogs`, `LostPad`, `PlayerOrder`, the picker, Delete) |
| `test_launcher_ui`, `test_system_ui`, `test_library_screens`, `test_settings_ui`, `test_power`, `test_sockets` | `m5-sim` | 43, 11, 11, 12, 4, 2 |
| Launcher end to end (`test_launcher_library`) | `m5-sim`, no network | 12 |
| couchmix-system | the Mac; `m5-sim` | 105 (1 skipped); 105 |
| The tick against real PipeWire (`system/sim/pipewire/check.sh`) | `m6-pw` | pass: pw-play on the sink by name, the second tick held back |
| couchmix-input | the Mac; `couchmix-sim` with uinput | 43 (3 skipped); 43 |
| couchmix-bt against python-dbusmock | `m13-cmbt-test` | 91 (5 new for the link timeout, with a stand-in helper) |
| couchmix-bt's fake backend, node lookup, log | the Mac | 7 |
| `couchmix-lsto` built and asked what it can answer without an adapter | `couchmix-sim` | 4 |
| Library (`run-library-tests.sh`) | `couchmix-sim`, no network | 279 (8 skipped) |
| The stand-in's UI, `test_osk`, library | `couchmix-sim` | 58, 46, 8 |
| The soak's, sweep's and log reader's | the Mac | 85 (2 skipped) |
| `run.sh screens` light and dark, `real`, `design` | `m5-sim` | 60, 61, 11 and 31 checks pass |
| The uinput bench, Qt launcher | `m5-sim`, `/dev` | 25 pass, `stale_input_sigstop` fails, 5 skipped (systemd), `pad_silent_pairing` skipped (no uhid) |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass, 13 skipped; 14 pass |

The new sim checks:
- `screens` deletes nothing: Delete opens on Cancel. It also covers the
  picker, player order with two pads, and the volume's tick at the new
  level (a stand-in `pw-play` records it, in `system/sim/bin`).
- A silent pad mid-game brings the pairing screen 4.57 s after
  couchmix-input calls it silent.
- `design` leaves out the two parts that changed on purpose: Settings'
  Display pane, and the pairing screen's looking row and Done. The rest
  of every mocked-up screen is within 0.35-0.88% of its mockup, and the
  ink is 91-102%.
- `real` failed `home_resume_coop` once (111 ms) while four sims ran at
  once, and passed alone (25.6 ms).

### On the Pi

I deployed this branch with `deploy.sh` and restarted all five services.
There were no hands, and nothing was paired, forgotten or removed. The
8BitDo had gone to sleep before I started and stayed asleep.

- **The bench** (`checks --pad uinput`, `bench-20261005-172929`): 29
  pass, `stale_input_sigstop` fails as it always has, and `pairing` and
  `multi_pair` skip (they need the fake backend). Home p95 is 19.4 ms
  (SIGSTOP) and 16.4 ms (cooperative), and `restart_launcher` takes
  0.99 s.
- **The new check, `pad_silent_pairing`.** It uses a DualShock 4 made of
  uhid and driven by the real hid-playstation, its motion sensor
  streaming, as the only pad.
  - A 3.5 s stall paused the game in 541 ms and brought no pairing
    screen.
  - Silent for good: paused at 0.56 s, the pairing screen over the game
    at 5.1 s, scanning. Before this milestone that took 20 s for the
    kernel plus 3 s of grace.
  - Talking again, its ○ closed the screen.
  - Under 10 s, as asked. A real pad in pairing mode gets the same 5 s
    from the launcher, and its link drops at 5 s too.
- **The 8BitDo's link timeout wasn't read back.** It needs the pad
  connected, and the 8BitDo slept from before the deploy to the end. When
  I looked before deploying, its link read 20000 ms with the Pi as
  central. The helper and its capability are checked (`--check`, above).
  The read-back is in HANDS_ON's list (step 3): `hcitool lst
  E4:17:D8:C5:97:08` should say 8000 slots, 5000 ms.
- **Performance**, by `m4measure.py q` (`~/couchmix/results/m15/m4m`).
  The games phase ran separately (`m15/m4m-games`): see below.

  | | Criterion | Milestone 014's review | Now |
  |---|---|---|---|
  | Dropped frames browsing | 0 | 0 of 5,560 | 0 of 5,869 (5 min, 1,183 presses; longest frame 18.4 ms) |
  | CPU animating / hidden | under 10% / 0 | 5.4% / 0.00% | 5.41% / 0.00% |
  | Home p95 | under 30 ms | 22.7 ms (cooperative, 20 cycles) | 18.7 ms (cooperative, 20 cycles); the bench's 19.4 and 16.4 ms |
  | PSS | under 200 MB | 145 / 155 MB | 145.6 MB at rest, 154.8 MB after browsing |
  | Restart after a kill / cold | under 2 s | 1.20 s / 1.70 s | 1.19 s (1.15-1.21) / 1.83 s |

  GPU memory is 86 MB at rest and 120 MB after browsing.
  - **Games behind the launcher.** Hidden and with its unit stopped, over
    3 rounds: probe 493 vs 495 fps, blocks4-wat 175 vs 176, apitest 151
    vs 150.
  - **A fix to the measurement tool.** Its first run lost every launch
    record, because `events.jsonl` rotated at 8 MB just before the games
    phase and `m4lib.Tail` didn't follow the rotation. It also left the
    last game running, so the launcher restarted under it and never drew
    content. `Tail` now reopens a rotated log, and `game_run` closes a
    game whose record it didn't find.
- **The tick**: recorded from the HDMI sink (item 5 above,
  `~/couchmix/results/m15/tick`).
- **Screenshots by grim** (`spike/bench/pi_shots.py`), light, then dark,
  then light again: 21 screens. New ones are home with the gear focused,
  the Delete dialog, Display's picker (the Pi's TV offers 44 modes) and
  Change player order. They're in `docs/design/pi/`, light beside dark,
  laid out by `compare.py pi`, and full size on the Pi in
  `~/couchmix/results/m15/shots/`.
- **Left running:** this branch's code, all five services active, home in
  light, no game, the volume at 80%. The pairing screen had opened by
  itself (no pad); I closed it with Escape (`wtype`). The 8BitDo is asleep
  and still paired.

### Left

- **HANDS_ON's "Milestone 015"**: the tick by ear, player order with the
  8BitDo, and the 8BitDo put into pairing mode mid-game, with its link
  supervision timeout read back first.
- **The 8BitDo's LEDs during a reorder** can lag a few seconds.
  hid-nintendo holds every LED command in the rate limiter milestone 013
  found. The kernel patch from that milestone would fix it, if you want
  it.
- **Forget's dialog starts on Cancel** (item 4): your call.
- What earlier milestones left is still open: "Not provided",
  `stale_input_sigstop`, and the soak on the new model.

## Review

A review of `m15` (branch `m15-review`, `c30b859`) fixed five things, each
with tests:
- **couchmix-lsto, the privileged helper.** It could only ever write a link
  timeout to an existing connection, but:
  - its argument parsing was lax: whitespace and signs were accepted, and
    there was no floor on the slots;
  - it matched replies by opcode only;
  - it held CAP_NET_RAW for the whole run.

  Now it parses addresses, adapters and slots (1600–65535) strictly, and
  rebuilds its output from the parsed values. It checks each reply's
  length and handle. It holds no capability except CAP_NET_RAW, which is
  raised for the one write only. Its 18 tests run against a fake HCI
  controller.
- **setup.sh:** it checks the helper's owner, mode and exact capability
  bytes. A failed build now warns instead of aborting setup, and
  couchmix-bt keeps the 20 s default without the helper.
- **Player order:** `set_slots` numbers pads that arrived after the screen
  looked, and drops pads that left. A new order survives a pad arriving or
  a supervisor restart while a game is suspended.
- **The volume tick:** a `pw-play` that hangs is killed after 1 s, so later
  ticks aren't blocked.
- **Hints:** the power menu over a dialog shows its own hints.

Left as notes:
- an order set while a game is suspended is lost if couchmix-input restarts
  before the game ends;
- a dialog interrupted by a BlueZ prompt comes back with its default focus.

The Pi runs `c30b859`. The helper passed `--check` against the real
controller.
