"""A game's save directory, watched from outside the jail.

    w = SaveWatch(path, max_bytes)
    saved, over = w.poll()      # a few times a second
    files, dirs = w.sync()      # after a save: on the disk for good

saved: the directory changed since the last report and has stayed the same
for one poll since (a save written as a temporary file then renamed is one
save). over: a sentence when it holds more than max_bytes, or more than
SAVE_FILES_CAP files and directories: the game is ended for it.

sync() makes what changed since the last sync durable. The supervisor calls it once
a save has settled, from a thread beside its save watcher's (sync_loop),
so neither the game nor the watcher waits for the card. A sync the card
fails (EIO, ENOSPC) raises, once the rest is synced.
"""

from dataclasses import dataclass
import errno
import hashlib
import os
import re
import shutil
import stat
import threading
import time

SAVE_FILES_CAP = 10000


def runtime_file(parts):
    if parts == ("config", "pulse", "cookie"):
        return True
    # Godot projects may choose their own user directory under XDG_DATA_HOME.
    if len(parts) < 4 or parts[0] != "data":
        return False
    name = parts[-1]
    if parts[-2] == "logs":
        return re.fullmatch(r"godot(?:\d{4}-\d\d-\d\dT[\d.-]+)?\.log", name) is not None
    return (name.endswith(".cache") and ("shader_cache" in parts[2:-1]
            or (parts[-2] == "vulkan" and name.startswith("pipelines."))))


def save_entries(root, *, library=False):
    for folder, _, files in os.walk(root):
        relative = os.path.relpath(folder, root)
        parts = () if relative == "." else tuple(relative.split(os.sep))
        if library:
            # The storage view begins three directories above an individual save.
            parts = parts[3:]
        for name in files:
            yield os.path.join(folder, name), runtime_file((*parts, name))


def has_save(root):
    return any(not runtime for _, runtime in save_entries(root))

DATA_CAP = 16 << 30
DATA_FILES_CAP = 100_000
DATA_RESERVE = 256 << 20

SYNC_HISTORY_LIMIT = 16
SYNC_EVENT_LIMIT = 128
SYNC_PATH_LIMIT = 256


class SyncProgress:
    """Bounded observations, readable while the save worker waits in fsync."""

    def __init__(self):
        self.sync_id = 0
        self.operation_id = 0
        self.current = {}
        self.history = ()
        self.history_dropped = 0
        self.event_dropped = 0
        self.observer_failed = 0
        self.emitted = 0
        self.observer = None
        self.published = {"current": {}, "recent": (), "history_dropped": 0,
                          "event_dropped": 0, "observer_failed": 0}

    def begin(self, observer):
        self.sync_id += 1
        self.operation_id = 0
        self.history = ()
        self.history_dropped = self.event_dropped = self.observer_failed = self.emitted = 0
        self.observer = observer
        self.record("batch", "start", ".", boundary=True)

    def record(self, phase, event, path, *, boundary=False, **fields):
        if event == "start" and phase != "batch":
            self.operation_id += 1
        record = {"sync_id": self.sync_id,
                  "operation_id": 0 if phase == "batch" else self.operation_id,
                  "phase": phase, "event": event, "monotonic_ns": time.monotonic_ns(),
                  "thread_id": threading.get_native_id(), "path": path[:SYNC_PATH_LIMIT],
                  "path_truncated": len(path) > SYNC_PATH_LIMIT,
                  "path_sha256": hashlib.sha256(os.fsencode(path)).hexdigest(), **fields}
        self.current = record
        if len(self.history) == SYNC_HISTORY_LIMIT:
            self.history_dropped += 1
        self.history = (*self.history[-(SYNC_HISTORY_LIMIT - 1):], record)
        self.publish()
        if self.observer is None:
            return
        if not boundary and self.emitted >= SYNC_EVENT_LIMIT - 1:
            self.event_dropped += 1
            self.publish()
            return
        self.emitted += 1
        try:
            self.observer({**record, "event_dropped": self.event_dropped,
                           "observer_failed": self.observer_failed})
        except Exception:  # diagnostic failure cannot change save durability
            self.observer_failed += 1
            self.publish()

    def publish(self):
        self.published = {"current": self.current, "recent": self.history,
                          "history_dropped": self.history_dropped, "event_dropped": self.event_dropped,
                          "observer_failed": self.observer_failed}

    def snapshot(self):
        published = self.published
        return {**published, "current": dict(published["current"]),
                "recent": [dict(record) for record in published["recent"]]}


def _normalize_root(path):
    root = os.fsdecode(path)
    if len(root) > 1:
        root = root.rstrip(os.sep) or os.sep
    return root


def _open_rel_dir(root_fd, rel_parts, flags):
    """Open rel_parts relative to root_fd one component at a time with flags,
    closing intermediate descriptors immediately."""
    fd = os.dup(root_fd)
    try:
        for part in rel_parts:
            nfd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


