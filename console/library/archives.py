"""Extract a bounded game release into a private, newly created staging directory."""

import errno
import gzip
import os
import stat
import struct
import tarfile
import zipfile
from pathlib import PurePosixPath

from runner.saves import available_space

MAX_FILES = 32_768
ZIP_END = struct.Struct("<4s4H2IH")
ZIP64_LOCATOR = struct.Struct("<4sIQI")
ZIP64_END = struct.Struct("<4sQ2H2I4Q")


def relative(name):
    path = PurePosixPath(name)
    if (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or "\0" in name
        or len(name) > 4096
        or len(path.parts) > 64
        or any(len(p) > 255 for p in path.parts)
    ):
        raise ValueError("Invalid archive entry path.")
    return path


class Extraction:
    def __init__(self, root):
        self.root = root
        self.seen = set()
        self.paths = set()
        self.links = {}
        self.count = 0

    def require_space(self, size):
        if size > available_space(self.root):
            raise OSError(errno.ENOSPC, "Insufficient space to unpack this game.")

    def add(self, name, kind, size, executable, stream=None, target=None):
        self.count += 1
        if self.count > MAX_FILES or size < 0:
            raise ValueError("Too many or invalid archive entries.")
        rel = relative(name)
        if not rel.parts and kind == "dir":
            return
        if not rel.parts or rel in self.seen:
            raise ValueError("Duplicate or empty archive entry.")
        self.seen.add(rel)
        self.paths.update(rel.parents)
        self.paths.add(rel)
        if len(self.paths) - 1 > MAX_FILES:
            raise ValueError("Too many archive entries and implicit directories.")
        self.require_space(size)
        path = self.root / rel
        # Link entries are deferred, so no writer ever opens a path through one.
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == "dir":
            path.mkdir(exist_ok=True)
        elif kind in ("symlink", "hardlink"):
            if kind == "hardlink":
                # POSIX tar link targets are relative to the archive root.
                target = os.path.relpath(self.root / relative(target), path.parent)
            if (
                not target
                or len(target) > 4096
                or PurePosixPath(target).is_absolute()
                or "\\" in target
                or "\0" in target
            ):
                raise ValueError("Invalid archive symlink.")
            self.links[path] = target
        elif kind == "file":
            with path.open("xb") as out:
                left = size
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("Incomplete archive entry.")
                    if executable is None and left == size:
                        # ZIP tools on Windows omit Unix permissions. Restore the bit on
                        # scripts and ELF programs; the runner still validates their format.
                        executable = chunk.startswith((b"#!", b"\x7fELF"))
                    self.require_space(left)
                    out.write(chunk)
                    left -= len(chunk)
                if stream.read(1):
                    raise ValueError("Archive entry size mismatch.")
                os.fchmod(out.fileno(), 0o755 if executable else 0o644)
                out.flush()
                os.fsync(out.fileno())
        else:
            raise ValueError("Unsupported archive entry type.")

    def finish(self):
        for path, target in self.links.items():
            self.require_space(0)
            path.symlink_to(target)
        # A versioned shared library often has a SONAME symlink. Resolve the whole
        # chain before materializing aliases so the published tree has only regular
        # files and directories, as required by the runner and SSH sync protocol.
        targets = {link: link.resolve(strict=True) for link in self.links}
        for link, target in targets.items():
            if not target.is_relative_to(self.root.resolve()) or not target.is_file():
                raise ValueError("Archive symlink must point to a file inside the game directory.")
            link.unlink()
            os.link(target, link)
        for folder, _, _ in os.walk(self.root, topdown=False):
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        self.require_space(0)


def zip64_directory(handle, locator_at, locator):
    _, disk, offset, disks = ZIP64_LOCATOR.unpack(locator)
    last_start = locator_at - ZIP64_END.size
    if disk or disks != 1 or offset > last_start:
        raise ValueError("Invalid or split ZIP64 archive.")
    # The record can have extensible data after its fixed fields. A prepended
    # executable can shift the locator's relative offset; zipfile also accepts
    # the ordinary fixed-length record immediately before the locator.
    start = offset
    handle.seek(start)
    record = handle.read(ZIP64_END.size)
    if not record.startswith(b"PK\x06\x06"):
        start = last_start
        handle.seek(start)
        record = handle.read(ZIP64_END.size)
    (signature, size, _, _, disk, start_disk, local_count, count,
     central_size, central_offset) = ZIP64_END.unpack(record)
    if signature != b"PK\x06\x06" or start + 12 + size != locator_at or central_offset + central_size != offset:
        raise ValueError("Invalid ZIP64 directory.")
    return disk, start_disk, local_count, count, central_size


