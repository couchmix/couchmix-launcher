# Milestone 012: What the first hands-on session found

The first session at the Pi with the user, 2026-10-04, with the real
8BitDo, covered HANDS_ON items 1, 2, 3, 6, 7 and 10, and part of 4. This
milestone fixes what it found. Items 5, 8, 9 and 11-15 are still to do.

## Findings

1. **A and B are swapped on a Nintendo-style pad.** The launcher confirms
   with the bottom button, as on an Xbox pad. The 8BitDo in Switch mode
   labels that button B and the right one A, and the user expects A to
   confirm. Because of this, "press A to keep it" dismissed the new pad
   and dropped it.
2. **Holding Home for 2 s opens the power menu.** Turning the 8BitDo off
   is holding Home for 3 s. So turning a pad off opens the power menu, and
   a press or two after that restarted the Pi by accident.
3. **A cursor shows over games, in the top left.** The TV's HDMI-CEC
   inputs (`vc4-hdmi-0`, `vc4-hdmi-1`) report X/Y motion, so libinput
   treats them as a pointer and labwc draws one. The launcher hides it;
   the runner doesn't.
4. **Rumble stops after a moment, while the game still asks for it.** The
   probe re-arms 100 ms of full rumble every frame. The pad buzzed briefly
   and then stopped for the rest of a 5.6 s hold. The kernel logged
   `joycon_enforce_subcmd_rate: exceeded max attempts` about every 5 s.
   Home did stop the rumble at once.
5. **Background pairing disturbs a connected pad.** With the 8BitDo
   connected and still, over 2 minutes each:

   | | Pairing on | Pairing off |
   |---|---|---|
   | Reports | 7,093 | 9,201 |
   | Gaps over 50 ms | 520 | 0 |
   | p99 gap | 74 ms | 35 ms |
   | Longest gap | 149 ms | 42.5 ms |

6. **Background pairing's signal cutoff is too strict.** It's −70 dBm. The
   8BitDo read −74 to −79 on the table near the sofa, and −62 to −73 while
   connected. It was only picked up when held next to the Pi (−59).
7. **The first auto-paired pad sent no presses for its whole 30 s
   window.** The driver set it up normally, couchmix-input added it, and
   then nothing arrived. From 24 s in, the kernel logged "timeout waiting
   for input report". The retry delivered presses, as did both manual
   pairings. It read −84 dBm right after, so the likeliest cause is a weak
   link once the player sat back down, but that's unproven.
8. **Forgetting your only pad is awkward.** Forget needs a pad to work the
   screen. Put the only pad in pairing mode, and nothing can drive the
   console until it's turned off and on again.

Worked as intended:
- the power button opened pairing, and the Pi stayed on (item 7); it
  opens the power menu now;
- a manual pairing completes in 1.3 s;
- Home stops rumble at once;
- Restart game, Browse library, the paused tile, the "quit X and play Y?"
  question, and Resume from the tile (item 10).

## Decisions

- **Labels:** the launcher's confirm and back follow the pad's labels:
  - on a Nintendo-layout pad, A (right) confirms and B (bottom) goes back;
  - on Xbox, PlayStation and generic pads, the bottom button confirms, as
    now;
  - the button hints on screen say so;

  Games stay positional: wasmcart's buttons are positions, and a cart
  sees the same button whatever the pad's labels.
- **The power menu leaves Home.** Holding Home no longer opens it.
  - A short press of the Pi's power button opens it instead (Restart,
    Shut down, Cancel). The button no longer opens pairing. Its logind
    inhibitor stays, so the press never powers off by itself.
  - Restart and Shut down stay in Settings too, each with its confirm
    step.
  - A confirm step that a pad opened closes if that pad disconnects.
  - Its default focus is Cancel.
