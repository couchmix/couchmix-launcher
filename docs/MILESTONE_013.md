# Milestone 013: Silent pads and the 8BitDo's rumble

The second hands-on session (2026-10-04, evening) checked milestone 012 on
the real 8BitDo. Most of it works:
- A and B follow the labels;
- the LED shows player 1;
- holding Home turns the pad off with no power menu;
- the power button opens the power menu on Cancel;
- the pairing screen opens by itself, stays until closed, and paired the
  pad from the sofa 16 s after it opened.

It also found three problems.

## Findings

1. **A pad that connects during a fast discovery burst comes up silent.**
   BlueZ says Connected, and hid-nintendo sets the pad up (calibration,
   player LED, both input devices). Then the pad sends nothing at all: no
   buttons, and not even the motion sensor, which a live pad streams
   nonstop (about 220 reports a second). Holding Home didn't power it off.
   It stayed that way until the Pi disconnected it, and the next connect
   was fine.

   | When | Discovery at connect | Result |
   |---|---|---|
   | Morning, auto-pair (milestone 012's finding 7) | the watch's bursts | silent |
   | 30861: a fresh pairing on the screen | fast bursts (5 s / 15 s) | silent |
   | 30947: reconnect after off/on, screen open | fast bursts | silent |
   | 30270: reconnect, screen open for a while | slow bursts (1.5 s / 60 s) | alive |
   | 31087: reconnect after a Pi-side disconnect | slow, between bursts | alive |

   The working theory is that inquiry running while the pad pages in, or
   during hid-nintendo's setup, leaves it connected but not reporting.
   Milestone 012's 5 s settle after a connect doesn't prevent it.
2. **Rumble on the 8BitDo only pulses.** The runner's fix (a held rumble
   refreshed every 500 ms) still gives about one second. The same happens
   straight through evdev, with no runner or SDL:

   | Test | Felt |
   |---|---|
   | one FF_RUMBLE effect, 5 s long | nothing |
   | the same effect replayed every 50 ms | one jolt |
   | re-uploaded every 50 ms, strength alternating slightly | a jolt about once a second, "like a heartbeat" |

   So it's hid-nintendo with this pad, not Couchmix.
3. **The power button's press arrives twice,** 6 ms apart (two
   `power_button` records). The menu opens once.

## Tasks

