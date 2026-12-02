"""Assemble a deterministic developer cart from staged blobs and a committed install."""

import contextlib
import copy
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from types import SimpleNamespace

from library import dev_archive, dev_install, validate
from runner import manifest, pack


STAGE = re.compile(r"\.push-[0-9a-f]{16}\.delta\.tmp")
DIGEST = re.compile(r"[0-9a-f]{64}")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _read(stage, name, limit):
    with dev_install.regular_at(stage, name) as (_, _, source):
        st = os.fstat(source.fileno())
        if st.st_size > limit:
            raise ValueError(f"{name} exceeds its size bound")
        raw = source.read(st.st_size + 1)
        if len(raw) != st.st_size or os.fstat(source.fileno()).st_ctime_ns != st.st_ctime_ns:
            raise ValueError(f"{name} changed during reading")
        return raw


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field in delta file index")
    return result


def _index(raw, caps):
    files = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(files, dict) or len(files) > caps["entries"]:
        raise ValueError("invalid delta file index")
    infos = []
    for name, item in files.items():
        if (not manifest.path_inside(name) or not isinstance(item, dict)
                or set(item) != {"sha256", "size", "mode"}
                or not isinstance(item["sha256"], str) or not DIGEST.fullmatch(item["sha256"])
                or type(item["size"]) is not int or item["size"] < 0
                or type(item["mode"]) is not int or item["mode"] not in (0o644, 0o755)):
            raise ValueError("invalid delta file descriptor")
        info = pack.stored_info(name, item["size"], item["mode"])
        info.header_offset = 0
        infos.append(info)
    _, total = validate._check_entries(infos, caps)
    _, dirs = validate._check_tree(infos)
    if total > caps["cart_bytes"]:
        raise ValueError("stored files exceed cartridge size bound")
    return files, dirs, total


def _reusable(base, target, borrower, stack):
    record = dev_install.locator_record(base, target)
    if not record:
        return None, {}
    digest = record["sha256"]
    borrower.hold(digest)
    home = os.path.join(base, ".installed-v1")
    directory = os.path.join(home, digest)
    try:
        def directory_fd(name, parent=None):
            fd = os.open(name, DIRECTORY, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd
        installs = directory_fd(".installed-v1", directory_fd(base))
        owned = directory_fd(digest, installs)
        root = directory_fd("root", owned)
        receipt, _ = dev_install.checked_receipt(directory, digest, owned)
        if not os.path.samestat(os.fstat(root), os.stat("root", dir_fd=owned, follow_symlinks=False)):
            raise ValueError("installed tree changed during validation")
        # Legacy receipts cannot survive a hardlink changing their ctime.
        # Leave their inodes untouched and obtain those files from the client.
        names = {}
        for name, sha in receipt.get("content_sha256", {}).items():
            size, mode, _, _ = receipt["required"][name]
            names[(sha, size, stat.S_IMODE(mode))] = (
                name, receipt["required"][name], receipt.get("content_crc32", {}).get(name))
        return root, names
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}


def _identity(item):
    return item["sha256"], item["size"], item["mode"]


def _hash_range(stream, start, end, digest, progress):
    stream.seek(start)
    while stream.tell() < end:
        progress()
        chunk = stream.read(min(validate.MiB, end - stream.tell()))
        if not chunk:
            raise ValueError("truncated reconstructed archive")
        digest.update(chunk)


