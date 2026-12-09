"""Select native image runners from the board profiles used by build.sh."""
import json
import sys
from pathlib import Path


def profiles(repo):
    result = {}
    for path in sorted((Path(repo) / "image/boards").glob("*/board.conf")):
        settings = dict(line.split("=", 1) for line in path.read_text().splitlines()
                        if line.strip() and not line.lstrip().startswith("#"))
        name = path.parent.name
        if settings["BOARD"] != name:
            raise ValueError(f"board name mismatch in {path}")
        result[name] = settings
    return result


def matrix(repo, requested):
    boards = profiles(repo)
    if requested not in ("", "all"):
        if requested not in boards:
            raise ValueError(f"unknown board {requested!r}")
        boards = {requested: boards[requested]}
    runners = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
    return {"include": [{"board": board, "runner": runners[p["ARCH"]], "arch": p["ARCH"]}
                        for board, p in boards.items()]}


if __name__ == "__main__":
    try:
        print(json.dumps(matrix(Path(__file__).resolve().parents[1], sys.argv[1]), separators=(",", ":")))
    except ValueError as exc:
        sys.exit(str(exc))
