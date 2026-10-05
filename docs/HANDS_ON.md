# Hands-on checks at the Pi

Done in the third check (2026-10-05): steady rumble on the 8BitDo (item
6), and four fresh pairings on the pairing screen, all responding (item 8,
with btmon). See MILESTONE_013.md, "Checked by hand".

Things only a person at the Pi can do, collected from milestones 002-005,
auto-pairing and milestones 012 and 013. Do them with me in a session: I
start the recorders and switch settings, you press buttons and tell me what
you see. Times are rough.

The first session (2026-10-04, afternoon) did items 1, 2 and 10, and the
first tries at 3, 6 and 7; milestone 012 fixed what it found. The second
(that evening) checked those fixes: 3 and 7 work, and the pairing screen
(8) opened by itself and paired the 8BitDo from the sofa. It found three
problems, which milestone 013 took on: the 8BitDo came up silent after a
pairing, rumble only pulsed (6), and one press of the power button was
logged twice. The third session feels the new rumble, pairs the 8BitDo a
few times, then picks up what's left of 8, and 4, 5 and 9. Items 11-15
need more hardware.

The Pi is set up for all of this: the Qt launcher, couchmix-bt with the
pairing screen, and the 8BitDo paired, in Switch mode. Pads pair only on
the pairing screen, which opens by itself whenever no controller is
connected. Since milestone 014 the launcher has its new design and model:
Home during a game shows the home screen with the game suspended (no Home
menu), and Controllers is a section of Settings (the gear, up from the
row).

## Milestone 014: a look at the new launcher (about 20 minutes)

From the sofa, with the 8BitDo. Tell me what looks or feels wrong; I
watch the logs.

1. **Reading it.** Light, then dark (Settings > Display > Appearance). Can
   you read the game names, the hints at the bottom right, the badges and
   the clock from where you sit? Does the focus ring show clearly on
   every screen? The words are drawn a weight heavier than the mockups'
   CSS says, so they look as heavy as in the screenshots you approved
   (Chrome on the Mac thickens text): too heavy, or right? It's one
   switch (`launcher/qml/Theme.qml`).
2. **Home.** Move along the row and back; up to the avatar and gear, down
   again. The row stops at each end. A on All games, then B.
3. **A plays.** A on an installed game starts it, with no page in
   between.
4. **Home during a game.** Home: the home screen, the game first and
   marked Suspended. A on it resumes; Home again does too. Home, then
   right and A on another game: "Close X and start Y?"; Cancel, then try
   Close and start once.
5. **Options (+ on the 8BitDo).** On the suspended game: only Close game
   and Game info; Close game, and its tile says Closing... until the game
   has saved and closed. On another game: Game info, Uninstall and Remove
   (cancel both). Is + where you expect it?
6. **Game info.** Does it say enough? It leaves out facts the game doesn't
   have, where the old page said "Not provided".
7. **All games.** Scroll down a few rows and back: two whole rows show,
   as in the mockup, and nothing of the next. Is it plain there's more?
   A game that isn't installed says "Not installed" on home but
   "Download" here, and "Can't be played" is "Can't play": the long words
   don't fit the smaller tiles. Fine, or other words?
8. **Settings.** Each section; Sound's volume with left and right; Power's
   Restart asks with the focus on Cancel (cancel it).
9. **Pairing.** Settings > Controllers > Pair a controller: does the
   screen look right? Done closes it.
10. **The pad dropping mid-game.** Start the probe, turn the 8BitDo off:
    the game is suspended and the pairing screen comes over it after a few
    seconds. Wake the pad, B: home, the game suspended; A resumes.

## Third session, with just the 8BitDo (about 30 minutes)

6. **Rumble** (first, while the pad is fresh: the runner's new rumble has
   never run on the real pad). Close the pairing screen, so nothing scans.
   - Put the pad down still on a table. I run
     `tests/switch_rumble_pi_test.py --real`: it should shake for about
     3 s with no still stretch (I read its accelerometer).
   - In the probe game, hold A for 10 s. It should buzz steadily at full
     strength the whole time, and stop within about 0.2 s of letting go.
   - Hold A again and press Home: it should stop at once.
   - I check that the game's log says `rumbles through /dev/hidrawN`,
     that the kernel logged no new "exceeded max attempts", and that the
     pad stays connected through a long rumble and after it.
