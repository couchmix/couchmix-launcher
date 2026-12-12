"""Validate catalog submissions or build a v1 snapshot from reviewed approvals."""

import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from library import catalog
from library.registry import github_id
from library.release_assets import RELEASE_PAGE, assets_by_arch
from runner import manifest


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Source:
    """Only send credentials to api.github.com. Never follow upstream links."""
    def __init__(self):
        self.open = build_opener(NoRedirect()).open

    def read(self, path, *, payload=None, limit=2 << 20, raw=False):
        headers = {"User-Agent": "Couchmix-Catalog"}
        host = "https://raw.githubusercontent.com" if raw else "https://api.github.com"
        if not raw and os.environ.get("GH_TOKEN"):
            headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
        if payload:
            headers["Content-Type"] = "application/json"
        request = Request(host + path, data=payload, headers=headers)
        with self.open(request, timeout=15) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Response too large")
        return data

    def query(self, query, **variables):
        body = json.dumps({"query": query, "variables": variables}).encode()
        result = catalog.load_json(self.read("/graphql", payload=body))
        if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
            raise ValueError("Incomplete GitHub response")
        return result["data"]

    def repository(self, repo):
        owner, name = repo.split("/")
        node = self.query(catalog.CATALOG_QUERY, owner=owner, repo=name).get("repository")
        if not isinstance(node, dict):
            raise ValueError("Repository unavailable")
        try:
            identity = catalog.repo_identity(node)
        except ValueError:
            rest = catalog.load_json(self.read("/repos/" + repo))
            if (not isinstance(rest, dict) or not isinstance(rest.get("full_name"), str)
                    or rest["full_name"].lower() != repo or rest.get("private") is not False
                    or not catalog.numeric_id(rest.get("id")) or not isinstance(rest.get("owner"), dict)
                    or not catalog.numeric_id(rest["owner"].get("id"))):
                raise ValueError("Repository changed during lookup")
            identity = {"repo_id": rest["id"], "owner_id": rest["owner"]["id"]}
        return node, identity

    def sponsor(self, login):
        return catalog.sponsor_url(self.query(catalog.SPONSOR_QUERY, login=login).get("repositoryOwner"))

    def games(self, repo, ref):
        return manifest.games(self.read(f"/{repo}/{ref}/couchmix.json", raw=True, limit=manifest.MANIFEST_MAX))

    def releases(self, repo):
        path = f"/repos/{repo}/releases"
        page = catalog.load_json(self.read(f"{path}?per_page={RELEASE_PAGE}", limit=8 << 20))
        if not isinstance(page, list) or any(not isinstance(r, dict) for r in page):
            raise ValueError("Malformed release page")
        if len(page) >= RELEASE_PAGE and all(r.get("prerelease") for r in page if not r.get("draft")):
            try:
                page.append(catalog.load_json(self.read(path + "/latest")))
            except HTTPError as exc:
                if exc.code != 404:
                    raise
        return page

    def has_cover(self, repo, ref, entry):
        from urllib.parse import quote
        path = entry.get("path", ".")
        folder = "" if path == "." else quote(path) + "/"
        for cover in manifest.COVERS:
            req = Request(f"https://raw.githubusercontent.com/{repo}/{ref}/{folder}{cover}", method="HEAD",
                          headers={"User-Agent": "Couchmix-Catalog"})
            try:
                with self.open(req, timeout=8):
                    return True
            except (OSError, HTTPException):
                pass
        return False


