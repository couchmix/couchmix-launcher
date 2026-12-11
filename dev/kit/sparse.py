"""Pure-Python Android sparse image (0xED26FF3A) streaming encoder and decoder.

Produces v1.0 sparse images using CHUNK_TYPE_RAW (0xCAC1) for non-zero blocks
and CHUNK_TYPE_FILL (0xCAC2, fill=0) for all-zero runs so overwritten UFS
partitions have stale zero blocks explicitly cleared without relying on host
`img2simg`. Chunks are capped at 64 MiB (16384 x 4 KiB blocks) so bootloaders
that allocate per-chunk buffers (including Qualcomm ABL/OpenABL) stay well
within heap limits and `fastboot` can split cleanly on max-download-size.
"""
import os
import struct
from pathlib import Path

from cli_common import Fail

SPARSE_MAGIC = 0xED26FF3A
MAJOR_VERSION = 1
MINOR_VERSION = 0
FILE_HDR_SZ = 28
CHUNK_HDR_SZ = 12
CHUNK_TYPE_RAW = 0xCAC1
CHUNK_TYPE_FILL = 0xCAC2
CHUNK_TYPE_DONT_CARE = 0xCAC3
CHUNK_TYPE_CRC32 = 0xCAC4

DEFAULT_BLOCK_SIZE = 4096
DEFAULT_MAX_CHUNK_BLOCKS = 16384  # 64 MiB per chunk
READ_BLOCKS = 1024  # 4 MiB streaming read window


def _pack_file_header(block_size, total_blocks, total_chunks):
    return struct.pack(
        "<IHHHHIIII",
        SPARSE_MAGIC,
        MAJOR_VERSION,
        MINOR_VERSION,
        FILE_HDR_SZ,
        CHUNK_HDR_SZ,
        block_size,
        total_blocks,
        total_chunks,
        0,
    )


def _pack_chunk_header(chunk_type, chunk_blocks, total_bytes):
    return struct.pack("<HHII", chunk_type, 0, chunk_blocks, total_bytes)


def encode_stream(source, length, out_path, *, block_size=DEFAULT_BLOCK_SIZE,
                  max_chunk_blocks=DEFAULT_MAX_CHUNK_BLOCKS, progress=None):
    """Stream `length` bytes from `source` into an Android sparse image at `out_path`.

    Returns (sparse_file_size, total_chunks).
    """
    if block_size <= 0 or block_size % 4:
        raise Fail(f"invalid sparse block size: {block_size}")
    if length <= 0 or length % block_size:
        raise Fail(f"sparse image length ({length}) must be a positive multiple of {block_size}")
    if max_chunk_blocks <= 0:
        raise Fail("max_chunk_blocks must be positive")

    total_blocks = length // block_size
    zero_block = bytes(block_size)
    zero_fill = b"\x00\x00\x00\x00"
    total_chunks = 0
    raw_hdr_pos = None
    raw_blocks = 0
    zero_blocks = 0

    out_path = Path(out_path)
    with out_path.open("wb") as dest:
        dest.write(_pack_file_header(block_size, total_blocks, 0))

        def flush_raw():
            nonlocal raw_hdr_pos, raw_blocks, total_chunks
            if raw_blocks == 0:
                return
            end_pos = dest.tell()
            dest.seek(raw_hdr_pos)
            dest.write(_pack_chunk_header(CHUNK_TYPE_RAW, raw_blocks, CHUNK_HDR_SZ + raw_blocks * block_size))
            dest.seek(end_pos)
            raw_hdr_pos = None
            raw_blocks = 0
            total_chunks += 1

        def flush_zero():
            nonlocal zero_blocks, total_chunks
            while zero_blocks > 0:
                n = min(zero_blocks, max_chunk_blocks)
                dest.write(_pack_chunk_header(CHUNK_TYPE_FILL, n, CHUNK_HDR_SZ + 4))
                dest.write(zero_fill)
                zero_blocks -= n
                total_chunks += 1

        remaining = length
        done = 0
        read_size = READ_BLOCKS * block_size
        while remaining > 0:
            want = min(remaining, read_size)
            buf = bytearray()
            while len(buf) < want:
                part = source.read(want - len(buf))
                if not part:
                    raise Fail("unexpected EOF while building Android sparse image")
                buf.extend(part)
            view = memoryview(buf)
            # Fast path: entire 4 MiB read window is all zeros.
            if not any(buf):
                flush_raw()
                zero_blocks += want // block_size
                if zero_blocks >= max_chunk_blocks:
                    flush_zero()
            else:
                for off in range(0, want, block_size):
                    blk = view[off:off + block_size]
                    if blk == zero_block:
                        flush_raw()
                        zero_blocks += 1
                        if zero_blocks >= max_chunk_blocks:
                            flush_zero()
                    else:
                        if zero_blocks:
                            flush_zero()
                        if raw_blocks >= max_chunk_blocks:
                            flush_raw()
                        if raw_hdr_pos is None:
                            raw_hdr_pos = dest.tell()
                            dest.write(bytes(CHUNK_HDR_SZ))
                        dest.write(blk)
                        raw_blocks += 1
            remaining -= want
            done += want
            if progress:
                progress(done, length)

        flush_raw()
        flush_zero()
        size = dest.tell()
        dest.seek(0)
        dest.write(_pack_file_header(block_size, total_blocks, total_chunks))
        dest.flush()
        os.fsync(dest.fileno())
    return size, total_chunks


