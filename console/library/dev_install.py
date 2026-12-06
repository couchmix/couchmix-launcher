"""Durable developer installations using the normal cart validator and extractor.

Only supervisor-owned metadata identifies a reusable installation. Source stat
fields are freshness hints; the archive digest and format own its identity.
"""

import contextlib
import functools
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
import zipfile

from library import dev_archive, dev_publication, dev_retirement, validate
from library.dev_publication import locator, sync_dir
from runner import cart_prefix, manifest as mf

_publish_lock = threading.Lock()
# Only the final source publication is serialized. Validation, extraction and
# install-tree publication can proceed concurrently on worker threads.
_source_commit_lock = threading.Lock()

Borrower = dev_retirement.Borrower
set_retirement = dev_retirement.set_retirement
retire_pending = dev_retirement.retire_pending
retirement_snapshot = dev_retirement.retirement_snapshot
recover_publications = dev_publication.recover

VERSION = 1
RECEIPT_LIMIT = 8 * validate.MiB
FILE_LIMIT = validate.CAPS["entries"]
# JSON can expand each ZIP pathname byte into a six-byte escape. Stat fields
# need at most 128 bytes per regular file under the existing integer bounds.
INSTALL_RECEIPT_LIMIT = (2 * RECEIPT_LIMIT + 6 * validate.CAPS["directory_bytes"]
                         + FILE_LIMIT * 128)


def receipt_limit(path):
    return (INSTALL_RECEIPT_LIMIT if os.path.basename(os.fsdecode(path)) == "installed.json"
            else RECEIPT_LIMIT)


STAGED_PREFIX = ".push-"
STAGED_SUFFIX = ".tmp"
ADDON_NOT_YET = "add-ons can't be run as dev carts yet: add it to its game from a link instead"


def stale_preparations(base, carts_dir=None):
    """Snapshot abandoned paths before the supervisor accepts new requests."""
    paths = []
    if os.path.isdir(base):
        paths.extend(os.path.join(base, name) for name in os.listdir(base) if name.startswith(".prepare-"))
        sources = os.path.join(base, ".installed-v1", "sources")
        if os.path.isdir(sources):
            paths.extend(os.path.join(sources, name) for name in os.listdir(sources)
                         if name.startswith(".receipt-"))
    if carts_dir and os.path.isdir(carts_dir):
        paths.extend(os.path.join(carts_dir, name) for name in os.listdir(carts_dir)
                     if name.startswith(STAGED_PREFIX) and name.endswith(STAGED_SUFFIX))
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


def stat_key(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def source_key(path, manifest_path=None):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISREG(st.st_mode):
        raise OSError("the developer cart must be a regular file")
    mpath = manifest_path or mf.sidecar_path(path)
    mst = os.stat(mpath, follow_symlinks=False)
    if not stat.S_ISREG(mst.st_mode):
        raise OSError("the developer cart manifest (.cmx.json) must be a regular file")
    return (*stat_key(st), *stat_key(mst))


def cart_digest(path, manifest_path=None, progress=None):
    """Combined SHA-256 content identity of a .cmx archive and its .cmx.json manifest."""
    mpath = manifest_path or mf.sidecar_path(path)
    cmx_sha = validate.sha256_file(path, progress=progress)
    man_sha = validate.sha256_file(mpath)
    return hashlib.sha256(f"{cmx_sha}:{man_sha}".encode("ascii")).hexdigest()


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
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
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


@contextlib.contextmanager
def regular_at(root_fd, name):
    """Pin each directory and the leaf. Never follow symlinks or block on a FIFO."""
    parts = name.split("/")
    parent = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(leaf, "rb") as source:
            if not stat.S_ISREG(os.fstat(leaf).st_mode):
                raise ValueError("installed content is not a regular file")
            yield parent, parts[-1], source
    finally:
        os.close(parent)


def verified_fingerprint(path, expected, digest=None):
    current = fingerprint(path)
    if current == expected:
        return current
    # Link creation and retirement change ctime on *both* installs. Only
    # content-aware receipts can distinguish that from a same-size edit
    # whose mtime was restored. Whole-archive receipts keep their strict stat check.
    if digest is None or current[:3] != expected[:3]:
        return None
    # Cache only an identity whose bytes we have actually rehashed. Unlinking
    # the retired generation changes ctime once. Future launches can reuse
    # that exact inode version without weakening the original on-disk receipt.
    st = os.stat(path, follow_symlinks=False)
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns)
    if list(identity[2:5]) != expected[:3]:
        return None
    if dev_archive.is_verified_inode(identity, digest) or _matches_relinked(path, identity, digest):
        return list(identity[2:])
    return None


