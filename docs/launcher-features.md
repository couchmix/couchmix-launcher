# Couchmix Launcher feature scope

Selected features for Couchmix Launcher on Raspberry Pi 5 and its Mac development
and testing environment. Couchmix Engine and Couchmix Studio have separate
[product scopes](../README.md#the-couchmix-products). Features marked optional
remain optional.
Implementation order remains open.

## Scope decisions

- Tackle the publishing format, URL resolution, game identity, metadata delivery,
  and update manifest design separately. The related requirements below remain in
  scope.
- Use the cart's player metadata and the console's controllers (a clone of each
  player's pad) for local multiplayer.
- Couchmix Launcher always has an active local profile. Use the active profile as
  the game's anchor profile for saves and play history.

## A First setup and startup

- Guided first setup using only a controller.
- Language and region selection.
- Controller pairing.
- Wi-Fi selection and password entry.
- Display-size and overscan calibration.
- Creation of a local player profile.
- Startup directly into the launcher.
- Recovery into the launcher after an interrupted session or failed game launch.
- Remember the previously selected game and library position.

## B Navigation and basic interface

- Complete operation using a D-pad, sticks, and buttons.
- Consistent confirm, back, and Home behavior.
- Button prompts matching the connected controller’s physical labels.
- Clear focus indicators.
- Predictable movement between grids, lists, dialogs, and tabs.
- Controller-friendly text entry.
- Clipboard pasting and normal keyboard/mouse input on the Mac.
- Search available from anywhere in the launcher.
- Shortcuts to library, settings, and player selection.
- Readable text from across a room.
- Restore focus correctly after closing a dialog or returning from a game.
- Windowed and fullscreen modes.

## C Home screen and library

- All added games, including saved links that haven’t been downloaded.
- Recently played games.
- Downloaded games.
- Games available offline.
- Games with updates.
- Unplayed games.
- Hide or archive games without deleting them.
- Random-game selection.
- Local playtime and session-history tracking.
- Continue the currently running game.

## E Individual game pages

- Name, creator, description, cover, and screenshots.
- Optional video preview.
- Download, update, and remove.
- Version number and release date.
- Download size and required storage.
- Local and online player counts.
- Languages.
- Accessibility information.
- Content warnings and age guidance. Show “Not provided” when age guidance is
  unavailable.
- Offline availability.
- Expected hardware requirements.
- Measured Pi performance, where available. Show “Not measured” when Pi performance
  data is unavailable.
- Label unavailable metadata explicitly rather than guessing.
- Publisher URL, project website, source repository, and license.
- Network-access summary.
- Save-data status.
- Last played and total playtime.
- A clear explanation when a game cannot run.

## F Adding and downloading games

- Add a game by URL.
- Paste a URL from the clipboard.
- Show download progress, speed, and remaining size.
- Queue downloads.
- Pause, resume, retry, and cancel downloads.
- Resume interrupted downloads where the server supports it.
- Validate the cartridge before making it playable.
- Detect carts made for another format or runtime, or programs this console can't run.
- Detect duplicate cartridges.
- Maintain a stable game identity across changing URLs and versions.
- Keep downloaded games available offline.
- Handle redirects, missing files, and unavailable publishers.
- Automatically refresh metadata after adding a game.

## G Launching games and the Home menu

- Visible launch progress.
- Cancel a launch that is taking too long.
- A deadline for failed or stuck initialization.
- Prevent accidental duplicate launches.
- Open a Home menu during gameplay.
- Resume the current game.
- Restart the game.
- Return to the library.
- Force quit.
- View connected players and controller status.
- Show download or connection status.
- Pause when opening Home, falling back to an OS stop when a game is unresponsive.
- Pause when a required controller disconnects, subject to the game's online-session
  pause policy.
- Allow a game to disable automatic pausing for an online session while Home
  remains available.
- Restore the launcher after a crash.
- Restart a crashed launcher.
- Release stuck inputs when switching between game and launcher.
- Clean up audio, rumble, and other game resources after exit.
- Optional hold-Home emergency exit.
- Optional quick resume of suspended games.

## H Controller management

- Discover, pair, reconnect, and forget Bluetooth controllers.
- Support wired controllers and hot plugging.
- Show connection status.
- Show battery information where exposed by the device.
- Assign controllers to player slots.
- Reorder player slots.
- Identify a controller through rumble or lights where supported.
- Test buttons, sticks, triggers, and rumble.
- Configure vibration strength or disable it.
- Maintain mappings for unusual controllers.
- Handle controllers switching between operating modes.
- Optional combined or separate Joy-Con support.
- Explain how to pair common supported models.
- Provide a usable fallback when a controller’s Home button is unavailable.

## I Display sound and living room settings

- Display selection.
- Output resolution and refresh rate.
- Rendering-resolution preference for games that honor it.
- Aspect-ratio and scaling choices.
- Integer scaling for suitable pixel-art games.
- TV safe-area adjustment.
- Timed confirmation of display changes, with automatic reversion.
- Master volume and mute.
- Audio-output selection.
- Headphone, USB-audio, HDMI, and Bluetooth-audio handling where supported.
- Mono audio.
- Audio test and latency troubleshooting.
- Frame-rate cap and presentation settings.
- Screen dimming or blanking after inactivity.
- Optional TV-remote/HDMI-CEC integration.
- Quiet mode for launcher sounds and notifications.

## J Accessibility and localization

- Adjustable text size.
- High-contrast interface.
- Clear focus and selection indicators.
- Information conveyed through text or shapes as well as color.
- Reduced motion.
- Disable flashing or animated launcher artwork.
- Spoken menus and descriptions.
- Adjustable navigation timing.
- Remapping suitable for limited mobility.
- Consistent keyboard navigation.
- Localization of the launcher.
- Support for non-Latin text input.
- Accessible alternatives to controller-only text entry.
- Game accessibility filters.
- Per-profile accessibility preferences.

## K Players and household use

- Local profiles without online accounts.
- Always have a local profile active.
- Use the active profile as the game's anchor profile for saves and play history.
- Profile names and avatars.
- Quick player switching.
- Per-profile history, saves, and settings.
- Multiple local players joining a session.
- Protected settings using a PIN.
- Content filters and permitted-game lists.
- Restrictions on downloads or network play.
- Playtime reminders and optional limits.
- Optional online account linking.

## L Saves and progress

- Load and persist each game’s declared save data for the anchor profile.
- Periodic durable save writes.
- Save on orderly exit or suspension.
- Separate saves by player profile.
- Preserve saves when a game is removed.
- Export and import saves as files, including transfers between Mac and Pi.
- Create automatic save backups.
- Show save size and last persistence time.
- Detect invalid or incompatible save data.
- Associate saves with game versions.
- Support game-provided save migration.
- Reset a game’s saved progress.
- Optional full save states and quick resume.

## M Local multiplayer

- Use the cart's player metadata and the console's controllers.
- Display the game's declared player count.
- Show controller-to-player assignments.

## P Updates and storage

- Check for game updates.
- View changes before updating.
- Manual or automatic update preferences.
- Apply updates between sessions.
- Show storage usage by cartridges, saves, and artwork.
- Remove cached metadata or old versions.
- Uninstall games while retaining saves.
- Warn when space is insufficient.
- Update the launcher and runner.
- Update the Pi’s system software.
- Recover or roll back after a failed console update.
- Show installed component versions.
- Restart and safely shut down the console.

## Q Safety permissions and privacy

- Show a game’s source and requested network destinations.
- Allow or deny game networking.
- Revisit permissions after an update.
- Verify downloaded files against published hashes or signatures.
- Cartridge-size, save-size, CPU, memory, and process limits.
- Keep game data isolated by game and profile.
- Reject malformed or unsupported cartridges with a useful explanation.
- Detect repeated launch failures.
- Record why the supervisor terminated a game.
- Recover to the launcher after forced termination.
- A reboot fallback when ordinary recovery fails.
- Optional usage analytics.
- Optional crash-report submission.
- Redact private information from exported diagnostics.

## R Notifications and help

- Controller connected, disconnected, and low-battery notifications.
- Download completed or failed.
- Update available.
- Storage nearly full.
- Network disconnected.
- Notification history.
- Friendly errors with Retry, Back, or Restart actions.

## S Diagnostics and support

- Controller input viewer.
- Audio and display tests.
- Network connection test.
- Storage-error reporting.
- Pi temperature and throttling status.
- Game frame-time and memory information.
- Recent game crashes and forced exits.
- A support bundle containing relevant logs and versions.
- Export diagnostics to a file.
- Optional user-initiated diagnostic submission.
- A safe startup mode.
- Reset settings while preserving games and saves.
- Full console reset.

## T Mac development and testing

This section covers Launcher's development client and console simulator. The
current tools stay in this repository; Studio can use them for game-building
workflows.

MVP:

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

Deferred past MVP:

- Simulate multiple controllers.
- Inject scripted input.
- Record and replay input.
- Fixed seeds and clocks for cooperating cartridges.
- Frame stepping and screenshot comparisons.
- Inspect game-provided debug state.
- Rendering diagnostics.
- Test offline, unavailable-network, and low-storage conditions.
- Collect Pi diagnostics on the Mac.
- Compare runs across cartridge and runner versions.
- Open the project in its editor.
- Validate package metadata and assets before publishing.
- Generate a shareable cartridge and release manifest.
