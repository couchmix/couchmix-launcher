#!/usr/bin/env python3
"""Fetch, verify and install the studio's pinned tools (tools_pin.json).

    fetch_tools.py [--root /usr/lib/couchmix/studio] [--bin-dir /usr/local/bin]
                   [--arch aarch64|x86_64] [--cache DIR] [--only t3,claude]

Each tool lands in <root>/<name>-<version>/ (an unchanged one is left alone),
<root>/bin/<name> points at it, and so does <bin-dir>/<name>, where the
supervisor's PATH (and so the studio's t3_bridge) finds it. Older versions are
removed once the new one is in place. Every download is checked against the
pin's sha256 before anything is unpacked; a mismatch installs nothing.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
PIN = HERE / "tools_pin.json"
STAMP = ".couchmix-pin"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def machine_arch():
    m = platform.machine().lower()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(m, m)


def urlvars(tool, arch):
    return {"version": tool["version"], "arch": arch,
            "t3arch": {"aarch64": "arm64", "x86_64": "x64"}[arch]}


def download(url, dest, want):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                    "--connect-timeout", "30", "--output", str(dest), url], check=True)
    got = sha256(dest)
    if got != want:
        dest.unlink(missing_ok=True)
        raise ValueError(f"SHA-256 mismatch for {url}: got {got}, pinned {want}")


def _stripped(tar, strip):
    """The members with their first `strip` path parts removed; the "data"
    extraction filter then refuses absolute paths, escapes and device files."""
    for m in tar.getmembers():
        parts = Path(m.name).parts[strip:]
        if not parts:
            continue
        m.name = str(Path(*parts))
        if m.islnk():
            m.linkname = str(Path(*Path(m.linkname).parts[strip:]))
        yield m


def install_tool(name, tool, arch, root, cache):
    want = tool["sha256"][arch]
    dest = root / f"{name}-{tool['version']}"
    stamp = dest / STAMP
    if stamp.is_file() and stamp.read_text().strip() == want and (dest / tool["binary"]).is_file():
        return dest, False
    url = tool["url"].format(**urlvars(tool, arch))
    archive = cache / f"{name}-{tool['version']}-{arch}.download"
    if not (archive.is_file() and sha256(archive) == want):
        download(url, archive, want)
    staging = Path(tempfile.mkdtemp(prefix=f".{name}-", dir=root))
    try:
        if tool["kind"] == "file":
            shutil.copyfile(archive, staging / tool["binary"])
        else:
            with tarfile.open(archive) as tar:
                tar.extractall(staging, members=list(_stripped(tar, tool.get("strip", 0))),
                               filter="data")
            member = tool.get("member")
            if member:
                src = staging / member.format(**urlvars(tool, arch))
                src.rename(staging / tool["binary"])
        exe = staging / tool["binary"]
        exe.chmod(0o755)
        res = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60,
                             env={"HOME": str(staging), "PATH": "/usr/bin:/bin"})
        if res.returncode != 0:
            raise RuntimeError(f"{name} --version failed: {res.stderr.strip()[:300]}")
        (staging / STAMP).write_text(want + "\n")
        for p in staging.rglob("*"):
            if not p.is_symlink():
                p.chmod(0o755 if p.is_dir() or os.access(p, os.X_OK) else 0o644)
        staging.chmod(0o755)
        if dest.exists():
            shutil.rmtree(dest)
        staging.rename(dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    archive.unlink(missing_ok=True)
    return dest, True


def link(path, target):
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target)
    tmp.replace(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="/usr/lib/couchmix/studio")
    ap.add_argument("--bin-dir", default="/usr/local/bin")
    ap.add_argument("--arch", default=machine_arch(), choices=("aarch64", "x86_64"))
    ap.add_argument("--cache", default=None)
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    pin = json.loads(PIN.read_text())
    names = [n for n in pin if not n.startswith("_")]
    if a.only:
        names = [n for n in names if n in a.only.split(",")]
    root = Path(a.root)
    (root / "bin").mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o755)
    os.chmod(root / "bin", 0o755)
    bin_dir = Path(a.bin_dir) if a.bin_dir else None
    if bin_dir:
        bin_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="couchmix-studio-tools.", dir=a.cache or "/var/tmp") as tmp:
        cache = Path(tmp)
        for name in names:
            tool = pin[name]
            dest, changed = install_tool(name, tool, a.arch, root, cache)
            exe = dest / tool["binary"]
            link(root / "bin" / name, exe)
            if bin_dir:
                link(bin_dir / name, root / "bin" / name)
            for old in root.glob(f"{name}-*"):
                if old != dest and old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
            print(f"{name} {tool['version']}: {'installed' if changed else 'up to date'} ({exe})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
