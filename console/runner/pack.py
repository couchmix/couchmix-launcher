"""Packs a cart tree into a .cmx (docs/MILESTONE_021.md, "The cart").

  python3 -m runner.pack DIR -o OUT.cmx        (from console/)
  dev/couchmix-pack DIR -o OUT.cmx             (the same, from the repo)

The tree needs a manifest.json the runner accepts and the program it names.
The zip is deterministic (sorted names, a fixed date), deflated, with each
file's mode kept (executables stay executable). Symlinks, special files and
anything else the validator would refuse (a path out of the tree) are
refused here first. Standard library only.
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
    """The tree's manifest, program and bundled shared libraries, checked as the runner would."""
    with open(os.path.join(src, "manifest.json"), "rb") as f:
        m = manifest.Manifest(manifest.loads(f.read()))
    if m.is_builtin_runtime:
        rt_spec = manifest.RUNTIME_ADAPTERS[m.runtime]
        raw_cover = m.raw.get("cover") if isinstance(getattr(m, "raw", None), dict) else None
        allowed_cover = raw_cover if isinstance(raw_cover, str) else None
        payload_total = 0
        for rel, full, _mode in entries(src):
            if rel != "manifest.json" and not rel.startswith("payload/") and rel != allowed_cover:
                raise manifest.Refused("bad_tree", f"{rel} isn't allowed in a built-in runtime cart")
            if rel.startswith("payload/"):
                payload_total += os.path.getsize(full)
        prog = os.path.join(src, *m.payload.split("/"))
        if os.path.islink(prog) or not os.path.isfile(prog):
            raise manifest.Refused("bad_exec", f"the payload {m.payload} isn't a file in the tree")
        size = os.path.getsize(prog)
        if size <= 0:
            raise manifest.Refused("bad_exec", f"the payload {m.payload} is empty")
        if payload_total > rt_spec["max_payload_bytes"]:
            raise manifest.Refused("file_too_large", f"payload exceeds the {m.runtime} size cap")
        return m, {"runtime": m.runtime, "adapter": m.adapter, "payload": m.payload, "bytes": payload_total}
    prog = os.path.join(src, *m.exec[0].split("/"))
    if os.path.islink(prog) or not os.path.isfile(prog):
        raise manifest.Refused("bad_exec", f"the program {m.exec[0]} isn't a file in the tree")
    size = os.path.getsize(prog)
    with open(prog, "rb") as f:
        def read(off, n):
            f.seek(off)
            return f.read(n)
        info = manifest.elf_info(read, size, f"the program {m.exec[0]}")
    manifest.check_interp(info, f"the program {m.exec[0]}")
    for rel, full, _mode in entries(src):
        if rel != m.exec[0] and manifest.is_bundled_lib(rel):
            lib_size = os.path.getsize(full)
            with open(full, "rb") as lf:
                manifest.check_shared_lib(lambda off, n, _f=lf: (_f.seek(off), _f.read(n))[1],
                                          lib_size, f"the library {rel}")
    return m, info


def pack(src, out, check_program=True):
    """Writes src's tree to out as a .cmx. Returns the manifest."""
    if not os.path.isfile(os.path.join(src, "manifest.json")):
        raise manifest.Refused("manifest_damaged", f"{src} has no manifest.json")
    m = check(src)[0] if check_program else manifest.Manifest(
        manifest.loads(open(os.path.join(src, "manifest.json"), "rb").read()))
    tmp = out + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for rel, full, mode in entries(src):
            zi = zipfile.ZipInfo(rel, DATE)
            zi.compress_type = zipfile.ZIP_STORED if rel.endswith(".cmxbundle") else zipfile.ZIP_DEFLATED
            zi.create_system = 3  # unix: the mode below is read back
            zi.external_attr = (stat.S_IFREG | (0o755 if mode & 0o111 else 0o644)) << 16
            zi.file_size = os.path.getsize(full)
            with open(full, "rb") as f, z.open(zi, "w", force_zip64=zi.file_size >= (1 << 31)) as entry_out:
                shutil.copyfileobj(f, entry_out, length=1 << 20)
    os.replace(tmp, out)
    return m


def main(argv=None):
    p = argparse.ArgumentParser(description="Pack a cart tree into a .cmx.")
    p.add_argument("src", help="the tree: manifest.json and the program it names")
    p.add_argument("-o", "--output", required=True, help="the .cmx to write")
    p.add_argument("--no-check-program", action="store_true",
                   help="skip the program's ELF checks (a cart built for tests)")
    a = p.parse_args(argv)
    try:
        m = pack(a.src, a.output, check_program=not a.no_check_program)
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