def encode(source, offset, length, out_path, **kwargs):
    """Seek `source` to `offset` and encode `length` bytes to an Android sparse image."""
    source.seek(offset)
    return encode_stream(source, length, out_path, **kwargs)


def decode(sparse_path, out_stream):
    """Decode an Android sparse image into `out_stream` (for verification/tests)."""
    with Path(sparse_path).open("rb") as src:
        header = src.read(FILE_HDR_SZ)
        if len(header) != FILE_HDR_SZ:
            raise Fail("truncated sparse image header")
        magic, major, minor, file_hdr_sz, chunk_hdr_sz, blk_sz, total_blks, total_chunks, _ = struct.unpack(
            "<IHHHHIIII", header
        )
        if magic != SPARSE_MAGIC or major != 1 or file_hdr_sz < FILE_HDR_SZ or chunk_hdr_sz < CHUNK_HDR_SZ:
            raise Fail("invalid Android sparse image header")
        if file_hdr_sz > FILE_HDR_SZ:
            src.seek(file_hdr_sz - FILE_HDR_SZ, os.SEEK_CUR)
        emitted = 0
        for _ in range(total_chunks):
            ch = src.read(CHUNK_HDR_SZ)
            if len(ch) != CHUNK_HDR_SZ:
                raise Fail("truncated sparse chunk header")
            ctype, _, chunk_blks, total_sz = struct.unpack("<HHII", ch)
            if chunk_hdr_sz > CHUNK_HDR_SZ:
                src.seek(chunk_hdr_sz - CHUNK_HDR_SZ, os.SEEK_CUR)
            payload_sz = total_sz - chunk_hdr_sz
            if ctype == CHUNK_TYPE_RAW:
                expected = chunk_blks * blk_sz
                if payload_sz != expected:
                    raise Fail("sparse RAW chunk payload size mismatch")
                left = expected
                while left:
                    data = src.read(min(left, 1 << 20))
                    if not data:
                        raise Fail("truncated sparse RAW chunk")
                    out_stream.write(data)
                    left -= len(data)
                emitted += chunk_blks
            elif ctype == CHUNK_TYPE_FILL:
                if payload_sz != 4:
                    raise Fail("sparse FILL chunk must have 4-byte pattern")
                pattern = src.read(4)
                if len(pattern) != 4:
                    raise Fail("truncated sparse FILL chunk")
                block = pattern * (blk_sz // 4)
                for _ in range(chunk_blks):
                    out_stream.write(block)
                emitted += chunk_blks
            elif ctype == CHUNK_TYPE_DONT_CARE:
                if payload_sz != 0:
                    raise Fail("sparse DONT_CARE chunk must have empty payload")
                zero = bytes(blk_sz)
                for _ in range(chunk_blks):
                    out_stream.write(zero)
                emitted += chunk_blks
            elif ctype == CHUNK_TYPE_CRC32:
                src.seek(payload_sz, os.SEEK_CUR)
            else:
                raise Fail(f"unsupported sparse chunk type {ctype:#x}")
        if emitted != total_blks:
            raise Fail(f"sparse block count mismatch ({emitted} != {total_blks})")
    return emitted * blk_sz
