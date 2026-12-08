"""Installed native game identities and metadata shared by both delivery paths."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from runner import manifest

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
# A repository name may start with a dot (e.g. .github) but cannot be a path component.
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")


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


def directory_record(gid, path, title=None, pinned=True, *, tag=None, asset_id=None):
    source, slug = parts(gid)
    if path.is_symlink() or not path.is_dir():
        raise ValueError("The game directory is missing.")
    try:
        game = manifest.load_tree(path, title=title or slug.split("/")[-1])
    except manifest.Refused as exc:
        raise ValueError(str(exc)) from exc
    cover = (path / game.cover) if game.cover else None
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
    )