@dataclass(frozen=True)
class DataUsage:
    bytes: int
    entries: int
    allocated: int
    unreadable: bool

    @property
    def has_data(self):
        return bool(self.entries or self.unreadable)


def _measure(path, max_entries, *, fingerprint):
    """Measure without following symlinks or holding a descriptor per directory.
    Only saves need the sorted fingerprint of individual files."""
    total = entries = allocated = 0
    fp = []
    euid = os.geteuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    root = _normalize_root(path)

    def result(unreadable=False):
        ok = not unreadable and entries <= max_entries
        usage = DataUsage(total, entries, allocated, unreadable)
        return usage, tuple(sorted(fp)) if fingerprint and ok else None

    try:
        root_fd = os.open(root, dir_flags)
    except OSError as e:
        return result(unreadable=e.errno != errno.ENOENT)
    stack = [()]
    try:
        while stack:
            parts = stack.pop()
            try:
                dfd = _open_rel_dir(root_fd, parts, dir_flags)
            except OSError as e:
                if parts and e.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                    continue  # removed or replaced during the scan
                raise
            try:
                st = os.fstat(dfd)
                if st.st_uid == euid and (st.st_mode & 0o500) != 0o500:
                    return result(unreadable=True)
                with os.scandir(dfd) as children:
                    for child in children:
                        try:
                            st = child.stat(follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        entries += 1
                        allocated += st.st_blocks * 512
                        if stat.S_ISDIR(st.st_mode):
                            if st.st_uid == euid and (st.st_mode & 0o500) != 0o500:
                                return result(unreadable=True)
                            stack.append((*parts, child.name))
                        else:
                            total += st.st_size
                            if fingerprint and not runtime_file((*parts, child.name)):
                                fp.append((os.path.join(root, *parts, child.name), st.st_size,
                                           st.st_mtime_ns, st.st_ctime_ns, st.st_dev, st.st_ino))
                        if entries > max_entries:
                            return result()
            finally:
                os.close(dfd)
    except OSError:
        return result(unreadable=True)
    finally:
        os.close(root_fd)
    return result()


def _scan(path, max_files=SAVE_FILES_CAP):
    usage, fp = _measure(path, max_files, fingerprint=True)
    files = len(fp) if fp is not None else usage.entries
    return usage.bytes, files, fp, usage.unreadable


def data_usage(path):
    """A bounded count for downloaded data. Includes empty directories and links."""
    return _measure(path, DATA_FILES_CAP, fingerprint=False)[0]


def data_over(path, usage, initial_usage):
    """A sentence if the game exceeded a cap, or grew into the disk reserve."""
    if usage.unreadable:
        return "its downloaded data contains an unreadable directory or file"
    if usage.entries > DATA_FILES_CAP:
        return f"its downloaded data is over {DATA_FILES_CAP} files and directories"
    if max(usage.bytes, usage.allocated) > DATA_CAP:
        return f"its downloaded data is over {size(DATA_CAP)}"
    if (usage.bytes > initial_usage.bytes or usage.allocated > initial_usage.allocated
            or usage.entries > initial_usage.entries):
        try:
            st = os.statvfs(path)
        except OSError:
            return "the console could not check free space for its downloaded data"
        if st.f_bavail * st.f_frsize < DATA_RESERVE:
            return f"its downloaded data grew with less than {size(DATA_RESERVE)} free"
    return None


def scan(path, max_files=SAVE_FILES_CAP):
    """(total bytes, files, fingerprint) of the tree under path. Symlinks
    count as files and aren't followed. Directories count toward max_files
    too: each takes the card's space and has no size here, and a game could
    make empty ones without end. Once files and directories together are
    past it the scan stops, with that count as files and no fingerprint."""
    total, files, fp, unreadable = _scan(path, max_files)
    if unreadable:
        return total, max_files + 1, None
    return total, files, fp


def _chmod_dir_fd(fd, mode, fallback=None, dir_fd=None):
    """chmod the directory referenced by fd without ever following symlinks."""
    try:
        os.fchmod(fd, mode)
        return
    except OSError:
        pass
    try:
        os.chmod(f"/proc/self/fd/{fd}", mode)
        return
    except OSError as e:
        if e.errno not in (errno.ENOENT, errno.ENOTDIR):
            return
    if fallback is not None and os.chmod in os.supports_follow_symlinks:
        try:
            if dir_fd is None:
                os.chmod(fallback, mode, follow_symlinks=False)
            else:
                os.chmod(fallback, mode, dir_fd=dir_fd, follow_symlinks=False)
        except OSError:
            pass


def chmod_dirs_nofollow(root):
    """Restore owner rwx (0o700) on root and any owned subdirectories under it
    without ever following symlinks, using O(1) open file descriptors."""
    root = _normalize_root(root)
    o_path = getattr(os, "O_PATH", 0)
    euid = os.geteuid()
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        root_fd = os.open(root, dir_flags)
    except OSError as e:
        if not o_path or e.errno not in (errno.EACCES, errno.EPERM):
            return
        try:
            pfd = os.open(root, o_path | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return
        try:
            st = os.fstat(pfd)
            if not stat.S_ISDIR(st.st_mode):
                return
            if st.st_uid == euid and (stat.S_IMODE(st.st_mode) & 0o700) != 0o700:
                _chmod_dir_fd(pfd, stat.S_IMODE(st.st_mode) | 0o700, root)
        except OSError:
            return
        finally:
            try:
                os.close(pfd)
            except OSError:
                pass
        try:
            root_fd = os.open(root, dir_flags)
        except OSError:
            return
    else:
        try:
            st = os.fstat(root_fd)
            if not stat.S_ISDIR(st.st_mode):
                os.close(root_fd)
                return
            if st.st_uid == euid and (stat.S_IMODE(st.st_mode) & 0o700) != 0o700:
                _chmod_dir_fd(root_fd, stat.S_IMODE(st.st_mode) | 0o700, root)
        except OSError:
            try:
                os.close(root_fd)
            except OSError:
                pass
            return

    try:
        stack = [()]
        while stack:
            rel_parts = stack.pop()
            try:
                dfd = _open_rel_dir(root_fd, rel_parts, dir_flags)
            except OSError:
                continue
            try:
                try:
                    names = os.listdir(dfd)
                except OSError:
                    continue
                for name in names:
                    try:
                        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISDIR(st.st_mode):
                        continue
                    try:
                        cfd = os.open(name, dir_flags, dir_fd=dfd)
                    except OSError as e:
                        if not o_path or e.errno not in (errno.EACCES, errno.EPERM):
                            continue
                        try:
                            pfd = os.open(name, o_path | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                          dir_fd=dfd)
                        except OSError:
                            continue
                        try:
                            cst = os.fstat(pfd)
                            if (stat.S_ISDIR(cst.st_mode) and cst.st_uid == euid
                                    and (stat.S_IMODE(cst.st_mode) & 0o700) != 0o700):
                                _chmod_dir_fd(pfd, stat.S_IMODE(cst.st_mode) | 0o700, name, dir_fd=dfd)
                        except OSError:
                            continue
                        finally:
                            try:
                                os.close(pfd)
                            except OSError:
                                pass
                    else:
                        try:
                            cst = os.fstat(cfd)
                            if (stat.S_ISDIR(cst.st_mode) and cst.st_uid == euid
                                    and (stat.S_IMODE(cst.st_mode) & 0o700) != 0o700):
                                _chmod_dir_fd(cfd, stat.S_IMODE(cst.st_mode) | 0o700, name, dir_fd=dfd)
                        except OSError:
                            continue
                        finally:
                            try:
                                os.close(cfd)
                            except OSError:
                                pass
                    stack.append((*rel_parts, name))
            finally:
                try:
                    os.close(dfd)
                except OSError:
                    pass
    finally:
        try:
            os.close(root_fd)
        except OSError:
            pass


def remove_tree(path):
    """Remove a stopped game's data, including directories left inaccessible by it."""
    try:
        shutil.rmtree(path)
    except PermissionError:
        chmod_dirs_nofollow(path)
        shutil.rmtree(path)


def size(n):
    return f"{n / (1 << 20):.1f} MiB" if n >= 1 << 20 else f"{n / 1024:.1f} KiB"


def fsync_under(root_fd, rel, directory=False):
    """fsync rel, a path under the directory root_fd, opened a component
    at a time with no symlink followed: the game owns the tree and can
    swap a directory for a symlink between the scan and the open. Only a
    regular file or a directory is synced (a FIFO opens at once with
    O_NONBLOCK, and is let be). True if it was; False if it's gone or isn't
    one any more. The fsync's own failure (the card's: EIO, ENOSPC) raises."""
    parts = [p for p in rel.split(os.sep) if p and p != "."]
    if not parts and not directory:
        return False
    fd = os.dup(root_fd)
    try:
        try:
            for i, part in enumerate(parts):
                last = i == len(parts) - 1
                flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
                if not last or directory:
                    flags |= os.O_DIRECTORY
                nfd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = nfd
            st = os.fstat(fd)
        except OSError:
            return False  # changed since the scan: the game's doing, nothing to sync
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            return False
        return _fsync(fd)
    finally:
        os.close(fd)


def _fsync(fd):
    try:
        os.fsync(fd)
        return True
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.EROFS):
            return False  # a filesystem with nothing to sync
        raise


def fsync_dir(path):
    """fsync a directory the console made (not the game's to swap). False
    if it can't be opened; the fsync's failure raises."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return _fsync(fd)
    finally:
        os.close(fd)


def cache_over(path, max_bytes, max_files=SAVE_FILES_CAP):
    """A sentence if the game's shader cache holds more than max_bytes or
    max_files files, else None. Mesa keeps its own under the size it's
    given; more is the game's own doing, and it's ended for it."""
    usage, _ = _measure(path, max_files, fingerprint=False)
    if usage.unreadable:
        return "its shader cache contains an unreadable directory or file"
    if usage.entries > max_files:
        return f"its shader cache is over {max_files} files and directories"
    if usage.bytes > max_bytes:
        return f"its shader cache takes {size(usage.bytes)}, more than the {size(max_bytes)} it may have"
    return None


class SaveWatch:
    def __init__(self, path, max_bytes, max_files=SAVE_FILES_CAP):
        self.path = path
        self.max_bytes = max_bytes
        self.max_files = max_files
        _, _, self.reported = scan(path, max_files)
        self.last = self.reported
        self.synced = self.reported  # what the last sync made durable (what was there at the start is)
        self.parent_synced = False  # the save directory's own name, in its profile's
        self.total = 0
        self.progress = SyncProgress()

    def poll(self):
        total, files, fp, unreadable = _scan(self.path, self.max_files)
        self.total = sum(entry[1] for entry in fp or ())
        if unreadable:
            return False, "its saves contain an unreadable directory or file"
        if files > self.max_files:
            return False, f"its saves are over {self.max_files} files and directories"
        if total > self.max_bytes:
            return False, f"its saves take {size(total)}, more than the {size(self.max_bytes)} its manifest asks for"
        saved = fp == self.last and fp != self.reported
        if saved:
            self.reported = fp
        self.last = fp
        return saved, None

    def sync_progress(self):
        """Return a bounded snapshot without waiting for the save worker."""
        return self.progress.snapshot()

    def sync(self, observer=None):
        """The last reported save made durable: each file new or changed
        since the last sync fsynced, then each directory a file was added
        to, changed or removed from, and the ones over it up to the save
        directory, deepest first (a new subdirectory's name is in its
        parent), and the first time the profile's directory, which has the
        save directory's name. -> (files, directories) synced. A failed
        fsync doesn't stop the others, and is raised once they're done;
        what it covered is synced again next time. An optional nonblocking
        observer receives bounded phase events. Diagnostic failures do not
        change the save result; sync_progress reports them."""
        now = self.reported  # poll()'s, on another thread: one read of a tuple
        if now is None or now == self.synced:
            return 0, 0
        self.progress.begin(observer)
        before = {entry[0]: entry[1:] for entry in self.synced or ()}
        after = {entry[0]: entry[1:] for entry in now}
        changed = sorted(p for p, v in after.items() if before.get(p) != v)
        removed = [p for p in before if p not in after]
        dirs = set()
        for p in changed + removed:
            d = os.path.relpath(os.path.dirname(p), self.path)
            while d not in dirs:
                dirs.add(d)
                if d == ".":
                    break
                d = os.path.dirname(d) or "."
        files = synced_dirs = 0
        failed = []

        def sync_one(phase, path, fn, *a, **kw):
            started = time.monotonic_ns()
            self.progress.record(phase, "start", path)
            try:
                result = fn(*a, **kw)
            except OSError as e:
                failed.append(e)
                self.progress.record(phase, "error", path, errno=e.errno,
                                     duration_ns=time.monotonic_ns() - started)
                return False
            self.progress.record(phase, "end", path, synchronized=bool(result),
                                 duration_ns=time.monotonic_ns() - started)
            return result
        try:
            root_fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError as e:
            self.progress.record("batch", "error", ".", boundary=True, errno=e.errno)
            raise
        try:
            for p in changed:
                relative = os.path.relpath(p, self.path)
                files += sync_one("file_sync", relative, fsync_under, root_fd, relative)
            depth = lambda d: 0 if d == "." else d.count(os.sep) + 1  # noqa: E731
            for d in sorted(dirs, key=lambda d: (-depth(d), d)):
                synced_dirs += sync_one("directory_sync", d, fsync_under, root_fd, d, directory=True)
        finally:
            os.close(root_fd)
        if not self.parent_synced:
            self.parent_synced = sync_one("profile_sync", "..", fsync_dir,
                                          os.path.dirname(os.path.abspath(self.path)))
            synced_dirs += self.parent_synced
        if failed:
            self.progress.record("batch", "error", ".", boundary=True, errno=failed[0].errno)
            raise failed[0]  # self.synced stays: the next sync does these again
        self.synced = now
        self.progress.record("batch", "end", ".", boundary=True, files=files, directories=synced_dirs)
        return files, synced_dirs