def approvals(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing or unsafe approvals directory")
    rows = {}
    ids = set()
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Only regular files are allowed in repos/")
        if path.name == ".gitkeep" and path.stat().st_size == 0:
            continue
        if path.stat().st_size > manifest.MANIFEST_MAX:
            raise ValueError("Approval exceeds 64 KiB")
        row = catalog.validate_approval(catalog.load_json(path.read_bytes()))
        name = row["repo"]
        if path.name != catalog.approval_filename(name) or row["repo_id"] in ids or name in rows:
            raise ValueError(f"Incorrect filename or duplicate approval for {name}")
        ids.add(row["repo_id"])
        rows[name] = row
    return rows


def report(message, **values):
    # JSON escapes newlines, including untrusted GitHub content. No workflow commands.
    print(json.dumps({"message": message, **values}, sort_keys=True), file=sys.stderr)


def inspect(source, row, *, review=False):
    repo = row["repo"]
    node, identity = source.repository(repo)
    if (not isinstance(node.get("nameWithOwner"), str) or node["nameWithOwner"].lower() != repo
            or node.get("visibility") != "PUBLIC" or node.get("isArchived") is not False
            or type(node.get("isFork")) is not bool or any(identity[k] != row[k] for k in ("repo_id", "owner_id"))):
        raise ValueError("Repository renamed, transferred, replaced, archived or private")
    branch = node.get("defaultBranchRef")
    target = branch.get("target") if isinstance(branch, dict) else None
    ref = target.get("oid") if isinstance(target, dict) else None
    if not isinstance(ref, str) or not catalog.SHA.fullmatch(ref):
        raise ValueError("Missing default branch commit")
    entries = source.games(repo, ref)
    releases = source.releases(repo) if review else []
    games = {}
    for slug, flags in row["games"].items():
        if slug not in entries:
            if review:
                raise ValueError(f"Missing game {slug}")
            report("Missing game", repo=repo, slug=slug)
            continue
        entry = entries[slug]
        try:
            game = {**catalog.metadata(slug, entry), **flags}
        except ValueError as exc:
            if review:
                raise
            report("Invalid game metadata", repo=repo, slug=slug, reason=str(exc))
            continue
        if review:
            evidence = {r["tag_name"]: sorted(assets) for r in releases
                        if (assets := assets_by_arch(r, github_id(repo, slug), allow_prerelease=True))}
            if not evidence:
                raise ValueError(f"No compatible published release for {slug}")
            report("Review origin and attribution", project="https://github.com/" + repo, slug=slug,
                   title=game["title"], fork=node["isFork"], releases=evidence,
                   support=flags.get("support", False), cover=source.has_cover(repo, ref, entry))
        games[slug] = game
    if not games:
        return None
    result = {"repo": repo, **identity, "ref": ref, "games": games}
    if any(game.get("support") for game in games.values()):
        try:
            funding = catalog.funding_for(node, source.sponsor)
        except (OSError, HTTPException, ValueError):
            funding = None
            report("Funding lookup failed", repo=repo)
        if funding:
            result["funding"] = funding
        if review:
            report("Funding", repo=repo, candidates=node.get("fundingLinks"), selected=funding)
    return result


def review_changes(source, rows, base):
    """A takedown must remain possible after the upstream disappears."""
    for repo in sorted(base.keys() | rows.keys()):
        row, before = rows.get(repo), base.get(repo)
        if row == before:
            continue
        report("Change", repo=repo, before=before, after=row)
        if row is None:
            continue
        added = row["games"]
        if before and all(row[k] == before[k] for k in ("repo_id", "owner_id")):
            added = {s: f for s, f in added.items()
                     if s not in before["games"] or (f and f != before["games"][s])}
        if added:
            inspect(source, {**row, "games": added}, review=True)


def build(source, rows, *, clock=time.time):
    repos = []
    for name, row in sorted(rows.items()):
        try:
            result = inspect(source, row)
        except (ValueError, OSError, HTTPException, manifest.Refused, KeyError, TypeError, AttributeError) as exc:
            report("Excluded", repo=name, reason=str(exc))
            continue
        if result:
            repos.append(result)
    now = int(clock())
    document = {"version": 1, "generated_at": now, "repos": repos}
    raw = (json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()
    catalog.read_snapshot(raw, now)
    report("Generated", approved=len(rows), published=len(repos), games=sum(len(r["games"]) for r in repos))
    return raw


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repos", type=Path, help="Directory of reviewed repository JSON files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--review-against", type=Path, help="Compare with the base branch repos/ and validate changes live")
    mode.add_argument("--output", type=Path, help="Generate a snapshot here instead of validating offline")
    args = parser.parse_args()
    rows = approvals(args.repos)
    if args.review_against:
        review_changes(Source(), rows, approvals(args.review_against))
    elif args.output:
        args.output.write_bytes(build(Source(), rows))
    else:
        report("Valid approvals", repositories=len(rows))


if __name__ == "__main__":
    main()
