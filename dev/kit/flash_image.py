"""Resolve a board image and verify its compressed bytes before opening any target."""
import hashlib
import importlib.resources
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote

from cli_common import Fail, say
from .artifacts import _release_stream

CHUNK = 1 << 20
BOARDS = ("pi5", "rock5c")


def cache_dir():
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "couchmix/images"


def file_board(name):
    match = re.match(r"^couchmix-launcher-(pi5|rock5c)-", name)
    return match[1] if match else None


def checksum(data, name):
    match = re.fullmatch(rb"([0-9a-fA-F]{64})(?:[ \t]+\*?([^\r\n]+))?\r?\n?", data)
    if not match or (match[2] is not None and match[2] != os.fsencode(name)):
        raise Fail(f"invalid SHA-256 checksum for {name}")
    return match[1].decode("ascii").lower()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def repository():
    resource = importlib.resources.files("kit").joinpath("repository.txt")
    repo = resource.read_text(encoding="ascii").strip() if resource.is_file() else "couchmix/couchmix-launcher"
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise Fail("invalid image release repository")
    return repo


def latest_release(repo, board):
    pattern = re.compile(rf"couchmix-launcher-{re.escape(board)}-[a-zA-Z0-9._-]+\.img\.xz")
    page = 1
    while True:
        with _release_stream(f"https://api.github.com/repos/{repo}/releases?per_page=30&page={page}") as stream:
            releases = json.load(stream)
        if not isinstance(releases, list):
            raise Fail("invalid image release list from GitHub")
        for release in releases:
            if release.get("draft"):
                continue
            assets = {a["name"]: a for a in release.get("assets", [])}
            names = [name for name in assets if pattern.fullmatch(name)]
            if not names:
                continue
            if len(names) != 1 or names[0] + ".sha256" not in assets:
                raise Fail(f"ambiguous or incomplete {board} image release; supply --image PATH")
            name = names[0]
            return release["tag_name"], name, assets[name].get("digest")
        if len(releases) < 30:
            raise Fail(f"no {board} image release has been published; supply --image PATH")
        page += 1


def resolve(path, board):
    if path:
        image = Path(path).expanduser().resolve()
        if not image.is_file() or not image.name.endswith((".img", ".img.xz")):
            raise Fail("--image requires a regular .img or .img.xz file")
        return image
    repo = repository()
    tag, name, digest = latest_release(repo, board)
    base = f"https://github.com/{repo}/releases/download/{quote(tag, safe='')}/{name}"
    with _release_stream(base + ".sha256") as stream:
        expected = checksum(stream.read(4096), name)
    if digest is not None and digest != "sha256:" + expected:
        raise Fail(f"release and sidecar SHA-256 disagree for {name}")
    folder = cache_dir() / expected
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    image = folder / name
    if image.is_file() and file_digest(image) == expected:
        return image
    say(f"Downloading {name} from {repo} …")
    with tempfile.TemporaryDirectory(dir=folder) as work:
        staged = Path(work) / name
        sha = hashlib.sha256()
        with _release_stream(base) as source, staged.open("xb") as dest:
            for chunk in iter(lambda: source.read(CHUNK), b""):
                sha.update(chunk)
                dest.write(chunk)
        if sha.hexdigest() != expected:
            raise Fail(f"SHA-256 mismatch for {name}")
        os.replace(staged, image)
    return image
