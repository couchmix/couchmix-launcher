"""Cross-compile the game with the toolchain supplied by couchmix build."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

template_dir = Path(__file__).resolve().parent
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--project-dir", type=Path, default=template_dir)
root = parser.parse_args().project_dir.resolve()
# Embedded and isolated Python can omit the script directory from sys.path.
visible_files = runpy.run_path(str(template_dir / "project_files.py"))["visible_files"]
build = root / "build"
cart = build / "cart"
output = cart / "bin" / "game"
source_dir = root / "src"
files = sorted(p for p in source_dir.rglob("*") if p.is_file())
headers = [p.relative_to(source_dir).as_posix() for p in files if p.suffix not in (".c", ".cpp")]
diagnostics_lock = threading.Lock()
profile = "dev" if os.environ.get("COUCHMIX_BUILD_PROFILE") == "dev" else "release"
debug_flag = "-gline-tables-only" if os.environ.get("COUCHMIX_DEV_DEBUG") == "line-tables" else "-g"
compile_flags = ["-O1", debug_flag, "-fno-omit-frame-pointer", "-mno-omit-leaf-frame-pointer"] if profile == "dev" else ["-O2"]


def header_paths(depfile):
    # Clang's -MV quotes names with spaces. Only double quotes delimit names,
    # and backslashes in C:\src\game.h are literal path separators.
    deps = depfile.read_text(encoding="utf-8").replace("\\\n", " ")
    words = shlex.shlex(deps.partition(":")[2], posix=True)
    words.quotes = '"'
    words.escape = words.commenters = ""
    words.whitespace_split = True
    return [root / word for word in words]


def signature(info, *, output=False):
    if output:
        # Size, modification time and file identity survive the atomic rename.
        return [info.st_size, info.st_mtime_ns, info.st_ino]
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def run_if_changed(result, command, inputs, *, compile_source=False):
    # Object state follows its source's directory. Keep link state outside
    # the cart so it never becomes part of the published game.
    stamp_dir = result.parent if compile_source else build
    stamp = stamp_dir / (result.name + ".state.json")
    # The managed compiler and sysroot each have a SHA-256 in their paths.
    recipe = [command, {k: os.environ.get(k) for k in
                       ("CPATH", "C_INCLUDE_PATH", "CPLUS_INCLUDE_PATH", "LIBRARY_PATH", "SOURCE_DATE_EPOCH")}]
    if compile_source:
        recipe.append(headers)  # New local headers may shadow an existing include.
    try:
        previous = json.loads(stamp.read_text(encoding="utf-8"))
        if (previous["recipe"] == recipe and previous["output"] == signature(result.stat(), output=True)
                and all(signature(Path(p).stat()) == sig for p, sig in previous["inputs"].items())):
            return
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        stage = Path(tmp)
        depfile = stage / "headers.d"
        # The compiler records which local headers this particular source used.
        flags = ["-MMD", "-MV", "-MT", "_", "-MF", str(depfile)] if compile_source else []
        started = time.time_ns()
        produced = stage / result.name
        argv = [*command, *flags, "-o", str(produced)]
        if compile_source:
            compiler = subprocess.run(argv, cwd=root, capture_output=True)
            # Keep each compiler's diagnostics together, including failed builds.
            with diagnostics_lock:
                sys.stdout.buffer.write(compiler.stdout)
                sys.stdout.buffer.flush()
                sys.stderr.buffer.write(compiler.stderr)
                sys.stderr.buffer.flush()
            compiler.check_returncode()
        else:
            subprocess.run(argv, cwd=root, check=True)
        identity = signature(produced.stat(), output=True)
        produced.replace(result)
        paths = list(inputs)
        try:
            if compile_source:
                paths.extend(header_paths(depfile))
            snapshot = {str(p): signature(Path(p).stat()) for p in paths}
        except (FileNotFoundError, ValueError):
            return  # Use the successful build, and retry uncertain dependencies on the next run.
        if all(max(sig[1:]) <= started for sig in snapshot.values()):
            state = {"recipe": recipe, "inputs": snapshot, "output": identity}
            marker = stage / "state.json"
            marker.write_text(json.dumps(state), encoding="utf-8")
            marker.replace(stamp)


def compile_source(source, obj):
    variable = "COUCHMIX_CXX_ARGV" if source.suffix == ".cpp" else "COUCHMIX_CC_ARGV"
    compiler = json.loads(os.environ[variable])
    obj.parent.mkdir(parents=True, exist_ok=True)
    run_if_changed(obj, [*compiler, *compile_flags, "-c", str(source)], [source], compile_source=True)


def asset_stat(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    # Win32's name-surrogate bit identifies links and junctions. Cloud
    # placeholders retain ordinary file or directory semantics.
    if (getattr(info, "st_reparse_tag", 0) & 0x20000000
            or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))):
        raise SystemExit(f"{path} must be a regular file or directory to sync cart assets.")
    return info


def asset_children(directory):
    # Collect files without following links, including junctions that can
    # appear as directories under Windows. Apply ignore rules in one batch.
    candidates = {}
    pending = [directory]
    while pending:
        for entry in pending.pop().iterdir():
            if entry.name.startswith("."):
                continue
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_reparse_tag", 0) & 0x20000000:
                pending.append(entry)
            else:
                candidates[entry.relative_to(root).as_posix()] = entry
    children = {}
    for entry in visible_files(root, candidates).values():
        while entry != directory:
            names = children.setdefault(entry.parent, set())
            if entry.name in names:
                break
            names.add(entry.name)
            entry = entry.parent
    return children


def same_contents(a, b):
    with a.open("rb") as first, b.open("rb") as second:
        while chunk := first.read(1 << 20):
            if chunk != second.read(len(chunk)):
                return False
        return not second.read(1)


def sync_asset_tree(source, dest, children, stage, previous, current):
    src_stat = asset_stat(source) if source is not None else None
    dst_stat = asset_stat(dest)
    src_dir = src_stat and stat.S_ISDIR(src_stat.st_mode)
    dst_dir = dst_stat and stat.S_ISDIR(dst_stat.st_mode)
    if dst_dir and not src_dir:
        shutil.rmtree(dest)
        dst_stat = None
    elif dst_stat and not dst_dir and (src_stat is None or src_dir):
        dest.unlink()

    if src_dir:
        if not dst_dir:
            dest.mkdir(exist_ok=True)
        names = children.get(source, ())
        # Remove old spellings first so case-only renames work on macOS and Windows.
        for entry in dest.iterdir():
            if entry.name not in names:
                sync_asset_tree(None, entry, children, stage, previous, current)
        for name in names:
            sync_asset_tree(source / name, dest / name, children, stage, previous, current)
    elif src_stat:
        key = source.relative_to(root).as_posix()
        src_sig = signature(src_stat) + [src_stat.st_ino]
        dst_sig = signature(dst_stat) + [dst_stat.st_ino] if dst_stat else None
        if previous.get(key) != [src_sig, dst_sig]:
            # Writes in the same timestamp tick can have identical metadata.
            # Compare bytes until both files are older than a coarse (FAT) tick.
            started = time.time_ns()
            if not dst_stat or dst_stat.st_size != src_stat.st_size or not same_contents(source, dest):
                staged = stage / "asset"
                shutil.copyfile(source, staged)
                staged.replace(dest)
                info = dest.stat()
                dst_sig = signature(info) + [info.st_ino]
            after = asset_stat(source)
            if after is None or signature(after) + [after.st_ino] != src_sig:
                raise SystemExit(f"{source} changed during asset sync. Rebuild to try again.")
            if started - max(*src_sig[1:3], *dst_sig[1:3]) <= 2_000_000_000:
                return
        current[key] = [src_sig, dst_sig]


# Validate each generated directory before writing through it. This also
# accepts different on-disk casing on case-insensitive filesystems.
for directory in (build, cart, output.parent):
    asset_stat(directory)
output.parent.mkdir(parents=True, exist_ok=True)
sources = [p for p in files if p.suffix == ".c"] + [p for p in files if p.suffix == ".cpp"]
if not sources:
    raise SystemExit("No C or C++ game sources under src/")
objects = [build / "obj" / profile / s.parent.relative_to(source_dir) / (s.name + ".o") for s in sources]
workers = min(len(sources), os.cpu_count() or 1)
units = iter(zip(sources, objects))
with ThreadPoolExecutor(max_workers=workers) as pool:
    # Submit only as many units as can run. After a failure finish the active
    # compilers and leave the remaining sources for the next build.
    pending = {pool.submit(compile_source, *unit) for unit in islice(units, workers)}
    while pending:
        done, pending = wait(pending, return_when=FIRST_COMPLETED)
        for future in done:
            future.result()
        pending.update(pool.submit(compile_source, *unit) for unit in islice(units, len(done)))
linker = "COUCHMIX_CXX_ARGV" if any(s.suffix == ".cpp" for s in sources) else "COUCHMIX_CC_ARGV"
link_flags = json.loads(os.environ["COUCHMIX_LDFLAGS_ARGV"])
if profile == "release":
    link_flags.append("-Wl,--strip-debug")
run_if_changed(output, [*json.loads(os.environ[linker]), *map(str, objects), "-lSDL3", "-lm",
                        *link_flags], objects)
for name in ("manifest.json", "cover.png"):
    data = (root / name).read_bytes()
    if not (cart / name).is_file() or (cart / name).read_bytes() != data:
        with tempfile.TemporaryDirectory(dir=build) as tmp:
            staged = Path(tmp) / name
            staged.write_bytes(data)
            staged.replace(cart / name)

# Keep the copy state outside the cart so unchanged media cost only a stat.
asset_stamp = build / "assets.state.json"
try:
    previous_assets = json.loads(asset_stamp.read_text(encoding="utf-8"))
    if not isinstance(previous_assets, dict):
        previous_assets = {}
except (OSError, ValueError):
    previous_assets = {}
with tempfile.TemporaryDirectory(dir=build) as tmp:
    stage = Path(tmp)
    current_assets = {}
    source_assets = root / "assets"
    asset_info = asset_stat(source_assets)
    if asset_info and not stat.S_ISDIR(asset_info.st_mode):
        raise SystemExit(f"{source_assets} must be a directory.")
    children = asset_children(source_assets) if asset_info else {}
    sync_asset_tree(source_assets, cart / "assets", children, stage, previous_assets, current_assets)
    if current_assets != previous_assets:
        marker = stage / "state.json"
        marker.write_text(json.dumps(current_assets), encoding="utf-8")
        marker.replace(asset_stamp)
