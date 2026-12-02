"""Assemble a deterministic developer cart from staged blobs and a committed install."""

import collections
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
MAX_HASH_CHECKPOINTS = 512

EntryRecord = collections.namedtuple(
    "EntryRecord",
    ("offset", "end_offset", "filename", "sha256", "size", "mode", "crc32", "zip64"),
)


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


def _register_existing_entry(archive, out, info, offset, end_offset, size, crc32, zip64):
    """Register an unmodified stored member already present at offset in out."""
    info.header_offset = offset
    info.CRC = crc32
    info.compress_size = size
    info.file_size = size
    info.flag_bits = 0
    info.compress_type = zipfile.ZIP_STORED
    info.FileHeader(zip64)
    archive.filelist.append(info)
    archive.NameToInfo[info.filename] = info
    archive.start_dir = end_offset
    archive._didModify = True
    out.seek(end_offset)


def _link_from_prior(parent, leaf, source, target, before, sha, mode, size):
    """Hardlink a verified prior file under F_RDLCK so ctime changes stay cached."""
    with dev_archive.hold_read_lease(source.fileno()) as intact:
        leased = intact() and dev_archive.inode_identity(os.fstat(source.fileno())) == dev_archive.inode_identity(before)
        os.link(leaf, target, src_dir_fd=parent, follow_symlinks=False)
        after = os.fstat(source.fileno())
        if not os.path.samestat(after, os.stat(target, follow_symlinks=False)):
            raise ValueError(f"{leaf}: installed source was replaced")
        if leased and intact() and after.st_size == size and after.st_mtime_ns == before.st_mtime_ns and stat.S_IMODE(after.st_mode) == mode:
            dev_archive.record_verified_inode(after, sha)
            return after, True
        return after, False


