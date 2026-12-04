"""Exercise kit release gates and retries without accessing GitHub."""
import copy
import importlib.util
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

DEV = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DEV))
import distribution

spec = importlib.util.spec_from_file_location("build_release", DEV / "build-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

TAG = "v1.2.3"


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root / "dist"
        self.remote = None
        self.writes = []
        self.interrupt = False
        self.repo = release.REPO
        self.visibility = "public"
        self.public_get = self.enter_patch(mock.patch.object(release.urllib.request, "urlopen",
                                             side_effect=self.anonymous_get))

    def anonymous_get(self, url, timeout):
        self.assertFalse(self.remote["isDraft"])
        base = f"https://github.com/{self.repo}/releases/download/{TAG}/"
        self.assertTrue(url.startswith(base))
        return io.BytesIO((self.dist / url[len(base):]).read_bytes())

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def gh(self, operation, action, tag, *args):
        if operation == "api":
            if action == f"repos/{self.repo}":
                self.assertEqual((tag, args), ("--jq", (".visibility",)))
                return self.visibility
            self.assertEqual((action, tag, args), ("--method", "DELETE", (f"repos/{self.repo}/releases/assets/12",)))
            self.assertTrue(self.remote["isDraft"])
            self.remote["assets"] = [item for item in self.remote["assets"] if item.get("state") != "starter"]
            self.writes.append("remove-starter")
            return
        self.assertEqual((operation, tag, args[:2]), ("release", TAG, ("-R", self.repo)))
        self.writes.append(action)
        if action == "create":
            self.assertIn("--draft", args)
            self.assertEqual("--verify-tag" in args, self.repo == release.REPO)
            self.assertIsNone(self.remote)
            self.remote = {"tagName": tag, "isDraft": True, "body": args[args.index("--notes") + 1], "assets": []}
        elif action == "upload":
            self.assertTrue(self.remote["isDraft"])
            for path in map(Path, args[2:]):
                self.assertNotIn(path.name, {a["name"] for a in self.remote["assets"]})
                self.remote["assets"].append({"name": path.name, "digest": "sha256:" + release.sha256(path)})
                if self.interrupt:
                    self.interrupt = False
                    raise ValueError("upload interrupted")
        elif action == "edit":
            self.assertIn("--draft=false", args)
            self.assertEqual("--verify-tag" in args, self.repo == release.REPO)
            self.remote["isDraft"] = False
        else:
            self.fail(action)

    def test_release_reproducible_and_resumable(self):
        release.build(TAG, self.dist)
        copy_dir = self.root / "rebuild"
        release.build(TAG, copy_dir)
        self.assertEqual({p.name: release.sha256(p) for p in self.dist.iterdir()},
                         {p.name: release.sha256(p) for p in copy_dir.iterdir()})
        with zipfile.ZipFile(self.dist / "couchmix.pyz") as app:
            self.assertEqual(app.namelist(), sorted(app.namelist()))
            self.assertEqual({f.date_time for f in app.infolist()}, {(1980, 1, 1, 0, 0, 0)})
            self.assertLessEqual(release.STARTER, set(app.namelist()))
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.interrupt = True
        with self.assertRaisesRegex(ValueError, "interrupted"):
            release.publish(TAG, self.dist)
        self.assertTrue(self.remote["isDraft"])
        self.remote["assets"].append({"name": "install.sh", "state": "starter", "size": 0,
                                      "apiUrl": f"https://api.github.com/repos/{release.REPO}/releases/assets/12"})
        release.publish(TAG, copy_dir)
        self.assertFalse(self.remote["isDraft"])
        self.assertEqual(self.writes, ["create", "upload", "remove-starter", "upload", "edit"])
        release.publish(TAG, self.dist)
        self.assertEqual(len(self.writes), 5)
        self.remote["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(ValueError, "differs"):
            release.publish(TAG, self.dist)
        self.assertEqual(len(self.writes), 5)

    def test_dedicated_public_release_repository(self):
        self.repo = "Studio/public-kits"
        release.build(TAG, self.dist, self.repo)
        version = subprocess.check_output([sys.executable, "-I", self.dist / "couchmix.pyz", "--version"],
                                          cwd=self.root, text=True)
        self.assertEqual(version.strip(), "couchmix " + release.version(TAG))
        prefix = f"https://github.com/{self.repo}/releases/download/"
        with zipfile.ZipFile(self.dist / "couchmix.pyz") as app:
            self.assertEqual(app.read("kit/repository.txt").decode("ascii").strip(), self.repo)
        for name in ("install.sh", "install.ps1"):
            self.assertIn(prefix, (self.dist / name).read_text())

        def view(repo, tag):
            self.assertEqual((repo, tag), (self.repo, TAG))
            return copy.deepcopy(self.remote)
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=view))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.visibility = "private"
        with self.assertRaisesRegex(ValueError, "must be public"):
            release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, [])
        self.visibility = "public"
        release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, ["create", "upload", "edit"])
        self.assertEqual(self.public_get.call_count, len(list(self.dist.iterdir())))
        self.public_get.side_effect = lambda *a, **kw: io.BytesIO(b"wrong public asset")
        with self.assertRaisesRegex(ValueError, "anonymous download differs"):
            release.publish(TAG, self.dist, self.repo)
        self.assertEqual(self.writes, ["create", "upload", "edit"])

    def test_retagged_or_rehomed_candidates_cannot_publish(self):
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        remote = self.enter_patch(mock.patch.object(distribution, "_release"))
        release.build(TAG, self.dist, "Studio/public-kits")
        with self.assertRaisesRegex(ValueError, "repository does not match"):
            release.publish(TAG, self.dist)
        release.build(TAG, self.dist)
        app = self.dist / "couchmix.pyz"
        with zipfile.ZipFile(app) as source:
            resources = {name: source.read(name) for name in source.namelist() if name != "kit/version.txt"}
        with zipfile.ZipFile(app, "w") as candidate:
            for name, contents in resources.items():
                candidate.writestr(name, contents)
            candidate.writestr("kit/version.txt", "1.2.2")
        with self.assertRaisesRegex(ValueError, "version does not match release tag"):
            release.publish(TAG, self.dist)
        remote.assert_not_called()
