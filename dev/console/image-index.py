#!/usr/bin/env python3
"""Assemble two native buildx OCI archives into a single releasable OCI layout."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
TAG = "org.opencontainers.image.ref.name"


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def assemble(layout, archives, tag, revision):
    if layout.exists():
        raise ValueError("choose a new output directory for the OCI layout")
    descriptors = []
    blobs = layout / "blobs/sha256"
    for arch, archive in zip(("amd64", "arm64"), archives):
        subprocess.run(["skopeo", "copy", "--preserve-digests", f"oci-archive:{archive}",
                        f"oci:{layout}:{arch}"], check=True)
        entries = json.loads((layout / "index.json").read_bytes())["manifests"]
        descriptor, = [item for item in entries if item.get("annotations", {}).get(TAG) == arch]
        if descriptor["mediaType"] != MANIFEST_TYPE:
            raise ValueError(f"{arch} build must export a single OCI manifest without attestations")
        manifest = json.loads((blobs / descriptor["digest"].split(":")[1]).read_bytes())
        config = json.loads((blobs / manifest["config"]["digest"].split(":")[1]).read_bytes())
        if ((config["architecture"], config["os"]) != (arch, "linux") or
                config["config"]["Labels"]["org.opencontainers.image.revision"] != revision):
            raise ValueError(f"{arch} image has the wrong architecture or revision")
        descriptors.append({**{key: descriptor[key] for key in ("digest", "size", "mediaType")},
                            "platform": {"os": "linux", "architecture": arch}})
    index = encode(dict(schemaVersion=2, mediaType=INDEX_TYPE, manifests=descriptors))
    digest = hashlib.sha256(index).hexdigest()
    (blobs / digest).write_bytes(index)
    entry = dict(mediaType=INDEX_TYPE, size=len(index), digest="sha256:" + digest, annotations={TAG: tag})
    (layout / "index.json").write_bytes(encode(dict(schemaVersion=2, mediaType=INDEX_TYPE, manifests=[entry])))
    print("sha256:" + digest)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--amd64", required=True, type=Path)
    p.add_argument("--arm64", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--tag", required=True)
    p.add_argument("--revision", required=True)
    args = p.parse_args()
    assemble(args.output, [args.amd64, args.arm64], args.tag, args.revision)
