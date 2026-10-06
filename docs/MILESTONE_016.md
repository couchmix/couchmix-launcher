# Milestone 016: Living-room polish

Four things a household notices in the first week. Each follows milestone
014's rules: simple and unsurprising, only where consoles have it, in the
approved design.

## Changes

1. **The screen dims, then sleeps, when nobody's using it.**
   - After 5 minutes with no press, in the launcher only (never over a game
     that's playing), the screen dims to about 30%.
   - After 15 minutes it goes black: the output is turned off through
     wlroots' output power management, so the TV can show "no signal" and
     sleep.
   - Any press on any pad, the power button or a keyboard wakes it. The
     waking press does nothing else, so nothing gets selected by accident.
   - A suspended game counts as idle. Downloads keep going while it's dark.
   - Settings > Display gets one row, "Screen off after": 5, 15 or 30
     minutes, 1 hour, or Never. Default 15 min. Dimming always comes a third
     of the way in, with a floor of 2 minutes.
   - Recorded in the logs, so the soak and bench can see it.
2. **Cancel a slow launch.** On the starting screen ("Starting X..."), B
   cancels: the supervisor stops the launch (as Close game does), and the
   launcher goes back to where it was. The hint shows "B Cancel". It
   doesn't count toward the failure block.
3. **Playtime.**
   - The supervisor adds up each game's time in front: running, not paused
     or suspended. It's kept in the game's record, written through the
     store's writer thread.
   - Game info shows "Played 3 h 20 min" and "Last played yesterday" (or a
     date), and nothing for a game never played.
   - Nothing on the home tiles.
4. **Test a controller.**
   - In Settings > Controllers, A on a pad's row offers **Test** beside
     Forget.
   - The test screen shows the pad's buttons, sticks and triggers live, in
     the design's flat style, plus a rumble button.
   - B leaves, and only B: every other press is shown, not acted on.
   - Uses couchmix-input's existing pad stream.

Also from milestone 015's review: an order set by "Change player order"
while a game is suspended survives a couchmix-input restart (persisted with
the sticky slots).

## Tasks

- Each change with tests: logic, headless UI and the supervisor suite.
- Screenshots in both modes.
- On the Pi:
  - dimming and sleep on a shortened timer, with grim and `wlr-randr`
    showing the output off and back;
  - the bench;
  - milestone 014's performance numbers. Idle dimming must cost nothing:
    no frames while dimmed, beyond the one dim transition.
- A short hands-on later: the dim and wake from the sofa, and the test
  screen with the 8BitDo.

## Success criteria

- The screen dims and sleeps on time, wakes on any press, and the waking
  press does nothing else.
- B on the starting screen cancels the launch, with no failure counted.
- Playtime is right to the minute across Home and suspend, quit, and a
  supervisor restart.
- The test screen shows every input of a uinput pad in the sim.
- Everything that passed before still passes.
