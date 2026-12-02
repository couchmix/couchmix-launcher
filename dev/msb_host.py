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

from sdk import artifacts
from sdk.toolchain import _cache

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
    arch = platform.machine().lower()
    if system == "Windows":
        # An x64 Python can run under emulation on Windows ARM64.
        import ctypes
        try:
            query = ctypes.windll.kernel32.IsWow64Process2
            query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
            process, native = ctypes.c_ushort(), ctypes.c_ushort()
            if query(-1, ctypes.byref(process), ctypes.byref(native)):
                return {0xaa64: "aarch64", 0x8664: "x86_64"}.get(native.value, "unknown")
        except (AttributeError, OSError):
            pass
        arch = os.environ.get("PROCESSOR_ARCHITEW6432", arch).lower()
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
    if system == "Windows" and arch == "aarch64":
        raise RuntimeError("The Windows ARM64 simulator is deferred pending native WHP verification. " + HARDWARE)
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


def sim_host_issue():
    try:
        _target()
    except RuntimeError as error:
        return str(error)
    return None


def _diagnose(program, command):
    result = subprocess.run([str(program), command], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", timeout=30,
                            env=dict(os.environ, MSB_BACKEND="local", NO_COLOR="1"))
    return result.returncode, result.stdout.strip()


def ensure_msb(install=False, interactive=False):
    """Return an absolute path to msb after version and local doctor checks."""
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
            if program.is_file() and _diagnose(program, "--version") == (0, "msb " + VERSION):
                break
        else:
            if interactive and not install:
                print(f"Install microsandbox {VERSION} for the local simulator? [y/N] ", end="", file=sys.stderr,
                      flush=True)
                try:
                    install = input().strip().lower() in ("y", "yes")
                except EOFError:
                    pass
            if not install:
                raise RuntimeError(f"The local simulator needs microsandbox {VERSION}. "
                                   "Run couchmix up --install-msb to install the pinned runtime. " + HARDWARE)
            name = "microsandbox-" + target + suffix
            cache.mkdir(mode=0o700, parents=True, exist_ok=True)
            root = artifacts.install(cache, {"url": RELEASE + "/" + name, "sha256": digest})
            program = root / binary
            if _diagnose(program, "--version") != (0, "msb " + VERSION):
                raise RuntimeError(f"Installed {name} did not report microsandbox {VERSION}.")
        status, output = _diagnose(program, "doctor")
        if status:
            printable = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", output)
            lines = ["".join(c for c in line if c.isprintable())[:320] for line in printable.splitlines()[-12:]]
            raise RuntimeError(f"msb doctor failed for the local simulator (exit {status}).\n"
                               + "\n".join(lines) + "\n" + HARDWARE)
        return str(program.resolve())
    except (OSError, ValueError, subprocess.TimeoutExpired, tarfile.TarError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"Could not prepare microsandbox {VERSION}: {error}") from error
