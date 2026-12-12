"""Catalog submission from a real monorepo with a stateful, local GitHub CLI."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_pack import REPO, run, write
from test_publish import git
from kit import submit

APPROVAL = {"repo": "alice/arcade", "repo_id": 918273645, "owner_id": 123456,
            "games": {"pong": {"support": True}, "snake": {}}}
GAMES = {"pong": {"title": "Pong", "path": "games/pong", "exec": ["bin/play"]},
         "snake": {"title": "Snake", "path": "games/maze", "entry": "index.html"},
         "racer": {"path": "games/racer", "exec": ["bin/race"]}}
FLAGS = ("--game", "pong", "--game", "snake", "--support", "pong")
FORK = {"full_name": "dev/catalog", "fork": True, "parent": {"id": 5}, "default_branch": "main", "archived": False}


@unittest.skipIf(os.name == "nt", "fake gh uses an executable script")
class Submission(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.temp = Path(temp.name)
        self.game = self.temp / "arcade"
        self.folder = self.game / "games/maze"
        self.folder.mkdir(parents=True)
        self.state_path = self.temp / "server.json"
        fake = write(self.temp / "bin/gh", Path(__file__).with_name("fake_submit_gh.py").read_bytes(), 0o755)
        environment = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GITHUB_", "GH_"))}
        environment.update(PATH=str(fake.parent) + os.pathsep + os.environ["PATH"], HOME=str(self.temp),
                           GIT_CONFIG_NOSYSTEM="1", FAKE_SUBMIT=str(self.state_path))
        patch = mock.patch.dict(os.environ, environment, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", "git@github.com:Alice/Arcade.git")
        write(self.game / "couchmix.json", json.dumps({"games": {"pong": GAMES["pong"], "new": GAMES["racer"]}}))
        self.git("add", "couchmix.json")
        self.git("-c", "user.email=dev@example.com", "-c", "user.name=Dev", "commit", "-qm", "game")
        self.git("tag", "v1")
        write(self.game / "unfinished", "untracked")

        def asset(name):
            return {"name": name, "size": 42,
                    "browser_download_url": "https://github.com/alice/arcade/releases/download/v1/" + name}

        self.update(repo={"nameWithOwner": "Alice/Arcade", "fullDatabaseId": "918273645",
                          "owner": {"databaseId": 123456},
                          "defaultBranchRef": {"target": {"oid": "a" * 40}},
                          "visibility": "PUBLIC", "isArchived": False,
                          "fundingLinks": [{"platform": "KO_FI", "url": "https://ko-fi.com/alice"}]},
                    manifest={"games": GAMES},
                    releases=[{"tag_name": "v1", "assets": [asset("pong-linux-arm64.tar.gz")]},
                              {"tag_name": "snake/v2-beta.1", "prerelease": True,
                               "assets": [asset("snake-web.tar.gz")]}], writes=[])

    def git(self, *args):
        return git(*args, cwd=self.game)

    def checkout(self):
        return [self.git(*args) for args in (("status", "--porcelain"), ("remote", "-v"), ("show-ref",))]

    def state(self):
        return json.loads(self.state_path.read_text())

    def update(self, **changes):
        state = self.state() if self.state_path.exists() else {}
        self.state_path.write_text(json.dumps({**state, **changes}))

    def command(self, *args, ok=True):
        with mock.patch.object(submit.time, "sleep"):
            code, out, err = run("submit", "--json", *args, cwd=self.folder)
        self.assertEqual(code, 0 if ok else 1, (out, err))
        self.assertIs(json.loads(out)["ok"], ok)
        return json.loads(out), err

    def test_monorepo_followed_by_identical_request(self):
        before = self.checkout()
        preview, err = self.command(*FLAGS, "--dry-run", "--yes")
        self.assertEqual(preview["local_only"], ["new"])
        self.assertEqual(preview["entry"], APPROVAL)
        self.assertEqual(preview["funding_host"], "ko-fi.com")
        self.assertIn("458 UTF-8 bytes", err)
        self.assertIn("+++ repos/alice--arcade.json", err)
        self.assertEqual(self.state()["writes"], [])
        for _ in range(2):
            report, _ = self.command(*FLAGS, "--yes")
            self.assertEqual(report["url"], "https://github.com/couchmix/catalog/pull/1")
        self.assertEqual(self.state()["writes"], ["fork", "branch", "commit", "PR"])
        self.assertEqual(json.loads(base64.b64decode(self.state()["changed"])), APPROVAL)
        self.assertEqual(before, self.checkout())
        self.update(changed=base64.b64encode(b"{}").decode())
        self.assertIn("existing submission changed", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.assertEqual(self.state()["writes"], ["fork", "branch", "commit", "PR"])

    def test_async_renamed_fork_and_stale_default_branch(self):
        self.update(fork_name="dev/arcade-listings", pending_metadata=1, empty=1, fork_base="e" * 40)
        self.command(*FLAGS, "--yes")
        state = self.state()
        self.assertEqual(state["writes"], ["fork", "branch", "commit", "PR"])
        self.assertEqual(state["checked_base"], "b" * 40)
        self.assertEqual(state["fork_base"], "e" * 40)
        self.assertEqual(state["pr"]["head"]["repo"]["full_name"], "dev/arcade-listings")
        self.assertEqual(state["queries"], ["dev:" + state["branch"]])
        self.command(*FLAGS, "--yes")
        self.assertEqual(self.state()["writes"], state["writes"])

    def test_refuse_other_owners_wrong_parents_archives_and_unreachable_base(self):
        for change in ({"full_name": "other/catalog"}, {"parent": {"id": 77}}, {"archived": True}):
            self.update(fork={**FORK, **change})
            self.command(*FLAGS, "--yes", ok=False)
        self.update(fork=FORK, fork_base="e" * 40, unreachable=True)
        report, _ = self.command(*FLAGS, "--yes", ok=False)
        self.assertIn("default branch unchanged", report["error"])
        self.assertEqual(self.state()["writes"], [])

    def test_open_pr_survives_base_advance_but_extra_files_renames_and_deleted_heads_fail(self):
        self.update(push=True)
        first, _ = self.command(*FLAGS, "--yes")
        self.update(base="d" * 40)
        second, _ = self.command(*FLAGS, "--yes")
        self.assertEqual(first["url"], second["url"])
        self.assertEqual(self.state()["queries"], ["couchmix:" + self.state()["branch"]] * 2)
        self.update(unrelated=True)
        self.assertIn(first["url"], self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.update(unrelated=False, rename=True)
        self.assertIn(first["url"], self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        pr = self.state()["pr"]
        pr["head"]["repo"] = None
        self.update(pr=pr, rename=False)
        self.assertIn(first["url"], self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.assertEqual(self.state()["writes"], ["branch", "commit", "PR"])

    def test_retry_empty_branch_after_interrupted_commit(self):
        self.update(push=True, interrupt_commit=True)
        self.command(*FLAGS, "--yes", ok=False)
        self.assertEqual(self.state()["writes"], ["branch"])
        self.update(interrupt_commit=False)
        self.command(*FLAGS, "--yes")
        self.assertEqual(self.state()["writes"], ["branch", "commit", "PR"])

    def test_advancing_base_before_and_after_commit_and_closed_pr_use_new_branches(self):
        self.update(push=True, interrupt_commit=True)
        self.command(*FLAGS, "--yes", ok=False)
        first = self.state()["branch"]
        self.update(interrupt_commit=False, base="f" * 40, advance_on_commit=True)
        report, _ = self.command(*FLAGS, "--yes", ok=False)
        self.assertIn("upstream catalog changed", report["error"])
        second = self.state()["branch"]
        self.update(advance_on_commit=False)
        self.command(*FLAGS, "--yes")
        third = self.state()["branch"]
        self.update(pr={**self.state()["pr"], "state": "closed"})
        self.command(*FLAGS, "--yes")
        state = self.state()
        self.assertEqual(len({first, second, third, state["branch"]}), 4)
        self.assertEqual(state["branches"][first], "b" * 40)
        self.assertEqual(state["writes"], ["branch", "branch", "commit", "branch", "commit", "PR",
                                           "branch", "commit", "PR"])

    def test_add_game_preserves_support_and_unselected_siblings(self):
        releases = self.state()["releases"]
        asset = releases[0]["assets"][0]
        releases[0]["assets"].append({**asset, "name": "racer-linux-arm64.tar.gz",
                                      "browser_download_url": asset["browser_download_url"].replace("pong", "racer")})
        self.update(current=APPROVAL, releases=releases, push=True)
        self.command("--game", "racer", "--yes")
        entry = json.loads(base64.b64decode(self.state()["changed"]))
        self.assertEqual(entry["games"], {**APPROVAL["games"], "racer": {}})

    def test_withdraw_support_after_slug_was_removed_from_manifest(self):
        self.update(current=APPROVAL, releases=[], push=True, manifest={"games": {"snake": GAMES["snake"]}})
        self.command("--support", "pong", "--yes", ok=False)
        self.command("--no-support", "pong", "--yes")
        entry = json.loads(base64.b64decode(self.state()["changed"]))
        self.assertEqual(entry["games"], {"pong": {}, "snake": {}})

    def test_noop_and_withdrawal_preserve_siblings_and_never_need_new_release(self):
        self.update(current=APPROVAL, releases=[], push=True)
        report, _ = self.command("--game", "pong")
        self.assertFalse(report["changed"])
        self.assertEqual(report["entry"], APPROVAL)
        self.assertEqual(self.state()["writes"], [])
        self.command("--no-support", "pong", "--yes")
        entry = json.loads(base64.b64decode(self.state()["changed"]))
        self.assertEqual(entry["games"], {"pong": {}, "snake": {}})
        self.assertEqual(self.state()["writes"], ["branch", "commit", "PR"])

    def test_resume_after_lost_pr_request_and_refuse_unrelated_work(self):
        self.update(interrupt=True)
        self.command(*FLAGS, "--yes", ok=False)
        self.assertEqual(self.state()["writes"], ["fork", "branch", "commit"])
        self.update(interrupt=False, unrelated=True)
        report, _ = self.command(*FLAGS, "--yes", ok=False)
        self.assertIn("other changes", report["error"])
        self.assertEqual(self.state()["writes"], ["fork", "branch", "commit"])
        self.update(unrelated=False, rename=True)
        self.assertIn("other changes", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.update(rename=False)
        self.command(*FLAGS, "--yes")
        self.assertEqual(self.state()["writes"], ["fork", "branch", "commit", "PR"])

    def test_remote_only_submission_and_rest_id_fallback(self):
        repo = self.state()["repo"]
        repo["owner"]["databaseId"] = None
        self.update(repo=repo)
        code, out, err = run("submit", "--repo", "Alice/Arcade", *FLAGS, "--dry-run", "--json", cwd=self.temp)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["entry"], APPROVAL)
        self.assertEqual(self.state()["writes"], [])

    def test_unrelated_or_broken_local_checkout_cannot_change_remote_submission(self):
        self.git("remote", "set-url", "origin", "https://github.com/elsewhere/project.git")
        report, _ = self.command("--repo", "alice/arcade", *FLAGS, "--dry-run")
        self.assertEqual(report["local_only"], [])
        write(self.game / "couchmix.json", "{broken")
        report, _ = self.command("--repo", "alice/arcade", *FLAGS, "--dry-run")
        self.assertEqual(report["entry"], APPROVAL)
        self.git("remote", "set-url", "origin", "git@github.com:alice/arcade.git")
        report, err = self.command(*FLAGS, "--dry-run")
        self.assertEqual(report["entry"], APPROVAL)
        self.assertIn("local couchmix.json", err)

    def test_graphql_errors_include_detail_and_not_found_hint(self):
        self.update(error={"type": "NOT_FOUND", "message": "Could not resolve repository"})
        error = self.command(*FLAGS, "--yes", ok=False)[0]["error"]
        self.assertIn("--repo", error)
        self.assertIn("Could not resolve repository", error)
        self.update(error={"type": "FORBIDDEN", "message": "Token lacks permission"})
        self.assertIn("Token lacks permission", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.assertEqual(self.state()["writes"], [])

    def test_errors_before_any_mutation(self):
        for options, reason in [
            (("--game", "new", "--yes"), "default branch"),
            (("--game", "racer", "--yes"), "release"),
            (("--support", "pong", "--no-support", "pong", "--yes"), "--no-support"),
            (("--no-support", "snake", "--yes"), "--game"),
            (("--game", "snake", "--support", "pong"), "--game"),
            (("--game", "snake"), "--yes"),
            (("--yes",), "--game"),
        ]:
            report, _ = self.command(*options, ok=False)
            self.assertIn(reason, report["error"])
        self.update(current={**APPROVAL, "repo_id": 1})
        self.assertIn("different", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.update(current={**APPROVAL, "owner_id": 2})
        self.assertIn("different", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.update(current=None, fork={"full_name": "dev/catalog", "fork": False})
        self.assertIn("not your fork", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.update(logged_out=True)
        self.assertIn("gh auth login", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        self.assertEqual(self.state()["writes"], [])

    def test_interactive_decline_and_opt_in(self):
        self.update(push=True)
        with mock.patch.object(sys.stdin, "isatty", return_value=True):
            with mock.patch("builtins.input", side_effect=["pong snake", "y", "", "n"]):
                status, out, err = run("submit", cwd=self.folder)
                self.assertEqual(status, 1, out)
                self.assertIn("cancelled", err)
                self.assertIn("+++ repos/alice--arcade.json", out)
                self.assertEqual(self.state()["writes"], [])
            with mock.patch("builtins.input", side_effect=["pong snake", "y", "", "y"]):
                status, out, err = run("submit", cwd=self.folder)
                self.assertEqual(status, 0, err)
                self.assertIn("catalog/pull/1", out)
        self.assertEqual(json.loads(base64.b64decode(self.state()["changed"])), APPROVAL)

    def test_single_game_new_listing_defaults_off_and_funding_is_only_a_preview(self):
        self.update(manifest={"games": {"pong": GAMES["pong"]}})
        for link, host in [({"platform": "CUSTOM", "url": "https://support.alice.example/?q=1#tip"},
                            "support.alice.example"),
                           ({"platform": "CUSTOM", "url": "https://example.org/" + "x" * 458}, None)]:
            self.update(repo={**self.state()["repo"], "fundingLinks": [link]})
            report, err = self.command("--dry-run")
            self.assertEqual(report["entry"]["games"], {"pong": {}})
            self.assertEqual(report["funding_host"], host)
            if not host:
                self.assertIn("458", err)
        self.assertEqual(self.state()["writes"], [])

    def test_preview_uses_only_funding_links_and_normalizes_only_github_platform(self):
        for platform, url, expected in [
            ("GITHUB", "https://github.com/bob", "https://github.com/sponsors/bob"),
            ("GITHUB", "https://github.com/sponsors/alice", "https://github.com/sponsors/alice"),
            ("CUSTOM", "https://github.com/bob", "https://github.com/bob"),
        ]:
            self.update(repo={**self.state()["repo"], "fundingLinks": [{"platform": platform, "url": url}]})
            report, err = self.command("--support", "pong", "--dry-run")
            self.assertEqual(report["funding_host"], "github.com")
            self.assertIn(f"Selected support destination: {expected} (github.com)", err)
            self.assertEqual("doesn't verify GitHub Sponsors status" in err, platform == "GITHUB")
        for path in ("sponsors/", "alice/repo"):
            invalid = {"platform": "GITHUB", "url": "https://github.com/" + path}
            self.update(repo={**self.state()["repo"], "fundingLinks": [invalid]})
            report, err = self.command("--support", "pong", "--dry-run")
            self.assertIsNone(report["funding_host"])
            self.assertIn("GITHUB: skipped (Expected a GitHub beneficiary.)", err)
        self.update(repo={**self.state()["repo"], "fundingLinks": []})
        report, err = self.command("--support", "pong", "--dry-run")
        self.assertIsNone(report["funding_host"])
        self.assertIn("none (support will stay hidden)", err)
        self.assertEqual(self.state()["writes"], [])

    def test_standalone_source_override_and_completions(self):
        self.git("remote", "set-url", "--add", "origin", "https://github.com/example/other.git")
        self.assertIn("--repo", self.command(*FLAGS, "--yes", ok=False)[0]["error"])
        app = self.temp / "couchmix.pyz"
        subprocess.run([sys.executable, Path(REPO) / "dev/build-zipapp.py", "-o", app], check=True)

        def cli(*args):
            return subprocess.run([sys.executable, "-I", app, *args], cwd=self.temp, capture_output=True,
                                  text=True, check=True).stdout

        for shell in ("bash", "zsh", "fish", "powershell"):
            script = cli("completion", shell)
            self.assertIn("submit", script)
            self.assertIn("--no-support", script)
        result = cli("submit", "-C", self.folder, "--repo", "alice/arcade", *FLAGS, "--dry-run", "--json")
        self.assertEqual(json.loads(result)["entry"], APPROVAL)
        self.assertEqual(self.state()["writes"], [])

        # Exercise both the first submission and an edit from the standalone kit.
        self.update(push=True)
        command = ("submit", "--repo", "alice/arcade", "--yes", "--json")
        first = json.loads(cli(*command, *FLAGS))
        self.assertEqual(first["entry"], APPROVAL)
        merged = self.state()
        self.assertEqual(merged["writes"], ["branch", "commit", "PR"])
        merged["current"] = json.loads(base64.b64decode(merged.pop("changed")))
        for key in ("branch", "branches", "pr"):
            merged.pop(key)
        self.state_path.write_text(json.dumps(merged))
        second = json.loads(cli(*command, "--support", "snake"))
        self.assertEqual(second["entry"]["games"], {"pong": {"support": True}, "snake": {"support": True}})
        self.assertEqual(self.state()["writes"], ["branch", "commit", "PR"] * 2)
