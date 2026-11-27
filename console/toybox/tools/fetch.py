"""Downloads every pack assets/sources.json lists into <dl>/<pack>/ and checks
it against the recorded SHA-256 and license.

Usage: python3 -I fetch.py <dl_dir> [pack ...]

Zips land in <dl>/<pack>/archive.zip, extracted to <dl>/<pack>/x/; single
files (OpenGameArt) in <dl>/<pack>/file.ogg. Downloads are data: nothing in
them is run. Kenney's site hands out signed links per download, and a pack
it has since updated won't match the recorded checksum (reported, not fatal).
"""
import hashlib
import json
import os
import re
import sys
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(HERE, "..", "assets", "sources.json")
UA = "Mozilla/5.0 (X11; Linux x86_64) couchmix-toybox-fetch"


def get(url, opener, referer=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **({"Referer": referer} if referer else {})})
    with opener.open(req, timeout=300) as r:
        return r.read()


def safe_extract(archive, dest):
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = os.path.realpath(os.path.join(dest, info.filename))
            if not target.startswith(os.path.realpath(dest) + os.sep):
                raise ValueError(f"{archive}: {info.filename} escapes the extract dir")
        z.extractall(dest)


def license_ok(root):
    for dp, _, files in os.walk(root):
        for f in files:
            if f.lower().startswith("license"):
                with open(os.path.join(dp, f), encoding="utf-8", errors="replace") as fh:
                    if "CC0" in fh.read():
                        return True
    return False


def fetch(pid, pack, dl):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
    d = os.path.join(dl, pid)
    os.makedirs(d, exist_ok=True)
    if pack["page"].startswith("https://kenney.nl/"):
        page = get(pack["page"], opener).decode("utf-8", "replace")
        if "Creative Commons CC0" not in page:
            raise ValueError(f"{pid}: the page no longer says CC0")
        dl_id = re.search(r"data-download-id='([0-9a-f]+)'", page).group(1)
        link = json.loads(get(f"https://kenney.nl/download-link/{dl_id}", opener, pack["page"]))["url"]
        data, out = get(link, opener, pack["page"]), os.path.join(d, "archive.zip")
    elif pack["download"].endswith(".ogg"):
        data, out = get(pack["download"], opener), os.path.join(d, "file.ogg")
    else:
        data, out = get(pack["download"], opener), os.path.join(d, "archive.zip")
    with open(out, "wb") as f:
        f.write(data)
    sha = hashlib.sha256(data).hexdigest()
    note = "ok" if sha == pack["archive_sha256"] else f"CHANGED (now {sha})"
    if out.endswith(".zip"):
        x = os.path.join(d, "x")
        safe_extract(out, x)
        if not license_ok(x):
            raise ValueError(f"{pid}: no CC0 license file in the archive")
    print(f"{pid}: {len(data)} bytes, sha256 {note}")


def main():
    dl = sys.argv[1]
    with open(SOURCES, encoding="utf-8") as f:
        packs = json.load(f)["packs"]
    for pid in sys.argv[2:] or sorted(packs):
        fetch(pid, packs[pid], dl)


if __name__ == "__main__":
    main()
