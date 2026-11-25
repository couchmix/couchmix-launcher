#!/usr/bin/env python3
"""Fetch and verify unmodified official Godot editor and export templates."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(kinds=("editor", "templates"), template_arch="arm64"):
    pin = json.loads((HERE / "pin.json").read_text())
    cache = Path(os.environ.get("COUCHMIX_GODOT_CACHE", "/tmp/couchmix-godot")) / pin["release"]
    cache.mkdir(parents=True, exist_ok=True)
    for kind in kinds:
        artifact = pin[kind]
        archive = cache / artifact["file"]
        if not archive.exists():
            url = f'https://github.com/{pin["repository"]}/releases/download/{pin["release"]}/{artifact["file"]}'
            partial = archive.with_name(archive.name + ".part")
            subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "3", "--connect-timeout", "30",
                            "--output", str(partial), url], check=True)
            if sha256(partial) != artifact["sha256"]:
                raise ValueError(f"SHA-256 mismatch: {partial}")
            partial.replace(archive)
        if sha256(archive) != artifact["sha256"]:
            raise ValueError(f"SHA-256 mismatch: {archive}; remove it and fetch again")
        with zipfile.ZipFile(archive) as bundle:
            members = ([f'Godot_v{pin["version"]}-stable_linux.arm64'] if kind == "editor" else
                       [f"templates/linux_release.{template_arch}"])
            for member in members:
                destination = cache / Path(member).name
                # Extract from the checked archive every time; never trust a stale binary.
                with bundle.open(member) as source, tempfile.NamedTemporaryFile(dir=cache, delete=False) as target:
                    shutil.copyfileobj(source, target)
                    temporary = Path(target.name)
                temporary.chmod(0o755)
                temporary.replace(destination)
    return cache


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates-only", action="store_true")
    parser.add_argument("--template-arch", choices=("arm64", "x86_64"), default="arm64")
    args = parser.parse_args()
    print(fetch(("templates",) if args.templates_only else ("editor", "templates"), args.template_arch))
