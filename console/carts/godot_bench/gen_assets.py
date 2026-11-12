#!/usr/bin/env python3
"""Deterministic pure-Python generator for Godot benchmark textures and .import sidecars."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import struct
import zlib

HERE = Path(__file__).resolve().parent
ASSETS_DIR = HERE / "project" / "assets"

SPRITE_CHECKER_SIZE = 32
OVERDRAW_GLOW_SIZE = 256

SPRITE_CHECKER_UID = "uid://2gyun4q5g6ra"
OVERDRAW_GLOW_UID = "uid://2gyun4q5g6rb"


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def write_rgba_png(path: Path, width: int, height: int, rgba_bytes: bytes) -> None:
    expected = width * height * 4
    if len(rgba_bytes) != expected:
        raise ValueError(f"expected {expected} RGBA bytes for {width}x{height}, got {len(rgba_bytes)}")

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag)
        crc = zlib.crc32(data, crc) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    stride = width * 4
    scanlines = bytearray()
    for y in range(height):
        scanlines.append(0)  # filter type 0 (None)
        row = y * stride
        scanlines.extend(rgba_bytes[row : row + stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(scanlines), level=9)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")
    path.write_bytes(png)


def read_rgba_png(path: Path) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGBA filter-0 PNG written by write_rgba_png."""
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


def gen_checker_circle(size_px: int = SPRITE_CHECKER_SIZE) -> bytes:
    """Untinted 32x32 white/grey checker circle with soft antialiased edge alpha."""
    buf = bytearray(size_px * size_px * 4)
    half = (size_px - 1) * 0.5
    max_r = size_px * 0.46
    idx = 0
    for y in range(size_px):
        for x in range(size_px):
            dx = x - half
            dy = y - half
            dist = math.sqrt(dx * dx + dy * dy)
            if dist > max_r + 0.8:
                r = g = b = a = 0
            else:
                edge_alpha = clamp(max_r + 0.8 - dist, 0.0, 1.0)
                cell = ((x >> 2) + (y >> 2)) & 1
                lum = 0.96 if cell == 0 else 0.58
                if dist > max_r - 1.8:
                    lum = 1.0
                c = int(round(clamp(lum, 0.0, 1.0) * 255.0))
                r = g = b = c
                a = int(round(edge_alpha * 255.0))
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a
            idx += 4
    return bytes(buf)


def gen_radial_overdraw(size_px: int = OVERDRAW_GLOW_SIZE) -> bytes:
    """Untinted 256x256 soft radial gradient matching _build_radial_overdraw_texture(256)."""
    buf = bytearray(size_px * size_px * 4)
    half = (size_px - 1) * 0.5
    inv_half = 1.0 / max(1.0, half)
    idx = 0
    for y in range(size_px):
        for x in range(size_px):
            nx = (x - half) * inv_half
            ny = (y - half) * inv_half
            r2 = nx * nx + ny * ny
            alpha = clamp(0.168 * math.exp(-2.4 * r2) + 0.012, 0.012, 0.18)
            core = clamp(1.0 - r2 * 0.42, 0.45, 1.0)
            c = int(round(clamp(core, 0.0, 1.0) * 255.0))
            buf[idx] = c
            buf[idx + 1] = c
            buf[idx + 2] = c
            buf[idx + 3] = int(round(alpha * 255.0))
            idx += 4
    return bytes(buf)


def make_texture_import(res_path: str, uid: str) -> str:
    """Deterministic Godot 4.7 lossless CompressedTexture2D .import sidecar."""
    filename = res_path.rsplit("/", 1)[-1]
    md5_hex = hashlib.md5(res_path.encode("utf-8")).hexdigest()
    ctex_path = f"res://.godot/imported/{filename}-{md5_hex}.ctex"
    return (
        "[remap]\n\n"
        'importer="texture"\n'
        'type="CompressedTexture2D"\n'
        f'uid="{uid}"\n'
        f'path="{ctex_path}"\n'
        "metadata={\n"
        '"vram_texture": false\n'
        "}\n\n"
        "[deps]\n\n"
        f'source_file="{res_path}"\n'
        f'dest_files=["{ctex_path}"]\n\n'
        "[params]\n\n"
        "compress/mode=0\n"
        "compress/high_quality=false\n"
        "compress/lossy_quality=0.7\n"
        "compress/uastc_level=0\n"
        "compress/rdo_quality_loss=0.0\n"
        "compress/hdr_compression=1\n"
        "compress/normal_map=0\n"
        "compress/channel_pack=0\n"
        "mipmaps/generate=false\n"
        "mipmaps/limit=-1\n"
        "roughness/mode=0\n"
        'roughness/src_normal=""\n'
        "process/channel_remap/red=0\n"
        "process/channel_remap/green=1\n"
        "process/channel_remap/blue=2\n"
        "process/channel_remap/alpha=3\n"
        "process/fix_alpha_border=false\n"
        "process/premult_alpha=false\n"
        "process/normal_map_invert_y=false\n"
        "process/hdr_as_srgb=false\n"
        "process/hdr_clamp_exposure=false\n"
        "process/size_limit=0\n"
        "detect_3d/compress_to=0\n"
    )


def generate_all(out_dir: Path = ASSETS_DIR, res_prefix: str = "res://assets") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    write_rgba_png(
        out_dir / "sprite_checker.png",
        SPRITE_CHECKER_SIZE,
        SPRITE_CHECKER_SIZE,
        gen_checker_circle(SPRITE_CHECKER_SIZE),
    )
    (out_dir / "sprite_checker.png.import").write_text(
        make_texture_import(f"{res_prefix}/sprite_checker.png", SPRITE_CHECKER_UID)
    )
    write_rgba_png(
        out_dir / "overdraw_glow.png",
        OVERDRAW_GLOW_SIZE,
        OVERDRAW_GLOW_SIZE,
        gen_radial_overdraw(OVERDRAW_GLOW_SIZE),
    )
    (out_dir / "overdraw_glow.png.import").write_text(
        make_texture_import(f"{res_prefix}/overdraw_glow.png", OVERDRAW_GLOW_UID)
    )


def ensure_assets(out_dir: Path = ASSETS_DIR) -> None:
    required = (
        out_dir / "sprite_checker.png",
        out_dir / "sprite_checker.png.import",
        out_dir / "overdraw_glow.png",
        out_dir / "overdraw_glow.png.import",
    )
    if not all(p.is_file() for p in required):
        generate_all(out_dir)


if __name__ == "__main__":
    generate_all()
