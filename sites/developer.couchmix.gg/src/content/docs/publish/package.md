---
title: Package a game
description: Build a release archive on your computer, check its contents, and fix missing files or a mismatched CPU target.
---

Run `couchmix pack` in your game folder to see what players will download.
It runs your build, checks the files, and writes a `.tar.gz` archive under
`build/`. You can do this without a console or GitHub account.

```sh
couchmix pack
```

The last two lines show the archive path, size, and SHA-256 checksum.
Use `couchmix pack --json` if a script needs these values.

## Choose a target

For a [web game](/docs/build/web/), run `couchmix pack --arch web` once.
The same archive runs on ARM64 and AMD64. For a native game, make one
archive per CPU. Here are the filenames for the slug `my-game`.

| Target | File in `build/` |
| --- | --- |
| Web, both CPUs | `my-game-web.tar.gz` |
| ARM boards and handhelds | `my-game-linux-arm64.tar.gz` |
| Intel and AMD PCs | `my-game-linux-amd64.tar.gz` |

To build both native versions, run these commands.

```sh
couchmix pack --arch arm64
couchmix pack --arch amd64
```

The kit sets `COUCHMIX_ARCH` for each build. Your build command needs to
produce a Linux executable and libraries for that CPU. The
[SDL3 starter](/docs/build/sdl3/) handles both targets. Without `--arch`,
the kit chooses web for a manifest with `entry` and checks the built
files for native games.

## Package an export folder

If you've already built the game in `dist/`, run this from the project
folder.

```sh
couchmix pack --dir dist --no-build
```

The contents of `dist/` become the root of the archive. For example, if
[couchmix.json](/docs/reference/manifest/) says `"exec": ["bin/game"]`,
put the program at `dist/bin/game`. For `"entry": "index.html"`, put the
page at `dist/index.html`. Include the game's assets in `dist/` too.

The kit writes a new `couchmix.json` with just the selected game. It drops
the repository's `path` field and replaces any manifest in the export. If
the export has no cover, the kit uses the one in your game folder.

## Inspect the files

For the ARM64 example, list the archive contents with `tar`.

```sh
tar -tzf build/my-game-linux-arm64.tar.gz
```

Look for `couchmix.json`, the program, and its assets at the paths you
expect. Check for files you meant to keep private, too. When packing a
separate export folder, the kit includes files there even if Git ignores
them. When packing the project directly, it respects Git's ignore rules
and can include source files.

If packaging fails, check these common causes.

- **Missing program.** Check the path and capitalization against `exec`.
  When packing the project, check whether Git ignores the program.
- **Wrong architecture.** Remove leftover libraries from a previous
  export and rebuild for one CPU at a time. ARM64 builds must support
  [16 KiB pages](/docs/reference/runtime/).
- **Too many files.** Keep each archive below 2 GiB with at most
  32,768 files and directories combined. Leave out build caches and
  dependencies used only during development.

Keep the generated filenames when you [publish the release](/docs/publish/release/).
