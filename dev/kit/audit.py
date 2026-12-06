"""Cartridge ELF validation and runtime-library dependency checks."""
from contextlib import ExitStack
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
import zipfile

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
            # Native builds often link the SONAME to a fully versioned DSO.
            # Copy its bytes under the name the loader needs.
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


def _report(cart, program=None, needed=(), bundled=()):
    from runner import pack
    info = program or {}
    report = {"program": cart.program, "machine": info.get("machine"), "interp": info.get("interp"),
              "needed": sorted(needed), "bundled": sorted(bundled)}
    warnings = pack.warnings(cart, needed)
    if warnings:
        report["warnings"] = warnings
    if cart.hardware is not None:
        report["hardware"] = cart.hardware
    return report


def audit_tree(path, *, bundle_from=()):
    """Validate every shipped ELF and collect its transitive dependencies.

    For DT_NEEDED entries outside couchmix-1, explicit bundle directories
    supply the build's current version. Existing cart libraries provide the
    fallback. Publish changed copies only after validating all selected bytes.
    """
    from runner import manifest, pack
    root = Path(path)
    entries = pack.entries(root)
    cart = pack.check(root)
    if cart.is_addon:  # data for a game: no program, nothing to link
        return _report(cart)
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
    return _report(cart, program, needed, present)


def audit_archive(path):
    """Check the packaged bytes as the library does, including the sibling manifest."""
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
    man = manifest.Manifest(result["manifest"])
    if program is None:  # an add-on: data, nothing to link
        return _report(man)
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
    return _report(man, program, needed, bundled)
