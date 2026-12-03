"""Offline checks for archive caching, HTTPS fallback, and cartridge ELF auditing."""
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
sys.path.insert(0, str(DEV.parent / "console"))
from runner import manifest, pack
from kit import artifacts, audit
from test_tool import elf, make_tree


class AuditAndArtifacts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_verified_archive_cache(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo("bin/msb")
            data = b"runtime bytes"
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        archive = self.root / "root.tar.xz"
        archive.write_bytes(lzma.compress(buf.getvalue()))
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        pin = {"url": "https://example.invalid/" + archive.name, "sha256": digest}
        cache = self.root / "cache"
        progress = mock.Mock()
        size = archive.stat().st_size
        with mock.patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=str(self.root)):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                artifacts.install(cache, dict(pin, sha256="0" * 64))
            self.assertFalse(any(cache.iterdir()))
            target = artifacts.install(cache, pin, label="runtime", progress=progress)
            progress.assert_has_calls([mock.call("Downloading runtime", 0, None),
                                       mock.call("Downloading runtime", 0, size),
                                       mock.call("Downloading runtime", size, size),
                                       mock.call("Extracting runtime", None, None)])
            binary = target / "bin/msb"
            self.assertEqual(binary.read_bytes(), data)
            self.assertFalse(binary.is_symlink())
            archive.unlink()
            progress.reset_mock()
            self.assertEqual(artifacts.install(cache, pin, label="runtime", progress=progress), target)
            progress.assert_called_once_with("Using cached runtime", None, None)

    def test_stream_diagnostics_and_cancellation(self):
        command = [sys.executable, "-c", "import sys; print('missing dylib', file=sys.stderr); sys.exit(1)"]
        with self.assertRaisesRegex(OSError, "missing dylib"), \
                artifacts._command_stream(command, subprocess.DEVNULL, "decoder failed") as stream:
            with tarfile.open(fileobj=stream, mode="r|") as archive:
                list(archive)

        command = [sys.executable, "-c",
                   "import sys, time; sys.stderr.write('x' * 100000); print('ready', flush=True); time.sleep(3)"]
        spawn = subprocess.Popen
        children = []

        def observe(*args, **kwargs):
            children.append(spawn(*args, **kwargs))
            return children[-1]

        with mock.patch.object(subprocess, "Popen", side_effect=observe), self.assertRaises(KeyboardInterrupt):
            with artifacts._command_stream(command, subprocess.DEVNULL, "test download") as stream:
                self.assertEqual(stream.readline().strip(), b"ready")
                raise KeyboardInterrupt
        self.assertNotIn(children[0].returncode, (None, 0))

    def test_http_transfer_announces_total_and_first_64_kib(self):
        data = os.urandom(160_000)
        source = io.BytesIO(data)
        source.headers = {"Content-Length": str(len(data))}
        pin = {"url": "https://example.invalid/runtime.zip", "sha256": "0" * 64}
        progress = mock.Mock()
        with mock.patch.dict(os.environ, COUCHMIX_ARTIFACT_DIR=""), \
                mock.patch.object(artifacts.urllib.request, "urlopen", return_value=source), \
                self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            artifacts.install(self.root, pin, progress=progress, label="microsandbox")
        progress.assert_has_calls([mock.call("Downloading microsandbox", 0, None),
                                   mock.call("Downloading microsandbox", 0, len(data)),
                                   mock.call("Downloading microsandbox", 65536, len(data))])

    def test_windows_native_https_on_certificate_error(self):
        url = "https://example.invalid/asset"
        failure = artifacts.urllib.error.URLError(artifacts.ssl.SSLCertVerificationError("issuer unavailable"))
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=failure), \
                mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, SystemRoot="W"), \
                mock.patch.object(subprocess, "Popen") as spawn:
            child = spawn.return_value.__enter__.return_value
            child.stdout = io.BytesIO(b"pinned bytes")
            child.wait.return_value = 0
            with artifacts._release_stream(url) as source:
                self.assertEqual(source.read(), b"pinned bytes")
            cmd = spawn.call_args.args[0]
            self.assertEqual(Path(cmd[0]), Path("W") / "System32" / "curl.exe")
            self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
            self.assertNotIn("--insecure", cmd)
            self.assertEqual(cmd[-1], url)
            child.stdout = io.BytesIO()
            child.wait.return_value = child.returncode = 60
            with self.assertRaisesRegex(OSError, "exit code 60"), artifacts._release_stream(url) as source:
                source.read()

    def test_unix_curl_fallback_on_certificate_error(self):
        url = "https://example.invalid/asset"
        cert_failure = artifacts.urllib.error.URLError(artifacts.ssl.SSLCertVerificationError("missing root"))
        for plat, which_val, expected_curl in (
            ("darwin", "/usr/local/bin/curl", "/usr/bin/curl" if Path("/usr/bin/curl").is_file() else "/usr/local/bin/curl"),
            ("linux", "/usr/bin/curl", "/usr/bin/curl"),
        ):
            with self.subTest(platform=plat), \
                    mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=cert_failure), \
                    mock.patch.object(sys, "platform", plat), \
                    mock.patch.object(artifacts.shutil, "which", return_value=which_val), \
                    mock.patch.object(subprocess, "Popen") as spawn:
                child = spawn.return_value.__enter__.return_value
                child.stdout = io.BytesIO(b"unix bytes")
                child.wait.return_value = 0
                with artifacts._release_stream(url) as source:
                    self.assertEqual(source.read(), b"unix bytes")
                cmd = spawn.call_args.args[0]
                self.assertEqual(cmd[0], expected_curl)
                self.assertEqual(cmd[cmd.index("--proto-redir") + 1], "=https")
                self.assertNotIn("--insecure", cmd)
                self.assertEqual(cmd[-1], url)

        # Missing curl or non-certificate errors must re-raise the original URLError.
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=cert_failure), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(artifacts.shutil, "which", return_value=None):
            with self.assertRaises(artifacts.urllib.error.URLError):
                with artifacts._release_stream(url):
                    pass

        dns_failure = artifacts.urllib.error.URLError(OSError("name resolution failed"))
        with mock.patch.object(artifacts.urllib.request, "urlopen", side_effect=dns_failure), \
                mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(subprocess, "Popen") as spawn:
            with self.assertRaises(artifacts.urllib.error.URLError):
                with artifacts._release_stream(url):
                    pass
            spawn.assert_not_called()

    def test_archive_paths_and_link_types(self):
        for member in ("pkg/../escape", "/pkg/escape", "pkg/A:ads", "pkg/..\\escape"):
            with self.subTest(member=member), self.assertRaises(ValueError):
                artifacts._destination(self.root, member, "pkg")
        src = self.root / "bad.zip"
        with zipfile.ZipFile(src, "w") as archive:
            member = zipfile.ZipInfo("pkg/link")
            member.external_attr = 0o120777 << 16
            archive.writestr(member, "../escape")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            artifacts._extract(src, self.root, src.name, "pkg")

    def test_windows_archive_names(self):
        expected = self.root / "usr/lib/auxiliary.lib"
        with mock.patch.object(artifacts.os, "name", "nt"):
            self.assertEqual(artifacts._destination(self.root, "pkg/usr/lib/auxiliary.lib", "pkg"), expected)
            for member in ("pkg/con.txt", "pkg/AuX/foo", "pkg/COM1", "pkg/name.", "pkg/dir /lib"):
                with self.subTest(member=member), self.assertRaisesRegex(ValueError, "unsafe Windows"):
                    artifacts._destination(self.root, member, "pkg")

    def test_transitive_dt_needed_and_lib_alignment(self):
        tree = self.root / "tree"
        make_tree(tree, program=elf(needed=("libengine.so.1",)))
        libs = self.root / "libs"
        libs.mkdir()
        (libs / "libengine.so.1").write_bytes(elf(interp=False, needed=("libmathx.so.1",)))
        libmath = libs / "libmathx.so.1"
        libmath.write_bytes(elf(interp=False, needed=("libc.so.6",), align=4096))
        with self.assertRaisesRegex(manifest.Refused, "16 KiB"):
            audit.audit_tree(tree, bundle_from=[libs])
        self.assertFalse((tree / "lib").exists())
        libmath.write_bytes(elf(interp=False, needed=("libc.so.6",)))
        report = audit.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(report["needed"], ["libc.so.6", "libengine.so.1", "libmathx.so.1"])
        self.assertEqual(report["bundled"], ["libengine.so.1", "libmathx.so.1"])
        cart = self.root / "game.cmx"
        pack.pack(str(tree), str(cart))
        self.assertEqual(audit.audit_archive(cart), report)
        (tree / "lib/libmathx.so.1").unlink()
        pack.pack(str(tree), str(cart))
        with self.assertRaisesRegex(ValueError, "libmathx.so.1"):
            audit.audit_archive(cart)
        sidecar = cart.with_name(cart.name + ".json")
        changed = json.loads(sidecar.read_text())
        changed["cart"]["sha256"] = "f" * 64
        sidecar.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            audit.audit_archive(cart)

    def test_bundle_from_copies_versioned_soname_as_a_regular_file(self):
        tree, libs = self.root / "tree", self.root / "libs"
        soname = "libengine.so.1"
        make_tree(tree, program=elf(needed=(soname,)))
        libs.mkdir()
        real = libs / (soname + ".2.3")
        real.write_bytes(elf(interp=False, needed=("libc.so.6",)))
        link = libs / soname
        try:
            link.symlink_to(real.name)
        except OSError as error:
            self.skipTest(f"cannot create a build-directory SONAME symlink: {error}")

        outside = self.root / real.name
        real.rename(outside)
        real.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "outside its bundle directory"):
            audit.audit_tree(tree, bundle_from=[libs])
        self.assertFalse((tree / "lib").exists())

        real.unlink()
        outside.rename(real)
        result = audit.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(result["bundled"], [soname])
        copy = tree / "lib" / soname
        self.assertFalse(copy.is_symlink())
        self.assertEqual(copy.read_bytes(), real.read_bytes())

    def test_rebuild_refreshes_dependencies_after_validating_the_complete_set(self):
        tree, libs = self.root / "tree", self.root / "link output"
        engine = "libengine.so.1"
        codec = "libcodec.so.2"
        make_tree(tree, program=elf(needed=(engine,)))
        libs.mkdir()
        original = elf(interp=False, needed=("libm.so.6",))
        (libs / engine).write_bytes(original)
        audit.audit_tree(tree, bundle_from=[libs])
        installed = tree / "lib" / engine
        stamp = installed.stat().st_mtime_ns
        audit.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.stat().st_mtime_ns, stamp)

        # A manually shipped dlopen plugin stays under the project's control.
        plugin = tree / "lib/libplugin.so"
        plugin.write_bytes(original)
        (libs / plugin.name).write_bytes(b"unrelated file")
        changed = elf(interp=False, needed=(codec,))
        (libs / engine).write_bytes(changed)
        (libs / codec).write_bytes(elf(interp=False, align=4096))
        with self.assertRaisesRegex(manifest.Refused, "16 KiB"):
            audit.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.read_bytes(), original)
        self.assertFalse((installed.parent / codec).exists())
        (libs / codec).write_bytes(elf(interp=False, needed=("libc.so.6",)))
        report = audit.audit_tree(tree, bundle_from=[libs])
        self.assertEqual(installed.read_bytes(), changed)
        self.assertEqual(plugin.read_bytes(), original)
        self.assertEqual((installed.parent / codec).read_bytes(), (libs / codec).read_bytes())
        self.assertEqual(report, audit.audit_tree(tree))