@functools.lru_cache(maxsize=FILE_LIMIT)
def _matches_relinked(path, identity, digest):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(fd)
        if ((before.st_dev, before.st_ino, before.st_size, before.st_mode,
             before.st_mtime_ns, before.st_ctime_ns) != identity or not stat.S_ISREG(before.st_mode)):
            return False
        h = hashlib.sha256()
        while chunk := source.read(validate.MiB):
            h.update(chunk)
        after = os.stat(path, follow_symlinks=False)
        return (os.path.samestat(before, after) and before.st_ctime_ns == after.st_ctime_ns
                and h.hexdigest() == digest)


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
    receipt, root = checked_receipt(directory, digest, owned)
    return receipt["validation"], root


def checked_receipt(directory, digest, owned):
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
    if program not in files:
        raise ValueError("incomplete developer installation receipt")
    manifest_fp = receipt.get("manifest_fp")
    if not isinstance(manifest_fp, list) or fingerprint(os.path.join(directory, "manifest.json")) != manifest_fp:
        raise ValueError("installed manifest changed; reinstall the developer cart")
    hashes = receipt.get("content_sha256", {})
    if (not isinstance(hashes, dict) or (hashes and hashes.keys() != files.keys())):
        raise ValueError("invalid developer content hash receipt")
    for name, expected in files.items():
        if not validate.mf.path_inside(name):
            raise ValueError("invalid developer installation path")
        # Reject symlink parents as well as symlink leaves.
        parent = root
        for component in name.split("/")[:-1]:
            parent = os.path.join(parent, component)
            if not stat.S_ISDIR(os.stat(parent, follow_symlinks=False).st_mode):
                raise ValueError("invalid installed content parent")
        verified = verified_fingerprint(os.path.join(root, *name.split("/")), expected, hashes.get(name))
        if not verified:
            raise ValueError("installed content changed; reinstall the developer cart")
        files[name] = verified  # Snapshot only; the published receipt remains immutable.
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
    return receipt, root


def directory_fingerprint(path):
    st = os.stat(path, follow_symlinks=False)
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("installed content parent is not a directory")
    return [st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino]


def cache_files(root):
    """Keep required file and parent metadata for same-process reuse checks."""
    directory = os.path.dirname(root)
    receipt = os.path.join(directory, "installed.json")
    metadata = read_json(receipt)
    required = metadata["required"]
    hashes = metadata.get("content_sha256", {})
    if (not isinstance(required, dict) or len(required) > FILE_LIMIT
            or any(not validate.mf.path_inside(name) for name in required)):
        raise ValueError("invalid developer installation cache metadata")
    result = {os.path.join(root, *name.split("/")): value + [hashes[name]] if name in hashes else value
              for name, value in required.items()}
    result[receipt] = fingerprint(receipt)
    manifest_file = os.path.join(directory, "manifest.json")
    result[manifest_file] = fingerprint(manifest_file)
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
        return all(directory_fingerprint(path) == value if stat.S_ISDIR(value[1])
                   else verified_fingerprint(path, value[:4], value[4] if len(value) == 5 else None)
                   for path, value in files.items())
    except (OSError, ValueError):
        return False


