"""Read a Couchmix ZIP's stored metadata entries without seeking or inflating data."""

import struct
import zlib

from runner import manifest


COVER_MAX = 8 << 20
COVERS = {"cover.png": b"\x89PNG\r\n\x1a\n", "cover.jpg": b"\xff\xd8\xff"}
_LOCAL = struct.Struct("<4s5H3I2H")


def _exact(read, size):
    data = read(size)
    if len(data) < size:
        parts = bytearray(data)
        while len(parts) < size:
            chunk = read(size - len(parts))
            if not chunk:
                raise manifest.Refused("zip_damaged", "the cartridge's metadata entry is truncated")
            parts.extend(chunk)
        return bytes(parts)
    return data


def _entry(read, name, limit, offset, info):
    (magic, version, flags, method, dos_time, dos_date, crc, compressed,
     size, nlen, xlen) = _LOCAL.unpack(_exact(read, _LOCAL.size))
    if (magic != b"PK\x03\x04" or flags & ~0x800 or method != 0 or size != compressed
            or nlen != len(name) or _exact(read, nlen) != name.encode("ascii")):
        raise manifest.Refused("zip_ambiguous", f"the cartridge must start with stored metadata ({name})")
    if size > limit:
        reason = "manifest_damaged" if name == "manifest.json" else "too_large"
        raise manifest.Refused(reason, f"{name} exceeds its {limit}-byte limit")
    extra = _exact(read, xlen)
    date_time = (1980 + (dos_date >> 9), (dos_date >> 5) & 15, dos_date & 31,
                 dos_time >> 11, (dos_time >> 5) & 63, (dos_time & 31) * 2)
    if info is not None and (info.orig_filename != name or info.header_offset != offset
                             or version != (info.reserved << 8 | info.extract_version)
                             or info.date_time != date_time or info.extra != extra
                             or info.flag_bits != flags or info.compress_type != method
                             or info.compress_size != compressed or info.file_size != size or info.CRC != crc):
        raise manifest.Refused("zip_ambiguous", f"the ZIP directory disagrees with the prefix for {name}")
    data = _exact(read, size)
    if zlib.crc32(data) != crc:
        raise manifest.Refused("zip_damaged", f"the checksum for {name} is wrong")
    return data, offset + _LOCAL.size + nlen + xlen + size


def _prefix(read, manifest_limit, cover_limit, include_cover, infos):
    if infos is not None and not infos:
        raise manifest.Refused("zip_damaged", "the cartridge has no entries")
    raw, offset = _entry(read, "manifest.json", min(manifest_limit, manifest.MANIFEST_MAX), 0,
                         infos[0] if infos is not None else None)
    obj = manifest.loads(raw)
    try:
        if "cart" in obj:
            raise manifest.Refused("manifest_damaged", 'the embedded manifest contains a "cart" descriptor')
        name = manifest.Manifest(obj).cover
        cover = _cover(read, name, cover_limit, include_cover, offset, infos)
    except UnicodeEncodeError:
        raise manifest.Refused("manifest_damaged", "the manifest contains an invalid Unicode string",
                               manifest=obj) from None
    except manifest.Refused as r:
        r.manifest = obj
        raise
    return obj, cover


def _cover(read, name, cover_limit, include_cover, offset, infos):
    if name and name not in COVERS and not name.lower().startswith(("https://", "http://")):
        raise manifest.Refused("manifest_damaged", "an embedded cover must be named cover.png or cover.jpg")
    cover = None
    count = 1
    if include_cover and name in COVERS:
        if infos is not None and len(infos) < 2:
            raise manifest.Refused("zip_ambiguous", "the ZIP directory is missing the embedded cover")
        cover, offset = _entry(read, name, min(cover_limit, COVER_MAX), offset,
                               infos[1] if infos is not None else None)
        if not cover.startswith(COVERS[name]):
            raise manifest.Refused("zip_damaged", f"{name} has the wrong image format")
        count = 2
    if infos is not None and any(info.header_offset < offset for info in infos[count:]):
        raise manifest.Refused("zip_ambiguous", "a payload entry overlaps the cartridge metadata")
    return cover


def read_prefix(read, manifest_limit=manifest.MANIFEST_MAX, cover_limit=COVER_MAX, *, include_cover=True):
    """Read the manifest and optionally the cover, leaving the stream at the next entry."""
    return _prefix(read, manifest_limit, cover_limit, include_cover, None)


def read_archive_prefix(stream, infos, manifest_limit=manifest.MANIFEST_MAX, cover_limit=COVER_MAX):
    """Read metadata from byte zero and verify its offsets, sizes and CRCs against the directory."""
    stream.seek(0)
    return _prefix(stream.read, manifest_limit, cover_limit, True, infos)


def check_contract(sidecar_obj, embedded_obj):
    """Compare the normalized fields which govern execution, identity and updates."""
    sidecar, embedded = manifest.Manifest(sidecar_obj), manifest.Manifest(embedded_obj)
    for field in ("id", "release", "kind", "exec", "addon_for", "runtime", "env", "save_max", "native_scale", "hardware"):
        if getattr(sidecar, field) != getattr(embedded, field):
            raise manifest.Refused("manifest_mismatch", f"the sidecar and embedded manifest disagree on {field}")
