#!/usr/bin/env python3
"""Stateful GitHub REST release double for CLI tests and the real SDK smoke."""
import hashlib
import json
import os
import sys
import urllib.parse
from pathlib import Path

state_path = Path(os.environ["FAKE_GH_STATE"])
state = json.loads(state_path.read_text())
argv = sys.argv[1:]


def option(name):
    return argv[argv.index(name) + 1] if name in argv else None


body = json.load(sys.stdin) if option("--input") == "-" else None
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(argv + ([body] if body is not None else [])) + "\n")


def done(data=None):
    state_path.write_text(json.dumps(state))
    if data is not None:
        print(json.dumps(data))
    sys.exit(0)


def missing():
    sys.exit("gh: Not Found (HTTP 404)")


def conflict():
    state_path.write_text(json.dumps(state))
    sys.exit("gh: already_exists (HTTP 422)")


def add_release(tag, draft, prerelease, assets):
    release = {"id": max([r["id"] for r in state["releases"]] + [0]) + 1, "tag_name": tag,
               "draft": draft, "prerelease": prerelease, "assets": assets}
    state["releases"].append(release)
    return release


def asset(name, digest, size=123):
    return {"id": 1, "name": name, "digest": digest, "size": size, "state": "uploaded"}


if argv[:2] == ["repo", "edit"]:
    state["topics"].append(option("--add-topic"))
    done()
if argv[0] != "api":
    sys.exit("Unexpected command: " + str(argv))
path = argv[1]
base = "repos/" + state["repo"]
releases = base + "/releases"
method = option("--method") or "GET"
if path == base:
    done({"private": state["private"], "visibility": "private" if state["private"] else "public",
          "topics": state["topics"]})
if path.startswith(base + "/git/ref/tags/"):
    if urllib.parse.unquote(path.rsplit("/", 1)[1]) not in state["remote_tags"]:
        missing()
    done({})
if path.startswith(base + "/commits/"):
    if not state["pushed"]:
        sys.exit("gh: No commit found for SHA (HTTP 422)")
    print(path.rsplit("/", 1)[1])
    sys.exit(0)
if path.startswith(releases + "/tags/"):
    tag = urllib.parse.unquote(path.rsplit("/", 1)[1])
    matches = [r for r in state["releases"] if r["tag_name"] == tag]
    if not matches:
        missing()
    # A losing draft can be returned even when a published release exists.
    done(matches[0])
if path == releases + "?per_page=100":
    assert "--paginate" in argv and option("--jq") == ".[] | @json"
    for release in state["releases"]:
        print(json.dumps(release))
    sys.exit(0)
if path == releases and method == "POST":
    assert body["draft"] is True
    if state.pop("racing_create", False):
        add_release(body["tag_name"], False, False, [asset("moon-race-linux-amd64.tar.gz", "sha256:other")])
        conflict()
    draft = add_release(body["tag_name"], True, body["prerelease"], [])
    if state.get("racing_publish"):
        other = add_release(body["tag_name"], True, True, [asset("moon-race-linux-amd64.tar.gz", "sha256:other")])
        state["winning_id"] = other["id"]
    done(draft)
if path.startswith("https://uploads.github.com/" + releases + "/"):
    url = urllib.parse.urlparse(path)
    release_id = int(url.path.split("/")[-2])
    assert url.path.endswith("/assets") and method == "POST"
    name, = urllib.parse.parse_qs(url.query)["name"]
    rel = next(r for r in state["releases"] if r["id"] == release_id)
    data = Path(option("--input")).read_bytes()
    assert "Content-Length: " + str(len(data)) in argv
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    race = state.pop("racing_upload", None)
    if race:
        rel["assets"].append(asset(name, digest if race == "same" else "sha256:" + "d" * 64,
                                   len(data) + (race != "same")))
        conflict()
    if any(a["name"] == name for a in rel["assets"]):
        conflict()
    failed_at = state.pop("failed_upload_with_starter", None)
    if failed_at:
        rel["assets"].append({"id": 995, "name": name, "state": "starter", "size": 0,
                              "digest": None, "updated_at": failed_at})
        state_path.write_text(json.dumps(state))
        sys.exit("gh: upstream error (HTTP 502)")
    if state.pop("conflict_then_absent", False):
        conflict()
    if state.pop("drop_successful_upload", False):
        done(asset(name, digest, len(data)))
    rel["assets"].append(asset(name, digest, len(data)))
    done(rel["assets"][-1])
if path.startswith(releases + "/assets/"):
    ident = int(path.rsplit("/", 1)[1])
    for rel in state["releases"]:
        found = next((a for a in rel["assets"] if a["id"] == ident), None)
        if found:
            if method == "GET":
                if state.pop("complete_before_cleanup", False):
                    found.update(state="uploaded", size=456, digest="sha256:" + "d" * 64)
                done(found)
            if method == "DELETE":
                assert found["state"] == "starter" and found["size"] == 0
                rel["assets"].remove(found)
                done()
    missing()
if path.startswith(releases + "/"):
    release_id = int(path.rsplit("/", 1)[1])
    rel = next((r for r in state["releases"] if r["id"] == release_id), None)
    if rel is None:
        missing()
    if method == "GET":
        done(rel)
    if method == "PATCH":
        assert body == {"draft": False}, "A published flag or notes could be changed"
        if state.pop("racing_publish", False):
            winner = next((r for r in state["releases"] if r["id"] == state.get("winning_id")), None)
            if winner is None:
                winner = add_release(rel["tag_name"], True, True, [asset("moon-race-linux-amd64.tar.gz", "sha256:other")])
            winner["draft"] = False
        if any(r is not rel and not r["draft"] and r["tag_name"] == rel["tag_name"] for r in state["releases"]):
            conflict()
        rel.update(body)
        done(rel)
    if method == "DELETE":
        assert rel["draft"]
        state["releases"].remove(rel)
        done()
sys.exit("unexpected gh api: " + str(argv))
