#!/usr/bin/env python3
"""Build the versioned development kit or publish a verified, complete kit from CI."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from kit_source import DEFAULT_REPOSITORY as REPO, INSTALLERS, image_repository, installer_bytes, repository_name

DEV = Path(__file__).resolve().parent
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


def image_pin(tag, raw, read_config, revision=None, repository=REPO):
    tag_name = version(tag)
    image = f"{image_repository(repository)}:{tag_name}"
    index = json.loads(raw)
    if index.get("schemaVersion") != 2 or index.get("mediaType") not in INDEX:
        raise ValueError(f"{image} needs a multi-architecture image index")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    pinned = f"{image_repository(repository)}@{digest}"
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
        labels = (config.get("config") or {}).get("Labels") or {}
        if revision and labels.get("org.opencontainers.image.revision") != revision:
            raise ValueError(f"{image} linux/{arch} was built from another source revision")
        platforms[arch] = child
    if set(platforms) != {"amd64", "arm64"}:
        raise ValueError(f"{image} needs both linux/amd64 and linux/arm64 images")
    return {"tag": tag_name, "image": image, "digest": digest, "reference": pinned,
            "platforms": {"linux/" + arch: child for arch, child in sorted(platforms.items())}}


def resolve_image(tag, repository=REPO):
    image = f"{image_repository(repository)}:{version(tag)}"

    def inspect(ref, *options):
        return subprocess.check_output(["skopeo", "inspect", "--no-creds", "--raw", *options, "docker://" + ref], timeout=90)

    raw = inspect(image)
    pin = image_pin(tag, raw, lambda entry: inspect(f"{image_repository(repository)}@{entry['digest']}", "--config"),
                    repository=repository)
    if inspect(pin["reference"]) != raw:
        raise ValueError(f"{image} index cannot be verified by digest")
    return pin


def existing_digest(tag, repository=REPO):
    """Only the registry's explicit missing-manifest response means the version is free."""
    image = image_repository(repository)
    # GHCR can report denied for both a missing package and a private one.
    # Confirm the package itself exists and allows anonymous access first.
    visible = subprocess.run(["skopeo", "list-tags", "--no-creds", "docker://" + image],
                             capture_output=True, timeout=90)
    if visible.returncode:
        detail = visible.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"cannot list {image} anonymously: {detail}. Bootstrap the dev-console package "
                         "and set visibility to Public as described in dev/README.md, then retry.")
    ref = f"docker://{image}:{version(tag)}"
    response = subprocess.run(["skopeo", "inspect", "--no-creds", "--raw", ref], capture_output=True, timeout=90)
    if response.returncode:
        error = response.stderr.decode("utf-8", "replace").strip()
        if re.search(r"\bmanifest unknown\b", error, re.IGNORECASE):
            return ""
        raise ValueError(f"could not check {ref}: {error}")
    return "sha256:" + hashlib.sha256(response.stdout).hexdigest()


def local_image(tag, layout, expected_digest=None, revision=None, repository=REPO):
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
    if expected_digest is not None and entries[0]["digest"] != expected_digest:
        raise ValueError("candidate OCI index differs from the selected workflow digest")
    return image_pin(tag, blob(entries[0]), lambda entry: blob(json.loads(blob(entry))["config"]), revision, repository)


def promote_image(tag, layout, pin, repository=REPO):
    """Publish exclusively from the tested layout; never replace a different version."""
    existing = existing_digest(tag, repository)
    if existing and existing != pin["digest"]:
        raise ValueError(f"{pin['image']} already points to a different OCI index")
    if not existing:
        subprocess.run(["skopeo", "copy", "--all", "--preserve-digests", f"oci:{layout}",
                        "docker://" + pin["image"]], check=True, timeout=1200)
    for ref in (pin["image"], pin["reference"]):
        try:
            raw = subprocess.check_output(["skopeo", "inspect", "--no-creds", "--raw", "docker://" + ref], timeout=90)
        except subprocess.CalledProcessError as error:
            raise ValueError(f"{ref} must allow anonymous pulls. Check GHCR package visibility, then rerun.") from error
        if "sha256:" + hashlib.sha256(raw).hexdigest() != pin["digest"]:
            raise ValueError(f"{ref} differs from the tested OCI index")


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


