"""couchmix release: push a version tag, or upload a verified build with gh."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from test_pack import cmdev, elf, members, run, write  # noqa: F401  (loads the CLI and dev/ modules)
from kit import action, publish  # noqa: E402
from cli_common import Fail  # noqa: E402

REPO_NAME = "studio/moon-race"

# Answers gh's commands from a JSON state file and logs each call.
FAKE_GH = textwrap.dedent('''\
    #!/usr/bin/env python3
    import hashlib, json, os, sys, urllib.parse
    state_path = os.environ["FAKE_GH_STATE"]
    with open(state_path) as f:
        state = json.load(f)
    argv = sys.argv[1:]
    with open(os.environ["FAKE_GH_LOG"], "a") as f:
        f.write(json.dumps(argv) + "\\n")

    def save():
        with open(state_path, "w") as f:
            json.dump(state, f)

    def option(name):
        return argv[argv.index(name) + 1] if name in argv else None

    if argv[0] == "api":
        path = argv[1]
        if path == "repos/" + state["repo"]:
            print(json.dumps({"private": state["private"], "visibility": "private" if state["private"] else "public",
                              "topics": state["topics"]}))
        elif path.startswith("repos/%s/git/ref/tags/" % state["repo"]):
            tag = path.rsplit("/", 1)[1]
            if tag not in state["remote_tags"]:
                sys.exit("gh: Not Found (HTTP 404)")
            print("{}")
        elif path.startswith("repos/%s/releases/tags/" % state["repo"]):
            rel = state["releases"].get(urllib.parse.unquote(path.rsplit("/", 1)[1]))
            if rel is None:
                sys.exit("gh: Not Found (HTTP 404)")
            print(json.dumps({"assets": [{"name": a["name"], "digest": a.get("api_digest", a.get("digest"))}
                                         for a in rel["assets"]]}))
        elif path.startswith("repos/%s/commits/" % state["repo"]):
            sha = path.rsplit("/", 1)[1]
            if not state["pushed"]:
                sys.exit("gh: No commit found for SHA (HTTP 422)")
            print(sha)
        else:
            sys.exit("gh: unexpected api call")
    elif argv[:2] == ["release", "view"]:
        rel = state["releases"].get(argv[2])
        if rel is None:
            sys.exit("release not found")
        print(json.dumps({"tagName": argv[2], **rel}))
    elif argv[:2] == ["release", "create"]:
        if "--verify-tag" in argv and argv[2] not in state["remote_tags"]:
            sys.exit("tag %s doesn't exist in the repo, aborting due to --verify-tag flag" % argv[2])
        state["releases"][argv[2]] = {"isDraft": "--draft" in argv, "isPrerelease": "--prerelease" in argv,
                                      "assets": []}
        save()
    elif argv[:2] == ["release", "upload"]:
        rel = state["releases"][argv[2]]
        with open(argv[3], "rb") as f:
            digest = "sha256:" + hashlib.sha256(f.read()).hexdigest()
        name = os.path.basename(argv[3])
        if any(a["name"] == name for a in rel["assets"]) and "--clobber" not in argv:
            sys.exit("asset under the same name already exists")
        rel["assets"] = [a for a in rel["assets"] if a["name"] != name] + [{"name": name, "digest": digest}]
        save()
    elif argv[:2] == ["release", "edit"]:
        rel = state["releases"][argv[2]]
        for a in argv:
            if a.startswith("--draft="):
                rel["isDraft"] = a.endswith("true")
            if a.startswith("--prerelease="):
                rel["isPrerelease"] = a.endswith("true")
        save()
    elif argv[:2] == ["repo", "edit"]:
        state["topics"].append(option("--add-topic"))
        save()
    else:
        sys.exit("gh: unexpected command")
''')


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
        write(bin_dir / "gh", FAKE_GH, 0o755)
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
        write(self.root / "couchmix.json", json.dumps({"title": "Moon Race", "exec": ["bin/game"]}))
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
                 "pushed": True, "releases": {}}
        state.update(changes)
        self.state_path.write_text(json.dumps(state))

    def state(self):
        return json.loads(self.state_path.read_text())

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def mutations(self):
        return [c for c in self.calls() if c[:2] in (["release", "create"], ["release", "upload"],
                                                      ["release", "edit"], ["repo", "edit"])]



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
        write(self.root / "couchmix.json", json.dumps({"title": "Changed", "exec": ["bin/game"]}))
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
        self.assertEqual(create[:3], ["release", "create", "v1.0.0"])
        self.assertIn("--draft", create)
        self.assertNotIn("--prerelease", create)
        self.assertIn("--generate-notes", create)
        self.assertEqual(create[create.index("--target") + 1], sha)
        self.assertEqual(upload[:3], ["release", "upload", "v1.0.0"])
        self.assertIn("--clobber", upload)
        self.assertEqual(edit[:3], ["release", "edit", "v1.0.0"])
        self.assertIn("--draft=false", edit)
        self.assertIn("--prerelease=false", edit)
        published = self.state()["releases"]["v1.0.0"]
        self.assertFalse(published["isDraft"])
        self.assertEqual(published["assets"][0]["digest"], "sha256:" + report["sha256"])
        # Again: the same bytes are already there.
        self.log.write_text("")
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations(), [])
        self.assertIsNone(report["asset_path"])

    def test_a_draft_left_by_a_failed_run_is_finished(self):
        self.set_state(releases={"v1.0.0": {"isDraft": True, "isPrerelease": False,
                                            "assets": [{"name": "moon-race-linux-arm64.tar.gz", "digest": None}]}})
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual([c[:2] for c in self.mutations()], [["release", "upload"], ["release", "edit"]])
        self.assertFalse(self.state()["releases"]["v1.0.0"]["isDraft"])

    def test_dashed_tags_are_prereleases_unless_told_otherwise(self):
        for tag, flags, expected in (("v0.2.0-beta.1", (), True), ("v0.2.0-alpha", ("--no-prerelease",), False),
                                     ("v0.3.0", ("--prerelease",), True)):
            with self.subTest(tag=tag):
                self.log.write_text("")
                rc, report, err = self.release(tag, "--upload", *flags)
                self.assertEqual((rc, report["prerelease"]), (0, expected), err)
                create = self.mutations()[0]
                self.assertEqual("--prerelease" in create, expected)
                self.assertEqual(self.state()["releases"][tag]["isPrerelease"], expected)

    def test_published_releases_keep_their_assets(self):
        name = "moon-race-linux-arm64.tar.gz"
        self.set_state(releases={"v1.0.0": {"isDraft": False, "isPrerelease": False, "assets": []}})
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        upload, = self.mutations()
        self.assertNotIn("--clobber", upload)
        self.log.write_text("")
        self.set_state(releases={"v1.0.0": {"isDraft": False, "isPrerelease": False,
                                            "assets": [{"name": name, "digest": "sha256:" + "0" * 64}]}})
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations(), [])
        self.assertIn("different", err)
        self.assertTrue(report["warnings"])
        # The report describes the published asset, not the build left out.
        self.assertEqual((report["sha256"], report["prerelease"]), ("0" * 64, False))
        self.set_state(releases={"v1.0.0": {"isDraft": False, "isPrerelease": True,
                                            "assets": [{"name": name, "digest": None}]}})
        rc, report, err = self.release("v1.0.0")
        self.assertEqual((rc, report["sha256"], report["prerelease"]), (0, None, True), err)

    def test_listing_warnings_and_adding_the_topic(self):
        self.set_state(private=True, topics=[])
        rc, report, err = self.release("v1.0.0", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("private", err)
        self.assertIn("couchmix-game", err)
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual(self.mutations(), [])
        rc, report, err = self.release("v1.0.0", "--add-topic")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.mutations()[0], ["repo", "edit", REPO_NAME, "--add-topic", "couchmix-game"])
        self.assertIn("couchmix-game", self.state()["topics"])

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
        self.assertEqual(len(lines), 3, err)
        create = self.mutations()[0]
        self.assertIn("--verify-tag", create)
        self.assertNotIn("--target", create)

    def test_dry_run_changes_nothing(self):
        rc, report, err = self.release("v1.0.0", "--upload", "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertTrue(report["dry_run"])
        self.assertIn("would create a draft release", err)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.state()["releases"], {})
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
        with mock.patch.dict(os.environ, {"PATH": os.path.dirname(sys.executable)}):
            path = publish.shutil.which("gh")
            if path:
                self.skipTest("gh is installed next to Python")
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
                             (("v0.3.0", "--no-generate-notes", "--asset-name", "x-linux-arm64.tar.gz"),
                              "--no-generate-notes, --asset-name only works with --upload"),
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

    def test_a_kept_archive_with_another_name_still_uploads_under_the_asset_name(self):
        kept = self.temp / "out" / "mine.tar.gz"
        kept.parent.mkdir()
        rc, report, err = self.release("v1.0.0", "-o", str(kept))
        self.assertEqual(rc, 0, err)
        self.assertEqual(Path(report["asset_path"]), kept)
        self.assertTrue(kept.is_file())
        assets = self.state()["releases"]["v1.0.0"]["assets"]
        self.assertEqual([a["name"] for a in assets], ["moon-race-linux-arm64.tar.gz"])
        self.assertEqual(assets[0]["digest"], "sha256:" + report["sha256"])

    def test_a_folder_outside_git_uploads_to_the_default_branch(self):
        plain = self.temp / "plain"
        write(plain / "bin/game", elf(), 0o755)
        write(plain / "couchmix.json", json.dumps({"title": "Plain", "exec": ["bin/game"]}))
        rc, out, err = run("release", "v1.0.0", "--upload", "--allow-dirty", "--repo", REPO_NAME, "--yes",
                           "--json", cwd=plain)
        self.assertEqual(rc, 0, err)
        create = self.mutations()[0]
        self.assertNotIn("--target", create)
        self.assertNotIn("--verify-tag", create)
        self.assertIn("default branch", err)

    def test_an_older_gh_without_digests_asks_the_api(self):
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        state = self.state()
        asset = state["releases"]["v1.0.0"]["assets"][0]
        asset.update(api_digest=asset["digest"], digest=None)
        self.state_path.write_text(json.dumps(state))
        self.log.write_text("")
        rc, report, err = self.release("v1.0.0")
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.mutations(), report["warnings"]), ([], []))
        self.assertIn("already published with this", err)
        asset.update(api_digest=None)
        self.state_path.write_text(json.dumps(state))
        rc, report, err = self.release("v1.0.0")
        self.assertEqual((rc, report["warnings"]), (0, []), err)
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
               "GITHUB_STEP_SUMMARY": str(self.temp / "summary"), "INPUT_DIR": ".", "INPUT_TAG": "",
               "INPUT_ASSET-NAME": "", "INPUT_PRERELEASE": "auto", "INPUT_GENERATE-NOTES": "true",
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
        self.assertIn("--verify-tag", create)
        self.assertIn("--prerelease", create)
        self.assertIn("--generate-notes", create)
        self.assertTrue(self.state()["releases"]["v0.2.0-beta.1"]["isPrerelease"])
        self.assertIn("pre-release **v0.2.0-beta.1**", (self.temp / "summary").read_text())
        self.assertIn("Released v0.2.0-beta.1 as a pre-release", out)

    def test_inputs_become_flags(self):
        write(self.root / "dist/bin/game", elf(), 0o755)
        rc, out, err = self.action(**{"INPUT_TAG": "v1.0.0", "INPUT_PRERELEASE": "true", "INPUT_DIR": "dist",
                                      "INPUT_GENERATE-NOTES": "false",
                                      "INPUT_ASSET-NAME": "probe-aarch64.tar.gz"})
        self.assertEqual(rc, 0, out + err)
        create = self.mutations()[0]
        self.assertIn("--prerelease", create)
        self.assertNotIn("--generate-notes", create)
        self.assertEqual(self.outputs()["asset"], "probe-aarch64.tar.gz")
        self.assertEqual([a["name"] for a in self.state()["releases"]["v1.0.0"]["assets"]], ["probe-aarch64.tar.gz"])
        # A shell can't name INPUT_ASSET-NAME: its underscore spelling works too.
        rc, out, err = self.action(**{"INPUT_TAG": "v1.0.1", "INPUT_ASSET-NAME": None,
                                      "INPUT_ASSET_NAME": "other-linux-arm64.tar.gz"})
        self.assertEqual((rc, self.outputs()["asset"]), (0, "other-linux-arm64.tar.gz"), out + err)

    def test_refuses_a_branch_push_and_bad_inputs(self):
        for inputs, words in (({"GITHUB_REF_TYPE": "branch", "GITHUB_REF_NAME": "main"}, "'main', not a tag"),
                              ({"GITHUB_REF_TYPE": None, "GITHUB_REF_NAME": None}, "no tag"),
                              ({"INPUT_TAG": "v1 2"}, "Invalid release tag"),
                              ({"INPUT_TAG": "--help"}, "Invalid release tag"),
                              ({"INPUT_PRERELEASE": "maybe"}, "prerelease must be"),
                              ({"INPUT_GENERATE-NOTES": "yes"}, "generate-notes must be"),
                              ({"INPUT_ASSET-NAME": "../x-linux-arm64.tar.gz"}, "Invalid asset name"),
                              ({"INPUT_ASSET-NAME": "game.zip"}, "must end in .tar.gz"),
                              ({"INPUT_ASSET-NAME": "-linux-arm64.tar.gz"}, "Invalid asset name"),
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
        self.assertNotIn("--verify-tag", create)
        self.assertEqual(create[create.index("--target") + 1], sha)

    def test_a_failed_release_fails_the_step(self):
        self.set_state(releases={"v0.2.0-beta.1": {"isDraft": False, "isPrerelease": True, "assets": []}})
        (self.root / "bin/game").write_bytes(elf(align=0x1000))
        rc, out, err = self.action()
        self.assertEqual(rc, 1)
        self.assertIn("::error title=Couchmix release::", out)
        self.assertEqual(self.mutations(), [])

    def test_default_asset_names(self):
        for repo, name in (("Studio/Moon-Race", "moon-race"), ("studio/My-Windows-Game", "my-game"),
                           ("owner/macOS", "game"), ("owner/.github", "github"), (None, "game")):
            with self.subTest(repo=repo):
                self.assertEqual(action.default_asset(repo), f"{name}-linux-arm64.tar.gz")

    def test_not_in_the_help_or_completions(self):
        rc, out, err = run("--help", cwd=self.root)
        self.assertNotIn("github-action", out)
        rc, out, err = run("completion", "bash", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("github-action", out)


class Parsing(unittest.TestCase):
    def test_tags(self):
        for good in ("v0.1.0", "v1.2.3-beta.1", "v2", "v1.0.0+build.5"):
            self.assertEqual(publish.check_tag(good), good)
        for bad in ("0.1.0", "v", "v 1", "v1..2", "v1.0.0\n", "v1~1", "v1:2", "v1.lock", "v1/", "v1/beta", "-v1", "v1\x1b[0m"):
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
