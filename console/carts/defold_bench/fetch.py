#!/usr/bin/env python3
"""Fetch and verify unmodified official Defold bob.jar and arm64-linux engine binaries."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(variant: str = "release") -> Path:
    pin = json.loads((HERE / "pin.json").read_text())
    cache = Path(os.environ.get("COUCHMIX_DEFOLD_CACHE", "/tmp/couchmix-defold")) / pin["release"]
    cache.mkdir(parents=True, exist_ok=True)
    keys = ["bob", "dmengine_release" if variant == "release" else "dmengine_debug"]
    for key in keys:
        artifact = pin[key]
        destination = cache / artifact["file"]
        if not destination.exists():
            partial = destination.with_name(destination.name + ".part")
            subprocess.run(
                [
                    "curl",
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--location",
                    "--retry",
                    "3",
                    "--connect-timeout",
                    "30",
                    "--output",
                    str(partial),
                    artifact["url"],
                ],
                check=True,
            )
            if sha256(partial) != artifact["sha256"]:
                partial.unlink(missing_ok=True)
                raise ValueError(f"SHA-256 mismatch for downloaded {artifact['file']}: {partial}")
            if key != "bob":
                partial.chmod(0o755)
            partial.replace(destination)
        if sha256(destination) != artifact["sha256"]:
            raise ValueError(f"SHA-256 mismatch: {destination}; remove it and fetch again")
        if key != "bob":
            destination.chmod(0o755)
    return cache


if __name__ == "__main__":
    print(fetch())