def check_directory_size(source):
    # ZipFile eagerly loads the central directory. Read only the standard end
    # records and at most one archive comment before admitting that allocation.
    with source.open("rb") as handle:
        file_size = handle.seek(0, os.SEEK_END)
        tail_start = handle.seek(max(0, file_size - ZIP_END.size - 65535))
        tail = handle.read()
        start = len(tail) - ZIP_END.size
        if tail[start : start + 4] != b"PK\x05\x06" or tail[-2:] != b"\0\0":
            start = tail.rfind(b"PK\x05\x06")
        if start < 0 or len(tail) - start < ZIP_END.size:
            raise ValueError("Invalid ZIP footer.")
        _, disk, start_disk, local_count, count, central_size, _, comment_size = ZIP_END.unpack_from(tail, start)
        if start + ZIP_END.size + comment_size != len(tail):
            raise ValueError("Invalid ZIP comment length.")
        locator_at = tail_start + start - ZIP64_LOCATOR.size
        if locator_at >= 0:
            handle.seek(locator_at)
            locator = handle.read(ZIP64_LOCATOR.size)
            if locator.startswith(b"PK\x06\x07"):
                disk, start_disk, local_count, count, central_size = zip64_directory(handle, locator_at, locator)
        if disk or start_disk or count != local_count or count > MAX_FILES or central_size > 8 << 20:
            raise ValueError("Unsupported or oversized ZIP directory.")


class TarEntry(tarfile.TarInfo):
    def _proc_member(self, tar):
        if self.type in (
            tarfile.GNUTYPE_LONGNAME,
            tarfile.GNUTYPE_LONGLINK,
            tarfile.XHDTYPE,
            tarfile.XGLTYPE,
            tarfile.SOLARIS_XHDTYPE,
        ):
            # tarfile reads supplemental headers in memory, before yielding an entry.
            total = getattr(tar, "metadata_bytes", 0) + self.size + 512
            if not 0 <= self.size <= 64 << 10 or total > 8 << 20:
                raise ValueError("Oversized tar entry metadata.")
            tar.metadata_bytes = total
        if self.type == tarfile.GNUTYPE_SPARSE:
            raise ValueError("Sparse files are unsupported.")
        return super()._proc_member(tar)

    def _proc_gnusparse_10(self, *args):
        # Reject the GNU 1.0 sparse map before tarfile consumes it from the data stream.
        raise ValueError("Sparse files are unsupported.")


def unpack(source, root, filename, *, allow_links=True):
    extraction = Extraction(root)
    if filename.lower().endswith(".zip"):
        check_directory_size(source)
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            extraction.require_space(sum(
                item.file_size for item in entries if not item.is_dir() and not stat.S_ISLNK(item.external_attr >> 16)
            ))
            for item in entries:
                if item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
                    raise ValueError("Unsupported ZIP compression method.")
                mode = item.external_attr >> 16
                if item.is_dir():
                    extraction.add(item.filename, "dir", 0, False)
                elif stat.S_ISLNK(mode) and item.file_size <= 4096:
                    with archive.open(item) as member:
                        target = member.read(4097)
                    if len(target) != item.file_size or len(target) > 4096:
                        raise ValueError("Invalid ZIP symlink size.")
                    extraction.add(item.filename, "symlink", 0, False, target=target.decode())
                elif stat.S_IFMT(mode) in (0, stat.S_IFREG):
                    executable = mode & 0o111 if item.create_system == 3 and mode else None
                    with archive.open(item) as stream:
                        extraction.add(item.filename, "file", item.file_size, executable, stream)
                else:
                    raise ValueError("Unsupported ZIP entry type.")
    else:
        # gzip.GzipFile bounds individual inflate calls (unlike tarfile's r|gz stream).
        payload_bytes = 0
        with (
            gzip.open(source, "rb") as stream,
            tarfile.open(fileobj=stream, mode="r|", tarinfo=TarEntry) as archive,
        ):
            for item in archive:
                if item.sparse is not None:
                    raise ValueError("Sparse files are unsupported.")
                regular = item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                if regular:
                    payload_bytes += item.size
                # archive.offset is the padded end of this member. Bound headers and
                # padding separately so files can use space freed during extraction.
                if archive.offset - payload_bytes > MAX_FILES * 1536:
                    raise ValueError("Oversized tar headers or padding.")
                if item.isdir():
                    extraction.add(item.name, "dir", 0, False)
                elif item.issym() or item.islnk():
                    kind = "symlink" if item.issym() else "hardlink"
                    extraction.add(item.name, kind, 0, False, target=item.linkname)
                elif regular:
                    extraction.add(item.name, "file", item.size, item.mode & 0o111, archive.extractfile(item))
                else:
                    raise ValueError("Unsupported tar entry type.")
    if extraction.links and not allow_links:
        raise ValueError("Web releases cannot contain links.")
    extraction.finish()