- **A pairing screen, like the Switch's, is the only place pads pair.**
  The user's call, after this session.
  - While it's open, couchmix-bt pairs and connects every pad in pairing
    mode within range, not just one. Each shows up on the screen with its
    player number.
  - It scans the whole time it's open, and stops when it closes. The
    stutter scanning causes in a connected pad (finding 5) only matters
    in a game, and nobody plays on this screen.
  - It opens by itself whenever no controller is connected, after a ~3 s
    grace so a brief reconnect doesn't flash it: in the library, at boot,
    after the last pad sleeps or is forgotten, and over a game whose last
    pad dropped. The game is paused first, as now, and stays paused under
    the screen. Without this, a player whose only pad dropped mid-game
    would be stuck.
  - It stays open until the player closes it (B, or a Done button),
    however it opened. Closing it over a paused game returns to the Home
    menu, where Resume carries on.
  - The player never needs the Pi's power button to pair (the user's
    call).
  - The background watch and its "press A to keep it" pop-up are removed.
    So are findings 5-7's causes: no scanning while someone plays, no
    keep window.
  - Protocol: `pair_start` takes `"multi": true`. A multi session sends
    a `paired` and a `connected` event per pad, and runs until
    `pair_cancel`, then sends one `session_done`.
  - Signal cutoff on the screen: −85 dBm, a guard against a pad across
    the street, not across the room.
  - couchmix-input logs each new pad's report count for its first 30 s,
    so a pad that pairs and then sends nothing (finding 7) is visible.
- **Rumble:** the runner sends a rumble only when its strength changes, or
  to refresh it before it would run out, at most every 500 ms. It no
  longer re-sends every frame. Also find out what sends a command every
  5 s.
- **The cursor:** the runner hides the pointer.

## Tasks

1. Items 1, 2 and 8: couchmix-input and the launcher, with tests. Fake
   Nintendo and Xbox pads check the labels.
2. The pairing screen: multi-pad sessions in couchmix-bt, with the
   background watch and the keep pop-up removed (tests against
   python-dbusmock). The screen in both launchers.
3. Items 3 and 4: runner topic branches off upstream `main`, merged into
   the fork's `couchmix`, with tests.
4. **On the Pi**, without hands:
   - a screenshot of a game with no cursor;
   - the bench, the sweep and couchmix-dev's checks;
   - no discovery while the pairing screen is closed.
5. **A second hands-on session** (HANDS_ON.md): the labels, rumble, the
   pairing screen from the sofa, waking, and typing a URL.

## Success criteria

- On the 8BitDo, A confirms and B goes back.
- Two pads put in pairing mode on the pairing screen both pair, one after
  the other, without leaving it.
- No power menu from holding Home.
- No cursor over a game.
- Rumble lasts as long as the game asks.
- Nothing scans while the pairing screen is closed.
- Everything that passed before still passes.

## Results

Branch `m12-fixes`: `m12-ui` (labels, the power menu, the pairing screen
in both launchers) and `m12-bt` (multi-pad sessions in couchmix-bt, the
watch removed) merged, and the runner at the fork's `couchmix` `d3707c5`.
Everything below ran on that code. Not done yet: task 5, the second
hands-on session.

### Integration

