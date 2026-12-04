"""Exercise kit release gates and retries without accessing a registry or GitHub."""
import copy
import hashlib
import importlib.util
import io
import json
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
import distribution

spec = importlib.util.spec_from_file_location("build_release", DEV / "build-release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
smoke_spec = importlib.util.spec_from_file_location("installed_sim", DEV / "tests/installed-sim.py")
smoke = importlib.util.module_from_spec(smoke_spec)
smoke_spec.loader.exec_module(smoke)

TAG = "v1.2.3"


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dist = self.root / "dist"
        self.index = {"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                      "manifests": []}
        self.configs = {}
        for arch in ("amd64", "arm64"):
            digest = "sha256:" + hashlib.sha256(arch.encode()).hexdigest()
            platform = {"os": "linux", "architecture": arch}
            self.index["manifests"].append({"mediaType": "application/vnd.oci.image.manifest.v1+json",
                                            "platform": platform, "digest": digest})
            self.configs[digest] = dict(platform)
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

    def skopeo(self, cmd, timeout):
        raw = json.dumps(self.index).encode()
        root = "docker://" + release.image_repository(self.repo)
        self.assertEqual(cmd[:4], ["skopeo", "inspect", "--no-creds", "--raw"])
        if cmd[4:] in ([root + ":1.2.3"], [root + "@sha256:" + hashlib.sha256(raw).hexdigest()]):
            return raw
        self.assertEqual(cmd[4], "--config")
        self.assertTrue(cmd[5].startswith(root + "@"))
        return json.dumps(self.configs[cmd[5].split("@")[1]]).encode()

    def resolve(self):
        with mock.patch.object(subprocess, "check_output", side_effect=self.skopeo):
            return release.resolve_image(TAG, self.repo)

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

    def test_image_index_and_child_configs(self):
        image = self.resolve()
        self.assertEqual(image["image"], "ghcr.io/couchmix/dev-console:1.2.3")
        self.assertEqual(set(image["platforms"]), {"linux/amd64", "linux/arm64"})
        child = self.index["manifests"][1]
        self.configs[child["digest"]]["architecture"] = "amd64"
        with self.assertRaisesRegex(ValueError, "disagrees"):
            self.resolve()
        self.index["manifests"].pop()
        with self.assertRaisesRegex(ValueError, "needs both"):
            self.resolve()
        self.index["mediaType"] = "application/vnd.oci.image.manifest.v1+json"
        with self.assertRaisesRegex(ValueError, "image index"):
            self.resolve()
        with self.assertRaisesRegex(ValueError, "versioned release tag"):
            release.resolve_image("latest")

    def layout(self, name="layout", revisions=("commit", "commit")):
        layout = self.root / name
        blobs = layout / "blobs/sha256"
        blobs.mkdir(parents=True)

        def write(obj):
            raw = json.dumps(obj).encode()
            digest = hashlib.sha256(raw).hexdigest()
            (blobs / digest).write_bytes(raw)
            return {"digest": "sha256:" + digest, "size": len(raw)}

        index = copy.deepcopy(self.index)
        for entry, revision in zip(index["manifests"], revisions):
            labels = {"org.opencontainers.image.revision": revision}
            conf = write({**entry["platform"], "created": name, "config": {"Labels": labels}})
            entry.update(write({"config": conf}))
        index_ref = dict(write(index), mediaType=index["mediaType"])
        (layout / "index.json").write_text(json.dumps({"manifests": [index_ref]}))
        return layout, index_ref["digest"], index, blobs / conf["digest"].split(":")[1]

    def test_local_candidate_embeds_both_verified_index_children(self):
        layout, digest, index, conf = self.layout()
        pin = release.local_image(TAG, layout, digest, "commit")
        self.assertEqual(pin["digest"], digest)
        self.assertEqual(pin["platforms"], {"linux/" + e["platform"]["architecture"]: e["digest"]
                                           for e in index["manifests"]})
        conf.write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError, "differs from its descriptor"):
            release.local_image(TAG, layout)

    def test_smoke_requires_the_selected_release_owner_and_archive(self):
        layout, digest, _, _ = self.layout()
        repository = "Another-Owner/public-kit"
        pin = release.local_image(TAG, layout, digest, "commit", repository)
        release.build(TAG, self.dist, pin, repository)
        archive = self.root / "candidate.tar"
        with tarfile.open(archive, "w") as tar:
            for entry in layout.iterdir():
                tar.add(entry, arcname=entry.name)
        app = smoke.installed_app(self.dist / "couchmix.cmd")
        self.assertEqual(smoke.candidate_reference(app, archive, digest, repository), pin["reference"])
        with self.assertRaisesRegex(ValueError, "different image"):
            smoke.candidate_reference(app, archive, digest, release.REPO)

    def test_smoke_preserves_game_launch_failure_when_shutdown_also_fails(self):
        cli = self.root / "couchmix.pyz"
        cli.touch()
        probe = self.root / "probe.cmx"
        probe.write_bytes(b"cart")
        (self.root / "probe.cmx.json").write_text("{}")
        calls = []

        def run(cmd, cwd, **kwargs):
            self.assertEqual(cwd, cli.parent)
            calls.append(cmd)
            if "check" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"launch_timeout")
            if "down" in cmd:
                return subprocess.CompletedProcess(cmd, 1, b"cannot stop")
            return subprocess.CompletedProcess(cmd, 0, b"")

        page = io.BytesIO(b"<html></html>")
        page.status = 200
        stderr = io.StringIO()
        with mock.patch.object(subprocess, "run", side_effect=run), mock.patch.object(sys, "stderr", stderr), \
                mock.patch.object(subprocess, "check_output", return_value="127.0.0.1\n"), \
                mock.patch.dict(sys.modules, {"playwright.sync_api": mock.Mock()}), \
                mock.patch.object(smoke.urllib.request, "urlopen", return_value=page), \
                tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(RuntimeError, "launch_timeout"):
                smoke.verify(cli, "http://localhost", None, Path(work), probe)
        self.assertIn("cannot stop", stderr.getvalue())
        self.assertEqual(calls[-1][1:], ["down", "--target", "sim"])
        self.assertFalse(Path(work).exists())

    def test_smoke_save_persistence_requires_down_save_to_survive_restart(self):
        self.assertEqual(smoke.parse_probe_quit("probe: quit frame=181 count=180, saved, shutting down\n"), (181, 180))
        with self.assertRaisesRegex(RuntimeError, "expected probe save confirmation"):
            smoke.parse_probe_quit("probe: alive frame=60\n")
        # Valid chain: check saved 180, Playwright run drew 241 frames -> down saved 420,
        # post-restart check drew 181 frames -> recheck saved 600.
        self.assertEqual(
            smoke.verify_save_persistence(181, 180, 241, 420, 181, 600),
            {"check_count": 180, "down_frame": 241, "down_count": 420, "recheck_frame": 181, "recheck_count": 600},
        )
        # If `down` did not save and logs still show the initial `check` quit, reject.
        with self.assertRaisesRegex(RuntimeError, "down did not save"):
            smoke.verify_save_persistence(181, 180, 181, 180, 181, 360)
        # If VM restart dropped `down`'s save and only kept the earlier `check` save, reject.
        with self.assertRaisesRegex(RuntimeError, "save written during down did not persist"):
            smoke.verify_save_persistence(181, 180, 241, 420, 181, 360)
        # If VM restart lost saves altogether, reject.
        with self.assertRaisesRegex(RuntimeError, "save written during down did not persist"):
            smoke.verify_save_persistence(181, 180, 241, 420, 181, 180)

    def test_registry_detection_distinguishes_unknown_version_from_access_error(self):
        with mock.patch.object(subprocess, "run") as run:
            def answer(code, stdout=b"", stderr=b""):
                run.side_effect = [subprocess.CompletedProcess([], 0, b"{}", b""),
                                   subprocess.CompletedProcess([], code, stdout, stderr)]
                return release.existing_digest(TAG)
            self.assertEqual(answer(1, stderr=b"manifest unknown: missing"), "")
            self.assertEqual(answer(0, b"known"), "sha256:" + hashlib.sha256(b"known").hexdigest())
            for failure in (b"authentication required", b"TLS handshake timeout", b"name unknown"):
                with self.assertRaisesRegex(ValueError, "could not check"):
                    answer(1, stderr=failure)

    def test_private_or_missing_package_stops_before_a_version_is_reserved(self):
        with mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"denied")) as run:
            with self.assertRaisesRegex(ValueError, "Bootstrap.*Public"):
                release.existing_digest(TAG, "Studio/public-kits")
        self.assertEqual(run.call_args.args[0], ["skopeo", "list-tags", "--no-creds", "docker://ghcr.io/studio/dev-console"])

    def test_promote_only_tested_revision_and_retry_same_immutable_index(self):
        self.repo = "Second-Studio/releases"
        layout, digest, _, _ = self.layout()
        other, rebuilt_digest, _, _ = self.layout("rebuilt")
        wrong_source, wrong_digest, _, _ = self.layout("stale", ("commit", "other"))
        self.assertNotEqual(digest, rebuilt_digest)
        with self.assertRaisesRegex(ValueError, "differs from the selected"):
            release.local_image(TAG, other, digest, "commit")
        with self.assertRaisesRegex(ValueError, "linux/arm64 was built from another"):
            release.local_image(TAG, wrong_source, wrong_digest, "commit")
        pin = release.local_image(TAG, layout, digest, "commit", self.repo)
        raw = (layout / "blobs/sha256" / digest.split(":")[1]).read_bytes()
        release.build(TAG, self.dist, pin, self.repo)
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        registry = self.enter_patch(mock.patch.object(release, "existing_digest", return_value=rebuilt_digest))
        upload = self.enter_patch(mock.patch.object(subprocess, "run"))
        read = self.enter_patch(mock.patch.object(subprocess, "check_output", return_value=raw))
        args = (TAG, self.dist, self.repo, layout, digest, "commit")
        with self.assertRaisesRegex(ValueError, "already points to a different"):
            release.publish(*args)
        registry.assert_called_once_with(TAG, self.repo)
        self.assertEqual(self.writes, [])
        upload.assert_not_called()
        registry.return_value = ""
        self.interrupt = True
        with self.assertRaisesRegex(ValueError, "upload interrupted"):
            release.publish(*args)
        upload.assert_called_once_with(["skopeo", "copy", "--all", "--preserve-digests", "oci:" + str(layout),
                                        "docker://" + pin["image"]], check=True, timeout=1200)
        registry.return_value = digest
        release.publish(*args)
        release.publish(*args)
        self.assertEqual(upload.call_count, 1)
        self.assertFalse(self.remote["isDraft"])
        self.assertEqual(self.writes, ["create", "upload", "upload", "edit"])
        reads = [mock.call(["skopeo", "inspect", "--no-creds", "--raw", "docker://" + pin[key]], timeout=90)
                 for key in ("image", "reference")]
        self.assertEqual(read.call_args_list, reads * 3)
        read.return_value = b"changed tag"
        with self.assertRaisesRegex(ValueError, "differs from the tested"):
            release.publish(*args)
        self.assertEqual(upload.call_count, 1)
        self.assertEqual(len(self.writes), 4)

    def test_release_reproducible_and_resumable(self):
        image = self.resolve()
        release.build(TAG, self.dist, image)
        copy_dir = self.root / "rebuild"
        release.build(TAG, copy_dir, image)
        self.assertEqual({p.name: release.sha256(p) for p in self.dist.iterdir()},
                         {p.name: release.sha256(p) for p in copy_dir.iterdir()})
        with zipfile.ZipFile(self.dist / "couchmix.pyz") as app:
            self.assertEqual(json.loads(app.read("kit/dev-console.json")), image)
            self.assertEqual(app.namelist(), sorted(app.namelist()))
            self.assertEqual({f.date_time for f in app.infolist()}, {(1980, 1, 1, 0, 0, 0)})
            self.assertLessEqual(release.STARTER, set(app.namelist()))
        self.enter_patch(mock.patch.object(distribution, "_release", side_effect=lambda *_: copy.deepcopy(self.remote)))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        self.enter_patch(mock.patch.object(release, "resolve_image", return_value=image))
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
        image = self.resolve()
        release.build(TAG, self.dist, image, self.repo)
        version = subprocess.check_output([sys.executable, "-I", self.dist / "couchmix.pyz", "--version"],
                                          cwd=self.root, text=True)
        self.assertEqual(version.strip(), "couchmix " + release.version(TAG))
        self.assertEqual(image["image"], "ghcr.io/studio/dev-console:1.2.3")
        layout, digest, _, _ = self.layout()
        local = release.local_image(TAG, layout, digest, "commit", self.repo)
        self.assertEqual(local["reference"], "ghcr.io/studio/dev-console@" + digest)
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
        self.enter_patch(mock.patch.object(release, "resolve_image", return_value=image))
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

    def test_mismatched_image_and_retagged_candidates_cannot_publish(self):
        image = self.resolve()
        self.enter_patch(mock.patch.object(release, "resolve_image", return_value=image))
        self.enter_patch(mock.patch.object(distribution, "_gh", side_effect=self.gh))
        remote = self.enter_patch(mock.patch.object(distribution, "_release"))
        release.build(TAG, self.dist, dict(image, digest="sha256:" + "0" * 64))
        with self.assertRaisesRegex(ValueError, "dev-console.json"):
            release.publish(TAG, self.dist)
        release.build(TAG, self.dist, image)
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
