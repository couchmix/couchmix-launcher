#!/usr/bin/env python3
"""Build src/*.c into cart/bin/game, the console's Linux aarch64 program.

couchmix dev runs this on every save. It uses the first way it finds to
build for aarch64 Linux with SDL3:

  - on a Linux aarch64 computer (a Raspberry Pi, say): cc and SDL3's
    development files (on Debian: apt install gcc libsdl3-dev pkg-config);
  - on Linux: an aarch64 cross compiler and SDL3 for arm64 (on Debian:
    dpkg --add-architecture arm64, then apt install gcc-aarch64-linux-gnu
    libsdl3-dev:arm64 pkgconf);
  - Docker or Podman: the first time, it makes a small Debian image with
    the compiler and SDL3 (a minute or two), then compiles in it.

With none of them, the game still plays as it came: the cart has it built
already, and .build-stamp says from which sources. A build only has to
happen once src/ changes. Options: --force builds even then, and
--with native, cross or container picks the way.

--desktop builds the game for this computer instead, with its own C
compiler and SDL3 (found by pkg-config), into build/desktop/, and plays it
there: the keyboard and any controller play. The cart stays as it is.
"""
import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
PROGRAM = ROOT / "cart" / "bin" / "game"
STAMP = ROOT / ".build-stamp"
DESKTOP = ROOT / "build" / "desktop" / ("game.exe" if os.name == "nt" else "game")

# Debug information and frame pointers: a crash shows where in src/ it was.
# 16 KiB pages are what the Pi 5's kernel needs.
CFLAGS = ["-O2", "-g", "-Wall", "-Wextra",
          "-fno-omit-frame-pointer", "-mno-omit-leaf-frame-pointer", "-Isrc"]
LDFLAGS = ["-Wl,-z,max-page-size=16384"]
LIBS = ["-lm"]

IMAGE = "couchmix-sdl3-build:1"
# Native on an arm64 computer (an Apple Silicon Mac, say), a cross compiler
# anywhere else. The APT option lets it build in rootless containers too.
DOCKERFILE = """\
FROM docker.io/library/debian:trixie-slim
RUN set -eu; apt="apt-get -o APT::Sandbox::User=root"; \\
    if [ "$(dpkg --print-architecture)" = arm64 ]; then \\
        pkgs="gcc libc6-dev libsdl3-dev pkgconf"; \\
    else \\
        dpkg --add-architecture arm64; \\
        pkgs="gcc-aarch64-linux-gnu libc6-dev-arm64-cross libsdl3-dev:arm64 pkgconf:arm64 pkgconf"; \\
    fi; \\
    $apt update; $apt install -y --no-install-recommends $pkgs; rm -rf /var/lib/apt/lists/*
"""
# In the container: the sources come in on stdin as a tar, the program goes
# out on stdout, and the compiler talks on stderr.
CONTAINER_SCRIPT = """\
set -e
mkdir /tmp/w && cd /tmp/w && tar xf -
if [ "$(dpkg --print-architecture)" = arm64 ]; then cc=gcc pc=pkg-config
else cc=aarch64-linux-gnu-gcc pc=aarch64-linux-gnu-pkg-config; fi
"$cc" "$@" $($pc --cflags --libs sdl3) >&2
cat /tmp/game
"""


class Failed(Exception):
    pass


def sources():
    """The C sources and headers in src/, as paths relative to here."""
    return sorted(p.relative_to(ROOT).as_posix() for p in SRC.rglob("*")
                  if p.suffix in (".c", ".h") and p.is_file() and not p.name.startswith("."))


