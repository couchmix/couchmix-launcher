# Milestone 002: Controller spike

Prove that a household can pair Bluetooth controllers to the Pi 5, and get
them back after they sleep or drop, with no keyboard, and that the launcher
and the game agree on who is player 1. This is the last of the [MVP](mvp.md)'s
"build first" risks; [milestone 001](MILESTONE_001.md) covered the other two.
Spike code is throwaway; the output is measurements and decisions.

## Known going in

Milestone 001 tested less of the controller stack than it seems. Its
automated checks used a uinput copy of a wired Xbox 360 pad, which has no
rumble, LEDs or battery and never disconnects. The hands-on session only tried
Home and Resume with one real pad. Planning this milestone turned up:

- **The runner breaks every pad after the first.** Its `wc_pad_t` is 14 bytes
  (`uint8_t _pad`), but the ABI says 16 (`_pad[3]`), so carts read pads 1-3 at
  the wrong offsets. Upstream fixed it only inside the ABI v4 change, which
  moved to a 20-byte struct, so there's no v3 fix to cherry-pick.
- **The runner opens every pad present at launch twice**: once in its startup
  loop and again from the `CONTROLLERDEVICEADDED` events SDL queues for the
  same pads. One pad fills slots 0 and 1, two pads fill all four, and a third
  is ignored. A disconnect frees one slot and leaves a ghost that still reads
  connected. Every Pi runner log with a pad attached shows it. Upstream has
  the same bug.
- **The runner has no rumble.** `wc_host_set_rumble_backend` is never called,
  so `wc_pad_rumble` does nothing. Milestone 001's "rumble stops" check proved
  nothing.
- **The launcher and the game disagree on which button is A** for the 8BitDo.
  By default, SDL's built-in mapping for Switch-layout pads follows the
  printed labels, so the launcher treats the right button as A. The runner
  loads SDL_GameControllerDB, a community mapping file that follows position,
  so the game treats the bottom button as A. wasmcart's input docs say
  position (the W3C standard gamepad).
- **Nobody owns player numbers.** The runner fills slots first-free in the
  order SDL enumerates pads at startup, not connection order. The launcher
  numbers nothing. The kernel lights each pad's player LEDs from its own
  lowest-free number, separate for each driver. A reconnected pad comes back
  as a new HID device with a new SDL instance ID, often on its old `eventN`,
  so nothing carries over and the node path can't serve as identity.
- **SDL reads pads through evdev only because it can't open `/dev/hidraw*`.**
  If anything gave the user access, for example installing `steam-devices`,
  SDL would switch to its HIDAPI drivers, which talk to the pad directly. Then
  the launcher and the runner would each send the pad their own init, LED and
  rumble commands.
- **Pairing needs an agent**, the D-Bus object that answers BlueZ's pairing
  requests. Pairing a pad from the Pi works without one, since pads ask for no
  PIN ("Just Works"). But the Pi only keeps the pairing keys (the bond) while
  an agent is registered or `Pairable` is on. The adapter boots with neither,
  and then Pair can report `Paired` but not `Bonded`, and the pad can't
  reconnect after it drops. A test on the Pi today would pass only because
  something turned `Pairable` on after boot.
- **Only the pad can reconnect.** Pads like the 8BitDo reconnect by paging
  the Pi (sending it connection requests); BlueZ never pages them. The Pi
  listens for pages every 1.28 s by default, or every 160 ms with
  `FastConnectable` on.
- **A pad that goes out of range looks connected for a while.** The kernel
  ignores BlueZ's `LinkSupervisionTimeout` (how long a silent link lasts before
  it's dropped), so the radio's default applies: 20 s by the Bluetooth spec.
  Until then the game holds the pad's last input.
- **Discovery without a filter is slow to find a pad.** It idles 5 s between
  cycles and spends only about 5 s of every 15 looking for classic (non-LE)
  devices like these pads. Any discovery filter removes the idle gap.
- **The 8BitDo seems to sleep after about 15 minutes idle.** Its one
  disconnect in the launcher logs came 914 s after the last logged button
  press. If that holds, mid-game disconnects will be routine.
