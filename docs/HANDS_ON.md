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

The look at milestone 014's launcher was done on 2026-10-05: light and
dark "look fantastic", the type weight is right, and the session's ten
findings are MILESTONE_015.md, which changed them.

## Milestone 018: the fixes, Wi-Fi and the first-time setup (about 25 minutes)

From the sofa, with the 8BitDo. Nothing below changes the console for
good unless you choose it: the network ends where it was (or re-joined
with your own password), and the setup is undone at its step 3.

1. **Player order.** Settings > Controllers > Change player order. With
   the 8BitDo alone: no Done until it has pressed A; then Done comes,
   focused, and A presses it. With a second pad (if one's around): Done
   waits for both. B leaves at any time. Does that read right?
2. **Re-pairing the 8BitDo.** Start a game and put the 8BitDo into pairing
   mode mid-game, as on 10-06 (hold its pairing button). The game pauses,
   the pairing screen comes, and the pad pairs fresh in one go: the Pi
   drops its old pairing first. No Pairing... / Didn't pair loop. Then
   Close the game. If it fails, tell me the time.
3. **The test screen.** Settings > Controllers > the 8BitDo > Test.
   - Tap B: it lights up like any button, and you stay.
   - Hold B: a ring fills round the B under the pad, and at 2 s you're
     back on the pad's row.
   - Pull ZL: the left motor (the stronger, lower one); ZR: the right.
     The 8BitDo's triggers are on or off, so it's full strength or
     nothing; on a pad with analogue triggers it follows the pull. Does
     ZL light ZL on screen (not ZR)?
   - No Rumble button any more.
4. **Edit profile.** Up to the top bar, over to the avatar (Profile), A,
   then Edit profile in the left column: Name, Avatar and Delete profile,
   one under the other (Delete profile only with two profiles or more and
   no game suspended). A on Delete profile asks first, on Cancel. B leaves.
5. **The Network screen.** Settings > Network: Azule, Connected, its
   signal; under it Azule-guest and whatever else is around, strongest
   first, a lock on the secured ones.
6. **A wrong password falls back.** On Azule-guest (or any network you
   know isn't yours to join), A, type a wrong password (8 characters at
   least; the hints say which button is Shift, and the Show key shows
   what you typed), Join. It says Connecting..., then, as soon as the
   password fails, "Couldn't join Azule-guest" over "That password didn't
   work. Going back to Azule...", and "Back on Azule." once it is. The Pi
   leaves Azule while it tries and goes back to it by itself. On 10-06
   Azule's router refused the Pi for about two minutes after the wrong
   password; if it does again, the line says "Still trying to get back
   on Azule..." and the Pi keeps at it until it's back. It must never say
   Azule didn't come back. B leaves at any time, and a toast says "Back
   on Azule." when it is (left before the password failed, a toast says
   so at 20 s if it's still going back). Don't rejoin Azule by hand this
   time. ssh works again after. How long did it take, and did the
   sentences read right?
7. **Rejoin Azule, typing its password.** A on Azule (the network in use)
   > Enter password: type the real password and Join. "Connected to
   Azule". The Pi keeps the Imager's connection too (two saved for
   Azule, the new one in use; Forget would take both). A typo instead is
   step 6 again: back on Azule as it was. Neither log keeps which buttons
   you pressed on the keyboard, only how many, so the password can't be
   read back from them.
8. **The first-time setup, by its hidden command.** I run it over ssh:
   `cd ~/couchmix-system && python3 -m couchmix_system --send
   '{"cmd": "setup", "run": true}'`. Then, with "Step N of 4" at the top:
   1. the pairing screen, the 8BitDo listed: A is Next;
   2. Wi-Fi is skipped (the Pi is online);
   3. Who's playing: the profile playing, its name and avatar as they
      are, the keyboard's last key reading Next. Press + (Start) to keep
      them, so the console ends as it was;
   4. "Does this look right?": Keep. Choose another opens the TV modes;
      B gets out of it without changing anything.
   It ends on home, and doesn't come back after a restart.
9. **The TV off and on.** On 10-06 the launcher came back zoomed (only the
   top-left quarter on the TV) after the TV was turned on with the
   console's screen off: the TV comes back at its own 4K and the console
   sets 1080p again a moment later. Two ways, each with the TV's own
   power button:
   - Leave the pad until the screen goes off (Settings > Display >
     Screen off after: 5 minutes, then back to 15), turn the TV off and
     on, then press A: home at its normal size.
   - Start a game, turn the TV off and on, then Home: home at its normal
     size, and still after Resume and Home once more.
   If it's ever zoomed, tell me the time.

## Milestone 017: profiles (about 10 minutes)

From the sofa, with the 8BitDo. The console has one profile, Player 1
(your saves and playtime from before). Afterwards keep the second profile
or delete it, as you like.

