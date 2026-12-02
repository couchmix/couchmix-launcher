# Couchmix Launcher

Couchmix Launcher turns a Raspberry Pi 5 or Radxa ROCK 5C into a game console
for the TV. It's just the launcher: you make the games, with any engine that
builds for aarch64 Linux, and add them by link, from
another device on the network, or with developer mode. Players play with
controllers and keep their saves, and the Home button returns to the
launcher even when a game stops responding.

## Repository layout

| Path | What it contains |
|---|---|
| [launcher/](launcher/README.md) | The Qt Quick UI and its Python backend. |
| [system/](system/README.md) | Display, sound, networking, power, and other device services. |
| [console/](console/README.md) | The supervisor, sandboxed runner, library, input and Bluetooth services, console setup (`pi/`), and test infrastructure. |
| [image/](image/README.md) | The Raspberry Pi (4/5), Radxa ROCK 5, and Orange Pi 5 SD card image builds (`--board <board>`) and checks. |
| [dev/](dev/README.md) | The cross-platform game SDK, command-line client, browser simulator and cartridge packer. |
| [docs/](docs/) | [Making games for Couchmix](docs/DEVELOPING.md). |

## Getting started

- Create an SDL3 game on Apple Silicon macOS, Linux (x64 or ARM64), or Windows x64 and run it on a TV or in the browser simulator. [Development kit guide](dev/README.md)
- [Build and flash the console SD card image](image/README.md) (`pi5` or `rock5c`; other Raspberry Pi, Radxa ROCK 5 and Orange Pi 5 boards have profiles that haven't been booted yet).
- [Set up a development Pi 5](console/README.md#on-a-pi-5) or [Radxa ROCK 5C](console/README.md#on-a-radxa-rock-5c-or-another-rk3588-board).
- [Make a game for it](docs/DEVELOPING.md): the cart format, what a game can
  count on, and the developer loop.
- [Claim the shared Pi](CLAUDE.md#claim-the-pi-before-you-use-it) before deploying
  or running checks on it.
