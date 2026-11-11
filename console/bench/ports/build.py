#!/usr/bin/env python3
"""The cart sweep's ports (docs/MILESTONE_021.md, "Tooling and the
corpus"): open SDL2 games made into carts from Debian trixie's own aarch64
packages. README.md says what each one is. Run in the sim image, as root,
from the repo:

  docker run --rm -u root -v "$PWD":/repo couchmix-sim:m021 \\
    python3 /repo/console/bench/ports/build.py [--pin] [NAME ...]

For each game: its packages from Debian's pool at the versions in
pins.txt (snapshot.debian.org once the pool has moved on), each checked
against its sha256, and any other data from a pinned URL, checked the same
way. The program, its data and the libraries the couchmix-1 runtime
doesn't have go into a cart tree, which runner/pack.py (dev/couchmix-pack)
packs into console/carts/thirdparty/<name>.cmx. The same pins and the same
image give the same bytes. What it built goes to
console/carts/thirdparty/ports.json; nothing it writes is committed.

The runtime is console/pi/steps/packages.sh's PKGS_RUNTIME: they're installed
here first, so the build knows which libraries a console has. A library
the program needs that isn't one of theirs is taken from the game's own
packages into lib/; one found in neither stops the build.

  --pin   take trixie's current version of each package the games name,
          write pins.txt, then build
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, CONSOLE)
from runner import manifest, pack  # noqa: E402

OUT = os.path.join(CONSOLE, "carts", "thirdparty")
CACHE = os.path.join(OUT, "cache")
PINS = os.path.join(HERE, "pins.txt")
PACKAGES_SH = os.path.join(CONSOLE, "pi", "steps", "packages.sh")
WORK = "/tmp/couchmix-ports"
POOL = "https://deb.debian.org/debian"
SNAPSHOT = "https://snapshot.debian.org/archive/debian/"
LIBDIRS = ("usr/lib/aarch64-linux-gnu", "lib/aarch64-linux-gnu")
MiB = 1 << 20

# Chromium B.S.U. draws its text with QuesoGLC, which finds its font
# through fontconfig: this config sees only the cart's fonts, and keeps its
# cache in /tmp, which isn't a save.
FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <dir>/app/fonts</dir>
  <cachedir>/tmp/.cache/fontconfig</cachedir>
</fontconfig>
"""


# ─── the games ────────────────────────────────────────────────────────────


def chromium_bsu(root, tree, files):
    put(root, "usr/games/chromium-bsu", tree, "bin/chromium-bsu")
    put_dir(root, "usr/share/games/chromium-bsu", tree, "data")
    # "Gothic Uralic", the font it asks for (CHROMIUM_BSU_FONT), and its bold.
    for f in ("gothu___.ttf", "gothub__.ttf"):
        put(root, "usr/share/fonts/truetype/uralic/" + f, tree, "fonts/" + f)
    write(tree, "fonts/fonts.conf", FONTS_CONF)
    put(root, "usr/share/icons/hicolor/64x64/apps/chromium-bsu.png", tree, "cover.png")


# What tyrian21.zip has besides the game's data, which game-data-packager's
# tyrian-data leaves out too: the DOS programs, their setup files, and the
# shareware-era texts, Epic's license.doc and file_id.diz among them (the
# freeware release's terms replace them: TYRIAN_NOTICE).
TYRIAN_LEFT_OUT = {"file_id.diz", "helpme.doc", "license.doc", "modems.txt", "order.doc",
                   "setup.box", "setup.ini", "setup.int", "shipedit.doc", "tyrian.ico"}

TYRIAN_NOTICE = """Tyrian 2.1's data (tyrian21.zip): (c) 1995 Eclipse Productions and Epic MegaGames.

Tyrian was released as freeware in 2004. camanis.net, where OpenTyrian and
Debian's game-data-packager get the zip: "Tyrian has been released as
freeware by Jason Emery." game-data-packager (data/tyrian.yaml) takes these
terms to replace the license.doc in the zip, which isn't in this cart.
"""


