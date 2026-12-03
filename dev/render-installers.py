#!/usr/bin/env python3
"""Render release installers and the Homebrew formula after building DIST_DIR/couchmix.pyz."""
import argparse
import hashlib
from pathlib import Path
import re
from kit_source import DEFAULT_REPOSITORY, INSTALLERS, installer_bytes


def render(tag, dist, repository=DEFAULT_REPOSITORY):
    if not re.fullmatch(r"v?[0-9]+(?:\.[0-9]+)+(?:[-+][A-Za-z0-9.-]+)?", tag):
        raise ValueError("expected a versioned release tag such as v1.2.3")
    digest = hashlib.sha256((dist / "couchmix.pyz").read_bytes()).hexdigest()
    for name in INSTALLERS:
        target = dist / name
        target.write_bytes(installer_bytes(name, tag, digest, repository))
        if name == "install.sh":
            target.chmod(0o755)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--dist-dir", type=Path, required=True)
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY)
    args = parser.parse_args()
    render(args.tag, args.dist_dir, args.repository)
