"""Durable developer installations using the normal cart validator and extractor.

Only supervisor-owned metadata identifies a reusable installation. Source stat
fields are freshness hints; the archive digest and format own its identity.
"""

import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
import zipfile

from library import validate

VERSION = 1
RECEIPT_LIMIT = 8 * validate.MiB
BUNDLE_LIMIT = 4096


def stale_preparations(base):
    """Snapshot abandoned paths before the supervisor accepts new requests."""
    if not os.path.isdir(base):
        return []
    paths = [os.path.join(base, name) for name in os.listdir(base) if name.startswith(".prepare-")]
    sources = os.path.join(base, ".installed-v1", "sources")
    if os.path.isdir(sources):
        paths.extend(os.path.join(sources, name) for name in os.listdir(sources)
                     if name.startswith(".receipt-"))
    return paths


def remove_preparations(paths):
    """Remove only the startup snapshot, outside the supervisor control loop."""
    for path in paths:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


def source_key(path):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("the developer cart must be a regular file")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > RECEIPT_LIMIT:
        raise OSError("the developer installation receipt exceeds its bound")
    with open(path, "xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def read_json(path):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode) or st.st_size > RECEIPT_LIMIT:
        raise ValueError("invalid developer installation receipt")
    with open(path, "rb") as source:
        return json.loads(source.read(RECEIPT_LIMIT + 1))


def fingerprint(path):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("installed content is not a regular file")
    return [st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns]


def locator(base, path):
    name = hashlib.sha256(os.fsencode(os.path.abspath(path))).hexdigest()
    return os.path.join(base, ".installed-v1", "sources", name + ".json")


def checked_install(base, digest):
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid developer installation identity")
    directory = os.path.join(base, ".installed-v1", digest)
    root = os.path.join(directory, "root")
    for path in (directory, root):
        if not stat.S_ISDIR(os.stat(path, follow_symlinks=False).st_mode):
            raise ValueError("invalid developer installation tree")
    published = read_json(os.path.join(directory, "published.json"))
    if published != {"version": VERSION, "sha256": digest}:
        raise ValueError("the developer installation was not durably published")
    receipt = read_json(os.path.join(directory, "installed.json"))
    if receipt["version"] != VERSION or receipt["sha256"] != digest:
        raise ValueError("stale developer installation format")
    files = receipt["required"]
    if not isinstance(files, dict) or len(files) > BUNDLE_LIMIT + 2:
        raise ValueError("invalid developer installation files")
    program = receipt["validation"]["program"]["path"]
    if "manifest.json" not in files or program not in files:
        raise ValueError("incomplete developer installation receipt")
    for name, expected in files.items():
        if not validate.mf.path_inside(name):
            raise ValueError("invalid developer installation path")
        # Reject symlink parents as well as symlink leaves.
        parent = root
        for component in name.split("/")[:-1]:
            parent = os.path.join(parent, component)
            if not stat.S_ISDIR(os.stat(parent, follow_symlinks=False).st_mode):
                raise ValueError("invalid installed content parent")
        if fingerprint(os.path.join(root, *name.split("/"))) != expected:
            raise ValueError("installed content changed; reinstall the developer cart")
    return receipt["validation"], root


def cache_files(root):
    """Keep bounded required-file metadata for same-process reuse checks."""
    receipt = os.path.join(os.path.dirname(root), "installed.json")
    required = read_json(receipt)["required"]
    result = {os.path.join(root, *name.split("/")): value for name, value in required.items()}
    result[receipt] = fingerprint(receipt)
    published = os.path.join(os.path.dirname(root), "published.json")
    result[published] = fingerprint(published)
    return result


def cache_valid(files):
    try:
        return all(fingerprint(path) == value for path, value in files.items())
    except (OSError, ValueError):
        return False


def reuse(base, path, key):
    try:
        record = read_json(locator(base, path))
        if record["version"] != VERSION or record["source"] != list(key):
            return None
        return checked_install(base, record["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def required_files(path, root, validation):
    names = {"manifest.json", validation["program"]["path"]}
    with zipfile.ZipFile(path) as archive:
        names.update(i.filename for i in archive.infolist() if i.filename.endswith(".cmxbundle"))
    if len(names) > BUNDLE_LIMIT + 2:
        raise OSError("the developer cart exceeds the installed bundle count bound")
    return {name: fingerprint(os.path.join(root, *name.split("/"))) for name in sorted(names)}


def prepare(base, path, key, caps, reserve, progress, publish, report):
    """Prepare off the control loop. publish guards each visible rename.

    A stale worker may leave a complete, unreferenced immutable installation.
    It cannot change the source locator or launch a game after cancellation.
    """
    started = time.monotonic()
    progress()
    cached = reuse(base, path, key)
    if cached:
        report(phase="reuse", reused=True, took_s=time.monotonic() - started,
               asset_install_bytes=0)
        return cached
    validation = validate.validate(path, caps=caps, full=False)
    progress()
    if not validation["ok"]:
        return validation, None
    home = os.path.join(base, ".installed-v1")
    sources = os.path.join(home, "sources")
    os.makedirs(sources, exist_ok=True)
    # The new directories must survive before a published receipt can use them.
    sync_dir(base)
    sync_dir(os.path.dirname(os.path.abspath(base)))
    sync_dir(home)
    hashed = time.monotonic()
    digest = validate.sha256_file(path, progress=progress)
    hash_seconds = time.monotonic() - hashed
    progress()
    try:
        existing = checked_install(base, digest)
    except (OSError, ValueError, KeyError, TypeError):
        existing = None
    if not existing:
        free = shutil.disk_usage(base).free
        required = (validation["unpacked_total"] + validation["files"] * 4096
                    + reserve + RECEIPT_LIMIT)
        report(phase="space", required_bytes=required, available_bytes=free,
               replacement_bytes=validation["unpacked_total"], archive_bytes=validation["size"])
        if free < required:
            raise OSError("not enough storage to install the developer cart beside existing content")
    staging = tempfile.mkdtemp(prefix=".prepare-", dir=base)
    try:
        target = os.path.join(home, digest)
        if existing:
            validation, root = existing
            extraction = {}
        else:
            root = os.path.join(staging, "root")
            extraction = {}
            try:
                validate.extract(path, root, progress=progress, metrics=extraction)
            except BaseException:
                report(phase="failed", extraction=extraction, hash_s=hash_seconds,
                       validation_s=validation["took_s"], took_s=time.monotonic() - started)
                raise
            progress()
            receipt = {"version": VERSION, "sha256": digest, "validation": validation,
                       "required": required_files(path, root, validation)}
            write_json(os.path.join(staging, "installed.json"), receipt)
            sync_dir(staging)
            progress()
            def install():
                if os.path.lexists(target):
                    # No current game can start this repair while preparation owns
                    # the supervisor reservation. Preserve the prior tree for rollback.
                    os.replace(target, os.path.join(staging, "previous"))
                try:
                    os.replace(staging, target)
                except BaseException:
                    old = os.path.join(staging, "previous")
                    if os.path.lexists(old):
                        os.replace(old, target)
                    raise
            publish(install)
            staging = None
            sync_dir(home)
            sync_dir(base)
            # A renamed candidate is not reusable until both parent syncs
            # succeeded. A crash here leaves an explicit repair candidate.
            write_json(os.path.join(target, "published.json"),
                       {"version": VERSION, "sha256": digest})
            sync_dir(target)
            root = os.path.join(target, "root")
            shutil.rmtree(os.path.join(target, "previous"), ignore_errors=True)
        progress()
        # A unique temporary receipt belongs only to this preparation.
        fd, pending = tempfile.mkstemp(prefix=".receipt-", dir=sources)
        os.close(fd)
        os.unlink(pending)
        try:
            write_json(pending, {"version": VERSION, "source": list(key), "sha256": digest})
            publish(lambda: os.replace(pending, locator(base, path)))
            sync_dir(sources)
        finally:
            if os.path.exists(pending):
                os.unlink(pending)
        progress()
        report(phase="installed", reused=bool(existing), sha256=digest,
               took_s=time.monotonic() - started, validation_s=validation["took_s"],
               hash_s=hash_seconds, extraction=extraction,
               asset_install_bytes=0 if existing else validation["unpacked_total"])
        return validation, root
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
