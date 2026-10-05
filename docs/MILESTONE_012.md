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
  - Its default focus is Cancel: A presses the focused button, so Restart
    takes a move to it first (built in the review; it had A as yes).
- **A pairing screen, like the Switch's, is the only place pads pair.**
  The user's call, after this session.
  - While it's open, couchmix-bt pairs and connects every pad in pairing
    mode within range, not just one. Each shows up on the screen with its
    player number.
  - It scans the whole time it's open, and stops when it closes. The
    stutter scanning causes in a connected pad (finding 5) only matters
    in a game, and nobody plays on this screen.
  - It scans in bursts, not nonstop: nonstop discovery took the Pi's
    Wi-Fi down (Results). The user's call was 5 s on, 10 s off, for as
    long as it's open, so a pad in pairing mode is found within about
    15 s. Measured, that still put 12-30% of pings over 100 ms. So it's
    5 s on, 10 s off for 2 minutes after the screen opens, a pad connects
    or a new one is heard; otherwise 1.5 s on, 58.5 s off, because the
    screen opens by itself whenever the pads sleep and can stay open for
    hours (Results, "The Wi-Fi").
  - A pad that connects but has no input device 12 s later (its driver's
    probe failed) is disconnected once, so its driver probes it again
    when it reconnects; not again for that pad for a minute, then longer.
  - A pad connecting ends a burst under way, and the next waits 5 s while
    its driver sets it up (the review).
  - It opens by itself whenever no controller is connected, after a ~3 s
    grace so a brief reconnect doesn't flash it: in the library, at boot,
    after the last pad sleeps or is forgotten, and over a game whose last
    pad dropped. The game is paused first, as now, and stays paused under
    the screen. Without this, a player whose only pad dropped mid-game
    would be stuck. A pad that's gone silent still counts as connected
    (the review): the kernel drops one that's really gone.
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
Everything below ran on that code, except "The Wi-Fi", on `m12-wifi`,
which builds on it, and "The review", on `m12-review`, which builds on
that. Not done yet: task 5, the second hands-on session.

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
  - Not changed here: the decision is the user's (the screen scans for
    as long as it's open, and opens by itself with no pad). An idle
    console with its pad asleep now scans for good, and when that bites,
    `couchmix-dev --target pi`, deploys, ssh, and a download left running
    all stall. Options: scan in bursts once nothing new has turned up for
    a minute or two (a pad held in pairing mode is found within a burst or
    two), or open the screen by itself only at boot and after the last
    pad is forgotten, not when it sleeps. The user chose bursts, and the
    driver timeout got its own fix: both below, under "The Wi-Fi".
- Left running: all five services active, at `5a002e4` (the head's code;
  only docs came after). The pairing screen is closed (my Escape at 15:41,
  to get back in); with no pad connected it opens by itself again once a
  pad comes and goes. The 8BitDo is connected over Bluetooth with no
  input device (above). Not redeployed after that: someone was at the
  console. (The user then turned the 8BitDo off and on with nothing
  scanning, and it set up properly: the d-pad worked on the Home screen.)

### The Wi-Fi, and a pad with no input device

Branch `m12-wifi`, off `m12-fixes`: the pairing screen's discovery in
bursts, and a pad whose driver never set it up disconnected so it gets
another try.

**What was there.** The Pi's Wi-Fi is on 2.4 GHz (channel 11, 2462 MHz,
−63 dBm, 130 Mbit/s), and the CYW43455 does Wi-Fi and Bluetooth through
one antenna. The screen's discovery was already BR/EDR only: `btmon` shows
mgmt Start Service Discovery for BR/EDR, then HCI Inquiry (10.24 s, which
BlueZ starts again as soon as it ends), and no LE scan at all. The pads
that matter answer BR/EDR inquiry (the 8BitDo in Switch mode, Switch Pro,
DualShock 4, DualSense); Xbox Series pads are LE only, and the screen
never found them. So there was no LE scanning to drop.

**How it was measured.** No pad connected (the 8BitDo asleep). The Mac
pinged the Pi five times a second, 56 and 1200 bytes in turn, and timed
`ssh couchmix@… true` on a fresh connection every 15 s; the Pi pinged the
router with 1200 bytes four times a second. Each pattern ran as a multi
session from `couchmix_bt.py --send`, with `rssi_min` 0 so it paired
nothing, ending by itself when `--send` hung up; the deployed ones also
ran on the launcher's own screen, opened by itself after a restart. The
scripts are `~/couchmix/results/m12_wifi_ab*.sh` on the Pi, their output
`m12-wifi-ab*/` beside them. "Slow" below is a ping lost or over 100 ms;
p95 counts a lost ping as the slowest. Mac→Pi pings, both sizes:

| Discovery | Ran | Slow | Lost | p95 | Max | ssh |
|---|---|---|---|---|---|---|
| None | 14 stretches of 1-5 min | 0-2.7% | 0-2.7% | 14-42 ms | 0.17 s | every one, median 0.23-0.36 s |
| Nonstop (as before) | 2 × 8 min | 99.8-99.9% | 70-98% | lost | 5 s (the timeout) | 3 of 19 |
| 5 s on, 10 s off (the user's call) | 2 × 8 min; the screen's first 2 min, twice | 12-30% | 0-6% | 0.6-2.1 s | 3.8 s | 80 of 80 |
| 2.5 s on, 12.5 s off | 2 × 8 min | 14-15% | ≤0.5% | 0.47-0.5 s | 1.5 s | 64 of 64 |
| 2 s on, 13 s off | 2 × 8 min | 12% | ≤0.3% | 0.36-0.46 s | 1.5 s | 65 of 65 |
| 5 s on, 55 s off | the screen, 8 min | 7.4-7.8% | ≤0.2% | 0.29-0.3 s | 1.7 s | 32 of 32 |
| 2.5 s on, 57.5 s off | 15 min | 5.9-6.8% | 2-2.9% | 0.21-0.36 s | 1.9 s | 60 of 60 |
| 2.5 s on, 47.5 s off | 10 min | 5.3-6% | 1.1-1.7% | 0.18-0.22 s | 1.1 s | 40 of 40 |
| 1.5 s on, 58.5 s off (deployed) | the screen, 15 min after its first 2 | 3.1-3.5% | 0.8-1.1% | 23-25 ms | 1.1 s | 60 of 60 |

What it showed:
- **Nonstop** discovery took the Wi-Fi down both times, from the first
  minute: 70% of the small pings and 96-98% of the big ones lost, and
  ssh failing 16 times in 19. It came back the moment discovery stopped.
  (The integration once saw 18 minutes of it with no trouble, so it isn't
  always this bad.)
- **Between bursts the Wi-Fi is as good as idle; during one it's mostly
  gone.** About 90% of the pings sent during a burst came back over
  100 ms or not at all, and next to none sent between bursts did. The 5 s
  bursts were sometimes bad only partway (the first run: 9% of pings slow
  in a burst's first second, 58% in its fifth, and a third of the bursts
  clean) and sometimes from end to end (the screen's, later). A ping sent
  in a burst waits until it ends, so shorter bursts mean shorter delays
  (1.5 s at most with 2-2.5 s bursts, 3.8 s with 5 s), but the share of
  slow pings follows the share of time in bursts.
- So **5 s on, 10 s off misses p95 < 100 ms**: 12-30% of pings slow, p95
  0.6-2.1 s. ssh did stay responsive (80 of 80, median 0.27 s, worst 5 s),
  and so would anything that tolerates a pause of a few seconds. Any
  15 s cycle costs about the same: 12-15% with 2-2.5 s bursts.
- For p95 under 100 ms the bursts can take only a few percent of the
  time, on top of the Wi-Fi's own losses, which were 0-0.7% in the
  afternoon and 1-3% in the evening. 2.5 s a minute added about 4%, which
  in the evening put p95 at 0.2-0.36 s.
- ssh probes every 15 s against a 15 s cycle land at the same point in
  it each time: in one 2.5 s run every probe hit a burst (median 2.35 s),
  in its repeat none did (0.27 s).

**Decision.** Two paces, so the user's 15 s holds while someone's pairing
and the Wi-Fi is left alone the rest of the time:
- 5 s on, 10 s off while someone's likely pairing: for 2 minutes after
  the screen opens, a pad connects, or a new pad is heard (the
  `--fast-for` window; each of those starts it again, and a pad
  connecting during a long rest cuts it short). A pad in pairing mode is
  found within about 15 s, and a 5 s inquiry runs both of its trains, so
  one burst finds any pad that's listening.
- Otherwise 1.5 s on, 58.5 s off: discovery 2.5% of the time, and still
  longer than a pad's inquiry scan interval (1.28 s). The screen opens by
  itself whenever the pads sleep, so most of the hours it's open nobody's
  at it. On the launcher's own screen that's 3.1-3.5% of pings slow, p95
  23-25 ms (16-18 ms with the screen closed just after), and ssh answering
  every time in 0.28 s (median).
- The cost: a player who comes to a screen that's been open more than 2
  minutes and puts a new pad in pairing mode, without waking a paired
  one first, waits up to a minute for a burst. And a 1.5 s inquiry only
  runs its first train, so a pad that scans the standard way (one
  frequency at a time, changing every 1.28 s) answers it about half the
  time: it may take a burst or two more. Untried with a real pad;
  HANDS_ON 8 asks for both times.
- Not tried: 5 GHz. On 2.4 GHz, Bluetooth and Wi-Fi share the band as
  well as the antenna; HANDS_ON 15 (Wi-Fi vs Ethernet, then 5 GHz) would
  show whether 5 GHz leaves the Wi-Fi alone during inquiry. The network
  is the user's to change.

**A pad with no input device.** couchmix-bt looks for a gamepad's input
device 12 s after it connects (and at start, for pads connected already):
a node in `/sys/class/input` whose `uniq` is its address (hid-nintendo
writes the MAC the pad reports, in capitals: the 8BitDo's `input29` and
its IMU's `input30` say `E4:17:D8:C5:97:08`), or whose HID device's
`HID_UNIQ` is (bluetoothd's, in lower case, for every HID pad). With
none, it calls `Device1.Disconnect` once and sends a `no_input` event
(`action: disconnect`, logged): the pad reconnects or sleeps, and either
way its driver probes it afresh the next time it connects. If it comes
back no better it's left alone (`action: backoff`), for a minute, then 2,
4, up to 16; an input device found starts that over. Not while it's being
paired or has a prompt open (a DualShock 4 paired by cable has no input
device until it's authorized), nor with `--read-only` or the fake backend.
- Why 12 s: on the Pi the failing probe gave up 9.2 s after BlueZ said
  Connected (15:41:26.07, then `probe with driver nintendo failed` at
  15:41:35.30); the good one at 15:44 took 1.1 s.
- Why couchmix-bt: it knows what's connected over Bluetooth, and the
  kernel's input nodes say whether a driver took the pad. couchmix-input
  lists only the pads SDL opens as game controllers, so a pad with an
  input device SDL has no mapping for would have been disconnected for
  nothing, and couchmix-bt would have needed back the link to
  couchmix-input that went with the background watch.
- Tests against dbusmock, with a made-up `/sys/class/input`: disconnected
  once and then backed off, again past the backoff with a longer one, and
  the count reset once it has an input device; pads with an input device
  (by `uniq` and by `HID_UNIQ`) and a keyboard left alone; a pad
  connected at start; no check for a pad that's gone before its time; none
  while a prompt is open; none with `--read-only`; and the sysfs lookup.
- Not tried with the real pad: it needs the probe to fail. HANDS_ON 8
  asks the user to tell me whether the 8BitDo reconnects by itself after
  a disconnect from the Pi, or turns off.

**Suites** (the sim, `m12-wifi`): couchmix-bt 67 (12 new: bursts, the two
paces, a pad cutting a long rest short, nonstop when both rests are 0,
and the no-input check); the bench's `pad_slots`, `pairing`, `multi_pair`
and `no_discovery` with both launchers, uinput: pass; `run.sh screens`:
pass; the Qt launcher's `test_launcher_ui` 41 and the stand-in's UI 55;
the soak's, sweep's and log reader's 85 (2 skipped). The rest didn't
change.

**On the Pi.** Deployed (`setup.sh`: the runner was up to date), all five
services restarted. With no pad connected the launcher opened its screen
by itself and its session reported the two paces (`burst`: 5, 10, 1.5,
58.5, 120; `fast`); couchmix-bt logged the pace changing to a burst every
60 s 120.1 s after the first. Escape closed it: no session, not
discovering. No `no_input` event: no pad connected all along (the 8BitDo
stayed asleep).
- Left running: this branch's head, deployed again after these docs, all
  five services active, the pairing screen closed with Escape (with no
  pad it opens by itself again once a pad comes and goes, or at the next
  restart), nothing discovering, the 8BitDo asleep and still paired.

### The review

Branch `m12-review`, off `m12-wifi`: the whole milestone read against its
decisions, and checked on the Pi without hands. Five fixes, each with
tests that fail without it.

**A silent pad brought up the pairing screen.** In the user's session
(15:44-15:50, `input.jsonl`), the 8BitDo sat connected and working in the
library with nothing scanning, and couchmix-input's watchdog called it
silent (no motion-sensor report for 0.5 s) ten times in six minutes. The
kernel logged dropped IMU reports, with gaps of up to 3.5 s. The
launchers counted a silent pad as not connected, so at 15:50:15 one gap
outlasted the 3 s grace and the screen opened over the pad, 1 ms before
it reported again. A silent pad now counts as connected; one that's
really gone the kernel drops within its link supervision timeout (20 s),
and the screen comes 3 s after. A game it's playing still pauses at
once: couchmix-input still tells the supervisor.

**couchmix-bt restarting left the screen with nothing scanning.** Found
on the Pi: in one of six restarts the session never came back. Stopping,
couchmix-bt ends the screen's session; the launcher asked again at once,
on the dying connection; the write found it gone, and the socket ran the
launcher's on_down from inside that send, before the launcher noted the
session it had just asked for. So it believed in a session nobody had,
and never asked the new couchmix-bt. The socket now runs on_down from the
event loop (`test_sockets`, which fails on the old one), the launchers
start afresh on every new connection, and couchmix-bt refuses new
sessions while it stops (it had been starting one in the dying process,
whose cleanup then failed on the closed bus). Two more of the same kind:
- A restarted couchmix-bt numbers sessions from 1 again, and the
  launchers' list of sessions they'd cancelled could hold its new
  session's id: that session's pads didn't show, and its end wasn't
  theirs, so nothing asked for another. An event naming a session is now
  theirs only once `pair_start`'s reply named it (couchmix-bt always
  replies before the session's first event), and the list is gone.
- A launcher restarted with the screen up over a paused game whose pad
  dropped never saw the pad go, so the screen stayed closed and nothing
  scanned. The supervisor's status names the game's pads in its slots: a
  game that had one, with none connected now, gets the screen back.

**Restart and Shut down's confirm opens on Cancel**, as decided; A was
yes. A presses the focused button, the d-pad moves it, B cancels; both
launchers, from Settings and the power menu.

**Discovery waits while a pad that just connected is set up.** With the
screen open whenever the pads sleep, waking the 8BitDo with the screen up
is the usual case, and a pad connecting cut the long rest short and
started a 5 s burst just as hid-nintendo probed it: the probe that failed
at 15:41 failed with discovery running. Now a pad connecting ends a burst
under way, and the next waits 5 s (`--settle`). Not tried with the real
pad: HANDS_ON 8.

**Checked and left as they are:**
- **Labels**, by what couchmix-input sees: a Switch Pro Controller or a
  pad in Switch mode (SDL's type 5, or vendor 057E: the 8BitDo was type
  5, 057E:2009, `layout: nintendo`), Joy-Cons (types 11-13), Xbox (1, 2,
  or 045E), PlayStation (3, 4, 7, or 054C), the rest generic. Nintendo
  swaps confirm and back, and x and y, so the hints' X names the button
  marked X; the others are positions, where the bottom button is A or ×.
  A single Joy-Con held sideways gets its right button as confirm, as the
  Switch does. An 8BitDo in D-input mode is generic, so its bottom button,
  marked B, confirms: that's the decision for generic pads. The keyboard
  is Enter and Escape; the hints follow the pad pressed last.
- **No hold opens the power menu**: only the power button (a press, so a
  held button's repeats do nothing) and a keyboard's power key, in both
  launchers; couchmix-input has no power action.
- **Nothing scans outside the screen**: couchmix-bt discovers only in a
  session, and the launchers start one only while the screen is up and
  cancel it when it closes, a game takes the front or the console powers
  off. The no-input check is couchmix-bt's only timer, and it never
  scans.
- **The no-input disconnect can't loop**: once per connection, at most
  one disconnect a minute for the same pad, doubling to 16. **Nor drop a
  working pad**: an input node matches by `uniq` or its HID device's
  `HID_UNIQ`, which BlueZ sets for every Bluetooth HID device (uhid on
  the Pi), and pads being paired or asking something are skipped. A
  driver whose good probe took over 12 s would be cut short; with the
  settle that's less likely.
- **Rumble and the cursor** are the runner's, unchanged since the
  integration (`d3707c5`): rumble is sent on a change and refreshed every
  500 ms, and stopped by the frame loop when the cart's request runs out,
  on a cooperative pause, by FF_GAIN under SIGSTOP, on quit, and by the
  kernel when a killed runner's file closes.

**Suites** (the sim, `m12-review`): launcher logic 258; couchmix-system
98 (1 skipped); couchmix-input 40 (3 skipped), and 40 with uinput; the
soak's, sweep's and log reader's 85 (2 skipped); library 278 (8 skipped);
scope and boot 21; the Qt launcher's headless UI, Settings, power and
`test_sockets` 59, end to end 12; the stand-in's UI 58, `test_osk` 46,
library 8; couchmix-bt 71; `run.sh screens` and `real`, `drive.py
systemd`: pass. The bench: without a pad 14 pass, 13 skipped; systemd 19
pass, 8 skipped; uinput 21 pass, `stale_input_sigstop` failing as before,
5 skipped; `pairing`, `multi_pair`, `no_discovery` and `pad_slots` with
the stand-in: pass. With couchmix-bt's fake backend and the default
bursts, a pad put in pairing mode at a random moment connected in
1.8-12.8 s in the fast pace (6 pads, the settle included) and in 34-60 s
in the slow one (3).

**On the Pi**, deployed (the runner unchanged), no hands: a uinput Xbox
360 pad and power button, nothing paired or forgotten, nothing confirmed.
The scripts are `~/couchmix/results/m12_review_pi.py` and
`m12_review_restarts.py`, their output beside them.
- The Wi-Fi with the screen open by itself, Mac to Pi, 7 minutes (as in
  "The Wi-Fi"): its first 2 minutes, 27% of pings slow, p95 0.64 s, ssh 9
  of 9; after, 3.2% slow, p95 24 ms, ssh 19 of 19 (median 0.3 s).
- Restarts with the screen open: before the fix, couchmix-bt 6 times, the
  session back in 0.7 s four times, in 10.7 s once, and once not at all;
  after it, 8 of 8 in 0.7 s, and the launcher 8 of 8 in 4.1 s. A tool
  ending the session after a restart that reused a cancelled session's
  id: the launcher saw it end and started another.
- Restarting the launcher over a game whose only pad dropped: the screen
  back over the paused game in 3.8 s, scanning; B to the Home menu, A
  resumed, nothing scanning in the game.
- The power button: the menu on Cancel; Restart's confirm on Cancel, and
  A cancelled it; Shut down's, moved to Shut down, and B cancelled it.
  Settings > Restart by pad: the confirm on Cancel, and A cancelled it.
- The cursor over the probe: 0 cursor pixels after launch and after Home
  and Resume.
- The pad dropping mid-game: paused in 0.05 s, the screen over it 3.09 s
  after. A minute in the library with the screen closed: no discovery.
- Starting the launcher 6 times in a minute tripped its unit's start
  limit once: its reboot fallback logged "would reboot" (dry run) at
  19:28:14, and I started it again.
- Left running: `a375021` (this branch's code; the docs came after), all
  five services active, the pairing screen open by itself with no pad
  connected and its session in bursts, the 8BitDo asleep and still
  paired.

### Left

- **The second hands-on session** (HANDS_ON.md): A and B on the 8BitDo,
  no power menu on a held Home, rumble for the whole hold (with a count of
  the kernel's rate-limiter warnings while the pairing screen is closed),
  the pairing screen opening by itself when the 8BitDo is off or forgotten
  and mid-game, pairing it from the sofa, a second pad from Controllers,
  the power button, waking, typing a URL, and items 5, 8, 9 and 11-15.
- The 8BitDo's player LEDs after the LED fix.
- From the sofa (HANDS_ON 8): how long the 8BitDo takes to be found in
  each of the bursts' paces, what it does when the Pi disconnects it,
  and waking it with the screen up, now that discovery waits while it's
  set up.
- The 8BitDo's stalls of up to 3.5 s on 2026-10-04 with nothing
  scanning: in a game each one over 0.5 s pauses it. Whether they come
  back in the second session, and why (the pad's power saving, or the
  2.4 GHz Wi-Fi), is open.
- The first 2 minutes after the screen opens or a pad connects cost
  about a quarter of the Wi-Fi's packets (5 s bursts every 15 s); that
  pace is the user's call.
- Whether 5 GHz Wi-Fi spares the network during inquiry (HANDS_ON 15);
  changing the network is the user's call.
