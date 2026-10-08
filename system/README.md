# couchmix-system

The box itself, for the launcher ([milestone 006](../docs/MILESTONE_006.md)):
a user service like couchmix-input that keeps the display in a good mode and
the sound on HDMI at the player's volume, restarts and shuts the console
down, and knows its versions and health. The launcher's Settings screen and
power menu talk to it over `$XDG_RUNTIME_DIR/couchmix-system.sock`.

| Path | What |
|---|---|
| `couchmix_system/service.py` | The loop and the socket protocol (its docstring has every command and event), the supervisor link, power. |
| `couchmix_system/display.py` | wlr-randr's output read (`--json`, or the plain text before 0.4), the mode rules, the player's choice with a 15 s trial; turning the outputs off and on with `wlopm`. |
| `couchmix_system/edid.py` | The mode the kernel command line's `video=` makes up for a TV that doesn't list it, told apart by the TV's EDID, so it's never picked. |
| `couchmix_system/sound.py` | Which sink is the HDMI one, and volume and mute through `wpctl`, behind an interface tests fake. |
| `couchmix_system/settings.py` | `~/couchmix/settings.json`, written atomically on a thread of its own. |
| `couchmix_system/info.py` | Versions, uptime, temperature, throttling. |
| `couchmix_system/network.py` | Wi-Fi and Ethernet through NetworkManager's `nmcli` (milestone 018): the network in use and what's nearby, joining (the network in use kept until the new one works, and brought back if it doesn't), forgetting. |
| `systemd/couchmix-system.service` | The user unit, in `couchmix.target`, ordered before the launcher. |
| `sim/` | Stand-ins for wlr-randr (a recorded TV), wlopm, nmcli (`fake_nmcli.py`: a few Wi-Fi networks, wrong passwords and all) and PipeWire (`pw-dump`, `wpctl`) for the Docker sims; `sim/nm/`, the image that runs the Wi-Fi tests against the real nmcli; `sim/pipewire/`, a check against the real PipeWire; `sim/edid/`, the EDID reading checked against edid-decode over real displays' EDIDs. |
| `tests/` | Unit tests, and `wlr-randr/`: what wlr-randr prints for four kinds of TV and the sim's headless output. |
| `pi/` | Checks that need the real Pi: `check_sound.py` (volume and mute against a PipeWire recording of the HDMI sink) and `check_restart.py` (a real Restart over a game with a save, timed). |

## Defaults

- **Display:** 1920x1080 at 60 Hz (or 59.94); else the largest mode up to
  1080p at 50 Hz or more, of the TV's shape if it offers one; else the TV's
  preferred mode. The 1080p60 that the Pi's kernel command line
  (`video=HDMI-A-1:1920x1080@60`, for the boot console) adds to a TV
  without one isn't the TV's, and is left out. Picked at start, when a DRM
  connector's status or EDID
  changes, and every 30 s. A mode the player picks goes back after 15 s
  unless kept; a kept one is remembered per TV, by its EDID name.
- **Screen:** off after 15 minutes with no press (`screen_off_s`: 900; 0 is
  never), dimmed a third of the way in, at least 2 minutes (`dim_s`: null).
  The launcher runs the timer and asks for the outputs off and on; this
  service keeps the setting and runs `wlopm` (Debian's `wlopm` package),
  which turns the output off through wlroots' output power management, so
  the TV loses signal and can sleep. A game coming to the front turns it
  back on. Without wlopm the screen just stays on.
- **Sound:** 80%, not muted, on the HDMI sink of the port the TV is on.
  Steps of 5%. A volume change unmutes.
- **Power:** a game in front is quit the way Quit does (it saves), with up to
  10 s to exit, then `systemctl --no-ask-password reboot` (or `poweroff`).
  `--power-dry-run` asks logind `CanReboot`/`CanPowerOff` instead.
- **Wi-Fi:** NetworkManager does it, through `nmcli`, as the console's user
  (`spike/pi/setup.sh` installs a polkit rule for exactly that). A new
  network gets a connection of its own, autoconnect off until it works;
  then it's named as the network and used from then on, after a reboot
  too. A join that fails (a wrong password, out of range, no internet when
  the console was online) deletes it and follows NetworkManager bringing
  back the network that was in use, asking for it itself when nothing is,
  however long that takes (the way back; a restart of this service mid-way
  carries on with it, from `$XDG_RUNTIME_DIR/couchmix-system-way-back.json`).
  Whether
  there's internet is NetworkManager's connectivity check where it has
  one; the Pi's has none (no `[connectivity]` in its configuration, so it
  says full for any network that's up), and there couchmix-system fetches
  NetworkManager's GNOME check URL itself, after a join and every five
  minutes. A check that fails or doesn't answer isn't a yes. Scans only
  while the launcher's Network screen asks. Read again whenever `nmcli
  monitor` says something changed, and every minute (not over a game). No
  password is ever logged.
- **First-time setup:** while `~/couchmix/first-setup` exists the launcher
  runs it (`setup` in the state); it asks for the marker's removal when
  it's done. `{"cmd": "setup", "run": true}` makes it again.

## Tests

Standard library only:

```sh
cd system && python3 -m unittest discover -s tests
```

The Wi-Fi tests (`tests/test_network.py`) run there against the sim's
pretend nmcli, and the same tests against the real nmcli over
python-dbusmock's NetworkManager template, from the repo root:

```sh
docker build -t m18-nm-test system/sim/nm
docker run --rm -v "$PWD/system":/system:ro -w /system m18-nm-test python3 -m unittest tests.test_network
```

Sound against real PipeWire and WirePlumber (trixie's, in Docker, with null
sinks named like the Pi's HDMI ones), from the repo root:

```sh
docker build -t m6-pw system/sim/pipewire
docker run --rm -v "$PWD/system":/system:ro m6-pw sh /system/sim/pipewire/check.sh
```

Restart over a paused game against the real supervisor and runner (the
save is on disk before logind is asked) needs wasmcart-run, so it runs in
the sim image (skipped elsewhere):

```sh
docker run --rm -v "$PWD":/repo -w /repo/system m5-sim python3 -m unittest tests.test_power_real
```

The EDID reading against edid-decode, over its corpus of real TVs' and
monitors' EDIDs:

```sh
docker build -t m6-edid system/sim/edid
docker run --rm -v "$PWD/system":/system:ro m6-edid python3 /system/sim/edid/check.py
```

## Running it

On the Pi, `spike/pi/deploy.sh` copies this directory to `~/couchmix-system`
and `pi/setup.sh` installs the unit; `system/deploy.sh --who "<who>"
pi@couchmix.local` updates just this, waiting while someone else holds
the Pi's claim (`spike/pi/claim.sh`). To ask it things over SSH:

```sh
python3 -m couchmix_system --send '{"cmd": "status"}'             # from ~/couchmix-system
python3 -m couchmix_system --send '{"cmd": "set_mode", "mode": "1280x720@60000", "keep": true}'
python3 -m couchmix_system --send '{"cmd": "power", "action": "reboot"}' --follow 15
python3 -m couchmix_system --send '{"cmd": "screen_power", "on": false}'   # the TV loses signal
python3 -m couchmix_system --send '{"cmd": "set_screen_off", "seconds": 60, "dim_seconds": 20}'
```

The checks in `pi/`, on the Pi:

```sh
python3 ~/couchmix-system/pi/check_sound.py           # the probe's tone at 80, 40 and muted
python3 ~/couchmix-system/pi/check_sound.py --source tone   # the same sine from pw-play
python3 ~/couchmix-system/pi/check_restart.py press   # with savecart running; it restarts
python3 ~/couchmix-system/pi/check_restart.py after   # once it's back
```

A sink's monitor hears what goes into the sink, before its volume and mute,
unless `monitor.channel-volumes` is on: `check_sound.py` turns it on for the
recording and off after.

In the Docker sims it runs with `COUCHMIX_SYSTEM` set (see
`spike/sim/run-checks.sh` and `systemd-run-checks.sh`), and always in
`launcher/sim/run.sh`.