def publish(tag, dist, repository=REPO, layout=None, expected_digest=None, revision=None):
    from distribution import _gh, _release, _verified_assets
    repository_name(repository)
    if _gh("api", f"repos/{repository}", "--jq", ".visibility") != "public":
        raise ValueError(f"{repository} must be public for anonymous installer and sysroot downloads")
    image = local_image(tag, layout, expected_digest, revision, repository) if layout else resolve_image(tag, repository)
    archive = archive_name(tag)
    names = {archive, archive + ".sha256", *INSTALLERS, "couchmix.pyz"}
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
    for name in INSTALLERS:
        if (dist / name).read_bytes() != installer_bytes(name, tag, hashes["couchmix.pyz"], repository):
            raise ValueError(f"{name} does not install the verified CLI")
    identity = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    notes = f"Couchmix development kit {tag}\n\nConsole image: {image['reference']}\n\nKit SHA-256: {identity}"
    # The source repository already has the triggering git tag. A dedicated
    # artifacts repository gets its release tag on its own default branch.
    verify_tag = ["--verify-tag"] if repository.lower() == REPO.lower() else []
    release = _release(repository, tag)
    def verified(record, recover=False):
        if not record or record["tagName"] != tag or record["body"].strip() != notes:
            raise ValueError(f"{tag} is absent or belongs to a different release")
        return _verified_assets(repository, record, {name: "sha256:" + digest for name, digest in hashes.items()},
                                recover=recover)

    if release and (release["tagName"] != tag or release["body"].strip() != notes):
        raise ValueError(f"{tag} belongs to a different release")
    if release and not release["isDraft"] and verified(release) != names:
        raise ValueError("published release is incomplete")
    # Once a public index exists, any failed release upload can be retried
    # from these same bytes, even if rebuilding this commit would differ.
    if layout:
        promote_image(tag, layout, image, repository)
    if release is None or release["isDraft"]:
        if release is None:
            flags = ["--prerelease"] if "-" in tag else []
            _gh("release", "create", tag, "-R", repository, *verify_tag, "--draft", "--title", tag, "--notes", notes, *flags)
            release = _release(repository, tag)
        missing = names - verified(release, recover=True)
        if missing and not release["isDraft"]:
            raise ValueError("published release is incomplete")
        if release["isDraft"]:
            if missing:
                _gh("release", "upload", tag, "-R", repository, *(str(dist / name) for name in sorted(missing)))
            if verified(_release(repository, tag)) != names:
                raise ValueError("not all release assets have verified SHA-256 digests")
            _gh("release", "edit", tag, "-R", repository, *verify_tag, "--draft=false")
    verify_downloads(repository, tag, hashes)


def verify_downloads(repository, tag, hashes):
    """Check the public installer URLs, including on a retry of a completed release."""
    for name, expected in hashes.items():
        url = f"https://github.com/{repository}/releases/download/{tag}/{name}"
        with urllib.request.urlopen(url, timeout=120) as response:
            digest = hashlib.sha256()
            for chunk in iter(lambda: response.read(1 << 20), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError(f"anonymous download differs from the tested asset: {url}")


def publish_homebrew(tag, dist, tap_repository, repository=REPO, allow_prerelease=False):
    """Push the verified couchmix.rb formula to Formula/couchmix.rb in a public Homebrew tap."""
    from distribution import _gh
    ver = version(tag)
    repository_name(repository)
    repository_name(tap_repository)
    if "-" in tag and not allow_prerelease:
        return False
    formula = (dist / "couchmix.rb").read_bytes()
    expected = installer_bytes("couchmix.rb", tag, sha256(dist / "couchmix.pyz"), repository)
    if formula != expected:
        raise ValueError("couchmix.rb does not install the verified CLI")
    if _gh("api", f"repos/{tap_repository}", "--jq", ".visibility") != "public":
        raise ValueError(f"{tap_repository} must be public for Homebrew users to tap it")
    endpoint = f"repos/{tap_repository}/contents/Formula/couchmix.rb"
    raw = _gh("api", endpoint, missing_ok=True)
    existing = json.loads(raw) if raw else None
    if existing and base64.b64decode(existing.get("content", "")) == formula:
        return True
    args = ["api", "--method", "PUT", endpoint,
            "-f", f"message=couchmix {ver}",
            "-f", f"content={base64.b64encode(formula).decode('ascii')}"]
    if existing and existing.get("sha"):
        args.extend(["-f", f"sha={existing['sha']}"])
    _gh(*args)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--existing-image", action="store_true", help="print the published index digest, or empty if absent")
    mode.add_argument("--archive", type=Path)
    mode.add_argument("--publish", action="store_true", help="verify and publish an already-tested CI candidate")
    mode.add_argument("--publish-homebrew-tap", metavar="OWNER/REPO",
                      help="push the verified couchmix.rb formula to a public Homebrew tap repository")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--require-image", action="store_true", help="resolve and embed the published multi-arch index")
    images.add_argument("--image-layout", type=Path, help="embed the index from a local release OCI layout")
    parser.add_argument("--expected-image-digest", help="immutable index selected and tested by this workflow")
    parser.add_argument("--source-revision", help="required source revision label on both guest images")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--repository", default=os.environ.get("COUCHMIX_RELEASE_REPOSITORY") or REPO, help="public GitHub OWNER/REPO for the versioned release assets")
    args = parser.parse_args()
    try:
        if (args.expected_image_digest or args.source_revision) and not args.image_layout:
            parser.error("--expected-image-digest and --source-revision require --image-layout")
        if args.existing_image:
            print(existing_digest(args.tag, args.repository))
        elif args.publish:
            publish(args.tag, args.dist_dir, args.repository, args.image_layout, args.expected_image_digest, args.source_revision)
        elif args.publish_homebrew_tap:
            publish_homebrew(args.tag, args.dist_dir, args.publish_homebrew_tap, args.repository)
        else:
            image = (local_image(args.tag, args.image_layout, args.expected_image_digest, args.source_revision, args.repository)
                     if args.image_layout else None)
            if args.require_image:
                image = resolve_image(args.tag, args.repository)
            build(args.tag, args.archive, args.dist_dir, image, args.repository)
    except (ValueError, OSError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"development kit release: {error}")
