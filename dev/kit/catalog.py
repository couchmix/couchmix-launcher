"""Resolve a repository's couchmix.json to one game for builds, sync and release."""

import json
from pathlib import Path

from cli_common import Fail
from runner import manifest


def git_root(start):
    """Find the worktree even in an SDK container without trusted Git config."""
    start = Path(start).resolve()
    home = Path.home().resolve()
    for parent in (start, *start.parents):
        if parent != start and parent == home:
            break
        if (parent / ".git").exists():  # also a file in a linked worktree
            return parent
    return None


def locate(start):
    """Prefer the Git root over any copied manifest in a build directory."""
    repo = git_root(start)
    if repo:
        return repo
    for parent in (start, *start.parents):
        if (parent / "couchmix.json").exists():
            return parent
    raise Fail("Missing couchmix.json. Run couchmix init in your game directory.")


def read(repo):
    path = repo / "couchmix.json"
    if path.is_symlink() or not path.is_file():
        raise Fail(f"Missing or invalid {path}. Run couchmix init in your game directory.")
    try:
        with path.open("rb") as source:
            return manifest.games(source.read(manifest.MANIFEST_MAX + 1))
    except manifest.Refused as error:
        raise Fail(f"{path}: {error}") from error


def game_root(repo, entry):
    path = entry.get("path", ".")
    try:
        root = (repo / path).resolve()
    except (OSError, RuntimeError) as error:
        raise Fail(f"Can't resolve game folder {path!r}: {error}") from error
    if not root.is_relative_to(repo):
        raise Fail("The game's path leaves the repository.")
    if root == repo and path != ".":
        raise Fail("The game's folder links back to the repository root.")
    return root


def game_roots(repo, games):
    """Resolve available paths without requiring every sibling to be checked out."""
    for slug, entry in games.items():
        try:
            root = game_root(repo, entry)
        except Fail:
            # The selected game is always checked separately, including failures.
            continue
        yield slug, root


def select(start, game):
    start = Path(start).resolve()
    repo = locate(start)
    games = read(repo)
    if game is not None:
        name = game.lower()
        if name not in games:
            raise Fail(f"No game {game!r} in couchmix.json. Choose from: {', '.join(games)}.")
    elif len(games) == 1:
        name = next(iter(games))
    else:
        matches = [slug for slug, root in game_roots(repo, games) if root == start]
        if len(matches) != 1:
            raise Fail(f"couchmix.json has multiple games ({', '.join(games)}). "
                       "Pass --game <slug> or run inside a game folder.")
        name = matches[0]
    return repo, name, game_root(repo, games[name]), games


def encode(games, *, pretty=False):
    """Serialize the same schema in a repo and in the one-game archive."""
    data = json.dumps({"games": games}, ensure_ascii=False, allow_nan=False, indent=2 if pretty else None,
                      separators=None if pretty else (",", ":"))
    return (data + ("\n" if pretty else "")).encode("utf-8")
