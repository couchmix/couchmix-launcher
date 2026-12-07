"""Resolve a standard itch launch action or an unambiguous local project."""
from dataclasses import dataclass
import os
from pathlib import Path, PureWindowsPath
import re
import tomllib

WINDOWS_MESSAGE = "Windows .exe games aren't supported directly yet — install/run Windows games through Steam."


@dataclass(frozen=True)
class LaunchTarget:
    path: Path
    kind: str
    args: tuple[str, ...] = ()


def local_path(root, value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("Action path must be a relative filename.")
    win = PureWindowsPath(value)
    if (re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", value) or win.drive or win.root
            or ".." in win.parts or "\\" in value):
        raise ValueError(f"Only relative local paths can be launched: {value!r}")
    path = (root / value).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Path leaves the game directory: {value!r}")
    return path


def native(path, *, explicit=False):
    if not path.is_file():
        return False
    if not explicit and re.search(r"\.so(?:\.|$)", path.name, re.IGNORECASE):
        return False
    with path.open("rb") as stream:
        header = stream.read(32)
    if header.startswith(b"#!"):
        return True
    if header.startswith(b"\x7fELF") and len(header) == 32 and header[4] in (1, 2) and header[5] in (1, 2):
        byteorder = "little" if header[5] == 1 else "big"
        kind = int.from_bytes(header[16:18], byteorder)
        # PIE executables and shared objects both use ET_DYN. A runnable
        # image has an entry point, including a statically linked PIE.
        entry = int.from_bytes(header[24:28 if header[4] == 1 else 32], byteorder)
        return kind == 2 or (kind == 3 and entry != 0)
    return explicit and os.name != "nt" and os.access(path, os.X_OK)


def unique(paths, name):
    matches = sorted(p for p in paths if p.is_file())
    if len(matches) > 1:
        raise ValueError(f"Multiple {name} targets found. Choose one in .itch.toml.")
    return next(iter(matches), None)


def detect(root):
    if (root / "project.godot").is_file():
        return root / "project.godot"
    packs = sorted(p for p in root.glob("*.pck") if p.is_file())
    if packs:
        # Desktop Godot exports ship their own matching engine next to the pack.
        stems = {p.stem for p in packs}
        executables = [p for p in root.iterdir() if p.resolve().is_relative_to(root) and native(p)]
        paired = [p for p in executables if p.name in stems or p.stem in stems]
        preferred = [p for p in paired if p.suffix == ".x86_64"]
        if executables:
            return unique(preferred or paired or executables, "Godot executable")
        return unique(packs, "*.pck")
    if (root / "main.lua").is_file():
        return root / "main.lua"
    found = unique(root.glob("*.love"), "*.love")
    if found:
        return found
    if (root / "index.html").is_file():
        return root / "index.html"
    paths = [*root.iterdir(), *(root / "bin").glob("*")]
    found = unique((p for p in paths if p.resolve().is_relative_to(root) and native(p)), "Linux executable")
    if found:
        return found
    if unique(root.glob("*.exe"), "Windows executable"):
        raise ValueError(WINDOWS_MESSAGE)
    raise ValueError("No launch target found. Add a play action to .itch.toml.")


def actions(data):
    listed = data.get("actions", [])
    prereqs = data.get("prereqs", [])
    if not isinstance(prereqs, list) or any(not isinstance(p, dict) or not isinstance(p.get("name"), str)
                                            for p in prereqs):
        raise ValueError("Each prerequisite requires a name.")
    if not isinstance(listed, list):
        raise ValueError("Use [[actions]] for each launch action.")
    matching = []
    for action in listed:
        if (not isinstance(action, dict) or not isinstance(action.get("name"), str) or not action["name"]
                or not isinstance(action.get("path"), str)):
            raise ValueError("Each action requires a name and path.")
        args = action.get("args", [])
        if not isinstance(args, list) or any(not isinstance(v, str) or "\0" in v for v in args):
            raise ValueError("Action args must be an array of strings.")
        if any(type(action.get(k, False)) is not bool for k in ("sandbox", "console")):
            raise ValueError("sandbox and console must be booleans.")
        if "scope" in action and not isinstance(action["scope"], str):
            raise ValueError("Action scope must be a string.")
        platform = action.get("platform")
        if platform not in (None, "linux", "windows", "osx", "unknown"):
            raise ValueError("Unknown action platform.")
        if platform in (None, "linux"):
            matching.append(action)
    if not matching:
        raise ValueError("No Linux launch action in .itch.toml.")
    return next((a for a in matching if a["name"] == "play"), matching[0])


def resolve(directory):
    root = Path(directory).resolve(strict=True)
    manifest = local_path(root, ".itch.toml")
    args = ()
    if manifest.exists():
        if not manifest.is_file() or manifest.stat().st_size > 1024 * 1024:
            raise ValueError("Invalid .itch.toml file.")
        with manifest.open("rb") as stream:
            action = actions(tomllib.load(stream))
        # Standard itch action paths expand {{EXT}} to the empty string on Linux.
        target = local_path(root, action["path"].replace("{{EXT}}", "", 1))
        args = tuple(action.get("args", []))
    else:
        target = local_path(root, str(detect(root).relative_to(root)))
    if target.is_dir():
        for name in ("project.godot", "main.lua"):
            if (target / name).is_file():
                target = local_path(root, str((target / name).relative_to(root)))
                break
    if not target.is_file():
        raise ValueError(f"Missing launch target: {target.name}")
    suffix = target.suffix.lower()
    if suffix == ".exe":
        raise ValueError(WINDOWS_MESSAGE)
    if target.name == "project.godot" or suffix == ".pck":
        kind = "godot"
    elif target.name == "main.lua" or suffix == ".love":
        kind = "love"
    elif suffix in (".htm", ".html"):
        kind = "web"
    elif native(target, explicit=manifest.exists()):
        kind = "native"
    else:
        raise ValueError(f"Unsupported launch target: {target.name}")
    return LaunchTarget(target, kind, args)