def opentyrian(root, tree, files):
    put(root, "usr/games/opentyrian", tree, "bin/opentyrian")
    # Tyrian 2.1's files, as game-data-packager's tyrian-data installs them.
    with zipfile.ZipFile(files["tyrian21.zip"]) as z:
        for zi in z.infolist():
            name = zi.filename
            if zi.is_dir() or not name.startswith("tyrian21/") or "/" in name[len("tyrian21/"):]:
                continue
            base = name[len("tyrian21/"):].lower()
            if base.endswith((".exe", ".ovl")) or base in TYRIAN_LEFT_OUT:
                continue
            write(tree, "data/" + base, z.read(zi))
    # game-data-packager links netset.pcx to tyrset.pcx; a cart has no links.
    shutil.copyfile(os.path.join(tree, "data", "tyrset.pcx"), os.path.join(tree, "data", "netset.pcx"))
    put(root, "usr/share/icons/hicolor/128x128/apps/opentyrian.png", tree, "cover.png")


def neverball(root, tree, files):
    put(root, "usr/games/neverball", tree, "bin/neverball")
    # neverball-data and neverball-common share the directory; its two
    # fonts are links into fonts-dejavu-core and fonts-wqy-microhei.
    put_dir(root, "usr/share/games/neverball", tree, "data")
    put(root, "usr/share/icons/hicolor/128x128/apps/neverball.png", tree, "cover.png")


GAMES = {
    "chromium-bsu": {
        "packages": ["chromium-bsu", "chromium-bsu-data", "fonts-uralic",
                     "libglc0", "libglewmx1.13", "libalut0", "libfontconfig1", "libfribidi0"],
        "assemble": chromium_bsu,
        "manifest": {
            "name": "Chromium B.S.U.",
            "creator": "Mark B. Allan and Chromium B.S.U.'s developers (Debian's chromium-bsu)",
            "description": "A fast-paced arcade-style top-scrolling space shooter.",
            "players": 1,
            # Fullscreen in its own mode (800x600), which the shim leaves
            # alone and SDL scales to the screen. It sets its GL viewport
            # once, so in a window made desktop fullscreen (the shim's way
            # with a window that asks for none) it would draw in the
            # corner. Its data from /app, not /usr/share/games; its
            # settings (~/.chromium-bsu) and scores (~/.chromium-bsu-score)
            # go to HOME, which is /save.
            "exec": ["bin/chromium-bsu", "--fullscreen"],
            "env": {"CHROMIUM_BSU_DATA": "/app/data", "FONTCONFIG_FILE": "/app/fonts/fonts.conf"},
            "save": {"max_bytes": 1 * MiB},
        },
    },
    "opentyrian": {
        "packages": ["opentyrian"],
        "fetch": [{
            "name": "tyrian21.zip",
            "sha256": "7790d09a2a3addcd33c66ef063d5900eb81cc9c342f4807eb8356364dd1d9277",
            "bytes": 4754048,
            # Where game-data-packager gets it (its tyrian-mirrors and
            # Gentoo's distfiles), with the same sha256 as its tyrian.yaml.
            "urls": ["https://www.camanis.net/tyrian/tyrian21.zip",
                     "https://distfiles.gentoo.org/distfiles/8b/tyrian21.zip"],
            "notice": TYRIAN_NOTICE,
        }],
        "assemble": opentyrian,
        "manifest": {
            "name": "OpenTyrian",
            "creator": "The OpenTyrian Development Team; Tyrian by Eclipse Productions",
            "description": "Tyrian 2.1, the vertical scrolling shooter, on OpenTyrian.",
            "players": 2,
            # Its data from /app; its settings and saves go to
            # $XDG_CONFIG_HOME/opentyrian, which is /save/.config/opentyrian
            # (the runner sets no XDG_CONFIG_HOME, and HOME is /save).
            "exec": ["bin/opentyrian", "--data=/app/data"],
            "save": {"max_bytes": 1 * MiB},
        },
    },
    "neverball": {
        "packages": ["neverball", "neverball-data", "neverball-common", "fonts-dejavu-core",
                     "fonts-wqy-microhei", "libopenhmd0", "libhidapi-libusb0", "libusb-1.0-0"],
        "assemble": neverball,
        "manifest": {
            "name": "Neverball",
            "creator": "Robert Kooima and the Neverball team (Debian's neverball)",
            "description": "Tilt the floor to roll a ball through an obstacle course before time runs out.",
            "players": 1,
            # Its data from /app; its settings, scores and replays go to
            # ~/.neverball, which is /save/.neverball. Replays add up.
            "exec": ["bin/neverball", "--data", "/app/data"],
            "save": {"max_bytes": 64 * MiB},
        },
    },
}