- **The TV's HDMI-CEC input is a keyboard device**, and the runner ORs the
  keyboard into pad 0, so remote presses would drive player 1. Whether the TV
  sends any is untested: it only sends remote keys to a device that has
  claimed a CEC address, and nothing on the Pi has.

## Design under test

- **Input stays on evdev and the kernel drivers.** The launcher and the
  runner both set `SDL_JOYSTICK_HIDAPI=0`, so a permissions change can't
  switch them to HIDAPI. That gives up SDL's HIDAPI-only features: battery
  level, player LEDs and Joy-Con combining.
- **A Bluetooth manager** runs as a `couchmix-bt` user service, in Python with
  dbus-fast. It registers a NoInputNoOutput agent (no PIN entry), makes it the
  default with `RequestDefaultAgent`, and keeps it for its whole life. The
  adapter stays pairable but not connectable or discoverable; bonded pads can
  still connect, because the Pi accepts pages from devices it knows. The
  launcher drives the manager through the supervisor socket.
  - **Pair:** set a discovery filter (`Transport=bredr`, or `auto` for LE
    pads, plus an RSSI floor), start discovery and take the first device with
    `Icon=input-gaming`. Then stop discovery, Pair, check `Bonded`, set
    `Trusted` and Connect, retrying Connect a few times. Batocera, a
    retro-gaming Linux distro, does much the same, without the filter or the
    `Bonded` check.
  - **Re-pair:** a pad the Pi still holds a bond for (reset, or paired to a
    Switch since) fails Pair with `AlreadyExists`. Remove the old bond first,
    then pair when discovery finds it again.
  - **Forget:** `RemoveDevice`. The pad isn't told, so it needs pairing mode
    before it can come back. The other way round, a pad that sends a virtual
    cable unplug makes BlueZ drop its bond. The manager treats a pad whose
    `Paired` turns false on its own as forgotten.
  - **Prompts:** the agent passes authorization requests to the launcher as a
    yes/no prompt. They come from a re-pair under
    `JustWorksRepairing=confirm`, or from a DualShock 4 plugged in by cable.
    BlueZ never sets `Trusted` on a cable-paired DS4, so the manager does,
    or every later connection asks again.
- **The launcher owns player slots.**
  - **Key:** a slot is keyed by the controller's address, read from its input
    node's `uniq` and lowercased, or by the USB port path for a wired pad
    without one. `hid-nintendo` sets `uniq` to the pad's MAC over USB too, so
    plugging in a cable could keep the slot.
  - **Order:** slots go in connection order.
  - **Handover:** at launch the supervisor hands the table to the runner in
    the `COUCHMIX_PAD_SLOTS` environment variable. The runner then owns it
    until the game exits and reports every change on the heartbeat fd. The
    supervisor keeps the current table, so a restarted launcher gets it back.
  - **Sticky slots:** they last the whole game. A pad that drops keeps its
    slot, with `connected` 0, and gets it back when it returns. A new pad
    takes the lowest slot no other pad holds, connected or not. Slots reset
    when the player goes back to the library.
  - **1-player carts:** every pad drives slot 0, so a sleeping player 1
    doesn't lock everyone out. `players` defaults to 1 in the spec, so this
    also merges pads for a multiplayer cart that doesn't declare it. The
    runner parses `players` today but never reads it.
  - **Finding a pad's address in the runner:** get its event node from
    `SDL_JoystickPathForIndex`, then its `uniq` from sysfs (or
    `EVIOCGUNIQ`). pygame doesn't expose the path, so the stand-in launcher
    uses ctypes or python-evdev.
  - **LEDs:** the launcher writes each pad's player LEDs from its slot, over
    the kernel's numbering. The LED files are named after the HID device,
    which changes on every reconnect, so it finds them from the pad's current
    input node each time.
- **One controller mapping, by position.**
  - Both processes load the same mapping file the same way, Linux lines only.
    The runner's `SDL_GameControllerAddMapping` loop takes every platform's
    lines today.
  - Both set `SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0` before SDL starts. That
    flips SDL's built-in Nintendo-layout mappings to position, for pads the
    file doesn't list.

  The bottom face button confirms everywhere, matching the cart ABI.
