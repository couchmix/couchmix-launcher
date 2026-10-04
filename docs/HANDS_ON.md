# Hands-on checks at the Pi

Things only a person at the Pi can do, collected from milestones 002-005 and
auto-pairing. Do them with me in a session: I start the recorders and switch
settings, you press buttons and tell me what you see. Times are rough.

The Pi is set up for all of this: the Qt launcher (milestone 005) is
running, the 8BitDo is paired, and background pairing is on.

## With just the 8BitDo (about 25 minutes)

1. **Does background pairing disturb a connected pad?** Wake the 8BitDo with
   Home and leave it on the table, untouched, for 2 minutes. I record its
   report timing with scanning on, then off. Scanning shares the radio with
   connected pads, and this decides whether it can stay on in the library.
2. **Does the console notice a pad in pairing mode?**
   - Controllers > **Forget Pro Controller**, then hold the 8BitDo's pairing
     button.
   - A pop-up should say "New controller: Pro Controller. Press A on it to
     keep it" within about 15 s. Tell me how long it took, then press A on
     the 8BitDo.
   - Second round: forget it again and pair it, but don't press A. It should
     be dropped after 30 s and not pop up again for 10 minutes.
3. **Face buttons:** in the library and in the probe game, A should be the
   bottom button.
4. **Waking:** let the pad sleep (or turn it off), then press Home, in the
   library and during a game. Tell me roughly when you pressed, and I time
   the reconnect from the logs. I'll run it twice, once with faster
   reconnects switched on.
5. **Out of range:**
   - Start the probe game.
   - Hold a direction, put the pad in a metal tin (or a switched-off
     microwave), and close it.
   - The game should pause within about a second. Take the pad out; it
     should come back in its slot.
6. **Rumble:**
   - In the probe game, hold A: the pad rumbles.
   - Press Home while holding it. Tell me how long it keeps buzzing.
   - The 8BitDo's driver delays rumble packets, so this one is a real
     question.
7. **Power button:** one short press in the library should open pairing, and
   the Pi should stay on.
8. **First boot with no controller:**
   - Forget the 8BitDo, unplug everything, and reboot.
   - About 20 s after the launcher appears, pairing should open by itself.
   - Pair the 8BitDo from there.
9. **Typing a URL:** time how long it takes to type
   `https://raw.githubusercontent.com/wasmcart/wasmcart/v0.31.0/test/fixtures/savecart.wasc`
   on the on-screen keyboard with the pad, using the shortcut keys. This
   decides whether the MVP needs a phone or QR-code way to add games.
10. **The Qt launcher:** it's now the default. Browse the library and a game
    page, play a game, open Home over it, and pair through it. Tell me what
    feels wrong. (The old stand-in is one command away if needed.) Then
    milestone 007's additions:
    - **Restart game** from the Home menu: the game should come back where
      its last save left it, without the library flashing.
    - **Browse library** from the Home menu: the paused game's tile is
      first, marked Paused. Open another game and press Play: it should ask
      before quitting the paused one.
    - **The starting screen:** play apitest, the slowest of the v4 games to
      start. It still starts in under a second in the sim (the Godot
      platformer this used to be took 9 s on the Pi, but it's ABI v3), so
      "Starting..." may barely show. Is it clear if it does, and does
      anything flash when the game appears?
    - **The network question:** play a game that asks for the network (I'll
      put one in the library). Is "Allow" or "Not now" clear from the sofa?

## Needs more hardware

11. **A DualSense or DualShock 4:**
    - pair it (automatically and from the menu);
    - check A is the bottom button;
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
14. **Four pads at once** (borrowed is fine). I record each pad's report
    rate, with all of them connected.
15. **Wi-Fi vs Ethernet:**
    - With an Ethernet cable plugged in, I repeat item 1's recording with
      Wi-Fi off, then on 5 GHz, then on 2.4 GHz.
    - The radio is shared between Wi-Fi and Bluetooth.