8. **Pairing and waking with the screen scanning fast** (about 10
   minutes). I start a Bluetooth capture (btmon) first.
   - Settings > Controllers, A on the Pro Controller, **Forget**. The
     pairing screen opens by itself. Hold the 8BitDo's pairing button.
     Once it shows as
     connected, press a button: tell me whether the screen reacts. Do this
     3 or 4 times (forget, pair, press).
   - Then turn it off (hold Home) and wake it (Home) 3 or 4 times, each
     within 2 minutes of the last connect, so the screen is in its fast
     bursts. Press a button after each connect.
   - Each time, it should answer within a few seconds of showing as
     connected. If it comes up silent, the Pi now disconnects it about
     5 s after its setup: tell me whether it then comes back by itself, or
     needs a tap of Home, or turns off.
   - I read bt-events afterwards: whether discovery was off at each
     connect, which connections came up silent, and whether the backstop
     had to act. For a silent one, the capture should show who opened the
     pad's HID channels, what it answered when told to stream full
     reports, and what a press sends.
   - Then leave it on and still in the library for 5 minutes: nothing
     should happen (no pairing screen, no disconnect).
8. **The pad dropping mid-game:** start the probe, turn the 8BitDo off.
   The game pauses and the pairing screen comes over it. Wake the pad,
   press B: home, the game suspended, and A on it carries on.
4. **Waking:** let the pad sleep (or turn it off), then press Home, in the
   library and during a game. Tell me roughly when you pressed, and I time
   the reconnect from the logs. I'll run it twice, once with faster
   reconnects switched on.
5. **Out of range:**
   - Start the probe game.
   - Hold a direction, put the pad in a metal tin (or a switched-off
     microwave), and close it.
   - The game should pause within about a second. The pairing screen
     comes over it once the Pi gives up on the link (up to about 20 s),
     3 s after that. Take the pad out; it should come back in its slot.
9. **Typing a URL:** time how long it takes to type
   `https://raw.githubusercontent.com/wasmcart/wasmcart/v0.31.0/test/fixtures/savecart.wasc`
   on the on-screen keyboard with the pad, using the shortcut keys. This
   decides whether the MVP needs a phone or QR-code way to add games.

If there's time:
- **2. A second pad from Controllers:** Settings > Controllers > **Pair
  a controller**, then put a second pad in pairing mode, if there is one.
  Both should be listed with their player numbers, without leaving the
  screen. Close it with B.
- **8 at boot:** forget the 8BitDo, unplug everything, reboot. The pairing
  screen should be up once the launcher appears; pair the 8BitDo from it.
- **8 after a while:** pair the 8BitDo once the screen has been open more
  than 2 minutes with no pad (the slow bursts, 1.5 s once a minute), and
  tell me how long it took.

## Done already

1. **Scanning disturbs a connected pad** (first session): it does
   (MILESTONE_012, finding 5), so nothing scans outside the pairing
   screen.
2. **Background pairing** (the "press A to keep it" pop-up): replaced by
   the pairing screen.
3. **A and B** (second session): on the 8BitDo, A and B follow the labels,
   and its LEDs show player 1.
7. **Home and the power button** (second session): holding Home turns the
   8BitDo off with no power menu, and the power button opens the power
   menu on Cancel. Its press was logged twice; milestone 013 drops the
   second.
8. **The pairing screen** (second session): it opens by itself, stays
   until closed, and paired the 8BitDo from the sofa 16 s after it
   opened.
10. **The Qt launcher, Restart game, Browse library, the starting screen,
    the network question** (first session): worked as intended
    (MILESTONE_012).

## Needs more hardware

11. **A DualSense or DualShock 4:**
    - pair it on the pairing screen;
    - check the bottom button (×) confirms and the hints say × and ○;
    - check rumble;
    - check its touchpad doesn't move a mouse pointer;
    - for a DualShock 4, plug it in by cable: a "Let it connect?" prompt
      should appear.
12. **A wired USB pad:**
    - it works;
    - player numbers follow plug-in order;
    - the 8BitDo plugged in by cable mid-game keeps its player number.
13. **Latency, Bluetooth vs cable:**
    - Film at 240 fps with the 8BitDo on Bluetooth, then the same pad on a
      cable.
    - Press A about 30 times each, with the screen and the pad in frame (the
      probe flashes on a press).
14. **Four pads at once** (borrowed is fine), all paired in one visit to
    the pairing screen. I record each pad's report rate, with all of them
    connected.
15. **Wi-Fi vs Ethernet:**
    - With an Ethernet cable plugged in, I repeat item 1's recording with
      Wi-Fi off, then on 5 GHz, then on 2.4 GHz.
    - The radio is shared between Wi-Fi and Bluetooth.
