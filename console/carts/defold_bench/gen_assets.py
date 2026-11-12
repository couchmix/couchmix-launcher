#!/usr/bin/env python3
"""Deterministic pure-Python generator for Defold benchmark textures and glTF meshes."""

import base64
import json
import math
from pathlib import Path
import struct
import zlib

HERE = Path(__file__).resolve().parent
ASSETS_DIR = HERE / "project" / "assets"

PALETTE_HEX = (
    "ee6d59",
    "f0cb5a",
    "76cbb0",
    "84b3ed",
    "c77dff",
    "56cfe1",
)


def hex_to_rgb(hex_str: str) -> tuple[float, float, float]:
    return (
        int(hex_str[0:2], 16) / 255.0,
        int(hex_str[2:4], 16) / 255.0,
        int(hex_str[4:6], 16) / 255.0,
    )


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def write_rgba_png(path: Path, width: int, height: int, rgba_bytes: bytes) -> None:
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
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"not a PNG file: {path}")
    pos = 8
    width = height = 0
    idat_parts: list[bytes] = []
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        chunk_data = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", chunk_data)
            if (bit_depth, color_type) != (8, 6):
                raise ValueError(f"expected RGBA8 PNG in {path}, got bit_depth={bit_depth} color_type={color_type}")
        elif tag == b"IDAT":
            idat_parts.append(chunk_data)
        elif tag == b"IEND":
            break
    raw_scanlines = zlib.decompress(b"".join(idat_parts))
    stride = width * 4
    out = bytearray(width * height * 4)
    for y in range(height):
        src = y * (stride + 1)
        if raw_scanlines[src] != 0:
            raise ValueError(f"unsupported PNG scanline filter {raw_scanlines[src]} in {path}")
        dst = y * stride
        out[dst : dst + stride] = raw_scanlines[src + 1 : src + 1 + stride]
    return width, height, bytes(out)


def gen_checker_circle(size_px: int, tint: tuple[float, float, float]) -> bytes:
    buf = bytearray(size_px * size_px * 4)
    half = (size_px - 1) * 0.5
    max_r = size_px * 0.46
    tr, tg, tb = tint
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
                r = int(round(clamp(lum * tr, 0.0, 1.0) * 255.0))
                g = int(round(clamp(lum * tg, 0.0, 1.0) * 255.0))
                b = int(round(clamp(lum * tb, 0.0, 1.0) * 255.0))
                a = int(round(edge_alpha * 255.0))
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = a
            idx += 4
    return bytes(buf)


def gen_radial_overdraw(size_px: int, tint: tuple[float, float, float]) -> bytes:
    buf = bytearray(size_px * size_px * 4)
    half = (size_px - 1) * 0.5
    inv_half = 1.0 / max(1.0, half)
    tr, tg, tb = tint
    idx = 0
    for y in range(size_px):
        for x in range(size_px):
            nx = (x - half) * inv_half
            ny = (y - half) * inv_half
            r2 = nx * nx + ny * ny
            alpha = clamp(0.168 * math.exp(-2.4 * r2) + 0.012, 0.012, 0.18)
            core = clamp(1.0 - r2 * 0.42, 0.45, 1.0)
            buf[idx] = int(round(clamp(core * tr, 0.0, 1.0) * 255.0))
            buf[idx + 1] = int(round(clamp(core * tg, 0.0, 1.0) * 255.0))
            buf[idx + 2] = int(round(clamp(core * tb, 0.0, 1.0) * 255.0))
            buf[idx + 3] = int(round(alpha * 255.0))
            idx += 4
    return bytes(buf)


def gen_solid_rgba(size_px: int, tint: tuple[float, float, float]) -> bytes:
    r = int(round(clamp(tint[0], 0.0, 1.0) * 255.0))
    g = int(round(clamp(tint[1], 0.0, 1.0) * 255.0))
    b = int(round(clamp(tint[2], 0.0, 1.0) * 255.0))
    return bytes([r, g, b, 255]) * (size_px * size_px)


