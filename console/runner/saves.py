"""A game's save directory, watched from outside the jail
(docs/MILESTONE_021.md, "The runner contract", Saves).

    w = SaveWatch(path, max_bytes)
    saved, over = w.poll()      # a few times a second
    files, dirs = w.sync()      # after a save: on the disk for good

saved: the directory changed since the last report and has stayed the same
for one poll since (a save written as a temporary file then renamed is one
save). over: a sentence when it holds more than max_bytes, or more than
SAVE_FILES_CAP files and directories: the game is ended for it.

sync() makes what changed since the last sync durable: SDL games and
Defold's sys.save write their saves without an fsync, which the old
runner did for them on a thread of its own. The supervisor calls it once
a save has settled, from a thread beside its save watcher's (sync_loop),
so neither the game nor the watcher waits for the card. A sync the card
fails (EIO, ENOSPC) raises, once the rest is synced.
"""

import errno
import os
import stat

from runner.manifest import SAVE_FILES_CAP


def scan(path, max_files=SAVE_FILES_CAP):
    """(total bytes, files, fingerprint) of the tree under path. Symlinks
    count as files and aren't followed. Directories count toward max_files
    too: each takes the card's space and has no size here, and a game could
    make empty ones without end. Once files and directories together are
    past it the scan stops, with that count as files and no fingerprint."""
    total, files, dirs, fp = 0, 0, 0, []
    stack = [path]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        dirs += 1
                        if files + dirs > max_files:
                            return total, files + dirs, None
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                files += 1
                total += st.st_size
                fp.append((e.path, st.st_size, st.st_mtime_ns))
                if files + dirs > max_files:
                    return total, files + dirs, None
    return total, files, tuple(sorted(fp))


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
    total, files, _ = scan(path, max_files)
    if files > max_files:
        return f"its shader cache is over {max_files} files and directories"
    if total > max_bytes:
        return f"its shader cache takes {size(total)}, more than the {size(max_bytes)} it may have"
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

    def poll(self):
        total, files, fp = scan(self.path, self.max_files)
        self.total = total
        if files > self.max_files:
            return False, f"its saves are over {self.max_files} files and directories"
        if total > self.max_bytes:
            return False, f"its saves take {size(total)}, more than the {size(self.max_bytes)} its manifest asks for"
        saved = fp == self.last and fp != self.reported
        if saved:
            self.reported = fp
        self.last = fp
        return saved, None

    def sync(self):
        """The last reported save made durable: each file new or changed
        since the last sync fsynced, then each directory a file was added
        to, changed or removed from, and the ones over it up to the save
        directory, deepest first (a new subdirectory's name is in its
        parent), and the first time the profile's directory, which has the
        save directory's name. -> (files, directories) synced. A failed
        fsync doesn't stop the others, and is raised once they're done;
        what it covered is synced again next time."""
        now = self.reported  # poll()'s, on another thread: one read of a tuple
        if now is None or now == self.synced:
            return 0, 0
        before = {p: (s, m) for p, s, m in self.synced or ()}
        after = {p: (s, m) for p, s, m in now}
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

        def sync_one(fn, *a, **kw):
            try:
                return fn(*a, **kw)
            except OSError as e:
                failed.append(e)
                return False
        try:
            root_fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            return 0, 0
        try:
            for p in changed:
                files += sync_one(fsync_under, root_fd, os.path.relpath(p, self.path))
            depth = lambda d: 0 if d == "." else d.count(os.sep) + 1  # noqa: E731
            for d in sorted(dirs, key=lambda d: (-depth(d), d)):
                synced_dirs += sync_one(fsync_under, root_fd, d, directory=True)
        finally:
            os.close(root_fd)
        if not self.parent_synced:
            self.parent_synced = sync_one(fsync_dir, os.path.dirname(os.path.abspath(self.path)))
            synced_dirs += self.parent_synced
        if failed:
            raise failed[0]  # self.synced stays: the next sync does these again
        self.synced = now
        return files, synced_dirs