- **Getting the first controller paired.** With no paired pad and no
  keyboard, nothing can open the pairing screen. Candidates to try, of which
  the milestone picks one or two:
  - **A wired USB pad**, or the Bluetooth pad itself on its charging cable, if
    it can go into pairing mode while plugged in.
  - **The Pi 5's power button.** The launcher takes it over with a logind
    `handle-power-key` inhibitor, so one press opens pairing. If the launcher
    dies, the inhibitor goes with it and a press shuts down as normal. A long
    press is a hardware power-off, so it can't be the trigger. Polkit grants
    the inhibitor to processes in a local session; whether a user service
    counts is untested.
  - **A pairing window at boot** whenever no paired pad connects in time.
  - **The TV remote over CEC**, if the TV forwards it.
  - **A DualShock 4 plugged in by cable.** BlueZ pairs it once the agent
    approves.

## Setup

- The milestone 001 Pi, on Ethernet except where a task says otherwise.
- Controllers:
  - The 8BitDo Ultimate 2C (Switch mode, `hid-nintendo`).
  - A pad from another driver family: a DualSense or DualShock 4
    (`hid-playstation`).
  - A wired USB pad.
  - Enough Bluetooth pads for four at once, borrowed if need be. Prefer
    Switch and PlayStation pads: they report continuously even when nobody
    touches them, so one person can measure four at once.
  - An Xbox Wireless (Bluetooth LE) pad, if one is around.
- Another host to pair a pad to between tests: the Mac, a phone or a Switch.
- A phone that films at 240 fps.
- `spike/pi/setup.sh` additions:
  - `python3-dbus-fast`, `iperf3`, and a venv with `hid-tools` for the fake
    pads.
  - udev rules giving the user `/dev/uhid`, the player LED files and the PWR
    LED, all root-only today.
  - A script to switch the settings under test between runs:
    `FastConnectable` and `JustWorksRepairing` in `main.conf`, `UserspaceHID`
    in `input.conf`. bluetoothd reads them only at start, and restarting it
    drops every pad.

## Spike components

- **Runner fixes** on the couchmix branch:
  - The 16-byte `wc_pad_t` with a static assert.
  - Opening each pad once.
  - The slot table, with slot changes on the heartbeat fd.
  - The 1-player rule.
  - An SDL rumble backend that stops on suspend and quit.
  - The shared mapping.
  - A switch to stop the keyboard driving pad 0.

  The pad fixes go first and land together: fixing the struct alone turns
  pad 1's garbage into a phantom player 2 that copies player 1.
- **couchmix-bt:** the manager above, behind a small interface with a fake
  backend for the Mac and the sim.
- **Supervisor:**
  - Relay pairing commands and prompts between the launcher and couchmix-bt.
  - Pass `COUCHMIX_PAD_SLOTS` and `SDL_JOYSTICK_HIDAPI=0` to the runner.
  - Keep the slot table from the runner's reports.
  - Under a SIGSTOP pause, set each pad's `FF_GAIN` to 0 so rumble stops, and
    restore it on resume. A stopped runner can't stop its own rumble.
- **Stand-in launcher:**
  - A pairing screen and prompts.
  - A controller list: connected, battery, slot, forget.
  - The slot table and LEDs.
  - A Home fallback for pads without Home: hold Start for 2 s.
  - A latency screen that flashes white on a press.

  SDL's evdev backend reports no battery, so the launcher reads it from sysfs
  under the pad's HID device. `hid-nintendo` gives only a level (critical,
  low, normal, high, full), not a percentage.
- **Probe cart:**
  - Log each slot's `connected` changes and draw the slot number.
  - Rumble a pad while its A is held.
  - Pack it twice, with `players` 4 and 1. Today it declares none, so under
    the 1-player rule every pad would land on slot 0.
