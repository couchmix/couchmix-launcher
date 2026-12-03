"""Keep a byte-exact ZIP at the public cart path while editing only private files."""
import collections
import contextlib
import errno
import fcntl
import os
import shutil
import signal
import stat
import tempfile
import threading


# A shared, expendable second buffer bounds disk use to one spare archive in
# the whole carts directory. Either its contents or its name may be absent.
SPARE = ".delta-archive-spare"
FICLONE = 0x40049409
PLAN_CACHE_MAX = 16
INODE_CACHE_MAX = 20000

_plans_lock = threading.Lock()
_plans = collections.OrderedDict()  # (dev, ino, size, mtime_ns, ctime_ns) -> ArchivePlan
_active_plans = {}  # (dev, ino) -> (size, mtime_ns, ArchivePlan) for an open private_output
_verified_inodes = collections.OrderedDict()  # (dev, ino, size, mode, mtime_ns, ctime_ns) -> sha256


def inode_identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mode, st.st_mtime_ns, st.st_ctime_ns)


def record_verified_inode(st, digest):
    key = inode_identity(st)
    with _plans_lock:
        _verified_inodes[key] = digest
        _verified_inodes.move_to_end(key)
        while len(_verified_inodes) > INODE_CACHE_MAX:
            _verified_inodes.popitem(last=False)


def is_verified_inode(identity, digest):
    with _plans_lock:
        found = _verified_inodes.get(identity)
        if found is not None and found == digest:
            _verified_inodes.move_to_end(identity)
            return True
        return False


def clear_verified_inodes():
    with _plans_lock:
        _verified_inodes.clear()


class ArchivePlan:
    """Verified stored-ZIP prefix layout and SHA-256 checkpoints for an unmodified archive."""

    def __init__(self, entries, hash_states):
        self.entries = tuple(entries)
        self.hash_states = dict(hash_states)


def stat_identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def record_plan(st, plan):
    if plan is None:
        return
    key = stat_identity(st)
    with _plans_lock:
        _plans[key] = plan
        _plans.move_to_end(key)
        while len(_plans) > PLAN_CACHE_MAX:
            _plans.popitem(last=False)


def lookup_plan(st):
    key = stat_identity(st)
    with _plans_lock:
        plan = _plans.get(key)
        if plan is not None:
            _plans.move_to_end(key)
        return plan


def _pop_plan(st):
    key = stat_identity(st)
    with _plans_lock:
        return _plans.pop(key, None)


def clear_plans():
    with _plans_lock:
        _plans.clear()
        _active_plans.clear()


def take_plan(out):
    """Consume the verified ArchivePlan attached to an open private_output file, if any."""
    st = os.fstat(out.fileno())
    with _plans_lock:
        entry = _active_plans.pop((st.st_dev, st.st_ino), None)
    if entry is None:
        return None
    size, mtime_ns, plan = entry
    if (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
        return None
    return plan


def _attach_active_plan(st, plan):
    if plan is None:
        return
    with _plans_lock:
        _active_plans[(st.st_dev, st.st_ino)] = (st.st_size, st.st_mtime_ns, plan)
        while len(_active_plans) > PLAN_CACHE_MAX:
            _active_plans.pop(next(iter(_active_plans)))


@contextlib.contextmanager
def hold_read_lease(fd):
    """Hold a kernel F_RDLCK lease proving zero open writers exist for fd's inode.

    Yields a check() callable returning True iff the read lease was acquired
    and remained unbroken. Fail-closed on filesystems without lease support.
    """
    acquired = False
    try:
        fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
        fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_RDLCK)
        acquired = True
    except OSError:
        pass
    try:
        def intact():
            if not acquired:
                return False
            try:
                return fcntl.fcntl(fd, fcntl.F_GETLEASE) == fcntl.F_RDLCK
            except OSError:
                return False
        yield intact
    finally:
        if acquired:
            try:
                fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
            except OSError:
                pass


def propagate_plan(paths, operation):
    """Run operation() while preserving verified ArchivePlans across link/rename ctime changes.

    paths is a path or iterable of paths whose inodes may undergo link/unlink/rename
    during operation(). Only inodes already verified in _plans and protected by an
    unbroken F_RDLCK lease have their plans re-keyed to their post-operation stat.
    """
    if isinstance(paths, (str, bytes, os.PathLike)):
        paths = (paths,)
    tracked = []
    with contextlib.ExitStack() as stack:
        for p in paths:
            try:
                fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                continue
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                continue
            plan = lookup_plan(before)
            if plan is None:
                continue
            intact = stack.enter_context(hold_read_lease(fd))
            if not intact():
                continue
            # Re-stat under the lease so no writer closed between lookup and lease.
            if stat_identity(os.fstat(fd)) != stat_identity(before):
                continue
            tracked.append((fd, before, plan, intact))
        result = operation()
        for fd, before, plan, intact in tracked:
            if not intact():
                continue
            after = os.fstat(fd)
            if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
                    before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns):
                record_plan(after, plan)
        return result


