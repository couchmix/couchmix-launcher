# Couchmix Launcher

Couchmix runs on Raspberry Pi 5, Radxa ROCK 5C, Orange Pi 5B, x86_64 UEFI
mini PCs, and the AYN Odin 2 Portal handheld. Flash the board image, boot
the PC installer from USB, or follow the [Portal setup guide](https://couchmix.github.io/couchmix-launcher/devices/ayn-odin-2-portal/)
to install over USB-C. Pair a controller or use the Portal’s built-in controls,
connect to your network, and create a local profile. RoomGlass opens with an empty
library. Home on the controller pauses a game and brings the launcher back.

## Play a game

Open **Search** to find a game by keyword. Enter `owner/repo` to see all
the games in a public GitHub repository or `owner/repo/slug` for a specific
game. **Discover** shows one tile per game listed in the root
`couchmix.json` of repositories with the `couchmix-game` topic. Open a
game's page to install it, play it, or check for an update. For each
release the console prefers a native build for its CPU and falls back
to the web build. It downloads a shared runtime when you install your
first web game. Each game keeps separate saves for each profile across
updates.

To play a local build, pair your laptop in developer mode. Run
`couchmix init` in an existing project to create its [game manifest](docs/DEVELOPING.md#game-folder).
Then run `couchmix dev` in the game folder or `couchmix dev --game <slug>`
at the repository root. The kit syncs the game folder over SSH.
Use `couchmix push` to keep a build in the library. [Development kit](dev/README.md)

## Build and develop

| Guide | Contents |
|---|---|
| [Console images](image/README.md) | Build, verify, and flash a board image or the PC installer. |
| [Making games](docs/DEVELOPING.md) | Web, ARM64 and AMD64 game folders, GitHub Releases, controller input, storage, and local playtesting. |
| [Console services](console/README.md) | Supervisor, sandboxed runner, library, input, Bluetooth, device setup, and diagnostics. |
| [Launcher](launcher/README.md) | The Qt Quick interface and Python backend. |
| [System services](system/README.md) | Display, sound, networking, developer pairing, and power. |
| [Website](dev/website/README.md) | Edit the Jinja templates and device catalog, build the static pages, or start a preview. |
| [Developer site](developer/README.md) | Edit the Starlight guides, preview them on a phone, and check links and search. |

Claim the shared development console before deployment or hardware tests.
[Shared Pi instructions](CLAUDE.md#claim-the-pi-before-you-use-it)

## Testing

Run `./test` from the repository root. Use `./test --list` to see the suites,
`./test --suite <name>` to select one, or `./test --sanitize` to run the
native runner tests with sanitizers.

## License

MIT. [License](LICENSE)
