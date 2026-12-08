"""Scaffold an unpacked, immediately playable game on disk or from the zipapp."""
from importlib import resources
from contextlib import suppress
import json
from pathlib import Path
import re
import unicodedata

from cli_common import Fail, clean_text

DEFAULT_DIR = "my-game"


def game_title(directory):
    words = re.split(r"[\s_-]+", clean_text(directory))
    return " ".join(w[:1].upper() + w[1:] for w in words if w) or "My Game"


def slug(directory):
    ascii_name = unicodedata.normalize("NFKD", directory).encode("ascii", "ignore").decode()
    name = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:64].rstrip("-")
    if not name:
        # Unrelated projects with non-Latin names must still have distinct save directories.
        import hashlib
        return "game-" + hashlib.sha256(directory.encode()).hexdigest()[:12]
    return name


def create(directory):
    path = Path(directory).resolve()
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise Fail(f"{path} must be a new or empty directory. Use init for an existing game.")

    created = []

    def copy_tree(source, dest):
        for item in source.iterdir():
            if item.name in ("__pycache__", ".game.new", "build", ".DS_Store"):
                continue
            target = dest / (".gitignore" if item.name == "gitignore" else item.name)
            if item.is_dir():
                target.mkdir()
                created.append(target)
                copy_tree(item, target)
            else:
                data = item.read_bytes()
                if item.name == "couchmix.json":
                    manifest = json.loads(data)
                    manifest["title"] = game_title(path.name)
                    data = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                with target.open("xb") as output:
                    created.append(target)
                    output.write(data)
                if target.relative_to(path).as_posix() in ("bin/game", "build.py"):
                    target.chmod(0o755)

    if not path.exists():
        path.mkdir(parents=True)
        created.append(path)
    try:
        copy_tree(resources.files("kit").joinpath("starter"), path)
    except OSError:
        for child in reversed(created):
            with suppress(OSError):
                if child.is_dir():
                    child.rmdir()
                else:
                    child.unlink()
        raise
    return path
