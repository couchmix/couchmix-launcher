"""Package a native or web game folder into a verified release archive.

The archive is what the console installs from a GitHub Release: the same
checks the console runs on an installed tree (runner/manifest.py) and the
same entry limit as its unpacker (console/library/archives.py) apply here,
so a broken build never reaches a release.
"""
import gzip
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import tempfile

from cli_common import Fail

from runner import architecture

# The console's unpack limit (console/library/archives.py). The zipapp
# carries only runner/manifest.py from the console, so it's mirrored; a
# test keeps the two equal. The console sizes an install against its free
# space, so the archive's own limit is GitHub's: assets under 2 GiB.
MAX_FILES = 32_768
MAX_ASSET = (2 << 30) - 1
COVERS = ("cover.png", "cover.jpg", "cover.jpeg")
SKIP = ("__pycache__", ".DS_Store")
# A fixed timestamp keeps archives identical from run to run; tar tools warn
# about entries dated 1970, so it's 2020-01-01 unless SOURCE_DATE_EPOCH says.
DEFAULT_EPOCH = 1_577_836_800
NO_MANIFEST_TIP = ("Tip: there's no couchmix.json, so the console names the game after its repository. "
                   "Run couchmix init to add one with a title, description and player count.")


def asset_name(slug, arch):
    """Build a filename the store can unambiguously attribute to this architecture."""
    if architecture.OTHER_OS.search(slug):
        words = re.split(r"[^A-Za-z0-9]+", slug)
        slug = "-".join(w for w in words if w and not architecture.OTHER_OS_WORD.fullmatch(w)) or "game"
    suffix = "web" if arch == "web" else f"linux-{arch}"
    name = f"{slug}-{suffix}.tar.gz"
    if arch is not None and architecture.asset_target(name) != arch:
        # A repository name can itself contain a conflicting platform suffix.
        name = f"game-{suffix}.tar.gz"
    return name


def check_asset_name(name, arch=None):
    if (not isinstance(name, str) or not name or len(name) > 255 or not name.isprintable()
            or any(c in name for c in "/\\:") or name.startswith((".", "-"))):
        raise Fail(f"Invalid asset name {name!r}")
    if not name.lower().endswith(".tar.gz"):
        raise Fail(f"The asset name {name!r} must end in .tar.gz")
    if arch is not None and architecture.asset_target(name) != arch:
        label = "a web build" if arch == "web" else f"Linux {arch.upper()}"
        raise Fail(f"The asset name {name!r} must identify {label}, like {asset_name('game', arch)}")
    return name


def _epoch():
    try:
        value = int(os.environ.get("SOURCE_DATE_EPOCH", DEFAULT_EPOCH))
    except ValueError:
        value = DEFAULT_EPOCH
    return max(0, value)


def _check_rel(rel):
    """Archive member names the console's unpacker accepts."""
    path = PurePosixPath(rel)
    if (not rel or path.is_absolute() or any(p in ("", ".", "..") for p in rel.split("/"))
            or "\\" in rel or "\0" in rel or len(rel) > 4096 or len(path.parts) > 64
            or any(len(p) > 255 for p in path.parts)):
        raise Fail(f"{rel!r} can't go in a release archive (its path is too long or not portable)")


def _walk_dir(directory):
    """Every regular file under directory, by relative POSIX path. Links
    inside it become the files they name; links out of it are refused."""
    directory = Path(directory).resolve(strict=True)
    files = {}

    def walk(folder, rel_base, ancestors):
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.name in SKIP:
                    continue
                rel = f"{rel_base}/{entry.name}" if rel_base else entry.name
                path = Path(entry.path)
                if entry.is_symlink():
                    try:
                        target = path.resolve(strict=True)
                    except (OSError, RuntimeError):
                        target = None
                    if target is None or not target.is_relative_to(directory) or target in ancestors:
                        raise Fail(f"{rel} is a link that's broken, leaves {directory.name}/ or forms a cycle")
                    if target.is_dir():
                        walk(path, rel, ancestors | {target})
                    elif target.is_file():
                        files[rel] = path
                    else:
                        raise Fail(f"{rel} must be a regular file or directory")
                elif entry.is_dir(follow_symlinks=False):
                    walk(path, rel, ancestors | {path.resolve()})
                elif entry.is_file(follow_symlinks=False):
                    files[rel] = path
                else:
                    raise Fail(f"{rel} must be a regular file or directory")

    walk(directory, "", {directory})
    return files


