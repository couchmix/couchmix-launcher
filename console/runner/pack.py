"""Pack a cart tree into a .cmx archive + sibling .cmx.json manifest (docs/DEVELOPING.md, "The cart").

  python3 -m runner.pack DIR -o OUT.cmx        (from console/)
  dev/couchmix-pack DIR -o OUT.cmx             (the same, from the repo)

Reads manifest.json from DIR (or --manifest PATH), validates the manifest and
program (aarch64 dynamically linked ELF and any bundled lib/*.so*), packs the
game files into OUT.cmx (without manifest.json), and writes OUT.cmx.json
beside it with cart.url, cart.sha256, and cart.size populated. If "cover" is a
relative path present in DIR, it is copied beside OUT.cmx.json instead of being
packed into the zip. Standard library only.
"""

import argparse
import hashlib
import json
import ntpath
import os
import posixpath
import shutil
import stat
import sys
import tempfile
import urllib.parse
import zipfile

try:
    from runner import manifest
except ImportError:  # run as a file
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from runner import manifest

DATE = (2026, 1, 1, 0, 0, 0)


class PackHashes:
    """Digests of a private packer output for a developer delta upload."""

    def __init__(self):
        self.members = {}
        self.digest = None


def entries(src, exclude=()):
    """(relative path, full path, mode) for every file under src, sorted;
    Refused for a symlink or a special file."""
    excluded = set(exclude)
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
            if rel in excluded:
                continue
            if stat.S_ISLNK(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} is a symlink")
            if not stat.S_ISREG(st.st_mode):
                raise manifest.Refused("bad_tree", f"{rel} isn't a regular file")
            if not manifest.path_inside(rel):
                raise manifest.Refused("bad_tree", f"{rel} isn't a path inside the cart")
            out.append((rel, full, st.st_mode))
    return sorted(out)


def _load_manifest_obj(src, manifest_path=None):
    mpath = manifest_path or os.path.join(src, "manifest.json")
    if not os.path.isfile(mpath):
        raise manifest.Refused("manifest_damaged", f"{mpath} not found")
    obj = manifest.read_file(mpath, label=os.path.basename(mpath))
    # A local manifest may be authored with Windows separators. Carts use
    # POSIX paths on every host. Preserve arguments and external URLs verbatim.
    exe = obj.get("exec")
    if isinstance(exe, list) and exe and isinstance(exe[0], str):
        exe[0] = exe[0].replace("\\", "/")
    cover = obj.get("cover")
    if isinstance(cover, str) and not cover.lower().startswith(("http://", "https://")):
        obj["cover"] = cover.replace("\\", "/")
    packs = obj.get("packs")
    if isinstance(packs, dict) and isinstance(packs.get("items"), list):
        for item in packs["items"]:
            ref = item.get("url") if isinstance(item, dict) else None
            if isinstance(ref, str) and not ref.lower().startswith(("http://", "https://")):
                item["url"] = ref.replace("\\", "/")
    return obj


def _local_cover_rel(src, obj):
    """If obj['cover'] is a relative path pointing to a regular file inside src,
    return that relative path so pack() can place it beside .cmx.json."""
    c = obj.get("cover")
    if not isinstance(c, str) or not c.strip():
        return None
    c = c.strip()
    if c.lower().startswith(("http://", "https://", "/")):
        return None
    if "\\" in c or ntpath.splitdrive(c)[0]:
        raise manifest.Refused("bad_tree", "the cover path must be relative to the cart")
    c = manifest.local_asset_path(c)
    if c is None:
        return None
    full = os.path.join(src, *c.split("/"))
    if os.path.islink(full):
        raise manifest.Refused("bad_tree", f"{c} is a symlink")
    if os.path.isfile(full):
        return c
    return None


def _local_packs(obj, files):
    """Map relative pack URLs that correspond to tree files to validated
    descriptors. Absolute and separately hosted URLs need no local file."""
    catalog = manifest.pack_catalog(obj, "https://publisher.invalid/", allow_http=True)
    paths = {rel for rel, _, _ in files}
    local = {}
    for raw, item in zip(obj.get("packs", {}).get("items", []), catalog["items"]):
        url = urllib.parse.urlsplit(raw["url"].strip())
        rel = posixpath.normpath(urllib.parse.unquote(url.path))
        if not url.scheme and not url.netloc and not url.path.endswith("/") and rel in paths:
            if rel in local and (item["sha256"], item["size"]) != (local[rel]["sha256"], local[rel]["size"]):
                raise manifest.Refused("manifest_damaged", f"pack descriptors disagree about {rel}")
            local[rel] = item
    return local


