"""couchmix release: push a version tag, or upload a verified build with gh."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from test_pack import cmdev, elf, members, run, write  # noqa: F401  (loads the CLI and dev/ modules)
from kit import publish  # noqa: E402
from cli_common import Fail  # noqa: E402

REPO_NAME = "studio/moon-race"

def release_record(tag="v1.0.0", *, id=1, draft=False, prerelease=False, assets=()):
    return {"id": id, "tag_name": tag, "draft": draft, "prerelease": prerelease,
            "assets": [{"id": i, "state": "uploaded", "size": 432, **a} for i, a in enumerate(assets, 1)]}




def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class GitHubFake(unittest.TestCase):
    """A game repository with an origin, and gh answered from a state file."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        bin_dir = self.temp / "bin"
        write(bin_dir / "gh", Path(__file__).with_name("fake_release_gh.py").read_bytes(), 0o755)
        self.state_path = self.temp / "gh-state.json"
        self.log = self.temp / "gh-log.jsonl"
        self.log.touch()
        self.set_state()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GH_", "GIT_"))}
        env.update(PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""), FAKE_GH_STATE=str(self.state_path),
                   FAKE_GH_LOG=str(self.log), XDG_CONFIG_HOME=str(self.temp / "config"),
                   GIT_AUTHOR_NAME="Dev", GIT_AUTHOR_EMAIL="dev@example.com",
                   GIT_COMMITTER_NAME="Dev", GIT_COMMITTER_EMAIL="dev@example.com", GIT_CONFIG_NOSYSTEM="1",
                   HOME=str(self.temp / "home"))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.origin = self.temp / "origin.git"
        git("init", "-q", "--bare", str(self.origin), cwd=self.temp)
        self.root = self.temp / "moon-race"
        write(self.root / "bin/game", elf(), 0o755)
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {"title": "Moon Race", "exec": ["bin/game"]}}}))
        write(self.root / "cover.png", b"\x89PNG\r\n\x1a\ncover")
        git("init", "-q", "-b", "main", cwd=self.root)
        git("remote", "add", "origin", str(self.origin), cwd=self.root)
        self.commit()

    def commit(self):
        git("add", "-A", cwd=self.root)
        git("commit", "-q", "-m", "work", cwd=self.root)
        git("push", "-q", "origin", "main", cwd=self.root)

    def set_state(self, **changes):
        state = {"repo": REPO_NAME, "private": False, "topics": ["couchmix-game"], "remote_tags": [],
                 "pushed": True, "releases": []}
        state.update(changes)
        self.state_path.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.state_path.read_text())

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def mutations(self):
        return [c for c in self.calls() if "--method" in c or c[:2] == ["repo", "edit"]]

    def published(self, tag="v1.0.0"):
        release, = (r for r in self.state()["releases"] if r["tag_name"] == tag and not r["draft"])
        return release


