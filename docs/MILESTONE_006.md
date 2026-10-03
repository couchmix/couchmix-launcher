# Milestone 006: The console as an appliance

Make the Pi behave like a console you never configure. It picks a good
display mode by itself, has volume and mute, says what it's running and how
much space is left, restarts and shuts down cleanly from the controller, and
comes back where you left it. This covers the rest of the [MVP](mvp.md)'s A,
I and P, and the notifications in R. Like milestone 005, the code is meant
to stay.

## Known going in

- **The TV's preferred mode was 4K at 30 Hz**, at which nothing reaches
  60 fps (milestone 001). The spike pins 1080p60 in labwc's environment and
  on the kernel command line. A console can't assume one TV: it has to pick a
  mode, and pick again when the TV or cable changes.
- **Audio goes through PipeWire to the HDMI sink.** Nothing sets the volume,
  and nothing makes sure HDMI is the default output.
- **Power-off works, but nothing in Couchmix offers it.** The launcher holds
  the power-key inhibitor (milestone 002), so the button doesn't shut down
  while it runs. The milestone 001 reboot fallback calls `systemctl reboot`
  from a system unit.
- **The library already reports free space,** and refuses downloads below a
  256 MiB reserve (milestone 003). Nothing shows it, or the versions of the
  runner, the launcher and the OS.
- **The launcher forgets its place on restart:** the selected game, and the
  library scroll.

## Design under test

**couchmix-system,** a small service like couchmix-input, owns the box.
Settings live in `~/couchmix/settings.json`, written atomically.

- **Display.**
  - At start and on every output change, it picks a mode with `wlr-randr`:
    1920x1080 at 60 Hz (or 59.94) if offered; else the largest mode at or
    below 1080p at 50 Hz or more; else the TV's preferred mode.
  - A user override (any listed mode) is kept per display, by its EDID name.
  - The launcher scales to the mode.
- **Audio.** It makes the HDMI sink the default output and sets volume and
  mute through `wpctl`, kept across restarts. The volume step is 5%.
- **Power.**
  - Restart and Shut down quit a running game the way Quit does (so it
    saves), then call logind.
  - A long-ish press of Home in the library (2 s) opens the power menu.
  - The power button keeps opening pairing.
- **Info:**
  - versions: the runner's rev, the launcher's and spike's git revs, the OS,
    the kernel, labwc;
  - storage: free, used by carts, used by saves, the reserve;
  - uptime, temperature, and whether the Pi has throttled.

The launcher's new **Settings** screen, last in the library after
Controllers, has:
- Display: the mode, and a list to override it.
- Sound: volume and mute.
- Storage: the totals, and a warning when free space is under 1 GiB.
- About: versions and system facts.
- Restart and Shut down, each with a confirm step.

**The launcher remembers** the selected game and the library position across
a restart (`~/couchmix/launcher-state.json`).

**Notifications (R):**
- a controller connected or disconnected (with its player number);
- a download finished or failed;
- a game that couldn't save;
- low storage.

They are toasts, never covering a game: they wait for the launcher.

## Tasks

1. **couchmix-system** with its socket protocol, unit tests, and a systemd
   user unit in `couchmix.target`.
2. **Mode selection,** tested against recorded `wlr-randr` output: real TVs'
   mode lists, including the 4K30-preferred one on the Pi. Then on the Pi:
   switch to 720p60 and back, and check games and the launcher follow.
