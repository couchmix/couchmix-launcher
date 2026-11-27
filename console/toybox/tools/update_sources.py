"""Rewrites the "files" half of assets/sources.json from build.py's
_files.json: each shipped file's pack, path in the pack and SHA-256. The
"packs" half (URLs, versions, license evidence, archive checksums) is the
record of what was downloaded and is kept as is.
Usage: python3 -I update_sources.py <assets_dir>"""
import hashlib
import json
import os
import sys

A = sys.argv[1]
path = os.path.join(A, "sources.json")
with open(path, encoding="utf-8") as f:
    doc = json.load(f)
with open(os.path.join(A, "_files.json"), encoding="utf-8") as f:
    files_map = json.load(f)
os.remove(os.path.join(A, "_files.json"))
files = {}
for rel in sorted(files_map):
    info = dict(files_map[rel])
    with open(os.path.join(A, rel), "rb") as f:
        info["sha256"] = hashlib.sha256(f.read()).hexdigest()
    assert info["pack"] in doc["packs"], info
    files[rel] = info
doc["files"] = files
with open(path, "w", encoding="utf-8") as f:
    json.dump(doc, f, indent=1)
    f.write("\n")
print("files", len(files))
