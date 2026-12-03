"""Pinned native cross-compilers, build-system environment, and post-link checks."""
from contextlib import ExitStack
import hashlib
from importlib import resources
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import sys
import tempfile

from . import artifacts
from .host import WINDOWS_REQUIREMENT, build_host_helper, macos_helper_target, windows_arch


TARGET = "aarch64-linux-gnu.2.41"
RUST_TARGET = "aarch64-unknown-linux-gnu"
LINK_FLAGS = ["-Wl,-z,max-page-size=16384"]
# SONAMEs provided by couchmix-1 (console/pi/steps/packages.sh) and trixie's
# C/C++ runtime. All other direct dependencies must be present in /app/lib.
RUNTIME_LIBS = frozenset("""
ld-linux-aarch64.so.1 libc.so.6 libm.so.6 libdl.so.2 librt.so.1 libpthread.so.0
libutil.so.1 libresolv.so.2 libgcc_s.so.1 libstdc++.so.6 libatomic.so.1
libSDL2-2.0.so.0 libSDL2_image-2.0.so.0 libSDL2_mixer-2.0.so.0 libSDL2_ttf-2.0.so.0 libSDL2_net-2.0.so.0
libSDL3.so.0 libSDL3_image.so.0 libSDL3_ttf.so.0 libEGL.so.1 libEGL_mesa.so.0
libGLESv1_CM.so.1 libGLESv2.so.2 libGL.so.1 libOpenGL.so.0 libGLU.so.1 libGLX.so.0
libgbm.so.1 libvulkan.so.1 libopenal.so.1 libpipewire-0.3.so.0 libdecor-0.so.0
libwayland-client.so.0 libwayland-cursor.so.0 libwayland-egl.so.1 libasound.so.2
libpulse.so.0 libpulse-simple.so.0 libxkbcommon.so.0 libX11.so.6 libXext.so.6 libXi.so.6
""".split())


def _pin(name):
    return json.loads(resources.files(__package__).joinpath(name).read_text(encoding="utf-8"))


def _host(system, machine):
    systems = {"Windows": "windows", "Linux": "linux", "Darwin": "macos"}
    arches = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
    if system == "Windows" and arches.get(machine.lower()) != "x86_64":
        raise RuntimeError(f"{WINDOWS_REQUIREMENT} Detected {machine}.")
    try:
        return arches[machine.lower()] + "-" + systems[system]
    except KeyError:
        raise RuntimeError(f"no Couchmix toolchain for {system} {machine}") from None


def _cache():
    if "COUCHMIX_CACHE_DIR" in os.environ:
        return Path(os.environ["COUCHMIX_CACHE_DIR"]).expanduser().resolve()
    if os.name == "nt":
        base = Path(os.environ["LOCALAPPDATA"]) / "Couchmix" / "Cache"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "couchmix"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "couchmix"
    return base / "sdk"


def _commands(zig, sysroot):
    usr = sysroot / "usr"
    arch = "aarch64-linux-gnu"
    # Zig supplies libc headers, loader and CRT. Pointing --sysroot at Debian
    # would suppress that built-in libc discovery on some compiler drivers.
    common = ["-target", TARGET, "-isystem", str(usr / "include" / arch),
              "-isystem", str(usr / "include"), "-L" + str(usr / "lib" / arch)]
    # This pinned Zig c++ driver links its libc++, libc++abi and unwind
    # libraries statically by default, even when libc is dynamic.
    return {"CC": [str(zig), "cc", *common], "CXX": [str(zig), "c++", *common],
            "AR": [str(zig), "ar"], "RANLIB": [str(zig), "ranlib"]}


