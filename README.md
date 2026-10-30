# Couchmix Launcher

Couchmix Launcher turns a Raspberry Pi 5 into a game console for the TV. Players
add games by URL, play with controllers, keep their saves, and return to the
launcher when a game stops responding. This repository contains the launcher UI
and the console services that run it.

## The Couchmix products

Couchmix is the umbrella name for three products:

| Product | Scope |
|---|---|
| Couchmix Launcher | The Raspberry Pi 5 game launcher and console software in this repository. |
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
| [spike/](spike/README.md) | The supervisor, sandboxed runner, library, input and Bluetooth services, Pi setup, and test infrastructure. Active console code still lives here alongside the earlier prototypes. |
| [image/](image/README.md) | The Raspberry Pi SD card image build and checks. |
| [dev/](dev/README.md) | The Mac development client, console simulator, and cartridge packer. |
| [docs/](docs/launcher-features.md) | Product requirements, design references, and milestone records. |

## Getting started

- [Run the development console on a Mac](dev/README.md).
- [Build and flash the Raspberry Pi image](image/README.md).
- [Set up a development Pi](spike/README.md#on-a-pi-5).
- Read the [Launcher feature scope](docs/launcher-features.md),
  [MVP](docs/mvp.md), and [implementation status](docs/MVP_STATUS.md).
- [Claim the shared Pi](CLAUDE.md#claim-the-pi-before-you-use-it) before deploying
  or running checks on it.

## Naming

Use **Couchmix Launcher** for this product and repository, **Couchmix Engine** for
the game engine, and **Couchmix Studio** for the AI game-building tools. The shared
wordmark remains **Couchmix**.

The repository name is `couchmix-launcher`. Existing platform identifiers keep
their names: `.cmx`, the `"couchmix"` manifest key, the `"couchmix-1"` runtime,
`COUCHMIX_*` environment variables, and the console's services and sockets.
Device usernames, hostnames, and state paths such as `couchmix@couchmix.local`
and `~/couchmix/` also stay the same. Historical milestone records retain the
terminology used at the time.
