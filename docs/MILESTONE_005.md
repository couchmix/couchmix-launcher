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
