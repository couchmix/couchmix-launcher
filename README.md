# Couchmix Launcher

Couchmix Launcher turns a Raspberry Pi 5 or Radxa ROCK 5C into a game console
for the TV. Players import Godot cartridges by file or URL, play with
controllers, and keep their saves. The Home button returns to the launcher
even when a game stops responding.

## Repository layout

| Path | What it contains |
|---|---|
| [launcher/](launcher/README.md) | The Qt Quick UI and its Python backend. |
| [system/](system/README.md) | Display, sound, networking, power, and other device services. |
| [console/](console/README.md) | The supervisor, sandboxed runner, library, input and Bluetooth services, console setup (`pi/`), and test infrastructure. |
| [image/](image/README.md) | The Raspberry Pi 5 and Radxa ROCK 5C SD card image builds (`--board pi5\|rock5c`) and checks. |
| [dev/](dev/README.md) | The Mac development client, console simulator, and cartridge packer. |
| [docs/](docs/) | AI-first architecture and TV design references. |

## Getting started

- [Run the development console on a Mac](dev/README.md).
- [Build and flash the console SD card image](image/README.md) (`pi5` or `rock5c`).
- [Set up a development Pi 5](console/README.md#on-a-pi-5) or [Radxa ROCK 5C](console/README.md#on-a-radxa-rock-5c).
- Read the [AI-first architecture](docs/AI_FIRST_ARCHITECTURE.md) and [design references](docs/design/README.md).
- [Claim the shared Pi](CLAUDE.md#claim-the-pi-before-you-use-it) before deploying
  or running checks on it.
