"""Scaffold an unpacked, immediately playable game on disk or from the zipapp."""
from importlib import resources
from pathlib import Path
import re
import unicodedata

from cli_common import Fail, clean_text

TARGETS = {"love": "main.lua", "godot": "project.godot", "web": "index.html", "native": "game"}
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


def manifest_bytes(target):
    import json
    # TOML basic strings and JSON share escapes for ordinary path characters.
    return ('[[actions]]\nname = "play"\npath = ' + json.dumps(target, ensure_ascii=False)
            + '\nplatform = "linux"\n').encode("utf-8")


def create(directory, template="love"):
    path = Path(directory).resolve()
    if path.exists() and not path.is_dir():
        raise Fail(f"{path} isn't a directory")
    if path.is_dir() and any(path.iterdir()):
        raise Fail(f"{path} isn't empty. Use init for an existing project.")
    package = resources.files("kit")
    starter = package.joinpath("starter")
    if not starter.is_dir():
        starter = Path(__file__).resolve().parents[2] / "console/starter-game"
    tree = starter if template == "love" else package.joinpath("templates", template)
    files = {item.name: item.read_bytes() for item in tree.iterdir() if item.is_file()}
    files.setdefault("cover.png", starter.joinpath("cover.png").read_bytes())
    files.setdefault(".itch.toml", manifest_bytes(TARGETS[template]))
    path.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for name, data in files.items():
            child = path / name
            with child.open("xb") as stream:
                created.append(child)
                stream.write(data)
            if name == "game":
                child.chmod(0o755)
    except OSError:
        for child in created:
            child.unlink(missing_ok=True)
        raise
    return path
