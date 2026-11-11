# Couchmix Launcher MVP

The smallest useful Couchmix Launcher: a Raspberry Pi 5 on a TV where a household
can add a cart (a `.cmx`, milestone 021) by URL, play it with controllers, keep their
saves, and recover from a misbehaving game without touching a keyboard. The Mac
runs the same launcher, supervisor, and runner stack for development.

This MVP covers Launcher. Couchmix Engine and Couchmix Studio have separate
scopes; see the [product boundaries](../README.md#the-couchmix-products).

Section letters match [launcher-features.md](launcher-features.md). Anything in that
doc and not listed here is deferred.

## Stopgaps

The publishing format, URL resolution, game identity, metadata delivery, and update
manifest design is still open. Until it lands:

- A game is a `.cmx` at a URL.
- A game's identity is its URL.
- Metadata comes only from the cart's manifest.
- No game updates.

Cut features with workarounds:

- Wi-Fi, language, and region are set once with Raspberry Pi Imager or a keyboard.
- Launcher and runner updates ship through the Mac deploy in T.
- Diagnostics are read from log files over SSH.

## A First setup and startup

- Startup directly into the launcher.
- Create the default local profile automatically.
- Recovery into the launcher after an interrupted session or failed game launch.
- Remember the previously selected game and library position.

## B Navigation and basic interface

- Complete operation using a D-pad, sticks, and buttons.
- Consistent confirm, back, and Home behavior.
- Clear focus indicators.
- Readable text from across a room.
- Restore focus correctly after closing a dialog or returning from a game.
- Basic on-screen keyboard for entering URLs.
- Clipboard pasting and normal keyboard/mouse input on the Mac.
- Windowed and fullscreen modes.

## C Home screen and library

- All added games.
- Recently played games.
- Continue the currently running game.

## E Individual game pages

- Show what the cart manifest provides: name, creator, description, cover, version,
  download size, player count, and network domains.
- Label unavailable metadata as "Not provided".
- Download and remove.
- A clear explanation when a game cannot run.

## F Adding and downloading games

- Add a game by URL.
- Show download progress.
- Cancel and retry downloads.
- Validate the cartridge before making it playable.
- Detect carts made for another format or runtime, or programs this console can't
  run (another machine, statically linked).
- Handle redirects, missing files, and unavailable publishers.
- Keep downloaded games available offline.

## G Launching games and the Home menu

- Visible launch progress.
- A deadline for failed or stuck initialization.
- Prevent accidental duplicate launches.
- Open a Home menu during gameplay.
- Resume, restart, return to the library, or force quit.
- Pause when opening Home, with a `SIGSTOP` fallback if the game does not respond.
- Restore the launcher after a crash.
- Restart a crashed launcher.
- Release stuck inputs when switching between game and launcher.
- Clean up audio, rumble, and other game resources after exit.

## H Controller management

- Support wired controllers and hot plugging.
- Discover, pair, reconnect, and forget Bluetooth controllers.
- Assign controllers to player slots in connection order.

## I Display sound and living room settings

- Use the display's default resolution.
- Master volume and mute.
- HDMI audio.

## J Accessibility and localization

- English only.
- Focus and readability requirements are covered in B.

## K Players and household use

- A single local profile, always active.
- Use the active profile as the game's anchor profile for saves and play history.
- Multiple local players joining a session.

## L Saves and progress

- Load and persist each game's declared save data for the anchor profile.
- Periodic durable save writes.
- Save on orderly exit, `SIGINT`, and `SIGTERM`.
- Distinguish a game that never saved from a player who cleared their save.
- Detect invalid or incompatible save data.
- Preserve saves when a game is removed.

## M Local multiplayer

- Use the cart's declared player count and the controllers the console gives it
  (milestone 021: a clone of each player's pad, in player order).
- Display the game's declared player count.
- Show controller-to-player assignments.

## P Updates and storage

- Uninstall games while retaining saves.
- Warn when space is insufficient.
- Show installed component versions.
- Restart and safely shut down the console.

## Q Safety permissions and privacy

A cart is a native program, run in a bubblewrap jail (milestone 021): no files but
its own and its saves, no network, its pads only, and a Wayland connection without
the compositor's privileged protocols. The jail doesn't bound CPU or memory, so the
supervisor must.

- Run each game in its own systemd scope with `MemoryMax` and `TasksMax`. The
  default memory limit is 3.5 GiB (3584 MiB), overridable with `--memory-max`;
  game scopes have swap disabled.
- Give the launcher and supervisor a higher `CPUWeight` than the game.
- Stop a launch that misses its first-frame deadline, and recover from a frozen
  running game through Home (`SIGSTOP` fallback) and Close game.
- Reject carts over the size cap, and end a game whose saves pass the space its
  manifest asks for. `MemoryMax` is what limits memory (see MILESTONE_001).
- Reject malformed or unsupported cartridges with a useful explanation.
- Record why the supervisor terminated a game and show it to the player.
- Recover to the launcher after forced termination.
- Detect repeated launch failures and stop retrying.
- Reboot when the launcher or supervisor keeps failing.
- Show a game's source URL and requested network destinations.
- Allow or deny game networking per game.
- Keep save data isolated by game and profile.
- On the Mac, enforce pre-launch checks, the first-frame launch deadline, and
  Home (`SIGSTOP` fallback) + Close game timeout recovery.

## R Notifications and help

- Controller connected and disconnected.
- Download completed or failed.
- Friendly errors with Retry or Back actions.

## S Diagnostics and support

- Write launcher, supervisor, and game logs to disk.

## T Mac development and testing

These are Launcher's development-client requirements, implemented by
`couchmix-dev`. Studio can use this client for its game-building workflows.

- Register a local development project.
- Watch source files, rebuild/repack, and restart the cartridge.
- Preserve or reset saves between test runs.
- Run the full launcher, supervisor, and runner flow.
- Launch directly into a chosen game.
- Capture game logs.
- FPS, frame-time, and memory readouts.
- Test malformed cartridges, controlled hangs, and Home recovery.
- Deploy launcher and supervisor from Mac to Pi.
- Copy a cartridge to the Pi and launch it remotely.

## Build first

These carry the most risk:

- The Pi supervisor: cgroup scopes, launch watchdog, Home `SIGSTOP` fallback, and recovery.
- Switching between a running game and the Home menu.
- Bluetooth pairing driven only by a controller.
