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

from library import dev_retirement, validate

Borrower = dev_retirement.Borrower
set_retirement = dev_retirement.set_retirement
retire_pending = dev_retirement.retire_pending
retirement_snapshot = dev_retirement.retirement_snapshot

VERSION = 1
RECEIPT_LIMIT = 8 * validate.MiB
FILE_LIMIT = validate.CAPS["entries"]
# JSON can expand each ZIP pathname byte into a six-byte escape. Stat fields
# need at most 128 bytes per regular file under the existing integer bounds.
INSTALL_RECEIPT_LIMIT = (RECEIPT_LIMIT + 6 * validate.CAPS["directory_bytes"]
                         + FILE_LIMIT * 128)


def receipt_limit(path):
    return (INSTALL_RECEIPT_LIMIT if os.path.basename(os.fsdecode(path)) == "installed.json"
            else RECEIPT_LIMIT)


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
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if len(raw) > receipt_limit(path):
        raise OSError("the developer installation receipt exceeds its bound")
    with open(path, "xb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def read_json(path, dir_fd=None):
    limit = receipt_limit(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("invalid developer installation receipt")
        raw = source.read(before.st_size + 1)
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("developer installation receipt changed during reading")
        try:
            return json.loads(raw)
        except RecursionError:
            raise ValueError("developer installation receipt is nested too deeply") from None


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
    owned = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0))
    try:
        return checked_directory(directory, digest, owned)
    finally:
        os.close(owned)