3. **Audio on the Pi:**
   - volume and mute change what a PipeWire recording of the HDMI sink hears
     (milestone 001's method);
   - settings survive a restart of PipeWire and of the service.
4. **The Settings screen and notifications** in the Qt launcher, with tests
   and screenshots.
5. **Power:** Restart for real on the Pi once everything else passes:
   - time from the press to the launcher back on screen;
   - a running game saved first.

   Shut down is checked as far as logind's dry run, since nobody can switch
   the Pi back on.
6. **The launcher remembering its place** across a kill and a restart.

## Success criteria

- A TV whose preferred mode is 4K30 gets 1080p60 without anyone touching a
  setting.
- Volume and mute work from the controller and survive a reboot.
- Restart from the menu brings the launcher back in under 40 s, with the
  running game's save written first.
- Settings, Storage and About read correctly on the Pi.
- Every earlier bench check still passes.

## Out of scope

- Wi-Fi setup, language, region (MVP stopgaps: done with Imager).
- Over-the-air updates.
- CEC TV control. The remote showed up as a keyboard in milestone 002, but
  driving the TV is a later milestone.
- Profiles.

## Results

Status: **done**, built in the sim and checked on the Pi.
- **couchmix-system** (`system/`) owns display, sound, power and info.
- **The Qt launcher** has a Settings screen (Display, Sound, Storage, About,
  Restart, Shut down), a power menu on a 2 s Home hold, and notifications.
  It restores its place after a restart.
- **Tests:** 78 for the service and 185 for the launcher, plus headless QML
  and sim checks, including a real PipeWire check in Docker. A review pass
  fixed 13 problems.

**On the Pi:**

| Check | Result |
|---|---|
| A 4K30-preferring TV gets 1080p60 by itself | Yes. At boot labwc came up at 4K30; couchmix-system set 1080p60 16.8 s after boot, before the launcher's first frame. Forcing 4K30 by hand was undone in 5.4 s. |
| 720p60 chosen and kept | Kept as an override for this TV; the launcher re-laid out; the probe game ran at 720p, 60.0 fps. Back to auto gave 1080p60. A trial without keeping reverted after 15 s. |
| Volume and mute | 80 vs 40 is 8x (18.1 dB), wpctl's cubic scale; muted is silence. They survive restarts of the service and of PipeWire, and a reboot. Changes made behind its back are put back within 1 s. |
| About and Storage | Versions, temperature, throttling and storage all match the Pi's own commands and `df`. |
| Restart from the menu, with a game running | The game quit and saved 20 ms after the press. The launcher's first frame came 33.0 s after the press, 18.4 s after the kernel started. The save's counter carried on, and the launcher restored its place. |
| Shut down | logind's dry run says yes. Not done for real: nobody could switch the Pi back on. |
| Full bench after the reboot | 17 pass, stale_input_sigstop fails (known), pairing and auto_pair skip (real BlueZ) |

### Findings

- **The kernel invents a 1080p60 mode.** `setup.sh`'s `video=` setting
  makes the kernel add a 1080p60 to any TV whose EDID lacks one, and
  wlroots lists it like a real mode. A 720p TV would have been driven at a
  mode it can't show. couchmix-system reads the EDID and drops that mode
  unless the TV really lists it. It was checked against `edid-decode` on 126
  real EDIDs.
- **PipeWire's sink monitor ignores the volume by default,** so milestone
  001's recording method couldn't hear a volume change.
  `system/pi/check_sound.py` turns that on while it records.
- **A runner regression from milestone 003, found here:** the wc_info_t
  bounds check silenced every SDK-built cart after its first ring of audio,
  because wasmcart's SDKs let the write cursor run free. Fixed on the fork's
  `info-bounds` branch, with a test that plays a tone through SDL's disk
  driver. On the Pi the probe plays again (couchmix `894ba13`).
- **The bench read old boots' records after a reboot,** because its clock
  restarts from zero. It now reads each log only from where it ended when
  the run started.
- **About 5 s of the restart may be getty waiting for network addresses for
  its login banner.** Untested: it needs another real restart.

### Decisions

- **Mode:**
  - 1080p at 60 Hz, or 59.94 if that's all the TV offers;
  - else the largest mode at or below 1080p at 50 Hz or more, of the
    preferred mode's shape;
  - else the preferred mode.
  - A player's choice is kept per TV.
- **Sound:** the HDMI sink of the port the TV is on, 80% by default, in 5%
  steps.
- **Power:** quit the game (it saves) and then reboot or power off. Restart
  takes about 33 s.
