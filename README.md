# Couchmix Launcher

[Couchmix](https://couchmix.gg/) turns a Raspberry Pi, mini PC, or handheld
into an open-source game console. Install games straight from GitHub and
play with an Xbox, PlayStation, or Switch Pro controller. Build games in
your favorite engine. One command publishes a GitHub release you can
share with friends.

[Device guides](https://couchmix.gg/devices/guides/) · [Downloads](https://github.com/couchmix/couchmix-launcher/releases/latest) · [Developer docs](https://developer.couchmix.gg/docs/) · [Contributing](#work-on-couchmix) · [Discord](https://discord.gg/couchmix)

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/launcher.png">
  <source type="image/webp" srcset="docs/launcher.webp">
  <img src="docs/launcher.gif" alt="Browsing the Couchmix library in the Midday theme and opening the fictional game Bento Club in Discover">
</picture>

## Set up a console

| Setup guide | Installation |
| --- | --- |
| [x86-64 UEFI PC](docs/HARDWARE.md), including the [wo-we H7](https://couchmix.gg/devices/wo-we-h7/) | Boot from a USB stick. Choose **Try from USB** to leave the internal drive untouched. |
| [Raspberry Pi 5](https://couchmix.gg/devices/raspberry-pi-5/) | Write the Pi 5 image to a microSD card and boot from it. |
| [Radxa ROCK 5C](https://couchmix.gg/devices/rock-5c/) or [Orange Pi 5B](https://couchmix.gg/devices/orange-pi-5b/) | Flash the image for your board to microSD or eMMC. |
| [AYN Odin 2 Portal](https://couchmix.gg/devices/ayn-odin-2-portal/) | **Back up Android before installing over USB-C.** The first install replaces the bootloader and erases Android user data, even with dual boot. |

Connect a USB or Bluetooth controller, or use the Portal's built-in controls.
Follow [first-time setup](https://couchmix.gg/first-time-setup/) to join
your network and create a local profile. Players share the library. Each
profile keeps its own saves, playtime, and recently played games.

## Play a game

Your library starts empty. Browse **Discover** or use **Search** to find
games by keyword. If a friend sends you a GitHub link, enter `owner/repo`
to see all the games in that repository or `owner/repo/slug` for one game.

Choose **Install**, then open the game from **Library**. Press **Home**
to pause and return to the launcher. Press it again to resume.

Couchmix looks for a native Linux build for your device (ARM64 or AMD64)
and falls back to the web build. It downloads a shared runtime when you
install your first web game.

> [!NOTE]
> [Couchmix v0.2.0](https://github.com/couchmix/couchmix-launcher/blob/v0.2.0/docs/DEVELOPING.md)
> supports one native game per repository. For web games or multiple games
> per repository, use the [console image](image/README.md) and
> [`dev/couchmix-dev`](dev/README.md#install-and-pair) from `main`.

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
to publish your first build. Friends can install it by searching for
`owner/repo` on their console.

Add the `couchmix-game` topic to the repository so **Discover** shows a
tile for each game listed in the root `couchmix.json`.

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

### Testing

Run tests from the repository root. The launcher suite works without a
console and skips the Qt tests if PySide6 is missing.

```sh
./test --list
./test --suite launcher
```

Run `./test` for all suites or `./test --suite runner-c --sanitize` for
the native runner with sanitizers. [CI](.github/workflows/ci.yml) lists
the Linux dependencies. Before deploying to the shared Raspberry Pi or
running hardware tests on it, [claim the Pi](CLAUDE.md#claim-the-pi-before-you-use-it).

## License

[MIT](LICENSE)
