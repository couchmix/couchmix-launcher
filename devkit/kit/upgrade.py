"""Upgrade a release zipapp in place from its pinned GitHub repository."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

from .artifacts import _release_stream
from . import uninstall as _uninstall


def _is_managed(app):
    """(is_managed, installer_name, extra_env) for app."""
    if os.name == "nt":
        localappdata = os.environ.get("LOCALAPPDATA")
        if not localappdata:
            return False, "install.ps1", {}
        managed = Path(localappdata) / "couchmix" / "couchmix.pyz"
        return _uninstall._same_path(app, managed), "install.ps1", {}
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    managed = data / "couchmix" / "couchmix.pyz"
    if _uninstall._same_path(app, managed):
        return True, "install.sh", {}
    wrapper = Path.home() / ".local/bin/couchmix"
    target = _uninstall._wrapper_target(wrapper) if _uninstall._exists_or_symlink(wrapper) else None
    if (target is not None and _uninstall._same_path(app, target)
            and app.name == "couchmix.pyz" and app.parent.name == "couchmix"):
        return True, "install.sh", {"XDG_DATA_HOME": str(app.parent.parent)}
    return False, "install.sh", {}


def upgrade(app):
    app = Path(app).resolve()
    with zipfile.ZipFile(app) as archive:
        current = archive.read("kit/version.txt").decode("ascii").strip()
        repository = archive.read("kit/repository.txt").decode("ascii").strip()
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", repository)
            or repository.partition("/")[2] in (".", "..")):
        raise ValueError("the installed kit does not identify its release repository")
    # Read the full stream before parsing JSON so curl fallback failures
    # surface their exit code and stderr instead of JSONDecodeError.
    with _release_stream(f"https://api.github.com/repos/{repository}/releases/latest") as response:
        payload = response.read()
    release = json.loads(payload)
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
    # A portable zipapp can live anywhere. Only the managed installation
    # owns the platform wrapper and the installer's versioned Python runtime.
    managed, installer, extra_env = _is_managed(app)
    name = installer if managed else "couchmix.pyz"
    asset = next((entry for entry in assets if isinstance(entry, dict) and entry.get("name") == name), {})
    digest = asset.get("digest") or ""
    if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
        raise ValueError(f"{tag} has no verified {name} asset")
    url = f"https://github.com/{repository}/releases/download/{tag}/{name}"
    with tempfile.TemporaryDirectory(dir=app.parent) as work:
        staged = Path(work) / name
        checksum = hashlib.sha256()
        with _release_stream(url) as response, staged.open("wb") as dest:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                checksum.update(chunk)
                dest.write(chunk)
        if "sha256:" + checksum.hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {tag} {name}")
        if name == installer:
            # The installer also regenerates shell completions from the new
            # kit (completion --install), so removed commands drop out.
            if os.name == "nt":
                system_root = os.environ.get("SystemRoot") or r"C:\Windows"
                powershell = Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                command = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", staged]
            else:
                command = ["/bin/sh", staged]
            env = dict(os.environ)
            env.pop("COUCHMIX_ARTIFACT_DIR", None)
            env.update(extra_env)
            result = subprocess.run(command, env=env)
            if result.returncode:
                raise RuntimeError(f"{name} exited with status {result.returncode}")
            return f"Upgraded Couchmix from {current} to {latest[1]}."
        with zipfile.ZipFile(staged) as archive:
            if archive.read("kit/version.txt").decode("ascii").strip() != latest[1]:
                raise ValueError(f"downloaded kit version does not match {tag}")
        staged.chmod(stat.S_IMODE(app.stat().st_mode))
        os.replace(staged, app)
    return f"Upgraded Couchmix from {current} to {latest[1]}."
