# Hands-on checks at the Pi

Things only a person at the Pi can do, collected from milestones 002-005,
auto-pairing and milestone 012. Do them with me in a session: I start the
recorders and switch settings, you press buttons and tell me what you see.
Times are rough.

The first session (2026-10-04) did items 1, 2, 3, 6, 7 and 10, and part
of 4; milestone 012 fixed what it found. The second session redoes 3, 6 and
7 on the fixes, tries the new pairing screen (2 and 8), and picks up 4, 5
and 9. Items 11-15 need more hardware.

The Pi is set up for all of this: the Qt launcher, couchmix-bt with the
pairing screen (milestone 012), and the 8BitDo paired, in Switch mode.
There's no background pairing any more: pads pair only on the pairing
screen, which opens by itself whenever no controller is connected.

## Second session, with just the 8BitDo (about 30 minutes)

3. **A and B:** in the library, on a game page and in a dialog, A (the
   right button) confirms and B (the bottom one) backs out. The hints at
   the bottom of the screen should name A and B the same way. In the probe
   game, buttons are still by position: the bottom button is the cart's A.
   While you're there: the 8BitDo's player LEDs should show player 1 (the
   first LED), not the third.
7. **Home and the power button:**
   - Hold Home for 3 s (how the 8BitDo turns off): it turns off, and no
     power menu opens. Wake it again with Home.
   - One short press of the Pi's power button: a menu with Restart, Shut
     down and Cancel, on Cancel. Cancel it. The Pi stays on.
   - Over a game: the power button pauses the game first, then the menu.
   - Settings > Restart: its confirm opens on Cancel, so A there cancels.
     Right moves to Restart; don't press A on it.
6. **Rumble:** in the probe game, hold A for 10 s: the pad should rumble
   the whole time, not buzz once and stop. Then hold it again and press
   Home: tell me how long it keeps buzzing. I count the kernel's
   `joycon_enforce_subcmd_rate` warnings while you hold (with the pairing
   screen closed, so nothing scans).
8. **No controller: the pairing screen opens by itself.** About 3 s after
   the last pad goes, it says "Press a button on a paired controller, or
   hold the pairing button on a new one."
   - In the library: turn the 8BitDo off (hold Home). The screen opens.
     Press Home to wake it: it connects, shows as player 1, and the screen
     stays until you press B (or Done).
   - Mid-game: start the probe, turn the 8BitDo off. The game pauses and
     the screen comes over it. Wake the pad, press B: the Home menu, where
     Resume carries on.
   - Forgotten: Controllers > **Forget Pro Controller**. With no pad, the
     screen opens by itself. From the sofa, hold the 8BitDo's pairing
     button: it should pair, connect and show as player 1 within about
     15 s. Tell me how long it took. The screen stays until you close it.
   - The screen now discovers in bursts, because nonstop discovery took
     the Wi-Fi down (MILESTONE_012, Results): 5 s every 15 s for 2
     minutes after it opens or a pad connects, then 1.5 s once a minute.
     So pair the 8BitDo once within 2 minutes of the screen opening, and
     once after it's been open a while with no pad: I want both times. I
     watch the Wi-Fi meanwhile.
   - Waking a paired 8BitDo while the screen is up is worth a few tries:
     once, it connected but its driver timed out setting it up. Discovery
     now stops when a pad connects and stays off for 5 s while it's set
     up. If it still happens, couchmix-bt disconnects it after 12 s. Tell
     me whether it then reconnects by itself, or turns off.
   - Leave the 8BitDo on and still in the library for a few minutes. On
     2026-10-04 its reports stalled for up to 3.5 s with nothing scanning,
     and the pairing screen came up over it; now it shouldn't.
2. **A second pad from Controllers:** Controllers > **Pair controllers**,
   then put a second pad in pairing mode (if there is one; otherwise the
   8BitDo again after forgetting it). Both should be listed with their
   player numbers, without leaving the screen. Close it with B.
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

If there's time, item 8 at boot: forget the 8BitDo, unplug everything,
reboot. The pairing screen should be up once the launcher appears; pair the
8BitDo from it.

## Done in the first session

1. **Scanning disturbs a connected pad:** it does (MILESTONE_012, finding
   5), so nothing scans outside the pairing screen now.
2. **Background pairing** (the "press A to keep it" pop-up): replaced by
   the pairing screen; see 2 and 8 above.
10. **The Qt launcher, Restart game, Browse library, the starting screen,
    the network question:** worked as intended (MILESTONE_012).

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
