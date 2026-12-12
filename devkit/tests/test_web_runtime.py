"""Local Dev downloads only the paired console's verified web runtime."""
import hashlib
from http.client import IncompleteRead
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import web_runtime


class WebRuntimeCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / "cache"
        self.enterContext(mock.patch.object(web_runtime, "cache_root", return_value=self.cache))
        self.enterContext(mock.patch.object(web_runtime, "say"))
        self.fetch = self.enterContext(mock.patch.object(web_runtime, "_release_stream"))
        self.payload = b"runtime"
        self.pin = {"release": "web-runtime-v37", "asset": "couchmix-web-runtime-arm64.tar.zst",
                    "sha256": hashlib.sha256(self.payload).hexdigest(), "size": len(self.payload)}

    def test_cache_is_keyed_by_digest_and_rechecked_before_offline_use(self):
        self.fetch.return_value = io.BytesIO(self.payload)
        path = web_runtime.bundle(self.pin, "arm64")
        self.assertEqual(path, self.cache / "runtimes/web" / self.pin["sha256"] / self.pin["asset"])
        self.assertEqual(path.read_bytes(), self.payload)
        self.fetch.side_effect = OSError("offline")
        self.assertEqual(web_runtime.bundle(self.pin, "arm64"), path)
        self.fetch.assert_called_once()
        path.write_bytes(b"corrupt")  # same size
        with self.assertRaisesRegex(Fail, "Connect this computer"):
            web_runtime.bundle(self.pin, "arm64")
        self.fetch.side_effect = lambda url: io.BytesIO(self.payload)
        self.assertEqual(web_runtime.bundle(self.pin, "arm64").read_bytes(), self.payload)

    def test_new_console_pin_does_not_overwrite_the_previous_bundle(self):
        self.fetch.return_value = io.BytesIO(self.payload)
        old = web_runtime.bundle(self.pin, "arm64")
        data = b"x" * ((1 << 20) + 1)
        pin = dict(self.pin, release="web-runtime-v38", size=len(data), sha256=hashlib.sha256(data).hexdigest())
        self.fetch.return_value = io.BytesIO(data)
        tick = mock.Mock()
        new = web_runtime.bundle(pin, "arm64", tick)
        self.assertEqual(tick.call_count, 2)
        self.assertEqual(old.read_bytes(), self.payload)
        self.assertEqual(new.read_bytes(), data)

    def test_bad_pin_rejected_before_cache_or_download(self):
        for fields in ({"release": "../web-runtime-v1"}, {"asset": "../other"},
                       {"sha256": "../" + "0" * 61}, {"sha256": "f" * 63}, {"sha256": None},
                       {"size": True}, {"size": 0}, {"size": (512 << 20) + 1}):
            with self.subTest(fields=fields), self.assertRaisesRegex(Fail, "valid web runtime pin"):
                web_runtime.bundle({**self.pin, **fields}, "arm64")
        for arch in ("amd64", "web"):
            with self.subTest(arch=arch), self.assertRaises(Fail):
                web_runtime.bundle(self.pin, arch)
        self.assertFalse(self.cache.exists())
        self.fetch.assert_not_called()

    def test_incomplete_oversized_or_wrong_digest_never_enters_cache(self):
        for data in (self.payload[:-1], self.payload + b"!", b"corrupt"):
            self.fetch.return_value = io.BytesIO(data)
            with self.subTest(data=data), self.assertRaisesRegex(Fail, "size"):
                web_runtime.bundle(self.pin, "arm64")
            self.assertFalse(any(p.is_file() for p in self.cache.rglob("*")))

    def test_interrupted_http_stream_is_a_retryable_cli_error(self):
        stream = self.fetch.return_value.__enter__.return_value
        stream.read.side_effect = [self.payload[:2], IncompleteRead(b"n")]
        with self.assertRaisesRegex(Fail, "retry"):
            web_runtime.bundle(self.pin, "arm64")
        self.assertFalse(any(p.is_file() for p in self.cache.rglob("*")))
        self.fetch.return_value = io.BytesIO(self.payload)
        self.assertEqual(web_runtime.bundle(self.pin, "arm64").read_bytes(), self.payload)
