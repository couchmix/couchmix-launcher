#!/usr/bin/env python3
"""Build the Linux arm64 couchmix-1 SDK on a Debian/Ubuntu release machine.

Requires apt, dpkg-deb, zstd and debian-archive-keyring. No root or foreign arch
registration is needed. Client machines only download the resulting archive.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

SNAPSHOT = "https://snapshot.debian.org/archive/debian/20261123T000000Z"
REPO = Path(__file__).resolve().parents[2]
TRIPLET = "aarch64-linux-gnu"
LIBDIR = "usr/lib/" + TRIPLET
DEV_PACKAGES = """
libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libsdl2-net-dev
libsdl3-dev libsdl3-image-dev libsdl3-ttf-dev libegl-dev libgles-dev libgl-dev
libglu1-mesa-dev libgbm-dev libvulkan-dev libopenal-dev libpipewire-0.3-dev
libdecor-0-dev libwayland-dev libasound2-dev libpulse-dev libxkbcommon-dev
libx11-dev libxext-dev libxi-dev
""".split()
# Zig supplies the target glibc headers, kernel UAPI, CRT and libc stubs.
SKIP = {"libc6", "libc6-dev", "libc-dev-bin", "linux-libc-dev"}
# u-config v0.35.0, for native hosts without a pkg-config executable.
UCONFIG_REV = "7af1973d0ab81c50e5588002fcb99a9b3e8d047d"
UCONFIG_SHA = "ea2adcef73cd61577566f519305206f0c23cfef2095056535701edc9aa7a99d2"


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_packages(temp):
    """Use apt's own resolver against a signed snapshot and an empty dpkg DB."""
    for subdir in ["empty", "lists/partial", "cache/archives/partial"]:
        (temp / subdir).mkdir(parents=True)
    (temp / "status").touch()
    (temp / "sources.list").write_text(
        "deb [arch=arm64 signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] "
        + SNAPSHOT + " trixie main\n")
    conf = temp / "apt.conf"
    conf.write_text(f"""
Dir::Etc::main "/dev/null";
Dir::Etc::Parts "{temp}/empty";
Dir::Etc::SourceList "{temp}/sources.list";
Dir::Etc::SourceParts "{temp}/empty";
Dir::State::lists "{temp}/lists";
Dir::State::status "{temp}/status";
Dir::Cache "{temp}/cache";
APT::Architecture "arm64";
APT::Architectures {{ "arm64"; }};
Acquire::Check-Valid-Until "false";
Acquire::Languages "none";
""")
    env = {**os.environ, "APT_CONFIG": str(conf), "LC_ALL": "C"}
    subprocess.run(["apt-get", "-q", "update"], env=env, check=True)
    board_packages = REPO / "console/pi/steps/packages.sh"
    runtime = subprocess.check_output(
        ["bash", "-c", 'source "$1"; printf "%s\\n" "${PKGS_RUNTIME[@]}"',
         "runtime", str(board_packages)], text=True).splitlines()
    plan = subprocess.check_output(["apt-get", "-qq", "--print-uris", "--no-install-recommends",
                                   "-y", "install", *DEV_PACKAGES, *runtime,
                                   "libdrm-intel1", "base-files"], env=env, text=True)
    records = subprocess.check_output(["apt-cache", "dumpavail"], env=env, text=True)
    checksums = {}
    for stanza in records.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                      if not line.startswith(" ") and ": " in line)
        if "Filename" in fields:
            checksums[fields["Filename"]] = fields["SHA256"]
    packages = []
    for line in plan.splitlines():
        if not line.startswith("'" + SNAPSHOT + "/"):
            continue
        path = urllib.parse.unquote(line.split("'")[1][len(SNAPSHOT) + 1:])
        pkg = posixpath.basename(path).split("_", 1)[0]
        if pkg not in SKIP:
            packages.append((path, checksums[path]))
    if not set(DEV_PACKAGES + runtime) <= {Path(p).name.split("_")[0] for p, _ in packages}:
        raise RuntimeError("apt plan omitted a couchmix-1 package")
    return sorted(packages)


