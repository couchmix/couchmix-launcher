"""Locate or install the pinned local simulator runtime when the simulator is used."""
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile

from kit import artifacts
from kit.artifacts import cache_dir as _cache
from kit.host import WINDOWS_REQUIREMENT, windows_arch

VERSION = "0.8.4"
RELEASE = "https://github.com/superradcompany/microsandbox/releases/download/v" + VERSION
# Upstream release assets contain the signed Mac binary or native Linux/Windows
# binary alongside its matching libkrunfw. All four archives have flat layouts.
BUNDLES = {
    "darwin-aarch64": "2fb3b4ef8f7b5564f9558f2e93a647f3aee23ed20eb63558717bd0509ee8f569",
    "linux-aarch64": "f5fde4a34c49e47aa4261787aab103fcb091023eec2c8992afb1bf8f36918472",
    "linux-x86_64": "1061fdaff3012ce365ba9bbaf2efeb065d2f0eb9666e4e91253412f9b18533c0",
    "windows-x86_64": "97172418b06260fde15eb3e40fa1de20e89407af9f7d86ee7abc4ed548ecf376",
}
HARDWARE = "Hardware deployment to a Pi 5 or ROCK 5C is available with --target console."


def windows_hypervisor_present():
    import ctypes
    from ctypes import wintypes
    try:
        dll = ctypes.WinDLL("WinHvPlatform.dll", winmode=0x0800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        query = dll.WHvGetCapability
        query.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        query.restype = ctypes.c_long
        present, written = wintypes.BOOL(), wintypes.DWORD()
        size = ctypes.sizeof(present)
        return (query(0, ctypes.byref(present), size, ctypes.byref(written)) == 0
                and written.value == size and bool(present.value))
    except (AttributeError, OSError):
        return False


def _native_arch(system):
    if system == "Windows":
        return windows_arch()
    arch = platform.machine().lower()
    if system == "Darwin" and arch == "x86_64":
        # Rosetta reports x86_64 in the translated Python process.
        try:
            if subprocess.check_output(["/usr/sbin/sysctl", "-in", "hw.optional.arm64"]).strip() == b"1":
                return "aarch64"
        except (OSError, subprocess.CalledProcessError):
            pass
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(arch, arch)


def _target():
    system = platform.system()
    arch = _native_arch(system)
    target = system.lower() + "-" + arch
    if system == "Windows" and arch != "x86_64":
        raise RuntimeError(WINDOWS_REQUIREMENT)
    if system == "Darwin" and arch != "aarch64":
        raise RuntimeError("The local simulator requires an Apple Silicon Mac. " + HARDWARE)
    if target not in BUNDLES:
        raise RuntimeError(f"The local simulator does not support {system} {arch}. " + HARDWARE)
    if system == "Linux" and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise RuntimeError("The local simulator requires KVM and read/write access to /dev/kvm. " + HARDWARE)
    if system == "Windows" and not windows_hypervisor_present():
        raise RuntimeError("The local simulator requires Windows Hypervisor Platform. Enable it in Windows Features "
                           "or run Enable-WindowsOptionalFeature -Online -FeatureName HypervisorPlatform -All in "
                           "elevated PowerShell, reboot, then run msb doctor. " + HARDWARE)
    return target


def virtualization():
    target = _target()
    if target.startswith("darwin-"):
        try:
            hv = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.hv_support"],
                                         stderr=subprocess.STDOUT, timeout=5)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError("Could not confirm Hypervisor.framework (HVF) support. Use an Apple Silicon Mac "
                               "with hardware virtualization available or deploy with --target console.") from error
        if hv.strip() != b"1":
            raise RuntimeError("HVF is unavailable. Use an Apple Silicon host with hardware virtualization.")
        return "Apple Silicon with Hypervisor.framework (HVF)"
    return target + (" with KVM" if target.startswith("linux-") else " with Windows Hypervisor Platform")


def sim_host_issue():
    try:
        virtualization()
    except RuntimeError as error:
        return str(error)
    return None


def _diagnose(program, command):
    result = subprocess.run([str(program), command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, encoding="utf-8", errors="replace", timeout=30,
                            env=dict(os.environ, MSB_BACKEND="local", NO_COLOR="1"))
    output = result.stdout
    if command == "doctor" or result.returncode:
        output += "\n" + result.stderr
    return result.returncode, output.strip()


def _check_doctor(status, output):
    if status:
        printable = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
        lines = ["".join(c for c in line if c.isprintable())[:320] for line in printable.splitlines()[-12:]]
        raise RuntimeError(f"msb doctor failed for the local simulator (exit {status}).\n"
                           + "\n".join(lines) + "\n" + HARDWARE)


def find_msb():
    """Return an absolute path to a usable pinned msb, or None."""
    return _resolve_msb(install_if_missing=False)


def ensure_msb(*, progress=None):
    """Install the pinned runtime if needed and return its verified path."""
    return _resolve_msb(install_if_missing=True, progress=progress)


def _resolve_msb(*, install_if_missing, progress=None):
    target = _target()
    suffix = ".zip" if target.startswith("windows-") else ".tar.gz"
    binary = "msb.exe" if suffix == ".zip" else "msb"
    digest = BUNDLES[target]
    cache = _cache() / "microsandbox"
    managed = cache / digest / binary
    home = Path(os.environ.get("MSB_HOME") or Path.home() / ".microsandbox")
    path = shutil.which(binary)
    candidates = [managed, home / "bin" / binary]
    if path:
        candidates.append(Path(path))
    try:
        for program in candidates:
            if not program.is_file():
                continue
            try:
                if _diagnose(program, "--version") != (0, "msb " + VERSION):
                    continue
                status, output = _diagnose(program, "doctor")
            except (OSError, subprocess.TimeoutExpired):
                if program == managed:
                    raise
                continue
            if status and program != managed:
                continue
            break
        else:
            if managed.parent.exists():
                raise RuntimeError(f"The cached microsandbox executable is missing or does not report msb {VERSION}. "
                                   f"Move {managed.parent} aside and run couchmix doctor --install.")
            if not install_if_missing:
                return None
            name = "microsandbox-" + target + suffix
            if progress is None:
                print(f"Installing microsandbox {VERSION} for the local simulator...", file=sys.stderr, flush=True)
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            options = {"progress": progress, "label": "microsandbox"} if progress else {}
            root = artifacts.install(cache, {"url": RELEASE + "/" + name, "sha256": digest}, **options)
            program = root / binary
            if _diagnose(program, "--version") != (0, "msb " + VERSION):
                raise RuntimeError(f"Installed {name} did not report microsandbox {VERSION}.")
            status, output = _diagnose(program, "doctor")
        _check_doctor(status, output)
        return str(program.resolve())
    except (OSError, ValueError, subprocess.TimeoutExpired, tarfile.TarError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Could not prepare microsandbox {VERSION}: {error}") from error
