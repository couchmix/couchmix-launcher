"""GitHub asset verification shared by the CLI release builder."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _gh(*args, missing_ok=False, token=None):
    cmd = ["gh", *args]
    env = None if token is None else {**os.environ, "GH_TOKEN": token}
    proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env)
    if proc.returncode:
        if missing_ok and ("release not found" in proc.stderr.lower() or "HTTP 404" in proc.stderr):
            return None
        raise ValueError(proc.stderr.strip() or f"gh {args[0]} failed ({proc.returncode})")
    return proc.stdout.strip()


def _release(repo, tag=None):
    data = _gh("release", "view", *([tag] if tag else []), "-R", repo,
               "--json", "tagName,databaseId,body,isDraft,assets", missing_ok=True)
    return json.loads(data) if data is not None else None


def _download(repo, release, name, out):
    if name not in {a["name"] for a in release["assets"]}:
        raise ValueError(f"{name} is missing from release {release['tagName']}")
    _gh("release", "download", release["tagName"], "-R", repo, "--pattern", name, "--dir", str(out))
    return out / name


def _verified_assets(repo, release, hashes, *, recover=False):
    """Check the assets on an owned release. A failed draft upload can leave a placeholder."""
    names = set()
    for asset in release["assets"]:
        name = asset["name"]
        if name not in hashes or name in names:
            raise ValueError(f"unexpected release asset {name!r}")
        if asset.get("state") == "starter":
            if not (recover and release["isDraft"] and asset.get("size") == 0):
                raise ValueError(f"incomplete release asset {name!r}")
            # GitHub reserves the filename on a 502. Delete only that specific
            # empty placeholder by ID, so a retry never clobbers uploaded bytes.
            endpoint = f"repos/{repo}/releases/assets/"
            match = re.fullmatch(re.escape("https://api.github.com/" + endpoint) + r"([0-9]+)",
                                 asset.get("apiUrl", ""), re.IGNORECASE | re.ASCII)
            if not match:
                raise ValueError(f"cannot identify incomplete asset {name!r}")
            _gh("api", "--method", "DELETE", endpoint + match[1])
            continue
        digest = asset.get("digest")
        if not digest:  # Older gh versions omit the API's digest field.
            with tempfile.TemporaryDirectory() as tmp:
                digest = "sha256:" + _sha(_download(repo, release, name, Path(tmp)))
        if digest != hashes[name]:
            raise ValueError(f"existing {name} differs from the release candidate")
        names.add(name)
    return names
