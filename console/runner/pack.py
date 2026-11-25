"""Pack a Godot cartridge tree into a .cmx archive.

  python3 -m runner.pack DIR -o OUT.cmx        (from console/)
  dev/couchmix-pack DIR -o OUT.cmx             (the same, from the repo)

The tree needs a manifest.json the runner accepts and the Godot pack it names.
The zip uses sorted names, fixed dates and regular data files.
"""

import argparse
import os
import shutil
import stat
import sys
import zipfile

try:
    from runner import manifest
except ImportError:  # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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
    """Validate the manifest and bound the payload tree before packing."""
    with open(os.path.join(src, "manifest.json"), "rb") as f:
        m = manifest.Manifest(manifest.loads(f.read(manifest.MANIFEST_MAX + 1)))
    payload_total = m.check_files((rel, os.path.getsize(full)) for rel, full, _ in entries(src))
    return m, {"runtime": m.runtime, "adapter": m.adapter, "payload": m.payload, "bytes": payload_total}


def pack(src, out):
    """Writes src's tree to out as a .cmx. Returns the manifest."""
    if not os.path.isfile(os.path.join(src, "manifest.json")):
        raise manifest.Refused("manifest_damaged", f"{src} has no manifest.json")
    m = check(src)[0]
    tmp = out + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, full, _ in entries(src):
            zi = zipfile.ZipInfo(rel, DATE)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3  # unix: the mode below is read back
            zi.external_attr = (stat.S_IFREG | 0o644) << 16
            zi.file_size = os.path.getsize(full)
            with open(full, "rb") as f, z.open(zi, "w", force_zip64=zi.file_size >= (1 << 31)) as entry_out:
                shutil.copyfileobj(f, entry_out, length=1 << 20)
    os.replace(tmp, out)
    return m


def main(argv=None):
    p = argparse.ArgumentParser(description="Pack a cart tree into a .cmx.")
    p.add_argument("src", help="the tree: manifest.json and the Godot pack it names")
    p.add_argument("-o", "--output", required=True, help="the .cmx to write")
    a = p.parse_args(argv)
    try:
        m = pack(a.src, a.output)
    except manifest.Refused as e:
        print(f"couchmix-pack: refused {e.reason}: {e.detail}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"couchmix-pack: {e}", file=sys.stderr)
        return 1
    print(f"{a.output}: {m.name or os.path.basename(a.src)}, {os.path.getsize(a.output)} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