def fetch(entry, cache):
    path, digest = entry
    dest = cache / posixpath.basename(path)
    if dest.is_file() and sha256(dest) == digest:
        return dest
    # The live mirror is faster when it still has the exact version. The
    # snapshot retains superseded versions. Both must match the signed index.
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
        part = Path(f.name)
    try:
        for mirror in ("https://deb.debian.org/debian", SNAPSHOT):
            try:
                url = mirror + "/" + urllib.parse.quote(path)
                with urllib.request.urlopen(url, timeout=90) as response, part.open("wb") as out:
                    shutil.copyfileobj(response, out)
                if sha256(part) == digest:
                    os.replace(part, dest)
                    return dest
            except urllib.error.URLError:
                if mirror == SNAPSHOT:
                    raise
        raise ValueError(f"package digest mismatch: {path}")
    finally:
        part.unlink(missing_ok=True)


def wanted(name):
    path = PurePosixPath(name)
    if name.startswith("usr/include/"):
        return True
    if (name.startswith("usr/share/cmake/") and path.suffix == ".cmake"
            or name.startswith("usr/share/doc/") and path.name == "copyright"
            or name.startswith("usr/share/common-licenses/")):
        return True
    if name.startswith("usr/share/pkgconfig/"):
        return path.suffix == ".pc"
    if not name.startswith(LIBDIR + "/"):
        return False
    # Target link inputs, metadata and headers generated for this architecture.
    return (".so" in path.suffixes or path.suffix in {".pc", ".h", ".cmake", ".a"})


def unpack(debs, tree):
    # Never create package symlinks on the build host. Resolve them in the
    # virtual Debian root after all packages (including link targets) arrive.
    links = {}
    for deb in debs:
        with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", str(deb)], stdout=subprocess.PIPE) as proc:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
                for member in archive:
                    name = member.name.removeprefix("./")
                    if not wanted(name) or member.isdir():
                        continue
                    if ".." in PurePosixPath(name).parts:
                        raise ValueError(name)
                    dest = tree / name
                    if member.issym() or member.islnk():
                        base = posixpath.dirname(name) if member.issym() else ""
                        target = posixpath.normpath(posixpath.join("/" + base, member.linkname)).lstrip("/")
                        links[name] = target
                    elif member.isfile():
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with dest.open("wb") as out:
                            shutil.copyfileobj(archive.extractfile(member), out)
            if proc.wait():
                raise RuntimeError(f"dpkg-deb failed: {deb.name}")
    materialize_links(tree, links)


def materialize_links(tree, links):
    directories = []
    for name, target in sorted(links.items()):
        seen = {name}
        while target in links:
            if target in seen:
                raise ValueError(f"package symlink loop: {name}")
            seen.add(target)
            target = links[target]
        src = tree / target
        dest = tree / name
        if src.is_dir():
            directories.append((src, dest))
            continue
        if not src.is_file():
            raise ValueError(f"missing package link target: {name} -> {target}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".so") and ".so." in src.name and src.parent == dest.parent:
            dest.write_text(f"INPUT ( {src.name} )\n", encoding="ascii")
        else:
            shutil.copyfile(src, dest)
    for src, dest in directories:
        shutil.copytree(src, dest)


def relocate_pc(path, tree):
    prefix = posixpath.relpath("usr", path.parent.relative_to(tree).as_posix())
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"^prefix=.*\n?", "", text, flags=re.M)
    text = re.sub(r"/usr(?=/|\s|$)", "${prefix}", text)
    path.write_text(f"prefix=${{pcfiledir}}/{prefix}\n" + text, encoding="utf-8")


