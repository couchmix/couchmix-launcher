#!/usr/bin/env python3
"""Fetch and verify unmodified official Godot 4.7.2 ARM64 editor and export templates."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _try_seed_from_shared_cache(archive: Path, expected_sha256: str, release: str) -> bool:
    shared_roots = []
    env_shared = os.environ.get("COUCHMIX_GODOT_CACHE")
    if env_shared:
        shared_roots.append(Path(env_shared))
    shared_roots.append(Path("/tmp/couchmix-godot"))
    for root in shared_roots:
        candidate = root / release / archive.name
        if candidate.is_file() and candidate.resolve() != archive.resolve():
            try:
                if sha256(candidate) == expected_sha256:
                    with tempfile.NamedTemporaryFile(dir=archive.parent, prefix=archive.name + ".", suffix=".seed", delete=False) as tmp:
                        tmp_path = Path(tmp.name)
                    shutil.copyfile(candidate, tmp_path)
                    tmp_path.replace(archive)
                    return True
            except OSError:
                continue
    return False


def fetch() -> Path:
    pin = json.loads((HERE / "pin.json").read_text())
    base = Path(os.environ.get("COUCHMIX_GODOT_BENCH_CACHE", "/tmp/couchmix-godot-bench/cache"))
    cache = base / pin["release"]
    cache.mkdir(parents=True, exist_ok=True)
    for kind in ("editor", "templates"):
        artifact = pin[kind]
        archive = cache / artifact["file"]
        if not archive.exists():
            if not _try_seed_from_shared_cache(archive, artifact["sha256"], pin["release"]):
                url = f'https://github.com/{pin["repository"]}/releases/download/{pin["release"]}/{artifact["file"]}'
                with tempfile.NamedTemporaryFile(dir=cache, prefix=archive.name + ".", suffix=".part", delete=False) as tmp:
                    partial = Path(tmp.name)
                try:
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
                            url,
                        ],
                        check=True,
                    )
                    if sha256(partial) != artifact["sha256"]:
                        raise ValueError(f"SHA-256 mismatch: {partial}")
                    partial.replace(archive)
                except Exception:
                    partial.unlink(missing_ok=True)
                    raise
        if sha256(archive) != artifact["sha256"]:
            raise ValueError(f"SHA-256 mismatch: {archive}; remove it and fetch again")
        with zipfile.ZipFile(archive) as bundle:
            members = (
                [f'Godot_v{pin["version"]}-stable_linux.arm64']
                if kind == "editor"
                else ["templates/linux_release.arm64", "templates/linux_debug.arm64"]
            )
            for member in members:
                destination = cache / Path(member).name
                if destination.is_file():
                    continue
                with bundle.open(member) as source, tempfile.NamedTemporaryFile(dir=cache, delete=False) as target:
                    shutil.copyfileobj(source, target)
                    temporary = Path(target.name)
                temporary.chmod(0o755)
                temporary.replace(destination)
    return cache


if __name__ == "__main__":
    print(fetch())
