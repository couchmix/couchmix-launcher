"""Turn a source-included Godot cart (payload/game.zip) into a Godot .pck.

The console's official Godot export templates are built without path
overrides, so they refuse `--main-pack` and load only `game.pck` beside their
executable, and only in Godot's own pack format (a .zip there isn't read). A
source cart keeps its plain zip (what's shared, remixed and validated); at
launch the jail turns it into this pack (to_pck, cached by cached_pck) and
binds it as /run/couchmix/game/game.pck.

The format is the one Godot 4.7's PCKPacker writes (pack format 4): a
128-byte header ("GDPC", format, engine major/minor/patch, flags with
relative file base, file base, directory offset), the files aligned to 32
bytes, then the directory (count; per file: NUL-padded path without
"res://", offset from the file base, size, MD5, flags). Files are stored as
they are: GDScript, text scenes and project.godot load from source, as in the
editor. Godot needs the global script class cache an editor export writes
(.godot/global_script_class_cache.cfg) for `class_name`; one is generated
from the scripts unless the zip has its own.
"""

import hashlib
import os
import re
import struct
import tempfile
import zipfile

PACK_FORMAT = 4
PACK_REL_FILEBASE = 1 << 1
HEADER_BYTES = 128
ALIGN = 32
# The Godot the console runs (carts/godot/pin.json); a pack newer than the
# engine is refused by it, an older or equal one is read.
ENGINE_VERSION = (4, 7, 2)
CLASS_CACHE = ".godot/global_script_class_cache.cfg"
CHUNK = 1 << 20
# Bumped whenever this writer's output changes, so cached packs are remade.
WRITER_REVISION = 1