1. **One profile looks as before.** Home is as it was, but the avatar is the
   illustration for Player 1. Up to the top bar, over to the avatar, A: the
   Profile page has Player 1 (ticked) and a + for Add profile, and Edit
   profile, Linked accounts and Change profile in the left column. B goes
   back to the top bar.
2. **Make a second profile.** The + on the Profile page opens Add
   profile: type a name with the pad (Y is Shift; a name starts with a
   capital by itself), go up to Choose avatar and pick one, then Done
   (or + on the pad). It switches to the new profile at once: home is in
   the library's order, nothing played.
3. **Play the same game as both.** As the new profile, start Planetoid,
   play a little, Home, Close game. On the Profile page, A on Player 1:
   Planetoid carries on from your old save, and Game info's playtime is
   your old one. Back as the new profile, it starts from its own save.
4. **Switch with a game suspended.** Start a game, Home, then A on the
   other profile on the Profile page: "Close Planetoid and switch to
   ...?" asks first. Cancel keeps the game.
5. **Who's playing.** Restart the console (Settings > Power): with two
   profiles, "Who's playing?" comes up, the last one focused, and one A
   carries on. It also comes up when the screen wakes from off.
6. **Edit and delete.** Edit profile in the left column: change the name
   or avatar. Delete profile is the row under Avatar and asks "Delete X
   and X's saves?", starting on Cancel.

## Milestone 016: dim and wake, and the test screen (about 10 minutes)

From the sofa, with the 8BitDo. I set a short timer first (Screen off
after 1 minute, dimming at 20 s) and put it back to 15 minutes after.

1. **Dim and wake.** Leave the pad alone on home: at 20 s the screen fades
   to about 30%. Press right: the screen comes back and the focus doesn't
   move. Press right again: now it moves. Is 30% right, and is the fade
   (0.8 s) too slow or too quick?
2. **Off and wake.** Leave it again: at 1 minute it goes black and the TV
   says no signal (and, given a while, sleeps). Press A: the TV comes back
   on home, as it was, and nothing starts. How long does the TV take, and
   does it matter that the second A (pressed into a still-dark TV) would
   act?
3. **A sleeping pad.** Let the 8BitDo fall asleep while the screen is
   dark, then press a button: the pad reconnects, and that alone wakes
   the screen (no second press needed).
4. **Home on a suspended game.** Start the probe, Home, let the screen dim,
   press Home: the screen wakes and the game stays suspended. Home again
   resumes it.
5. **The test screen.** Settings > Controllers, A on the 8BitDo: Test and
   Forget; A on Test. Press every button, both sticks (and click them),
   both triggers: each lights where it is on the pad (Nintendo labels: A
   is the right button). Home and + do nothing. Tapping B lights it too;
   holding it for 2 s leaves (milestone 018's item 3 has the B hold and
   the triggers' rumble).
6. **Cancel a slow start.** I put the bench's slow cart in the dev carts;
   A on it, then B on "Starting...": back on home, no message.

## Milestone 015: the session's changes (about 10 minutes)

From the sofa, with the 8BitDo, the TV's sound up a little. I watch the
logs.

1. **The tick.** Settings > Sound, A on Volume, then left and right a step
   at a time: a short tick at each step, louder as it goes up. Then hold
   left for a second: the ticks don't pile up (one every 0.12 s at most).
   Too loud, too quiet, or the wrong sound?
2. **Player order.** Settings > Controllers > Change player order. Press A
   on the 8BitDo: it's Player 1, its LED stays on the first light. With a
   second pad, press A on that one first: it becomes Player 1 and the
   8BitDo Player 2, and each pad's LED changes as you press (the 8BitDo's
   can take a few seconds: hid-nintendo holds each LED command in the
   rate limiter milestone 013 found). B or Done ends it. Start a game:
   the players are in the new order.
3. **A pad into pairing mode mid-game.** Start the probe, then hold the
   8BitDo's pairing button. The game pauses at once, and the pairing
   screen comes over it about 5 s later (it took about 15 s before).
   Before you press anything, I read the pad's link supervision timeout
   (`hcitool lst`: 5000 ms, where it was 20000). Let the pad pair again
   on the screen, B: home, the game suspended; A resumes.
4. **While you're there:** the dialogs (Delete on a game's Options, it
   starts on Cancel; left and A would delete), the TV mode row and its
   picker (Settings > Display), All games' next row peeking in, and the
   game tile shrinking when the gear has the focus. Anything off?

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
   `https://raw.githubusercontent.com/example/couchmix-carts/v0.31.0/fixtures/savecart.cmx`
   (the length of a real one; it needn't be there)
   on the on-screen keyboard with the pad, using the shortcut keys. LAN
   Drop (milestone 024) adds games from a phone by QR code now, so this
   only says how usable the keyboard is.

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
- **16. Text from the sofa:** read Home, Library and Settings from where
  you sit, including the library's status badges (21 px) and a pad's
  battery line on Controllers (26 px). Tell me anything you have to lean
  in for.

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
