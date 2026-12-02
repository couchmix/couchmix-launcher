#!/usr/bin/env python3
"""Build the versioned development kit or publish a verified, complete kit from CI."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile
from kit_source import DEFAULT_REPOSITORY as REPO, installer_bytes, repository_name

DEV = Path(__file__).resolve().parent
IMAGE = "ghcr.io/couchmix/dev-console"
INDEX = {"application/vnd.oci.image.index.v1+json",
         "application/vnd.docker.distribution.manifest.list.v2+json"}
MANIFEST = {"application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json"}


def version(tag):
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?", tag):
        raise ValueError("a versioned release tag is required (for example v0.1.0)")
    return tag[1:]


def archive_name(tag):
    return f"couchmix-1-sysroot-{version(tag)}.tar.zst"


def sysroot_pin(tag, repository=REPO):
    pin = json.loads((DEV / "sdk/sysroot.json").read_bytes())
    pin.update(version=version(tag), url=f"https://github.com/{repository_name(repository)}/releases/download/{tag}/{archive_name(tag)}")
    return pin


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_pin(tag, raw, read_config):
    tag_name = version(tag)
    image = f"{IMAGE}:{tag_name}"
    index = json.loads(raw)
    if index.get("schemaVersion") != 2 or index.get("mediaType") not in INDEX:
        raise ValueError(f"{image} needs a multi-architecture image index")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    pinned = f"{IMAGE}@{digest}"
    platforms = {}
    for entry in index["manifests"]:
        platform = entry.get("platform", {})
        arch = platform.get("architecture")
        if platform.get("os") != "linux" or arch not in ("amd64", "arm64"):
            continue  # e.g. build attestations
        child = entry.get("digest", "")
        if (entry.get("mediaType") not in MANIFEST or not re.fullmatch(r"sha256:[a-f0-9]{64}", child)
                or arch in platforms):
            raise ValueError(f"{image} has an invalid or ambiguous linux/{arch} descriptor")
        config = json.loads(read_config(entry))
        if (config.get("os"), config.get("architecture")) != ("linux", arch):
            raise ValueError(f"{image} config disagrees with its linux/{arch} descriptor")
        platforms[arch] = child
    if set(platforms) != {"amd64", "arm64"}:
        raise ValueError(f"{image} needs both linux/amd64 and linux/arm64 images")
    return {"tag": tag_name, "image": image, "digest": digest, "reference": pinned,
            "platforms": {"linux/" + arch: child for arch, child in sorted(platforms.items())}}


def resolve_image(tag):
    image = f"{IMAGE}:{version(tag)}"

    def inspect(ref, *options):
        return subprocess.check_output(["skopeo", "inspect", "--raw", *options, "docker://" + ref], timeout=90)

    raw = inspect(image)
    pin = image_pin(tag, raw, lambda entry: inspect(f"{IMAGE}@{entry['digest']}", "--config"))
    if inspect(pin["reference"]) != raw:
        raise ValueError(f"{image} index cannot be verified by digest")
    return pin


def local_image(tag, layout):
    """Pin a candidate from the same OCI layout that the tag workflow publishes."""
    def blob(descriptor):
        digest = descriptor.get("digest", "")
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError("invalid OCI descriptor digest")
        path = layout / "blobs/sha256" / digest.split(":")[1]
        data = path.read_bytes()
        if len(data) != descriptor["size"] or hashlib.sha256(data).hexdigest() != path.name:
            raise ValueError(f"OCI blob differs from its descriptor: {path.name}")
        return data

    entries = json.loads((layout / "index.json").read_bytes())["manifests"]
    if len(entries) != 1 or entries[0]["mediaType"] not in INDEX:
        raise ValueError("expected one multi-architecture console index in the OCI layout")
    return image_pin(tag, blob(entries[0]), lambda entry: blob(json.loads(blob(entry))["config"]))


def build(tag, archive, dist, image=None, repository=REPO):
    pin = sysroot_pin(tag, repository)
    digest = sha256(archive)
    if digest != pin["sha256"]:
        raise ValueError("generated sysroot differs from the verified SDK pin")
    dist.mkdir(parents=True, exist_ok=True)
    name = archive_name(tag)
    dst = dist / name
    if archive.resolve() != dst.resolve():
        shutil.copyfile(archive, dst)
    dst.with_name(name + ".sha256").write_bytes(f"{digest}  {name}\n".encode("ascii"))
    cmd = [sys.executable, DEV / "build-zipapp.py", "--sysroot-pin", json.dumps(pin, sort_keys=True)]
    if image:
        cmd.extend(["--image-pin", json.dumps(image, sort_keys=True)])
    subprocess.run([*cmd, "-o", dist / "couchmix.pyz"], check=True)
    subprocess.run([sys.executable, DEV / "render-installers.py", "--tag", tag, "--dist-dir", dist,
                    "--repository", repository], check=True)


def publish(tag, dist, repository=REPO):
    from distribution import _gh, _release, _verified_assets
    repository_name(repository)
    if _gh("api", f"repos/{repository}", "--jq", ".visibility") != "public":
        raise ValueError(f"{repository} must be public for anonymous installer and sysroot downloads")
    image = resolve_image(tag)
    archive = archive_name(tag)
    names = {archive, archive + ".sha256", "install.sh", "install.ps1", "couchmix.pyz"}
    if set(path.name for path in dist.iterdir()) != names:
        raise ValueError("release artifact set is incomplete or contains unexpected files")
    hashes = {name: sha256(dist / name) for name in sorted(names)}
    pin = sysroot_pin(tag, repository)
    if (hashes[archive] != pin["sha256"]
            or (dist / (archive + ".sha256")).read_bytes() != f"{pin['sha256']}  {archive}\n".encode("ascii")):
        raise ValueError("release sysroot differs from its pin")
    with zipfile.ZipFile(dist / "couchmix.pyz") as app:
        expected = {"sysroot.json": pin, "dev-console.json": image,
                    "zig.json": json.loads((DEV / "sdk/zig.json").read_bytes())}
        for name, metadata in expected.items():
            resource = "sdk/" + name
            if resource not in app.namelist() or json.loads(app.read(resource)) != metadata:
                raise ValueError(f"CLI is missing the matching {name} pin")
    for name in ("install.sh", "install.ps1"):
        if (dist / name).read_bytes() != installer_bytes(name, tag, hashes["couchmix.pyz"], repository):
            raise ValueError(f"{name} does not install the verified CLI")
    identity = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    notes = f"Couchmix development kit {tag}\n\nConsole image: {image['reference']}\n\nKit SHA-256: {identity}"
    # The source repository already has the triggering git tag. A dedicated
    # artifacts repository gets its release tag on its own default branch.
    verify_tag = ["--verify-tag"] if repository.lower() == REPO.lower() else []
    release = _release(repository, tag)
    if release is None:
        flags = ["--prerelease"] if "-" in tag else []
        _gh("release", "create", tag, "-R", repository, *verify_tag, "--draft", "--title", tag, "--notes", notes, *flags)
        release = _release(repository, tag)

    def verified(record, recover=False):
        if not record or record["tagName"] != tag or record["body"].strip() != notes:
            raise ValueError(f"{tag} is absent or belongs to a different release")
        return _verified_assets(repository, record, {name: "sha256:" + digest for name, digest in hashes.items()},
                                recover=recover)

    missing = names - verified(release, recover=True)
    if not release["isDraft"]:
        if missing:
            raise ValueError("published release is incomplete")
        return
    if missing:
        _gh("release", "upload", tag, "-R", repository, *(str(dist / name) for name in sorted(missing)))
    if verified(_release(repository, tag)) != names:
        raise ValueError("not all release assets have verified SHA-256 digests")
    _gh("release", "edit", tag, "-R", repository, *verify_tag, "--draft=false")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--archive", type=Path)
    mode.add_argument("--publish", action="store_true", help="verify and publish an already-tested CI candidate")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--require-image", action="store_true", help="resolve and embed the published multi-arch index")
    images.add_argument("--image-layout", type=Path, help="embed the index from a local release OCI layout")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--repository", default=REPO, help="public GitHub OWNER/REPO for the versioned release assets")
    args = parser.parse_args()
    try:
        if args.publish:
            publish(args.tag, args.dist_dir, args.repository)
        else:
            image = local_image(args.tag, args.image_layout) if args.image_layout else None
            if args.require_image:
                image = resolve_image(args.tag)
            build(args.tag, args.archive, args.dist_dir, image, args.repository)
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"development kit release: {error}")