_CLASS_NAME = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*class_name\s+([A-Za-z_]\w*)(?:\s+extends\s+([A-Za-z_][\w.]*))?", re.M)
_EXTENDS = re.compile(r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*extends\s+([A-Za-z_][\w.]*|\"[^\"]+\")", re.M)
_ABSTRACT = re.compile(r"^\s*@abstract\b", re.M)
_TOOL = re.compile(r"^\s*@tool\b", re.M)


def _pad(n, align=ALIGN):
    return (align - n % align) % align


def _gd_string(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def class_cache(scripts):
    """The global_script_class_cache.cfg text for {res_path: source}."""
    entries = []
    for path, src in sorted(scripts.items()):
        m = _CLASS_NAME.search(src)
        if not m:
            continue
        base = m.group(2)
        if not base:
            e = _EXTENDS.search(src)
            base = e.group(1) if e else "RefCounted"
        if base.startswith('"'):
            # extends "res://other.gd": Godot records the native base it
            # resolves to; RefCounted is what an unresolved one falls back to.
            base = "RefCounted"
        entries.append({"base": base, "class": m.group(1), "path": path,
                        "is_abstract": bool(_ABSTRACT.search(src[:m.end()])),
                        "is_tool": bool(_TOOL.search(src))})
    entries.sort(key=lambda e: e["class"])
    items = []
    for e in entries:
        items.append("{\n"
                     f'"base": &{_gd_string(e["base"])},\n'
                     f'"class": &{_gd_string(e["class"])},\n'
                     '"icon": "",\n'
                     f'"is_abstract": {"true" if e["is_abstract"] else "false"},\n'
                     f'"is_tool": {"true" if e["is_tool"] else "false"},\n'
                     '"language": &"GDScript",\n'
                     f'"path": {_gd_string(e["path"])}\n'
                     "}")
    return "list=[" + ", ".join(items) + "]\n"


def _members(zf):
    """(name, ZipInfo) for the zip's regular files, in a stable order. The
    zip was validated at install (no traversal, links or devices)."""
    out = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = info.filename.replace("\\", "/").lstrip("/")
        if name.startswith("./"):
            name = name[2:]
        if not name or name.split("/")[0] in ("..",) or "/../" in f"/{name}/":
            raise ValueError(f"unsafe name in source pack: {info.filename!r}")
        out.append((name, info))
    out.sort(key=lambda t: t[0])
    return out


def to_pck(zip_path, out_path, engine_version=ENGINE_VERSION):
    """Write the Godot pack for the source zip at zip_path to out_path."""
    with zipfile.ZipFile(zip_path) as zf:
        members = _members(zf)
        names = {n for n, _ in members}
        extra = []
        if CLASS_CACHE not in names:
            scripts = {}
            for name, info in members:
                if name.endswith(".gd"):
                    with zf.open(info) as f:
                        scripts["res://" + name] = f.read().decode("utf-8", "replace")
            extra.append((CLASS_CACHE, class_cache(scripts).encode()))
        directory = []
        with open(out_path, "wb") as out:
            out.write(b"\0" * HEADER_BYTES)
            rel = 0

            def add(name, write_body):
                nonlocal rel
                md5 = hashlib.md5()
                size = write_body(md5)
                directory.append((name, rel, size, md5.digest()))
                pad = _pad(size)
                out.write(b"\0" * pad)
                rel += size + pad

            for name, info in members:
                def body(md5, info=info):
                    n = 0
                    with zf.open(info) as f:
                        for chunk in iter(lambda: f.read(CHUNK), b""):
                            md5.update(chunk)
                            out.write(chunk)
                            n += len(chunk)
                    return n
                add(name, body)
            for name, data in extra:
                def body(md5, data=data):
                    md5.update(data)
                    out.write(data)
                    return len(data)
                add(name, body)
            dir_offset = HEADER_BYTES + rel
            out.write(struct.pack("<I", len(directory)))
            for name, off, size, digest in directory:
                raw = name.encode("utf-8")
                raw += b"\0" * (4 - len(raw) % 4)  # NUL-terminated, padded to 4
                out.write(struct.pack("<I", len(raw)) + raw)
                out.write(struct.pack("<QQ", off, size) + digest + struct.pack("<I", 0))
            out.seek(0)
            out.write(struct.pack("<4sIIIIIQQ", b"GDPC", PACK_FORMAT, *engine_version,
                                  PACK_REL_FILEBASE, HEADER_BYTES, dir_offset))


def cache_dir_default():
    base = os.environ.get("COUCHMIX_PCK_CACHE")
    if base:
        return base
    xdg = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(xdg, "couchmix", "pck")


def cached_pck(zip_path, cache_dir=None, keep=16):
    """The pack for zip_path, made once per version of the zip.

    Keyed by the zip's identity (device, inode, size, mtime) and this
    writer's revision; written beside and renamed over, so a launch never
    sees half a pack. Only the `keep` most recently used packs stay."""
    cache_dir = cache_dir or cache_dir_default()
    os.makedirs(cache_dir, mode=0o700, exist_ok=True)
    st = os.stat(zip_path)
    key = hashlib.sha256(
        f"{WRITER_REVISION}:{ENGINE_VERSION}:{os.path.realpath(zip_path)}:{st.st_dev}:{st.st_ino}:"
        f"{st.st_size}:{st.st_mtime_ns}".encode()).hexdigest()[:32]
    path = os.path.join(cache_dir, key + ".pck")
    if os.path.isfile(path):
        os.utime(path)
    else:
        fd, tmp = tempfile.mkstemp(prefix=".pck-", dir=cache_dir)
        os.close(fd)
        try:
            to_pck(zip_path, tmp)
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    _prune(cache_dir, keep, path)
    return path


def _prune(cache_dir, keep, current):
    try:
        packs = [os.path.join(cache_dir, n) for n in os.listdir(cache_dir) if n.endswith(".pck")]
        packs.sort(key=lambda p: os.stat(p).st_mtime, reverse=True)
    except OSError:
        return
    for p in packs[keep:]:
        if p != current:
            try:
                os.unlink(p)
            except OSError:
                pass


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Convert a source cart's game.zip into a Godot .pck")
    ap.add_argument("zip")
    ap.add_argument("-o", "--out", required=True)
    a = ap.parse_args(argv)
    to_pck(a.zip, a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
