"""Portable sector patches between the two signed slot images in an OTA archive."""
from pathlib import Path
import shutil
import struct

HEADER = struct.Struct("<8sQ")
RECORD = struct.Struct("<QI")
MAGIC = b"CMXAB01\0"
BLOCK = 4096
CHUNK = 1024 * 1024


def encode_delta(base_path, target_path, delta_path):
    """Encode changed runs of blocks, ending with an explicit end-of-image record."""
    size = Path(base_path).stat().st_size
    if not size or size % 512 or Path(target_path).stat().st_size != size:
        raise ValueError("slot images must have identical, positive sector-aligned sizes")
    with open(base_path, "rb") as base, open(target_path, "rb") as target, open(delta_path, "xb") as out:
        out.write(HEADER.pack(MAGIC, size))
        for start in range(0, size, CHUNK):
            length = min(size - start, CHUNK)
            old, new = base.read(length), target.read(length)
            if len(old) != length or len(new) != length:
                raise ValueError("slot image ended early")
            if old == new:
                continue
            run = None
            for pos in range(0, length, BLOCK):
                if old[pos:pos + BLOCK] != new[pos:pos + BLOCK]:
                    if run is None:
                        run = pos
                elif run is not None:
                    out.write(RECORD.pack(start + run, pos - run))
                    out.write(new[run:pos])
                    run = None
            if run is not None:
                out.write(RECORD.pack(start + run, length - run))
                out.write(new[run:])
        out.write(RECORD.pack(size, 0))


def _read(stream, n):
    data = stream.read(n)
    if len(data) != n:
        raise ValueError("truncated slot delta")
    return data


def patch_stream(target, delta, size):
    """Apply a signed B delta in-place to a seekable, uncommitted slot A copy."""
    if HEADER.unpack(_read(delta, HEADER.size)) != (MAGIC, size):
        raise ValueError("invalid slot delta header or base image size")
    end = 0
    while True:
        offset, length = RECORD.unpack(_read(delta, RECORD.size))
        if not length:
            if offset != size or delta.read(1):
                raise ValueError("invalid slot delta terminator")
            return
        if offset < end or offset % 512 or length % 512 or length > CHUNK or offset + length > size:
            raise ValueError("invalid slot delta extent")
        target.seek(offset)
        if target.write(_read(delta, length)) != length:
            raise OSError("short slot delta write")
        end = offset + length


def apply_delta(base_path, delta_path, output_path):
    """Materialize the signed B changes in a new file without mounting ext4/FAT."""
    size = Path(base_path).stat().st_size
    with open(base_path, "rb") as base, open(delta_path, "rb") as delta, open(output_path, "xb") as output:
        shutil.copyfileobj(base, output, CHUNK)
        patch_stream(output, delta, size)
