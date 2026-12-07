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

Run `./test runner-py console bt input` from the repository root. See [the image guide](../image/README.md) to build and boot the system.
