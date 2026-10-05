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
