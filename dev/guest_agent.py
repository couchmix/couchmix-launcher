"""One SSH session for supervisor messages and transactional file-level delta sync."""
from contextlib import closing, ExitStack
import ctypes
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time

RUN = re.compile(r"^(\d+)-(.+)\.(log|frames)$")
CM = Path.home() / "couchmix"
RESERVE_BYTES = 256 << 20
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


def newest_run(kind):
    try:
        names = os.listdir(os.path.join(CM, "results", "runs"))
    except OSError:
        return None
    runs = [(int(m.group(1)), n) for n in names for m in [RUN.match(n)] if m and m.group(3) == kind]
    return max(runs)[1] if runs else None


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(p / 100.0 * (len(xs) - 1)))))]


def family(pid, proc="/proc"):
    """pid and every process under it: the jail's and the game's."""
    kids = {}
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open("%s/%s/stat" % (proc, name)) as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            continue
        kids.setdefault(ppid, []).append(int(name))
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p in out:  # a pid reused while /proc was read
            continue
        out.append(p)
        todo.extend(kids.get(p, ()))
    return out


def game_memory(pid, proc="/proc", cgroot="/sys/fs/cgroup"):
    """The game's memory. In a scope of its own (the Pi), the scope's
    memory.current, which is what MemoryMax holds it to; without one (a
    supervisor run with --no-scope), the resident set of pid (the jail) and
    the processes under it (the game)."""
    if not pid:
        return None
    rel = ""
    try:
        with open("%s/%d/cgroup" % (proc, pid)) as f:
            rel = next((l[3:].strip() for l in f if l.startswith("0::")), "")
    except OSError:
        return None
    if "/couchmix-game-" in rel:
        def num(name):
            try:
                with open(os.path.join(cgroot + rel, name)) as f:
                    v = f.read().split()[0]
                return None if v == "max" else int(v)
            except (OSError, ValueError, IndexError):
                return None
        cur = num("memory.current")
        if cur is not None:
            return {"source": "scope", "current": cur, "peak": num("memory.peak"), "max": num("memory.max")}
    total, seen = {"VmRSS": 0, "VmHWM": 0}, False
    for p in family(pid, proc):
        try:
            with open("%s/%d/status" % (proc, p)) as f:
                st = dict(l.split(":", 1) for l in f if ":" in l)
            for k in total:
                total[k] += int(st[k].split()[0]) * 1024 if k in st else 0
            seen = True
        except (OSError, ValueError):
            continue
    return {"source": "rss", "current": total["VmRSS"], "peak": total["VmHWM"]} if seen else None