def fingerprint():
    """What the program is built from: the sources and the flags. Line
    endings don't count, so a checkout that changes them needn't rebuild."""
    h = hashlib.sha256(repr((CFLAGS, LDFLAGS, LIBS)).encode())
    for name in sources():
        data = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        h.update(f"{name}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()


def compile_args(output, ldflags=LDFLAGS):
    c_files = [name for name in sources() if name.endswith(".c")]
    return [*CFLAGS, *ldflags, "-o", output, *c_files]


def run(command, **options):
    try:
        return subprocess.run(command, cwd=ROOT, **options)
    except OSError as e:
        raise Failed(f"can't run {command[0]}: {e}") from None


def pkg_config(command, env=None):
    """SDL3's flags from this pkg-config, or None if it has no SDL3."""
    if not shutil.which(command[0]):
        return None
    r = run([*command, "--cflags", "--libs", "sdl3"], env=env, capture_output=True, text=True)
    return shlex.split(r.stdout) if r.returncode == 0 else None


def native():
    if platform.system() != "Linux" or platform.machine() not in ("aarch64", "arm64"):
        return None
    cc = os.environ.get("CC") or "cc"
    sdl = pkg_config(["pkg-config"])
    return compiler([cc], sdl) if shutil.which(cc) and sdl is not None else None


def cross():
    if platform.system() != "Linux" or not shutil.which("aarch64-linux-gnu-gcc"):
        return None
    sdl = pkg_config(["aarch64-linux-gnu-pkg-config"])
    if sdl is None:
        env = dict(os.environ, PKG_CONFIG_LIBDIR="/usr/lib/aarch64-linux-gnu/pkgconfig:/usr/share/pkgconfig")
        sdl = pkg_config(["pkg-config"], env)
    return compiler(["aarch64-linux-gnu-gcc"], sdl) if sdl is not None else None


def compiler(cc, sdl, ldflags=LDFLAGS):
    def build(out):
        command = [*cc, *compile_args(str(out), ldflags), *sdl, *LIBS]
        print(" ".join(command), flush=True)
        if run(command).returncode != 0:
            raise Failed("the compiler stopped")
    return build


def engine():
    """Podman or Docker, whichever is installed and running (a Mac's
    Podman needs its machine started, Docker its daemon)."""
    installed = [name for name in ("podman", "docker") if shutil.which(name)]
    for name in installed:
        try:
            if run([name, "version"], capture_output=True, timeout=30).returncode == 0:
                return name
        except subprocess.TimeoutExpired:
            pass
    return installed[0] if installed else None


def container():
    tool = engine()
    if not tool:
        return None

    def build(out):
        if run([tool, "image", "inspect", IMAGE], capture_output=True).returncode != 0:
            print(f"Making the {IMAGE} build image with {tool} (just once: a minute or two)", flush=True)
            with tempfile.TemporaryDirectory() as empty:
                r = run([tool, "build", "-t", IMAGE, "-f", "-", empty], input=DOCKERFILE.encode())
            if r.returncode != 0:
                raise Failed(f"{tool} couldn't make the build image (is {tool} running?)")
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w") as archive:
            for name in sources():
                archive.add(ROOT / name, name, recursive=False)
        print(f"{tool} run {IMAGE}: cc {' '.join(compile_args('/tmp/game'))}", flush=True)
        r = run([tool, "run", "--rm", "-i", IMAGE, "sh", "-c", CONTAINER_SCRIPT, "sh",
                 *compile_args("/tmp/game"), *LIBS], input=tar.getvalue(), stdout=subprocess.PIPE)
        if r.returncode != 0 or not r.stdout.startswith(b"\x7fELF"):
            raise Failed(f"the build in {tool} failed (exit {r.returncode})")
        Path(out).write_bytes(r.stdout)
    return build


WAYS = {"native": native, "cross": cross, "container": container}


def desktop():
    """Build src/ for this computer and play it: what the game is like
    before it goes to the TV. Its exit status."""
    cc = os.environ.get("CC") or next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), "cc")
    sdl = pkg_config(["pkg-config"])
    missing = []
    if not shutil.which(cc):
        missing.append("a C compiler (cc, or name one in CC)")
    if sdl is None:
        missing.append("SDL3's development files and pkg-config")
    if missing:
        raise Failed(f"Can't build for this computer: --desktop needs {' and '.join(missing)}.\n"
                     "  macOS: brew install sdl3 pkgconf (and xcode-select --install for the compiler)\n"
                     "  Debian or Ubuntu: sudo apt install gcc libsdl3-dev pkgconf\n"
                     "  Fedora: sudo dnf install gcc SDL3-devel pkgconf\n"
                     "  Windows: MSYS2's UCRT64 shell, then pacman -S mingw-w64-ucrt-x86_64-gcc\n"
                     "    mingw-w64-ucrt-x86_64-sdl3 mingw-w64-ucrt-x86_64-pkgconf\n"
                     "The game's console build (python3 build.py) doesn't need these.")
    # No 16 KiB page alignment: that's for the console's linker, and not
    # every computer's takes it.
    DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    out = DESKTOP.relative_to(ROOT).as_posix()
    compiler([cc], sdl, ldflags=[])(out)
    print(f"Playing {out} (close its window to stop)", flush=True)
    return run([str(DESKTOP)]).returncode


def toolchain(way=None):
    """(its name, a function that builds the program at a path), or
    (None, None) when there's no way to build here."""
    for name in [way] if way else WAYS:
        build = WAYS[name]()
        if build is not None:
            return name, build
    return None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--force", action="store_true", help="build even if src/ hasn't changed")
    parser.add_argument("--with", dest="way", choices=list(WAYS),
                        help="build this way, not the first that works")
    parser.add_argument("--desktop", action="store_true",
                        help="build for this computer into build/desktop/ and play it there")
    args = parser.parse_args()
    if args.desktop:
        try:
            return desktop()
        except Failed as e:
            print(e, file=sys.stderr)
            return 1
    want = fingerprint()
    try:
        have = STAMP.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        have = None
    if not args.force and have == want and PROGRAM.is_file():
        print("cart/bin/game is up to date with src/")
        return 0
    temporary = PROGRAM.with_name(".game.new")
    try:
        name, build = toolchain(args.way)
        if build is None:
            raise Failed("Can't build for the console here: this needs Docker or Podman, or an aarch64\n"
                         "Linux compiler with SDL3 (README.md says how). The cart keeps the game as it\n"
                         "was last built; changes in src/ need one of those to reach the TV.")
        print(f"Building cart/bin/game ({name})", flush=True)
        PROGRAM.parent.mkdir(parents=True, exist_ok=True)
        build(temporary)
        os.chmod(temporary, 0o755)
        os.replace(temporary, PROGRAM)
    except Failed as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        temporary.unlink(missing_ok=True)
    STAMP.write_text(want + "\n", encoding="ascii")
    print("Built cart/bin/game")
    return 0


if __name__ == "__main__":
    sys.exit(main())
