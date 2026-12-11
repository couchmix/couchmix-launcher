"""Install only the Electron bundle pinned in the running Couchmix slot."""
import errno
import fcntl
import hashlib
import io
import json
import logging
import os
import re
import stat
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

from runner import architecture, saves, web_runtime_pins as pins
from updater import releases

from . import archives
from .game_data import remove_tree
from .github import ReleaseError

PROGRAMS = {"couchmix-web", "electron", "chrome_crashpad_handler", "resources/app/pads"}
REQUIRED = PROGRAMS | {"libffmpeg.so", "resources/app/package.json", "resources/app/main.cjs",
                       "resources/app/server.cjs", "resources/app/pads.cjs", "resources/app/preload.cjs"}
MARKER = ".sha256"


def _pin():
    return pins.ASSETS[architecture.host_arch()]


def _destination(directory):
    return directory / f"{pins.RELEASE}-{_pin()['sha256'][:12]}"


def _check_files(path):
    for folder in (path, path / "resources", path / "resources/app"):
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise ValueError("Invalid runtime directory.")
    for name in REQUIRED:
        file = path / name
        if not stat.S_ISREG(file.lstat().st_mode) or (name in PROGRAMS and not os.access(file, os.X_OK)):
            raise ValueError(f"Invalid web runtime file {name}.")


def installed(directory):
    """A quick launch check. Only a verified, fsynced tree gets published."""
    path = _destination(directory)
    try:
        _check_files(path)
        marker = path / MARKER
        if not stat.S_ISREG(marker.lstat().st_mode) or marker.stat().st_size != 64:
            return None
        if marker.read_bytes() != _pin()["sha256"].encode():
            return None
    except (OSError, ValueError):
        return None
    return path


def _confirmed(system=Path("/")):
    # Only a positive match to the root updater's committed journal permits GC.
    # Unknown state (including a dev machine) leaves previous pins intact.
    try:
        if (system / "run/couchmix-update-trial").exists() or (system / "run/couchmix-dev-override").exists():
            return False
        lines = (system / "etc/couchmix-release").read_text().splitlines()
        current = dict(line.split("=", 1) for line in lines if "=" in line)
        state = json.loads((system / "data/system/updater/state.json").read_bytes())
        return (current.get("LAYOUT") == "ab" and current.get("SLOT") in ("A", "B")
                and isinstance(state, dict) and state.get("state") == "idle"
                and state.get("target_slot") == current["SLOT"]
                and state.get("target_version") == current["VERSION"]
                and state.get("target_revision") == current["REVISION"])
    except (OSError, ValueError, KeyError):
        return False


@contextmanager
def _lock(directory, *, wait):
    # A Local Dev upload and a supervisor download can be separate processes.
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def collect(directory):
    """Recover abandoned stages and retire superseded pins outside a trial."""
    try:
        with _lock(directory, wait=False):
            active = installed(directory)
            retire = active is not None and _confirmed()
            for path in directory.iterdir():
                if path.is_symlink() or path == active:
                    continue
                if path.name.startswith(".stage-") and path.is_dir():
                    remove_tree(path)
                elif (retire and re.fullmatch(r"web-runtime-v[0-9]+-[0-9a-f]{12}", path.name)
                      and (path / MARKER).is_file()):
                    remove_tree(path)
                elif retire and re.fullmatch(r"[0-9a-f]{64}\.part", path.name):
                    path.unlink()
    except (BlockingIOError, FileNotFoundError):
        pass
    except OSError as error:
        logging.warning("Could not clean up old web runtimes: %s", error)


def _extract(source, stage, pin):
    remaining = pin["unpacked_size"]
    tree = archives.Extraction(stage)
    tree.require_space(remaining)
    with subprocess.Popen(["zstd", "-dq", "--stdout"], stdin=source, stdout=subprocess.PIPE) as decoder:
        try:
            with tarfile.open(mode="r|", fileobj=decoder.stdout, tarinfo=archives.TarEntry) as archive:
                for entry in archive:
                    if entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or entry.sparse is not None:
                        raise ValueError("Only regular files are allowed in a runtime bundle.")
                    remaining -= entry.size
                    if remaining < 0:
                        raise ValueError("Runtime exceeds the pinned unpacked size.")
                    tree.add(entry.name, "file", entry.size, entry.name in PROGRAMS, archive.extractfile(entry))
            while decoder.stdout.read(1 << 20):
                pass  # Consume tar padding and check the zstd checksum at EOF.
            if decoder.wait() or remaining:
                raise ValueError("Incomplete runtime bundle.")
        finally:
            decoder.stdout.close()
            if decoder.poll() is None:
                decoder.kill()
    _check_files(stage)
    digest = pin["sha256"].encode()
    tree.add(MARKER, "file", len(digest), False, io.BytesIO(digest))
    tree.finish()


def _install(directory, client, progress, archive):
    pin = _pin()

    def report(fraction):
        if progress:
            progress("web_runtime", round(fraction * pin["size"]), pin["size"])

    report(0)
    if archive is None:
        url = f"https://github.com/{pins.REPO}/releases/download/{pins.RELEASE}/{pin['asset']}"
        # A digest-specific partial survives a lost connection or cancelled launch.
        source = releases.download(client, url, directory, pin, lambda: False, report,
                                   keep_free=saves.DISK_RESERVE + pin["unpacked_size"], retry_delay=0.5)
    else:
        source = Path(archive)
    destination = _destination(directory)
    with tempfile.TemporaryDirectory(dir=directory, prefix=".stage-") as temp:
        stage = Path(temp)
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != pin["size"]:
                raise ValueError("Invalid web runtime file or size.")
            if archive is not None and hashlib.file_digest(stream, "sha256").hexdigest() != pin["sha256"]:
                raise ValueError("Web runtime checksum mismatch.")
            stream.seek(0)
            _extract(stream, stage, pin)
            if os.fstat(stream.fileno()).st_ctime_ns != info.st_ctime_ns:
                raise ValueError("The runtime bundle changed during installation.")
        report(1)
        if destination.is_symlink() or destination.is_file():
            destination.unlink()
        elif destination.exists():
            remove_tree(destination)  # A damaged copy of this exact pin.
        os.replace(stage, destination)
        for path in (directory, directory.parent, directory.parent.parent):
            saves.fsync_dir(path)
    if archive is None:
        source.unlink()
    return destination


def ensure(directory, client, progress=None, *, archive=None):
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with _lock(directory, wait=True):
            path = installed(directory) or _install(directory, client, progress, archive)
        collect(directory)
        return path
    except ReleaseError as error:
        if error.kind == "cancelled":
            raise
        if error.kind == "offline":
            raise ReleaseError("web_runtime_offline", "Connect to the internet to download the web runtime.") from error
        raise ReleaseError("web_runtime_failed", f"Could not download the web runtime. {error}") from error
    except (OSError, ValueError, EOFError, tarfile.TarError) as error:
        if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT):
            raise ReleaseError("no_space", "Insufficient space for the web runtime.") from error
        raise ReleaseError("web_runtime_failed", f"Could not install the web runtime. {error}") from error
