---
title: Get your game into Discover
description: Add a game tile, set the GitHub topic, and check whether players can find and install your game.
---

Add the `couchmix-game` topic to your public GitHub repository. Couchmix
looks for that topic when players browse **Discover** or search by keyword.
Anyone who knows the repository name can also look it up directly.

## Set up the tile

On your default branch, commit [couchmix.json](/docs/reference/manifest/)
at the root of the repository. Each game gets its own tile. For example,
here's a game in the `games/rally/` folder.

```json title="couchmix.json"
{
  "games": {
    "rally": {
      "title": "Table Rally",
      "description": "Bounce the ball past your opponent on a shrinking table.",
      "players": 2,
      "path": "games/rally",
      "exec": ["bin/game"]
    }
  }
}
```

Put the cover in `games/rally/cover.png`. For a game at the repository
root, omit `path` and put `cover.png` next to `couchmix.json`. Couchmix
also accepts `cover.jpg` and `cover.jpeg`. Keep the image at or below
2 MiB so the console can load it from GitHub.

Commit the cover and description before you [publish](/docs/publish/release/).
Search reads the default branch. When a player opens the game's page,
Couchmix uses the release tag's artwork and details when available.

## Test the listing

Suppose the game lives at `github.com/example/arcade`. On your console,
open **Search** and try these in order.

1. Enter `example/arcade` to list every game in the repository.
2. Enter `example/arcade/rally` to open just the game with the slug
   `rally`. Share this search term with testers.
3. Open the tile and choose **Install**. The native game above needs
   `rally-linux-arm64.tar.gz` or `rally-linux-amd64.tar.gz` for the
   console's CPU. A web version uses `rally-web.tar.gz` on both.

## When the game is missing

**Direct search returns nothing.** Check that the repository is public
and that the default branch has a valid root manifest. The slug comes
from the key under `games`, even when the title or folder has a different
name.

**Direct search works, but keywords don't.** Check the topic and make
sure the repository isn't archived. GitHub first returns up to 24 matching
repositories. Include the game's name in your repository description so
players can find it. Couchmix then checks each game's slug, title, and
description for matches. The console normally caches results for 15 minutes.

**The tile appears without an Install button.** Check the
[archive filenames](/docs/publish/package/) on the published release. If
you've only published a beta, choose **Release channel → Pre-releases**
on the game's page. See [updates and pre-releases](/docs/publish/updates/).