- **Bench:**
  - A reader that logs evdev timestamps for every pad node. The 8BitDo's
    motion-sensor node (its name ends in `(IMU)`) reports about every 9 ms
    even when nobody touches the pad, so report gaps can be measured
    hands-off. Each report arrives there as three events back to back, so it
    groups them, and it uses evdev times, not the driver's made-up
    `MSC_TIMESTAMP`.
  - One clock. The launcher and the supervisor log `CLOCK_MONOTONIC`; evdev
    and btmon default to wall-clock time. The reader switches its nodes to
    monotonic (`EVIOCSCLOCKID`) and logs the offset to btmon's clock once.
  - A `btmon -w` capture during every hands-on test.
  - A helper that lights the Pi's PWR LED on a button press, for the camera.
- **Fakes**, so most of this runs without radios:
  - python-dbusmock's `bluez5` template in the Docker sim, for the pairing
    screens. It needs:
    - devices that appear during discovery, with gamepad class;
    - `Bonded`;
    - injected errors;
    - agent calls, which it never makes.

    dbusmock's `AddMethod` and `UpdateProperties` cover most of this without
    forking the template.
  - uhid pads on the Pi for slot and reconnect tests: fake HID devices that
    the real kernel drivers bind to. uinput, which milestone 001 used, can't
    set `uniq`; uhid can.
    - Start from hid-tools' DualShock 4 and DualSense Bluetooth devices,
      which the kernel's own HID tests use.
    - A fake that goes silent without disconnecting stands in for a pad out
      of range.
    - Build a `hid-nintendo` fake from a btmon capture of the 8BitDo only if
      a test needs it; it has to answer the driver's setup requests.

## Tasks

1. **Fix the runner's pad bugs.** Add a two-pad check to the automated suite:
   distinct input per slot, the right `connected` flags, and one slot per
   pad.
2. **Pair the 8BitDo from the launcher using only a second, already-paired
   pad.**
   - Film each pairing and time it from the pad's pairing button to the pad
     working in the launcher.
   - Note how long the pad stays in pairing mode.
   - Log the RSSI of everything discovery finds, from the sofa and from the
     next room.
   - Then forget it, reboot, pair it again, and turn the pad off and on. It
     must come back `Bonded` and reconnect.
   - Then pair with no working pad at all, through each first-pad candidate.
     Keep CEC off on the TV except for the CEC candidate.
3. **Forget a pad and pair it again.** Then pair a pad to another host and
   bring it back while the Pi still holds its old bond. Do this with
   `JustWorksRepairing` set to `never`, `confirm` and `always`. Repeat with
   that pad as the only one, so the old bond has to be cleared with no other
   pad to drive the launcher.
4. **Reconnects.**
   - Let a pad sleep, then wake it with Home, in the library and mid-game.
     Check whether the waking press reaches the launcher. Measure the time
     from the press to input in the game on video (press Home, then hold A
     until the probe shows it), with `FastConnectable` off and on.
   - Time the 8BitDo's idle sleep with only the sticks moving, and check in
     btmon that it disconnects cleanly, so the game sees it go at once.
   - Tape a direction down and shut the pad in a metal tin or a switched-off
     microwave; the 8BitDo and PlayStation pads have built-in batteries.
     Measure how long until the launcher and the game see it removed, how
     long the direction stays held in the game, and whether the pad comes
     back on its own when taken out.
   - For each link, check whether the Pi is central or peripheral and read
     the supervision timeout (`hcitool con`, `hcitool lst`).
   - If removal takes over 3 s, try both fixes and repeat the tin test:
     - a 2 s supervision timeout set after each connect by a small root
       helper (it only works on links where the Pi is central);
     - a runner watchdog that releases a pad's input after about 0.5 s with
       no reports.

     Check that neither drops a pad in a 10-minute idle run.
