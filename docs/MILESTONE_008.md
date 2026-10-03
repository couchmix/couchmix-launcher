# Milestone 008: Making games from the Mac

After milestone 007, the only MVP section still missing is T, Mac
development and testing. This milestone builds it without installing
anything on the Mac:
- the Mac side is one Python script that uses only the standard library;
- everything else runs in Docker or on the Pi.

## Known going in

- **The Docker sim runs the whole stack:** labwc headless, the supervisor,
  the Qt launcher and the runner, on software GL. Nobody can see it except
  through screenshots.
- **The runner already treats the keyboard as pad 0**
  (`COUCHMIX_KEYBOARD_PAD`), and Escape quits the game.
- **The launcher already takes keys** (`Backend.key`): arrows, Enter,
  Escape, F1 or Home for Home. But once a game is in front, the game's
  window has the keyboard, so nothing sends Home.
- **The supervisor can already run a dev cart by name** (`launch`), and,
  since milestone 007, restart a game with its save written first
  (`restart`).
- **Deploys to the Pi work** over rsync and ssh (`spike/pi/deploy.sh`).
- **The Mac has Docker and a Python 3 without extra packages.** macOS has a
  VNC client built in (Screen Sharing, `open vnc://...`).

## Design under test

**`dev/couchmix-dev`:**
- one file, standard library only;
- runs on Python 3.9 or later, so macOS's own `python3` works too.

**A project** is a game's directory with a `couchmix-dev.json`, written by
`couchmix-dev init`. It holds:
- the build command;
- the cart it produces;
- the files to watch.

The build runs on the Mac, with the project's own toolchain. Couchmix
doesn't own toolchains.

**Two targets.**
- **`sim` (the default):** a container from a `couchmix-dev` image. It is
  the sim plus wayvnc, listening on localhost only. You see and play it in
  Screen Sharing.
- **`pi`:** the Pi over ssh, as `deploy.sh` does.

**Commands:**
- `up` and `down`: start and stop the sim console, with the supervisor,
  the launcher and the runner as on the Pi.
- `run`: build, copy the cart over, and launch it directly.
  - `--watch` polls the watched files. On a change it rebuilds and
    restarts the game through the supervisor's `restart`, so the save is
    written first.
  - The save is kept between runs; `--reset-save` deletes it before the
    launch.
  - A failed build leaves the running game alone and prints the error.
- `logs`: follows the game's log.
- `stats`: frames per second, frame time (p50 and p99) and memory, from the
  run's `.frames` file and the game's scope.
- `check`: the bench's malformed-cart, hang and Home checks, against the
  target.
- `push <cart> [--launch]`: copy any cart to the target, and optionally
  launch it.

**Keyboard in the sim:**
- In games: the runner's keyboard pad.
- In the launcher: its existing keys.
- Home: a labwc key binding (F1) that sends `home` to the supervisor, so it
  works over a game, whatever has focus.

## Tasks

1. **The `couchmix-dev` image and `up`.** The full stack in Docker with
   wayvnc. A test reads a frame over VNC with a small standard-library RFB
   client: it checks the launcher's library is on screen, then that a game's
   frame is after a launch.
2. **Home as a compositor key,** with a test that opens the Home menu
   over a game from the keyboard alone.
3. **`couchmix-dev`:** init, run, watch, logs, stats, check and push.
   - The tests use a scratch project whose build packs a cart in Docker,
     so the Mac needs no toolchain.
   - Timed: an edit to the game on screen, with the save carried over.
4. **On the Pi:**
   - `push --launch` with the probe;
   - `run --target pi --watch`;
   - `logs`, `stats` and `check` against the Pi.
5. **MVP_STATUS.md's T and B rows** updated, each with evidence.

## Success criteria

- On a Mac with only Docker, from a fresh clone: `couchmix-dev up` shows
  the launcher in Screen Sharing.
- In a project, `couchmix-dev run --watch`, then an edit, puts the new
  build on screen with the save kept within 5 s plus the build's own time.
- `logs`, `stats` and `check` work against both the sim and the Pi.
- Everything that passed before still passes.

## Out of scope

- **A native macOS runner and launcher.** They need SDL2, libnode and
  PySide6 on the Mac, which this run can't install. The Docker path covers
  the MVP's T. A native path is for the user to decide.
- **Pads on the Mac:** Docker can't see them. The keyboard plays as pad 0.
- **Sound from the sim.** It would need an audio server on the Mac.
