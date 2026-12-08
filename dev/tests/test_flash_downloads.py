"""Download diagnostics, bounded release lookup, and checked Windows driver installation."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import artifacts, flash_host, flash_image, flash_tools


class FlashDownloads(unittest.TestCase):
    def test_bounded_release_lookup(self):
        full = json.dumps([{"tag_name": "kit", "assets": []}] * 100).encode()
        with mock.patch.object(flash_image, "_release_stream", side_effect=lambda url: io.BytesIO(full)) as request:
            with self.assertRaisesRegex(Fail, "--image PATH"):
                flash_image.latest_release("example/kit", "pi5")
        self.assertEqual(request.call_count, flash_image.MAX_RELEASE_PAGES)
        for page, call in enumerate(request.call_args_list, 1):
            self.assertIn(f"per_page=100&page={page}", call.args[0])

    def test_latest_release_defaults_to_stable_and_allows_prerelease_opt_in(self):
        pre_name = "couchmix-launcher-pi5-20261215-v0.1.0-3-gabcdef123456.img.xz"
        stable_name = "couchmix-launcher-pi5-20261208-v0.1.0.img.xz"
        prerelease = {"tag_name": "images-500-1", "prerelease": True,
                      "assets": [{"name": pre_name, "digest": "sha256:" + "1" * 64}, {"name": pre_name + ".sha256"}]}
        stable = {"tag_name": "v0.1.0", "prerelease": False,
                  "assets": [{"name": stable_name, "digest": "sha256:" + "2" * 64}, {"name": stable_name + ".sha256"}]}

        both = json.dumps([prerelease, stable]).encode()
        with mock.patch.object(flash_image, "_release_stream", side_effect=lambda url: io.BytesIO(both)):
            self.assertEqual(flash_image.latest_release("example/kit", "pi5")[0], "v0.1.0")
            self.assertEqual(flash_image.latest_release("example/kit", "pi5", prerelease=True)[0], "images-500-1")

        only_pre = json.dumps([prerelease]).encode()
        with mock.patch.object(flash_image, "_release_stream", side_effect=lambda url: io.BytesIO(only_pre)):
            with self.assertRaisesRegex(Fail, "--prerelease"):
                flash_image.latest_release("example/kit", "pi5")
            self.assertEqual(flash_image.latest_release("example/kit", "pi5", prerelease=True)[0], "images-500-1")

    @unittest.skipUnless(shutil.which("curl"), "requires curl")
    def test_curl_failure_reported_before_parsing_or_checksum(self):
        # A real curl error (protocol intentionally prohibited) returns no stdout.
        def failed(url):
            return artifacts._command_stream([shutil.which("curl"), "-q", "--silent", "--show-error",
                                              "--proto", "=https", "http://127.0.0.1"], "test curl failed")

        with mock.patch.object(flash_image, "_release_stream", side_effect=failed):
            with self.assertRaisesRegex(OSError, "test curl failed with exit code"):
                flash_image.latest_release("example/kit", "pi5")
            with mock.patch.object(flash_image, "latest_release", return_value=("test", "board.img.xz", None)), \
                    self.assertRaisesRegex(OSError, "test curl failed with exit code"):
                flash_image.resolve(None, "pi5")

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(flash_tools, "_release_stream", side_effect=failed), \
                mock.patch.dict(flash_tools.SHA256, {"bad": "0" * 64}), redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(OSError, "test curl failed with exit code"):
            flash_tools._install("bad", Path(tmp) / "bad")

    def test_image_download_reports_mib_as_it_arrives(self):
        data = bytes(3 * (1 << 20))
        digest = hashlib.sha256(data).hexdigest()
        name = "couchmix-launcher-pi5-test.img.xz"
        def fetch(url):
            return io.BytesIO(digest.encode() if url.endswith(".sha256") else data)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(flash_image, "cache_dir", return_value=Path(tmp)), \
                mock.patch.object(flash_image, "latest_release", return_value=("test", name, "sha256:" + digest)), \
                mock.patch.object(flash_image, "_release_stream", side_effect=fetch), \
                mock.patch.object(flash_image, "PROGRESS_BYTES", 1 << 20), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(flash_image.resolve(None, "pi5").read_bytes(), data)
        for mib in (1, 2, 3):
            self.assertIn(f"Downloaded {mib} MiB", err.getvalue())


class WindowsDriverStatus(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(sys, "platform", "win32"))
        self.enterContext(mock.patch.dict(os.environ, {"SystemRoot": "/sample/Windows"}))
        self.command = self.enterContext(mock.patch.object(flash_tools, "_driver_command",
                                         return_value=[str(Path(os.environ["SystemRoot"]) / "System32/pnputil.exe")]))
        self.run = self.enterContext(mock.patch.object(flash_tools.subprocess, "run"))
        self.snapshot = self.enterContext(mock.patch.object(flash_host, "recovery_devices"))
        self.unbound = flash_host.Recovery("pi5", "location-0", False, True)
        self.bound = flash_host.Recovery("pi5", "location-0", True, False)
        self.enterContext(mock.patch.object(flash_tools.time, "sleep"))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_conditional_success_requires_actual_binding(self):
        for code in (259, 3010):
            with self.subTest(code=code):
                self.run.return_value = subprocess.CompletedProcess([], code)
                self.snapshot.side_effect = [[self.unbound], [self.unbound],
                                             flash_host.DiscoveryPending("enumerating"), [self.bound]]
                flash_tools.ensure_windows_driver(self.unbound)
                self.snapshot.side_effect = None
                self.snapshot.return_value = [self.unbound]
                with self.assertRaisesRegex(Fail, "restart" if code == 3010 else "not bound"):
                    flash_tools.ensure_windows_driver(self.unbound)

    def test_other_drivers_and_other_failure_codes_are_fatal(self):
        self.snapshot.return_value = [self.unbound]
        self.run.return_value = subprocess.CompletedProcess([], 5)
        with self.assertRaisesRegex(Fail, "installer exit 5"):
            flash_tools.ensure_windows_driver(self.unbound)
        self.command.return_value = ["/sample/helper.exe"]
        self.run.return_value = subprocess.CompletedProcess([], 259)
        with self.assertRaisesRegex(Fail, "installer exit 259"):
            flash_tools.ensure_windows_driver(self.unbound)