5. **Player slots.** Run each case and compare the slot the launcher shows,
   the slot the game sees and the pad's LEDs:
   - Bluetooth then wired, and wired then Bluetooth.
   - Player 1 sleeps, a new pad joins, player 1 wakes.
   - Player 2 drops and returns mid-game.
   - Player 2's pad dies for good in a 2-player cart and a spare joins. As
     designed, the spare lands in slot 3, which the cart ignores.
   - A pad returns after another device has taken its old event node.
   - A cable plugged into the Bluetooth 8BitDo mid-game: which driver it gets,
     whether `uniq` is still its MAC, and whether it keeps its slot.
   - Pads connecting and dropping while the Godot cart loads, when the table
     passes from the launcher to the runner.
   - The launcher killed and restarted mid-game.
   - A fifth pad.
   - A 1-player cart with player 1 asleep.
   - The TV remote's arrows in a game, with the keyboard switch on and off.
6. **Rumble on the 8BitDo and the PlayStation pad.**
   - Measure start and stop latency. `hid-nintendo` sends at most one output
     packet per 60 ms over Bluetooth, and can stall for seconds after
     connect.
   - Check that rumble stops on Home, quit, force quit and SIGKILL, with Home
     under both cooperative pause and SIGSTOP.
7. **Face buttons.** Press every face button on each pad and check the
   launcher and the game agree.
8. **Latency.** Film button press to screen change at 240 fps, the 8BitDo
   over Bluetooth against the same pad on a cable, 30 presses each. Then log
   report gaps with the bench under each of these:
   - Wi-Fi off.
   - 5 GHz under iperf3 load, with the Mac as server.
   - 2.4 GHz under load, forced with nmcli.
   - Discovery running.
   - `FastConnectable` on.
   - The Godot cart running.
   - `UserspaceHID=false`, so the kernel handles HID instead of BlueZ.

   Unplug Ethernet for the Wi-Fi load runs, or iperf3 goes over it. In each
   btmon capture, look for `Mode Change` events: sniff mode, a low-power mode
   only the pad asks for. Also check the pad's per-report counter, to tell
   reports lost on air from reports late on the Pi. If the 8BitDo asks for
   sniff, try an adapter name starting with "Nintendo"; Switch pads reportedly
   check for it.
9. **Four Bluetooth pads and one wired at once.**
   - Measure each pad's report interval against its interval measured alone
     first.
   - Note the Pi's role on each link. If it's the peripheral on some, it
     splits its radio time across several networks (a scatternet), a likely
     cause of lag and dropouts.
   - Watch bluetoothd's CPU.
   - Check whether rumble on one pad delays the others.
10. **Per model.**
    - Check that each pad has Home, or that the hold-Start fallback works.
    - Check what battery it reports.
    - Check that its input `uniq` matches the address BlueZ pairs and forgets
      it by.
    - Check whether the DualSense's touchpad moves a mouse pointer under
      labwc. If it does, add a udev rule so libinput ignores it.

## Questions to answer

- **Pairing:** how long from pairing mode to usable in the launcher? Does
  discovery hurt pads that are already connected? Can the RSSI floor tell
  the sofa from the next room?
- **First pad:** which path works for someone with no keyboard and no paired
  pad?
- **Reconnect:** how long from pressing Home on a sleeping pad to playing?
  How long until an out-of-range pad is noticed? Does getting that under 3 s
  need a shorter supervision timeout, or a watchdog that drops a pad whose
  reports stop?
- **Slots:** do the launcher and the game always agree? Do the pads' LEDs
  match, and how long do they take to change? What happens when a pad is
  gone for good mid-game?
- **Latency:** what does Bluetooth cost over wired? Where do the 52-72 ms gaps
  already seen in the 8BitDo's reports (against a 9 ms average) come from: the
  radio, the pad's sniff mode, Wi-Fi sharing the antenna, or bluetoothd?
- **Capacity:** how many pads can the Pi's Bluetooth chip (a CYW43455) hold at
  full report rate?
- **Models:** which common pads work, which lack Home, and what breaks?

## Success criteria

The targets are first guesses. Adjust them after the first measurements, and
say so in the results.

- 10 of 10 pairings with no keyboard or SSH, including the first pad. Each
  pad still reconnects after a reboot. Pairing mode to usable p90 under 15 s.
- A forgotten pad, and one paired to another host since, pairs again from the
  launcher 5 of 5, including when it's the only pad.
