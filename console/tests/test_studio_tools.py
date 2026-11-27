"""console/studio/fetch_tools.py: pinned studio tools install checked, once."""

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from studio import fetch_tools  # noqa: E402

SCRIPT = b"#!/bin/sh\necho fake 1.0\n"


def _tar(path, members):
    with tarfile.open(path, "w:gz") as tar:
        for name, data, mode in members:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.SYMTYPE
                info.linkname = mode
            else:
                info.size = len(data)
                info.mode = mode
            tar.addfile(info, io.BytesIO(data) if data is not None else None)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class FetchToolsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp, True)
        self.dl = self.tmp / "dl"
        self.dl.mkdir()
        _tar(self.dl / "t3.tar.gz", [("t3-1/t3", SCRIPT, 0o755), ("t3-1/lib/x.js", b"x", 0o644),
                                    ("t3-1/lib/link", None, "x.js")])
        _tar(self.dl / "codex.tar.gz", [("codex-aarch64-unknown-linux-musl", SCRIPT, 0o755)])
        (self.dl / "claude").write_bytes(SCRIPT)
        self.pin = {
            "t3": {"version": "1", "kind": "tar", "strip": 1, "binary": "t3",
                   "url": f"file://{self.dl}/t3.tar.gz", "sha256": {"aarch64": _sha(self.dl / "t3.tar.gz")}},
            "claude": {"version": "2", "kind": "file", "binary": "claude",
                       "url": f"file://{self.dl}/claude", "sha256": {"aarch64": _sha(self.dl / "claude")}},
            "codex": {"version": "3", "kind": "tar", "strip": 0, "member": "codex-{arch}-unknown-linux-musl",
                      "binary": "codex", "url": f"file://{self.dl}/codex.tar.gz",
                      "sha256": {"aarch64": _sha(self.dl / "codex.tar.gz")}},
        }
        self.pin_file = self.tmp / "pin.json"
        self.pin_file.write_text(json.dumps(self.pin))
        self.root, self.bin = self.tmp / "root", self.tmp / "bin"

    def run_main(self):
        args = ["--root", str(self.root), "--bin-dir", str(self.bin), "--arch", "aarch64", "--cache", str(self.tmp)]
        with mock.patch.object(fetch_tools, "PIN", self.pin_file), mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(fetch_tools.main(args), 0)
        return out.getvalue()

    def test_installs_links_and_is_idempotent(self):
        out = self.run_main()
        self.assertEqual(out.count("installed"), 3)
        for name in ("t3", "claude", "codex"):
            exe = self.bin / name
            self.assertTrue(os.access(exe, os.X_OK), name)
            self.assertEqual(os.path.realpath(exe), str(self.root / f"{name}-{self.pin[name]['version']}" / name))
        self.assertTrue((self.root / "t3-1" / "lib" / "x.js").is_file())
        self.assertEqual(os.readlink(self.root / "t3-1" / "lib" / "link"), "x.js")
        self.assertEqual(self.run_main().count("up to date"), 3)

    def test_a_bumped_version_replaces_the_old_one(self):
        self.run_main()
        self.pin["claude"]["version"] = "2.1"
        self.pin_file.write_text(json.dumps(self.pin))
        self.run_main()
        self.assertFalse((self.root / "claude-2").exists())
        self.assertEqual(os.path.realpath(self.bin / "claude"), str(self.root / "claude-2.1" / "claude"))

    def test_checksum_mismatch_installs_nothing(self):
        self.pin["t3"]["sha256"]["aarch64"] = "0" * 64
        self.pin_file.write_text(json.dumps(self.pin))
        with self.assertRaises(ValueError):
            self.run_main()
        self.assertFalse((self.root / "t3-1").exists())
        self.assertFalse((self.bin / "t3").exists())

    def test_archive_escaping_its_dir_is_refused(self):
        _tar(self.dl / "t3.tar.gz", [("t3-1/t3", SCRIPT, 0o755), ("t3-1/../../evil", b"x", 0o644)])
        self.pin["t3"]["sha256"]["aarch64"] = _sha(self.dl / "t3.tar.gz")
        self.pin_file.write_text(json.dumps(self.pin))
        with self.assertRaises(tarfile.TarError):
            self.run_main()
        self.assertFalse((self.tmp / "evil").exists())
        self.assertFalse((self.root / "t3-1").exists())

    def test_the_real_pin_covers_both_arches(self):
        pin = json.loads(fetch_tools.PIN.read_text())
        for name, tool in pin.items():
            if name.startswith("_"):
                continue
            self.assertEqual(set(tool["sha256"]), {"aarch64", "x86_64"}, name)
            for arch in ("aarch64", "x86_64"):
                url = tool["url"].format(**fetch_tools.urlvars(tool, arch))
                self.assertTrue(url.startswith("https://"), url)


if __name__ == "__main__":
    unittest.main()
