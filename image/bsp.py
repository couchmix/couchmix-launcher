#!/usr/bin/env python3
"""Fetch exact board inputs, keeping verified bytes across builds and mirrors."""

import argparse
import csv
import fcntl
import hashlib
from http.client import HTTPException
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote, urlsplit
from urllib.request import urlopen


def checked(path, row):
    with path.open("rb") as stream:
        return (os.fstat(stream.fileno()).st_size == int(row["size"])
                and hashlib.file_digest(stream, "sha256").hexdigest() == row["sha256"])


def mirror_url(row, mirror):
    # GitHub Release uploads replace '~' with '.' in the downloadable name.
    return mirror.rstrip("/") + "/" + quote(row["filename"].replace("~", "."))


def acquire(row, cache, mirror, *, require_mirror=False):
    name = row["filename"]
    digest = row["sha256"]
    if (name != Path(name).name or not re.fullmatch(r"[a-zA-Z0-9_+.~%-]+", name)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", row["package"])
            or int(row["size"]) <= 0):
        raise ValueError(f"invalid BSP lock entry: {name}")
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / name
    with (cache / (name + ".lock")).open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if require_mirror and not mirror:
            raise ValueError("BSP mirror URL is required with --require-mirror")
        # A release verifies the publicly retrievable bytes even on a warm runner.
        if not require_mirror and dest.is_file() and checked(dest, row):
            return dest, "cache"
        errors = []
        urls = [mirror_url(row, mirror)] if mirror else []
        if not require_mirror:
            urls.append(row["upstream"])
        for url in urls:
            if urlsplit(url).scheme != "https":
                raise ValueError(f"expected HTTPS: {url}")
            with tempfile.NamedTemporaryFile(dir=cache, prefix=".bsp-", delete=False) as out:
                pending = Path(out.name)
                try:
                    with urlopen(url, timeout=90) as response:
                        if urlsplit(response.geturl()).scheme != "https":
                            raise ValueError(f"insecure redirect: {response.geturl()}")
                        remaining = int(row["size"])
                        while remaining:
                            chunk = response.read(min(remaining, 1024 * 1024))
                            if not chunk:
                                break
                            out.write(chunk)
                            remaining -= len(chunk)
                        if remaining or response.read(1):
                            raise ValueError("locked size differs")
                    out.close()
                    if not checked(pending, row):
                        raise ValueError("locked size or SHA-256 differs")
                    pending.chmod(0o644)
                    pending.replace(dest)
                    return dest, url
                except (OSError, HTTPException, ValueError) as exc:
                    errors.append(f"{url}: {exc}")
                finally:
                    pending.unlink(missing_ok=True)
        raise ValueError(f"could not fetch verified {name}: " + ", ".join(errors))


def stage(lock, cache, dest, mirror, records, *, require_mirror=False):
    if require_mirror and not mirror:
        raise ValueError("BSP mirror URL is required with --require-mirror")
    files = dest / "files"
    files.mkdir(parents=True)
    with lock.open() as source, records.open("w") as report:
        reader = csv.DictReader(source, delimiter="\t")
        writer = csv.DictWriter(report, fieldnames=[*reader.fieldnames, "mirror", "obtained_from"],
                                delimiter="\t", lineterminator="\n")
        writer.writeheader()
        rows = list(reader)
        if mirror and len({mirror_url(row, mirror) for row in rows}) != len(rows):
            raise ValueError(f"duplicate GitHub mirror asset name in {lock}")
        for row in rows:
            path, origin = acquire(row, cache, mirror, require_mirror=require_mirror)
            target = files / row["filename"]
            shutil.copyfile(path, target)
            if not checked(target, row):
                raise ValueError(f"BSP cache entry changed during staging: {target.name}")
            if target.suffix == ".deb":
                control = subprocess.check_output(
                    ["dpkg-deb", "-W", r"--showformat=${Package}\t${Version}\t${Architecture}", target],
                    text=True,
                )
                if control.split("\t") != [row[key] for key in ("package", "version", "arch")]:
                    raise ValueError(f"package control fields disagree with lock: {target.name}")
            (dest / row["package"]).symlink_to(Path("files") / target.name)
            writer.writerow({**row, "mirror": origin if mirror and origin == mirror_url(row, mirror) else "",
                             "obtained_from": origin})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("lock", "cache", "dest", "records"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("mirror", nargs="?", default="")
    parser.add_argument("--require-mirror", action="store_true",
                        help="download and verify every input from its public mirror")
    args = parser.parse_args()
    stage(args.lock, args.cache, args.dest, args.mirror, args.records, require_mirror=args.require_mirror)
