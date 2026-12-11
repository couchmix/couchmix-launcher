"""Installed game identities and metadata shared by both delivery paths."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from runner import manifest

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# A repository name may start with a dot (e.g. .github) but cannot be a path component.
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


class MultiplePrograms(ValueError):
    """The game directory has multiple launch programs and no manifest exec."""

    def __init__(self, detail, candidates):
        super().__init__(detail)
        self.candidates = tuple(candidates)


def repository(value):
    if not isinstance(value, str) or not REPO.fullmatch(value) or value.split("/")[1] in (".", ".."):
        raise ValueError("Enter a GitHub repository as owner/repo.")
    return value.lower()


def parts(gid):
    if isinstance(gid, str):
        source, _, slug = gid.partition(":")
        if source == "github":
            return source, repository(slug)
        if source == "dev" and SLUG.fullmatch(slug):
            return source, slug
    raise ValueError("Invalid game ID.")


def canonical_id(gid):
    return ":".join(parts(gid))


def tree_size(root):
    seen = set()
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                info = (Path(folder) / name).lstat()
                if info.st_nlink > 1:
                    inode = (info.st_dev, info.st_ino)
                    if inode in seen:
                        continue
                    seen.add(inode)
                total += info.st_size
            except FileNotFoundError:
                continue
    return total


@dataclass(frozen=True)
class Record:
    id: str
    source: str
    title: str
    install_dir: str
    cover: str | None
    pinned: bool
    size: int
    description: str
    players: int | None
    default_internet: bool
    tag: str | None
    asset_id: str | None
    program: str | None = None
    candidates: str = "[]"
    prerelease: bool = False


def directory_record(gid, path, title=None, pinned=True, *, tag=None, asset_id=None, program=None,
                     prerelease=False, target=None):
    source, slug = parts(gid)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("The game directory is missing.")
    try:
        game = manifest.load_tree(path, title=title or slug.split("/")[-1], program=program, arch=target)
    except manifest.Refused as exc:
        if exc.reason == "bad_exec" and len(exc.candidates) > 1:
            raise MultiplePrograms(str(exc), exc.candidates) from exc
        raise ValueError(str(exc)) from exc
    if target is not None and target != game.arch:
        raise ValueError("The game does not match its release target.")
    cover = (path / game.cover) if game.cover else None
    candidates = json.dumps(list(game.candidates)) if not game.explicit_exec and len(game.candidates) > 1 else "[]"
    return Record(
        gid,
        source,
        game.name,
        str(path),
        str(cover) if cover else None,
        pinned,
        tree_size(path),
        game.description,
        game.players,
        game.internet,
        tag,
        asset_id,
        game.program,
        candidates,
        bool(prerelease),
    )