# ─── files ────────────────────────────────────────────────────────────────


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve(root, rel):
    """rel under root with every link on the way followed inside root: a
    package's links name files in the packages, not on this machine."""
    path, parts, hops = root, [p for p in rel.split("/") if p], 0
    while parts:
        part = parts.pop(0)
        if part == ".":
            continue
        if part == "..":
            if path == root:
                raise SystemExit(f"{rel} leads out of the packages")
            path = os.path.dirname(path)
            continue
        nxt = os.path.join(path, part)
        if os.path.islink(nxt):
            hops += 1
            if hops > 40:
                raise SystemExit(f"{rel}: too many links")
            target = os.readlink(nxt)
            if target.startswith("/"):
                path = root
            parts = [p for p in target.split("/") if p] + parts
            continue
        path = nxt
    return path


def write(tree, rel, data):
    path = os.path.join(tree, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)


def put(root, rel, tree, dst):
    """A file from the packages into the tree, links followed."""
    src = resolve(root, rel)
    if not os.path.isfile(src):
        raise SystemExit(f"{rel} isn't in the packages")
    os.makedirs(os.path.dirname(os.path.join(tree, dst)), exist_ok=True)
    shutil.copyfile(src, os.path.join(tree, dst))


def put_dir(root, rel, tree, dst):
    """A directory from the packages into the tree, every link replaced by
    a copy of what it names (a cart has no links)."""
    top = resolve(root, rel)
    for dirpath, dirnames, filenames in os.walk(top):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            full = os.path.join(dirpath, name)
            sub = os.path.relpath(full, top)
            if os.path.isdir(full) and not os.path.islink(full):
                continue
            if os.path.islink(full) and os.path.isdir(resolve(root, os.path.relpath(full, root))):
                raise SystemExit(f"{rel}/{sub} links to a directory")
            put(root, os.path.relpath(full, root), tree, os.path.join(dst, sub))


def normalize(tree):
    """Modes the pack keeps: programs and libraries executable, the rest not."""
    for dirpath, dirnames, filenames in os.walk(tree):
        for d in dirnames:
            os.chmod(os.path.join(dirpath, d), 0o755)
        for f in filenames:
            rel = os.path.relpath(os.path.join(dirpath, f), tree)
            os.chmod(os.path.join(dirpath, f), 0o755 if rel.startswith(("bin/", "lib/")) else 0o644)


def tree_size(tree):
    n = total = 0
    for dirpath, _, filenames in os.walk(tree):
        for f in filenames:
            n += 1
            total += os.path.getsize(os.path.join(dirpath, f))
    return n, total


# ─── fetching ─────────────────────────────────────────────────────────────


