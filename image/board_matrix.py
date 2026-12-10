"""Select native image runners from the board profiles used by build.sh."""
import argparse
import json
import sys
from pathlib import Path


def profiles(repo, *, release=False):
    result = {}
    for path in sorted((Path(repo) / "image/boards").glob("*/board.conf")):
        settings = dict(line.split("=", 1) for line in path.read_text().splitlines()
                        if line.strip() and not line.lstrip().startswith("#"))
        name = path.parent.name
        if settings.get("RELEASE", "1") not in ("0", "1"):
            raise ValueError(f"invalid RELEASE setting in {path}")
        if settings["BOARD"] != name:
            raise ValueError(f"board name mismatch in {path}")
        if not release or settings.get("RELEASE", "1") == "1":
            result[name] = settings
    return result


def matrix(repo, requested, *, release=False):
    boards = profiles(repo, release=release or requested in ("", "all"))
    if requested not in ("", "all"):
        if requested not in boards:
            raise ValueError(f"board {requested!r} is unavailable for this build")
        boards = {requested: boards[requested]}
    runners = {"amd64": "ubuntu-24.04", "arm64": "ubuntu-24.04-arm"}
    return {"include": [{"board": board, "runner": runners[p["ARCH"]], "arch": p["ARCH"]}
                        for board, p in boards.items()]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board")
    parser.add_argument("--release", action="store_true", help="select boards cleared for publication")
    args = parser.parse_args()
    try:
        print(json.dumps(matrix(Path(__file__).resolve().parents[1], args.board, release=args.release),
                         separators=(",", ":")))
    except ValueError as exc:
        sys.exit(str(exc))
