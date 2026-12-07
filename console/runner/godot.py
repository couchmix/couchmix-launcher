"""Cache the overlay produced by Godot's headless source-asset importer."""
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from .saves import remove_tree

GODOT = "/usr/local/bin/godot4"


def source_key(root, project, version):
    digest = hashlib.sha256()
    digest.update(b"couchmix-godot-import-v1\0" + version + b"\0" + os.fsencode(project) + b"\0")
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(dirs + files):
            path = Path(base, name)
            mode = path.lstat().st_mode
            digest.update(os.fsencode(path.relative_to(root)) + b"\0" + str(mode).encode() + b"\0")
            if stat.S_ISLNK(mode):
                digest.update(os.fsencode(os.readlink(path)) + b"\0")
            elif stat.S_ISREG(mode):
                with path.open("rb") as stream:
                    digest.update(hashlib.file_digest(stream, "sha256").digest())
            elif not stat.S_ISDIR(mode):
                raise ValueError(f"Unsupported file in Godot source directory: {path.relative_to(root)}")
    return digest.hexdigest()


def prepare(root, project, cache, version, run_import):
    """Only a completed import becomes visible. The running game sees a read-only union."""
    cache.mkdir(parents=True, exist_ok=True)
    key = source_key(root, project, version)
    generation = cache / key
    if not generation.is_dir():
        # A cancelled import can leave its scratch tree. The supervisor owns
        # one active game, so no other importer can be writing in this cache.
        for stale in cache.glob(".import-*"):
            remove_tree(stale)
        with tempfile.TemporaryDirectory(dir=cache, prefix=".import-") as tmp:
            stage = Path(tmp)
            upper, work = stage / "upper", stage / "work"
            upper.mkdir()
            work.mkdir()
            print("Importing Godot project assets…", flush=True)
            run_import(upper, work)
            if not any((layer / project.parent / ".godot").is_dir() for layer in (upper, root)):
                raise ValueError("Godot finished without creating its project cache.")
            upper.rename(generation)
        for old in cache.iterdir():
            if old != generation and re.fullmatch("[0-9a-f]{64}", old.name) and old.is_dir():
                remove_tree(old)
    return generation