def download(urls, dst, want, log):
    """The first of urls whose bytes have sha256 want, to dst (kept as a
    cache: a file already there with that sha256 isn't fetched again)."""
    if os.path.isfile(dst) and sha256(dst) == want:
        return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    errors = []
    for url in urls:
        log(f"  fetching {url}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "couchmix-ports"})
            with urllib.request.urlopen(req, timeout=120) as resp, open(dst + ".part", "wb") as f:
                shutil.copyfileobj(resp, f)
        except OSError as e:
            errors.append(f"{url}: {e}")
            continue
        got = sha256(dst + ".part")
        if got == want:
            os.replace(dst + ".part", dst)
            return dst
        errors.append(f"{url}: sha256 {got}, not {want}")
        os.remove(dst + ".part")
    raise SystemExit(f"{os.path.basename(dst)}: no copy with the pinned sha256:\n  " + "\n  ".join(errors))


def read_pins():
    """({package: (version, filename, sha256)}, snapshot time)."""
    pins, snap = {}, None
    with open(PINS) as f:
        for line in f:
            line = line.split("#", 1)[0].split()
            if len(line) == 2 and line[0] == "snapshot":
                snap = line[1]
            elif len(line) == 4:
                pins[line[0]] = (line[1], line[3], line[2])
    return pins, snap


def fetch_deb(pkg, pins, snap, log):
    if pkg not in pins:
        raise SystemExit(f"{pkg} isn't in {PINS}: run with --pin")
    version, filename, want = pins[pkg]
    urls = [f"{POOL}/{filename}"] + ([f"{SNAPSHOT}{snap}/{filename}"] if snap else [])
    return download(urls, os.path.join(CACHE, "debs", os.path.basename(filename)), want, log)


def apt(*args, **kw):
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    return subprocess.run(["apt-get", *args], env=env, check=True, **kw)


def apt_update():
    """trixie's main and contrib (OpenTyrian is in contrib)."""
    src = "/etc/apt/sources.list.d/debian.sources"
    if os.path.isfile(src):
        with open(src) as f:
            text = f.read()
        new = re.sub(r"^Components: main$", "Components: main contrib", text, flags=re.M)
        if new != text:
            with open(src, "w") as f:
                f.write(new)
    apt("update", "-qq", stdout=subprocess.DEVNULL)


def pin(names, log):
    """pins.txt: each package's candidate version in trixie now."""
    pkgs = sorted({p for n in names for p in GAMES[n]["packages"]})
    old = {}
    if os.path.isfile(PINS):
        old = read_pins()[0]
    lines = []
    for pkg in pkgs:
        out = subprocess.run(["apt-cache", "show", "--no-all-versions", pkg], capture_output=True,
                             text=True, check=True).stdout
        fields = dict(re.findall(r"^(Version|Filename|SHA256): (.+)$", out, re.M))
        lines.append(f"{pkg} {fields['Version']} {fields['SHA256']} {fields['Filename']}")
        old.pop(pkg, None)
    lines += [f"{p} {v} {s} {fn}" for p, (v, fn, s) in sorted(old.items())]  # other games' pins
    snap = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    with open(PINS, "w") as f:
        f.write("# The Debian trixie packages the ports are built from (build.py --pin).\n"
                "# snapshot: where they are on snapshot.debian.org once the pool has moved on.\n"
                "# package version sha256 filename\n"
                f"snapshot {snap}\n" + "\n".join(sorted(lines)) + "\n")
    log(f"pinned {len(pkgs)} packages in {PINS}")


# ─── the runtime and the libraries ────────────────────────────────────────


def runtime_packages():
    with open(PACKAGES_SH) as f:
        m = re.search(r"^PKGS_RUNTIME=\(\n?(.*?)^\)", f.read(), re.M | re.S)
    if not m:
        raise SystemExit(f"no PKGS_RUNTIME in {PACKAGES_SH}")
    return re.sub(r"#.*", "", m.group(1)).split()


def runtime_sonames(log):
    """The file names of every shared library the couchmix-1 runtime brings:
    PKGS_RUNTIME, installed here, and everything they depend on."""
    pkgs = runtime_packages()
    log(f"installing the runtime ({len(pkgs)} packages) to see what it has")
    apt("install", "-y", "-qq", "--no-install-recommends", *pkgs, stdout=subprocess.DEVNULL)
    out = subprocess.run(["apt-cache", "depends", "--recurse", "--installed", "--no-recommends",
                          "--no-suggests", "--no-conflicts", "--no-breaks", "--no-replaces",
                          "--no-enhances", *pkgs], capture_output=True, text=True, check=True).stdout
    closure = sorted({ln.strip() for ln in out.splitlines() if ln and not ln[0].isspace() and ln[0] != "<"})
    names = set()
    for p in closure:
        r = subprocess.run(["dpkg", "-L", p], capture_output=True, text=True)
        for f in r.stdout.splitlines():
            if re.search(r"/lib/(aarch64-linux-gnu/)?[^/]+\.so(\.\d+)*$", f):
                names.add(os.path.basename(f))
    return names


def needed(path):
    out = subprocess.run(["readelf", "-dW", path], capture_output=True, text=True, check=True).stdout
    return re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)


def add_libs(root, tree, runtime):
    """lib/: every library the program needs, and they need, that the
    runtime doesn't have, from the game's packages."""
    todo = [os.path.join(tree, "bin", f) for f in os.listdir(os.path.join(tree, "bin"))]
    have, missing = set(), []
    while todo:
        for so in needed(todo.pop()):
            if so in runtime or so in have:
                continue
            src = next((p for p in (resolve(root, f"{d}/{so}") for d in LIBDIRS) if os.path.isfile(p)), None)
            if not src:
                missing.append(so)
                continue
            have.add(so)
            os.makedirs(os.path.join(tree, "lib"), exist_ok=True)
            shutil.copyfile(src, os.path.join(tree, "lib", so))
            todo.append(os.path.join(tree, "lib", so))
    if missing:
        raise SystemExit(f"neither the runtime nor the game's packages have {', '.join(sorted(set(missing)))}")
    return sorted(have)


