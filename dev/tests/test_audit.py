"""Offline checks for the HTTPS download fallback and cartridge ELF auditing."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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

    def test_stream_diagnostics_and_cancellation(self):
        command = [sys.executable, "-c", "import sys; print('missing dylib', file=sys.stderr); sys.exit(1)"]
        with self.assertRaisesRegex(OSError, "exit code 1\nmissing dylib"), \
                artifacts._command_stream(command, "download failed") as stream:
            self.assertEqual(stream.read(), b"")

        command = [sys.executable, "-c",
                   "import sys, time; sys.stderr.write('x' * 100000); print('ready', flush=True); time.sleep(3)"]
        spawn = subprocess.Popen
        children = []

        def observe(*args, **kwargs):
            children.append(spawn(*args, **kwargs))
            return children[-1]

        with mock.patch.object(subprocess, "Popen", side_effect=observe), self.assertRaises(KeyboardInterrupt):
            with artifacts._command_stream(command, "test download") as stream:
                self.assertEqual(stream.readline().strip(), b"ready")
                raise KeyboardInterrupt
        self.assertNotIn(children[0].returncode, (None, 0))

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

    def test_an_addon_has_nothing_to_link(self):
        # Data for a game: its bin/game is just a file, and isn't looked at.
        tree = self.root / "addon"
        make_tree(tree, program=b"not an ELF", manifest={
            "couchmix": 1, "id": "com.example.levels", "addon": {"for": "com.example.game"}})
        none = {"program": None, "machine": None, "interp": None, "needed": [], "bundled": []}
        self.assertEqual(audit.audit_tree(tree), none)
        cart = self.root / "levels.cmx"
        pack.pack(str(tree), str(cart))
        self.assertEqual(audit.audit_archive(cart), none)

    def test_hardware_warnings_from_pack_and_static_audit(self):
        tree, archive = self.root / "tree", self.root / "game.cmx"
        obj = {"couchmix": 1, "id": "example.game", "exec": ["bin/game"],
               "hardware": {"graphics": {"gles": "3.1"}}}
        make_tree(tree, manifest=obj, program=elf(needed=("libvulkan.so.1",)))
        warnings = []
        pack.pack(tree, archive, warn=warnings.append)
        self.assertIn("libvulkan.so.1", warnings[0])
        for report in (audit.audit_tree(tree), audit.audit_archive(archive)):
            self.assertEqual(report["warnings"], warnings)
            self.assertEqual(report["hardware"], obj["hardware"])
        obj["hardware"]["graphics"]["vulkan"] = "1.0"
        (tree / "manifest.json").write_text(json.dumps(obj))
        self.assertNotIn("warnings", audit.audit_tree(tree))
        obj["hardware"]["graphics"] = {}
        (tree / "manifest.json").write_text(json.dumps(obj))
        with self.assertRaisesRegex(manifest.Refused, "hardware.graphics"):
            audit.audit_tree(tree)
        del obj["exec"]
        obj["addon"] = {"for": "example.game"}
        (tree / "manifest.json").write_text(json.dumps(obj))
        self.assertIn('"hardware"', audit.audit_tree(tree)["warnings"][0])

    def test_bundled_engine_linking_vulkan_warns_for_opengl_only_game(self):
        tree, archive = self.root / "tree", self.root / "game.cmx"
        make_tree(tree, manifest={"couchmix": 1, "id": "example.game", "exec": ["bin/game"],
                                  "hardware": {"graphics": {"gl": "3.0"}}},
                  program=elf(needed=("libengine.so.1",)),
                  files=[("lib/libengine.so.1", elf(interp=False, needed=("libvulkan.so.1",)))])
        pack.pack(tree, archive)
        for report in (audit.audit_tree(tree), audit.audit_archive(archive)):
            self.assertIn("libvulkan.so.1", report["warnings"][0])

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
