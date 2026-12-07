"""The install record shared by local development, built-in and Steam games."""
from dataclasses import dataclass
import os
from pathlib import Path
import re

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def parts(gid):
    if not isinstance(gid, str):
        raise ValueError("Invalid game ID.")
    source, _, slug = gid.partition(":")
    if source not in ("builtin", "dev", "steam", "itch") or not SLUG.fullmatch(slug):
        raise ValueError("Invalid game ID.")
    return source, slug


def tree_size(root):
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                total += (Path(folder) / name).lstat().st_size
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
    state: str = "installed"
    update_needed: bool = False
    progress: float | None = None
    download_bytes: int = 0
    download_total: int = 0
    players: int | None = None
    controller_support: str | None = None
    deck_rating: str | None = None
    oslist: str | None = None
    fully_installed: bool = False


def directory_record(parent, source, slug, title=None, pinned=True):
    parts(f"{source}:{slug}")
    root = parent / slug
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"No installed directory for {slug}.")
    cover = next((str(root / n) for n in ("cover.png", "cover.jpg")
                  if not (root / n).is_symlink() and (root / n).is_file()), None)
    name = title or re.sub("[._-]+", " ", slug).title()
    if not isinstance(name, str) or not name.strip() or len(name) > 256 or not name.isprintable():
        raise ValueError("Invalid game title.")
    return Record(f"{source}:{slug}", source, name.strip(), str(root), cover, pinned, tree_size(root),
                  players=4 if source == "builtin" and slug == "star-haul" else None, fully_installed=True)