def _checked_tree(src, obj, manifest_path):
    m = manifest.Manifest(obj)
    files = entries(src, exclude=("manifest.json",) if manifest_path is None else ())
    local_packs = _local_packs(obj, files)
    file_list = [entry for entry in files if entry[0] not in local_packs]
    m.check_files((rel, os.path.getsize(full)) for rel, full, _ in file_list)
    prog = os.path.join(src, *m.exec[0].split("/"))
    if os.path.islink(prog) or not os.path.isfile(prog):
        raise manifest.Refused("bad_exec", f"the program {m.exec[0]} isn't a file in the tree")
    with open(prog, "rb") as f:
        def read(off, n):
            f.seek(off)
            return f.read(n)
        info = manifest.elf_info(read, os.path.getsize(prog), f"the program {m.exec[0]}")
    manifest.check_interp(info, f"the program {m.exec[0]}")
    for rel, full, _mode in file_list:
        if rel != m.exec[0] and manifest.is_bundled_lib(rel):
            with open(full, "rb") as lf:
                manifest.check_shared_lib(lambda off, n, _f=lf: (_f.seek(off), _f.read(n))[1],
                                          os.path.getsize(full), f"the library {rel}")
    return m, file_list, local_packs


def check(src, manifest_path=None):
    """The tree's manifest and program, checked as the runner would."""
    obj = _load_manifest_obj(src, manifest_path=manifest_path)
    return _checked_tree(src, obj, manifest_path)[0]


def _verify_pack(path, item, copy_to=None):
    with open(path, "rb") as f:
        if os.fstat(f.fileno()).st_size == item["size"]:
            digest = hashlib.sha256()
            while chunk := f.read(1 << 20):
                digest.update(chunk)
                if copy_to is not None:
                    copy_to.write(chunk)
            if digest.hexdigest() == item["sha256"]:
                return
    raise manifest.Refused("hash_mismatch", f"{path} doesn't match the size and SHA-256 of pack {item['id']}")


def _publish_local_pack(src, dst, item):
    # Re-running the build can share an existing matching asset. Never
    # overwrite a different file at a publisher-selected relative path.
    if os.path.lexists(dst):
        if os.path.islink(dst) or not os.path.isfile(dst):
            raise manifest.Refused("bad_tree", f"{dst} isn't a regular pack file")
        _verify_pack(src, item)
        if not os.path.samefile(src, dst):
            _verify_pack(dst, item)
        return
    parent = os.path.dirname(dst)
    os.makedirs(parent, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=parent, delete=False)
    try:
        with tmp:
            _verify_pack(src, item, copy_to=tmp)
        os.chmod(tmp.name, 0o644)
        try:
            if os.name == "nt":
                os.rename(tmp.name, dst)  # Windows rename refuses an existing file.
            else:
                os.link(tmp.name, dst)
        except FileExistsError:
            if os.path.islink(dst) or not os.path.isfile(dst):
                raise manifest.Refused("bad_tree", f"{dst} isn't a regular pack file")
            _verify_pack(dst, item)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def _write_atomic(path, raw):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.replace(tmp, path)


def stored_info(name, size, mode):
    """Header shared by the developer's packer and the console's delta installer."""
    zi = zipfile.ZipInfo(name, DATE)
    zi.create_system = 3
    zi.external_attr = (stat.S_IFREG | mode) << 16
    zi.file_size = size
    return zi


