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
