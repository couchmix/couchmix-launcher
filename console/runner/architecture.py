"""Native game ABIs and release targets shared by the runner, store and developer kit."""
from dataclasses import dataclass
import platform
import re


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


OTHER_OS_WORD = re.compile(
    r"android|darwin|mac(?:osx?)?|osx|apple|ios|win(?:dows)?(?:32|64|10|11)?|"
    r"mswin(?:32|64)?|cygwin(?:32|64)?|msys(?:2|32|64)?|mingw(?:32|64)?|msvc|haiku|solaris|sunos|"
    r"(?:free|open|net|dragonfly|midnight|ghost)?bsd", re.I,
)
OTHER_OS = re.compile(rf"(?<![a-z0-9])(?:{OTHER_OS_WORD.pattern})(?![a-z0-9])", re.I)

# Accept Linux tokens anywhere in the name, including traditional linuxarm64
# suffixes and GNU triplets. Older ARM console releases used bare "aarch64".
_ARCH_WORDS = {
    arch: re.compile(rf"(?<![a-z0-9])(?:linux)?(?:{'|'.join(abi.aliases)})(?![a-z0-9])", re.I)
    for arch, abi in PROFILES.items()
}
LINUX = re.compile(r"(?<![a-z0-9])linux(?:aarch64|arm64|x86_64|amd64|x64)?(?![a-z0-9])", re.I)
LEGACY_ARM = re.compile(r"(?<![a-z0-9])aarch64(?![a-z0-9])", re.I)
WEB = re.compile(r"-(?:web|html5)\.(?:tar\.gz|zip)\Z", re.I)


def asset_arch(name):
    if not isinstance(name, str) or OTHER_OS.search(name):
        return None
    if not LINUX.search(name) and not LEGACY_ARM.search(name):
        return None
    matches = [arch for arch, pattern in _ARCH_WORDS.items() if pattern.search(name)]
    return matches[0] if len(matches) == 1 else None


def asset_target(name):
    """A web suffix identifies a portable release, never a host ABI.

    Requiring the suffix leaves native games named e.g. paint-web-linux-amd64
    alone. Reject conflicting targets instead of guessing which one was meant.
    """
    if isinstance(name, str) and WEB.search(name):
        if OTHER_OS.search(name) or any(pattern.search(name) for pattern in _ARCH_WORDS.values()):
            return None
        return "web"
    return asset_arch(name)