def pack_gltf(
    name: str,
    positions: list[tuple[float, float, float]],
    normals: list[tuple[float, float, float]],
    uvs: list[tuple[float, float]],
    indices: list[int],
) -> dict:
    pos_bin = b"".join(struct.pack("<fff", *p) for p in positions)
    nrm_bin = b"".join(struct.pack("<fff", *n) for n in normals)
    uv_bin = b"".join(struct.pack("<ff", *uv) for uv in uvs)
    idx_bin = b"".join(struct.pack("<H", i) for i in indices)
    if len(idx_bin) % 4 != 0:
        idx_bin_padded = idx_bin + b"\x00" * (4 - (len(idx_bin) % 4))
    else:
        idx_bin_padded = idx_bin

    blob = pos_bin + nrm_bin + uv_bin + idx_bin_padded
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]

    o_pos = 0
    o_nrm = o_pos + len(pos_bin)
    o_uv = o_nrm + len(nrm_bin)
    o_idx = o_uv + len(uv_bin)

    return {
        "asset": {"generator": "couchmix-defold-bench", "version": "2.0"},
        "scene": 0,
        "scenes": [{"name": "Scene", "nodes": [0]}],
        "nodes": [{"mesh": 0, "name": name}],
        "materials": [{"name": "default"}],
        "meshes": [
            {
                "name": name,
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2},
                        "indices": 3,
                        "material": 0,
                    }
                ],
            }
        ],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions),
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
                "type": "VEC3",
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "count": len(normals),
                "type": "VEC3",
            },
            {
                "bufferView": 2,
                "componentType": 5126,
                "count": len(uvs),
                "type": "VEC2",
            },
            {
                "bufferView": 3,
                "componentType": 5123,
                "count": len(indices),
                "type": "SCALAR",
            },
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": o_pos, "byteLength": len(pos_bin), "target": 34962},
            {"buffer": 0, "byteOffset": o_nrm, "byteLength": len(nrm_bin), "target": 34962},
            {"buffer": 0, "byteOffset": o_uv, "byteLength": len(uv_bin), "target": 34962},
            {"buffer": 0, "byteOffset": o_idx, "byteLength": len(idx_bin), "target": 34963},
        ],
        "buffers": [
            {
                "byteLength": len(blob),
                "uri": "data:application/octet-stream;base64," + base64.b64encode(blob).decode("ascii"),
            }
        ],
    }


def gen_sphere_gltf(radius: float = 0.42, radial_segments: int = 16, lat_rings: int = 9) -> dict:
    # 16 radial segments x 9 latitudinal bands = 16 * 9 * 2 = 288 triangles
    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    uvs: list[tuple[float, float]] = []
    indices: list[int] = []

    stride = radial_segments + 1
    for r in range(lat_rings + 1):
        v = r / lat_rings
        phi = v * math.pi
        sin_phi = math.sin(phi)
        cos_phi = math.cos(phi)
        for s in range(radial_segments + 1):
            u = s / radial_segments
            theta = u * 2.0 * math.pi
            nx = sin_phi * math.sin(theta)
            ny = cos_phi
            nz = sin_phi * math.cos(theta)
            positions.append((nx * radius, ny * radius, nz * radius))
            normals.append((nx, ny, nz))
            uvs.append((u, 1.0 - v))

    for r in range(lat_rings):
        for s in range(radial_segments):
            v00 = r * stride + s
            v10 = (r + 1) * stride + s
            v11 = (r + 1) * stride + (s + 1)
            v01 = r * stride + (s + 1)
            indices.extend((v00, v10, v11, v00, v11, v01))

    return pack_gltf("bench_sphere", positions, normals, uvs, indices)


def gen_postfx_quad_gltf() -> dict:
    positions = [
        (-1.0, -1.0, 0.0),
        (1.0, -1.0, 0.0),
        (1.0, 1.0, 0.0),
        (-1.0, 1.0, 0.0),
    ]
    normals = [(0.0, 0.0, 1.0)] * 4
    uvs = [
        (0.0, 0.0),
        (1.0, 0.0),
        (1.0, 1.0),
        (0.0, 1.0),
    ]
    indices = [0, 1, 2, 0, 2, 3]
    return pack_gltf("postfx_quad", positions, normals, uvs, indices)


def generate_all(out_dir: Path = ASSETS_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, hex_col in enumerate(PALETTE_HEX):
        rgb = hex_to_rgb(hex_col)
        write_rgba_png(out_dir / f"sprite_{i}.png", 32, 32, gen_checker_circle(32, rgb))
        write_rgba_png(out_dir / f"glow_{i}.png", 256, 256, gen_radial_overdraw(256, rgb))
        write_rgba_png(out_dir / f"pal_{i}.png", 4, 4, gen_solid_rgba(4, rgb))

    white = (1.0, 1.0, 1.0)
    write_rgba_png(out_dir / "sprite_white.png", 32, 32, gen_checker_circle(32, white))
    write_rgba_png(out_dir / "glow_white.png", 256, 256, gen_radial_overdraw(256, white))
    write_rgba_png(out_dir / "pal_white.png", 4, 4, gen_solid_rgba(4, white))

    sphere = gen_sphere_gltf()
    (out_dir / "sphere.gltf").write_text(json.dumps(sphere, indent=2) + "\n")
    quad = gen_postfx_quad_gltf()
    (out_dir / "postfx_quad.gltf").write_text(json.dumps(quad, indent=2) + "\n")


if __name__ == "__main__":
    generate_all()