def _wrappers(cache, commands, sysroot, has_pkg_config, staging=None):
    # A flag-free command on PATH also works for Make, Cargo and tools that
    # assume CC is one executable. The starter invokes the argv form directly.
    windows = os.name == "nt"
    ext = ".cmd" if windows else ""
    names = {k: "couchmix-" + k.lower() + ext for k in commands}
    helpers = {"couchmix-rust-cc": "rust_linker.py"}
    helpers["pkg-config"] = "pkg_config.py"
    scripts = {name: resources.files(__package__).joinpath(name).read_bytes() for name in helpers.values()}
    fingerprint = json.dumps([commands, str(sysroot), LINK_FLAGS, helpers, has_pkg_config, 8], sort_keys=True).encode()
    fingerprint += b"".join(scripts.values())
    dest = cache / ("tools-" + hashlib.sha256(fingerprint).hexdigest()[:20])
    if dest.is_dir():
        return dest, names
    with tempfile.TemporaryDirectory(dir=staging or cache) as tmp:
        root = Path(tmp) / "tools"
        root.mkdir()
        for key, argv in commands.items():
            path = root / names[key]
            if windows:
                # Keep the batch file ASCII even for a non-ASCII Windows
                # username. %~dp0 expands to the wrapper's Unicode path.
                prefix = str(cache) + os.sep
                words = [word.replace("%", "%%").replace(prefix.replace("%", "%%"), "%~dp0..\\")
                         for word in argv]
                command = " ".join('"' + word + '"' for word in words)
                script = "@echo off\r\nsetlocal DisableDelayedExpansion\r\n" + command + " %*\r\n"
                path.write_bytes(script.encode("ascii"))
            else:
                path.write_text("#!/bin/sh\nexec " + shlex.join(argv) + ' "$@"\n', encoding="utf-8")
                path.chmod(0o755)
        if not has_pkg_config:
            source = sysroot / "usr/share/couchmix/u-config"
            flags = (["-target", "x86_64-windows-gnu", "-fno-builtin", "-nostdlib",
                      "-Wl,--entry,mainCRTStartup", "-lkernel32"] if windows else macos_helper_target())
            entry = source / ("main_windows.c" if windows else "main_posix.c")
            binary = root / ("u-config.exe" if windows else "u-config")
            build_host_helper("u-config", [commands["CC"][0], "cc", "-Os", entry, *flags, "-o", binary], root)

        for command, script in helpers.items():
            (root / script).write_bytes(scripts[script])
            wrapper = root / (command + ext)
            if windows:
                wrapper.write_bytes(('@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
                                     f'"%COUCHMIX_PYTHON%" "%~dp0{script}" %*\r\n').encode("ascii"))
            else:
                wrapper.write_text(f'#!/bin/sh\nexec "$COUCHMIX_PYTHON" "$(dirname "$0")/{script}" "$@"\n')
                wrapper.chmod(0o755)
        # Bracket arguments quote spaces, backslashes, and dollar signs in paths.
        def cmake_path(p):
            s = p.as_posix()
            delimiter = "="
            while "]" + delimiter + "]" in s:
                delimiter += "="
            return "[" + delimiter + "[" + s + "]" + delimiter + "]"
        content = ["set(CMAKE_SYSTEM_NAME Linux)", "set(CMAKE_SYSTEM_PROCESSOR aarch64)",
                   # Zig 0.15 does not forward --dependency-file to lld.
                   "set(CMAKE_LINK_DEPENDS_USE_LINKER FALSE)",
                   "set(CMAKE_C_COMPILER " + cmake_path(dest / names["CC"]) + ")",
                   "set(CMAKE_CXX_COMPILER " + cmake_path(dest / names["CXX"]) + ")",
                   "set(CMAKE_AR " + cmake_path(dest / names["AR"]) + ")",
                   "set(CMAKE_RANLIB " + cmake_path(dest / names["RANLIB"]) + ")",
                   "set(CMAKE_FIND_ROOT_PATH " + cmake_path(sysroot) + ")",
                   "set(CMAKE_LIBRARY_ARCHITECTURE aarch64-linux-gnu)",
                   "list(PREPEND CMAKE_PREFIX_PATH " + cmake_path(sysroot / "usr/lib/aarch64-linux-gnu")
                   + " " + cmake_path(sysroot / "usr") + ")",
                   "set(CMAKE_FIND_ROOT_PATH_MODE_PROGRAM NEVER)",
                   "set(CMAKE_FIND_ROOT_PATH_MODE_LIBRARY ONLY)",
                   "set(CMAKE_FIND_ROOT_PATH_MODE_INCLUDE ONLY)",
                   "set(CMAKE_FIND_ROOT_PATH_MODE_PACKAGE ONLY)"]
        (root / "couchmix-toolchain.cmake").write_text("\n".join(content) + "\n", encoding="utf-8")
        try:
            root.rename(dest)
        except OSError:
            if not dest.is_dir():
                raise
    return dest, names


