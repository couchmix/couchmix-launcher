"""Keep a byte-exact ZIP at the public cart path while editing only private files."""
import errno
import fcntl
import os
import shutil
import signal
import stat
import tempfile


# A shared, expendable second buffer bounds disk use to one spare archive in
# the whole carts directory. Either its contents or its name may be absent.
SPARE = ".delta-archive-spare"
FICLONE = 0x40049409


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
                os.replace(spare, path)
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
                if stat.S_ISREG(os.fstat(fd).st_mode):
                    _clone(out, prior.fileno())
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


def seed_spare(out, cart, reserve, progress):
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
        os.replace(path, os.path.join(carts, SPARE))
    except OSError:
        # The spare is an optimization. Publication still fsyncs the real ZIP.
        pass
    finally:
        if os.path.lexists(path):
            os.unlink(path)
