# Couchmix Launcher

Couchmix provides a controller-driven game console for Raspberry Pi 5,
Radxa ROCK 5C, Orange Pi 5B, and x86_64 UEFI mini PCs. Flash the board's
image or boot the PC installer from USB. Pair a controller, connect Wi-Fi,
fit the display, and create a local profile. RoomGlass opens with an empty
library. Home on the controller pauses a game and brings the launcher back.

## Play a game

Open **Search** to find a public GitHub game by keyword or enter its
`owner/repo`. **Discover** lists repositories with the `couchmix-game`
topic. Open the game page to install the Linux release for your console, play it, or
check for an update. Saves stay with the player's profile across updates.

To play a local build, pair your laptop in developer mode and run
`couchmix dev` in your project. The kit syncs the game folder over SSH.
Use `couchmix push` to keep a build in the library. [Development kit](dev/README.md)

## Build and develop

| Guide | Contents |
|---|---|
| [Console images](image/README.md) | Build, verify, and flash a board image or the PC installer. |
| [Making games](docs/DEVELOPING.md) | ARM64 and AMD64 game folders, GitHub Releases, controller input, storage, and local playtesting. |
| [Console services](console/README.md) | Supervisor, sandboxed runner, library, input, Bluetooth, device setup, and diagnostics. |
| [Launcher](launcher/README.md) | The Qt Quick interface and Python backend. |
| [System services](system/README.md) | Display, sound, networking, developer pairing, and power. |
| [Website](dev/website/README.md) | Edit the Jinja templates and device catalog, build the static pages, or start a preview. |

Claim the shared development console before deployment or hardware tests.
[Shared Pi instructions](CLAUDE.md#claim-the-pi-before-you-use-it)

## Testing

Run `./test` from the repository root. Use `./test --list` to see the suites,
`./test --suite <name>` to select one, or `./test --sanitize` to run the
native runner tests with sanitizers.

## License

MIT. [License](LICENSE)
