"""Publish the image workflow's verified board artifacts as one prerelease."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
from distribution import _gh, _sha, _verified_assets
from kit.flash_image import BOARDS


def candidates(root, boards, sha):
    """Each selected board supplies precisely one verified image/checksum pair."""
    expected = {f"couchmix-image-{board}" for board in boards}
    if {p.name for p in root.iterdir()} != expected:
        raise ValueError("unexpected or missing board artifacts")
    paths, hashes = {}, {}
    for board in boards:
        directory = root / f"couchmix-image-{board}"
        images = list(directory.glob("*.img.xz"))
        if len(images) != 1:
            raise ValueError(f"expected one compressed image for {board}")
        image = images[0]
        sidecar = directory / (image.name + ".sha256")
        if (set(directory.glob("*.img.xz.sha256")) != {sidecar} or image.is_symlink() or sidecar.is_symlink()
                or not image.is_file() or not sidecar.is_file() or not image.stat().st_size):
            raise ValueError(f"incomplete or unexpected image and checksum files for {board}")
        name = re.fullmatch(rf"couchmix-launcher-{board}-[0-9]{{8}}-([a-zA-Z0-9][a-zA-Z0-9._-]*)\.img\.xz", image.name)
        if not name:
            raise ValueError(f"unexpected image filename for {board}")
        # build.sh uses git describe --always. Resolve both tagged and untagged
        # descriptions against the full checkout for this successful run.
        revision = name[1]
        built = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                         revision + "^{commit}"], text=True).strip()
        if built != sha:
            raise ValueError(f"image revision differs from the verified workflow commit for {board}")
        digest = _sha(image)
        # image/inside.sh uses sha256sum, including the precise filename.
        if sidecar.stat().st_size > 4096 or sidecar.read_bytes() != f"{digest}  {image.name}\n".encode("ascii"):
            raise ValueError(f"SHA-256 mismatch for {image.name}")
        for p, hashed in ((image, digest), (sidecar, _sha(sidecar))):
            paths[p.name], hashes[p.name] = str(p), "sha256:" + hashed
    return paths, hashes


def publish(root, boards, repo, sha, tag):
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or not re.fullmatch(r"images-[0-9]+-[0-9]+", tag):
        raise ValueError("invalid workflow commit or image release tag")
    paths, hashes = candidates(root, boards, sha)
    notes = (f"Couchmix board images verified at commit {sha} by the root filesystem and first-boot checks.\n\n"
             + "\n".join(f"{name}  {hashes[name]}" for name in sorted(paths) if name.endswith(".img.xz")))

    def release():
        raw = _gh("release", "view", tag, "-R", repo, "--json",
                  "tagName,targetCommitish,body,isDraft,isPrerelease,assets", missing_ok=True)
        if raw is None:
            return None
        record = json.loads(raw)
        if (record["tagName"] != tag or record["targetCommitish"] != sha or record["body"].strip() != notes
                or not record["isPrerelease"]):
            raise ValueError(f"{tag} belongs to a different build")
        return record

    def check_tag():
        # --target cannot move a pre-existing tag. A tag for a different
        # commit must never receive images from this run.
        raw = _gh("api", f"repos/{repo}/git/ref/tags/{tag}", missing_ok=True)
        if raw is not None and json.loads(raw)["object"]["sha"] != sha:
            raise ValueError(f"{tag} already points to a different commit")

    check_tag()
    record = release()
    if record is None:
        _gh("release", "create", tag, "-R", repo, "--target", sha, "--draft", "--prerelease", "--latest=false",
            "--title", f"Couchmix board images ({tag})", "--notes", notes)
        record = release()
    if record is None:
        raise ValueError("expected the newly created draft")
    missing = paths.keys() - _verified_assets(repo, record, hashes, recover=record["isDraft"])
    if missing:
        if not record["isDraft"]:
            raise ValueError(f"published {tag} is incomplete")
        _gh("release", "upload", tag, "-R", repo, *(paths[name] for name in sorted(missing)))
    check_tag()
    current = release()
    if current is None or _verified_assets(repo, current, hashes) != paths.keys():
        raise ValueError("uploaded release assets differ from verified board artifacts")
    if current["isDraft"]:
        _gh("release", "edit", tag, "-R", repo, "--draft=false", "--prerelease", "--latest=false")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("--board", choices=(*BOARDS, "all"), required=True)
    args = parser.parse_args()
    try:
        publish(args.artifacts, BOARDS if args.board == "all" else [args.board], os.environ["GITHUB_REPOSITORY"],
                os.environ["GITHUB_SHA"], f"images-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"image release: {error}")
