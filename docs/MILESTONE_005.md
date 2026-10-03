# Milestone 005: The launcher in Qt Quick

Build the real launcher in Qt Quick (QML, with PySide6 from Trixie), as
[milestone 004](MILESTONE_004.md) decided, and retire the pygame stand-in.
Unlike the spikes, this code is meant to stay: it becomes `launcher/` at the
repo root, not `spike/`.

## Scope

Everything the stand-in does today, on top of the services that already
exist:
- **Inputs:** couchmix-input for every pad action, Home and slots; the
  supervisor for games and the library; couchmix-bt for pairing.
- **Library:** all added games, recently played first, each showing its
  state; then Add a game and Controllers.
- **Game page:**
  - name, version, size, players, network domains;
  - save status;
  - "Not provided" for what the manifest lacks;
  - Play, Download/Retry/Cancel, Uninstall, Remove, Clear save (with a
    confirm step), Play anyway.
- **Add a game:** the URL keyboard (the logic in `spike/launcher/osk.py`
  moves over), progress, and a sentence for each error (`library_ui.py`
  moves over).
- **Controllers:**
  - pairing with live status;
  - BlueZ prompts as yes/no;
  - forget;
  - the list with slots and battery.
- **Home menu over the paused game:** Resume, Quit to library, Force quit.
- **Toasts** (MVP R): controller connected or disconnected, download done or
  failed, couldn't save, a pad lost mid-game.
- **Idling:** nothing drawn while a game is in front (milestone 004's gate).
  The `painted` and `frames` logging the bench reads.
- **Readable from the sofa at 1080p,** with a visible focus everywhere and A
  confirm / B back throughout.

Not in this milestone:
- settings (volume, display mode, shutdown);
- profiles;
- the Mac flow.

## Tasks

1. `launcher/` with the QML app, its Python glue (sockets, models), and a
   systemd unit that replaces `couchmix-launcher.service`.
2. **Tests:**
   - unit tests for the models;
   - a headless run in the Docker sim;
   - the stand-in's end-to-end test (`spike/tests/test_launcher_library.py`)
     adapted to drive the new launcher through couchmix-input.
3. **The bench against it,** in the sim and on the Pi: every milestone 001,
   002 and 003 check, and milestone 004's table.
4. **Screenshots** of every screen, checked by eye.

## Success criteria

- Every bench check that passes with the stand-in passes with the new
  launcher.
- On the Pi it is no worse than milestone 004's slice B:
  - no dropped frames while browsing;
  - under 10% of a core when animated and 0 when hidden;
  - Home under 30 ms p95;
  - under 200 MB PSS;
  - a restart under 2 s.

## Results

Status: **done.** The Qt launcher is the Pi's default; `spike/pi/deploy.sh`
installs it. The stand-in is the fallback:
`bash ~/couchmix-launcher/install-pi.sh --standin`.

It's in `launcher/`:
- a Qt-free Python core (`console.py`) holding every screen's state;
- a thin Qt backend;
- the QML screens;
- slice B's hide gate and the bench logging.

**Tests:** 175, including headless QML tests that fail on any QML warning
and the stand-in's end-to-end library test, adapted. A review pass fixed 10
problems, among them a Home menu that could fail to appear after a fast
double Home, and socket data that could freeze the screen.

**On the Pi:** the full bench gives the same result as the stand-in, check
for check: 17 pass. stale_input_sigstop fails for both, as before; pairing
and auto_pair skip on real BlueZ.

| | Criterion | Result |
|---|---|---|
| Dropped frames while browsing | 0 | 0 of 5,791 (5 min, 1,036 presses) |
| CPU animating / hidden | under 10% / 0 | 3.8% / 0.00%, 0 wakeups/s |
| Home to menu p95 | under 30 ms | 20.3 ms (cooperative), 14.7 ms (SIGSTOP) |
| PSS | under 200 MB | 145-148 MB |
| Restart after a kill / cold | under 2 s | 1.21 s / 1.87 s |
| Game cost while hidden | | none measurable |

The dim fade drops about 3 frames in 100; slice B dropped 2.5.

### Findings

- **The first Pi run's "SIGSTOP stall" wasn't about SIGSTOP.** The
  launcher's power-button lookup opened every input device to read its name,
  on the UI thread, several times after any device change. Closing an evdev
  node on the Pi waits for an RCU grace period (8-24 ms per device), so each
  scan blocked the UI for about 0.1 s. The bench's new uinput pad set off a
  burst of scans just before the first Home. Names now come from sysfs;
  a scan takes 0.35 ms.
- **Every Resume froze the UI thread for 100 ms.** Losing focus to the game
  caused an expose, and Qt rendered that frame waiting for a frame callback
  the covered window never gets (Qt Wayland's 100 ms timeout). The gate now
  holds exposes while a Resume is pending.
- `install-pi.sh` failed under `sh` (it used bash syntax). It now re-runs
  itself under bash.

### Still open

- The Mac flow.
- Cold start, 1.87 s, is close to the 2 s line.
