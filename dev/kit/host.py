"""Host detection for Couchmix development tools."""

WINDOWS_REQUIREMENT = "Couchmix on Windows requires an x64 (AMD64) host."


def diagnostic(output):
    """Keep helper diagnostics readable and safe to replay on a terminal."""
    return "\n".join("".join(c for c in line if c.isprintable())
                     for line in output.decode("utf-8", "replace").expandtabs().splitlines()).strip()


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
