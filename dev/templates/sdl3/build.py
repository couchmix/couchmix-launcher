"""Cross-compile the game with the toolchain supplied by couchmix build."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from itertools import islice
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import time

root = Path(__file__).resolve().parent
build = root / "build"
cart = build / "cart"
output = cart / "bin" / "game"
output.parent.mkdir(parents=True, exist_ok=True)
source_dir = root / "src"
files = sorted(p for p in source_dir.rglob("*") if p.is_file())
headers = [p.relative_to(source_dir).as_posix() for p in files if p.suffix not in (".c", ".cpp")]
diagnostics_lock = threading.Lock()


def header_paths(depfile):
    # Clang's -MV quotes names with spaces. Only double quotes delimit names,
    # and backslashes in C:\src\game.h are literal path separators.
    deps = depfile.read_text(encoding="utf-8").replace("\\\n", " ")
    words = shlex.shlex(deps.partition(":")[2], posix=True)
    words.quotes = '"'
    words.escape = words.commenters = ""
    words.whitespace_split = True
    return [root / word for word in words]


def signature(path, *, output=False):
    stat = path.stat()
    if output:
        # Size, modification time and file identity survive the atomic rename.
        return [stat.st_size, stat.st_mtime_ns, stat.st_ino]
    return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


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
        if (previous["recipe"] == recipe and previous["output"] == signature(result, output=True)
                and all(signature(Path(p)) == sig for p, sig in previous["inputs"].items())):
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
        identity = signature(produced, output=True)
        produced.replace(result)
        paths = list(inputs)
        try:
            if compile_source:
                paths.extend(header_paths(depfile))
            snapshot = {str(p): signature(Path(p)) for p in paths}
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
    run_if_changed(obj, [*compiler, "-O2", "-c", str(source)], [source], compile_source=True)


sources = [p for p in files if p.suffix == ".c"] + [p for p in files if p.suffix == ".cpp"]
if not sources:
    raise SystemExit("No C or C++ game sources under src/")
objects = [build / "obj" / s.parent.relative_to(source_dir) / (s.name + ".o") for s in sources]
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
run_if_changed(output, [*json.loads(os.environ[linker]), *map(str, objects), "-lSDL3",
                        *json.loads(os.environ["COUCHMIX_LDFLAGS_ARGV"])], objects)
for name in ("manifest.json", "cover.png"):
    data = (root / name).read_bytes()
    if not (cart / name).is_file() or (cart / name).read_bytes() != data:
        with tempfile.TemporaryDirectory(dir=build) as tmp:
            staged = Path(tmp) / name
            staged.write_bytes(data)
            staged.replace(cart / name)
