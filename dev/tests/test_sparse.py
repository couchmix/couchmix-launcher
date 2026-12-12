"""Tests for the pure-Python Android sparse image encoder and decoder."""
import hashlib
import io
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import sparse


class SparseCodecTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_roundtrip_mixed_raw_and_zero_runs_with_chunk_cap(self):
        blk = 4096
        raw_data = (
            b"\xaa" * blk                  # 1 raw block
            + bytes(blk * 5)               # 5 zero blocks (split across cap=3 -> 3 + 2)
            + bytes(range(256)) * 16 * 4   # 4 raw blocks (split across cap=3 -> 3 + 1)
            + bytes(blk * 2)               # 2 zero blocks
            + b"\x55" * blk                # 1 raw block
        )
        out_path = self.base / "out.simg"
        seen = []
        size, chunks = sparse.encode(
            io.BytesIO(raw_data), 0, len(raw_data), out_path,
            block_size=blk, max_chunk_blocks=3,
            progress=lambda done, total: seen.append((done, total)),
        )
        self.assertEqual(size, out_path.stat().st_size)
        # 1 raw + (3 zero + 2 zero) + (3 raw + 1 raw) + 2 zero + 1 raw = 7 chunks
        self.assertEqual(chunks, 7)
        self.assertLess(size, len(raw_data))
        self.assertEqual(seen[-1], (len(raw_data), len(raw_data)))

        rebuilt = io.BytesIO()
        decoded_len = sparse.decode(out_path, rebuilt)
        self.assertEqual(decoded_len, len(raw_data))
        self.assertEqual(rebuilt.getvalue(), raw_data)

    def test_all_zero_multi_window_fast_path(self):
        # 8 MiB of zeros spans two 4 MiB streaming read windows.
        total = 8 * 1024 * 1024
        out_path = self.base / "zeros.simg"
        size, chunks = sparse.encode(io.BytesIO(bytes(total)), 0, total, out_path, max_chunk_blocks=1024)
        self.assertEqual(chunks, 2)
        self.assertEqual(size, 28 + 2 * 16)
        rebuilt = io.BytesIO()
        sparse.decode(out_path, rebuilt)
        self.assertEqual(len(rebuilt.getvalue()), total)
        self.assertFalse(any(rebuilt.getvalue()))

    def test_rejects_unaligned_and_truncated_inputs(self):
        out_path = self.base / "bad.simg"
        with self.assertRaisesRegex(Fail, "multiple of 4096"):
            sparse.encode(io.BytesIO(b"abc"), 0, 3, out_path)
        with self.assertRaisesRegex(Fail, "unexpected EOF"):
            sparse.encode(io.BytesIO(b"x" * 4096), 0, 8192, out_path)

    @unittest.skipUnless(shutil.which("simg2img"), "requires simg2img for cross-tool check")
    def test_simg2img_decodes_our_sparse_image_identically(self):
        blk = 4096
        raw_data = b"\xde\xad\xbe\xef" * (blk // 4) + bytes(blk * 10) + b"\x12\x34" * (blk // 2)
        simg = self.base / "cross.simg"
        restored = self.base / "restored.raw"
        sparse.encode(io.BytesIO(raw_data), 0, len(raw_data), simg)
        subprocess.run(["simg2img", str(simg), str(restored)], check=True)
        self.assertEqual(hashlib.sha256(restored.read_bytes()).hexdigest(),
                         hashlib.sha256(raw_data).hexdigest())


if __name__ == "__main__":
    unittest.main()
