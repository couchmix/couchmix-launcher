"""Pack a cart tree into a .cmx archive (docs/DEVELOPING.md, "The cart").

  python3 -m runner.pack DIR -o OUT.cmx        (from console/)
  dev/couchmix-pack DIR -o OUT.cmx             (the same, from the repo)

The tree needs a manifest.json the runner accepts and the program it
names (an aarch64 ELF, dynamically linked, and any lib/*.so* it bundles).
The zip is deterministic (sorted names, a fixed date), deflated, with
executables kept executable. Symlinks, special files and anything else the validator
would refuse are refused here first. Standard library only.
"""

import argparse
import json
import os
import shutil
import stat
import sys
import urllib.parse
import zipfile

try:
    from library import bundle
    from runner import manifest
except ImportError:  # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from library import bundle
    from runner import manifest

DATE = (2026, 1, 1, 0, 0, 0)


def entries(src):
    """(relative path, full path, mode) for every file under src, sorted;
    Refused for a symlink or a special file."""
    out = []
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                raise manifest.Refused("bad_tree", f"{os.path.relpath(full, src)} is a symlink")
        dirnames.sort()
        for f in filenames:
            full = os.path.join(dirpath, f)
            st = os.lstat(full)
            rel = os.path.relpath(full, src).replace(os.sep, "/")
            if stat.S_ISLNK(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} isn't a regular file")
            if not manifest.path_inside(rel):
                raise manifest.Refused("bad_tree", f"{rel} isn't a path inside the cart")
            out.append((rel, full, st.st_mode))
    return sorted(out)


def check(src):
    """The tree's manifest and program, checked as the runner would.
    Returns the manifest."""
    with open(os.path.join(src, "manifest.json"), "rb") as f:
        m = manifest.Manifest(manifest.loads(f.read(manifest.MANIFEST_MAX + 1)))
    m.check_files((rel, os.path.getsize(full)) for rel, full, _ in entries(src))
    prog = os.path.join(src, *m.exec[0].split("/"))
    if os.path.islink(prog) or not os.path.isfile(prog):
        raise manifest.Refused("bad_exec", f"the program {m.exec[0]} isn't a file in the tree")
    with open(prog, "rb") as f:
        def read(off, n):
            f.seek(off)
            return f.read(n)
        info = manifest.elf_info(read, os.path.getsize(prog), f"the program {m.exec[0]}")
    manifest.check_interp(info, f"the program {m.exec[0]}")
    for rel, full, _mode in entries(src):
        if rel != m.exec[0] and manifest.is_bundled_lib(rel):
            with open(full, "rb") as lf:
                manifest.check_shared_lib(lambda off, n, _f=lf: (_f.seek(off), _f.read(n))[1],
                                          os.path.getsize(full), f"the library {rel}")
    return m


def pack(src, out):
    """Writes src's tree to out as a .cmx. Returns the manifest."""
    if not os.path.isfile(os.path.join(src, "manifest.json")):
        raise manifest.Refused("manifest_damaged", f"{src} has no manifest.json")
    m = check(src)
    tmp = out + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, full, mode in entries(src):
            zi = zipfile.ZipInfo(rel, DATE)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3  # unix: the mode below is read back
            executable = mode & 0o111 or rel == m.exec[0]
            zi.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            zi.file_size = os.path.getsize(full)
            with open(full, "rb") as f, z.open(zi, "w", force_zip64=zi.file_size >= (1 << 31)) as entry_out:
                shutil.copyfileobj(f, entry_out, length=1 << 20)
    os.replace(tmp, out)
    return m


def main(argv=None):
    p = argparse.ArgumentParser(description="Pack a cart tree into a .cmx.")
    p.add_argument("src", help="the tree: manifest.json and the program it names")
    p.add_argument("-o", "--output", required=True, help="the .cmx to write")
    p.add_argument("--write-bundle", metavar="PATH",
                   help="also write a game.json bundle index pointing at the packed .cmx")
    p.add_argument("--cart-url",
                   help="URL to record in bundle cart.url (default: output basename)")
    p.add_argument("--release", type=int, default=None,
                   help="positive integer release number for the bundle index")
    a = p.parse_args(argv)
    if a.release is not None and a.release < 1:
        print("couchmix-pack: --release must be a positive integer", file=sys.stderr)
        return 1
    if a.write_bundle and os.path.realpath(os.path.abspath(a.write_bundle)) == os.path.realpath(os.path.abspath(a.output)):
        print("couchmix-pack: --write-bundle cannot be the same path as --output", file=sys.stderr)
        return 1
    try:
        m = pack(a.src, a.output)
        if a.write_bundle:
            cart_url = a.cart_url or urllib.parse.quote(os.path.basename(a.output), safe="-._~")
            idx = bundle.build_index(a.output, cart_url, release=a.release)
            raw_bundle = (json.dumps(idx, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            bundle.parse(raw_bundle, base_url="https://example.invalid/game.json", allow_http=True)
            parent = os.path.dirname(os.path.abspath(a.write_bundle))
            os.makedirs(parent, exist_ok=True)
            tmp = a.write_bundle + ".part"
            with open(tmp, "wb") as f:
                f.write(raw_bundle)
            os.replace(tmp, a.write_bundle)
    except manifest.Refused as e:
        print(f"couchmix-pack: refused {e.reason}: {e.detail}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"couchmix-pack: {e}", file=sys.stderr)
        return 1
    print(f"{a.output}: {m.name or os.path.basename(a.src)}, {os.path.getsize(a.output)} bytes")
    if a.write_bundle:
        print(f"{a.write_bundle}: bundle index written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
