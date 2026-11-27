"""Downloads every pack assets/sources.json lists into <dl>/<pack>/ and checks
it against the recorded SHA-256 and license.

Usage: python3 -I fetch.py [--record] <dl_dir> [pack ...]

Where a pack comes from (its "fetch" kind, else guessed from its page):
- kenney: kenney.nl hands out a signed link per download; the page must
  still say CC0. Lands in <dl>/<pack>/archive.zip, extracted to x/.
- itch: a free (name-your-price) itch.io upload, fetch.game + fetch.upload.
  Lands in archive.zip, extracted to x/.
- url: "download" (one URL) or "downloads" (several). A single .zip lands in
  archive.zip (extracted to x/), a single .ogg in file.ogg (the first
  OpenGameArt loops), anything else under its own file name.

Every pack's license is checked again: pack.license_check {url, contains}
fetches a page (the pack's own page, an API record) that must contain the
text, and an extracted archive with a license file must name the license
(CC0 / Creative Commons / the OFL). Downloads are data: nothing in them is
run. A pack whose source has changed since won't match its checksum
(reported, not fatal). --record writes the checksums of packs that have
none yet into sources.json (when adding packs).
"""
import hashlib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(HERE, "..", "assets", "sources.json")
UA = "Mozilla/5.0 (X11; Linux x86_64) couchmix-toybox-fetch"
# What a license file inside an archive must say, per SPDX id.
LICENSE_WORDS = {"CC0-1.0": ("CC0",), "CC-BY-4.0": ("Attribution",), "CC-BY-3.0": ("Attribution",),
                 "OFL-1.1": ("SIL Open Font License",)}


def get(url, opener, referer=None, data=None, xhr=False):
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    if xhr:
        headers["X-Requested-With"] = "XMLHttpRequest"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers)
    with opener.open(req, timeout=600) as r:
        return r.read()


def safe_extract(archive, dest):
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            target = os.path.realpath(os.path.join(dest, info.filename))
            if not target.startswith(os.path.realpath(dest) + os.sep):
                raise ValueError(f"{archive}: {info.filename} escapes the extract dir")
        z.extractall(dest)


def license_files(root):
    for dp, _, files in os.walk(root):
        for f in files:
            if f.lower().startswith(("license", "ofl")):
                with open(os.path.join(dp, f), encoding="utf-8", errors="replace") as fh:
                    yield fh.read()


def check_archive_license(pid, pack, root):
    texts = list(license_files(root))
    if not texts:
        # Packs whose license is on their page (license_check) may ship none.
        if pack.get("archive_license_file", "license_check" not in pack):
            raise ValueError(f"{pid}: no license file in the archive")
        return
    words = LICENSE_WORDS.get(pack["license"], (pack["license"],))
    if not any(any(w in t for w in words) for t in texts):
        raise ValueError(f"{pid}: the archive's license file doesn't say {pack['license']}")


def itch_download(game, upload, opener):
    page = get(game, opener).decode("utf-8", "replace")
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    get(json.loads(get(game + "/download_url", opener, game, {"csrf_token": csrf}, xhr=True))["url"], opener)
    url = json.loads(get(f"{game}/file/{upload}?source=view_game&as_props=1&after_download_lightbox=true",
                         opener, game, {"csrf_token": csrf}, xhr=True))["url"]
    return get(url, opener)


def file_name(url):
    """The name a download is saved under: the URL's file name, or its
    ?file= (ambientCG's get?file=Grass004_1K-JPG.zip)."""
    parts = urllib.parse.urlsplit(url)
    q = urllib.parse.parse_qs(parts.query)
    return urllib.parse.unquote(q["file"][0] if "file" in q else parts.path.rsplit("/", 1)[-1])