def frame_times(path, since, through):
    """The game's frame times (CLOCK_MONOTONIC seconds) in the sample window,
    from the end of a run's .frames ("frame us" a line)."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        start = max(0, size - 256 * 1024)
        f.seek(start)
        lines = f.read().split(b"\n")
    if start:
        lines = lines[1:]  # cut through
    out = []
    for line in lines:
        p = line.split()
        if len(p) == 2 and len(p[1]) <= 20 and p[1].isdigit():
            t = int(p[1]) / 1e6
            if since <= t <= through:
                out.append(t)
    return sorted(out)


def screen_now(path=None, timeout=1.0):
    """The first output's mode and scale, as couchmix-system says them on
    connect: {"mode": "3840x2160", "scale": 2.0}, or None without it."""
    if path is None:
        path = os.path.join(os.path.dirname(sock_path()), "couchmix-system.sock")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(path)
            for line in s.makefile("rb"):
                msg = json.loads(line)
                if msg.get("event") != "system":
                    continue
                o = ((msg.get("display") or {}).get("outputs") or [None])[0]
                if not o or not o.get("mode"):
                    return None
                return {"mode": "%dx%d" % (o["mode"]["width"], o["mode"]["height"]),
                        "scale": float(o.get("scale") or 1.0)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def op_stats(m):
    window = float(m.get("window") or 5.0)
    run = newest_run("frames")
    out = {"ok": True, "run": run, "window": window, "memory": game_memory(m.get("pid")),
           "screen": screen_now()}
    if not run:
        return out
    now = time.monotonic()
    ts = frame_times(os.path.join(CM, "results", "runs", run), now - window, now)
    out["frames"] = len(ts)
    if ts:
        out["last_frame_age"] = now - ts[-1]
    if ts and ts[-1] > ts[0]:
        dts = [b - a for a, b in zip(ts, ts[1:])]
        out["fps"] = (len(ts) - 1) / (ts[-1] - ts[0])
        out["p50_ms"] = pct(dts, 50) * 1000
        out["p99_ms"] = pct(dts, 99) * 1000
        out["max_ms"] = max(dts) * 1000
    return out


def exchange(a, b):
    """Linux renameat2 atomically exchanges two non-empty directory trees."""
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(-100, os.fsencode(a), -100, os.fsencode(b), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reuse_file(root, relative, target, digest, mode):
    """Walk the installed tree by fd; a linked home is fine, a link within the payload isn't."""
    with ExitStack() as stack:
        try:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            directory = os.open(root, flags)
            stack.callback(os.close, directory)
            for part in relative.parts[:-1]:
                directory = os.open(part, flags, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except OSError:
            # A missing or non-regular previous entry is simply uploaded anew.
            return False
        stack.callback(os.close, fd)
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or stat.S_IMODE(before.st_mode) != mode:
            return False
        with os.fdopen(fd, "rb", closefd=False) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return False
        os.link(relative.name, target, src_dir_fd=directory, follow_symlinks=False)
        if not os.path.samestat(before, target.lstat()):
            # A local file replacement raced the link.
            target.unlink()
            return False
        return True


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
        self.keep_stage = False
        self.accepted = False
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
            if reuse_file(self.dest, relative, target, digest, mode):
                continue
            self.missing[name] = (digest, mode)
        return {"missing": list(self.missing)}

    def put(self, msg, stream):
        name, size = msg["path"], msg["size"]
        if self.stage is None or name not in self.missing or type(size) is not int or size < 0:
            raise ValueError("Unexpected upload.")
        digest, mode = self.missing[name]
        if size + RESERVE_BYTES > shutil.disk_usage(self.stage).free:
            raise ValueError("Insufficient space for this game.")
        target = self.stage / name
        hasher = hashlib.sha256()
        with target.open("xb") as f:
            remaining = size
            since_check = 0
            while remaining:
                chunk = stream.read(min(remaining, 1 << 20))
                if not chunk:
                    raise EOFError("Incomplete upload.")
                remaining -= len(chunk)
                f.write(chunk)
                hasher.update(chunk)
                since_check += len(chunk)
                if since_check >= 4 << 20:
                    if remaining + RESERVE_BYTES > shutil.disk_usage(self.stage).free:
                        raise ValueError("Insufficient space during sync.")
                    since_check = 0
            footer = json.loads(stream.readline(1024))
            if not footer["keep"] or hasher.hexdigest() != digest or digest != footer["sha256"]:
                raise ValueError("Project changed during sync. Retry the deployment.")
            f.flush()
            os.fchmod(f.fileno(), mode)
            os.fsync(f.fileno())
        del self.missing[name]

    def publish(self, title, pinned):
        if self.accepted:
            return
        if not self.stage or self.missing or self.keep_stage:
            raise ValueError("Incomplete deployment.")
        # Commit the directory entries for both newly uploaded and hardlinked files.
        for _, _, _, fd in os.fwalk(self.stage, topdown=False):
            os.fsync(fd)
        identity = self.stage.stat()
        generation = f"dev:{identity.st_dev}:{identity.st_ino}"
        request = {"cmd": "dev_register", "slug": self.dest.name, "title": title,
                   "pinned": pinned, "generation": generation}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(30)
            client.connect(sock_path())
            self.replacing = self.dest.exists()
            if self.replacing:
                exchange(self.stage, self.dest)
            else:
                self.stage.rename(self.dest)
            self.keep_stage = True  # preserve the previous tree until the outcome is known
            try:
                fsync_directory(self.dest.parent)
            except OSError:
                self.rollback()
                raise
            try:
                client.sendall((json.dumps(request) + "\n").encode())
                with client.makefile("rb") as replies:
                    for line in replies:
                        reply = json.loads(line)
                        if isinstance(reply, dict) and reply.get("reply_to") == "dev_register":
                            break
                    else:
                        raise OSError("The supervisor disconnected during game registration.")
            except (OSError, ValueError) as error:
                if self.reconcile(generation):
                    self.accepted = True
                    return
                raise OSError(f"Registration interrupted; previous installation restored: {error}") from error
            if not reply.get("ok"):
                self.rollback()
                raise ValueError(reply.get("detail") or reply.get("error")
                                 or reply.get("reason") or "Failed to register the game.")
            self.keep_stage = False
            self.accepted = True

    def reconcile(self, generation):
        """Resolve a lost ACK against the durable record while excluding a late registration."""
        database = (CM / "meta" / "library.sqlite3").resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(database, uri=True, timeout=30)) as db, db:
            # Store.register holds this same writer lock while validating directory identity
            # and recording the generation. A delayed request sees the restored inode.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT asset_id FROM games WHERE id=?", ("dev:" + self.dest.name,)).fetchone()
            if row and row[0] == generation:
                self.keep_stage = False
                return True
            self.rollback()
            return False

    def rollback(self):
        if self.replacing:
            exchange(self.stage, self.dest)
        else:
            self.dest.rename(self.stage)
        fsync_directory(self.dest.parent)
        self.keep_stage = False

    def close(self):
        if self.stage and not self.keep_stage and self.stage.exists():
            discard_unused(self.stage)
        if self.lock:
            self.lock.close()
        self.stage = self.lock = None
        self.keep_stage = False
        self.accepted = False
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
                elif op == "stats":
                    result = op_stats(msg)
                elif op == "begin":
                    result = sync.begin(msg["slug"], msg["files"])
                elif op == "put":
                    sync.put(msg, stream)
                elif op == "publish":
                    sync.publish(msg["title"], msg["pinned"])
                elif op == "finish":
                    sync.close()
                else:
                    raise ValueError("Unknown operation.")
                emit({"r": msg["id"], "ok": True, **result})
            except (EOFError, OSError, ValueError, KeyError, sqlite3.Error) as error:
                emit({"r": msg["id"], "ok": False, "error": str(error)})
                if op == "put":
                    break  # input may be mid-frame
    finally:
        sync.close()


if __name__ == "__main__":
    main()