def locator_record(base, path):
    """Return the validated source locator dict for path, or None."""
    try:
        record = read_json(locator(base, path))
        if (record["version"] != VERSION
                or not isinstance(record.get("source"), list)
                or not isinstance(record.get("sha256"), str)
                or len(record["sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in record["sha256"])):
            return None
        return record
    except (OSError, ValueError, KeyError, TypeError):
        return None


def reuse(base, path, key, borrower=None):
    try:
        # A staged source is tentative until the cart, sidecar, and locator
        # commit together. Do not hand a tentative locator to a Play worker.
        with _source_commit_lock:
            record = read_json(locator(base, path))
        if record["version"] != VERSION or record["source"] != list(key):
            return None
        if borrower is not None:
            borrower.hold(record["sha256"])
        return checked_install(base, record["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def payload_names(path):
    """Metadata has already been validated and lives outside the installed game tree."""
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        with archive.open(infos[0]) as source:
            obj = mf.loads(source.read(mf.MANIFEST_MAX + 1))
        prefix_count = 2 if mf.Manifest(obj).cover in cart_prefix.COVERS else 1
        return [i.filename for i in infos[prefix_count:] if not i.is_dir()]


def required_files(path, root, validation):
    names = payload_names(path)
    if len(names) > FILE_LIMIT or len(names) != validation["files"]:
        raise OSError("the developer cart exceeds the installed file count bound")
    return {name: fingerprint(os.path.join(root, *name.split("/"))) for name in sorted(names)}


def receipt_storage_bound(path, validation):
    """Reserve metadata storage from the actual archive names and file count."""
    names = payload_names(path)
    if len(names) > FILE_LIMIT or len(names) != validation["files"]:
        raise OSError("the developer cart exceeds the installed file count bound")
    size = 4096 + len(json.dumps(validation, ensure_ascii=False).encode())
    size += sum(len(json.dumps(name, ensure_ascii=False).encode()) + 128 for name in names)
    if size > INSTALL_RECEIPT_LIMIT:
        raise OSError("the developer installation receipt exceeds its bound")
    return size


def _target_identity(target):
    """Return (dir_dev_ino, published_dev_ino) for target, or None elements if absent."""
    try:
        st = os.stat(target, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            return None, None
        dir_id = (st.st_dev, st.st_ino)
    except OSError:
        return None, None
    try:
        pst = os.stat(os.path.join(target, "published.json"), follow_symlinks=False)
        pub_id = (pst.st_dev, pst.st_ino) if stat.S_ISREG(pst.st_mode) else None
    except OSError:
        pub_id = None
    return dir_id, pub_id


def prepare(base, path, key, caps, reserve, progress, publish, report, borrower=None,
            target_path=None, promote=None, rollback=None, can_replace=None, expected_sha256=None,
            manifest_path=None, delta_candidate=None):
    dev_retirement.ensure_retirement(base)
    owned = borrower is None
    borrower = borrower or Borrower(base)
    recoveries = dev_retirement.retirement_snapshot(base)
    try:
        progress()
        # Recover only intents that predate this request. A later cancellation
        # keeps this request's previous installation until the next recovery.
        dev_retirement.retire_pending(base, recover=True, recovery_paths=recoveries)
        return prepare_borrowed(
            base, path, key, caps, reserve, progress, publish, report, borrower,
            target_path=target_path, promote=promote, rollback=rollback,
            can_replace=can_replace, expected_sha256=expected_sha256,
            manifest_path=manifest_path, delta_candidate=delta_candidate)
    finally:
        if owned:
            borrower.close()


def prepare_borrowed(base, path, key, caps, reserve, progress, publish, report, borrower,
                     target_path=None, promote=None, rollback=None, can_replace=None,
                     expected_sha256=None, manifest_path=None, delta_candidate=None):
    """Prepare off the control loop. publish guards each visible rename.

    A stale worker may leave a complete, unreferenced immutable installation.
    It cannot change the source locator or launch a game after cancellation.
    When promote is given, path is a staged archive that is validated and
    extracted before promote() atomically replaces target_path (and its sibling
    .cmx.json) and returns its post-promotion source_key. Any prior target_path
    and sibling .cmx.json are hard-linked aside and restored if commit fails or
    is cancelled before durable locator publication.
    """
    started = time.monotonic()
    locator_path = target_path or path
    mpath = manifest_path or mf.sidecar_path(path)
    progress()
    if promote is None:
        cached = reuse(base, locator_path, key, borrower)
        if cached:
            cached_sha = os.path.basename(os.path.dirname(cached[1]))
            if expected_sha256 is None or cached_sha == expected_sha256:
                report(phase="reuse", reused=True, sha256=cached_sha,
                       took_s=time.monotonic() - started, asset_install_bytes=0)
                return cached
    validation = validate.validate(path, manifest_path=mpath, caps=caps, full=False)
    progress()
    if validation["ok"] and validation["kind"] == "addon":
        # Data for a game, with nothing to run: testing one under its game
        # in developer mode is still to come.
        validation = {**validation, "ok": False, "reason": "bad_addon", "detail": ADDON_NOT_YET}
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
    if delta_candidate and delta_candidate.source_key == key:
        digest = delta_candidate.digest
    else:
        digest = cart_digest(path, manifest_path=mpath, progress=progress)
    hash_seconds = time.monotonic() - hashed
    progress()
    if expected_sha256 is not None and digest != expected_sha256:
        raise OSError("the developer cart digest did not match what was uploaded")
    borrower.hold(digest)
    target = os.path.join(home, digest)
    # Capture target and published.json identity BEFORE checked_install so a
    # peer publishing after our check cannot be mistaken for a broken prior tree.
    prior_identity = _target_identity(target)
    try:
        existing = checked_install(base, digest)
    except (OSError, ValueError, KeyError, TypeError):
        existing = None
    if not existing:
        free = shutil.disk_usage(base).free
        remaining = 0 if delta_candidate else validation["unpacked_total"] + validation["files"] * 4096
        required = remaining + reserve + receipt_storage_bound(path, validation) + mf.MANIFEST_MAX
        if delta_candidate:
            required += len(json.dumps([delta_candidate.hashes, delta_candidate.crcs], ensure_ascii=False).encode())
        if free < required:
            dev_archive.discard_spare(os.path.dirname(os.path.abspath(locator_path)))
            free = shutil.disk_usage(base).free
        report(phase="space", required_bytes=required, available_bytes=free,
               replacement_bytes=validation["unpacked_total"], archive_bytes=validation["size"])
        if free < required:
            raise OSError("not enough storage to install the developer cart beside existing content")
    staging = tempfile.mkdtemp(prefix=".prepare-", dir=base)
    owned_directory = None
    try:
        if existing:
            validation, root = existing
            extraction = {}
        else:
            root = os.path.join(staging, "root")
            extraction = {}
            try:
                if delta_candidate is None:
                    validate.extract(path, root, manifest_obj=validation["manifest"],
                                     progress=progress, metrics=extraction)
                else:
                    os.rename(delta_candidate.root, root)
                    extraction["bytes_written"] = delta_candidate.copied_bytes
                    extraction.update(archive_bytes_written=delta_candidate.archive_bytes_written,
                                      archive_bytes_compared=delta_candidate.archive_bytes_compared,
                                      archive_bytes_reused=delta_candidate.archive_bytes_reused,
                                      archive_bytes_read_for_hash=delta_candidate.archive_bytes_read_for_hash,
                                      source_bytes_hashed=delta_candidate.source_bytes_hashed)
            except BaseException:
                report(phase="failed", extraction=extraction, hash_s=hash_seconds,
                       validation_s=validation["took_s"], took_s=time.monotonic() - started)
                raise
            progress()
            staging_manifest = os.path.join(staging, "manifest.json")
            write_json(staging_manifest, validation["manifest"])
            receipt = {"version": VERSION, "sha256": digest, "validation": validation,
                       "manifest_fp": fingerprint(staging_manifest),
                       "required": (delta_candidate.fingerprints if delta_candidate
                                    else required_files(path, root, validation))}
            if delta_candidate:
                receipt["content_sha256"] = delta_candidate.hashes
                receipt["content_crc32"] = delta_candidate.crcs
                for name, fp in delta_candidate.fingerprints.items():
                    verified = verified_fingerprint(os.path.join(root, name), fp, delta_candidate.hashes[name])
                    if verified is None:
                        raise ValueError("installed content changed while building the delta candidate")
                    receipt["required"][name] = verified
            write_json(os.path.join(staging, "installed.json"), receipt)
            write_json(os.path.join(staging, "publication.pending"),
                       {"version": VERSION, "sha256": digest})
            owned_directory = os.open(staging, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                                      | getattr(os, "O_NOFOLLOW", 0))
            sync_dir(staging)
            progress()
            dev_retirement.candidate(base, digest)
            progress()
            adopted_peer = False

            def install():
                nonlocal adopted_peer
                with _publish_lock:
                    if os.path.lexists(target):
                        cur_identity = _target_identity(target)
                        # If a peer published this digest after our pre-check
                        # (new directory or newly committed published.json),
                        # or if an active game is using it, adopt instead of
                        # moving the live directory aside.
                        if (cur_identity[1] is not None and cur_identity != prior_identity) or (
                                can_replace is not None and not can_replace(target)):
                            adopted_peer = True
                            return
                        # Preserve the prior tree for rollback during repair.
                        os.replace(target, os.path.join(staging, "previous"))
                    try:
                        os.replace(staging, target)
                    except BaseException:
                        old = os.path.join(staging, "previous")
                        if os.path.lexists(old):
                            os.replace(old, target)
                        raise
            publish(install)
            if adopted_peer:
                os.close(owned_directory)
                owned_directory = None
                validation, root = checked_install(base, digest)
                existing = (validation, root)
            else:
                staging = None
                sync_dir(home)
                sync_dir(base)
                # Commit only this request's directory after both parent syncs.
                # A cancelled worker cannot mark or clean a newer SHA candidate.
                def commit_marker():
                    with _publish_lock:
                        os.replace("publication.pending", "published.json",
                                   src_dir_fd=owned_directory, dst_dir_fd=owned_directory)
                publish(commit_marker)
                os.fsync(owned_directory)
                root = os.path.join(target, "root")
                dev_retirement.clean_previous_fd(owned_directory)
        # A staged upload can still fail validation or time out here while the
        # prior source pair is playable. Finish these checks before committing.
        if promote is not None and not cache_valid(cache_files(root)):
            raise OSError("installed content changed during preparation; reinstall the developer cart")
        progress()
        with _source_commit_lock:
            _publish_source(base, locator_path, key, digest, borrower, promote,
                           publish, rollback, progress, recycle=delta_candidate is not None)
        report(phase="installed", reused=bool(existing), sha256=digest,
               took_s=time.monotonic() - started, validation_s=validation["took_s"],
               hash_s=hash_seconds, extraction=extraction,
               asset_install_bytes=0 if existing else extraction.get("bytes_written", validation["unpacked_total"]))
        return validation, root
    finally:
        if owned_directory is not None:
            os.close(owned_directory)
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)


def _publish_source(base, path, key, digest, borrower, promote, publish, rollback, progress, recycle=False):
    loc = locator(base, path)
    sources = os.path.dirname(loc)
    prior = locator_record(base, path)
    if prior and promote is not None:
        # A concurrent retirement pass can see the tentative locator. Keep
        # the prior install alive until undo or commit is durable.
        borrower.hold(prior["sha256"])
    if os.path.lexists(loc.removesuffix(".json") + ".undo"):
        raise OSError("an interrupted developer cart publication needs recovery")
    retirement = dev_retirement.ticket(base, loc, digest)
    promotion = None
    try:
        if promote is not None:
            promotion = dev_publication.begin(path, loc, key)

            def do_promote():
                nonlocal key
                promotion.check_targets()
                key = promote()
            publish(do_promote)
            sync_dir(os.path.dirname(os.path.abspath(path)))
        fd, pending = tempfile.mkstemp(prefix=".receipt-", dir=sources)
        os.close(fd)
        os.unlink(pending)
        try:
            write_json(pending, {"version": VERSION, "source": list(key), "sha256": digest})
            publish(lambda: dev_retirement.note_locator(base, lambda: os.replace(pending, loc)))
            sync_dir(sources)
            progress()
            dev_retirement.ready(retirement)
            if promotion is not None:
                promotion.commit(publish, recycle=recycle)
        finally:
            dev_publication.unlink(pending)
    except BaseException:
        if promotion is not None:
            def restore(operation):
                def apply():
                    dev_retirement.note_locator(base, operation)
                if rollback is None:
                    apply()
                else:
                    rollback(apply)
            promotion.undo(restore)
        raise