def cached(pack, d):
    """True when a previous run's download is there and matches its checksums."""
    want = dict(pack.get("files_sha256", {}))
    if not want and pack.get("archive_sha256"):
        names = [n for n in ("archive.zip", "file.ogg") if os.path.exists(os.path.join(d, n))]
        names += [file_name(u) for u in pack.get("downloads", [])]
        want = {n: pack["archive_sha256"] for n in names[:1]}
    if not want:
        return False
    for name, sha in want.items():
        p = os.path.join(d, name)
        if not os.path.exists(p):
            return False
        with open(p, "rb") as f:
            if hashlib.sha256(f.read()).hexdigest() != sha:
                return False
    return True


def fetch(pid, pack, dl, record=False):
    if pack.get("origin") == "repository":
        return  # written here (tools/), nothing to download
    if cached(pack, os.path.join(dl, pid)):
        print(f"{pid}: already downloaded, checksums ok")
        return
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
    d = os.path.join(dl, pid)
    os.makedirs(d, exist_ok=True)
    kind = pack.get("fetch", {}).get("kind") or ("kenney" if pack["page"].startswith("https://kenney.nl/") else "url")
    got = []  # (path, bytes)
    if kind == "kenney":
        page = get(pack["page"], opener).decode("utf-8", "replace")
        if "Creative Commons CC0" not in page:
            raise ValueError(f"{pid}: the page no longer says CC0")
        dl_id = re.search(r"data-download-id='([0-9a-f]+)'", page).group(1)
        link = json.loads(get(f"https://kenney.nl/download-link/{dl_id}", opener, pack["page"]))["url"]
        got.append((os.path.join(d, "archive.zip"), get(link, opener, pack["page"])))
    elif kind == "itch":
        got.append((os.path.join(d, "archive.zip"), itch_download(pack["fetch"]["game"], pack["fetch"]["upload"], opener)))
    else:
        urls = pack.get("downloads") or [pack["download"]]
        for url in urls:
            name, data = file_name(url), get(url, opener)
            if len(urls) == 1 and data[:4] == b"PK\x03\x04":
                name = "archive.zip"  # GitHub's codeload zips have no .zip in the URL
            elif len(urls) == 1 and name.endswith(".ogg") and pid.startswith("oga-") and "downloads" not in pack:
                name = "file.ogg"
            got.append((os.path.join(d, name), data))
    check = pack.get("license_check")
    if check:
        text = get(check["url"], opener).decode("utf-8", "replace")
        if check["contains"] not in text:
            raise ValueError(f"{pid}: {check['url']} no longer says {check['contains']!r}")
    notes = []
    for path, data in got:
        with open(path, "wb") as f:
            f.write(data)
        sha = hashlib.sha256(data).hexdigest()
        name = os.path.basename(path)
        want = pack.get("archive_sha256") if len(got) == 1 else pack.get("files_sha256", {}).get(name)
        if not want and record:
            if len(got) == 1:
                pack["archive_sha256"], pack["archive_bytes"] = sha, len(data)
            else:
                pack.setdefault("files_sha256", {})[name] = sha
            want = sha
        notes.append(f"{name} {len(data)} bytes, sha256 " + ("ok" if sha == want else f"CHANGED (now {sha})"))
        if path.endswith("archive.zip"):
            x = os.path.join(d, "x")
            safe_extract(path, x)
            check_archive_license(pid, pack, x)
        elif path.endswith(".zip"):
            # One of several archives (ambientCG): x/<its name>/.
            safe_extract(path, os.path.join(d, "x", name[:-4]))
    print(f"{pid}: " + "; ".join(notes))


def main():
    args = sys.argv[1:]
    record = "--record" in args
    args = [a for a in args if a != "--record"]
    dl = args[0]
    with open(SOURCES, encoding="utf-8") as f:
        doc = json.load(f)
    packs = doc["packs"]
    for pid in args[1:] or sorted(packs):
        fetch(pid, packs[pid], dl, record)
        sys.stdout.flush()
        if record:
            with open(SOURCES, "w", encoding="utf-8") as f:
                json.dump(doc, f, indent=1)
                f.write("\n")


if __name__ == "__main__":
    main()
