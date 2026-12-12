---
title: Publish on GitHub
description: Publish a web or native game from a Git tag or upload a build from your computer, then try the release on a console.
---

Players download your game from a GitHub Release. Publish one archive for
a web game or one per CPU for a native game. If a release has both, the
console prefers the native build for its CPU and uses the web build when
that native build is missing.

## Prepare the repository

1. Push your game to a public GitHub repository. Set its Git remote name
   to `origin`.
2. On the default branch, check that [couchmix.json](/docs/reference/manifest/)
   is at the repository root. Commit the cover image in your game folder.
3. Check that you committed the [release workflow](/docs/publish/workflows/)
   under `.github/workflows/`. If you build on your own computer, you can
   skip this step.
4. Run `git status`. Commit any remaining source or asset changes and push
   them before you tag the game.

## Preview the release

```sh
couchmix release v0.1.0 --dry-run
```

Check the repository, tag, and whether the kit plans to push a tag or
upload a build. A dry run skips the build and leaves GitHub unchanged.
To verify a local build, [pack it first](/docs/publish/package/).

## Publish with GitHub Actions

With the generated workflow in place, run this from your game folder.

```sh
couchmix release v0.1.0
```

The kit tags the current commit and pushes the tag to `origin`. Open the
**Actions** link it prints to follow the build. When the workflow finishes,
check **Releases** for the files that match your game.

- The web workflow uploads `my-game-web.tar.gz`.
- The SDL3 starter uploads `my-game-linux-arm64.tar.gz` and
  `my-game-linux-amd64.tar.gz`.

To include the game in **Discover**, add the `couchmix-game` topic to your
repository. With the [GitHub CLI](https://cli.github.com/) signed in, you
can add the topic during the release by passing `--add-topic`.

## Upload from your computer

Use `--upload` if the build depends on tools you have locally. This is also
the default when the kit can't find a release workflow. Install the GitHub
CLI and run `gh auth login` first.

If you have already exported the game to `dist/`, use this command
instead of pushing a tag.

```sh
couchmix release v0.1.0 --upload --dir dist --no-build
```

The kit checks the export, packages it, and uploads it to GitHub. A web
game needs only one upload. For a second native target, export that build
to a clean `dist/` and run the same command with the same tag. The kit
leaves existing uploads in place.
Use a new version to replace a build players can already download.

For custom release notes, add `--notes "Added two-player mode"` or
`--notes-file CHANGELOG.md` to the upload command.

## Try the published version

On the console, open **Search**, enter `owner/repo`, and choose your game.
Select **Install**, then **Play**. This copy has separate saves from
**Local Dev**. If the game is missing or you can't install it, check
[how Couchmix finds your game](/docs/publish/discovery/).

For the next version, see [updates and pre-releases](/docs/publish/updates/).