def _write_entry(stage, prior, prior_name, prior_mode, prior_fp, prior_crc, path, info, item,
                 archive, out, archive_hash, progress,
                 prefix_entry=None, prefix_hash=None, previous_size=0):
    target = os.path.join(path, info.filename)
    sha, size, mode = _identity(item)
    source_dir, source_name = (prior, prior_name) if prior_name else (stage, sha)
    with dev_install.regular_at(source_dir, source_name) as (parent, leaf, source):
        before = os.fstat(source.fileno())
        if before.st_size != size or (prior_name and stat.S_IMODE(before.st_mode) != prior_mode):
            raise ValueError(f"{info.filename}: source size or mode changed")
        link = prior_mode == mode
        fp_matches = (
            prior_name is not None
            and [before.st_size, before.st_mode, before.st_mtime_ns, before.st_ctime_ns] == prior_fp
        )

        # Fast path A: verified unmodified spare prefix + saved SHA-256 state.
        # Reads 0 bytes from prior, 0 bytes from spare, and hashes 0 bytes.
        if prefix_entry is not None and prefix_hash is not None and link and fp_matches:
            after, leased = _link_from_prior(parent, leaf, source, target, before, sha, mode, size)
            if leased:
                _register_existing_entry(
                    archive, out, info, prefix_entry.offset, prefix_entry.end_offset,
                    size, prefix_entry.crc32, prefix_entry.zip64,
                )
                return (
                    [after.st_size, after.st_mode, after.st_mtime_ns, after.st_ctime_ns],
                    prefix_hash.copy(),
                    prefix_entry,
                    prefix_entry.end_offset - prefix_entry.offset,
                    0,
                )
            # Without a kernel read lease (e.g. a non-lease filesystem or
            # concurrent writer), unlink and fall through to content hashing.
            os.unlink(target)
            before = os.fstat(source.fileno())

        # Fast path B: single-pass spare verification (works even after a
        # supervisor restart when no in-memory hash checkpoint exists).
        if link and fp_matches and prior_crc is not None and previous_size > 0:
            zip64 = (size >= (1 << 31)) or (size * 1.05 > zipfile.ZIP64_LIMIT)
            header = copy.copy(info)
            header.CRC = prior_crc
            header.compress_size = size
            header.file_size = size
            header.flag_bits = 0
            hdr = header.FileHeader(zip64)
            offset = out.tell()
            data_start = offset + len(hdr)
            end_offset = data_start + size
            if end_offset <= previous_size and os.pread(out.fileno(), len(hdr), offset) == hdr:
                cand_hash = archive_hash.copy()
                cand_hash.update(hdr)
                h = hashlib.sha256()
                pos = data_start
                while pos < end_offset:
                    progress()
                    chunk = os.pread(out.fileno(), min(validate.MiB, end_offset - pos), pos)
                    if not chunk:
                        break
                    h.update(chunk)
                    cand_hash.update(chunk)
                    pos += len(chunk)
                if pos == end_offset and h.hexdigest() == sha:
                    after, leased = _link_from_prior(parent, leaf, source, target, before, sha, mode, size)
                    if leased:
                        _register_existing_entry(
                            archive, out, info, offset, end_offset, size, prior_crc, zip64,
                        )
                        rec = EntryRecord(offset, end_offset, info.filename, sha, size, mode, prior_crc, zip64)
                        return (
                            [after.st_size, after.st_mode, after.st_mtime_ns, after.st_ctime_ns],
                            cand_hash,
                            rec,
                            end_offset - offset,
                            size,
                        )
                    os.unlink(target)
                    before = os.fstat(source.fileno())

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
                before, _ = _link_from_prior(parent, leaf, source, target, before, sha, mode, size)
            else:
                copy_file = stack.enter_context(open(target, "xb"))

            h = hashlib.sha256()
            zip64 = False
            with archive.open(info, "w", force_zip64=size >= (1 << 31)) as member:
                # zipfile patches CRC/size in the local header on close. For
                # borrowed content its previously validated CRC lets us hash the
                # final header and data in order while reading the source once.
                zip64 = len(info.FileHeader(False)) != out.tell() - info.header_offset
                if prior_crc is not None:
                    header = copy.copy(info)
                    header.CRC = prior_crc
                    header.compress_size = size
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
            end_offset = out.tell()
            if prior_crc is None:
                _hash_range(out, info.header_offset, end_offset, archive_hash, progress)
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
            rec = EntryRecord(info.header_offset, end_offset, info.filename, sha, size, mode, info.CRC, zip64)
            return ([after.st_size, after.st_mode, after.st_mtime_ns, after.st_ctime_ns],
                    archive_hash, rec, 0, size)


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
    reused_bytes = 0
    hashed_bytes = 0
    new_entries = []
    new_hash_states = {}
    with dev_archive.private_output(archive_path, target, bool(reusable)) as out:
        spare_plan = dev_archive.take_plan(out)
        prefix_intact = spare_plan is not None
        writer = dev_archive.PatchWriter(out)
        with zipfile.ZipFile(writer, "w") as archive:
            for idx, (name, item) in enumerate(files.items()):
                progress()
                info = pack.stored_info(name, item["size"], item["mode"])
                prefix_entry = None
                prefix_hash = None
                if prefix_intact and idx < len(spare_plan.entries):
                    cand = spare_plan.entries[idx]
                    prior_name, _, _, prior_crc = sources[name]
                    if (prior_name is not None and prior_crc is not None
                            and cand.offset == out.tell()
                            and cand.filename == name
                            and cand.sha256 == item["sha256"]
                            and cand.size == item["size"]
                            and cand.mode == item["mode"]
                            and cand.crc32 == prior_crc
                            and cand.end_offset in spare_plan.hash_states):
                        prefix_entry = cand
                        prefix_hash = spare_plan.hash_states[cand.end_offset]
                    else:
                        prefix_intact = False
                else:
                    prefix_intact = False
                fp, archive_hash, rec, reused, hashed = _write_entry(
                    stage, prior, *sources[name], root, info, item, archive, out, archive_hash, progress,
                    prefix_entry, prefix_hash, writer.previous_size)
                fingerprints[name] = fp
                crcs[name] = info.CRC
                reused_bytes += reused
                hashed_bytes += hashed
                if reused == 0 and sources[name][3] is None:
                    read_for_hash += out.tell() - info.header_offset
                if len(new_entries) < MAX_HASH_CHECKPOINTS:
                    new_entries.append(rec)
                    new_hash_states[rec.end_offset] = archive_hash.copy()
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
        plan = dev_archive.ArchivePlan(new_entries, new_hash_states)
        dev_archive.record_plan(archive_stat, plan)
        if not os.path.exists(target):
            dev_archive.seed_spare(out, target, reserve + tree_bytes, progress, plan=plan)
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
                                archive_bytes_reused=reused_bytes,
                                archive_bytes_read_for_hash=read_for_hash,
                                source_bytes_hashed=hashed_bytes,
                                hashes={name: item["sha256"] for name, item in files.items()})
    return archive_path, manifest_path, candidate
