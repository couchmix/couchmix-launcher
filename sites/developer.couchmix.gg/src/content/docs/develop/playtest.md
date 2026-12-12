---
title: Playtest on your console
description: Rebuild when you save a file, run a game once, or keep a local build in the console library.
---

From your game folder, start a session on a [paired console](/docs/start/pair/).

```sh
couchmix dev
```

The kit builds on your computer, sends changed files over SSH, and starts
the game on the console. Save a source file and watch the terminal. Once the
build succeeds, the game restarts with your changes. If the build fails,
fix the error and save again.

For a [repository with several games](/docs/build/multiple-games/), you can
also run `couchmix dev --game pong` from the repository root.

## Control the session

Press these keys in the terminal running `couchmix dev`.

| Key | What it does |
| --- | --- |
| `r` | Rebuild and restart. Use this to reconnect after a dropped connection. |
| `c` | Check the current files and print the game's entry point. |
| `p` | Save a PNG in `build/screenshots/`. |
| `h` | Press Home to pause the game and open the launcher. |
| `s` | Reset the active profile's save for this local game and restart. |
| `q` | Stop watching. The game can keep running on the console. |

Both `s` and `couchmix run --reset-save` move the current save aside.
The game starts fresh on that profile. Other profiles keep their saves.

## Run once or keep a build

Use `run` when you want to try a build without restarting on edits.

```sh
couchmix run
```

Use `push` to leave a copy in the library for someone to play later. Add
`--launch` to start it right away.

```sh
couchmix push --launch
```

The build command gets `COUCHMIX_ARCH` from the console. It also gets
`COUCHMIX_BUILD_PROFILE=dev` for `dev` and `run`, or `release` for `push`.
All three use the same local game ID, such as `dev:pong`. The version
installed from GitHub has its own saves.

## When an edit doesn't show up

1. Press `r`. If the change appears, check that the file matches a `watch`
   pattern in [couchmix-dev.json](/docs/reference/config/).
2. Run `couchmix dev --verbose` to see how many files each sync sends.
   The kit skips files that Git ignores. Run `git check-ignore -v bin/game`
   in a Git checkout to see which rule excludes your executable.
3. Press `c` and compare the path with the file your build writes. Update
   [couchmix.json](/docs/reference/manifest/) if they differ.

If the game starts and then exits, [read the last run's log](/docs/develop/debug/).
