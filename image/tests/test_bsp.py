"""A rotated vendor repository or stale cache must never change the locked payload."""
import hashlib
import importlib.util
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

path = Path(__file__).resolve().parents[1] / "bsp.py"
spec = importlib.util.spec_from_file_location("couchmix_bsp", path)
bsp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bsp)


class Response(BytesIO):
    def geturl(self):
        return "https://download.example/asset"


class PinnedBsp(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name)
        self.good = b"verified archive"
        self.upstream = "https://upstream.example/v1/arch+source.tar.gz"
        self.mirror = "https://mirror.example/releases/download/v1"
        self.row = dict(filename="arch+source.tar.gz", sha256=hashlib.sha256(self.good).hexdigest(),
                        size=str(len(self.good)), package="source", upstream=self.upstream)

    def test_rotated_upstream_recovers_from_mirror_then_builds_offline(self):
        gone = HTTPError(self.upstream, 404, "Pruned", {}, None)
        with mock.patch.object(bsp, "urlopen", side_effect=[gone, Response(self.good)]) as fetch:
            path, via = bsp.acquire(self.row, self.cache, self.mirror)
            self.assertEqual(via, self.mirror + "/arch%2Bsource.tar.gz")
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(path.read_bytes(), self.good)
        with mock.patch.object(bsp, "urlopen", side_effect=AssertionError):
            self.assertEqual(bsp.acquire(self.row, self.cache, self.mirror), (path, "cache"))

    def test_bad_cache_and_corrupt_sources_fail_closed(self):
        cache = self.cache / self.row["filename"]
        cache.write_bytes(b"x" * len(self.good))
        with mock.patch.object(bsp, "urlopen",
                               side_effect=[Response(b"truncated"), Response(b"y" * len(self.good))]):
            with self.assertRaisesRegex(ValueError, "could not fetch verified"):
                bsp.acquire(self.row, self.cache, self.mirror)
        self.assertFalse(any(self.cache.glob(".bsp-*")))