# ─── a game ───────────────────────────────────────────────────────────────


def docs(root, tree, game, pins):
    """doc/: each package's copyright file, each fetched file's notice (its
    terms), and where everything came from."""
    lines = ["Built by console/bench/ports/build.py from Debian trixie's packages:", ""]
    for pkg in game["packages"]:
        version, filename, sha = pins[pkg]
        lines.append(f"  {pkg} {version}  {POOL}/{filename}  sha256 {sha}")
        if os.path.isfile(resolve(root, f"usr/share/doc/{pkg}/copyright")):
            put(root, f"usr/share/doc/{pkg}/copyright", tree, f"doc/{pkg}/copyright")
    for f in game.get("fetch", []):
        stem = os.path.splitext(f["name"])[0]
        lines += ["", f"  {f['name']}  {f['urls'][0]}  sha256 {f['sha256']}  (terms: doc/{stem}/NOTICE)"]
        write(tree, f"doc/{stem}/NOTICE", f["notice"])
    write(tree, "doc/SOURCES.txt", "\n".join(lines) + "\n")


def build(name, pins, snap, runtime, log):
    game = GAMES[name]
    work = os.path.join(WORK, name)
    shutil.rmtree(work, ignore_errors=True)
    root, tree = os.path.join(work, "root"), os.path.join(work, "tree")
    os.makedirs(root)
    os.makedirs(tree)
    log(f"{name}:")
    for pkg in game["packages"]:
        subprocess.run(["dpkg-deb", "-x", fetch_deb(pkg, pins, snap, log), root], check=True)
    fetched = {}
    for f in game.get("fetch", []):
        fetched[f["name"]] = download(f["urls"], os.path.join(CACHE, "files", f["name"]), f["sha256"], log)
    game["assemble"](root, tree, fetched)
    libs = add_libs(root, tree, runtime)
    docs(root, tree, game, pins)
    # The version is the game's package's (the first one named).
    man = {"couchmix": manifest.FORMAT, "cover": "cover.png", "runtime": manifest.RUNTIME,
           "version": pins[game["packages"][0]][0], **game["manifest"]}
    write(tree, "manifest.json", json.dumps(man, indent=1, sort_keys=True) + "\n")
    normalize(tree)
    os.makedirs(OUT, exist_ok=True)
    out = os.path.join(OUT, name + ".cmx")
    pack.pack(tree, out)
    files, unpacked = tree_size(tree)
    rec = {"file": os.path.relpath(out, CONSOLE), "sha256": sha256(out), "bytes": os.path.getsize(out),
           "unpacked_bytes": unpacked, "files": files, "lib": libs, "version": man["version"],
           "packages": {p: pins[p][0] for p in game["packages"]}}
    log(f"  {out}: {rec['bytes']} bytes ({unpacked} unpacked, {files} files), lib/ {libs or 'empty'}")
    log(f"  sha256 {rec['sha256']}")
    return rec


def main(argv=None):
    p = argparse.ArgumentParser(description="Build the cart sweep's ports into console/carts/thirdparty.")
    p.add_argument("names", nargs="*", help=f"the games to build (default: all of {', '.join(GAMES)})")
    p.add_argument("--pin", action="store_true", help="pin trixie's current packages first (pins.txt)")
    a = p.parse_args(argv)
    names = a.names or list(GAMES)
    for n in names:
        if n not in GAMES:
            p.error(f"no game {n}; there are {', '.join(GAMES)}")
    if os.geteuid() != 0:
        p.error("run as root in the sim image (-u root): it installs the runtime to see what it has")

    def log(msg):
        print(msg, flush=True)

    apt_update()
    if a.pin:
        pin(names, log)
    pins, snap = read_pins()
    runtime = runtime_sonames(log)
    built_path = os.path.join(OUT, "ports.json")
    try:
        with open(built_path) as f:
            built = json.load(f)
    except (OSError, ValueError):
        built = {}
    for n in names:
        built[n] = build(n, pins, snap, runtime, log)
    with open(built_path, "w") as f:
        json.dump(built, f, indent=1, sort_keys=True)
        f.write("\n")
    log(f"written {built_path}")


if __name__ == "__main__":
    main()