def _mode(path):
    """0o755 for programs (ELF, #! scripts, files already executable), else
    0o644: a Windows checkout or a ZIP can lose the execute bits."""
    with open(path, "rb") as stream:
        head = stream.read(4)
    if head == b"\x7fELF" or head.startswith(b"#!"):
        return 0o755
    if os.name != "nt" and os.stat(path).st_mode & 0o111:
        return 0o755
    return 0o644


def select(project, directory=None):
    """The files to release, {archive name: source path}, and whether they
    came from the project root (rather than a build output folder)."""
    root = project.root
    folder = Path(directory).resolve() if directory else root
    if not folder.is_dir():
        raise Fail(f"{directory} isn't a folder here{'' if folder.exists() else ' (build the game first?)'}")
    if folder == root:
        files = {rel: path for rel, path in project.source_files().items()
                 if not rel.split("/", 1)[0].startswith(".")}
        program = _explicit_program(files.get("couchmix.json"))
        if not (program and program.startswith("build/")):
            files = {rel: path for rel, path in files.items() if not rel.startswith("build/")}
        return files, True
    files = _walk_dir(folder)
    # Store metadata usually lives at the repository root, next to the
    # sources; the build output folder needn't have its own copy.
    if "couchmix.json" not in files and (root / "couchmix.json").is_file():
        files["couchmix.json"] = _in_project(root, "couchmix.json")
    if not any(name in files for name in COVERS):
        cover = next((name for name in COVERS if (root / name).is_file()), None)
        if cover is not None:
            files[cover] = _in_project(root, cover)
    return files, False


def _in_project(root, name):
    """root/name, refusing a link that leads out of the project."""
    path = root / name
    try:
        target = path.resolve(strict=True)
        inside = target.is_relative_to(Path(root).resolve(strict=True))
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        raise Fail(f"{name} is a link that's broken or leaves the project")
    return path


def _explicit_program(path):
    if path is None:
        return None
    try:
        import json
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            return None
        program = data["entry"] if "entry" in data else data.get("exec", [None])[0]
        return program if isinstance(program, str) else None
    except (OSError, ValueError, TypeError, IndexError, AttributeError):
        return None


def check_target(game, arch):
    # Both native hosts run web games, but an explicit release target must
    # never turn a portable game into a mislabelled native archive.
    if game.entry and arch not in ("auto", "web"):
        raise Fail(f"This is a web game. Use --arch web or --arch auto instead of --arch {arch}.")


def validate(files, title, manifest, arch="auto"):
    """The checked manifest for these files, or Fail with the console's reason."""
    if not files:
        raise Fail("There's nothing to release: the folder is empty")
    for rel in files:
        _check_rel(rel)
    tops = {rel.split("/", 1)[0] for rel in files}
    if len(tops) == 1 and all("/" in rel for rel in files) and tops != {"bin"}:
        top = next(iter(tops))
        raise Fail(f"Everything is inside {top}/, and the console would install {top}/ as the game. "
                   f"Pack that folder instead (--dir {top}).")
    sources = {rel: Path(path) for rel, path in files.items()}
    try:
        anchor = Path(os.path.commonpath([str(p.resolve(strict=True)) for p in sources.values()]))
    except (OSError, ValueError) as error:
        raise Fail(f"Can't read the game files: {error}") from error
    if anchor.is_file():
        anchor = anchor.parent
    try:
        game = manifest.load_tree(anchor, title=title, source_files=sources, arch=arch)
        check_target(game, arch)
        return game
    except manifest.Refused as error:
        choices = getattr(error, "candidates", ())
        if error.reason != "bad_exec" or len(choices) < 2:
            raise Fail(str(error)) from error
        refused = error
    except (OSError, ValueError) as error:
        raise Fail(str(error)) from error
    # Several launch programs and no exec: the console installs it and asks
    # the player which one starts the game, so the rest is checked as such.
    try:
        return manifest.load_tree(anchor, title=title, source_files=sources, arch=arch, program=refused.candidates[0])
    except (OSError, ValueError, manifest.Refused) as error:
        raise Fail(str(error)) from error


