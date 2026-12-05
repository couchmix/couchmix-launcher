# Couchmix Launcher

Couchmix Launcher turns a Raspberry Pi 5 or Radxa ROCK 5C into a game console
for the TV. It's just the launcher: you make the games, with any engine that
builds for aarch64 Linux, and add them by link, by following a catalog,
or with developer mode. Players play with
controllers and keep their saves, and the Home button returns to the
launcher even when a game stops responding.

## Repository layout

| Path | What it contains |
|---|---|
| [launcher/](launcher/README.md) | The Qt Quick UI and its Python backend. |
| [system/](system/README.md) | Display, sound, networking, power, and other device services. |
| [console/](console/README.md) | The supervisor, sandboxed runner, library, input and Bluetooth services, console setup (`pi/`), and test infrastructure. |
| [image/](image/README.md) | The Raspberry Pi 5 and Radxa ROCK 5C SD card image builds (`--board <board>`) and checks. |
| [dev/](dev/README.md) | The cross-platform command-line client (`new`, `init`, `dev`, `pack`, `push`, `publish`) that packs, audits and runs games on a paired TV. |
| [docs/](docs/) | [Making games for Couchmix](docs/DEVELOPING.md). |

## Getting started

- Install the development kit on Apple Silicon macOS, Linux (x64 or ARM64), or Windows (x64 or ARM64). Playtest in your engine on the desktop; `couchmix dev` runs it on your TV (a Pi 5 or ROCK 5C). [Development kit guide](dev/README.md)
- [First run on a TV](dev/README.md#first-run-on-a-tv): flash the image, `couchmix prepare-card`, boot, `couchmix dev`.
- [Build and flash the console SD card image](image/README.md) (`pi5` or `rock5c`).
- [Set up a development Pi 5](console/README.md#on-a-pi-5) or [Radxa ROCK 5C](console/README.md#on-a-radxa-rock-5c).
- [Make a game for it](docs/DEVELOPING.md): the cart format, what a game can
  count on, add-ons, and the developer loop.
- [Claim the shared Pi](CLAUDE.md#claim-the-pi-before-you-use-it) before deploying
  or running checks on it.

## Testing

Run the local test suites from the repository root:

```sh
./test
```

Use `--list` to see available suites, `--suite <name>` (or positional suite names) to run a subset, `--fail-fast` to stop on the first failure, and `--sanitize` to run the C shim tests under sanitizers in a temporary directory.

## License

MIT. See [LICENSE](LICENSE).
