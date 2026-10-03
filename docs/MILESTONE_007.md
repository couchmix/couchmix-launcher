# Milestone 007: Closing the MVP's gaps

Six milestones in, most of the [MVP](mvp.md) exists somewhere: in the spike,
in `launcher/`, in `system/`, or on the fork's runner. This milestone checks
every MVP item against what's actually built and tested, writes the answer
down, and builds what's missing that doesn't need a person at the Pi.

## Tasks

1. **The audit.** For every item in mvp.md, record in `docs/MVP_STATUS.md`:
   - **done:** with the test or bench check that shows it;
   - **partial:** what's missing;
   - **missing:**
   - **needs hands:** with the item in [HANDS_ON.md](HANDS_ON.md) that covers
     it.

   No claim without a file, test or measurement behind it.
2. **Known gaps to build:**
   - **Network permission per game** (Q).
     - The runner gets a switch that denies every peer connection, whatever
       the manifest grants (fork branch, merged into couchmix).
     - The supervisor passes it from the game's record.
     - The game page shows the requested domains with Allow / Deny, and the
       default asks the first time a game that wants the network is played.
   - **Restart the game** from the Home menu (G): quit with a save, then
     launch again.
   - **Continue the running game** from the library (C): a paused game shows
     first, with Resume.
   - Whatever else the audit finds, in MVP order, as long as it doesn't need
     the Pi in someone's hands.
3. **Tests and the bench** for each gap filled; the full sim bench and
   suites, then the Pi bench.

## Success criteria

- MVP_STATUS.md covers every MVP item, each with evidence.
- No MVP item is "missing" unless it's in the out-of-scope list below, or
  needs hands.
- Everything that passed before still passes.

## Out of scope

- The Mac flow (MVP T and the Mac parts of B). It needs Python packages
  installed on the Mac, which this run can't do. It's listed as missing with
  that reason.
- Anything in HANDS_ON.md.

## Results

Status: **done**, built in the sim and checked on the Pi.
- **The audit** is [MVP_STATUS.md](MVP_STATUS.md): 87 items, each with
  evidence. At the start: 65 done, 5 partial, 14 missing. Now: 72 done, 2
  needing hands, and 12 missing or partial, all of them the Mac flow.
- **Built:**
  - **Networking per game.** The runner's `--no-net` (fork branch `no-net`)
    refuses every peer connection whatever the manifest grants. A library
    game runs with it until the player allows the network, from the game
    page or a question before the first Play; new domains ask again.
  - **Restart game** on the Home menu: the game quits and saves, then starts
    again, without the library showing in between.
  - **Browse library** from the Home menu, over the paused game: its tile is
    first, marked Paused, with Resume on its page. Playing another game asks
    to quit it first.
  - **A starting screen** for launches that take over 1 s.
  - **Tests for the launch deadline,** with a cart stuck in `wc_init`.
  - **The launcher reboots the Pi when it keeps failing,** as the supervisor
    does, and the log names the unit.
  - **Logs that survive restarts and stay bounded:** about 230 MB at most,
    inside the download reserve.
- **Tests:**
  - 226 launcher logic tests, 98 for couchmix-system, 216 for the library,
    41 headless UI and 12 end to end.
  - Every sim bench passes: no pad, systemd, and uinput, except
    `stale_input_sigstop` (known).
  - The review found one bug: a stale "Quit X and play Y?" that came back
    after Home. It's fixed.

**On the Pi**, the full bench on the final code (`907bd6b`): every check
passes except `stale_input_sigstop` (known). Pairing and auto-pairing skip
on real BlueZ. The new checks:

| Check | Result |
|---|---|
| Restart game | 379 ms from the command to running, the library never painted |
| A launch stuck in `wc_init` | killed at 15.03 s, after the starting screen, with "took too long to start" |
| Browse library, Resume from the paused game's tile | 18 ms to the game's next frame, no frames while paused |
| A slow cart's starting screen | up at 1.08-1.22 s; the game raised 42-105 ms after its first frame, once the launcher had cleared on top |
| The Godot platformer | the starting screen from 1 s to its first frame (about 5 s), where it used to show black |
| Home to the launcher's focus, p95 | 3.3-6.0 ms in runs of 20 (11.6-21.2 ms in the full bench); the menu painted at 19-21 ms |
| The launcher killed six times | one "would reboot", naming couchmix-launcher |
| Launcher restart after a kill / supervisor restart | 1.09 s / 1.31 s |

### Findings

- **Milestone 007 made Home 7x slower, and the sim's review missed it.**
  On the Pi, Home to focus went from 3-18 ms to 155 ms at p95. The review
  saw 196 ms in the sim and put it down to load. The cause:
  - the paused game's tile now comes first, so the library's order changed
    at every pause and resume;
  - the launcher rebuilt the whole grid on each change, behind the game.

  The grid now moves tiles instead of rebuilding, nothing is pushed while
  the launcher is hidden, and the bench fails Home over 100 ms at p95 (it
  allowed 200).
- **The launcher's clear frame raced the game's first frame.** labwc
  raised a new game window as soon as it mapped. Whenever that came before
  the launcher's clear frame, the clear frame waited out Qt Wayland's 100 ms
  frame-callback timeout under the game. On the Pi the margin was about
  3 ms, and the race was lost every time after the Home fix.
  - Now games map below the launcher (a labwc rule).
  - The supervisor raises the game once the launcher, frozen on a clear
    frame drawn on top, says "cleared" (`hold_raise`), or after 0.5 s.
  - It costs a fast cart 3-7 ms. In return, the starting screen can stay up
    until the first frame, which is what slow carts like Godot needed.
- **The starting screen first ended too early for Godot.** Godot carts
  report loaded after 0.4-0.7 s, then take seconds to their first frame,
  and the screen went black in between.
- **Merging two bench fixes broke the log reader on ext4.** The Pi's ext4
  and the sim's overlayfs give a freed inode to the next new file straight
  away, so a replaced log looked unchanged. Caught in the sim; a test now
  covers it.
- **`setup.sh` copied labwc's config without reloading it,** so a deploy
  left the old rules running until a reboot. It now sends labwc SIGHUP.
- **The runner pin:** the network switch went in at fork `couchmix`
  `0a834ce`, and the audio fix from milestone 006 (`894ba13`) sits on top.
  The pin is `894ba13`.

### Still open

- The network question with a real game that asks for the network: none of
  ours does. HANDS_ON 10.
- `stale_input_sigstop` still fails. SIGSTOP pausing isn't the default.
- Shut down for real, and the reboot fallback outside dry run: the user's
  call.