def program_choice(game):
    """The launch programs a player chooses between, when couchmix.json
    doesn't set exec and there are several, else ()."""
    candidates = tuple(getattr(game, "candidates", ()) or ())
    return candidates if not getattr(game, "explicit_exec", True) and len(candidates) > 1 else ()


def choice_warning(choices):
    shown = ", ".join(choices[:4]) + (", ..." if len(choices) > 4 else "")
    return (f"The game has {len(choices)} launch programs ({shown}) and couchmix.json doesn't set exec, so the "
            f"console asks players which one starts it. Set \"exec\" in couchmix.json to choose for them.")


def write_archive(files, output):
    """A reproducible .tar.gz of files at output, written atomically:
    (size, sha256, file count)."""
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    names = sorted(files)
    sizes = {name: Path(files[name]).stat().st_size for name in names}
    directories = {str(p) for name in names for p in PurePosixPath(name).parents if str(p) != "."}
    if len(names) + len(directories) > MAX_FILES:
        raise Fail(f"The game has {len(names) + len(directories)} files and folders; "
                   f"the console installs at most {MAX_FILES}")
    epoch = _epoch()
    fd, temp = tempfile.mkstemp(dir=output.parent, prefix="." + output.name + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                    for name in names:
                        path = Path(files[name])
                        info = tarfile.TarInfo(name)
                        info.size = sizes[name]
                        info.mode = _mode(path)
                        info.mtime = epoch
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        info.type = tarfile.REGTYPE
                        with open(path, "rb") as stream:
                            tar.addfile(info, stream)
                        if path.stat().st_size != sizes[name]:
                            raise Fail(f"{name} changed while it was packed; pack again")
            raw.flush()
            os.fsync(raw.fileno())
        size = os.stat(temp).st_size
        if size > MAX_ASSET:
            raise Fail(f"The archive is {size / 2**30:.2f} GiB; GitHub release assets must be under 2 GiB")
        digest = hashlib.sha256()
        with open(temp, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
        os.chmod(temp, 0o644)
        os.replace(temp, output)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return size, digest.hexdigest(), len(names)


def pack(project, manifest, *, directory=None, output=None, name=None, log=None, arch="auto", slug=None):
    """Validate and archive the game. A dict for --json; log(msg) gets the tip
    about a missing couchmix.json."""
    if name is not None:
        check_asset_name(name)
    files, _ = select(project, directory)
    directory_output = output is None or Path(output).is_dir()
    output = Path(output) if output else project.root / "build"
    # When validating a repack, exclude the previous archive from its own input.
    targets = (*architecture.PROFILES, "web")
    previous_names = [name] if name else [asset_name(slug or project.name, a) for a in targets]
    previous = ({(output / n).resolve() for n in previous_names} if directory_output else {output.resolve()})
    files = {rel: path for rel, path in files.items() if Path(path).resolve() not in previous}
    game = validate(files, project.title, manifest, arch=arch)
    name = check_asset_name(name or asset_name(slug or project.name, game.arch), game.arch)
    if directory_output:
        output = output / name
    if "couchmix.json" not in files and log:
        log(NO_MANIFEST_TIP)
    size, sha, count = write_archive(files, output)
    choices = program_choice(game)
    return {"ok": True, "path": str(output.resolve()), "asset": name, "arch": game.arch, "size": size, "sha256": sha,
            "files": count, "exec": [] if choices else list(game.exec), "entry": game.entry, "programs": list(choices),
            "title": game.name, "warnings": [choice_warning(choices)] if choices else []}
