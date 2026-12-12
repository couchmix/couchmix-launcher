"""Publish a game release on GitHub: push a version tag for the release
workflow, or pack and upload the build with the GitHub CLI (gh)."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

from cli_common import Fail
from kit import pack
from runner import manifest

TOPIC = "couchmix-game"
WORKFLOW_DIR = Path(".github") / "workflows"
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
REMOTE_RE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|ssh://git@github\.com(?::\d+)?/|git@github\.com:)"
    r"(?P<repo>[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


def in_actions():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def check_tag(tag, slug=None):
    """Accept shared v… and scoped <slug>/v… tags, preserving the exact Git ref."""
    prefix, sep, version = tag.rpartition("/") if isinstance(tag, str) else ("", "", "")
    if ((sep and (not manifest.SLUG.fullmatch(prefix) or prefix != prefix.lower() or prefix.endswith(".lock")))
            or not version.startswith("v") or not 2 <= len(version) <= 128
            or not tag.isprintable() or any(c.isspace() for c in tag)
            or any(c in tag for c in "~^:?*[\\") or ".." in tag or "@{" in tag
            or tag.endswith((".", ".lock"))):
        raise Fail(f"Invalid release tag {tag!r}: use v0.1.0 or <slug>/v0.1.0")
    if sep and slug and prefix != slug:
        raise Fail(f"Tag {tag!r} belongs to {prefix}, but the selected game is {slug}.")
    return tag


def is_prerelease(tag):
    return "-" in tag.rsplit("/", 1)[-1]


def release_url(repo, tag):
    return f"https://github.com/{repo}/releases/tag/{quote(tag, safe='')}"


def check_repo(value):
    if not isinstance(value, str) or not REPO_RE.fullmatch(value) or value.split("/")[1] in (".", ".."):
        raise Fail(f"Invalid GitHub repository {value!r}: use OWNER/REPO")
    return value


def repo_from_remote(url):
    """OWNER/REPO from a GitHub remote URL (https or ssh), or None."""
    match = REMOTE_RE.match((url or "").strip())
    return match["repo"] if match else None


def workflow_escape(text):
    return str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


class Release:
    """One couchmix release run. say() and warn() report on stderr when the
    output is JSON, so stdout holds only the result."""

    def __init__(self, args, project, *, git=None, gh=None, stream=None):
        self.args = args
        self.project = project
        self.workflow = WORKFLOW_DIR / f"release-{project.name}.yml"
        if not (project.repo / self.workflow).is_file():
            self.workflow = WORKFLOW_DIR / "release.yml"
        self.stream = stream or (sys.stderr if args.json else sys.stdout)
        self.git_cmd = git or shutil.which("git")
        self.gh_cmd = gh if gh is not None else shutil.which("gh")
        self.warnings = []
        self.planned = []

    # ── output ──
    def say(self, msg):
        print(msg, file=self.stream, flush=True)

    def warn(self, msg):
        self.warnings.append(msg)
        if in_actions():
            print(f"::warning::{workflow_escape(msg)}", file=sys.stderr, flush=True)
        else:
            print(f"Warning: {msg}", file=sys.stderr, flush=True)

    def plan(self, msg):
        self.planned.append(msg)
        self.say(f"  would {msg}")

    # ── tools ──
    def git(self, *args, check=True):
        if not self.git_cmd:
            raise Fail("git isn't installed")
        result = subprocess.run([self.git_cmd, "-C", str(self.project.repo), *args], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if check and result.returncode:
            raise Fail(f"git {args[0]} failed: {result.stderr.strip() or result.returncode}")
        return result

    def gh(self, *args, check=True, input=None):
        if not self.gh_cmd:
            raise Fail("This needs the GitHub CLI: install gh (https://cli.github.com) and run gh auth login")
        result = subprocess.run([self.gh_cmd, *args], input=input, capture_output=True, text=True,
                                encoding="utf-8", errors="replace",
                                stdin=None if input is not None else subprocess.DEVNULL)
        if check and result.returncode:
            raise Fail(f"gh {' '.join(args[:2])} failed: {result.stderr.strip() or result.returncode}")
        return result

    def git_root(self):
        if not self.git_cmd:
            return None
        result = self.git("rev-parse", "--show-toplevel", check=False)
        return Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None

    # ── what to release ──
    def repository(self):
        for value in (self.args.repo, os.environ.get("GH_REPO"), os.environ.get("GITHUB_REPOSITORY")):
            if value:
                return check_repo(value)
        if self.git_cmd:
            result = self.git("remote", "get-url", "origin", check=False)
            repo = repo_from_remote(result.stdout) if result.returncode == 0 else None
            if repo:
                return check_repo(repo)
        raise Fail("Couldn't tell which GitHub repository to release: add a GitHub remote named origin, "
                   "or pass --repo OWNER/REPO")

    def prerelease(self, tag):
        return is_prerelease(tag) if self.args.prerelease is None else self.args.prerelease

    def mode(self):
        if self.args.upload:
            return "upload"
        return "tag" if (self.project.repo / self.workflow).is_file() else "upload"

    # ── checks ──
    def check_clean(self):
        if self.args.allow_dirty:
            return
        result = self.git("status", "--porcelain", "--untracked-files=no", check=False)
        if result.returncode:
            raise Fail("This isn't a git repository. Run it in your game's repository, or pass --allow-dirty "
                       "with --repo to upload this folder as it is.")
        if result.stdout.strip():
            raise Fail("There are uncommitted changes. Commit them first, so the release matches a commit "
                       "(or pass --allow-dirty).")

    def check_metadata(self):
        if not any((self.project.root / name).is_file() for name in manifest.COVERS):
            self.warn(f"There's no cover.png, cover.jpg or cover.jpeg in {self.project.root}. "
                      "The TV will show a generated cover.")

    def check_listing(self, repo):
        """Public and topic-tagged: what the console needs to find and install it."""
        if not self.gh_cmd:
            self.say("Note: without the GitHub CLI (gh), the repository's visibility and topics aren't checked.")
            return
        result = self.gh("api", f"repos/{repo}", check=False)
        try:
            info = json.loads(result.stdout) if result.returncode == 0 else None
        except ValueError:
            info = None
        if not isinstance(info, dict):
            self.say(f"Note: couldn't look up {repo} with gh, so its visibility and topics aren't checked.")
            return
        if info.get("private") or info.get("visibility") not in (None, "public"):
            self.warn(f"{repo} is private: consoles only find and install public repositories.")
        topics = info.get("topics") if isinstance(info.get("topics"), list) else []
        if TOPIC in topics:
            return
        add = self.args.add_topic
        if not add and not self.args.yes and not self.args.json and sys.stdin.isatty() and not self.args.dry_run:
            try:
                answer = input(f"Add the {TOPIC} topic to {repo}, so Couchmix search finds it? [Y/n] ")
            except EOFError:
                answer = "n"
            add = answer.strip().lower() in ("", "y", "yes")
        if not add:
            self.warn(f"{repo} doesn't have the {TOPIC} topic, so it won't show up in Couchmix search "
                      f"(couchmix release --add-topic adds it).")
        elif self.args.dry_run:
            self.plan(f"add the {TOPIC} topic to {repo}")
        else:
            self.gh("repo", "edit", repo, "--add-topic", TOPIC)
            self.say(f"Added the {TOPIC} topic to {repo}.")

    # ── tag mode ──
    def tag_exists(self, tag):
        local = self.git("rev-parse", "-q", "--verify", f"refs/tags/{tag}", check=False)
        if local.returncode == 0:
            return "here"
        remote = self.git("ls-remote", "--tags", "origin", f"refs/tags/{tag}", check=False)
        if remote.returncode:
            raise Fail(f"Couldn't reach origin: {remote.stderr.strip()}")
        return "on origin" if remote.stdout.strip() else None

    def local_check(self):
        """Best effort: the release workflow builds and checks it for real."""
        try:
            if not self.args.no_build and not self.args.dry_run:
                self.project.build(profile="release")
            files = pack.select(self.project, self.args.pack_dir)
            pack.validate(files, self.project.title, arch=self.args.arch)
            self.say("The game checks out locally.")
        except (Fail, OSError, ValueError) as error:
            first = str(error).strip().splitlines()[0] if str(error).strip() else "no details"
            self.say(f"Note: didn't check a local build ({first}). The release workflow builds and checks it.")

    def check_tag_flags(self, tag):
        """What only an upload from here can do: the release workflow writes
        the release, and marks a version with a dash as a pre-release."""
        only_upload = [flag for flag, given in (
            ("--notes", self.args.notes is not None), ("--notes-file", self.args.notes_file is not None),
            ("--no-generate-notes", not self.args.generate_notes),
            ("-o", self.args.output)) if given]
        if only_upload:
            raise Fail(f"{', '.join(only_upload)} only works with --upload: here, pushing {tag} has the "
                       f"release workflow make the release. Pass --upload to make it from here instead.")
        if self.args.prerelease is not None and self.args.prerelease != is_prerelease(tag):
            prefix, sep, version = tag.rpartition("/")
            stable = prefix + sep + version.partition("-")[0]
            want = (f"a tag with a dash, like {tag}-beta.1," if self.args.prerelease
                    else f"a tag without a dash in its version, like {stable},")
            raise Fail(f"The release workflow makes {tag} a {'pre-release' if is_prerelease(tag) else 'release'}. "
                       f"Use {want} or pass --upload to choose from here.")

    def check_workflow_committed(self):
        """GitHub runs the workflow as it is in the tagged commit."""
        path = self.workflow.as_posix()
        if self.git("cat-file", "-e", f"HEAD:{path}", check=False).returncode:
            raise Fail(f"{path} isn't committed, so pushing a tag wouldn't run it. Commit it first "
                       f"(or pass --upload to release from here).")

    def check_committed_manifest(self):
        # git status --untracked-files=no misses a new, uncommitted manifest.
        committed = self.git("show", "HEAD:couchmix.json", check=False)
        try:
            valid = not committed.returncode and self.project.name in manifest.games(committed.stdout.encode())
        except manifest.Refused:
            valid = False
        if not valid:
            raise Fail(f"Commit a valid couchmix.json with {self.project.name!r} at the repository root first.")

    def run_tag(self, tag, repo, prerelease):
        where = self.tag_exists(tag)
        if where:
            raise Fail(f"The tag {tag} already exists {where}. Choose a new version.")
        self.local_check()
        actions = f"https://github.com/{repo}/actions"
        url = release_url(repo, tag)
        if self.args.dry_run:
            self.plan(f"tag {self.git('rev-parse', '--short', 'HEAD').stdout.strip()} as {tag}")
            self.plan(f"push {tag} to origin, starting the release workflow"
                      f"{' (a pre-release)' if prerelease else ''}")
            return {"mode": "tag", "url": actions, "release_url": url}
        self.git("tag", "-a", tag, "-m", tag)
        push = self.git("push", "origin", f"refs/tags/{tag}", check=False)
        if push.returncode:
            self.git("tag", "-d", tag, check=False)
            raise Fail(f"Couldn't push {tag} to origin: {push.stderr.strip()}")
        kind = "pre-release" if prerelease else "release"
        self.say(f"Pushed {tag}. GitHub Actions is building the {kind}: {actions}")
        self.say(f"It appears at {url} when it's done.")
        return {"mode": "tag", "url": actions, "release_url": url}

    # ── upload mode ──
    def release_for_tag(self, repo, tag, *, drafts=False):
        """Only a published release owns a tag. Writers can also see several drafts."""
        base = f"repos/{repo}/releases"
        result = self.gh("api", f"{base}/tags/{quote(tag, safe='')}", check=False)
        if result.returncode == 0:
            release = json.loads(result.stdout)
            if release["tag_name"] == tag and release["draft"] is False:
                return [release]
        elif "HTTP 404" not in result.stderr:
            raise Fail(f"Couldn't look up release {tag}: {result.stderr.strip()}")
        elif not drafts:
            return []

        # A tag lookup can select a draft. Find every matching record by ID.
        rows = self.gh("api", f"{base}?per_page=100", "--paginate", "--jq", ".[] | @json")
        releases = (json.loads(line) for line in rows.stdout.splitlines())
        matches = [r for r in releases if r["tag_name"] == tag]
        published = [r for r in matches if r["draft"] is False]
        return published or (matches if drafts else [])

    def target(self, repo, tag):
        """Omit target_commitish for existing tags, or tag a verified commit."""
        env = os.environ
        remote = self.gh("api", f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}", check=False)
        if remote.returncode == 0:
            return {}
        if "HTTP 404" not in remote.stderr:
            raise Fail(f"Couldn't verify the tag {tag}: {remote.stderr.strip()}")
        if in_actions() and env.get("GITHUB_REF_TYPE") == "tag" and env.get("GITHUB_REF_NAME") == tag:
            raise Fail(f"The pushed tag {tag} no longer exists on GitHub")
        if in_actions() and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", "")):
            return {"target_commitish": env["GITHUB_SHA"]}
        if self.git_root() is None:
            self.say(f"Note: this isn't a git repository, so GitHub tags the default branch's latest commit as {tag}.")
            return {}
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        found = self.gh("api", f"repos/{repo}/commits/{sha}", "--jq", ".sha", check=False)
        if found.returncode or found.stdout.strip() != sha:
            raise Fail(f"Your latest commit ({sha[:12]}) isn't on GitHub yet: git push first, then release.")
        return {"target_commitish": sha}

    def notes(self):
        if self.args.notes is not None:
            return {"body": self.args.notes}
        if self.args.notes_file is not None:
            try:
                body = sys.stdin.read() if self.args.notes_file == "-" else Path(self.args.notes_file).read_text("utf-8")
            except (OSError, ValueError) as error:
                raise Fail(f"Couldn't read release notes: {error}") from error
            return {"body": body}
        return {"generate_release_notes": True} if self.args.generate_notes else {"body": ""}

    def change_release(self, path, method, body):
        return self.gh("api", path, "--method", method, "--header", "Content-Type: application/json", "--input", "-",
                       input=json.dumps(body), check=False)

    @staticmethod
    def asset(release, name):
        return next((a for a in release["assets"] if a["name"] == name), None)

    def upload_asset(self, repo, release_id, name, path):
        endpoint = f"https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?name={quote(name, safe='')}"
        return self.gh("api", endpoint, "--method", "POST", "--header", "Content-Type: application/gzip",
                       "--header", f"Content-Length: {path.stat().st_size}", "--input", str(path), check=False)

    def published(self, repo, tag):
        """Wait briefly for the published release to become visible."""
        for delay in (0, 0.2, 0.6, 1):
            if delay:
                time.sleep(delay)
            releases = self.release_for_tag(repo, tag)
            if releases:
                return releases[0]
        return None

    @staticmethod
    def empty_starter(asset):
        return (asset and asset.get("state") == "starter" and asset.get("size") == 0
                and type(asset.get("id")) is int and not asset.get("digest"))

    def ensure_asset(self, repo, release, name, path):
        """Append by release ID. A failed upload may leave an empty GitHub starter."""
        endpoint = f"repos/{repo}/releases/{release['id']}"
        error = ""
        for attempt in range(2):
            same = self.asset(release, name)
            if same is None:
                upload = self.upload_asset(repo, release["id"], name, path)
                error = upload.stderr.strip()
            elif same["state"] == "uploaded":
                return release

            # A 422 can mean a sibling is currently uploading the same name.
            for delay in (0, 0.2, 0.6, 1):
                if delay:
                    time.sleep(delay)
                release = json.loads(self.gh("api", endpoint).stdout)
                same = self.asset(release, name)
                if same and same["state"] == "uploaded":
                    return release
            if attempt:
                break
            if same is None and ("HTTP 422" in error or "HTTP 502" in error):
                continue
            if not self.empty_starter(same):
                break

            self.clear_starter(repo, same)
            release = json.loads(self.gh("api", endpoint).stdout)
        raise Fail(f"Couldn't confirm release asset {name}: {error or 'asset missing or incomplete'}")

    def clear_starter(self, repo, starter):
        # A failed upload may leave this name occupied. Even a 502 provides
        # no asset ID: a later GET could already be seeing a sibling's upload.
        # Allow an hour since the last update before removing an empty starter.
        endpoint = f"repos/{repo}/releases/assets/{starter['id']}"
        deadline = time.monotonic() + 30
        announced = False
        while True:
            probe = self.gh("api", endpoint, check=False)
            if probe.returncode:
                if "HTTP 404" in probe.stderr:
                    return
                raise Fail(f"Couldn't inspect incomplete {starter['name']}: {probe.stderr.strip()}")
            current = json.loads(probe.stdout)
            if (not self.empty_starter(current) or current["id"] != starter["id"]
                    or current["name"] != starter["name"]):
                return
            try:
                updated = datetime.fromisoformat(current["updated_at"].replace("Z", "+00:00")).timestamp()
            except (KeyError, TypeError, ValueError):
                raise Fail(f"Can't tell when incomplete asset {current['name']} last changed")
            remaining = updated + 3600 - time.time()
            if remaining <= 0:
                break
            wait = deadline - time.monotonic()
            if wait <= 0:
                raise Fail(f"Upload of {current['name']} is still pending. Retry when it completes, "
                           "or an hour after its last update to recover an interrupted upload.")
            if not announced:
                self.say(f"Waiting for an upload of {current['name']} already in progress.")
                announced = True
            time.sleep(min(remaining, wait, 5))
        removed = self.gh("api", endpoint, "--method", "DELETE", check=False)
        if removed.returncode and "HTTP 404" not in removed.stderr:
            raise Fail(f"Couldn't clear incomplete {starter['name']}: {removed.stderr.strip()}")

    def finish_draft(self, repo, draft, name, path):
        """Upload to this exact draft, verify receipt and only then publish it."""
        try:
            release = self.ensure_asset(repo, draft, name, path)
        except Fail as error:
            return str(error)
        if release["draft"] is False:
            return ""
        endpoint = f"repos/{repo}/releases/{draft['id']}"
        edit = self.change_release(endpoint, "PATCH", {"draft": False})
        return edit.stderr.strip() if edit.returncode else ""

    def remove_redundant_draft(self, repo, release_id):
        # Only reached for a draft created here after a different ID won the tag.
        endpoint = f"repos/{repo}/releases/{release_id}"
        loser = self.gh("api", endpoint, check=False)
        if loser.returncode:
            if "HTTP 404" not in loser.stderr:
                self.warn(f"Couldn't inspect redundant draft {release_id}: {loser.stderr.strip()}")
        elif json.loads(loser.stdout)["draft"] is True:
            removed = self.gh("api", endpoint, "--method", "DELETE", check=False)
            if removed.returncode and "HTTP 404" not in removed.stderr:
                self.warn(f"Couldn't remove redundant draft {release_id}: {removed.stderr.strip()}")

    def publish_asset(self, repo, tag, prerelease, report):
        """Create or resume a draft, then verify the asset on the published release."""
        name, path = report["asset"], Path(report["path"])
        digest = "sha256:" + report["sha256"]
        owned = draft = published = None
        for candidate in self.release_for_tag(repo, tag, drafts=True):
            if not candidate["draft"]:
                published = candidate
                break
            same = self.asset(candidate, name)
            # Replacing bytes or changing flags on a shared draft could mutate an
            # already published release if another writer publishes it first.
            if (candidate["prerelease"] == prerelease
                    and all(a["state"] == "uploaded" for a in candidate["assets"] if a is not same)
                    and (same is None or same.get("digest") == digest or self.empty_starter(same))):
                draft = candidate
                break

        if published is None:
            error = ""
            if draft is None:
                body = {"tag_name": tag, "name": tag, "draft": True, "prerelease": prerelease,
                        **self.notes(), **self.target(repo, tag)}
                created = self.change_release(f"repos/{repo}/releases", "POST", body)
                if created.returncode:
                    error = created.stderr.strip()
                else:
                    draft = json.loads(created.stdout)
                    if draft["tag_name"] != tag or draft["draft"] is not True:
                        raise Fail(f"GitHub didn't create the requested draft for {tag}")
                    owned = draft["id"]
            if draft:
                error = self.finish_draft(repo, draft, name, path)
            published = self.published(repo, tag)
            if published is None:
                raise Fail(f"Couldn't publish {tag}: {error or 'published release not found'}")

        published = self.ensure_asset(repo, published, name, path)
        same = self.asset(published, name)

        if owned is not None and owned != published["id"]:
            self.remove_redundant_draft(repo, owned)

        actual = same.get("digest")
        url = release_url(repo, tag)
        if actual == digest:
            if draft and draft["id"] == published["id"]:
                self.say(f"Published {tag}{' as a pre-release' if published['prerelease'] else ''}: {url}")
            else:
                self.say(f"{tag} is already published with this {name}: {url}")
        elif actual:
            self.warn(f"{tag} is already published with a different {name}; it was left as it is. "
                      f"Release a new version to ship this build.")
        else:
            self.say(f"{tag} is already published with a {name} (GitHub can't tell whether it's this build): {url}")
        return {"prerelease": published["prerelease"], "sha256": actual.removeprefix("sha256:") if actual else None,
                "size": same["size"]}

    def run_upload(self, tag, repo, prerelease):
        if not self.gh_cmd and not self.args.dry_run:
            raise Fail("Uploading a release needs the GitHub CLI: install gh (https://cli.github.com) and run "
                       "gh auth login. Or add a release workflow (couchmix init) and push a tag instead.")
        url = release_url(repo, tag)
        with tempfile.TemporaryDirectory(prefix="couchmix-release-") as temp:
            if self.args.dry_run:
                # Nothing is built or written: what's there now is checked.
                try:
                    report = pack.pack(self.project, directory=self.args.pack_dir, output=Path(temp))
                    self.say(f"The game as it is now packs into {report['asset']} ({report['size']:,} bytes).")
                except Fail as error:
                    report = {"asset": None, "path": None, "sha256": None, "size": None}
                    self.plan(f"build and pack the game (it doesn't pack yet: {error})")
                name = report["asset"] or "the asset"
                try:
                    matches = self.release_for_tag(repo, tag, drafts=True) if self.gh_cmd else []
                    existing = next(iter(matches), None)
                except Fail as error:
                    self.say(f"Note: couldn't look up {tag} on {repo} ({error}).")
                    existing = None
                if existing is None:
                    self.plan(f"create a draft {'pre-release' if prerelease else 'release'} {tag} on {repo}")
                if existing is None or existing.get("draft"):
                    self.plan(f"upload {name} and publish {tag}")
                elif name not in {a.get("name") for a in existing.get("assets", [])}:
                    self.plan(f"upload {name} to the published release {tag}")
                else:
                    self.plan(f"leave the published {tag} as it is (it already has {name})")
                return self.result(tag, prerelease, report, url, kept=False)
            if not self.args.no_build:
                self.project.build(profile="release")
            report = pack.pack(self.project, directory=self.args.pack_dir, output=self.args.output or Path(temp))
            name = report["asset"]
            self.say(f"Packed {report['files']} files into {name} ({report['size']:,} bytes).")
            published = self.publish_asset(repo, tag, prerelease, report)
            return {**self.result(tag, prerelease, report, url, kept=bool(self.args.output)), **published}

    @staticmethod
    def result(tag, prerelease, report, url, kept):
        return {"mode": "upload", "url": url, "asset": report["asset"],
                "asset_path": report["path"] if kept else None, "sha256": report["sha256"],
                "size": report["size"]}

    # ── the command ──
    def run(self):
        tag = check_tag(self.args.tag, self.project.name)
        mode = self.mode()
        if mode == "tag":
            if self.workflow.name == "release.yml" and "/" in tag:
                raise Fail(f"{self.workflow} uses shared version tags. Use {tag.split('/')[1]} "
                           f"or pass --upload to publish {tag} directly.")
            if self.workflow.name != "release.yml" and "/" not in tag:
                tag = check_tag(f"{self.project.name}/{tag}", self.project.name)
        repo = self.repository()
        prerelease = self.prerelease(tag)
        if self.args.dry_run:
            self.say(f"Dry run: nothing is tagged, uploaded or changed. Releasing {tag} of {repo} "
                     f"as a {'pre-release' if prerelease else 'release'} ({'pushing the tag' if mode == 'tag' else 'uploading'}):")
        # What's wrong here is said before anything on GitHub changes.
        if mode == "tag":
            self.check_tag_flags(tag)
        self.check_clean()
        if mode == "tag":
            self.check_workflow_committed()
        if mode == "tag" or not self.args.allow_dirty:
            self.check_committed_manifest()
        self.check_metadata()
        self.check_listing(repo)
        outcome = self.run_tag(tag, repo, prerelease) if mode == "tag" else self.run_upload(tag, repo, prerelease)
        report = {"ok": True, "mode": mode, "tag": tag, "prerelease": prerelease, "repo": repo,
                  "asset": None, "asset_path": None, "dry_run": bool(self.args.dry_run),
                  "warnings": self.warnings, **outcome}
        return report
