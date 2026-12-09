"""Resolve the USB bootstrap tool and firmware for one board on this host."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

from cli_common import Fail, say
from .artifacts import _release_stream, cache_root
from .flash_tools_pins import RELEASE, SHA256

REPO = "couchmix/flash-tools"
LOADER = "rk3588_spl_loader_v1.22.114.bin"
PI_FILES = ("boot.img", "bootfiles.bin", "config.txt")


@dataclass(frozen=True)
class FlashTools:
    executable: Path
    payload: Path


def _target():
    os_name = {"darwin": "darwin", "linux": "linux", "win32": "windows"}.get(sys.platform)
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if not os_name or not arch:
        raise Fail(f"no Couchmix USB flash tools for {sys.platform} {machine}")
    return f"{os_name}-{arch}"


def cache_dir():
    return cache_root() / "flash-tools" / RELEASE


def _install(asset, dest, *, executable=False):
    """Only atomically install fully verified files. Cache hits also get checked."""
    expected = SHA256[asset]
    if dest.is_file() and not dest.is_symlink():
        with dest.open("rb") as cached:
            valid = hashlib.file_digest(cached, "sha256").hexdigest() == expected
        if valid:
            if executable:
                dest.chmod(0o700)
            return dest
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix="." + dest.name + "-")
    tmp = Path(name)
    try:
        say(f"Downloading {asset} …")
        with os.fdopen(fd, "wb") as output:
            digest = hashlib.sha256()
            with _release_stream(f"https://github.com/{REPO}/releases/download/{RELEASE}/{asset}") as response:
                for chunk in iter(lambda: response.read(1 << 20), b""):
                    if output.tell() + len(chunk) > 64 << 20:
                        raise Fail(f"flash tool asset {asset} exceeds its download size limit")
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != expected:
                raise Fail(f"SHA-256 mismatch for flash tool asset {asset}")
            output.flush()
            os.fsync(output.fileno())
        if executable:
            tmp.chmod(0o700)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def _override_file(directory, name, *, executable=False):
    path = Path(directory).expanduser().resolve() / name
    if not path.is_file() or (executable and not os.access(path, os.X_OK)):
        raise Fail(f"missing {'executable' if executable else 'file'} in COUCHMIX_FLASH_TOOLS_DIR: {path}")
    return path


def resolve(board):
    tool = {"pi5": "rpiboot", "rock5c": "rkdeveloptool", "opi5b": "rkdeveloptool"}[board]
    suffix = ".exe" if sys.platform == "win32" else ""
    override = os.environ.get("COUCHMIX_FLASH_TOOLS_DIR")
    if override:
        binary = _override_file(override, tool + suffix, executable=True)
        if board == "pi5":
            for filename in PI_FILES:
                _override_file(override, Path("mass-storage-gadget64") / filename)
            payload = binary.parent / "mass-storage-gadget64"
        else:
            payload = _override_file(override, LOADER)
        return FlashTools(binary, payload)

    root = cache_dir()
    _install("LICENSES.txt", root / "LICENSES.txt")
    if os.environ.get("COUCHMIX_FLASH_USE_PATH") == "1":
        location = shutil.which(tool)
        if not location:
            raise Fail(f"COUCHMIX_FLASH_USE_PATH=1 but {tool} was not found on PATH")
        binary = Path(location).resolve()
    else:
        target = _target()
        binary = _install(f"{tool}-{target}{suffix}", root / target / (tool + suffix), executable=True)
    if board == "pi5":
        payload = root / "mass-storage-gadget64"
        for filename in PI_FILES:
            _install("pi5-" + filename, payload / filename)
    else:
        payload = _install(LOADER, root / LOADER)
    return FlashTools(binary, payload)


def _driver_command(board, location):
    override = os.environ.get("COUCHMIX_FLASH_TOOLS_DIR")
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    if board == "pi5":
        for extension in ("cat", "inf"):
            name = f"rpiboot-winusb.{extension}"
            path = _override_file(override, name) if override else _install(name, cache_dir() / "drivers" / name)
        return [str(system32 / "pnputil.exe"), "/add-driver", str(path), "/install"]
    target = _target()
    asset = f"bind-rockusb-{target}.exe"
    path = (_override_file(override, "bind-rockusb.exe", executable=True) if override
            else _install(asset, cache_dir() / target / "bind-rockusb.exe", executable=True))
    return [str(path), "--location", location]


def _install_windows_driver(command):
    # PowerShell evaluates only fixed code. The executable and its arguments
    # are supplied separately, preserving Unicode, spaces and location-path '#'.
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    powershell = system32 / "WindowsPowerShell/v1.0/powershell.exe"
    env = {**os.environ, "COUCHMIX_DRIVER_COMMAND": command[0],
           "COUCHMIX_DRIVER_ARGS": subprocess.list2cmdline(command[1:])}
    script = ("$ErrorActionPreference='Stop'; "
              "$p=Start-Process -Verb RunAs -Wait -PassThru -FilePath $env:COUCHMIX_DRIVER_COMMAND "
              "-ArgumentList $env:COUCHMIX_DRIVER_ARGS -WorkingDirectory $env:SystemRoot; exit $p.ExitCode")
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", script], env=env)
    # pnputil may have staged the package while requesting a restart (3010)
    # or found no better driver (259). The caller must still observe WinUSB
    # bound at this same USB location before allowing the flash to proceed.
    pnputil = system32 / "pnputil.exe"
    if result.returncode and not (command[0] == str(pnputil) and result.returncode in (3010, 259)):
        raise Fail(f"Windows could not install WinUSB (installer exit {result.returncode})")
    return result.returncode


def ensure_windows_driver(selected):
    if sys.platform != "win32":
        return
    from .flash_host import DiscoveryPending, recovery_devices
    devices = recovery_devices()
    board = selected.board
    if len(devices) != 1 or (devices[0].board, devices[0].location) != (board, selected.location):
        raise Fail(f"connect exactly the selected {board} at its original USB port before installing the driver")
    device = devices[0]
    if not device.needs_driver:
        return
    command = _driver_command(board, device.location)
    if recovery_devices() != devices:
        raise Fail("USB recovery device changed before driver installation")
    say(f"Windows needs its WinUSB driver for {board}. Approve the driver installation prompt.")
    code = _install_windows_driver(command)
    for _ in range(20):
        try:
            found = recovery_devices()
        except DiscoveryPending:
            found = []  # The OS is still re-enumerating after the driver change.
        if found and (len(found) != 1 or (found[0].board, found[0].location) != (board, device.location)):
            raise Fail("USB recovery device changed during driver installation")
        if found and not found[0].needs_driver:
            return
        time.sleep(0.5)
    if code == 3010:
        raise Fail("Windows requested a restart before binding WinUSB. Restart, reconnect in recovery mode and retry.")
    raise Fail("Windows has not bound WinUSB yet. Reconnect the board in recovery mode and retry.")
