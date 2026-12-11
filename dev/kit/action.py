"""couchmix github-action: the entry point of the couchmix/release-action
GitHub Action, a Docker action that runs ghcr.io/couchmix/sdk:v1.

GitHub passes the action's inputs as INPUT_<NAME> environment variables
(dir, arch, asset-name, tag, prerelease, generate-notes, token) and reads its
outputs (tag, prerelease, url, asset, sha256) from $GITHUB_OUTPUT. Each
input becomes a couchmix release --upload flag: the game is checked as the
console does, packed, and published on the tag's GitHub Release."""
import os
import re

from cli_common import Fail

INPUTS = ("dir", "arch", "asset-name", "tag", "prerelease", "generate-notes", "token")
OUTPUTS = ("tag", "prerelease", "url", "asset", "sha256")


def read_input(env, name):
    """An input's value, stripped. A Docker action keeps the input's
    hyphens in the variable's name (INPUT_ASSET-NAME); a shell can't set
    that, so INPUT_ASSET_NAME is read too."""
    upper = name.upper()
    value = env.get(f"INPUT_{upper}")
    if value is None:
        value = env.get(f"INPUT_{upper.replace('-', '_')}", "")
    return value.strip()


def repository_slug(repository):
    name = (repository or "").rsplit("/", 1)[-1].lower()
    return re.sub(r"[^a-z0-9._-]+", "-", name).strip("-.") or "game"


def release_argv(env, arch=None):
    """Translate the Docker action inputs into release arguments."""
    arch = (arch or read_input(env, "arch") or "auto").lower()
    if arch not in ("auto", "amd64", "arm64", "web"):
        raise Fail(f"arch must be auto, arm64, amd64 or web, got {arch!r}")
    tag = read_input(env, "tag")
    if not tag:
        ref, kind = env.get("GITHUB_REF_NAME", ""), env.get("GITHUB_REF_TYPE", "")
        if kind != "tag":
            what = f"'{ref}', not a tag" if ref else "no tag"
            raise Fail(f"This run is for {what}. Release on a tag push (on: push: tags: ['v*']), or pass tag.")
        tag = ref
    from kit import publish
    publish.check_tag(tag)
    asset = read_input(env, "asset-name")
    # name=value, so a value that starts with a dash is never read as a flag.
    argv = [tag, "--upload", "--no-build", f"--dir={read_input(env, 'dir') or '.'}", f"--arch={arch}",
            "--allow-dirty", "--yes", "--json"]
    if asset:
        argv.append(f"--asset-name={asset}")
    prerelease = read_input(env, "prerelease").lower() or "auto"
    if prerelease not in ("auto", "true", "false"):
        raise Fail(f"prerelease must be auto, true or false, not '{prerelease}'.")
    if prerelease != "auto":
        argv.append("--prerelease" if prerelease == "true" else "--no-prerelease")
    notes = read_input(env, "generate-notes").lower() or "true"
    if notes not in ("true", "false"):
        raise Fail(f"generate-notes must be true or false, not '{notes}'.")
    if notes == "false":
        argv.append("--no-generate-notes")
    return argv


def credentials(env):
    """gh's token and repository, from the inputs and the run."""
    token = read_input(env, "token")
    if token:
        env["GH_TOKEN"] = token
    if env.get("GITHUB_REPOSITORY") and not env.get("GH_REPO"):
        env["GH_REPO"] = env["GITHUB_REPOSITORY"]


def write_outputs(report, env):
    values = {"tag": report.get("tag") or "", "prerelease": "true" if report.get("prerelease") else "false",
              "url": report.get("url") or "", "asset": report.get("asset") or "",
              "sha256": report.get("sha256") or ""}
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise Fail(f"The {key} output can't hold a line break")
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.writelines(f"{key}={values[key]}\n" for key in OUTPUTS)
    if env.get("GITHUB_STEP_SUMMARY"):
        kind = "pre-release" if report.get("prerelease") else "release"
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(f"Published {kind} **{values['tag']}** with `{values['asset']}`: {values['url']}\n")
    return values
