#!/usr/bin/env python3
"""Render both release installers after building DIST_DIR/couchmix.pyz."""
import argparse
import hashlib
from pathlib import Path
import re


def render(tag, dist):
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)+(?:[-+][A-Za-z0-9.-]+)?", tag):
        raise ValueError("expected a versioned release tag such as v1.2.3")
    digest = hashlib.sha256((dist / "couchmix.pyz").read_bytes()).hexdigest()
    for name in ("install.sh", "install.ps1"):
        template = Path(__file__).with_name(name).read_text(encoding="utf-8")
        result = template.replace("@COUCHMIX_TAG@", tag).replace("@COUCHMIX_SHA256@", digest)
        target = dist / name
        with target.open("w", encoding="utf-8", newline="\n") as out:
            out.write(result)
        if name == "install.sh":
            target.chmod(0o755)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--dist-dir", type=Path, required=True)
    args = parser.parse_args()
    render(args.tag, args.dist_dir)
