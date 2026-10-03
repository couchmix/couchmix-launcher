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