def compiler_pin():
    system = platform.system()
    host = _host(system, windows_arch() if system == "Windows" else platform.machine())
    metadata = _pin("zig.json")
    stem = "zig-" + host + "-" + metadata["version"]
    return metadata["hosts"][host], stem


def build_environment(*, progress=None, staging=None):
    pin, stem = compiler_pin()
    cache = _cache()
    zig_root = artifacts.install(cache, pin, strip=stem, progress=progress, label="Zig", staging=staging)
    zig = zig_root / ("zig.exe" if os.name == "nt" else "zig")
    sysroot = artifacts.install(cache, _pin("sysroot.json"), zig=zig, progress=progress,
                                label="sysroot", staging=staging)
    commands = _commands(zig, sysroot)
    native_pkg_config = (os.environ.get("COUCHMIX_HOST_PKG_CONFIG")
                         or shutil.which("pkg-config") or shutil.which("pkgconf"))
    if progress:
        progress("Preparing build tools", None, None)
    tools, names = _wrappers(cache, commands, sysroot, bool(native_pkg_config), staging)
    pc = [sysroot / "usr/lib/aarch64-linux-gnu/pkgconfig", sysroot / "usr/share/pkgconfig"]
    env = dict(os.environ, **names, COUCHMIX_SYSROOT=str(sysroot),
               COUCHMIX_PYTHON=sys.executable, CARGO_BUILD_TARGET=RUST_TARGET,
               CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER="couchmix-rust-cc" + (".cmd" if os.name == "nt" else ""),
               PATH=str(tools) + os.pathsep + os.environ.get("PATH", ""),
               PKG_CONFIG_SYSROOT_DIR=str(sysroot), PKG_CONFIG_PATH="",
               PKG_CONFIG_LIBDIR=os.pathsep.join(map(str, pc)),
               CMAKE_TOOLCHAIN_FILE=str(tools / "couchmix-toolchain.cmake"),
               LDFLAGS=" ".join(LINK_FLAGS), COUCHMIX_LDFLAGS_ARGV=json.dumps(LINK_FLAGS))
    managed_pkg_config = tools / ("u-config.exe" if os.name == "nt" else "u-config")
    env["COUCHMIX_HOST_PKG_CONFIG"] = native_pkg_config or str(managed_pkg_config)
    env.setdefault("PKG_CONFIG", "pkg-config.cmd" if os.name == "nt" else "pkg-config")
    for key, argv in commands.items():
        env["COUCHMIX_" + key + "_ARGV"] = json.dumps(argv)
        env[key + "_aarch64_unknown_linux_gnu"] = names[key]
    return env


def _elf(path, program=False):
    from runner import manifest
    with path.open("rb") as file:
        def read(offset, n):
            file.seek(offset)
            return file.read(n)
        return manifest.elf_info(read, os.fstat(file.fileno()).st_size, str(path), require_interp=program)


def _bundle_source(name, directories):
    escaped = None
    for directory in directories:
        root = Path(directory).resolve()
        candidate = root / name
        if candidate.is_file():
            # CMake and other native builds link the SONAME to a fully
            # versioned DSO. Copy its bytes under the name the loader needs.
            source = candidate.resolve(strict=True)
            if source.is_relative_to(root):
                return source
            escaped = candidate
    if escaped is not None:
        raise ValueError(f"{escaped} resolves outside its bundle directory")
    return None


def _same_contents(left, right):
    if left.stat().st_size != right.stat().st_size:
        return False
    with left.open("rb") as a, right.open("rb") as b:
        while chunk := a.read(1 << 20):
            if chunk != b.read(len(chunk)):
                return False
        return not b.read(1)


