# Couchmix Launcher

[Couchmix](https://couchmix.gg/) turns a single-board computer (SBC),
mini PC, or handheld into an open-source game console. Install games
straight from GitHub and play with an Xbox, PlayStation, or Switch Pro
controller. Build games in your favorite engine.

[Device guides](https://couchmix.gg/devices/guides/) · [Downloads](https://github.com/couchmix/couchmix-launcher/releases/latest) · [Developer docs](https://developer.couchmix.gg/docs/) · [Contributing](#work-on-couchmix) · [Discord](https://discord.gg/couchmix)

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/launcher.png">
  <source type="image/webp" srcset="docs/launcher.webp">
  <img src="docs/launcher.gif" alt="Browsing the Couchmix library in the Midday theme and opening the fictional game Bento Club in Discover">
</picture>

## Set up a console

- [x86-64 PC](https://couchmix.gg/devices/x86-64/)
- [Raspberry Pi 5](https://couchmix.gg/devices/raspberry-pi-5/)
- [Radxa ROCK 5C](https://couchmix.gg/devices/rock-5c/)
- [Orange Pi 5B](https://couchmix.gg/devices/orange-pi-5b/)
- [AYN Odin 2 Portal](https://couchmix.gg/devices/ayn-odin-2-portal/)

## Make a game

[Install the development kit](https://developer.couchmix.gg/docs/start/install/)
on your computer. You can create and check the SDL3 starter game without a
console. Run these commands outside any existing Git repository.

```sh
couchmix new my-game
cd my-game
couchmix check
```

The starter includes an ARM64 build. To compile changes or play on an
x86-64 PC, start Docker or Podman, or use a Linux compiler with SDL3.

For an [existing game](https://developer.couchmix.gg/docs/build/existing/),
run `couchmix init` in its folder and check the generated
[`couchmix.json`](docs/DEVELOPING.md#game-folder).

### Playtest on your console

1. Connect your computer and console to the same network. Make sure
   **Settings → About → Developer mode** is on.
2. Run [`couchmix pair`](https://developer.couchmix.gg/docs/start/pair/) on
   your computer. Enter the six digits shown on the console. When the
   terminal confirms the codes match, choose **Allow** on the console.
3. Run `couchmix dev` in the game folder. For a
   [collection of games](https://developer.couchmix.gg/docs/build/multiple-games/),
   you can also run `couchmix dev --game <slug>` from the repository root.

In the starter, each controller gets a character. Move with the left stick
and press **A** to jump. To make everyone faster, change `SPEED` in
`src/main.c` from `170.0f` to `300.0f` and save. The kit rebuilds the game,
copies it over SSH, and restarts it on the console.

Press `q` to stop watching. Run `couchmix push` to keep a copy in
**Local Dev** and play it without your computer.

### Share your game

Push the starter project to a public GitHub repository. Run
[`couchmix release v0.1.0`](https://developer.couchmix.gg/docs/publish/release/)
to publish your first build. Once the release is ready, friends can install
it by searching for `owner/repo` or `owner/repo/slug` on their console.

Run [`couchmix submit`](https://developer.couchmix.gg/docs/publish/discovery/)
to request a listing in **Discover** and keyword search. Choose which games
to submit and whether to let players support you through the funding links
in your repository's `.github/FUNDING.yml`.

## Work on Couchmix

This repository builds the full Debian-based console and the tools for
making games.

| Guide | What you'll find |
| --- | --- |
| [Launcher](launcher/README.md) | The Qt Quick interface, Python backend, and offscreen UI tests |
| [Console services](console/README.md) | Game library, sandboxed runner, controller input, and Bluetooth |
| [System services](system/README.md) | Display, sound, networking, developer pairing, and power |
| [Console images](image/README.md) | Build, verify, and flash an image for your device |
| [Development kit](dev/README.md) and [game format](docs/DEVELOPING.md) | CLI commands, game manifests, native and web builds, and saves |
| [Website](dev/website/README.md) and [developer site](developer/README.md) | Device guides, hardware catalog, and developer documentation |
| [Testing](DEVELOPMENT.md#testing) | Run test suites locally, enable sanitizers, and claim the shared Raspberry Pi |

## License

[MIT](LICENSE)
