"""Supported native game ABIs, shared by the runner, store and developer kit."""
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
    r"android|darwin|macos|osx|ios|win(?:32|64|dows)?|mingw(?:32|64)?|msvc|(?:free|open|net|dragonfly|midnight|ghost)?bsd",
    re.I,
)
OTHER_OS = re.compile(rf"(?<![a-z0-9])(?:{OTHER_OS_WORD.pattern})(?![a-z0-9])", re.I)

# A bare aarch64 or x86_64 historically identifies a native Linux executable.
# Shorter marketing names such as x64 need a Linux marker. Track bare ABI
# words separately so mixed/ambiguous names cannot accidentally match one ABI.
_ASSET_PATTERNS = {}
_ARCH_WORDS = {}
for _name, _abi in PROFILES.items():
    _aliases = "(?:" + "|".join(_abi.aliases) + ")"
    _linux = rf"linux[-_.]?{_aliases}|{_aliases}[-_.]linux|{_abi.aliases[0]}"
    _ASSET_PATTERNS[_name] = re.compile(rf"(?<![a-z0-9])(?:{_linux})(?![a-z0-9])", re.I)
    _ARCH_WORDS[_name] = re.compile(rf"(?<![a-z0-9]){_aliases}(?![a-z0-9])", re.I)


def asset_arch(name):
    if not isinstance(name, str) or OTHER_OS.search(name):
        return None
    matches = {arch for arch, pattern in _ASSET_PATTERNS.items() if pattern.search(name)}
    if len(matches) != 1:
        return None
    match = matches.pop()
    if any(pattern.search(name) for arch, pattern in _ARCH_WORDS.items() if arch != match):
        return None
    return match
