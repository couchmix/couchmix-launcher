"""CLI diagnostics and private state shared by the console commands."""
import errno
import os
import sys
import tempfile
import time

NAME_MAX = 63


class Fail(Exception):
    """Something to tell the developer, then stop."""


def say(msg, stream=None):
    print(msg, file=stream or sys.stdout, flush=True)


def checked_port(value, name):
    try:
        port = int(value)
        if not 1 <= port <= 65535:
            raise ValueError
        return port
    except (TypeError, ValueError):
        raise Fail(f"{name} must be a port between 1 and 65535") from None


def clean_text(s, cap=NAME_MAX):
    """Network text fit to print: no control or format characters (no
    terminal escapes, no right-to-left overrides), stripped, capped."""
    return "".join(c for c in str(s) if c.isprintable()).strip()[:cap]


def acquire_file_lock(lock, *, wait=False, tick=None):
    """Hold an exclusive lock until the file closes. Return False on contention without waiting."""
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                # LK_LOCK itself gives up after ten seconds.
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                flags = fcntl.LOCK_EX if wait and tick is None else fcntl.LOCK_EX | fcntl.LOCK_NB
                fcntl.flock(lock.fileno(), flags)
            return True
        except OSError as error:
            if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if not wait:
                return False
            if tick is not None:
                tick()
            time.sleep(.05)


def state_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "couchmix-dev")


def state_path(name):
    return os.path.join(state_dir(), name)


def write_private(path, text):
    """text into path, readable by this user only, all or nothing."""
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
