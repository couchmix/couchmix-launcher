"""Builders for the library tests: tiny wasm modules written byte by byte,
carts zipped around them, and zips built by hand for the cases zipfile won't
write (lying sizes, encryption flags, bombs).

No tests in here; the test_library_* modules import it.
"""

import io
import json
import os
import struct
import sys
import warnings
import zipfile
import zlib

SPIKE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(SPIKE, "tests")
FIXTURES = os.path.join(TESTS, "fixtures")
CARTS = os.path.join(SPIKE, "carts", "out")
for p in (SPIKE, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

MiB = 1 << 20


# ─── wasm ─────────────────────────────────────────────────────────────────

def leb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def name(s):
    b = s.encode()
    return leb(len(b)) + b


def section(sid, payload):
    return bytes([sid]) + leb(len(payload)) + payload


def limits(lo, hi=None, flags=0):
    if hi is not None:
        flags |= 0x01
    return bytes([flags]) + leb(lo) + (leb(hi) if hi is not None else b"")


def imp_func(mod, field):
    return (mod, field, b"\x00" + leb(0))


def imp_mem(lo=1, hi=None, flags=0):
    return ("env", "memory", b"\x02" + limits(lo, hi, flags))


def imp_global(mod, field):
    return (mod, field, b"\x03\x7f\x00")


def wasm(imports=(), funcs=("wc_get_info", "wc_render", "wc_init"), memory=(1, None, 0),
         export_memory=True, exports=(), customs=(), code=None, tail=b""):
    """A module that's valid as far as the validator looks.

    imports: (module, name, desc) from imp_*; funcs: exported functions,
    defined here; memory: (min pages, max pages or None, extra flags) or
    None; exports: extra (name, kind, index); customs: custom sections
    (name, bytes) put before the code section; code: the code section's
    payload, or None for real empty bodies; tail: bytes after it."""
    out = b"\0asm\x01\x00\x00\x00"
    out += section(1, leb(1) + b"\x60\x00\x00")  # one type: () -> ()
    if imports:
        out += section(2, leb(len(imports)) + b"".join(name(m) + name(f) + d for m, f, d in imports))
    out += section(3, leb(len(funcs)) + b"\x00" * len(funcs))
    if memory is not None:
        lo, hi, flags = memory
        out += section(5, leb(1) + limits(lo, hi, flags))
    nimp = sum(1 for _, _, d in imports if d[0] == 0)
    ex = [(f, 0, nimp + i) for i, f in enumerate(funcs)]
    if export_memory:
        ex.append(("memory", 2, 0))
    ex += list(exports)
    out += section(7, leb(len(ex)) + b"".join(name(n) + bytes([k]) + leb(i) for n, k, i in ex))
    for cname, payload in customs:
        out += section(0, name(cname) + payload)
    if code is None:
        code = leb(len(funcs)) + b"\x02\x00\x0b" * len(funcs)
    out += section(10, code)
    return out + tail


# ─── carts ────────────────────────────────────────────────────────────────

DEFAULT_MANIFEST = {"name": "Test Cart", "version": "1.2.3", "abi": 3, "entry": "cart.wasm"}


def cart(manifest=DEFAULT_MANIFEST, wasm_bytes=None, files=(), wasm_name="cart.wasm",
         compression=zipfile.ZIP_DEFLATED):
    """A .wasc as bytes. manifest: dict, raw str/bytes, or None for none.
    files: extra (name, bytes), duplicates allowed."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names
        with zipfile.ZipFile(buf, "w", compression) as z:
            if manifest is not None:
                raw = manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest)
                z.writestr("manifest.json", raw)
            if wasm_bytes is not False:
                z.writestr(wasm_name, wasm() if wasm_bytes is None else wasm_bytes)
            for n, data in files:
                z.writestr(n, data)
    return buf.getvalue()


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


def raw_zip(entries, prefix=b""):
    """A zip built by hand. entries: dicts with name, data (what's stored),
    and optionally method, crc, usize (the declared uncompressed size),
    flags. Offsets are relative to the start of the zip, after prefix."""
    local, central = b"", b""
    for e in entries:
        nm = e["name"].encode()
        data = e["data"]
        method = e.get("method", 0)
        crc = e.get("crc", zlib.crc32(data) if method == 0 else 0)
        usize = e.get("usize", len(data))
        flags = e.get("flags", 0)
        off = len(local)
        local += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, method, 0, 0x21,
                             crc, len(data), usize, len(nm), 0) + nm + data
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, flags, method, 0, 0x21,
                               crc, len(data), usize, len(nm), 0, 0, 0, 0, 0, off) + nm
    eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries),
                       len(central), len(local), 0)
    return prefix + local + central + eocd


def deflate(data):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def deflate_zeros(n, head=b""):
    """Raw deflate of head + n zero bytes, built in pieces so a bomb never
    sits in memory. Returns (stream, crc of the whole)."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    out = [c.compress(head)]
    crc = zlib.crc32(head)
    zero = bytes(MiB)
    left = n
    while left:
        k = min(left, MiB)
        out.append(c.compress(zero[:k]))
        crc = zlib.crc32(zero[:k], crc)
        left -= k
    out.append(c.flush())
    return b"".join(out), crc


def bomb_cart(unpacked, declared=None, head=None):
    """cart.wasm that really unpacks to `unpacked` bytes and declares
    `declared` (default: the truth)."""
    head = wasm() if head is None else head
    stream, crc = deflate_zeros(unpacked - len(head), head)
    return raw_zip([
        {"name": "manifest.json", "data": json.dumps(DEFAULT_MANIFEST).encode()},
        {"name": "cart.wasm", "data": stream, "method": 8, "crc": crc,
         "usize": unpacked if declared is None else declared},
    ])


def patch_declared_size(data, entry, size):
    """Rewrite an entry's uncompressed size in both its local header and the
    central directory, leaving everything else alone."""
    b = bytearray(data)
    nm = entry.encode()
    i = 0
    while (i := b.find(b"PK\x03\x04", i)) != -1:
        n = struct.unpack_from("<H", b, i + 26)[0]
        if bytes(b[i + 30:i + 30 + n]) == nm:
            struct.pack_into("<I", b, i + 22, size)
        i += 4
    i = 0
    while (i := b.find(b"PK\x01\x02", i)) != -1:
        n = struct.unpack_from("<H", b, i + 28)[0]
        if bytes(b[i + 46:i + 46 + n]) == nm:
            struct.pack_into("<I", b, i + 24, size)
        i += 4
    return bytes(b)


def fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def spike_cart(name):
    with open(os.path.join(CARTS, name), "rb") as f:
        return f.read()
