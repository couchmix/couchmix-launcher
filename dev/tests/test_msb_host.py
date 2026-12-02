"""Offline coverage for explicit runtime installation and native host diagnostics."""
import contextlib
import hashlib
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import msb_host as host
from sdk.host import windows_arch


class HostChecks(unittest.TestCase):
    def test_platform_diagnostics_precede_install(self):
        cases = (("Darwin", "x86_64", "Apple Silicon"), ("Linux", "x86_64", "/dev/kvm"),
                 ("Windows", "x86_64", "HypervisorPlatform"), ("Windows", "aarch64", "requires an x64"),
                 ("Linux", "riscv64", "does not support"))
        for system, arch, expected in cases:
            with self.subTest(system=system, arch=arch), \
                    patch.object(host.platform, "system", return_value=system), \
                    patch.object(host, "_native_arch", return_value=arch), \
                    patch.object(host.os, "access", return_value=False), \
                    patch.object(host, "windows_hypervisor_present", return_value=False), \
                    patch.object(host.artifacts, "install") as download:
                self.assertIn(expected, host.sim_host_issue())
                with self.assertRaisesRegex(RuntimeError, expected):
                    host.ensure_msb(install=True)
                download.assert_not_called()

    def test_missing_windows_arch_query_cannot_admit_emulated_python(self):
        import ctypes
        with patch.object(ctypes, "windll", None, create=True), \
                patch.object(host.platform, "machine", return_value="AMD64"), \
                patch.dict(os.environ, PROCESSOR_ARCHITECTURE="AMD64"):
            self.assertEqual(windows_arch(), "unknown")

    def test_rosetta_reports_the_native_architecture(self):
        with patch.object(host.platform, "machine", return_value="x86_64"), \
                patch.object(host.subprocess, "check_output", return_value=b"1\n"):
            self.assertEqual(host._native_arch("Darwin"), "aarch64")


@unittest.skipIf(os.name == "nt", "uses a POSIX script to stand in for the native executable")
class Bootstrap(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        self.root = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.target = "linux-x86_64"
        self.cache = self.root / "cache"
        self.bundle = self.root / ("microsandbox-" + self.target + ".tar.gz")
        self.source = self.root / "msb"
        self.source.write_text('#!/bin/sh\n'
                               'case "$1" in\n'
                               '  --version) echo "msb 0.8.4";;\n'
                               '  doctor) test "$MSB_BACKEND" = local;;\n'
                               '  *) exit 7;;\n'
                               'esac\n')
        self.source.chmod(0o755)
        with tarfile.open(self.bundle, "w:gz") as archive:
            archive.add(self.source, "msb")
        self.pin = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        self.context.enter_context(patch.object(host, "_cache", return_value=self.cache))
        self.context.enter_context(patch.object(host, "_target", return_value=self.target))
        self.context.enter_context(patch.dict(host.BUNDLES, {self.target: self.pin}))
        self.context.enter_context(patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(self.root),
                                             MSB_HOME=str(self.root / "upstream"), MSB_BACKEND="remote"))
        self.context.enter_context(patch.object(host.shutil, "which", return_value=None))
        self.context.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def test_missing_noninteractive_and_declined_prompt_never_fetch(self):
        with patch.object(host.artifacts, "install") as download:
            with self.assertRaisesRegex(RuntimeError, "--install-msb"):
                host.ensure_msb()
            with patch("builtins.input", return_value="no") as prompt:
                with self.assertRaisesRegex(RuntimeError, "--install-msb"):
                    host.ensure_msb(interactive=True)
                prompt.assert_called_once()
            download.assert_not_called()
            self.assertFalse(self.cache.exists())

    def test_consent_verification_and_cached_reuse(self):
        with patch("builtins.input", return_value="Y"):
            exe = Path(host.ensure_msb(interactive=True))
        self.assertTrue(exe.is_absolute())
        self.assertEqual(exe.read_bytes(), self.source.read_bytes())
        self.bundle.unlink()
        self.assertEqual(host.ensure_msb(), str(exe))

    def test_wrong_download_digest_never_installs(self):
        self.bundle.write_bytes(b"corrupted")
        with self.assertRaisesRegex(RuntimeError, "SHA-256"):
            host.ensure_msb(install=True)
        self.assertFalse((self.cache / "microsandbox" / self.pin).exists())

    def test_external_wrong_version_is_preserved(self):
        self.source.write_text('#!/bin/sh\necho "msb 0.8.4-rc.1"\n')
        with patch.object(host.shutil, "which", return_value=str(self.source)):
            with self.assertRaisesRegex(RuntimeError, "--install-msb"):
                host.ensure_msb()
            self.assertNotEqual(host.ensure_msb(install=True), str(self.source))
        self.assertIn("0.8.4-rc.1", self.source.read_text())

    def test_version_warnings_and_broken_external_runtime(self):
        with patch.object(host.shutil, "which", return_value=str(self.source)):
            self.source.write_text('#!/bin/sh\necho warning >&2\nif test "$1" = --version; then echo "msb 0.8.4"; fi\n')
            self.assertEqual(host.ensure_msb(), str(self.source))
            self.source.write_text('broken executable')
            self.assertNotEqual(host.ensure_msb(install=True), str(self.source))

    def test_explicit_install_recovers_from_failed_external_doctor(self):
        self.source.write_text('#!/bin/sh\nif test "$1" = --version; then echo "msb 0.8.4"; else exit 1; fi\n')
        with patch.object(host.shutil, "which", return_value=str(self.source)):
            self.assertNotEqual(host.ensure_msb(install=True), str(self.source))

    def test_existing_runtime_doctor_failure_is_actionable(self):
        self.source.write_text('#!/bin/sh\nif test "$1" = --version; then echo "msb 0.8.4"; '
                               'else printf "\\033[31mHVF unavailable\\033[0m\\n"; exit 1; fi\n')
        with patch.object(host.shutil, "which", return_value=str(self.source)), \
                patch.object(host.artifacts, "install") as download:
            with self.assertRaisesRegex(RuntimeError, "msb doctor failed") as err:
                host.ensure_msb()
        self.assertIn("HVF unavailable", str(err.exception))
        self.assertNotIn("\x1b", str(err.exception))
        download.assert_not_called()
