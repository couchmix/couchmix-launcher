"""A rotated vendor repository or stale cache must never change the locked payload."""
import hashlib
import csv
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

    def test_mirror_first_then_builds_offline(self):
        with mock.patch.object(bsp, "urlopen", return_value=Response(self.good)) as fetch:
            path, via = bsp.acquire(self.row, self.cache, self.mirror)
            self.assertEqual(via, self.mirror + "/arch%2Bsource.tar.gz")
            fetch.assert_called_once_with(via, timeout=90)
        self.assertEqual(path.read_bytes(), self.good)
        with mock.patch.object(bsp, "urlopen", side_effect=AssertionError):
            self.assertEqual(bsp.acquire(self.row, self.cache, self.mirror), (path, "cache"))

    def stage(self, rows, dest, require_mirror=False):
        lock = self.cache / "bsp.lock"
        with lock.open("w") as out:
            writer = csv.DictWriter(out, fieldnames=self.row, delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)
        records = self.cache / "records.tsv"
        bsp.stage(lock, self.cache / "downloads", self.cache / dest, self.mirror, records,
                  require_mirror=require_mirror)
        with records.open() as report:
            return list(csv.DictReader(report, delimiter="\t"))

    def test_upstream_provenance_and_strict_publication_on_a_warm_cache(self):
        self.row["filename"] = "arch~1+source.tar.gz"
        mirror = self.mirror + "/arch.1%2Bsource.tar.gz"
        gone = HTTPError(mirror, 404, "Missing", {}, None)
        with mock.patch.object(bsp, "urlopen", side_effect=[gone, Response(self.good)]) as fetch:
            result, = self.stage([self.row], "local")
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [mirror, self.upstream])
            self.assertEqual((result["obtained_from"], result["mirror"]), (self.upstream, ""))
        with mock.patch.object(bsp, "urlopen", side_effect=gone) as fetch:
            with self.assertRaisesRegex(ValueError, "could not fetch verified"):
                self.stage([self.row], "release-failed", require_mirror=True)
            fetch.assert_called_once_with(mirror, timeout=90)
        with mock.patch.object(bsp, "urlopen", return_value=Response(self.good)):
            result, = self.stage([self.row], "release", require_mirror=True)
            self.assertEqual((result["obtained_from"], result["mirror"]), (mirror, mirror))
            self.assertTrue((self.cache / "release/files/arch~1+source.tar.gz").is_file())
        with mock.patch.object(bsp, "urlopen", side_effect=AssertionError):
            result, = self.stage([self.row], "cached")
            self.assertEqual((result["obtained_from"], result["mirror"]), ("cache", ""))

    def test_github_name_collisions_fail_before_downloading(self):
        rows = [dict(self.row, filename=f"arch{part}1.tar.gz") for part in ("~", ".")]
        with mock.patch.object(bsp, "urlopen", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "duplicate GitHub mirror asset"):
                self.stage(rows, "release", require_mirror=True)

    def test_bad_cache_and_corrupt_sources_fail_closed(self):
        cache = self.cache / self.row["filename"]
        cache.write_bytes(b"x" * len(self.good))
        with mock.patch.object(bsp, "urlopen",
                               side_effect=[Response(b"truncated"), Response(b"y" * len(self.good))]):
            with self.assertRaisesRegex(ValueError, "could not fetch verified"):
                bsp.acquire(self.row, self.cache, self.mirror)
        self.assertFalse(any(self.cache.glob(".bsp-*")))

    def test_empty_mirror_fetches_upstream_and_blocks_require_mirror(self):
        self.mirror = ""
        with mock.patch.object(bsp, "urlopen", return_value=Response(self.good)) as fetch:
            result, = self.stage([self.row], "unmirrored")
            fetch.assert_called_once_with(self.upstream, timeout=90)
            self.assertEqual((result["obtained_from"], result["mirror"]), (self.upstream, ""))
        with mock.patch.object(bsp, "urlopen", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "BSP mirror URL is required"):
                self.stage([self.row], "unmirrored-strict", require_mirror=True)