def relocate_cmake(path, tree):
    prefix = posixpath.relpath("usr", path.parent.relative_to(tree).as_posix())
    original = path.read_text(encoding="utf-8")
    # Debian's generated exports include both imported target paths and
    # prefix detection written for a native /usr install.
    updated = re.sub(r'(?<=")/usr(?=/|")', "${_COUCHMIX_PACKAGE_USR}", original)
    if original != updated:
        updated = (f'get_filename_component(_COUCHMIX_PACKAGE_USR '
                   f'"${{CMAKE_CURRENT_LIST_DIR}}/{prefix}" ABSOLUTE)\n' + updated)
    updated = updated.replace("CMAKE_CURRENT_LIST_DIR ${CMAKE_CURRENT_LIST_DIR} REALPATH",
                              'CMAKE_CURRENT_LIST_DIR "${CMAKE_CURRENT_LIST_DIR}" REALPATH')
    if updated != original:
        path.write_text(updated, encoding="utf-8")


def add_pkg_config(tree, cache):
    name = f"u-config-{UCONFIG_REV}"
    archive = cache / (name + ".tar.gz")
    if not archive.is_file() or sha256(archive) != UCONFIG_SHA:
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
            part = Path(tmp.name)
        try:
            url = f"https://codeload.github.com/skeeto/u-config/tar.gz/{UCONFIG_REV}"
            with urllib.request.urlopen(url, timeout=60) as source, part.open("wb") as output:
                shutil.copyfileobj(source, output)
            if sha256(part) != UCONFIG_SHA:
                raise ValueError("u-config source digest mismatch")
            part.replace(archive)
        finally:
            part.unlink(missing_ok=True)
    dest = tree / "usr/share/couchmix/u-config"
    (dest / "src").mkdir(parents=True)
    with tarfile.open(archive) as src:
        for file in ("UNLICENSE", "main_windows.c", "main_posix.c", "src/u-config.c",
                     "src/miniwin32.h", "src/cmdline.c"):
            with src.extractfile(f"{name}/{file}") as data:
                (dest / file).write_bytes(data.read())


def pack_tar(tree, output):
    with tarfile.open(output, "w", format=tarfile.GNU_FORMAT) as archive:
        names = set()
        for path in sorted(tree.rglob("*")):
            if path.is_dir() and any(path.iterdir()):
                continue
            name = path.relative_to(tree).as_posix()
            if name.casefold() in names:
                raise ValueError(f"case-insensitive filename collision: {name}")
            names.add(name.casefold())
            info = tarfile.TarInfo(name)
            if path.is_dir():
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)
                continue
            info.size = path.stat().st_size
            info.mode = 0o644
            with path.open("rb") as f:
                archive.addfile(info, f)


def write_zstd(source, output):
    with output.open("wb") as dest:
        subprocess.run(["zstd", "-q", "--single-thread", "-3", "-c", source], stdout=dest, check=True)


def build(output, cache):
    cache.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        temp = Path(tmp)
        packages = resolve_packages(temp)
        with ThreadPoolExecutor(max_workers=10) as pool:
            debs = list(pool.map(lambda entry: fetch(entry, cache), packages))
        print(f"Verified {len(debs)} Debian packages", flush=True)
        tree = temp / "tree"
        unpack(debs, tree)
        # SDL2's CMake package validates its bindir even for library-only users.
        (tree / "usr/bin").mkdir(exist_ok=True)
        for path in tree.rglob("*.pc"):
            relocate_pc(path, tree)
        for path in tree.rglob("*.cmake"):
            relocate_cmake(path, tree)
        add_pkg_config(tree, cache)
        archive = temp / "sysroot.tar"
        pack_tar(tree, archive)
        write_zstd(archive, output)
    digest = sha256(output)
    output.with_name(output.name + ".sha256").write_text(f"{digest}  {output.name}\n")
    print(f"{digest}  {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/couchmix-sdk-build/debs")
    args = parser.parse_args()
    build(args.output, args.cache)