def discard_spare(carts):
    try:
        os.unlink(os.path.join(carts, SPARE))
    except (FileNotFoundError, IsADirectoryError):
        pass


def _clone(dest, source):
    try:
        fcntl.ioctl(dest, FICLONE, source)
        return True
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTTY, errno.EOPNOTSUPP, errno.EXDEV,
                           errno.EPERM, errno.EACCES, errno.ENOSPC):
            raise
        return False


def private_output(path, cart, reusable):
    """Take a private spare, or clone a regular prior archive on CoW filesystems."""
    if reusable:
        spare = os.path.join(os.path.dirname(cart), SPARE)
        try:
            if stat.S_ISREG(os.lstat(spare).st_mode):
                propagate_plan(spare, lambda: os.replace(spare, path))
        except FileNotFoundError:
            pass
        if os.path.lexists(path):
            out = None
            try:
                out = open(path, "r+b", buffering=0, opener=lambda name, flags:
                           os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))
                fd = out.fileno()
                st = os.fstat(fd)
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid():
                    # Rename detached the old source. A previous reader may
                    # still have its inode open. A write lease detects that
                    # reader without polling /proc or rewriting its snapshot.
                    fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
                    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)
                    st_after = os.fstat(fd)
                    if stat_identity(st_after) == stat_identity(st):
                        plan = _pop_plan(st_after)
                        if plan is not None:
                            _attach_active_plan(st_after, plan)
                    return out
            except OSError:
                pass
            if out is not None:
                out.close()
            os.unlink(path)
    out = open(path, "x+b", buffering=0)
    try:
        if reusable:
            try:
                fd = os.open(cart, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                return out
            with os.fdopen(fd, "rb") as prior:
                prior_st = os.fstat(fd)
                if stat.S_ISREG(prior_st.st_mode):
                    plan = lookup_plan(prior_st)
                    with hold_read_lease(fd) as intact:
                        if plan is not None and (not intact() or stat_identity(os.fstat(fd)) != stat_identity(prior_st)):
                            plan = None
                        if _clone(out, prior.fileno()) and plan is not None and intact():
                            if stat_identity(os.fstat(fd)) == stat_identity(prior_st):
                                _attach_active_plan(os.fstat(out.fileno()), plan)
        return out
    except BaseException:
        out.close()
        raise


class PatchWriter:
    """A seekable ZIP destination. Retain identical bytes already in the spare."""

    def __init__(self, out):
        self.out = out
        self.seek = out.seek
        self.tell = out.tell
        self.flush = out.flush
        self.previous_size = os.fstat(out.fileno()).st_size
        self.bytes_written = 0
        self.bytes_compared = 0

    def write(self, data):
        offset = self.tell()
        if offset + len(data) <= self.previous_size:
            old = os.pread(self.out.fileno(), len(data), offset)
            self.bytes_compared += len(old)
            if old == data:
                self.seek(len(data), os.SEEK_CUR)
                return len(data)
        self.bytes_written += len(data)
        written = self.out.write(data)
        if written != len(data):
            raise OSError("short write to staged developer archive")
        return written


def seed_spare(out, cart, reserve, progress, plan=None):
    """Prepare the first alternate buffer off the publication lock when space permits.

    After that, each committed transaction recycles the old archive. A missing
    spare only costs a normal full write on a filesystem without reflinks.
    """
    carts = os.path.dirname(cart)
    size = os.fstat(out.fileno()).st_size
    if shutil.disk_usage(carts).free < reserve + size:
        return
    fd, path = tempfile.mkstemp(dir=os.path.dirname(out.name), prefix="spare-")
    try:
        with os.fdopen(fd, "wb") as dest:
            if _clone(dest, out.fileno()):
                # Next push can clone the current cart directly.
                return
            out.seek(0)
            while chunk := out.read(1024 * 1024):
                progress()
                dest.write(chunk)
            dest.flush()
            dest_st = os.fstat(dest.fileno())
        if plan is not None:
            record_plan(dest_st, plan)
        spare_path = os.path.join(carts, SPARE)
        propagate_plan(path, lambda: os.replace(path, spare_path))
    except OSError:
        # The spare is an optimization. Publication still fsyncs the real ZIP.
        pass
    finally:
        if os.path.lexists(path):
            os.unlink(path)
