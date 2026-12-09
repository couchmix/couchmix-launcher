"""Round-trip signed candidate artifacts through the release packaging entry points."""
import hashlib
import importlib.util
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ota", HERE / "ota.py")
ota = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ota)
from updater.artifacts import semver_key, verify_bundle, verify_manifest


class OtaRelease(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.folder)

    def test_publication_refuses_placeholders_and_duplicate_keys(self):
        signers = self.root / "signers"
        signers.write_text("# PLACEHOLDER public signing keys\n")
        with self.assertRaisesRegex(ValueError, "placeholders"):
            ota.production_keys(signers)
        active = self.key("active")
        signers.write_text(active * 2)
        with self.assertRaisesRegex(ValueError, "distinct recovery"):
            ota.production_keys(signers)
        signers.write_text(active + self.key("offline"))
        ota.production_keys(signers)

    def key(self, name):
        path = self.root / name
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path], check=True)
        return "release@couchmix " + path.with_suffix(".pub").read_text()

    def test_snapshot_can_advance_to_the_next_beta(self):
        version = runpy.run_path(str(HERE / "ab/version.py"))["version"]
        last_tag = subprocess.CompletedProcess([], 0, stdout="v1.2.2\n")
        with patch.object(subprocess, "check_output", side_effect=["", "45\n"]), \
                patch.object(subprocess, "run", return_value=last_tag):
            self.assertLess(semver_key(version()), semver_key("1.2.3-beta.1"))

    @unittest.skipUnless(shutil.which("zstd"), "needs zstd")
    def test_pack_sign_and_verify_both_boards(self):
        signers = self.root / "signers"
        signers.write_text(self.key("testkey"))
        for component in ("rootfs", "boot"):
            for suffix in ("", "-b"):
                (self.root / (component + suffix + ".img")).write_bytes(
                    hashlib.sha256((component + suffix).encode()).digest() * 1024)
        for board in ota.BOARDS:
            tag = "v1.2.3-rc.2"
            ota.pack(board, tag, "a"*40, self.root, self.root, "Controller fixes")
            manifest = self.root / ota.manifest_name(board, tag)
            ota.sign(manifest, self.root / "testkey", signers)
            doc = verify_manifest(manifest.read_bytes(), Path(str(manifest) + ".sig").read_bytes(), signers)
            self.assertEqual((doc["tag"], doc["channel"], doc["board"]), (tag, "beta", board))
            verify_bundle(self.root / doc["asset"], doc)
