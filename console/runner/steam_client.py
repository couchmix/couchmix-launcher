"""First online Steam launch, initiated by the player's Open Steam action.

Debian's steam-installer presents a mouse-only GTK confirmation before downloading
its pinned bootstrap. Couchmix supplies that first bootstrap, then lets the
packaged launcher own Steam updates, desktop integration, and client arguments.
"""
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library.steam import install_root

LAUNCHER = Path("/usr/games/steam")
REQUIRED = ("steam.sh", "ubuntu12_32/steam", "ubuntu12_32/steam-runtime/run.sh", "ubuntu12_32/steam-runtime/setup.sh")


def bootstrap(root, launcher=LAUNCHER):
    if all(os.access(root / name, os.X_OK) for name in REQUIRED):
        return
    # Use the version and digest the installed Debian package authenticates.
    metadata = launcher.read_text()
    version = re.search(r'^version="([0-9.]+)"$', metadata, re.M)
    digest = re.search(r'^sha256="([a-f0-9]{64})"$', metadata, re.M)
    if not version or not digest:
        raise ValueError("Steam installer metadata is unavailable. Update the console image.")
    root.mkdir(parents=True, exist_ok=True)
    url = f"https://repo.steampowered.com/steam/archive/beta/steam_{version[1]}.tar.gz"
    with tempfile.TemporaryDirectory(dir=root, prefix=".bootstrap-") as tmp:
        folder = Path(tmp)
        archive = folder / "installer.tar.gz"
        print("Downloading Steam…", flush=True)
        with urllib.request.urlopen(url, timeout=45) as response, archive.open("wb") as dest:
            shutil.copyfileobj(response, dest)
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest[1]:
                raise ValueError("Steam bootstrap checksum did not match the Debian package.")
        with tarfile.open(archive) as outer:
            with outer.extractfile("steam-launcher/bootstraplinux_ubuntu12_32.tar.xz") as source, \
                    (folder / "bootstrap.tar.xz").open("wb") as out:
                shutil.copyfileobj(source, out)
        with tarfile.open(folder / "bootstrap.tar.xz") as contents:
            contents.extractall(root, filter="data")
        os.replace(folder / "bootstrap.tar.xz", root / "bootstrap.tar.xz")
        print("Starting Steam…", flush=True)
    # Debian also downloads matching desktop metadata and records its version
    # on initial startup. Its normal wrapper manages this and subsequent upgrades.


if __name__ == "__main__":
    root = install_root()
    bootstrap(root)
    # The Valve layout is also supported on previously provisioned machines.
    # Point Debian's documented control path to that existing client.
    if root == Path.home() / ".local/share/Steam":
        control = Path.home() / ".steam"
        control.mkdir(exist_ok=True)
        link = control / "steam"
        if not link.exists() and not link.is_symlink():
            link.symlink_to(root, target_is_directory=True)
    os.execv(LAUNCHER, [str(LAUNCHER), *sys.argv[1:]])
