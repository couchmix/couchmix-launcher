# Console services

The supervisor launches games from the local library, handles Home and Resume, and tracks profile playtime. Installed games have namespaced IDs such as `builtin:star-haul`, `dev:my-game` and `steam:570`.

| Directory | Responsibility |
|---|---|
| `runner/` | Select the Linux launch action from .itch.toml, start the runtime and isolate local games. |
| `library/` | Discover game directories and Steam installations, and store local metadata and profile history. |
| `input/` | Read physical pads and create the virtual pads seen by games. Home belongs to the console. |
| `bt/` | Pair, reconnect and monitor Bluetooth controllers. |
| `pi/` | Provision the Debian console and configure labwc, udev and systemd. |
| `starter-game/` | Star Haul, the offline LÖVE game and CLI template. |

The Quick Menu uses the supervisor's existing `paused` state. The `quick_menu` field selects the drawer, including when the player switches between it and Home during the same pause. Input keeps game remaps on the virtual pads and uses each controller's normal layout to navigate the launcher.

The stock Trixie Gamescope build accepts writes to `GAMESCOPE_FPS_LIMIT` but resets the target during repaint. The frame rate limit stays unavailable by default. For a patched build, measure the frame rate with a cap and again with the cap cleared in both local and Steam sessions. Once verified, set `COUCHMIX_GAMESCOPE_FPS_LIMIT=1` in the supervisor service environment. The supervisor applies a suspended local game's limit after thaw and clears the cap when a Steam game exits.

Run `./test runner-py console bt input` from the repository root. See [the image guide](../image/README.md) to build and boot the system.
