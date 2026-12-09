#!/usr/bin/env python3
"""Stage a local signed OTA for the fixed root install unit."""
import argparse
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

if __package__:
    from .artifacts import MAX_MANIFEST, verify_bundle, verify_manifest
else:  # Direct invocation from an SSH session or source checkout.
    from artifacts import MAX_MANIFEST, verify_bundle, verify_manifest


STAGE = Path("/data/updater/staging")
SIGNERS = Path("/etc/couchmix/update-keys/update-signers")


def stage(manifest_path, signature_path, bundle_path, destination=STAGE, signers=SIGNERS):
    with manifest_path.open("rb") as f, signature_path.open("rb") as s:
        manifest_bytes, signature = f.read(MAX_MANIFEST + 1), s.read(MAX_MANIFEST + 1)
    doc = verify_manifest(manifest_bytes, signature, signers)
    with (destination / ".stage.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=destination) as work:
            private = Path(work)
            copied = private / "bundle.tar.zst"
            with bundle_path.open("rb") as source, copied.open("xb") as output:
                if source.seek(0, os.SEEK_END) != doc["size"]:
                    raise ValueError("bundle size differs from the signed manifest")
                source.seek(0)
                shutil.copyfileobj(source, output, 1024 * 1024)
            verify_bundle(copied, doc)
            (private / "manifest.json").write_bytes(manifest_bytes)
            (private / "manifest.json.sig").write_bytes(signature)
            for name in ("bundle.tar.zst", "manifest.json.sig", "manifest.json"):
                os.replace(private / name, destination / name)
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("signature", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--install", action="store_true", help="install now and reboot the console")
    args = parser.parse_args()
    try:
        doc = stage(args.manifest, args.signature, args.bundle)
        print(f"Staged Couchmix {doc['board']} {doc['tag']}.")
        if args.install:
            subprocess.run(["systemctl", "start", "--no-block", "couchmix-update-install.service"], check=True)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