1. **Silent pads,** in couchmix-bt and couchmix-input:
   - **No discovery around a connection.** Discovery stays off while any
     gamepad is connecting or being set up, and for a while after (start
     with 15 s). A burst that would start then waits.
   - **A backstop.** A gamepad that sends no reports at all (motion
     sensor included) in its first 5 s connected is disconnected once,
     logged, and backed off as milestone 012's no-input check is. It
     reconnects on its own or with a tap of Home.
   - **Find the root cause if possible.** btmon on the Pi during a connect
     in a burst and out of one (the HCI side: inquiry vs page, the
     connection's mode and the L2CAP channels), and hid-nintendo's setup.
     The pad's own presses need the user, so build so that the user's next
     session can confirm it in a minute.
2. **Rumble:**
   - Read hid-nintendo's rumble path in the Pi's kernel (6.18,
     `drivers/hid/hid-nintendo.c`): how it queues and sends rumble, and
     what makes it stop.
   - Measure over the air with btmon what the Pi actually sends to the pad
     (output reports 0x10 and 0x01 carry rumble) for each of the three
     tests above, and for the runner's path.
   - Then fix it where it belongs:
     - in the runner, if a send pattern keeps it steady;
     - in a kernel patch, as a recommendation for the user;
     - or by driving Switch pads' rumble through hidraw, as SDL's HIDAPI
       Switch driver does, only if that doesn't fight hid-nintendo.
   - Write down what's verified and what needs the user's hands.
3. **The power button:** one press, one menu, from wherever the second
   event comes.

## Success criteria

- The pad is never left connected and silent: the backstop catches it
  within about 5 s, logged.
- Discovery is never on while a gamepad connects (bt-events show it).
- The rumble path is understood, with over-the-air numbers. A fix gives
  steady rumble on the 8BitDo, to be felt in the next session, or there's
  a clear reason it can't.
- Everything that passed before still passes.

## Results

Branch `m13-fixes`: `m13-silent` (tasks 1 and 3) and `m13-rumble`
(task 2's Couchmix half) merged, and the runner at the fork's `couchmix`
`e046724`, which adds the hidraw rumble. Everything below ran on that
code. Not done yet: the third hands-on session (HANDS_ON.md), which feels
the rumble and pairs the 8BitDo a few times.

In short:
- couchmix-bt now disconnects a pad with a motion sensor that sends
  nothing in its first 5 s, once. A disconnect from the Pi brought the
  silent 8BitDo back on 2026-10-04; the backstop itself hasn't met the
  real pad yet.
- The logs say discovery didn't make the pad silent: all three silent
  connections were fresh pairings with discovery off. The hold around a
  connection is in anyway. The cause is still open.
- Rumble on the 8BitDo can't be steady through hid-nintendo on this link:
  its rate limiter holds every packet about 5 s. The runner now writes
  Switch pads' rumble to their hidraw node itself, every 50 ms. Checked
  on a fake Pro Controller through the real driver; not yet felt.
- The power button's second event is labwc passing the key on. Both
  launchers drop it.

### Integration

- The two branches merged with no conflicts.
- **The runner:** the fork's `couchmix` is now `e046724`: `d3707c5`
  plus `v4-switch-rumble` (`83008de`), merged cleanly, pushed as a
  fast-forward and pinned in `spike/sim/Dockerfile` and
  `spike/pi/setup.sh`. Its tests on the merge's build, in `couchmix-sim`:
  34 without `/dev`, `switch_rumble_test` among them, and 5 with uinput,
  `rumble_rate_test --switch` among them (a Pro Controller with no hidraw
  node falls back to SDL), all passing.
- The shared images were rebuilt at the pin: `couchmix-sim`,
  `couchmix-sim-systemd`, `m5-sim`, `m5-sim-systemd`,
  `couchmix-dev-base`, `couchmix-dev`.

### No discovery around a connection

The hold moved from the session to couchmix-bt's manager, and grew:
- A gamepad that BlueZ says is Connected or Paired ends a burst under way
  at once.
- No burst starts while its driver sets it up (no input device yet, up to
  `--input-wait`, 12 s), nor for `--settle` seconds after its input
  device appears: 15 s, or 5 s with the fake backend so the sims keep
  their timing.
- A pad couchmix-bt disconnected (below) holds discovery while it
  reconnects. Any other pad's hold ends when it disconnects (the review).
- A pairing screen that opens just after a pad connects waits too.
- bt-events logs each `hold` (its reason, the pad, and `discovering`:
  whether it cut a burst short), each that ends early (`unhold`) and each
  burst that's due but waits (`bursts_held`). `status` has a `hold`
  field.
- ServicesResolved can't gate it: on the Pi the 8BitDo's own reconnection
  read false the whole time it was connected.

BlueZ only says Connected once a pad has paged in, so a pad that pages in
during a burst still meets inquiry; the burst stops before its driver
starts. That's as close to the success criterion as BlueZ allows, and by
the logs below it isn't what made the pad silent.

### The silent-pad backstop

- A gamepad whose input devices include a motion-sensor node, and that
  sends nothing on any of its nodes in the 5 s (`--silent-wait`) after
  they appear, is disconnected once. It sends a `silent_pad` event and
  shares the `no_input` check's backoff (1 minute, doubling to 16).
- Every checked connection logs `pad_setup`: when its input device came,
  its first event, whether it has a sensor, and its nodes.
- **Why couchmix-bt:** it has the connection's timeline and the
  disconnect, and already finds a pad's nodes by address. Reading evdev
  read-only takes nothing from couchmix-input or the runner, since every
  reader gets every event. A message from couchmix-input would bring back
  the link milestone 012 removed, depend on couchmix-input running, and
  cover only the pads SDL maps.
- **A still pad isn't silent.** On the Pi's kernel, uhid DualShock 4 and
  DualSense pads (hid-playstation) sending unchanged reports gave about
  450 events a second on the motion-sensor node and none on the others.
  The real 8BitDo lying still streamed about 200 sensor reports a second
  (couchmix-input's logs from the evening).
- **Pads with no sensor node** (xpad, Xbox pads over Bluetooth, generic
  HID) get no such rule: a still one sends nothing, just like a dead one.
  Only the no-input check covers them.
- couchmix-input's `pad_reports` now says `sensor_reports: 0` for a
  sensor node that sent nothing, and `null` only when there's no sensor
  node; it also logs `sensor_nodes`. The silent 8BitDo had logged `null`,
  the same as a pad with no sensor.

### What made the pad silent, as far as the logs go

- **Discovery was off in all three silent cases:** 524.4 (the morning
  auto-pair), 30860.8 and 30947.5. All three were fresh pairings the Pi
  started (Pair, Trusted, Connect).
  - In the evening the session stopped discovery before Pair, and the
    first burst came 5 s after Connected. couchmix-input's `pad_reports`
    covered the 4.7 s before that burst: zero sensor reports.
  - In the morning the old background watch stopped discovery to pair
    too, and ran no bursts in its 30 s keep window.
  - So Finding 1's "discovery at connect" column describes the screen,
    not the radio when the pad connected.
- **Inquiry during a connection didn't cause it.** 30560.6 paged in
  during a 5 s burst (discovery stopped 1 ms after Connected) and came up
  fine, with 1064 sensor reports in 5 s. None of the day's 7
  reconnections the pad started (of those that got set up) was silent.
  Under the same radio conditions, 3 of 6 fresh pairings were fine
  (734.8, 1312.4, 1439.9) and 3 weren't.
- **The link was up; the pad just wasn't streaming.** hid-nintendo's
  setup succeeded every time, enabling the IMU and setting report mode
  0x30 included (a failure there fails the probe, and none did). In the
  morning case it logged "timeout waiting for input report" 120 times in
  30 s, once before each LED command couchmix-input sent, and every one
  of those commands was answered until the link dropped. The pad answered
  commands but sent no full reports. hid-nintendo ignores 0x3F
  (simple-mode) reports once it's set a pad up, so a pad left in simple
  mode would look exactly like this. Home not powering it off points at
  the pad's own state too.
- **A disconnect from the Pi cured it:** 31070.35 disconnected the
  30947 connection, and the pad reconnected at 31087.63 and worked. The
  backstop now does that by itself.
- Working guess, not verified: BlueZ's Connect right after Pair races the
  pad opening its own HID channels, or the pad resets its report mode
  while it stores the new bond.
- **The 8BitDo sleeps by dropping off the air:** at 32022, 887 s after
  its last press, its sensor stopped, and BlueZ dropped it 20.3 s later,
  at the supervision timeout.
- Not done: no btmon capture of a silent connection exists, and the
  Pi-side disconnect was not tried on purpose (the pad was in use for
  the rumble captures, then slept). The next session's pairing item takes
  the capture.

### Rumble

**hid-nintendo's rumble path**, read at the Pi's exact kernel (Raspberry
Pi `linux` `cff533aec2fa`, 6.18.50+rpt):
- An FF_RUMBLE effect goes through ff-memless, which never skips a
  repeat, to `joycon_set_rumble`. That queues the value (8 slots) and
  starts a worker, which sends the queue's oldest unsent entry as report
  0x10. So each new value goes out after a resend of the one before.
  Subcommands (report 0x01, the player LEDs among them) carry whatever
  value the queue is on.
- On each input report the driver resends if 50 ms have passed and a new
  value is queued, or a countdown is above 0. The countdown is 5 after any
  non-zero value, one less per resend. So a held effect gets 5 refreshes,
  about 0.3 s, then nothing, on any link.
- Every 0x10 and 0x01 waits in `joycon_enforce_subcmd_rate` until three
  input reports in a row have come 8-17 ms apart and 60 ms have passed
  since the last send. After 500 tries it logs "exceeded max attempts"
  and sends anyway.
- What stops it: the effect running out, a stop, erasing the effect, the
  file closing, FF_GAIN 0, a zero value, and the pad itself about 150 ms
  after its last packet.

**Over the air** (btmon, the real 8BitDo, nothing scanning): its 101
reports a second come four at a time every ~40 ms (median gap 2.5 ms). In
5,290 reports the limiter's condition was met zero times, so every rumble
packet waited out the 500 tries: at most one every ~4.96 s, each with an
"exceeded max attempts".

| Test | What reached the pad |
|---|---|
| one 5 s effect | the old, silent value 5.0 s after play; full strength about 10 s after |
| the effect replayed every 50 ms | silent at +5 s, then full at +10, +15, +20, +21 and +26 s; the queue kept feeding the pad for ~25 s after the test |
| re-uploaded every 50 ms, strength alternating | silent at +5 s, then full and slightly weaker in turn, every 4.96 s from +10 to +30 s |

All of them report 0x10 only. The evening's heartbeat about once a second
means the link was paced differently then; on this day it never passed.

**The pad,** by its own accelerometer (lying still it reads 20-35 per
window), written to through hidraw: one packet is a blip of 0.1-0.2 s; a
packet every 50 or 100 ms keeps it shaking hard without a break; every
150 ms, continuous but weaker; every 250 ms, pulses. It stops 0.15-0.2 s
after the last full packet. A 3 s stream at 50 ms didn't disturb its
input (still 101 reports a second).

**The fix,** in the runner (`v4-switch-rumble`):
- On Linux, for a pad hid-nintendo drives (vendor 057E, a product with
  rumble, driver `nintendo`), the runner finds its hidraw node through
  sysfs and writes report 0x10 itself: on every change, then every third
  frame (50 ms at 60 fps), never closer than 30 ms as SDL does, and one
  silent packet to stop.
- If it can't open the node it logs why and falls back to SDL. It applies
  only while SDL reads the pad through evdev, which is how the supervisor
  runs games (`SDL_JOYSTICK_HIDAPI=0`).
- A runner that's stopped or killed leaves the pad buzzing ~0.15 s at
  most.
- It doesn't fight hid-nintendo: the driver's queue stays idle, and
  rumble-only reports get no reply, so its subcommand handling isn't
  confused. An LED subcommand carries a silent value and can blank one
  50 ms slot.

In Couchmix:
- `spike/pi/setup.sh` gives the input group Nintendo pads' hidraw nodes
  (`63-couchmix-switch-hidraw.rules`). With it, an SDL program that
  doesn't set `SDL_JOYSTICK_HIDAPI=0` would take the 8BitDo with SDL's
  own Switch driver; the supervisor and couchmix-input set it.
- `spike/bench/fake_switch_pad.py`: a Pro Controller made of uhid that
  the real hid-nintendo binds to. Its input reports come in the 8BitDo's
  clumps or every 15 ms; it records what it's sent and shakes its
  accelerometer while it's rumbled.
- `spike/tests/switch_rumble_pi_test.py` checks a 3 s hold on the fake
  in both pacings; with `--real`, on the connected pad by its
  accelerometer.

| Path, on the fake pad on the Pi | Rumble packets for a 3 s hold |
|---|---|
| the kernel, clumped reports | 0 in 3.5 s |
| the kernel, even reports | 6-7 between 0.07 and 0.41 s, then a stale full one at 3.1 s |
| the runner, either pacing | 62 over 2.94 s (21 a second), longest gap 48 ms, full strength, silent 48 ms after the last |
| the runner without hidraw access (SDL) | gaps of up to 208 ms |

- **A kernel patch,** as a recommendation:
  `spike/pi/patches/hid-nintendo-held-rumble.patch`. The limiter waits at
  most 30 ms for evenly spaced reports, a held rumble keeps being
  refreshed (the countdown only limits silent packets), and the worker
  sends only the newest value. It applies cleanly and compiles against
  the Pi's headers; it hasn't been loaded.
- **Not done: the runner against the real 8BitDo.** The pad went silent
  at 21:02:42 and the link dropped 20 s later with no clean disconnect.
  That was 27 s after the last hidraw test and 14.8 minutes after its
  last button press, which fits its idle sleep, but the hidraw writes
  can't be ruled out. It was still off at 21:35.
- Still through the kernel: couchmix-input's `rumble` command (~5 s
  late), and each player-LED write, which waits ~5 s in the same limiter
  and holds the driver's output lock meanwhile.

### The power button

- One press, two records: the launcher reads the button's evdev node
  itself (`power.py`), and `pwr_button` has `ID_INPUT_KEY=1`, so libinput
  in labwc takes it for a keyboard and passes KEY_POWER on to the
  launcher as `Qt.Key_PowerOff`. logind isn't involved.
- Both launchers' `power_pressed(via)` now treats a press that comes the
  other way within 0.5 s, with no other press between, as the same press:
  it logs `power_button_echo` and drops it. Over a game that also means
  one `home` to the supervisor; before, the second was refused as
  harmless.
- Not done: a udev `LIBINPUT_IGNORE_DEVICE` rule for `pwr_button` would
  stop the second at its source, but it changes system config.

### Suites

All in the sim on the rebuilt images, or on the Mac. All passed but
`stale_input_sigstop`, as before, and one run of `launch_progress`.

| Suite | Where | Result |
|---|---|---|
| Launcher logic; couchmix-system; couchmix-input | the Mac's Python | 260; 98 (1 skipped); 41 (3 skipped) |
| couchmix-bt: the fake backend, the node lookup, the log | the Mac's Python | 7 (the other 75 need dbusmock) |
| couchmix-bt against python-dbusmock | `m13-cmbt-test` | 82 |
| The soak's, the sweep's and the log reader's tests | the Mac's Python | 85 (2 skipped) |
| Library; the scope and boot tests | `couchmix-sim`, no network; the systemd sim | 278 (8 skipped); 21 |
| Launcher headless UI, Settings, power and `test_sockets`; end to end | `m5-sim` | 59; 12 |
| couchmix-system; couchmix-input | `m5-sim` | 98; 41 (3 skipped) |
| couchmix-input with uinput | `couchmix-sim`, `/dev` | 41 |
| The stand-in's UI, `test_osk`, library | `couchmix-sim` | 58, 46, 8 |
| `launcher/sim/run.sh screens`, `real` | `m5-sim` | pass |
| The runner's tests | `couchmix-sim`, the merge's build | 34; 5 with `/dev` |
| The bench without a pad | `m5-sim` | 13 pass, `launch_progress` fails, 13 skipped; then 14 pass |
| The systemd bench; `drive.py systemd` | `m5-sim-systemd` | 19 pass, 8 skipped; pass |
| The uinput bench (Qt launcher) | `m5-sim`, `/dev` | 21 pass, `stale_input_sigstop` fails, 5 skipped (systemd) |
| The bench's `pairing`, `multi_pair`, `no_discovery`, `pad_slots` with the stand-in | `couchmix-sim`, `/dev` | pass |
| `couchmix-dev` (`dev/tests`) | the Mac, the dev image | 63 (4 skipped: they need a Pi) |

`launch_progress` failed the first no-pad run on one `slow_swap` before
the slow cart's freeze (the launcher logs one when a frame it draws under
the game stalls Qt). It passed in the systemd and uinput benches, alone
three times after, and in a second full no-pad run. Nothing here touches
its path.

### On the Pi

Deployed `fc8bdc1` (setup.sh rebuilt the runner at `e046724` and
installed the hidraw rule), all five services restarted. No hands: the
8BitDo stayed asleep, and nothing was paired, forgotten or disconnected.
The script is `~/couchmix/results/m13_int_pi.py`, its output
`m13-int-*` beside it.

- **Discovery held around a connection:** no real pad connected the whole
  time, so the Pi's bt-events have none to show: no `hold`, no
  `silent_pad`, no `no_input`. The pairing screen opened by itself after
  the restart and ran its bursts. With a second couchmix-bt on the fake
  backend, on its own socket and results (`m13-int-hold.json`), times
  from `pair_start`:
  - the session paired the fake's new pad: discovery stopped to pair it
    (2.0 s), its `hold` came at 3.0 s and `bursts_held` at 3.3 s, and
    the next burst at 8.0 s, when the hold ran out (5 s with the fake);
  - the bonded pad reconnecting 1 s into a burst, at 39.05 s: `hold`
    with `discovering: true`, and the burst off 1 ms later.
- **The silent-pad check**, couchmix-bt's own `listen()` against fake
  pads on the Pi's kernel (`m13-int-silent.json`): a Pro Controller through
  hid-nintendo with the 8BitDo's clumped reports, a DualShock 4 and a
  DualSense through hid-playstation.
  - Lying still for 3 minutes, each listened to every 10 s as a fresh
    connection would be: 19 times each, and every time an event came
    within 0.10-0.22 s. Never silent.
  - A fresh one of each that sent nothing after its setup, as the 8BitDo
    did: silent each time, with its motion-sensor node open.
  - The check runs once per connection, in the 5 s after its input
    devices appear; nothing watches a pad after that, so it can't fire
    on a pad that's been connected a while, still or not.
  - A uinput pad isn't a Bluetooth device, so couchmix-bt never looks at
    it. A Bluetooth pad with no motion-sensor node (an Xbox pad) gets its
    `pad_setup` logged and is never disconnected for silence.
- **The power button:** a uinput button named like the bench's, pressed
  3 times (`m13-int-power.json`): each press gave one `power_button`
  (from the button, 0.2-0.4 ms after it), one `power_button_echo`
  (labwc's key, 3.0-5.0 ms after) and one power menu. Escape on a uinput
  keyboard closed each; a screenshot after showed no menu.
- **The rumble test on the fake pad,** with the runner setup.sh built and
  without sudo, so through the udev rule's access
  (`m13-int-switch-rumble.txt`): both pacings pass. The runner logged
  "rumbles through /dev/hidraw0" and sent 62 packets over 2.94 s,
  longest gap 48 ms, the silent one 48 ms after; through the kernel, 0
  packets with clumped reports and 6 with even ones.
- **The bench** (`checks --pad uinput`): 25 pass, `stale_input_sigstop`
  fails as before, `pairing` and `multi_pair` skip (they need the fake
  backend).
- **The cart sweep** (`--pad uinput --sound pipewire`, by URL,
  `sweep-20261004-220745`): every v4 cart plays at 60 fps, first frame
  0.29-0.48 s, Home and Resume 19.2-23.6 ms; both ABI 3 carts refused
  with the sentence; 13 of the 17 made sound, as before.
- Left running: this branch's head, deployed again after these docs, all
  five services active, the pairing screen open by itself with no pad
  and its session in bursts, the 8BitDo asleep and still paired.

### The review

Branch `m13-review`, off `m13-fixes`: the milestone read against its
tasks, looking for ways each change could fail, and checked on the Pi
without hands. Three fixes, all to the hold, each with a test that fails
without it. The backstop, the power button and the runner's rumble needed
none; the runner is unchanged (`e046724`).

**Paired cut short the hold for a new pad's setup.** When the Pi pairs a
pad, BlueZ says Connected when the link comes up (the kernel's Device
Connected event) and Paired once the bond is made, in that order
(`src/adapter.c`, `connected_callback`, then `device_set_paired`). The
Connected hold is the one that covers the driver's setup (`--settle`
plus `--input-wait`, 27 s), but the Paired hold replaced it with 15 s
from the bond. So a slow Connect, or a slow or failing hid-nintendo
setup, could have had a burst start while the driver set up a pad just
paired: the very case the hold is for. The tests' mock paired the other
way round (Paired, then Connected), so they passed. A hold now never
shortens one already running for the same pad, except `set_up`, which
says the driver is done. `test_paired_after_connected_keeps_the_hold_for_its_setup`
pairs the way BlueZ does.

**A pad that left kept its hold.** A pairing that failed after the link
came up held the next burst for the full 27 s, and a pad turned off just
after its setup held it 15 s. In milestone 012 neither waited. Now a
pad's hold ends when it disconnects (logged `unhold`), unless couchmix-bt
disconnected it to make it come back, and when BlueZ removes it.
`test_a_pad_that_disconnects_holds_nothing`. On the Pi, with a second
couchmix-bt on the fake backend and 1 s rests
(`~/couchmix/results/m13_review_pi.py unhold`, `m13-review-unhold.json`):
the bonded pad woke 1 s into a burst, which stopped at once, and dropped
1 s later; the next burst started 0.01 s after the drop (it would have
waited about 4 s more). Woken again and left connected, the next burst
waited out the hold, 5.01 s.

**A restart held the screen for 15 s.** couchmix-bt checks the pads
already connected when it starts, or when bluetoothd comes back, and
their `set_up` held discovery 15 s although they were set up long
before. With the screen open, every deploy's restart cost it 15 s of
bursts. They're still checked, but hold nothing.
`test_pads_connected_at_start_hold_nothing`. Also added, and passing
before the fixes too: `test_the_screen_closing_during_a_hold`, where the
screen closes while a hold keeps its burst back. The session ends at
once with nothing scanning, and a new one waits out the hold.

**Checked and left as they are:**
- **No hold lasts forever.** Each ends at a set time: Connected's after
  27 s, by which the no-input check has disconnected a pad with no input
  device (unless a prompt for it is open); `set_up`, Paired and the
  reconnecting hold after 15 s. A hold only starts on a new change in
  BlueZ for that pad, and with the fix a pad that keeps dropping holds
  nothing between its connections. Many pads waking at once hold
  discovery until 15 s after the last one is set up.
- **The backstop and a working pad:**
  - The real 8BitDo starts streaming at once. Its good connections on
    2026-10-04 sent 978-1128 sensor reports in their first 5 s
    (couchmix-input's `pad_reports`). The 5 s only starts when its input
    devices appear, which hid-nintendo makes as the last step of its
    probe (`joycon_input_create`, after `joycon_init`).
  - Reads are non-blocking, and every pass reads before it checks the
    time, so a busy event loop delays the verdict but can't make a pad
    silent: its events wait in the node.
  - An LED write can't make a silent pad look alive. hid-nintendo keeps
    the matched reply to its own subcommand and makes no event from it,
    and it ignores 0x3F reports.
  - Nothing grabs a pad's event nodes (no EVIOCGRAB anywhere), so every
    reader gets every event.
  - A still pad and pads without a sensor node: as in the integration.
    It can't loop: one look per connection, and the backoff it shares
    with the no-input check.
- **No power press is lost.** A press counts as an echo only if it comes
  the other way, within 0.5 s, with nothing pressed between, and an echo
  clears what's remembered. If one way ever drops a press, the next
  press's other half may be taken for its echo, but that press's own
  half then counts.
- **The runner's rumble** (`e046724`):
  - It's sent on a change, then every third frame (40 ms at least, 50 ms
    at 60 fps). A silent packet ends it when the cart's request runs out
    or it stops it, on Home (the supervisor's default cooperative pause
    stops every rumble as the cart is suspended) and on quit. A killed or
    SIGSTOPped runner leaves the pad to stop by itself, 0.15-0.2 s after
    the last packet.
  - hid-nintendo's queue stays idle: the runner never hands such a pad an
    FF effect, and its SDL stop is a no-op because SDL never had the pad
    rumbling.
  - The writes go from hidraw straight to the link, not through
    hid-nintendo's output lock or rate limiter, and the pad doesn't reply
    to them. So they neither feed the limiter nor delay couchmix-input's
    LED writes.
  - The refresh counts frames, not time: a cart running at 20 fps would
    refresh every 150 ms (weaker, by the probe), and a stall over about
    150 ms is a gap in the rumble. Every cart in the sweep runs at 60.
  - Without access to the node, the runner falls back to SDL, which is
    `d3707c5`'s path: ~5 s late on the 8BitDo, and it fills
    hid-nintendo's queue. setup.sh's udev rule is what keeps it off.

**Suites,** for what the change can reach: couchmix-bt 86 against
dbusmock and 7 on the Mac (79 need dbusmock); the Qt launcher's headless
UI, Settings, power and `test_sockets` 59; the stand-in's UI 58;
`run.sh screens` and `real`: pass; the bench's `pairing`,
`multi_pair`, `no_discovery` and `pad_slots` with uinput pads, with the
stand-in and with the Qt launcher: pass.

**On the Pi,** deployed (the runner unchanged), no hands. The fake
backend's check above. Then couchmix-bt restarted with the screen open
by itself (`m13_review_pi.py restart`): the launcher's session was back
in 0.49 s and its bursts carried on. No pad was connected, so this shows
only that the restart still works; the test covers the hold.
Left running: this branch's head, all five services active, the pairing
screen open by itself with no pad and in bursts, the 8BitDo asleep and
still paired. Nothing was paired, forgotten or disconnected.

### Left

- **The third hands-on session** (HANDS_ON.md): feel the rumble (the
  runner has never driven the real 8BitDo), pair and wake the 8BitDo a
  few times with the screen in its fast bursts while btmon records, then
  the pad dropping mid-game, waking, out of range and typing a URL.
- **Why the 8BitDo came up silent.** The logs point away from discovery
  and at fresh pairings; the capture in the next session should say more.
  Until then the backstop disconnects a silent pad once, and the 15 s
  hold stays. It costs a second pad paired in the same visit about 10 s
  more than before (15 s after the first is set up, not 5 s after it
  connects).
- **The kernel patch** for hid-nintendo's rumble, a recommendation: the
  user's call. Without it couchmix-input's `rumble` command still comes
  ~5 s late on the 8BitDo, and each player-LED write waits ~5 s holding
  the driver's output lock.
- **The power button's second event at its source,** a udev rule that
  makes libinput ignore `pwr_button`: the user's call, as it changes
  system config. The launchers drop it meanwhile.
- `launch_progress` in the sim's no-pad bench failed once on a slow swap
  under software rendering, and passed on every rerun (Suites).
- **The backstop's disconnect and the reconnect after it.** A pad
  couchmix-bt disconnects holds discovery 15 s while it comes back. On
  2026-10-04 the 8BitDo came back 17 s after the Pi disconnected it, so
  it may page in during a burst. Whether it comes back by itself at all,
  or needs a tap of Home, is HANDS_ON 8.

## Checked by hand

With the user at the Pi, after the review (Couchmix `b2b1403`, runner
`e046724`), 2026-10-05.

- **Rumble:** steady for the whole 10 s hold in the probe, on the
  8BitDo. The runner logged `controller 0 rumbles through /dev/hidraw0`.
- **Pairing, with btmon recording** (`~/couchmix/results/m13-pair.btsnoop`
  on the Pi): four rounds of Forget, then the pairing screen, then the
  pairing button. All four paired and responded at once.
  - Each `pad_setup` shows the input devices 0.5 s after Connected and the
    first event 0.1 s after that.
  - No `silent_pad` and no `no_input`. Discovery was held around every
    connection, and never on at a connect.
- **Still open:** the silent pad of 2026-10-04 didn't happen in these
  four rounds, so its cause stays unknown. Yesterday it hit 3 of 6 fresh
  pairings, before the hold around connections existed. Either the hold
  prevents it, or four rounds weren't enough to catch it. The capture is
  kept in case it comes back. The backstop is there if it does.
