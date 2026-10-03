# Couchmix launcher

The console's launcher, in Qt Quick (QML) with Python for the sockets
([milestone 005](../docs/MILESTONE_005.md)). It replaces the pygame stand-in
in `spike/launcher/`, which stays as the reference until this one has passed
the bench on the Pi.

| Path | What |
|---|---|
| `couchmix_launcher/console.py` | The logic, without Qt: every screen's state, what each press does, what goes to the supervisor, couchmix-input and couchmix-bt. |
| `couchmix_launcher/backend.py` | Feeds the Console socket messages, presses and keys, and hands QML whatever changed. |
| `couchmix_launcher/render.py` | Draws nothing while a game is in front (the gate), and the `painted`, `first_frame` and `frames` records the bench reads. |
| `couchmix_launcher/app.py` | The window: native Wayland, app_id `couchmix-launcher`, fullscreen from the first frame. |
| `couchmix_launcher/osk.py`, `library_ui.py` | The URL keyboard and every sentence the UI says, moved over from the spike. |
| `qml/` | The screens: library, game page, Add a game, controllers, pairing, Settings, the Home menu, the power menu, dialogs and toasts. |
| `systemd/couchmix-launcher.service` | The user unit, under the stand-in's name, so `couchmix.target` and the bench use it. |
| `sim/` | The Docker image (`m5-sim`) and a headless run under labwc that screenshots every screen. |
| `tests/` | Unit tests for the Console, the keyboard and the sentences; the launcher headless against the fake supervisor; the end-to-end library flow against the real one. |

## Tests

The unit tests need only Python:

```sh
cd launcher && python3 -m unittest tests.test_console tests.test_console_settings tests.test_osk tests.test_library_ui
```

`test_console_settings` and `test_settings_ui` (milestone 006: Settings,
the power menu, the library's place) use the real couchmix-system from
`../system`.

The rest need PySide6, so they run in the sim image. From the repo root,
after building `couchmix-sim` (`spike/README.md`):

```sh
docker build -t m5-sim -f launcher/sim/Dockerfile launcher
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_launcher_ui
docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest tests.test_settings_ui
docker run --rm --network none -v "$PWD":/repo -w /repo/launcher m5-sim \
  python3 -m unittest tests.test_launcher_library
```

`COUCHMIX_SCREENS=<dir>` saves what those tests render.

## In the sim

```sh
docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh screens   # every screen
docker run --rm -v "$PWD":/repo m5-sim sh /repo/launcher/sim/run.sh real      # a real game
```

Screenshots (grim, 1920x1080) and logs land in `launcher/results/`. The
bench runs against this launcher when `COUCHMIX_LAUNCHER` is set; see
`spike/sim/run-checks.sh`, and `sim/init.sh` for the systemd sim.

## On the Pi

With the spike deployed (`spike/pi/deploy.sh`), from the Mac:

```sh
launcher/deploy.sh pi@couchmix.local
```

That copies `launcher/` to `~/couchmix-launcher`, installs PySide6 from
apt (`packages.txt`) and puts this unit in place of the stand-in's.
`install-pi.sh --standin` puts the stand-in back. Re-running the spike's
`pi/setup.sh` also restores the stand-in, so run `deploy.sh` again after it.

## A keyboard

For development: arrows, Enter (A), Escape (B), Backspace (X), Page Up and
Down (LB, RB), F1 or Home (Home), F2 (Y), F3 (Start). On Add a game, typing
and Ctrl+V go into the field and Home and End move the caret.