def audit_tree(path, *, manifest_path=None, bundle_from=()):
    """Validate every shipped ELF and collect its transitive dependencies.

    For DT_NEEDED entries outside couchmix-1, explicit bundle directories
    supply the build's current version. Existing cart libraries provide the
    fallback. Publish changed copies only after validating all selected bytes.
    """
    from runner import manifest, pack
    root = Path(path)
    entries = pack.entries(root)
    cart = pack.check(root, manifest_path=manifest_path)
    program = _elf(root / cart.program, program=True)
    libraries = {rel: Path(full) for rel, full, _ in entries if manifest.is_bundled_lib(rel)}
    present = {Path(rel).name: full for rel, full in libraries.items() if Path(rel).parent == Path("lib")}
    needed, checked, staged = set(), set(), {}
    with ExitStack() as cleanup:
        staging = None

        def collect(dependencies):
            nonlocal staging
            pending = list(dependencies)
            while pending:
                name = pending.pop()
                needed.add(name)
                if name in checked:
                    continue
                checked.add(name)
                if not manifest.path_inside(name) or "/" in name or "\\" in name or ":" in name:
                    raise ValueError(f"unsafe DT_NEEDED: {name!r}")
                path = present.get(name)
                if name not in RUNTIME_LIBS:
                    source = _bundle_source(name, bundle_from)
                    if source and (path is None or not _same_contents(source, path)):
                        if staging is None:
                            staging = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=root)))
                        path = staging / name
                        with source.open("rb") as incoming, path.open("xb") as out:
                            shutil.copyfileobj(incoming, out)
                        staged[name] = path
                    if path is None:
                        raise ValueError(f"{name} is required but missing from couchmix-1 and the cart's lib/")
                if path is not None:
                    pending.extend(_elf(path)["needed"])

        collect(program["needed"])
        for rel, full in libraries.items():
            # Plugins may be opened with dlopen rather than named in the
            # program. Their dependencies must also be available in the jail.
            if Path(rel).parent == Path("lib"):
                if full.name in checked:
                    continue
                checked.add(full.name)
            collect(_elf(full)["needed"])
        if staged:
            lib = root / "lib"
            lib.mkdir(exist_ok=True)
            for name, copy in staged.items():
                copy.replace(lib / name)
                present[name] = lib / name
    return {"program": cart.program, "machine": program["machine"], "interp": program["interp"],
            "needed": sorted(needed), "bundled": sorted(present)}


def audit_archive(path):
    """Check the packaged bytes as the library does, including the sibling manifest."""
    import zipfile
    from library import validate
    from runner import manifest
    result = validate.validate(os.fspath(path))
    if not result["ok"]:
        raise manifest.Refused(result["reason"], result["detail"])
    descriptor = result["manifest"].get("cart")
    if descriptor is not None:
        expected = manifest.parse_remote(result["manifest"], "https://couchmix.invalid/cart.cmx.json",
                                         allow_http=True)["cart"]
        if expected["size"] is not None and expected["size"] != result["size"]:
            raise ValueError("cart size differs from its sibling manifest")
        digest = hashlib.sha256()
        with open(path, "rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected["sha256"]:
            raise ValueError("cart SHA-256 differs from its sibling manifest")
    program = result["program"]
    needed, bundled = set(program["needed"]), set()
    with zipfile.ZipFile(path) as cart:
        for item in cart.infolist():
            if manifest.is_bundled_lib(item.filename) and item.filename != program["path"]:
                member = validate._Member(cart, item, item.filename)
                try:
                    info = manifest.elf_info(member.read, item.file_size, item.filename,
                                             require_interp=False)
                finally:
                    member.close()
                needed.update(info["needed"])
                if Path(item.filename).parent == Path("lib"):
                    bundled.add(Path(item.filename).name)
    missing = needed - bundled - RUNTIME_LIBS
    if missing:
        raise ValueError(f"{min(missing)} is required but missing from couchmix-1 and the cart's lib/")
    return {"program": program["path"], "machine": program["machine"], "interp": program["interp"],
            "needed": sorted(needed), "bundled": sorted(bundled)}
