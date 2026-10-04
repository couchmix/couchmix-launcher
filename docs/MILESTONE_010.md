# Milestone 010: A night of play

Every check so far runs for seconds or minutes. A console stays on for
days, so this milestone runs the Pi unattended for 6-8 hours of constant
use and watches for what only time shows: leaks, growing logs, slowdowns,
stuck states and lost saves. Then it fixes what it finds.

## Design under test

**`spike/bench/soak.py`** runs on the Pi under `systemd-run`, against the
real services. It picks actions at random, with fixed seeds so a run can be
repeated:

| Action | Roughly |
|---|---|
| Launch a v4 cart (probe, the Defold examples, the WAT games) and play it 20-120 s, with a uinput pad pressing buttons and sticks | most of the time |
| Home, then Resume | every game, 1-5 times |
| Browse library over the paused game, then Resume from its tile | sometimes |
| Restart game | sometimes |
| Quit, or Force quit | each game ends one way |
| Add a cart by URL from a server on the Pi, uninstall it, add it again | every ~20 minutes |
| Unplug a uinput pad and plug it back, mid-game and in the library | every ~10 minutes |
| Kill the launcher (SIGKILL) | every ~30 minutes |
| Kill the supervisor | every ~90 minutes |

Each action has a deadline. One that misses it is a failure, recorded with
the state of every service.

**Sampled every 60 s:**
- each service's memory (PSS), open files and threads: the supervisor,
  launcher, couchmix-input, couchmix-system, couchmix-bt, labwc and PipeWire;
- the size of `results/` and `runs/`, and free disk;
- temperature and throttling;
- the launcher's dropped frames and the game's frame times;
- save writes and their failures;
- unit restarts and failures, and kernel OOM kills.

**The summary**, `soak.md`:
- a trend for each series, where a slope over the run's last 2/3 above a
  threshold flags a leak;
- every failed action;
- every save that failed or went missing;
- how the action latencies changed between the first and last hour.

## Tasks

1. `soak.py` and its summary.
   - Built and tried in the sim for 20 minutes.
   - It should catch a planted leak: a test service that grows by 1 MB a
     minute.
2. **The run on the Pi:** 6-8 hours, started detached so it outlives the
   ssh session. Each result is cross-checked with the services' own logs.
3. **Fix** what it finds, with a test for each. Runner bugs go on the
   fork's `couchmix` branch, as before.
4. **A second, shorter run** (2 hours) to confirm the fixes.

## Success criteria

- No series grows without bound: memory, open files, threads and logs
  level off.
- No missed deadlines, lost saves or stuck states. Any that happen are
  fixed and gone in the second run.
- Home stays under 30 ms at p95, from the first hour to the last.

## Out of scope

- Real Bluetooth pads: the run uses uinput pads.
- Thermal limits under a heavy 3D game: Defold's examples are light.
