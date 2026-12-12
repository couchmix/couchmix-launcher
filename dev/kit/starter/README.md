# Hello, Couch!

Run `couchmix dev` to play the SDL3 game on a paired TV. Each controller gets a character. The left stick and D-pad move, A jumps, and B changes color. A keyboard can join with Space.

Edit `src/main.c` to change the game. The laptop builds `bin/game` for the console's CPU using a Linux compiler and SDL3 or the Couchmix SDK container (`ghcr.io/couchmix/sdk:v1`). The starter includes an ARM64 executable. For an explicit build, run `python3 build.py --arch amd64` or `python3 build.py --arch arm64`. To play on the laptop, install a C compiler, pkg-config and SDL3 and run `python3 build.py --desktop`.

Both SDK variants can cross-compile for the other CPU. To build for an AMD64 console without a container on Debian ARM64, enable the target architecture with `sudo dpkg --add-architecture amd64`, run `sudo apt-get update`, and install `gcc-x86-64-linux-gnu libsdl3-dev:amd64 pkgconf`. Then run `python3 build.py --arch amd64 --with cross`. On other hosts, provide the corresponding Linux GNU cross compiler and its target SDL3 pkg-config wrapper or `PKG_CONFIG_LIBDIR` pointing to the target's .pc files.

The TV reads the title and entry point from your game’s entry in the repository-root `couchmix.json` and artwork from `cover.png`. Put additional game data in `assets/`.

Push the project to a public GitHub repository and run `couchmix release v0.1.0`. The included release workflow builds on native ARM64 and AMD64 runners and publishes a verified archive for each architecture on the same tag. A version with a hyphen, such as `v0.2.0-beta.1`, publishes a pre-release. Players can opt in to those updates. For a starter created inside an existing Git repository, the workflow and tag are scoped to your game (for example, `pong/v0.1.0`).

Once the build is published, share `owner/repo` or `owner/repo/slug` with friends to enter in Search on the TV. To request a listing in Discover and keyword search, sign in with `gh auth login` and run `couchmix submit`. The [submission guide](https://developer.couchmix.gg/docs/publish/discovery/) explains the review process and optional developer support.
