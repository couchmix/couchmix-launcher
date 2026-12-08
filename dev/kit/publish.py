"""Publish a game release on GitHub: push a version tag for the release
workflow, or pack and upload the build with the GitHub CLI (gh)."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import quote

from cli_common import Fail

TOPIC = "couchmix-game"
WORKFLOW_DIR = Path(".github") / "workflows"
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
REMOTE_RE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|ssh://git@github\.com(?::\d+)?/|git@github\.com:)"
    r"(?P<repo>[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


def in_actions():
    return os.environ.get("GITHUB_ACTIONS") == "true"


def check_tag(tag):
    """A version tag git and GitHub accept: v and the version, as v0.1.0 or
    v0.2.0-beta.1."""
    if (not isinstance(tag, str) or not tag.startswith("v") or len(tag) < 2 or len(tag) > 128
            or not tag.isprintable() or any(c.isspace() for c in tag)
            or any(c in tag for c in "~^:?*[\\/") or ".." in tag or "@{" in tag
            or tag.endswith((".", ".lock"))):
        raise Fail(f"Invalid release tag {tag!r}: use v and the version, like v0.1.0 or v0.2.0-beta.1")
    return tag


def is_prerelease(tag):
    return "-" in tag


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

    def __init__(self, args, project, *, pack, manifest, git=None, gh=None, stream=None):
        self.args = args
        self.project = project
        self.pack = pack  # pack(directory, output, name) -> the pack report
        self.manifest = manifest  # runner.manifest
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
        result = subprocess.run([self.git_cmd, "-C", str(self.project.root), *args], stdin=subprocess.DEVNULL,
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
        root = self.git_root() or self.project.root
        return "tag" if (root / WORKFLOW_DIR / "release.yml").is_file() else "upload"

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
        root = self.git_root() or self.project.root
        if not (root / "couchmix.json").is_file():
            self.warn("There's no couchmix.json at the top of the repository, so the TV's store shows the "
                      "repository name and no description. Run couchmix init to add one.")
        if not any((root / name).is_file() for name in ("cover.png", "cover.jpg", "cover.jpeg")):
            self.warn("There's no cover.png or cover.jpg at the top of the repository, so the TV shows a "
                      "generated cover.")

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
            from kit import pack as packing
            files, _ = packing.select(self.project, self.args.pack_dir)
            packing.validate(files, self.project.title, self.manifest)
            self.say("The game checks out locally.")
        except (Fail, OSError, ValueError) as error:
            first = str(error).strip().splitlines()[0] if str(error).strip() else "no details"
            self.say(f"Note: didn't check a local build ({first}). The release workflow builds and checks it.")

    def check_tag_flags(self, tag):
        """What only an upload from here can do: the release workflow writes
        the release, and marks a tag with a dash as a pre-release."""
        only_upload = [flag for flag, given in (
            ("--notes", self.args.notes is not None), ("--notes-file", self.args.notes_file is not None),
            ("--no-generate-notes", not self.args.generate_notes), ("--asset-name", self.args.asset_name),
            ("-o", self.args.output)) if given]
        if only_upload:
            raise Fail(f"{', '.join(only_upload)} only works with --upload: here, pushing {tag} has the "
                       f"release workflow make the release. Pass --upload to make it from here instead.")
        if self.args.prerelease is not None and self.args.prerelease != is_prerelease(tag):
            want = (f"a tag with a dash, like {tag}-beta.1," if self.args.prerelease
                    else f"a tag without a dash, like {tag.split('-', 1)[0]},")
            raise Fail(f"The release workflow makes {tag} a {'pre-release' if is_prerelease(tag) else 'release'}. "
                       f"Use {want} or pass --upload to choose from here.")

    def check_workflow_committed(self):
        """GitHub runs the workflow as it is in the tagged commit."""
        path = (WORKFLOW_DIR / "release.yml").as_posix()
        if self.git("cat-file", "-e", f"HEAD:{path}", check=False).returncode:
            raise Fail(f"{path} isn't committed, so pushing a tag wouldn't run it. Commit it first "
                       f"(or pass --upload to release from here).")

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
    def view(self, repo, tag):
        result = self.gh("release", "view", tag, "-R", repo, "--json", "tagName,isDraft,isPrerelease,assets",
                         check=False)
        if result.returncode:
            text = result.stderr.lower()
            if "release not found" in text or "http 404" in text or "not found" in text:
                return None
            raise Fail(f"gh release view failed: {result.stderr.strip() or result.returncode}")
        return json.loads(result.stdout)

    def target(self, repo, tag):
        """How gh release create finds the tagged commit."""
        env = os.environ
        if in_actions() and env.get("GITHUB_REF_TYPE") == "tag" and env.get("GITHUB_REF_NAME") == tag:
            return ["--verify-tag"]  # this run is for the pushed tag
        remote = self.gh("api", f"repos/{repo}/git/ref/tags/{quote(tag, safe='')}", check=False)
        if remote.returncode == 0:
            return ["--verify-tag"]
        if in_actions() and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", "")):
            return ["--target", env["GITHUB_SHA"]]  # a new tag on the commit this run checked out
        if self.git_root() is None:
            self.say(f"Note: this isn't a git repository, so GitHub tags the default branch's latest commit as {tag}.")
            return []
        sha = self.git("rev-parse", "HEAD").stdout.strip()
        found = self.gh("api", f"repos/{repo}/commits/{sha}", "--jq", ".sha", check=False)
        if found.returncode or found.stdout.strip() != sha:
            raise Fail(f"Your latest commit ({sha[:12]}) isn't on GitHub yet: git push first, then release.")
        return ["--target", sha]

    def notes(self):
        if self.args.notes is not None:
            return ["--notes", self.args.notes]
        if self.args.notes_file is not None:
            return ["--notes-file", self.args.notes_file]
        if self.args.generate_notes:
            return ["--generate-notes"]
        return ["--notes", ""]

    def run_upload(self, tag, repo, prerelease):
        if not self.gh_cmd and not self.args.dry_run:
            raise Fail("Uploading a release needs the GitHub CLI: install gh (https://cli.github.com) and run "
                       "gh auth login. Or add a release workflow (couchmix init) and push a tag instead.")
        name = self.args.asset_name
        url = release_url(repo, tag)
        with tempfile.TemporaryDirectory(prefix="couchmix-release-") as temp:
            if self.args.dry_run:
                # Nothing is built or written: what's there now is checked.
                try:
                    report = self.pack(self.args.pack_dir, Path(temp), name)
                    self.say(f"The game as it is now packs into {report['asset']} ({report['size']:,} bytes).")
                    for warning in report.get("warnings", []):
                        self.warn(warning)
                except Fail as error:
                    report = {"asset": name, "path": None, "sha256": None, "size": None}
                    self.plan(f"build and pack the game (it doesn't pack yet: {error})")
                name = report["asset"] or "the asset"
                try:
                    existing = self.view(repo, tag) if self.gh_cmd else None
                except Fail as error:
                    self.say(f"Note: couldn't look up {tag} on {repo} ({error}).")
                    existing = None
                if existing is None:
                    self.plan(f"create a draft {'pre-release' if prerelease else 'release'} {tag} on {repo}")
                if existing is None or existing.get("isDraft"):
                    self.plan(f"upload {name} and publish {tag}")
                elif name not in {a.get("name") for a in existing.get("assets", [])}:
                    self.plan(f"upload {name} to the published release {tag}")
                else:
                    self.plan(f"leave the published {tag} as it is (it already has {name})")
                return self.result(tag, prerelease, report, url, kept=False)
            if not self.args.no_build:
                self.project.build(profile="release")
            report = self.pack(self.args.pack_dir, self.args.output or Path(temp), name)
            name = report["asset"]
            for warning in report.get("warnings", []):
                self.warn(warning)
            # gh names an asset after its file: -o can name the kept copy anything.
            upload = Path(report["path"])
            if upload.name != name:
                upload = Path(temp) / name
                shutil.copyfile(report["path"], upload)
            self.say(f"Packed {report['files']} files into {name} ({report['size']:,} bytes).")
            existing = self.view(repo, tag)
            if existing is None:
                self.gh("release", "create", tag, "-R", repo, "--draft", "--title", tag,
                        *(["--prerelease"] if prerelease else []), *self.notes(), *self.target(repo, tag))
                existing = self.view(repo, tag)
                if existing is None:
                    raise Fail(f"GitHub didn't keep the draft release {tag}; try again")
            published = {}
            if existing.get("isDraft"):
                self.gh("release", "upload", tag, str(upload), "-R", repo, "--clobber")
                self.gh("release", "edit", tag, "-R", repo, "--draft=false",
                        f"--prerelease={'true' if prerelease else 'false'}")
                self.say(f"Published {tag}{' as a pre-release' if prerelease else ''}: {url}")
            else:
                # A published release keeps its own pre-release flag.
                published["prerelease"] = bool(existing.get("isPrerelease"))
                same = next((a for a in existing.get("assets", []) if a.get("name") == name), None)
                if same is None:
                    self.gh("release", "upload", tag, str(upload), "-R", repo)
                    self.say(f"Added {name} to the published release {tag}: {url}")
                elif (digest := same.get("digest") or self.digest(repo, tag, name)) is None:
                    published["sha256"] = None
                    self.say(f"{tag} is already published with a {name}, so it was left as it is "
                             f"(this gh can't tell whether it's this build): {url}")
                elif digest == "sha256:" + report["sha256"]:
                    self.say(f"{tag} is already published with this {name}: {url}")
                else:
                    # A published asset may already be on consoles. Its bytes are
                    # never swapped under the same tag; a new build is a new version.
                    published["sha256"] = digest.removeprefix("sha256:")
                    self.warn(f"{tag} is already published with a different {name}; it was left as it is. "
                              f"Release a new version to ship this build.")
            return {**self.result(tag, prerelease, report, url, kept=bool(self.args.output)), **published}

    def digest(self, repo, tag, name):
        """The published asset's sha256:..., from the API when gh release view
        is too old to say (gh before 2.67), or None."""
        result = self.gh("api", f"repos/{repo}/releases/tags/{quote(tag, safe='')}", check=False)
        try:
            assets = json.loads(result.stdout).get("assets") if result.returncode == 0 else None
        except (ValueError, AttributeError):
            return None
        same = next((a for a in assets or [] if isinstance(a, dict) and a.get("name") == name), None)
        digest = same.get("digest") if same else None
        return digest if isinstance(digest, str) and digest.startswith("sha256:") else None

    @staticmethod
    def result(tag, prerelease, report, url, kept):
        return {"mode": "upload", "url": url, "asset": report["asset"],
                "asset_path": report["path"] if kept else None, "sha256": report["sha256"],
                "size": report["size"]}

    # ── the command ──
    def run(self):
        tag = check_tag(self.args.tag)
        repo = self.repository()
        prerelease = self.prerelease(tag)
        mode = self.mode()
        if self.args.dry_run:
            self.say(f"Dry run: nothing is tagged, uploaded or changed. Releasing {tag} of {repo} "
                     f"as a {'pre-release' if prerelease else 'release'} ({'pushing the tag' if mode == 'tag' else 'uploading'}):")
        # What's wrong here is said before anything on GitHub changes.
        if mode == "tag":
            self.check_tag_flags(tag)
        self.check_clean()
        if mode == "tag":
            self.check_workflow_committed()
        self.check_metadata()
        self.check_listing(repo)
        outcome = self.run_tag(tag, repo, prerelease) if mode == "tag" else self.run_upload(tag, repo, prerelease)
        report = {"ok": True, "mode": mode, "tag": tag, "prerelease": prerelease, "repo": repo,
                  "asset": None, "asset_path": None, "dry_run": bool(self.args.dry_run),
                  "warnings": self.warnings, **outcome}
        return report
