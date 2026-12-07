"""One SSH session for supervisor messages and transactional file-level delta sync."""
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import stat
import sys
import tempfile
import threading

CM = Path.home() / "couchmix"
lock = threading.Lock()


def emit(msg):
    line = json.dumps(msg) + "\n"
    with lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def sock_path():
    rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return os.environ.get("COUCHMIX_SOCKET") or os.path.join(rt, "couchmix.sock")


class Sup:
    def __init__(self):
        self.s = None

    def send(self, msg):
        if self.s is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(sock_path())
            self.s = s
            threading.Thread(target=self.read, args=(s,), daemon=True).start()
        s = self.s
        try:
            s.sendall((json.dumps(msg) + "\n").encode())
        except OSError:
            if self.s is s:
                self.s = None
            try:
                s.close()
            except OSError:
                pass
            raise

    def read(self, s):
        try:
            with s.makefile("rb") as f:
                for line in f:
                    try:
                        emit({"sup": json.loads(line)})
                    except ValueError:
                        pass
        except OSError:
            pass
        finally:
            if self.s is s:
                self.s = None
            try:
                s.close()
            except OSError:
                pass
            emit({"sup": {"event": "disconnected"}})


def exchange(a, b):
    """Linux renameat2 atomically exchanges two non-empty directory trees."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(-100, os.fsencode(a), -100, os.fsencode(b), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def discard_unused(directory):
    """A running game's bind mount pins this inode. The supervisor holds a shared lock."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        shutil.rmtree(directory)
    finally:
        os.close(fd)


class Sync:
    def __init__(self):
        self.stage = None
        self.lock = None
        self.published = False
        self.missing = {}

    def begin(self, slug, files):
        if self.lock or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", slug):
            raise ValueError("Invalid game slug or unfinished sync.")
        root = CM / "dev"
        root.mkdir(parents=True, exist_ok=True)
        locks = CM / "meta/dev-locks"
        locks.mkdir(parents=True, exist_ok=True)
        self.lock = (locks / (slug + ".lock")).open("a+b")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.close()
            raise ValueError("Another deployment is updating this game.") from None
        self.dest = root / slug
        # Only the current lock holder can create or retire a stage for this slug.
        for stale in root.glob("." + slug + ".stage-*"):
            discard_unused(stale)
        self.stage = Path(tempfile.mkdtemp(prefix="." + slug + ".stage-", dir=root))
        if self.dest.is_symlink():
            raise ValueError("Installed directory is a symlink.")
        for name, spec in files.items():
            relative = PurePosixPath(name)
            if (not relative.parts or name != relative.as_posix() or relative.is_absolute()
                    or ".." in relative.parts or "\\" in name):
                raise ValueError("Invalid relative filename.")
            digest, mode = spec
            if mode not in (0o644, 0o755) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError("Invalid file digest or mode.")
            target = self.stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            old = self.dest / name
            if old.is_file() and old.resolve() == old and stat.S_IMODE(old.stat().st_mode) == mode:
                with old.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                        os.link(old, target)
                        continue
            self.missing[name] = (digest, mode)
        return {"missing": list(self.missing)}

    def put(self, msg, stream):
        name, size = msg["path"], msg["size"]
        if self.stage is None or name not in self.missing or type(size) is not int or size < 0:
            raise ValueError("Unexpected upload.")
        digest, mode = self.missing[name]
        if size + (256 << 20) > shutil.disk_usage(self.stage).free:
            raise ValueError("Insufficient space for this game.")
        target = self.stage / name
        hasher = hashlib.sha256()
        with target.open("xb") as f:
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise EOFError("Incomplete upload.")
                remaining -= len(chunk)
                f.write(chunk)
                hasher.update(chunk)
        footer = json.loads(stream.readline(1024))
        if not footer["keep"] or hasher.hexdigest() != digest or digest != footer["sha256"]:
            raise ValueError("Project changed during sync. Retry the deployment.")
        target.chmod(mode)
        del self.missing[name]

    def publish(self):
        if not self.stage or self.missing or self.published:
            raise ValueError("Incomplete deployment.")
        self.replacing = self.dest.exists()
        if self.replacing:
            exchange(self.stage, self.dest)
        else:
            self.stage.rename(self.dest)
        self.published = True

    def rollback(self):
        if self.published:
            if self.replacing:
                exchange(self.stage, self.dest)
            else:
                self.dest.rename(self.stage)
            self.published = False

    def close(self):
        if self.stage and self.stage.exists():
            discard_unused(self.stage)
        if self.lock:
            self.lock.close()
        self.stage = self.lock = None
        self.published = False
        self.missing.clear()


def main():
    sup, sync = Sup(), Sync()
    stream = sys.stdin.buffer
    try:
        for line in stream:
            msg = json.loads(line)
            op = msg["op"]
            try:
                result = {}
                if op == "hello":
                    pass
                elif op == "sup":
                    sup.send(msg["msg"])
                elif op == "begin":
                    result = sync.begin(msg["slug"], msg["files"])
                elif op == "put":
                    sync.put(msg, stream)
                elif op == "publish":
                    sync.publish()
                elif op == "rollback":
                    sync.rollback()
                elif op == "finish":
                    sync.close()
                else:
                    raise ValueError("Unknown operation.")
                emit({"r": msg["id"], "ok": True, **result})
            except (EOFError, OSError, ValueError, KeyError) as error:
                emit({"r": msg["id"], "ok": False, "error": str(error)})
                if op == "put":
                    break  # input may be mid-frame
    finally:
        sync.close()


if __name__ == "__main__":
    main()
