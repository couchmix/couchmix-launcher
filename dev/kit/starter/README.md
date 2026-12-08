# Hello, Couch!

Run `couchmix dev` to play the included ARM64 SDL3 game on a paired TV. Each connected controller gets a character. The left stick and D-pad move, A jumps, and B changes color. A keyboard can join with Space.

Edit `src/main.c` to change the game. After an edit, the laptop rebuilds `bin/game` using a local ARM64 compiler with SDL3 or a Docker/Podman container (the Couchmix SDK image, `ghcr.io/couchmix/sdk:trixie`). Run `python3 build.py --desktop` to compile and play on a desktop with a C compiler, pkg-config, and SDL3 installed.

The TV reads the title and entry point from `couchmix.json` and artwork from `cover.png`. Put additional game data in `assets/`.

To distribute your game, push the project to a public GitHub repository and run `couchmix release v0.1.0`. The included workflow in `.github/workflows/release.yml` builds the game on GitHub's ARM64 runners, checks it, and publishes it on that tag's GitHub Release. A tag with a hyphen, such as `v0.2.0-beta.1`, publishes a pre-release that only players who opt in receive. Add the `couchmix-game` topic, or run `couchmix release --add-topic`, to make the repository discoverable on the TV. `couchmix pack` builds the same release archive locally.