def _write_entry(stage, prior, prior_name, prior_mode, prior_fp, prior_crc, path, info, item,
                 archive, out, archive_hash, progress):
    target = os.path.join(path, info.filename)
    sha, size, mode = _identity(item)
    source_dir, source_name = (prior, prior_name) if prior_name else (stage, sha)
    with dev_install.regular_at(source_dir, source_name) as (parent, leaf, source):
        before = os.fstat(source.fileno())
        if before.st_size != size or (prior_name and stat.S_IMODE(before.st_mode) != prior_mode):
            raise ValueError(f"{info.filename}: source size or mode changed")
        link = prior_mode == mode
        with contextlib.ExitStack() as stack:
            copy_file = None
            if link:
                # Check the held committed file before creating a link, and
                # hash through the held fd after link() changes its ctime.
                if [before.st_size, before.st_mode, before.st_mtime_ns, before.st_ctime_ns] != prior_fp:
                    h = hashlib.sha256()
                    while chunk := source.read(validate.MiB):
                        progress()
                        h.update(chunk)
                    if h.hexdigest() != sha:
                        raise ValueError(f"{info.filename}: installed source digest changed")
                    source.seek(0)
                os.link(leaf, target, src_dir_fd=parent, follow_symlinks=False)
                before = os.fstat(source.fileno())
                if not os.path.samestat(before, os.stat(target, follow_symlinks=False)):
                    raise ValueError(f"{info.filename}: installed source was replaced")
            else:
                copy_file = stack.enter_context(open(target, "xb"))

            h = hashlib.sha256()
            with archive.open(info, "w", force_zip64=size >= (1 << 31)) as member:
                # zipfile patches CRC/size in the local header on close. For
                # borrowed content its previously validated CRC lets us hash the
                # final header and data in order while reading the source once.
                if prior_crc is not None:
                    header = copy.copy(info)
                    header.CRC = prior_crc
                    header.compress_size = size
                    zip64 = len(header.FileHeader(False)) != out.tell() - info.header_offset
                    archive_hash.update(header.FileHeader(zip64))
                left = size
                while left:
                    progress()
                    chunk = source.read(min(validate.MiB, left))
                    if not chunk:
                        raise ValueError(f"{info.filename}: truncated blob")
                    h.update(chunk)
                    member.write(chunk)
                    if prior_crc is not None:
                        archive_hash.update(chunk)
                    if copy_file is not None:
                        copy_file.write(chunk)
                    left -= len(chunk)
            if prior_crc is None:
                _hash_range(out, info.header_offset, out.tell(), archive_hash, progress)
            elif info.CRC != prior_crc:
                raise ValueError(f"{info.filename}: installed CRC changed")
            after = os.fstat(source.fileno())
            if (before.st_ctime_ns != after.st_ctime_ns or h.hexdigest() != sha
                    or after.st_size != size or (prior_name and stat.S_IMODE(after.st_mode) != prior_mode)):
                raise ValueError(f"{info.filename}: blob changed or SHA-256 mismatch")
            if copy_file is not None:
                copy_file.flush()
                os.fchmod(copy_file.fileno(), mode)
                os.fsync(copy_file.fileno())
                after = os.fstat(copy_file.fileno())
            return [after.st_size, after.st_mode, after.st_mtime_ns, after.st_ctime_ns]


