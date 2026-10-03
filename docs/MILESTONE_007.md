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

**On the Pi**, the full bench (`8a6438d`): every check passes except
`stale_input_sigstop` (known). Pairing and auto-pairing skip on real BlueZ.
The new checks:

| Check | Result |
|---|---|
| Restart game | 385 ms from the command to running, the library never painted |
| A launch stuck in `wc_init` | killed at 15.05 s, after the starting screen, with "took too long to start" |
| Browse library, Resume from the paused game's tile | 18.6 ms to the game's next frame, no frames while paused |
| A slow cart's starting screen | up at 1.19 s, frozen 37 ms after the cart loaded, before the first frame |
| The launcher killed six times | one "would reboot", naming couchmix-launcher; back in 11.5 s |
| Launcher restart after a kill / supervisor restart | 1.02 s / 1.51 s |

### Findings

