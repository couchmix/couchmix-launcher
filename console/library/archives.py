"""Extract a bounded native release into a private, newly created staging directory."""

import errno
import gzip
import os
import shutil
import stat
import struct
import tarfile
import zipfile
from pathlib import PurePosixPath

MAX_FILES = 32_768
MAX_UNPACKED = 2 << 30
MAX_DOWNLOAD = 1 << 30
RESERVE = 256 << 20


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
        self.remaining = MAX_UNPACKED
        self.available = shutil.disk_usage(root).free - RESERVE
        self.seen = set()
        self.paths = set()
        self.links = {}
        self.count = 0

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
            if size > self.remaining:
                raise ValueError("Game exceeds the unpacked size limit.")
            if size > self.available:
                raise OSError(errno.ENOSPC, "Insufficient space to unpack this game.")
            self.available -= size
            self.remaining -= size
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


def check_directory_size(source):
    # ZipFile eagerly allocates its whole central directory, including filenames.
    # This preflight rejects excessively large directories and unsupported split archives.
    with source.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - (65535 + 22)))
        tail = handle.read()
    start = tail.rfind(b"PK\x05\x06")
    if start < 0 or len(tail) < start + 22:
        raise ValueError("Invalid ZIP archive.")
    _, disk, start_disk, local_count, count, central_size, _, comment = struct.unpack_from("<4s4H2IH", tail, start)
    if (
        disk
        or start_disk
        or count != local_count
        or count > MAX_FILES
        or central_size > 8 << 20
        or start + 22 + comment != len(tail)
        or tail[max(0, start - 20) : start - 16] == b"PK\x06\x07"
    ):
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


def unpack(source, root, filename):
    extraction = Extraction(root)
    if filename.lower().endswith(".zip"):
        check_directory_size(source)
        with zipfile.ZipFile(source) as archive:
            for item in archive.infolist():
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
        with (
            gzip.open(source, "rb") as stream,
            tarfile.open(fileobj=stream, mode="r|", tarinfo=TarEntry) as archive,
        ):
            for item in archive:
                if archive.offset > MAX_UNPACKED + MAX_FILES * 1536 or item.sparse:
                    raise ValueError("Tar archive exceeds unpacked limits.")
                if item.isdir():
                    extraction.add(item.name, "dir", 0, False)
                elif item.issym() or item.islnk():
                    kind = "symlink" if item.issym() else "hardlink"
                    extraction.add(item.name, kind, 0, False, target=item.linkname)
                elif item.type in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    extraction.add(item.name, "file", item.size, item.mode & 0o111, archive.extractfile(item))
                else:
                    raise ValueError("Unsupported tar entry type.")
    extraction.finish()