def pack(src, out, *, manifest_path=None, cart_url=None, release=None, compress=True, stored_limit=None,
         large_first=False, hashes=None):
    """Writes src's tree to out as a .cmx (without manifest.json) and writes
    the sibling out.json (.cmx.json) beside it. Returns the Manifest.
    An optional PackHashes receives the combined digest and stored member hashes."""
    obj = _load_manifest_obj(src, manifest_path=manifest_path)
    m, files, local_packs = _checked_tree(src, obj, manifest_path)
    local_cover = _local_cover_rel(src, obj)

    out_abs = os.path.abspath(out)
    out_dir = os.path.dirname(out_abs)
    os.makedirs(out_dir, exist_ok=True)
    tmp = out_abs + ".part"
    protected = {os.path.realpath(p) for p in (out_abs, tmp, out_abs + ".json", out_abs + ".json.part")}
    if local_cover:
        cover_dest = os.path.realpath(os.path.join(out_dir, local_cover))
        if cover_dest in protected or os.path.commonpath([os.path.realpath(out_dir), cover_dest]) != os.path.realpath(out_dir):
            raise manifest.Refused("bad_tree", "cover conflicts with the output cartridge or is outside its directory")
        protected.add(cover_dest + ".part")
    for rel, item in local_packs.items():
        source = os.path.join(src, rel)
        dest = os.path.join(out_dir, rel)
        if os.path.realpath(source) in protected or os.path.realpath(dest) in protected:
            raise manifest.Refused("bad_tree", f"pack {rel} conflicts with the output cartridge or manifest")
        if os.path.commonpath([os.path.realpath(dest), os.path.realpath(out_dir)]) != os.path.realpath(out_dir):
            raise manifest.Refused("bad_tree", f"pack {rel} points outside the output directory")
        _publish_local_pack(source, dest, item)
    files = [entry for entry in files if entry[0] != local_cover]
    if stored_limit is not None:
        # Allow room for local and central headers, ZIP64 extras and both names.
        # An oversized tree may still fit the console's cart limit if deflated.
        stored_bytes = 128 + sum(os.path.getsize(full) + 2 * len(rel.encode()) + 160
                                 for rel, full, _ in files)
        compress = stored_bytes > stored_limit
    if large_first and not compress:
        # Keep large assets at stable offsets when smaller files grow or shrink.
        files.sort(key=lambda entry: (-os.path.getsize(entry[1]), entry[0]))
    method = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
    member_hashes = {}
    with zipfile.ZipFile(tmp, "w", method) as z:
        for rel, full, mode in files:
            executable = mode & 0o111 or rel == m.exec[0]
            zi = stored_info(rel, os.path.getsize(full), 0o755 if executable else 0o644)
            zi.compress_type = method
            # ZipFile.open uses the level on the entry when passed a ZipInfo.
            zi._compresslevel = 9 if compress else None
            with open(full, "rb") as f, z.open(zi, "w", force_zip64=zi.file_size >= (1 << 31)) as entry_out:
                if hashes is None or compress:
                    shutil.copyfileobj(f, entry_out, length=1 << 20)
                else:
                    member = hashlib.sha256()
                    while chunk := f.read(1 << 20):
                        entry_out.write(chunk)
                        member.update(chunk)
                    member_hashes[rel] = member.hexdigest()
    os.replace(tmp, out_abs)

    if local_cover is not None:
        src_cover = os.path.join(src, *local_cover.split("/"))
        dst_cover = os.path.join(out_dir, *local_cover.split("/"))
        if os.path.realpath(src_cover) != os.path.realpath(dst_cover):
            os.makedirs(os.path.dirname(dst_cover), exist_ok=True)
            tmp_cover = dst_cover + ".part"
            shutil.copyfile(src_cover, tmp_cover)
            os.replace(tmp_cover, dst_cover)

    sidecar = manifest.build_sidecar(
        out_abs,
        obj,
        cart_url=cart_url or urllib.parse.quote(os.path.basename(out_abs), safe="-._~"),
        release=release,
    )
    raw_sidecar = (json.dumps(sidecar, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    if len(raw_sidecar) > manifest.MANIFEST_MAX:
        raw_sidecar = json.dumps(sidecar, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(raw_sidecar) > manifest.MANIFEST_MAX:
            raise manifest.Refused("manifest_damaged", "packed manifest exceeds the 64 KiB sidecar limit")
    _write_atomic(manifest.sidecar_path(out_abs), raw_sidecar)
    if hashes is not None:
        archive_sha = sidecar["cart"]["sha256"]
        manifest_sha = hashlib.sha256(raw_sidecar).hexdigest()
        hashes.digest = hashlib.sha256(f"{archive_sha}:{manifest_sha}".encode("ascii")).hexdigest()
        hashes.members = member_hashes
    return m


def positive_release(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("release must be a positive integer")
    return number


def add_arguments(p):
    p.add_argument("src", help="the tree: manifest.json (or --manifest) and the program it names")
    p.add_argument("-o", "--output", required=True, help="the .cmx to write (also writes <output>.json)")
    p.add_argument("--manifest", dest="manifest_path",
                   help="manifest JSON file to read instead of <src>/manifest.json")
    p.add_argument("--cart-url",
                   help="URL to record in cart.url (default: output basename)")
    p.add_argument("--release", type=positive_release, default=None,
                   help="positive integer release number for monotonic update protection")


def run(a):
    try:
        m = pack(a.src, a.output, manifest_path=a.manifest_path,
                 cart_url=a.cart_url, release=a.release)
    except manifest.Refused as e:
        print(f"couchmix-pack: refused {e.reason}: {e.detail}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:
        print(f"couchmix-pack: {e}", file=sys.stderr)
        return 1
    sidecar = manifest.sidecar_path(a.output)
    print(f"{a.output}: {m.name or os.path.basename(a.src)}, {os.path.getsize(a.output)} bytes")
    print(f"{sidecar}: manifest written")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="Pack a cart tree into a .cmx and sibling .cmx.json.")
    add_arguments(p)
    return run(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
