"""Assemble a deterministic developer cart from staged blobs and a committed install."""

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import zipfile
from types import SimpleNamespace

from library import dev_install, validate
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
            names[(sha, size, stat.S_IMODE(mode))] = name
        return root, names
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}


def _identity(item):
    return item["sha256"], item["size"], item["mode"]


def _write_entry(stage, prior, prior_name, prior_mode, path, info, item, archive, progress):
    """Stream exactly the bytes used by the ZIP, while holding the source fd."""
    target = os.path.join(path, info.filename)
    sha, size, mode = _identity(item)
    source_dir, source_name = (prior, prior_name) if prior_name else (stage, sha)
    with dev_install.regular_at(source_dir, source_name) as (parent, leaf, source):
        before = os.fstat(source.fileno())
        if before.st_size != size:
            raise ValueError(f"{info.filename}: wrong size")
        if prior_name and stat.S_IMODE(before.st_mode) != prior_mode:
            raise ValueError(f"{info.filename}: installed file mode changed")
        link = prior_mode == mode
        with contextlib.ExitStack() as stack:
            copy = None
            if not link:
                copy = stack.enter_context(open(target, "xb"))
            h = hashlib.sha256()
            with archive.open(info, "w", force_zip64=size >= (1 << 31)) as member:
                left = size
                while left:
                    progress()
                    chunk = source.read(min(validate.MiB, left))
                    if not chunk:
                        raise ValueError(f"{info.filename}: truncated blob")
                    h.update(chunk)
                    member.write(chunk)
                    if copy is not None:
                        copy.write(chunk)
                    left -= len(chunk)
            after = os.fstat(source.fileno())
            if (before.st_ctime_ns != after.st_ctime_ns or h.hexdigest() != sha
                    or after.st_size != size or (prior_name and stat.S_IMODE(after.st_mode) != prior_mode)):
                raise ValueError(f"{info.filename}: blob changed or SHA-256 mismatch")
            if link:
                # Check the content through the open descriptor *before*
                # linking. Compare the new dentry to that descriptor to catch
                # a pathname replacement between open and link. The receipt
                # check uses the pre-link fingerprint, so it also verifies the
                # shared bytes after link() updates their ctime.
                os.link(leaf, target, src_dir_fd=parent, follow_symlinks=False)
                if not os.path.samestat(after, os.stat(target, follow_symlinks=False)):
                    raise ValueError(f"{info.filename}: installed file was replaced")
            else:
                copy.flush()
                os.fchmod(copy.fileno(), mode)
                os.fsync(copy.fileno())
                after = os.fstat(copy.fileno())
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
    by_content = {(sha, size): (name, mode) for (sha, size, mode), name in reusable.items()}
    sources = {}
    missing = set()
    copied = 0
    for name, item in files.items():
        sha, size, mode = _identity(item)
        match = reusable.get((sha, size, mode))
        source, prior_mode = (match, mode) if match else by_content.get((sha, size), (None, None))
        sources[name] = source, prior_mode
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
    if (shutil.disk_usage(base).free < reserve + tree_bytes
            or shutil.disk_usage(carts_dir).free < reserve + archive_bytes):
        raise OSError("not enough storage to stage the developer cart")
    for name in ["", *sorted(dirs)]:
        directory = os.path.join(root, name)
        os.mkdir(directory, 0o755)
        os.chmod(directory, 0o755)
    fingerprints = {}
    with open(archive_path, "xb") as out:
        with zipfile.ZipFile(out, "w") as archive:
            for name, item in sorted(files.items()):
                progress()
                info = pack.stored_info(name, item["size"], item["mode"])
                fingerprints[name] = _write_entry(
                    stage, prior, *sources[name], root, info, item, archive, progress)
        out.flush()
        if out.tell() != commit["size"]:
            raise ValueError("reconstructed cart size differs from its sidecar")
        os.fsync(out.fileno())
    with open(manifest_path, "xb") as out:
        out.write(sidecar)
        out.flush()
        os.fsync(out.fileno())
    for name in sorted(dirs, reverse=True):
        dev_install.sync_dir(os.path.join(root, name))
    dev_install.sync_dir(root)
    candidate = SimpleNamespace(root=root, copied_bytes=copied, fingerprints=fingerprints,
                                hashes={name: item["sha256"] for name, item in files.items()})
    return archive_path, manifest_path, candidate
