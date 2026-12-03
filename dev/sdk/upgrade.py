"""Upgrade a release zipapp in place from its pinned GitHub repository."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

from .artifacts import _release_stream


def upgrade(app):
    app = Path(app).resolve()
    with zipfile.ZipFile(app) as archive:
        current = archive.read("sdk/kit-version.txt").decode("ascii").strip()
        pin = json.loads(archive.read("sdk/sysroot.json"))
    source = re.fullmatch(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/releases/download/[^/]+/[^/]+", pin["url"])
    if not source:
        raise ValueError("the installed kit does not identify its release repository")
    repository = source[1]
    with _release_stream(f"https://api.github.com/repos/{repository}/releases/latest") as response:
        release = json.load(response)
    if not isinstance(release, dict):
        raise ValueError("unexpected GitHub release response")
    # GitHub's latest endpoint selects stable releases. Keep a newer candidate
    # installed when it is being tested ahead of the current stable version.
    tag = release.get("tag_name")
    latest = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+)", tag) if isinstance(tag, str) else None
    if not latest:
        raise ValueError(f"unexpected latest release tag {tag!r}")
    installed = re.fullmatch(r"([0-9]+\.[0-9]+\.[0-9]+)(?:-[0-9A-Za-z.-]+)?", current)
    if current == latest[1] or (installed and tuple(map(int, installed[1].split("."))) >
                                tuple(map(int, latest[1].split(".")))):
        return f"Couchmix {current} is up to date."
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ValueError(f"{tag} release has no asset list")
    asset = next((entry for entry in assets if isinstance(entry, dict) and entry.get("name") == "couchmix.pyz"), {})
    digest = asset.get("digest") or ""
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError(f"{tag} has no verified couchmix.pyz asset")
    url = f"https://github.com/{repository}/releases/download/{tag}/couchmix.pyz"
    with tempfile.TemporaryDirectory(dir=app.parent) as work:
        staged = Path(work) / "couchmix.pyz"
        checksum = hashlib.sha256()
        with _release_stream(url) as response, staged.open("wb") as dest:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                checksum.update(chunk)
                dest.write(chunk)
        if "sha256:" + checksum.hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {tag} couchmix.pyz")
        with zipfile.ZipFile(staged) as archive:
            if archive.read("sdk/kit-version.txt").decode("ascii").strip() != latest[1]:
                raise ValueError(f"downloaded kit version does not match {tag}")
        staged.chmod(stat.S_IMODE(app.stat().st_mode))
        os.replace(staged, app)
    return f"Upgraded Couchmix from {current} to {latest[1]}."