- **The bench's `pairing` check** was rewritten on both branches, against
  each other's half. Merged into one, for both launchers: the power
  button opens the power menu and starts no session; with the bench's pad
  gone the pairing screen opens by itself (3.1 s) and the fake's own pad
  and two more pair in one session (one `pair_start`); the screen stays
  when the pad comes back; A answers a DualShock 4's cable prompt; B
  closes it with one `session_done`, and nothing scans after. `m12-bt`'s
  `multi_pair` (two pads one at a time, a failing third doesn't end it)
  and `no_discovery` (no session or discovery in the library or a game)
  pass with both launchers too, and so does `drive.py screens`'
  `one_session_for_both`, against the real couchmix-bt's fake.
- **Closing the screen and opening it again at once:** couchmix-bt holds
  the new `pair_start` until the old session is done, so the old one's
  `session_done` comes before the new one's reply. Both launchers took it
  for the new session and sent another `pair_start`. It healed (a second
  multi start joins the running session), but each launcher now ignores
  events from a session it cancelled
  (`Pairing.test_closed_and_opened_again_at_once`, which fails without).
- **A Pro Controller's player LEDs:** hid-nintendo names the Home LED
  `<dev>:blue:player-5`, next to four green player LEDs, so couchmix-input
  counted five and used the DualSense pattern: player 1 lit the third LED.
  Only the colour most of them share counts now, and an LED is written only
  when its brightness changes (each write is a command that waits in
  hid-nintendo's rate limiter, ahead of rumble). `Leds` tests. Not seen on
  the 8BitDo yet: it was asleep.
- **This doc:** the last edit before the branches dropped the pairing
  screen's bullets on opening by itself, staying until closed, the power
  button and the pop-up's removal, along with the idle timeout it meant to
  drop. They're back, without the timeout.

### The runner

The fork's `couchmix` is now `d3707c5`: `2cc06cd` plus `v4-hide-cursor`
(`4a88959`) and `v4-rumble-rate` (`45f5401`), pushed as a fast-forward and
pinned in `spike/sim/Dockerfile` and `spike/pi/setup.sh`.
`v4-rumble-rate` sits on `v4-sdl-rumble` as rebased (`905b1e9`), which
`couchmix` already had as `365b7bd`; the merge kept `couchmix`'s backend
and took only the rate change. The runner's tests on the merge's build,
in `couchmix-sim`: 33 without `/dev`, `cursor_test` among them, and 4
with uinput (`pad_hotplug`, `rumble_sdl`, `pad_input`, `rumble_rate`), all
passing.

What the rumble branch found, in short: the runner never re-sent rumble
every frame (SDL drops a repeat at the same strength); what reached the
pad was the start, SDL's own refresh every 2 s and the stop, and
hid-nintendo keeps a pad buzzing only about 0.4 s after each effect. The
"exceeded max attempts" warnings about every 5 s are hid-nintendo's rate
limiter giving up on a link whose reports were unevenly spaced, likely
because background pairing was scanning during that test. Nothing in
couchmix sends on a timer.

### Suites

All in the sim, on images rebuilt at `d3707c5` (`couchmix-sim`,
`couchmix-sim-systemd`, `m5-sim`, `m5-sim-systemd`, `couchmix-dev-base`,
`couchmix-dev`). All passed but `stale_input_sigstop`, as before.

| Suite | Where | Result |
|---|---|---|
| Launcher logic; couchmix-system; couchmix-input | the Mac's Python | 250; 98 (1 skipped); 40 (3 skipped) |
| The soak's, the sweep's and the log reader's tests | the Mac's Python | 85 (2 skipped) |
| Library (`run-library-tests.sh`); the scope and boot tests | `couchmix-sim`, no network; the systemd sim | 278 (8 skipped); 21 |
| Launcher headless UI, Settings and power; end to end | `m5-sim` | 57; 12 |
| couchmix-system; couchmix-input | `m5-sim` | 98; 40 (3 skipped) |
| couchmix-input with uinput (an Xbox 360 pad, a Switch Pro Controller) | `couchmix-sim`, `/dev` | 40 |
| The stand-in's UI, `test_osk`, library | `couchmix-sim` | 55, 46, 8 |
| couchmix-bt against python-dbusmock | `m12-cmbt-test` | 55 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests | `couchmix-sim`, the merge's build, `/dev` | 37 |
| The bench without a pad | `m5-sim` | 14 pass, 13 skipped |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass, 8 skipped; pass |
| The uinput bench (Qt launcher) | `m5-sim`, `/dev` | 21 pass, `stale_input_sigstop` fails, 5 skipped (systemd) |
| The bench's `pairing`, `multi_pair`, `no_discovery`, `pad_slots` with the stand-in | `couchmix-sim`, `/dev` | pass |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 63 (4 skipped: they need a Pi) |

### On the Pi

Deployed (`setup.sh` rebuilt the runner at `d3707c5`), all five services
restarted. No hands: the 8BitDo was asleep the whole time, and nothing was
paired or forgotten. A uinput Xbox 360 pad stood in for a player, and a
uinput device named like the bench's power button for the Pi's (the
launcher's logind inhibitor on the power key was checked first). The
script is `~/couchmix/results/m12_pi.py` on the Pi, its output
`m12-pi-*` beside it.

- **The pairing screen by itself:** after the restart, with no pad,
  `pair_open` (`no_controller`) came 3.0 s after the launcher's
  `no_pad`, and couchmix-bt ran a multi session at −85 dBm, discovering.
  A pad connecting left it open; B closed it, couchmix-bt sent one
  `session_done` (`canceled`, `multi`) and stopped discovering.
- **Home held 3 s** in the library: no power menu, only `home_press`.
- **The power button:** the power menu, on Cancel; B cancelled it,
  nothing was asked or confirmed, and no session started.
- **No discovery while the screen is closed:** 3 minutes in the library,
  polled every 2 s: never a session or discovery, no `discovering`
  events, and `bluetoothctl show` said `Discovering: no`. The bench's
  `no_discovery` passed on the real adapter too.
- **The only pad dropping mid-game:** the probe paused 0.08 s after the
  uinput pad went, and the pairing screen came over it 3.1 s after, with
  a session. With a pad back the screen stayed; B closed it to the Home
  menu, the game still paused and scanning stopped; A resumed it, with
  nothing scanning in the game.
- **The cursor:** `vc4-hdmi-0` and `-1` (CEC) report relative motion, so
  labwc has a pointer. With the pointer moved (`wlrctl`) to the middle and
  to the top left of the probe, launched through the supervisor, `grim -c`
  shows no cursor (0 cursor pixels within 60 px). The control, the
  runner from before `v4-hide-cursor` run the same way: a cursor (50
  pixels) at both places; the deployed one: none.
- **The bench** (`checks --pad uinput`): 25 pass, `stale_input_sigstop`
  fails as before, `pairing` and `multi_pair` skip (they need the fake
  backend). Home to menu painted p95 11.6 ms (SIGSTOP) and 19.7 ms
  (cooperative); restart_launcher 1.07 s.
- **The cart sweep** (`--pad uinput --sound pipewire`, by URL): every v4
  cart plays at 59.4-60 fps, first frame 0.30-0.49 s, Home and Resume
  19.8-23.9 ms; both ABI 3 carts refused with the sentence. The PipeWire
  recording works on the Pi: 13 of the 17 carts made sound.
- **couchmix-dev's `OnThePi`:** 4 pass (on the Pi, edit to first frame
  1.21 s), on the second try; the first couldn't reach the Pi (below).
- **The pairing screen's discovery and the Pi's Wi-Fi** (new, and
  serious): twice, with no pad connected and the screen open by itself,
  the Pi all but dropped off the network, and both times it came back the
  second discovery stopped.
  - About 14:31-14:39 (the screen had opened by itself at 14:28, when
    the sweep's pad went): ssh timed out or closed during key exchange,
    pings spiked to 2 s. Closed with Escape over ssh at 14:39: ssh
    connected in 0.23 s three times, pings 7-123 ms.
  - About 14:58-15:41, after I opened it again: rsync and ssh failed,
    pings of 300 bytes or more were 80-100% lost (the router's 0%), small
    ones 0.5-2.5 s. An ssh got through at 15:41 and closed the screen:
    1200-byte pings 0% lost at once, 14 ms average.
  - In between, 14:40-14:58, scanning most of that time, no trouble:
    small pings from the Mac, and to the router from the Pi, a minute each
    way, no worse than without it, and the `OnThePi` run. So it isn't
    constant, but when it bites it takes the Wi-Fi with it. The Pi 5's
    Wi-Fi and Bluetooth share one chip and antenna (CYW43455), and the
    screen's discovery is BR/EDR inquiry, back to back.
  - At 15:41:26, as discovery stopped, someone woke the 8BitDo (it only
    reconnects when pressed). It connected over Bluetooth, but
    hid-nintendo's probe timed out (SPI flash and IMU reads, -110) and
    gave up, so it has no input device and couchmix-input never saw it.
    It needs turning off and on.
  - Not changed: the decision is the user's (the screen scans for as long
    as it's open, and opens by itself with no pad). An idle console with
    its pad asleep now scans for good, and when that bites, `couchmix-dev
    --target pi`, deploys, ssh, and a download left running all stall.
    Options: scan in bursts once nothing new has turned up for a minute
    or two (a pad held in pairing mode is found within a burst or two),
    or open the screen by itself only at boot and after the last pad is
    forgotten, not when it sleeps.
- Left running: all five services active, at `5a002e4` (the head's code;
  only docs came after). The pairing screen is closed (my Escape at 15:41,
  to get back in); with no pad connected it opens by itself again once a
  pad comes and goes. The 8BitDo is connected over Bluetooth with no
  input device (above). Not redeployed after that: someone was at the
  console.

### Left

- **The second hands-on session** (HANDS_ON.md): A and B on the 8BitDo,
  no power menu on a held Home, rumble for the whole hold (with a count of
  the kernel's rate-limiter warnings while the pairing screen is closed),
  the pairing screen opening by itself when the 8BitDo is off or forgotten
  and mid-game, pairing it from the sofa, a second pad from Controllers,
  the power button, waking, typing a URL, and items 5, 8, 9 and 11-15.
- The 8BitDo's player LEDs after the LED fix.
- The pairing screen's discovery and the Wi-Fi (above): the user's call.
