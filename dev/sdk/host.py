"""Host detection for native SDK helpers."""
import platform
import subprocess
import sys

WINDOWS_REQUIREMENT = "Couchmix on Windows requires an x64 (AMD64) host."


def diagnostic(output):
    """Keep helper diagnostics readable and safe to replay on a terminal."""
    return "\n".join("".join(c for c in line if c.isprintable())
                     for line in output.decode("utf-8", "replace").expandtabs().splitlines()).strip()


def build_host_helper(name, command, cwd):
    # Zig renders its own progress display when it inherits a terminal.
    result = subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        detail = diagnostic(result.stdout[-8192:])
        raise RuntimeError(f"could not build {name} (exit {result.returncode})\n{detail}".rstrip())


def macos_helper_target():
    if sys.platform != "darwin":
        return []
    # Zig 0.15 selects Apple's active SDK for an implicit native target. Its
    # Mach-O linker cannot use newer SDK stubs. An explicit Darwin target uses
    # Zig's bundled headers and libSystem.tbd, even on a Mac without Xcode.
    arch = platform.machine().lower()
    if arch == "arm64":
        arch = "aarch64"
    return ["-target", arch + "-macos.11.0"]


def windows_arch():
    import ctypes
    try:
        query = ctypes.windll.kernel32.IsWow64Process2
        query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
        process, native = ctypes.c_ushort(), ctypes.c_ushort()
        if query(-1, ctypes.byref(process), ctypes.byref(native)):
            return {0xaa64: "aarch64", 0x8664: "x86_64"}.get(native.value, "unknown")
    except (AttributeError, OSError):
        pass
    return "unknown"