class Release(GitHubFake):
    def release(self, *args, json_out=True):
        rc, out, err = run("release", *args, "--repo", REPO_NAME, "--yes", *(["--json"] if json_out else []),
                           cwd=self.root)
        return rc, (json.loads(out) if json_out and out.strip() else out), err

    def test_tag_mode_pushes_the_tag_for_the_release_workflow(self):
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        self.commit()
        rc, report, err = self.release("v0.1.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual((report["mode"], report["tag"], report["prerelease"]), ("tag", "v0.1.0", False))
        self.assertEqual(report["url"], f"https://github.com/{REPO_NAME}/actions")
        self.assertIn("refs/tags/v0.1.0", git("ls-remote", "--tags", str(self.origin), cwd=self.root).split())
        self.assertEqual(git("cat-file", "-t", "v0.1.0", cwd=self.root), "tag")  # annotated
        self.assertEqual(self.mutations(), [])
        rc, report, err = self.release("v0.1.0")
        self.assertEqual(rc, 1)
        self.assertIn("already exists", report["error"])
        rc, report, err = self.release("v0.2.0-beta.1")
        self.assertEqual((rc, report["prerelease"]), (0, True), err)

    def test_shared_workflow_rejects_scoped_tags_before_push_but_allows_direct_upload(self):
        write(self.root / ".github/workflows/release.yml", "on:\n  push:\n    tags: ['v*']\n")
        self.commit()
        tag = "moon-race/v1.0.0"
        for options in (("--dry-run",), ()):
            rc, report, err = self.release(tag, *options)
            self.assertEqual(rc, 1, (report, err))
            self.assertIn("release.yml", report["error"])
            self.assertIn("Use v1.0.0", report["error"])
        self.assertEqual(self.calls(), [])
        self.assertEqual(git("tag", "--list", cwd=self.root), "")
        self.assertEqual(git("ls-remote", "--tags", "origin", cwd=self.root), "")
        rc, report, err = self.release(tag, "--upload")
        self.assertEqual((rc, report.get("tag")), (0, tag), (report, err))

    def test_per_game_workflow_tag_mode_and_explicit_upload(self):
        write(self.root / "games/paddle/bin/game", elf(), 0o755)
        write(self.root / "games/paddle/cover.png", "cover")
        write(self.root / "couchmix.json", json.dumps({"games": {
            "pong-one": {"exec": ["bin/game"], "path": "games/paddle"},
            "other": {"exec": ["bin/other"], "path": "games/other"},
        }}))
        write(self.root / ".github/workflows/release-pong-one.yml", "name: Release\n")
        self.commit()
        rc, report, err = self.release("--game", "pong-one", "v0.1.0")
        self.assertEqual((rc, report.get("tag"), report.get("prerelease")), (0, "pong-one/v0.1.0", False), err)
        self.assertIn("refs/tags/pong-one/v0.1.0", git("ls-remote", "--tags", str(self.origin), cwd=self.root))
        self.assertNotIn("cover", err)
        rc, report, err = self.release("--game", "pong-one", "pong-one/v0.2.0-beta")
        self.assertEqual((rc, report.get("tag"), report.get("prerelease")), (0, "pong-one/v0.2.0-beta", True), err)
        rc, report, err = self.release("--game", "pong-one", "other/v1", "--upload")
        self.assertEqual(rc, 1)
        self.assertIn("belongs to other", report["error"])
        self.assertEqual(self.mutations(), [])
        for tag in ("v1.0.0", "pong-one/v1.0.1"):
            rc, report, err = self.release("--game", "pong-one", tag, "--upload")
            self.assertEqual((rc, report.get("tag"), report.get("prerelease")), (0, tag, False), err)
            self.assertEqual(self.published(tag)["assets"][0]["name"], "pong-one-linux-arm64.tar.gz")
        self.assertIn(["api", f"repos/{REPO_NAME}/releases/tags/pong-one%2Fv1.0.1"], self.calls())

    def test_requires_root_manifest_before_mutations(self):
        (self.root / "couchmix.json").unlink()
        self.set_state(topics=[])
        rc, report, err = self.release("v1.0.0", "--upload", "--allow-dirty", "--add-topic")
        self.assertEqual(rc, 1)
        self.assertIn("couchmix init", report["error"])
        self.assertEqual(self.calls(), [])

    def test_new_uncommitted_root_manifest_does_not_publish(self):
        path = self.root / "couchmix.json"
        original = path.read_bytes()
        path.unlink()
        self.commit()
        path.write_bytes(original)
        rc, report, _ = self.release("v1.0.0", "--upload", "--add-topic")
        self.assertEqual(rc, 1)
        self.assertIn("Commit a valid couchmix.json", report["error"])
        self.assertEqual(self.calls(), [])

    def test_tag_mode_refuses_a_tag_already_on_origin(self):
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        self.commit()
        git("tag", "v1.0.0", cwd=self.root)
        git("push", "-q", "origin", "v1.0.0", cwd=self.root)
        git("tag", "-d", "v1.0.0", cwd=self.root)
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 1)
        self.assertIn("on origin", report["error"])

    def test_uncommitted_changes_stop_a_release(self):
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {"title": "Changed", "exec": ["bin/game"]}}}))
        rc, report, err = self.release("v0.1.0", "--upload")
        self.assertEqual(rc, 1)
        self.assertIn("uncommitted", report["error"])
        self.assertEqual(self.mutations(), [])
        rc, report, err = self.release("v0.1.0", "--upload", "--allow-dirty")
        self.assertEqual(rc, 0, err)

    def test_upload_creates_a_draft_uploads_then_publishes(self):
        keep = self.temp / "keep"
        keep.mkdir()
        rc, report, err = self.release("v1.0.0", "-o", str(keep))
        self.assertEqual(rc, 0, err)
        self.assertEqual((report["mode"], report["prerelease"], report["asset"]),
                         ("upload", False, "moon-race-linux-arm64.tar.gz"))
        self.assertEqual(Path(report["asset_path"]), keep / report["asset"])
        sha = git("rev-parse", "HEAD", cwd=self.root)
        create, upload, edit = self.mutations()
        self.assertEqual(create[1], f"repos/{REPO_NAME}/releases")
        self.assertEqual(create[-1], {"tag_name": "v1.0.0", "name": "v1.0.0", "draft": True,
                                     "prerelease": False, "generate_release_notes": True, "target_commitish": sha})
        published = self.published()
        endpoint = f"repos/{REPO_NAME}/releases/{published['id']}"
        self.assertEqual(upload[1], f"https://uploads.github.com/{endpoint}/assets?name={report['asset']}")
        self.assertEqual(edit[1], endpoint)
        self.assertEqual(edit[-1], {"draft": False})
        self.assertEqual(published["assets"][0]["digest"], "sha256:" + report["sha256"])
        # Again: the same bytes are already there.
        self.log.write_text("")
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations(), [])
        self.assertIsNone(report["asset_path"])

    def test_simultaneous_matrix_create_recovers_the_other_archs_release(self):
        self.set_state(racing_create=True)
        rc, report, err = self.release("v1.0.0", "--arch", "arm64")
        self.assertEqual(rc, 0, err)
        assets = self.published()["assets"]
        self.assertEqual({a["name"] for a in assets}, {report["asset"], "moon-race-linux-amd64.tar.gz"})
        self.assertEqual(assets[0]["digest"], "sha256:other")
        self.assertNotIn("--clobber", self.mutations()[-1])

    def test_same_arch_published_uploads_preserve_the_winners_digest(self):
        for winner in ("same", "different"):
            with self.subTest(winner=winner):
                self.log.write_text("")
                self.set_state(racing_upload=winner,
                               releases=[release_record()])
                rc, report, err = self.release("v1.0.0", "--arch", "arm64")
                self.assertEqual(rc, 0, err)
                asset, = self.published()["assets"]
                self.assertEqual(asset["digest"], "sha256:" + report["sha256"])
                self.assertEqual(asset["size"], report["size"])
                self.assertEqual(bool(report["warnings"]), winner == "different")
                upload, = self.mutations()
                self.assertNotIn("--clobber", upload)

    def test_publish_conflict_attaches_asset_to_winning_release(self):
        foreign = release_record(id=10, draft=True, prerelease=True)
        self.set_state(releases=[foreign], racing_publish=True)
        rc, report, err = self.release("v1.0.0", "--arch", "arm64")
        self.assertEqual(rc, 0, err)
        released = self.published()
        self.assertEqual({a["name"] for a in released["assets"]}, {report["asset"], "moon-race-linux-amd64.tar.gz"})
        self.assertEqual(released["assets"][0]["digest"], "sha256:other")
        self.assertTrue(report["prerelease"])
        self.assertEqual(self.state()["releases"], [foreign, released])
        # The owned draft lost publication; append to the winner and remove only our draft.
        create, upload, edit, append, delete = self.mutations()
        self.assertIn("/releases/11/assets?", upload[1])
        self.assertEqual(edit[1], f"repos/{REPO_NAME}/releases/11")
        self.assertIn(f"/releases/{released['id']}/assets?", append[1])
        self.assertEqual(delete[1], edit[1])
        self.assertIn("DELETE", delete)

    def test_reused_draft_that_loses_publication_is_left_for_its_owner(self):
        self.set_state(releases=[release_record(id=895, draft=True)], racing_publish=True)
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.state()["releases"][0]["draft"])
        self.assertEqual(self.state()["releases"][0]["id"], 895)
        self.assertTrue(self.published()["prerelease"])
        self.assertFalse(any("DELETE" in c for c in self.calls()))

    def test_successful_upload_response_must_land_on_the_release(self):
        for records in ([], [release_record()]):
            with self.subTest(draft=not records), mock.patch.object(publish.time, "sleep"):
                self.set_state(releases=records, drop_successful_upload=True)
                self.log.write_text("")
                rc, report, err = self.release("v1.0.0")
                self.assertEqual(rc, 1, err)
                self.assertIn("asset", report["error"])
                self.assertFalse(any("PATCH" in c for c in self.calls()))

    def test_release_notes_from_cli_file_and_generated_notes_override(self):
        notes = "First line\nSecond \"line\"\n"
        source = self.temp / "notes.txt"
        source.write_text(notes)
        for flags, expected in ((["--notes", notes], notes), (["--notes-file", str(source)], notes),
                                (["--no-generate-notes"], "")):
            with self.subTest(flags=flags):
                self.set_state()
                self.log.write_text("")
                rc, report, err = self.release("v1.0.0", *flags)
                self.assertEqual(rc, 0, err)
                body = self.mutations()[0][-1]
                self.assertEqual(body["body"], expected)
                self.assertNotIn("generate_release_notes", body)

    def test_a_draft_left_by_a_failed_run_is_finished(self):
        self.set_state(releases=[release_record(id=12, draft=True)])
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        upload, edit = self.mutations()
        self.assertIn("/releases/12/assets?", upload[1])
        self.assertEqual(edit[1], f"repos/{REPO_NAME}/releases/12")
        self.assertEqual(self.published()["id"], 12)

    def test_failed_upload_on_a_draft_recovers_without_deleting_someone_elses_asset(self):
        name = "moon-race-linux-arm64.tar.gz"
        stale = release_record(id=42, draft=True, assets=[{"name": name, "state": "starter", "digest": None}])
        self.set_state(releases=[stale])
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertIn(stale, self.state()["releases"])
        self.assertEqual(self.published()["assets"][0]["digest"], "sha256:" + report["sha256"])

    def test_empty_starter_is_recovered_on_draft_and_published_release(self):
        name = "moon-race-linux-arm64.tar.gz"
        for draft in (False, True):
            starter = {"id": 995, "name": name, "state": "starter", "size": 0, "digest": None,
                       "updated_at": "2020-01-01T00:00:00Z"}
            self.set_state(releases=[release_record(id=42, draft=draft, assets=[starter])])
            self.log.write_text("")
            with mock.patch.object(publish.time, "sleep"):
                rc, report, err = self.release("v1.0.0")
            self.assertEqual(rc, 0, err)
            release = self.published()
            self.assertEqual(release["id"], 42)
            self.assertEqual(release["assets"][0]["digest"], "sha256:" + report["sha256"])
            self.assertTrue(any("DELETE" in call and call[1].endswith("/assets/995") for call in self.calls()))

    def test_starter_becomes_uploaded_before_cleanup(self):
        name = "moon-race-linux-arm64.tar.gz"
        starter = {"id": 995, "name": name, "state": "starter", "size": 0, "digest": None,
                   "updated_at": "2020-01-01T00:00:00Z"}
        self.set_state(releases=[release_record(assets=[starter])], complete_before_cleanup=True)
        with mock.patch.object(publish.time, "sleep"):
            rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["sha256"], "d" * 64)
        self.assertEqual(self.mutations(), [])

    def test_recent_starter_is_rechecked_before_recovering_an_abandoned_upload(self):
        name = "moon-race-linux-arm64.tar.gz"
        starter = {"id": 995, "name": name, "state": "starter", "size": 0, "digest": None,
                   "updated_at": "2026-01-01T00:00:00Z"}
        self.set_state(releases=[release_record(assets=[starter])])
        with mock.patch.object(publish.time, "sleep") as sleep, mock.patch.object(
                publish.time, "time", side_effect=[1767225660, 1767229200]):
            rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        sleep.assert_any_call(5)
        self.assertEqual([row[row.index("--method") + 1] for row in self.mutations()], ["DELETE", "POST"])

    def test_upstream_502_with_an_empty_starter_is_retried(self):
        self.set_state(releases=[release_record()], failed_upload_with_starter="2020-01-01T00:00:00Z")
        with mock.patch.object(publish.time, "sleep"):
            rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual([row[row.index("--method") + 1] for row in self.mutations()], ["POST", "DELETE", "POST"])

    def test_retries_if_conflicting_starter_disappeared(self):
        self.set_state(releases=[release_record()], conflict_then_absent=True)
        with mock.patch.object(publish.time, "sleep"):
            rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual([row[row.index("--method") + 1] for row in self.mutations()], ["POST", "POST"])

    def test_502_does_not_delete_a_siblings_fresh_starter(self):
        self.set_state(releases=[release_record()], failed_upload_with_starter="2026-01-01T00:00:00Z")
        with (mock.patch.object(publish.time, "sleep"), mock.patch.object(publish.time, "time", return_value=1767225660),
              mock.patch.object(publish.time, "monotonic", side_effect=[0, 31])):
            rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 1, err)
        self.assertIn("still pending", report["error"])
        self.assertEqual([row[row.index("--method") + 1] for row in self.mutations()], ["POST"])

    def test_dashed_tags_are_prereleases_unless_told_otherwise(self):
        for tag, flags, expected in (("v0.2.0-beta.1", (), True), ("v0.2.0-alpha", ("--no-prerelease",), False),
                                     ("v0.3.0", ("--prerelease",), True)):
            with self.subTest(tag=tag):
                self.log.write_text("")
                rc, report, err = self.release(tag, "--upload", *flags)
                self.assertEqual((rc, report["prerelease"]), (0, expected), err)
                create = self.mutations()[0]
                self.assertEqual(create[-1]["prerelease"], expected)
                self.assertEqual(self.published(tag)["prerelease"], expected)

    def test_published_releases_keep_their_assets(self):
        name = "moon-race-linux-arm64.tar.gz"
        self.set_state(releases=[release_record()])
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        upload, = self.mutations()
        self.assertNotIn("--clobber", upload)
        self.log.write_text("")
        self.set_state(releases=[release_record(assets=[{"name": name, "digest": "sha256:" + "0" * 64}])])
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations(), [])
        self.assertIn("different", err)
        self.assertTrue(report["warnings"])
        # The report describes the published asset, not the build left out.
        self.assertEqual((report["sha256"], report["prerelease"]), ("0" * 64, False))
        self.set_state(releases=[release_record(prerelease=True, assets=[{"name": name, "digest": None}])])
        rc, report, err = self.release("v1.0.0")
        self.assertEqual((rc, report["sha256"], report["prerelease"]), (0, None, True), err)

    def test_visibility_warning_and_opt_in_topic_for_older_consoles(self):
        self.set_state(private=True, topics=[])
        rc, report, err = self.release("v1.0.0", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("private", err)
        self.assertNotIn("couchmix-game", err)
        self.assertEqual(len(report["warnings"]), 1)
        self.assertEqual(self.mutations(), [])
        rc, report, err = self.release("v1.0.0", "--add-topic")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations()[0], ["repo", "edit", REPO_NAME, "--add-topic", "couchmix-game"])
        self.assertIn("couchmix-game", self.state()["topics"])

    def test_release_never_prompts_for_listing_or_submits_automatically(self):
        self.set_state(topics=[])
        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch("builtins.input") as prompt:
            rc, out, err = run("release", "v1", "--upload", "--repo", REPO_NAME, cwd=self.root)
        self.assertEqual(rc, 0, err)
        prompt.assert_not_called()
        self.assertIn("couchmix-dev submit", out)
        self.assertIn(f"{REPO_NAME}/moon-race", out)
        self.assertNotIn("couchmix-game", out + err)
        self.assertEqual(self.state()["topics"], [])
        self.assertNotIn("couchmix/catalog", str(self.calls()))

    def test_github_actions_gets_annotations_and_pure_json(self):
        self.set_state(private=True, topics=[], remote_tags=["v1.0.0"])
        (self.root / "cover.png").unlink()
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO_NAME}):
            rc, out, err = run("release", "v1.0.0", "--upload", "--no-build", "--allow-dirty", "--yes", "--json",
                               cwd=self.root)
        self.assertEqual(rc, 0, err)
        report = json.loads(out)
        self.assertEqual(report["repo"], REPO_NAME)
        lines = [line for line in err.splitlines() if line.startswith("::warning::")]
        self.assertEqual(len(lines), 2, err)
        create = self.mutations()[0]
        self.assertNotIn("target_commitish", create[-1])
        self.assertTrue(any("/git/ref/tags/" in c[1] for c in self.calls()))

    def test_dry_run_changes_nothing(self):
        rc, report, err = self.release("v1.0.0", "--upload", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertTrue(report["dry_run"])
        self.assertIn("would create a draft release", err)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.state()["releases"], [])
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        self.commit()
        rc, report, err = self.release("v1.0.0", "--dry-run")
        self.assertEqual((rc, report["mode"]), (0, "tag"), err)
        self.assertIn("would push v1.0.0", err)
        self.assertEqual(git("ls-remote", "--tags", str(self.origin), cwd=self.root), "")
        self.assertEqual(git("tag", cwd=self.root), "")

    def test_unpushed_commit_is_refused_before_anything_is_created(self):
        self.set_state(pushed=False)
        rc, report, err = self.release("v1.0.0", "--upload")
        self.assertEqual(rc, 1)
        self.assertIn("git push", report["error"])
        self.assertEqual(self.mutations(), [])

    def test_without_gh_an_upload_explains_what_to_install(self):
        which = publish.shutil.which
        with mock.patch.object(publish.shutil, "which", side_effect=lambda name: None if name == "gh" else which(name)):
            rc, report, err = self.release("v1.0.0", "--upload")
        self.assertEqual(rc, 1)
        self.assertIn("GitHub CLI", report["error"])

    def test_tag_mode_refuses_what_only_an_upload_does(self):
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        self.commit()
        self.set_state(topics=[])
        for args, needle in ((("v0.3.0", "--prerelease"), "v0.3.0-beta.1"),
                             (("v0.3.0-rc.1", "--no-prerelease"), "like v0.3.0,"),
                             (("v0.3.0", "--notes", "hi", "--add-topic"), "--notes only works with --upload"),
                             (("v0.3.0", "--no-generate-notes"), "--no-generate-notes only works with --upload"),
                             (("v0.3.0", "-o", "out.tar.gz"), "-o only works with --upload")):
            with self.subTest(args=args):
                rc, report, err = self.release(*args)
                self.assertEqual(rc, 1)
                self.assertIn(needle, report["error"])
        self.assertEqual(git("ls-remote", "--tags", str(self.origin), cwd=self.root), "")
        self.assertEqual(self.mutations(), [])  # the topic wasn't added for a refused release
        rc, report, err = self.release("v0.3.0-rc.1", "--prerelease")
        self.assertEqual((rc, report["prerelease"]), (0, True), err)

    def test_tag_mode_needs_the_workflow_committed(self):
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        rc, report, err = self.release("v0.1.0")
        self.assertEqual(rc, 1)
        self.assertIn("isn't committed", report["error"])
        self.assertEqual(git("tag", cwd=self.root), "")
        self.commit()
        rc, report, err = self.release("v0.1.0")
        self.assertEqual((rc, report["mode"]), (0, "tag"), err)

    def test_a_kept_archive_uploads_under_the_asset_name(self):
        kept = self.temp / "out" / "moon-race-linux-arm64.tar.gz"
        kept.parent.mkdir()
        rc, report, err = self.release("v1.0.0", "-o", str(kept))
        self.assertEqual(rc, 0, err)
        self.assertEqual(Path(report["asset_path"]), kept)
        self.assertTrue(kept.is_file())
        assets = self.published()["assets"]
        self.assertEqual([a["name"] for a in assets], ["moon-race-linux-arm64.tar.gz"])
        self.assertEqual(assets[0]["digest"], "sha256:" + report["sha256"])

    def test_a_folder_outside_git_uploads_to_the_default_branch(self):
        plain = self.temp / "plain"
        write(plain / "bin/game", elf(), 0o755)
        write(plain / "couchmix.json", json.dumps({"games": {"plain": {"title": "Plain", "exec": ["bin/game"]}}}))
        rc, out, err = run("release", "v1.0.0", "--upload", "--allow-dirty", "--repo", REPO_NAME, "--yes",
                           "--json", cwd=plain)
        self.assertEqual(rc, 0, err)
        create = self.mutations()[0]
        self.assertNotIn("target_commitish", create[-1])
        self.assertIn("default branch", err)

    def test_asset_without_a_digest_is_reported_as_unverified(self):
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        state = self.state()
        state["releases"][0]["assets"][0]["digest"] = None
        self.state_path.write_text(json.dumps(state))
        self.log.write_text("")
        rc, report, err = self.release("v1.0.0")
        self.assertEqual((rc, report["sha256"], self.mutations()), (0, None, []), err)
        self.assertIn("can't tell", err)

    def test_tags_are_escaped_in_urls(self):
        rc, report, err = self.release("v1.0.0+build.5")
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["url"], f"https://github.com/{REPO_NAME}/releases/tag/v1.0.0%2Bbuild.5")
        self.assertIn(["api", f"repos/{REPO_NAME}/git/ref/tags/v1.0.0%2Bbuild.5"], self.calls())

    def test_human_output(self):
        rc, out, err = self.release("v1.0.0", json_out=False)
        self.assertEqual(rc, 0, err)
        self.assertIn(f"Published v1.0.0: https://github.com/{REPO_NAME}/releases/tag/v1.0.0", out)