def checked_directory(directory, digest, owned):
    before = os.fstat(owned)
    root = os.path.join(directory, "root")
    root_before = os.stat("root", dir_fd=owned, follow_symlinks=False)
    if not stat.S_ISDIR(before.st_mode) or not stat.S_ISDIR(root_before.st_mode):
        raise ValueError("invalid developer installation tree")
    published = read_json("published.json", dir_fd=owned)
    if published != {"version": VERSION, "sha256": digest}:
        raise ValueError("the developer installation was not durably published")
    receipt = read_json("installed.json", dir_fd=owned)
    if receipt["version"] != VERSION or receipt["sha256"] != digest:
        raise ValueError("stale developer installation format")
    files = receipt["required"]
    if (not isinstance(files, dict) or len(files) > FILE_LIMIT
            or len(files) != receipt["validation"]["files"]):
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
    # Known repair leftovers belong to this validated directory, never its
    # current SHA pathname after replacement.
    dev_retirement.clean_previous_fd(owned)
    # Another request may see the marker while its original publisher is
    # cancelled in fsync. Complete that metadata sync before accepting reuse.
    os.fsync(owned)
    after = os.stat(directory, follow_symlinks=False)
    root_after = os.stat(root, follow_symlinks=False)
    if ((before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
            or (root_before.st_dev, root_before.st_ino) != (root_after.st_dev, root_after.st_ino)):
        raise ValueError("developer installation was replaced during validation")
    return receipt["validation"], root


def directory_fingerprint(path):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("installed content parent is not a directory")
    return [st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino]


def cache_files(root):
    """Keep required file and parent metadata for same-process reuse checks."""
    directory = os.path.dirname(root)
    receipt = os.path.join(directory, "installed.json")
    required = read_json(receipt)["required"]
    if (not isinstance(required, dict) or len(required) > FILE_LIMIT
            or any(not validate.mf.path_inside(name) for name in required)):
        raise ValueError("invalid developer installation cache metadata")
    result = {os.path.join(root, *name.split("/")): value for name, value in required.items()}
    result[receipt] = fingerprint(receipt)
    published = os.path.join(directory, "published.json")
    result[published] = fingerprint(published)
    parents = {directory, root}
    for name in list(result):
        parent = os.path.dirname(name)
        while parent != directory:
            parents.add(parent)
            parent = os.path.dirname(parent)
    for parent in parents:
        result[parent] = directory_fingerprint(parent)
    return result


def cache_valid(files):
    try:
        return all((directory_fingerprint(path) if stat.S_ISDIR(value[1]) else fingerprint(path)) == value
                   for path, value in files.items())
    except (OSError, ValueError):
        return False


def reuse(base, path, key, borrower=None):
    try:
        record = read_json(locator(base, path))
        if record["version"] != VERSION or record["source"] != list(key):
            return None
        if borrower is not None:
            borrower.hold(record["sha256"])
        return checked_install(base, record["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def required_files(path, root, validation):
    with zipfile.ZipFile(path) as archive:
        names = {i.filename for i in archive.infolist() if not i.is_dir()}
    if len(names) > FILE_LIMIT or len(names) != validation["files"]:
        raise OSError("the developer cart exceeds the installed file count bound")
    return {name: fingerprint(os.path.join(root, *name.split("/"))) for name in sorted(names)}


def receipt_storage_bound(path, validation):
    """Reserve metadata storage from the actual archive names and file count."""
    with zipfile.ZipFile(path) as archive:
        names = [i.filename for i in archive.infolist() if not i.is_dir()]
    if len(names) > FILE_LIMIT or len(names) != validation["files"]:
        raise OSError("the developer cart exceeds the installed file count bound")
    size = 4096 + len(json.dumps(validation, ensure_ascii=False).encode())
    size += sum(len(json.dumps(name, ensure_ascii=False).encode()) + 128 for name in names)
    if size > INSTALL_RECEIPT_LIMIT:
        raise OSError("the developer installation receipt exceeds its bound")
    return size


def prepare(base, path, key, caps, reserve, progress, publish, report, borrower=None):
    dev_retirement.ensure_retirement(base)
    owned = borrower is None
    borrower = borrower or Borrower(base)
    recoveries = dev_retirement.retirement_snapshot(base)
    try:
        progress()
        # Recover only intents that predate this request. A later cancellation
        # keeps this request's previous installation until the next recovery.
        dev_retirement.retire_pending(base, recover=True, recovery_paths=recoveries)
        return prepare_borrowed(base, path, key, caps, reserve, progress, publish, report, borrower)
    finally:
        if owned:
            borrower.close()


def prepare_borrowed(base, path, key, caps, reserve, progress, publish, report, borrower):
    """Prepare off the control loop. publish guards each visible rename.

    A stale worker may leave a complete, unreferenced immutable installation.
    It cannot change the source locator or launch a game after cancellation.
    """
    started = time.monotonic()
    progress()
    cached = reuse(base, path, key, borrower)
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
    borrower.hold(digest)
    try:
        existing = checked_install(base, digest)
    except (OSError, ValueError, KeyError, TypeError):
        existing = None
    if not existing:
        free = shutil.disk_usage(base).free
        required = (validation["unpacked_total"] + validation["files"] * 4096
                    + reserve + receipt_storage_bound(path, validation))
        report(phase="space", required_bytes=required, available_bytes=free,
               replacement_bytes=validation["unpacked_total"], archive_bytes=validation["size"])
        if free < required:
            raise OSError("not enough storage to install the developer cart beside existing content")
    staging = tempfile.mkdtemp(prefix=".prepare-", dir=base)
    owned_directory = None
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
            write_json(os.path.join(staging, "publication.pending"),
                       {"version": VERSION, "sha256": digest})
            owned_directory = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                      | getattr(os, "O_NOFOLLOW", 0))
            sync_dir(staging)
            progress()
            dev_retirement.candidate(base, digest)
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
            # Commit only this request's directory after both parent syncs.
            # A cancelled worker cannot mark or clean a newer SHA candidate.
            publish(lambda: os.replace("publication.pending", "published.json",
                                       src_dir_fd=owned_directory, dst_dir_fd=owned_directory))
            os.fsync(owned_directory)
            root = os.path.join(target, "root")
            dev_retirement.clean_previous_fd(owned_directory)
        progress()
        # A unique temporary receipt belongs only to this preparation.
        fd, pending = tempfile.mkstemp(prefix=".receipt-", dir=sources)
        os.close(fd)
        os.unlink(pending)
        try:
            write_json(pending, {"version": VERSION, "source": list(key), "sha256": digest})
            retirement = dev_retirement.ticket(base, locator(base, path), digest)
            publish(lambda: dev_retirement.note_locator(
                base, lambda: os.replace(pending, locator(base, path))))
            sync_dir(sources)
            progress()
            dev_retirement.ready(retirement)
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
        if owned_directory is not None:
            os.close(owned_directory)
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
