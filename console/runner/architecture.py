"""Native game ABIs shared by the runner, store and developer kit."""
from dataclasses import dataclass
import platform


@dataclass(frozen=True)
class Architecture:
    aliases: tuple
    machine: int
    interp: str
    page_size: int


PROFILES = {
    "arm64": Architecture(("aarch64", "arm64"), 183, "/lib/ld-linux-aarch64.so.1", 16384),
    "amd64": Architecture(("x86_64", "amd64", "x64"), 62, "/lib64/ld-linux-x86-64.so.2", 4096),
}


def normalize_arch(name):
    for arch, abi in PROFILES.items():
        if isinstance(name, str) and name.lower() in abi.aliases:
            return arch
    raise ValueError(f"unsupported game architecture {name!r}; choose arm64 or amd64")


def host_arch():
    return normalize_arch(platform.machine())
