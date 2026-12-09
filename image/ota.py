#!/usr/bin/env python3
"""Package per-board OTA artifacts and sign the manifest in the release environment."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tarfile
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "console"))
from updater.artifacts import BOARDS, NAMESPACE, PUBLIC_TAG, SIGNER, check_manifest, manifest_name, verify_manifest
from updater.slots import encode_delta

SIGNERS = REPO / "image/update-keys/update-signers"


def production_keys(path):
    keys = set()
    contents = path.read_text()
    if "PLACEHOLDER" in contents:
        raise ValueError("Replace both OTA signing placeholders before making an A/B release")
    for line in contents.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r'release@couchmix\s+(?:namespaces="couchmix-ota-v1"\s+)?ssh-ed25519\s+(\S+)(?:\s+.*)?', line)
        if not match:
            raise ValueError("Expected release@couchmix Ed25519 allowed signers")
        key = base64.b64decode(match[1], validate=True)
        prefix = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32)
        if len(key) != len(prefix) + 32 or not key.startswith(prefix):
            raise ValueError("Invalid release public key")
        keys.add(key)
    if len(keys) < 2:
        raise ValueError("A release and a distinct recovery key are required")


def pack(board, tag, revision, slots, out, notes):
    if not PUBLIC_TAG.fullmatch(tag):
        raise ValueError("OTA requires a stable, beta.N or rc.N version tag")
    name = f"couchmix-ota-{board}-{tag}.tar.zst"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        scratch = Path(tmp)
        bundle = scratch / name
        with bundle.open("xb") as dest, subprocess.Popen(["zstd", "-q", "-T2", "-3", "-c"],
                stdin=subprocess.PIPE, stdout=dest) as compressor:
            try:
                with tarfile.open(fileobj=compressor.stdin, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
                    for component in (["rootfs", "boot"] if board == "pi5" else ["rootfs"]):
                        base = slots / (component + ".img")
                        delta = scratch / (component + "-b.delta")
                        encode_delta(base, slots / (component + "-b.img"), delta)
                        for member in (base, delta):
                            info = tarfile.TarInfo(member.name)
                            info.size = member.stat().st_size
                            with member.open("rb") as stream:
                                tar.addfile(info, stream)
                compressor.stdin.close()
            except BaseException:
                compressor.kill()
                raise
            if compressor.wait():
                raise ValueError("Could not compress the OTA bundle")
        with bundle.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        manifest = check_manifest({"schema": 1, "board": board, "version": tag[1:], "tag": tag,
                              "channel": "beta" if "-" in tag else "stable", "revision": revision,
                              "min_from_version": None, "asset": name, "size": bundle.stat().st_size,
                              "sha256": digest, "published_at": datetime.now(timezone.utc).isoformat(),
                              "notes": notes})
        manifest_path = scratch / manifest_name(board, tag)
        manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        bundle.replace(out / bundle.name)
        manifest_path.replace(out / manifest_path.name)


def sign(path, key, signers):
    subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", NAMESPACE, path], check=True)
    verify_manifest(path.read_bytes(), Path(str(path) + ".sig").read_bytes(), signers)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    make = commands.add_parser("pack")
    make.add_argument("board", choices=BOARDS)
    make.add_argument("tag")
    make.add_argument("revision")
    make.add_argument("slots", type=Path)
    make.add_argument("out", type=Path)
    make.add_argument("--notes", default="")
    keys = commands.add_parser("check-keys")
    keys.add_argument("signers", type=Path, nargs="?", default=SIGNERS)
    seal = commands.add_parser("sign")
    seal.add_argument("manifest", type=Path)
    seal.add_argument("key", type=Path)
    seal.add_argument("--signers", type=Path, default=SIGNERS)
    args = p.parse_args()
    try:
        if args.command == "pack":
            pack(args.board, args.tag, args.revision, args.slots, args.out, args.notes)
        elif args.command == "check-keys":
            production_keys(args.signers)
        else:
            sign(args.manifest, args.key, args.signers)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        p.exit(1, f"{exc}\n")
