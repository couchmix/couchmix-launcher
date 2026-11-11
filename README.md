# Couchmix Launcher

Couchmix Launcher turns a Raspberry Pi 5 or Radxa ROCK 5C into a game console
for the TV. Players add games by URL, play with controllers, keep their saves,
and return to the launcher through Home even when a game stops responding. This
repository contains the launcher UI and the console services that run it.

## The Couchmix products

Couchmix is the umbrella name for three products:

| Product | Scope |
|---|---|
| Couchmix Launcher | The Raspberry Pi 5 and Radxa ROCK 5C game launcher and console software in this repository. |
| Couchmix Engine | A custom game engine optimized for the Raspberry Pi 5 GPU. |
| Couchmix Studio | A toolbox for building games with AI. |

Launcher owns the game library, profiles and saves, controller input and pairing,
device settings, first-time setup, and the SD card image. Its supervisor and
sandboxed runner launch games, watch their health, and recover control when they
fail. The runner belongs to Launcher; Engine owns the code games use to render
and run their gameplay. Launcher supports compatible games built with other
engines too.

Studio's planned scope includes AI authoring and game-building workflows. The
current `dev/couchmix-dev` and `dev/couchmix-pack` tools stay here as Launcher's
development client and cartridge packer. They build, test, package, and deploy
games against the console. Studio can use these tools; moving or renaming them
is separate work as Studio takes shape.

## Repository layout

| Path | What it contains |
|---|---|
| [launcher/](launcher/README.md) | The Qt Quick UI and its Python backend. |
| [system/](system/README.md) | Display, sound, networking, power, and other device services. |
| [console/](console/README.md) | The supervisor, sandboxed runner, library, input and Bluetooth services, console setup (`pi/`), and test infrastructure. |
| [image/](image/README.md) | The Raspberry Pi 5 and Radxa ROCK 5C SD card image builds (`--board pi5\|rock5c`) and checks. |
| [dev/](dev/README.md) | The Mac development client, console simulator, and cartridge packer. |
| [docs/](docs/launcher-features.md) | Product requirements, design references, and milestone records. |

## Getting started

- [Run the development console on a Mac](dev/README.md).
- [Build and flash the console SD card image](image/README.md) (`pi5` or `rock5c`).
- [Set up a development Pi 5](console/README.md#on-a-pi-5) or [Radxa ROCK 5C](console/README.md#on-a-radxa-rock-5c).
- Read the [Launcher feature scope](docs/launcher-features.md),
  [MVP](docs/mvp.md), and [implementation status](docs/MVP_STATUS.md).
- [Claim the shared Pi](CLAUDE.md#claim-the-pi-before-you-use-it) before deploying
  or running checks on it.