def prepare(stack, base, target, stage_path, expected_sha256, caps, reserve, borrower,
            progress, plan_only):
    stage = os.open(stage_path, DIRECTORY)
    stack.callback(os.close, stage)
    files, dirs, total = _index(_read(stage, "files.json", dev_install.RECEIPT_LIMIT), caps)
    sidecar = _read(stage, "manifest.json", min(manifest.MANIFEST_MAX, caps["manifest_bytes"]))
    obj = manifest.loads(sidecar)
    man = manifest.Manifest(obj)
    manifest.pack_catalog(obj, "https://publisher.invalid/", allow_http=True)
    man.check_files((name, item["size"]) for name, item in files.items())
    if files[man.program]["mode"] != 0o755:
        raise ValueError("delta executable must have mode 0755")
    commit = obj.get("cart")
    if (not isinstance(commit, dict) or type(commit.get("size")) is not int
            or not 0 < commit["size"] <= caps["cart_bytes"]
            or not isinstance(commit.get("sha256"), str) or not DIGEST.fullmatch(commit["sha256"])):
        raise ValueError("invalid delta sidecar cart descriptor")
    # The two ZIP headers and filenames per member, and the ordinary end
    # record. ZIP64 can add bytes to this minimum. Bound allocation using the
    # upper bound even if a client understates the ZIP64 overhead.
    minimum = total + sum(76 + 2 * len(name.encode()) for name in files) + 22
    if commit["size"] < minimum:
        raise ValueError("declared cart size is smaller than its stored files and ZIP headers")
    # dev_install.prepare verifies the same combined SHA against the actual
    # reconstructed archive before publication.
    identity = f"{commit['sha256']}:{hashlib.sha256(sidecar).hexdigest()}".encode("ascii")
    if hashlib.sha256(identity).hexdigest() != expected_sha256:
        raise ValueError("delta sidecar does not match the requested SHA-256")
    prior, reusable = _reusable(base, target, borrower, stack)
    # A metadata-only edit can copy the held file locally, with the new
    # mode applied to a private inode. Prefer a hardlink when modes match.
    by_content = {(sha, size): (record, mode) for (sha, size, mode), record in reusable.items()}
    sources = {}
    missing = set()
    copied = 0
    for name, item in files.items():
        sha, size, mode = _identity(item)
        match = reusable.get((sha, size, mode))
        source, prior_mode = (match, mode) if match else by_content.get((sha, size), (None, None))
        sources[name] = (source[0], prior_mode, source[1], source[2]) if source else (None,) * 4
        if source is None:
            missing.add(sha)
        if prior_mode != mode:
            copied += size
    if plan_only:
        return sorted(missing)

    os.makedirs(base, exist_ok=True)
    fresh = stack.enter_context(tempfile.TemporaryDirectory(prefix=".prepare-", dir=base))
    carts_dir = os.path.dirname(target)
    artifacts = stack.enter_context(tempfile.TemporaryDirectory(prefix=".push-", suffix=".tmp", dir=carts_dir))
    archive_path = os.path.join(artifacts, "cart.cmx")
    manifest_path = manifest.sidecar_path(archive_path)
    root = os.path.join(fresh, "root")
    archive_bytes = minimum + len(files) * 64 + 128 + len(sidecar)
    tree_bytes = copied + 4096 * (len(files) + len(dirs) + 1)
    if os.stat(base).st_dev == os.stat(carts_dir).st_dev:
        tree_bytes += archive_bytes
    def enough_space():
        return (shutil.disk_usage(base).free >= reserve + tree_bytes
                and shutil.disk_usage(carts_dir).free >= reserve + archive_bytes)

    if not enough_space():
        dev_archive.discard_spare(carts_dir)
        if not enough_space():
            raise OSError("not enough storage to stage the developer cart")
    for name in ["", *sorted(dirs)]:
        directory = os.path.join(root, name)
        os.mkdir(directory, 0o755)
        os.chmod(directory, 0o755)
    fingerprints = {}
    archive_hash = hashlib.sha256()
    crcs = {}
    read_for_hash = 0
    with dev_archive.private_output(archive_path, target, bool(reusable)) as out:
        writer = dev_archive.PatchWriter(out)
        with zipfile.ZipFile(writer, "w") as archive:
            for name, item in files.items():
                progress()
                info = pack.stored_info(name, item["size"], item["mode"])
                fingerprints[name] = _write_entry(
                    stage, prior, *sources[name], root, info, item, archive, out, archive_hash, progress)
                crcs[name] = info.CRC
                if sources[name][3] is None:
                    read_for_hash += out.tell() - info.header_offset
            directory_offset = out.tell()
        out.flush()
        if out.tell() != commit["size"]:
            raise ValueError("reconstructed cart size differs from its sidecar")
        out.truncate()
        read_for_hash += out.tell() - directory_offset
        _hash_range(out, directory_offset, out.tell(), archive_hash, progress)
        if archive_hash.hexdigest() != commit["sha256"]:
            raise ValueError("reconstructed cart SHA-256 differs from its sidecar")
        os.fsync(out.fileno())
        archive_stat = os.fstat(out.fileno())
        if not os.path.exists(target):
            dev_archive.seed_spare(out, target, reserve + tree_bytes, progress)
    with open(manifest_path, "xb") as out:
        out.write(sidecar)
        out.flush()
        os.fsync(out.fileno())
        manifest_stat = os.fstat(out.fileno())
    writer_key = (*dev_install.stat_key(archive_stat), *dev_install.stat_key(manifest_stat))
    if dev_install.source_key(archive_path, manifest_path) != writer_key:
        raise ValueError("reconstructed cart changed during staging")
    for name in sorted(dirs, reverse=True):
        dev_install.sync_dir(os.path.join(root, name))
    dev_install.sync_dir(root)
    candidate = SimpleNamespace(root=root, copied_bytes=copied, fingerprints=fingerprints,
                                source_key=writer_key,
                                digest=expected_sha256, crcs=crcs,
                                archive_bytes_written=writer.bytes_written,
                                archive_bytes_compared=writer.bytes_compared,
                                archive_bytes_read_for_hash=read_for_hash,
                                source_bytes_hashed=total,
                                hashes={name: item["sha256"] for name, item in files.items()})
    return archive_path, manifest_path, candidate
