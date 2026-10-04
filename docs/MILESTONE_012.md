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
  - Its pairing session runs while it's open. With no pad connected it
    never stops: there's no one else on the radio, and no one to press
    anything, so a player whose only pad was forgotten can always pair it
    again. With a pad connected, two minutes with nothing new stops
    discovery (it costs that pad's input, finding 5), but not the screen:
    a press restarts it, and so does the last pad dropping.
  - It opens by itself whenever no controller is connected, after a ~3 s
    grace so a brief reconnect doesn't flash it: in the library, at boot,
    after the last pad sleeps or is forgotten, and over a game whose last
    pad dropped. The game is paused first, as now, and stays paused under
    the screen. Like the Switch's controller screen, it says "Press a
    button on a paired controller, or hold the pairing button on a new
    one." Without this, a player whose only pad dropped mid-game would be
    stuck.
  - It stays open until the player closes it (B, or a Done button),
    however it opened. Closing it over a paused game returns to the Home
    menu, where Resume carries on.
  - The player never needs the Pi's power button to pair (the user's
    call).
  - The background watch and its "press A to keep it" pop-up are removed.
    So are findings 5-7's causes: no scanning while someone plays, no
    keep window.
  - Protocol: `pair_start` takes `"multi": true` and `"idle_timeout"`. A
    multi session sends a `paired` and a `connected` event per pad, and
    ends with one `session_done` (on `pair_cancel`, or the idle timeout).
    The idle timeout counts only while a pad is connected; with none, the
    session runs until cancelled.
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