- 20 of 20 wakes reconnect. Home press to input in the game p90 under 3 s.
- An out-of-range pad's input is released, or the game is paused, within 3 s,
  and the pad gets its slot back when it returns.
- The launcher and the game agree on every slot in every case in task 5.
- Rumble stops within 0.5 s of Home, quit or a kill.
- Bluetooth adds at most 10 ms median over wired, press to photon. No report
  gap over 100 ms in 10 idle minutes on Ethernet or 5 GHz.
- With four Bluetooth pads, each pad's median report interval is within 10%
  of its value alone.

## Out of scope

- The real launcher and its stack. Whatever it is, it must expose a pad's
  device path or address. pygame doesn't.
- Bluetooth LE pads, beyond a smoke test with an Xbox pad if one turns up.
- Combining two Joy-Cons into one pad, which needs joycond or HIDAPI. Without
  them each Joy-Con is its own pad, and the left one has no Home.
- Reordering slots, remapping, vibration strength, a button test screen.
- DualShock 3 over Bluetooth: it doesn't bond, and BlueZ rejects unbonded HID.
  It works wired.
- Moving the runner to ABI v4.

## Deliverables

- Spike code in `spike/`, and the runner fixes on the couchmix branch. Send
  the double-open fix upstream.
- A results section in this doc with the measurements and answers above.
- Decisions that feed the architecture doc:
  - The Bluetooth manager's design and the adapter settings.
  - How the first controller gets paired.
  - Slot ownership, how long a slot is held, and the 1-player rule.
  - Whether pad LEDs show slots.
  - Evdev or HIDAPI, and button labels or positions.
  - Whether to recommend Ethernet or 5 GHz Wi-Fi.
  - How to handle a pad lost mid-game: pause, release input, or both.

## Results

Status: **the automated half is done; the hands-on half is waiting for a
person with controllers.** Everything below ran overnight on 2026-10-02/03
with nobody at the Pi, in the Docker sim and on the Pi itself. Real
Bluetooth pads were stood in for by uhid devices (`spike/bench/fake_pads.py`,
built on hid-tools) that the real `hid-playstation` driver binds to: they
come up with the pad's MAC as `uniq`, player LEDs, a battery and force
feedback, and can go silent the way a pad out of range does. Nothing was
paired: the 8BitDo was asleep the whole time and is still bonded.

### What changed

The runner is now the couchmix branch at `d05c8f1`. Each fix is its own
branch on the fork, based on the same pre-v4 upstream as the rest, and fork
CI passes on all five targets:

| Branch | What |
|---|---|
| `v3-pad-struct` | `wc_pad_t` is 16 bytes, with a static assert and a field-offset test |
| `open-pads-once` | a pad present at launch takes one slot, not two; `test/pad_hotplug_test.py` |
| `sdl-rumble` | the player has a rumble backend at all; `test/rumble_sdl_test.py` |
| `controller-db-platform` | only this platform's 695 mappings load, not all 2182 |
| couchmix commit | sticky player slots (`src/pad_slots.h`), slot reports on the heartbeat fd, one-player carts hear every pad, a switch to keep the keyboard off pad 0, rumble stops on suspend |

In the spike:

- **Supervisor:** gives games `COUCHMIX_PAD_SLOTS`, `SDL_JOYSTICK_HIDAPI=0`
  and `SDL_GAMECONTROLLER_USE_BUTTON_LABELS=0`. It keeps the slot table and
  broadcasts it, mutes force feedback under a SIGSTOP pause, and pauses the
  game when a pad in a slot drops.
- **Launcher:**
  - keys pads the way the runner does and numbers them in connection order;
  - lists controllers with battery and lights pad LEDs by slot;
  - watches streaming pads for silence;
  - opens Home from a 2 s Start hold on pads without a Home button;
  - has a Controllers screen for pairing, forgetting and BlueZ prompts;
  - opens pairing from the power button, or by itself on a first boot with
    no controller.