class GitHubAction(GitHubFake):
    """couchmix github-action: what the couchmix/release-action Docker action runs."""

    def setUp(self):
        super().setUp()
        self.set_state(remote_tags=["v0.2.0-beta.1"])  # the tag this run was pushed for

    def action(self, **inputs):
        env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": REPO_NAME, "GITHUB_REF_TYPE": "tag",
               "GITHUB_REF_NAME": "v0.2.0-beta.1", "GITHUB_OUTPUT": str(self.temp / "outputs"),
               "GITHUB_STEP_SUMMARY": str(self.temp / "summary"), "INPUT_DIR": "", "INPUT_TAG": "",
               "INPUT_GAME": "", "INPUT_PRERELEASE": "auto", "INPUT_GENERATE-NOTES": "true",
               "INPUT_TOKEN": "secret"}
        env.update(inputs)
        with mock.patch.dict(os.environ, {k: v for k, v in env.items() if v is not None}):
            rc, out, err = run("github-action", cwd=self.root)
            self.gh_env = {k: os.environ.get(k) for k in ("GH_TOKEN", "GH_REPO")}
        return rc, out, err

    def outputs(self):
        return dict(line.split("=", 1) for line in (self.temp / "outputs").read_text().splitlines())

    def test_a_tag_push_publishes_and_sets_the_outputs(self):
        rc, out, err = self.action()
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.gh_env, {"GH_TOKEN": "secret", "GH_REPO": REPO_NAME})
        outputs = self.outputs()
        self.assertEqual({k: outputs[k] for k in ("tag", "prerelease", "url", "asset")}, {
            "tag": "v0.2.0-beta.1", "prerelease": "true", "asset": "moon-race-linux-arm64.tar.gz",
            "url": f"https://github.com/{REPO_NAME}/releases/tag/v0.2.0-beta.1"})
        self.assertRegex(outputs["sha256"], r"^[0-9a-f]{64}$")
        create = self.mutations()[0]
        self.assertNotIn("target_commitish", create[-1])
        self.assertTrue(any("/git/ref/tags/" in c[1] for c in self.calls()))
        self.assertTrue(create[-1]["prerelease"])
        self.assertTrue(create[-1]["generate_release_notes"])
        self.assertTrue(self.published("v0.2.0-beta.1")["prerelease"])
        self.assertIn("pre-release **v0.2.0-beta.1**", (self.temp / "summary").read_text())
        self.assertIn("Released v0.2.0-beta.1 as a pre-release", out)

    def test_inputs_become_flags_and_game_determines_asset(self):
        write(self.root / "dist/bin/game", elf(), 0o755)
        write(self.root / "couchmix.json", json.dumps({"games": {
            "probe": {"exec": ["bin/game"], "path": "games/one"},
            "other": {"exec": ["bin/game"], "path": "games/other"},
        }}))
        rc, out, err = self.action(**{"INPUT_TAG": "v1.0.0", "INPUT_PRERELEASE": "true", "INPUT_DIR": "dist",
                                      "INPUT_ARCH": "ARM64", "INPUT_GENERATE-NOTES": "false", "INPUT_GAME": "probe"})
        self.assertEqual(rc, 0, out + err)
        create = self.mutations()[0]
        self.assertTrue(create[-1]["prerelease"])
        self.assertNotIn("generate_release_notes", create[-1])
        self.assertEqual(self.outputs()["asset"], "probe-linux-arm64.tar.gz")
        self.assertEqual([a["name"] for a in self.published()["assets"]], ["probe-linux-arm64.tar.gz"])
        # The action doesn't infer a game from a scoped tag.
        rc, out, err = self.action(INPUT_TAG="probe/v1.0.1", INPUT_DIR="dist")
        self.assertEqual(rc, 1)
        self.assertIn("--game", out)
        write(self.root / "games/other/bin/game", elf(), 0o755)
        for directory in (".", "./"):
            rc, out, err = self.action(INPUT_TAG="other/v1.0.1", INPUT_GAME="other", INPUT_DIR=directory)
            self.assertEqual(rc, 1, out + err)
            self.assertIn("parent of the game folder", out)
        rc, out, err = self.action(INPUT_TAG="other/v1.0.1", INPUT_GAME="other")
        self.assertEqual((rc, self.outputs()["asset"]), (0, "other-linux-arm64.tar.gz"), out + err)

    def test_web_action_publishes_portable_bundle(self):
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"title":"Moon Race","entry":"index.html"}}}')
        write(self.root / "dist/index.html", "<canvas>")
        rc, out, err = self.action(INPUT_DIR="dist", INPUT_ARCH="web")
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(self.outputs()["asset"], "moon-race-web.tar.gz")
        self.assertEqual([a["name"] for a in self.published("v0.2.0-beta.1")["assets"]], ["moon-race-web.tar.gz"])

    def test_refuses_a_branch_push_and_bad_inputs(self):
        for inputs, words in (({"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "main"}, "'main', not a tag"),
                              ({"GITHUB_REF_TYPE": None, "GITHUB_REF_NAME": None}, "no tag"),
                              ({"INPUT_TAG": "v1 2"}, "Invalid release tag"),
                              ({"INPUT_TAG": "--help"}, "Invalid release tag"),
                              ({"INPUT_ARCH": "../amd64"}, "arch must be"),
                              ({"INPUT_PRERELEASE": "maybe"}, "prerelease must be"),
                              ({"INPUT_GENERATE-NOTES": "yes"}, "generate-notes must be"),
                              ({"INPUT_GAME": "unknown"}, "No game"),
                              ({"INPUT_TAG": "other/v1"}, "belongs to other"),
                              ({"INPUT_DIR": "--help"}, "isn't a folder")):
            with self.subTest(inputs=inputs):
                rc, out, err = self.action(**inputs)
                self.assertEqual(rc, 1, out + err)
                self.assertIn("::error title=Couchmix release::", out)
                self.assertIn(words, out)
        self.assertEqual(self.mutations(), [])
        self.assertFalse((self.temp / "outputs").exists())
        # Another tag than the pushed ref: a release from a branch run makes
        # the tag on the commit the run checked out.
        sha = git("rev-parse", "HEAD", cwd=self.root)
        rc, out, err = self.action(GITHUB_REF_TYPE="branch", GITHUB_REF_NAME="main", INPUT_TAG="v0.3.0",
                                   GITHUB_SHA=sha)
        self.assertEqual((rc, self.outputs()["tag"]), (0, "v0.3.0"), out + err)
        create = self.mutations()[0]
        self.assertEqual(create[-1]["target_commitish"], sha)

    def test_a_failed_release_fails_the_step(self):
        self.set_state(releases=[release_record("v0.2.0-beta.1", prerelease=True)])
        (self.root / "bin/game").write_bytes(elf(align=0x1000))
        rc, out, err = self.action()
        self.assertEqual(rc, 1)
        self.assertIn("::error title=Couchmix release::", out)
        self.assertEqual(self.mutations(), [])

    def test_not_in_the_help_or_completions(self):
        rc, out, err = run("--help", cwd=self.root)
        self.assertNotIn("github-action", out)
        rc, out, err = run("completion", "bash", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("github-action", out)


class Parsing(unittest.TestCase):
    def test_tags(self):
        for good in ("pong-one/v0.1.0", "racer/v0.2.0-beta.1", "v0.1.0", "v1.2.3-beta.1", "v2", "v1.0.0+build.5"):
            self.assertEqual(publish.check_tag(good), good)
        for bad in ("a/b/v1", "/v1", "game.lock/v1", "a..b/v1", "0.1.0", "v", "v 1", "v1..2", "v1.0.0\n", "v1~1", "v1:2", "v1.lock", "v1/", "v1/beta", "-v1", "v1\x1b[0m"):
            with self.subTest(bad=bad), self.assertRaises(Fail):
                publish.check_tag(bad)
        self.assertTrue(publish.is_prerelease("v0.2.0-rc.1"))
        self.assertFalse(publish.is_prerelease("v1.0.0+build.5"))

    def test_remotes(self):
        for url in ("https://github.com/Studio/moon-race.git", "https://github.com/Studio/moon-race",
                    "git@github.com:Studio/moon-race.git", "ssh://git@github.com/Studio/moon-race.git\n",
                    "https://token@github.com/Studio/moon-race/"):
            self.assertEqual(publish.repo_from_remote(url), "Studio/moon-race", url)
        for url in ("https://gitlab.com/a/b.git", "/srv/git/b.git", "https://github.com/a", ""):
            self.assertIsNone(publish.repo_from_remote(url))

    def test_workflow_command_escaping(self):
        self.assertEqual(publish.workflow_escape("50%\nnext"), "50%25%0Anext")


if __name__ == "__main__":
    unittest.main()
