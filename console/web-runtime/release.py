#!/usr/bin/env python3
"""Inspect a tested web runtime build, or publish it after its pins land."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / "devkit")]
from distribution import _gh, _release, _sha, _verified_assets
from runner import web_runtime_pins as pins

ARCHES = ("amd64", "arm64")


def collect(run, folder):
    record = json.loads(_gh("api", f"repos/{pins.REPO}/actions/runs/{run}"))
    if (record["path"] != ".github/workflows/web-runtime.yml" or record["conclusion"] != "success"
            or record["event"] != "workflow_dispatch" or record["head_branch"] != "main"
            or record["head_repository"]["full_name"] != pins.REPO):
        raise ValueError("expected a successful web runtime build on main")
    _gh("run", "download", str(run), "-R", pins.REPO, "--pattern", "web-runtime-*", "--dir", str(folder))
    files = {arch: folder / f"web-runtime-{arch}" / f"couchmix-web-runtime-{arch}.tar.zst" for arch in ARCHES}
    if {p for p in folder.rglob("*") if p.is_file()} != set(files.values()):
        raise ValueError("incomplete or unexpected assets in candidate")
    return record["head_sha"], files


def inspect(path):
    # Never extract the downloaded artifact, even when inspecting a candidate.
    size = 0
    version = None
    with tempfile.TemporaryFile() as tmp:
        subprocess.run(["zstd", "-dc", path], check=True, stdout=tmp)
        tmp.seek(0)
        with tarfile.open(fileobj=tmp, mode="r:") as archive:
            for entry in archive:
                if not entry.isfile():
                    raise ValueError(f"not a regular file in {path.name}: {entry.name}")
                size += entry.size
                if entry.name == "version":
                    version = archive.extractfile(entry).read(128).decode("ascii").strip()
    if not version:
        raise ValueError("missing Electron version")
    return version, {"asset": path.name, "sha256": _sha(path), "size": path.stat().st_size, "unpacked_size": size}


def publish(sha, files, version, assets):
    if version != pins.ELECTRON_VERSION or assets != pins.ASSETS:
        raise ValueError("runtime differs from the OS pins")
    if not re.fullmatch(r"web-runtime-v[1-9][0-9]*", pins.RELEASE):
        raise ValueError("expected web-runtime-vN tag")
    hashes = {a["asset"]: "sha256:" + a["sha256"] for a in assets.values()}
    notes = f"Couchmix web runtime for {pins.OS_ABI}, Electron {version}.\n\nBuild commit: {sha}"
    release = _release(pins.REPO, pins.RELEASE)
    if release is None:
        _gh("release", "create", pins.RELEASE, "-R", pins.REPO, "--draft", "--target", sha,
            "--title", pins.RELEASE, "--notes", notes)
        release = _release(pins.REPO, pins.RELEASE)
    if release["tagName"] != pins.RELEASE or release["body"].strip() != notes:
        raise ValueError("tag already belongs to another build")
    have = _verified_assets(pins.REPO, release, hashes, recover=release["isDraft"])
    if have != hashes.keys():
        if not release["isDraft"]:
            raise ValueError("published runtime is incomplete")
        _gh("release", "upload", pins.RELEASE, "-R", pins.REPO, *(str(p) for p in files.values() if p.name not in have))
    if _verified_assets(pins.REPO, _release(pins.REPO, pins.RELEASE), hashes) != hashes.keys():
        raise ValueError("uploaded assets failed verification")
    if release["isDraft"]:
        _gh("release", "edit", pins.RELEASE, "-R", pins.REPO, "--draft=false", "--latest=false")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        sha, files = collect(args.run, Path(tmp))
        versions, assets = set(), {}
        for arch, path in files.items():
            version, assets[arch] = inspect(path)
            versions.add(version)
        if len(versions) != 1:
            sys.exit("different Electron versions in the two builds")
        print(f"ELECTRON_VERSION = {version!r}\nASSETS = " + json.dumps(assets, indent=4))
        if args.publish:
            publish(sha, files, version, assets)