- **couchmix-bt** (`spike/bt/`): the Bluetooth manager from the design. It
  has 40 tests against python-dbusmock, a fake backend for the sim and the
  Mac, and a review pass that fixed eight bugs, mostly around cancelling.
- **Bench and tests:**
  - `pad_slots` and `pairing` checks;
  - `pad_reports.py` for report cadence;
  - `fake_pads.py`;
  - Pi tests for rumble, pad loss and the harder slot cases.
- **setup.sh:** `python3-dbus-fast`, hid-tools in a venv, and udev rules for
  uhid, pad LEDs, and pad touchpads (below).

### Checks

| Check | Where | Result |
|---|---|---|
| Milestone 001 suite, new runner | sim and Pi | Pass, except stale input under SIGSTOP, as before. Home p95 39 ms in both pause modes on the Pi. |
| `pad_slots`: launcher numbering into the game, a pad leaving keeps its slot, a new pad skips it, the old one returns, numbering carries back to the library | sim and Pi | Pass |
| `pairing`: power button opens pairing, a pad is paired, a DualShock 4 cable prompt answered with A, a pad forgotten from the menu | sim (fake backend) | Pass |
| Pairing on the real adapter: power button, BR/EDR discovery, the only device found (a neighbour's, not a gamepad) ignored, B cancels | Pi | Pass. Discovery started 10 ms after the press; the 8BitDo stayed bonded. |
| Runner: struct layout, one slot per pad, hotplug, mappings, rumble reaches a pad | Docker | Pass |
| Seeded and sticky slots, one-player merge, L lines (`tests/pad_slots_test.py`) | Docker | Pass |
| Launcher killed mid-game keeps the numbering; a pad joining during the Godot cart's 9 s load gets its own slot; Start held 2 s opens Home on a pad without one, a tap doesn't | Pi, fake pads | Pass |

**Rumble** through `hid-playstation`, from A pressed or released (or the
event) to the motors' output report:

| Case | Start | Stop |
|---|---|---|
| A released | 8 ms | 7 ms |
| Home, cooperative pause | 12 ms | 61 ms |
| Home, SIGSTOP (supervisor sets `FF_GAIN` to 0) | 17 ms | 43 ms |
| Quit | 13 ms | 12 ms |
| SIGKILL | 5 ms | 5 ms |

**A pad lost mid-game:** a fake pad that stops reporting while holding a
button pauses the game in 516 ms; a removed pad in 89 ms. Ten seconds of
untouched play with two streaming pads gave no false alarm.

### Findings

- **The runner had four bugs that made multiplayer impossible.** These were
  the 14-byte pad struct, the double open, no rumble, and every platform's
  mappings. Only pad 0 ever worked, and a second pad fell off the end. Since
  milestone 001 never had a second pad, nothing showed it.
- **SDL picks a PlayStation pad's mapping by its HID version.**
  `hid-playstation` reports version `| 0x8000`; a real pad over Bluetooth
  is `0x0100`, and SDL maps `0x8100` with A on the bottom button. The fakes
  first came up at version 0, which SDL maps with an older layout where the
  bottom button is X. That was the fake's fault (fixed in `fake_pads.py`),
  but it's a reminder that one wrong digit in a GUID swaps buttons.
- **labwc turns PlayStation touchpads into a mouse.** `hid-playstation` gives
  each touchpad its own input device, and labwc opened both fakes'
  touchpads as pointers, which would put a cursor over the game and send it
  clicks. A udev rule (`LIBINPUT_IGNORE_DEVICE`) fixes it.
- **Pad LEDs are root-only and renamed on every reconnect.** A udev rule
  opens them to the input group, and the launcher finds them through the
  pad's current input node. LEDs now follow Couchmix's slots:
  - DualSense: the PS5 patterns;
  - DualShock 4: the PS4 lightbar colours;
  - Switch pads: one LED per player.
- **Silence is a much faster out-of-range signal than the kernel.** Switch
  and PlayStation pads stream from their motion sensor even when untouched,
  so 0.5 s without a report means the pad is gone. That's 40 times sooner
  than a 20 s supervision timeout, with no root and no radio settings. Pads
  that only report on change (Xbox) still wait for the kernel.
- **Scanning input devices costs about 80 ms on the Pi.** The first rumble
  mute under SIGSTOP ran before the Home menu and put Home at 96 ms. It now
  runs after.
- **The power-key inhibitor works from a user service** with no polkit
  prompt, and lives exactly as long as the launcher.
- **In Docker, SDL never hears about new pads**: it enumerates through
  libudev, but no udevd is running. The tests set
  `SDL_JOYSTICK_DISABLE_UDEV=1` there.
- **An open BlueZ prompt holds up every other pad's connection**, since
  BlueZ authorizes one at a time. couchmix-bt answers within 15 s.

### Tasks

| Task | Status |
|---|---|
| 1. Runner pad bugs, two-pad check | Done |
| 2. Pair from the launcher | Built and checked against the fake backend and the real adapter's discovery; pairing a real pad needs hands |
| 3. Forget, re-pair, `JustWorksRepairing` | Built (re-pair after `AlreadyExists` is in couchmix-bt, tested against dbusmock); real pads need hands |
| 4. Reconnects | Silence pause done; wake timing, `FastConnectable`, idle sleep, supervision timeout need hands |
| 5. Player slots | Done for every case that doesn't need a cable in a real 8BitDo |
| 6. Rumble | Done for `hid-playstation`; the 8BitDo (`hid-nintendo`, rate-limited output) needs hands |
| 7. Face buttons | PlayStation pads agree in launcher and game. For the 8BitDo both now use positional mappings (the DB line and SDL's built-in with labels off are both `a:b0`), not yet pressed by hand. |
| 8. Latency | Tools ready (`pad_reports.py`, the probe, the PWR LED); needs hands |
| 9. Four pads | Needs hands and pads |
| 10. Per model | Touchpads fixed, battery shown for PlayStation pads; real models need hands |

### Still to do by hand

On the Pi, with the services running and Ethernet plugged in:

1. Wake the 8BitDo (Home), then check the face buttons on the probe.
   **A** should be the bottom button in the library and in the game.
2. Library → **Controllers** → **Forget** the 8BitDo, then **Pair a
   controller** and hold its pairing button. Time it. Then reboot, let it
   sleep, wake it, and check it reconnects.
3. Unplug every controller, reboot, wait 20 s: pairing should open by
   itself. Press the power button once: pairing should open, and the Pi
   should stay on.
4. Hold A in the probe (it rumbles), then press Home. Note how long the
   8BitDo keeps buzzing.
5. Take the 8BitDo out of range mid-game: the game should pause within a
   second.
6. With a DualSense or DualShock 4: repeat 1, 2 and 4, plug the DS4 in by
   cable (a prompt should appear), and check its touchpad doesn't move a
   pointer.
7. Latency and four-pad runs (tasks 8 and 9) when there are pads to spare.

### Decisions so far

- **Input:** evdev and the kernel drivers, HIDAPI off, button positions not
  labels. The bottom face button is A everywhere.
- **Player slots:**
  - In the library the launcher numbers pads in connection order and the
    supervisor keeps the table.
  - The runner owns the slots during a game, sticky and seeded from that
    table, and reports every change.
  - Holds on pads that left are dropped back in the library.
  - A one-player cart (including one that declares nothing) hears every pad
    on slot 0.
- **LEDs:** show the slot, the way the pad's own console would.
- **A pad lost mid-game:** pause, like a console. Silence catches streaming
  pads in half a second; removal catches the rest.
- **Bluetooth:** couchmix-bt as specified, talking to the launcher directly
  rather than through the supervisor, which has no part in pairing. Pairable
  stays on, Connectable and Discoverable stay off, BR/EDR discovery by
  default.
- **The first controller:** the power button opens pairing while the launcher
  runs, and a first boot with nothing paired opens it by itself. A wired pad
  works without either.
- **The keyboard:** kept off pad 0 on the Pi (`--keyboard-pad` to allow it),
  since the only keyboard there is the TV remote.
- **PlayStation touchpads:** ignored by libinput.
