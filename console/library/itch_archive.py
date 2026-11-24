"""Format and entry-point selection shared by itch.io discovery and installation."""

import posixpath

# Extension -> (runtime, adapter, priority)
DIRECT_EXTENSIONS = {
    ".cmx": ("couchmix-1", "cmx", 100),
    ".gba": ("couchmix-libretro", "libretro-gba", 85),
    ".gbc": ("couchmix-libretro", "libretro-gbc", 84),
    ".gb": ("couchmix-libretro", "libretro-gb", 83),
    ".nes": ("couchmix-libretro", "libretro-nes", 82),
    ".sfc": ("couchmix-libretro", "libretro-snes", 81),
    ".smc": ("couchmix-libretro", "libretro-snes", 80),
    ".tic": ("couchmix-tic80", "tic80", 75),
    ".love": ("couchmix-love", "love", 74),
}


def native_candidates(paths):
    matches = []
    for path in paths:
        ext = posixpath.splitext(path.lower())[1]
        if ext in DIRECT_EXTENSIONS and ext != ".cmx" and "__macosx/" not in path.lower():
            matches.append(path)
    return sorted(matches)


def native_member(matches, filename, wanted_adapter=None):
    """Find the supported payload an installer can select unambiguously."""
    preferred = [p for p in matches if DIRECT_EXTENSIONS[posixpath.splitext(p.lower())[1]][1] == wanted_adapter]
    if preferred:
        matches = preferred
    if len(matches) == 1:
        return matches[0]
    exts = {posixpath.splitext(p.lower())[1] for p in matches}
    adapters = {DIRECT_EXTENSIONS[e][1] for e in exts}
    if len(adapters) == 1 and next(iter(adapters)).startswith("libretro-"):
        stem = posixpath.splitext(posixpath.basename(filename.lower()))[0]
        named = [p for p in matches if posixpath.basename(p.lower()) == stem
                 or posixpath.splitext(posixpath.basename(p.lower()))[0] == stem]
        if len(named) == 1:
            return named[0]
    if exts <= {".gb", ".gbc"}:
        color = [p for p in matches if p.lower().endswith(".gbc")]
        if len(color) == 1:
            return color[0]
    return None


def web_entry(paths):
    if "index.html" in paths:
        return "index.html"
    dirs = {p.split("/", 1)[0] for p in paths if "/" in p and not p.lower().startswith("__macosx/")}
    if len(dirs) == 1:
        entry = dirs.pop() + "/index.html"
        if entry in paths:
            return entry
    return None
