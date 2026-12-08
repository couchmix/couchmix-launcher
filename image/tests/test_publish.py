"""Image artifacts must match the verified build before a draft becomes visible."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish


class PublishTests(unittest.TestCase):
    sha = "01" * 20
    tag = "images-123-1"

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.expected = {}
        for board in publish.BOARDS:
            folder = self.root / ("couchmix-image-" + board)
            folder.mkdir()
            image = folder / f"couchmix-launcher-{board}-20261208-v0.2.0-100-g{self.sha[:12]}.img.xz"
            image.write_bytes(("verified " + board).encode())
            digest = hashlib.sha256(image.read_bytes()).hexdigest()
            checksum = folder / (image.name + ".sha256")
            checksum.write_bytes(f"{digest}  {image.name}\n".encode())
            self.expected[image.name] = "sha256:" + digest
            self.expected[checksum.name] = "sha256:" + hashlib.sha256(checksum.read_bytes()).hexdigest()
        self.git = self.enterContext(mock.patch.object(publish.subprocess, "check_output", return_value=self.sha + "\n"))
        self.gh = self.enterContext(mock.patch.object(publish, "_gh", side_effect=self.gh_call))
        self.record = None
        self.uploaded = {}
        self.corrupt = False
        self.tag_sha = None
        self.mutations = []

    def gh_call(self, *args, missing_ok=False):
        if args[0] == "api":
            return None if self.tag_sha is None else json.dumps({"object": {"sha": self.tag_sha}})
        command = args[1]
        if command == "view":
            return None if self.record is None else json.dumps(dict(self.record, assets=list(self.uploaded.values())))
        self.mutations.append(command)
        if command == "create":
            self.assertIn("--draft", args)
            self.assertIn("--prerelease", args)
            self.assertIn("--latest=false", args)
            self.record = {"tagName": args[2], "targetCommitish": args[args.index("--target") + 1],
                           "body": args[args.index("--notes") + 1], "isDraft": True, "isPrerelease": True}
        elif command == "upload":
            self.assertTrue(self.record["isDraft"])
            for filename in args[5:]:
                path = Path(filename)
                actual = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
                self.uploaded[path.name] = {"name": path.name, "state": "uploaded",
                                            "digest": "sha256:bad" if self.corrupt else actual}
        else:
            self.assertEqual(command, "edit")
            self.assertEqual({k: v["digest"] for k, v in self.uploaded.items()}, self.expected)
            self.assertIn("--draft=false", args)
            self.assertIn("--latest=false", args)
            self.record["isDraft"] = False
            self.tag_sha = self.sha

    def publish(self):
        publish.publish(self.root, publish.BOARDS, "owner/repo", self.sha, self.tag)

    def test_upload_verify_then_publish_and_retry(self):
        self.publish()
        self.assertEqual(self.mutations, ["create", "upload", "edit"])
        self.publish()
        self.assertEqual(self.mutations, ["create", "upload", "edit"])

    def test_corrupted_upload_never_published(self):
        self.corrupt = True
        with self.assertRaisesRegex(ValueError, "differs"):
            self.publish()
        self.assertEqual(self.mutations, ["create", "upload"])
        self.assertTrue(self.record["isDraft"])
        # A draft from an unrelated build must not be touched on retry.
        self.record["targetCommitish"] = "02" * 20
        with self.assertRaisesRegex(ValueError, "different build"):
            self.publish()
        self.assertEqual(self.mutations, ["create", "upload"])

    def test_missing_board_refused(self):
        with self.assertRaisesRegex(ValueError, "board artifacts"):
            publish.candidates(self.root, ["pi5"], self.sha)
        self.gh.assert_not_called()

    def test_bad_sidecar_or_revision_refused_before_creating_draft(self):
        path = next(self.root.glob("*/*.sha256"))
        path.write_text("0" * 64 + "\n")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.publish()
        self.git.return_value = "00" * 20
        with self.assertRaisesRegex(ValueError, "revision differs"):
            self.publish()
        self.gh.assert_not_called()

    def test_conflicting_tag_refused_before_creating_draft(self):
        self.tag_sha = "02" * 20
        with self.assertRaisesRegex(ValueError, "different commit"):
            self.publish()
        self.assertEqual(self.mutations, [])
