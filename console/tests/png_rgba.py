"""Read back the PNGs the bench carts' asset generators write.

console/carts/defold_bench/gen_assets.py and console/carts/godot_bench/
gen_assets.py write their textures with write_rgba_png; their tests decode
them with this to check the pixels.
"""

from pathlib import Path
import struct
import zlib


def read_rgba_png(path: Path) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGBA filter-0 PNG, as the bench carts' gen_assets.py
    write_rgba_png writes it: (width, height, RGBA bytes)."""
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"invalid PNG signature in {path}")
    offset = 8
    width = height = 0
    idat = bytearray()
    while offset < len(data):
        length = struct.unpack_from(">I", data, offset)[0]
        tag = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        crc_actual = struct.unpack_from(">I", data, offset + 8 + length)[0]
        crc_expected = zlib.crc32(payload, zlib.crc32(tag)) & 0xFFFFFFFF
        if crc_actual != crc_expected:
            raise ValueError(f"CRC mismatch in chunk {tag!r} of {path}")
        offset += 12 + length
        if tag == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", payload)
            if (bit_depth, color_type, comp, filt, interlace) != (8, 6, 0, 0, 0):
                raise ValueError(f"unsupported PNG header in {path}")
        elif tag == b"IDAT":
            idat.extend(payload)
        elif tag == b"IEND":
            break

    raw = zlib.decompress(bytes(idat))
    stride = width * 4
    if len(raw) != height * (1 + stride):
        raise ValueError(f"unexpected decompressed scanline length in {path}")
    rgba = bytearray(width * height * 4)
    for y in range(height):
        src = y * (1 + stride)
        if raw[src] != 0:
            raise ValueError(f"unsupported PNG row filter {raw[src]} at row {y} in {path}")
        dst = y * stride
        rgba[dst : dst + stride] = raw[src + 1 : src + 1 + stride]
    return width, height, bytes(rgba)
