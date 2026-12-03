import atexit, ctypes, errno, hashlib, http.client, json, os, re, shutil, socket, sys, threading, time
from functools import lru_cache

CM = os.path.expanduser("~/couchmix")
VIEWER_KEYS = os.path.join(CM, ".viewer-keys")
RUN = re.compile(r"^(\d+)-(.+)\.(log|frames)$")
lock = threading.Lock()


def _load_sync_file_range():
    if sys.platform != "linux":
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.sync_file_range
        fn.argtypes = [ctypes.c_int, ctypes.c_int64, ctypes.c_int64, ctypes.c_uint]
        fn.restype = ctypes.c_int
        return fn
    except (OSError, AttributeError):
        return None


_sync_file_range_raw = _load_sync_file_range()


def _writeback_fd(fd, offset=0, nbytes=0, wait=False):
    fn = _sync_file_range_raw
    if fn is None:
        return False
    if fn(fd, offset, nbytes, 1 if wait else 2) == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.ENOSYS, errno.EINVAL, errno.ESPIPE, errno.EOPNOTSUPP):
        return False
    raise OSError(err, os.strerror(err))


def emit(msg):
    line = json.dumps(msg) + "\n"
    with lock:
        sys.stdout.write(line)
        sys.stdout.flush()


def sock_path():
    rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    return os.environ.get("COUCHMIX_SOCKET") or os.path.join(rt, "couchmix.sock")


def inside(rel):
    p = os.path.normpath(os.path.join(CM, rel.replace("\\", "/")))
    if not p.startswith(CM + os.sep):
        raise ValueError("%s is outside ~/couchmix" % rel)
    return p


class Sup:
    def __init__(self):
        self.s = None

    def send(self, msg):
        if self.s is None:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.connect(sock_path())
            self.s = s
            threading.Thread(target=self.read, args=(s,), daemon=True).start()
        self.s.sendall((json.dumps(msg) + "\n").encode())

    def read(self, s):
        for line in s.makefile("rb"):
            try:
                emit({"sup": json.loads(line)})
            except ValueError:
                pass
        if self.s is s:
            self.s = None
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
    memory.current, which is what MemoryMax holds it to; without one (the
    sim runs --no-scope), the resident set of pid (the jail) and the
    processes under it (the game)."""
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


def qa_transition(m, events, since, proc="/proc", timeout=3):
    """Wait for the shim's actual pause/resume, or a kernel stop and continue.
    The supervisor changes its menu state before the cart sees either command."""
    deadline = time.monotonic() + timeout
    wanted = m["phase"]
    fallback = False
    stream = events
    try:
        while True:
            with open("%s/%d/stat" % (proc, m["pid"])) as stat:
                fields = stat.read().rsplit(")", 1)[1].split()
            if int(fields[19]) != m["ticks"] or fields[0] in ("X", "Z"):
                raise ValueError("the tested game exited or was replaced")
            if wanted == "continue" and fields[0] not in ("T", "t"):
                return "sigstop"
            lines = stream.readlines(256 * 1024)
            for line in lines:
                if not line.endswith(b"\n"):
                    stream.seek(-len(line), os.SEEK_CUR)
                    break
                event = json.loads(line)
                if event.get("t", 0) < since:
                    continue
                kind = event.get("kind")
                if ((wanted == "pause" and kind == "runner_suspended")
                        or (wanted == "resume" and kind == "runner_resumed")):
                    return "cooperative"
                if wanted == "pause" and kind == "pause_fallback" and event.get("cart") == m["cart"]:
                    fallback = True
            if fallback and fields[0] in ("T", "t"):
                return "sigstop"
            if time.monotonic() >= deadline:
                raise ValueError("no game acknowledgement for " + wanted)
            # The supervisor rotates the log using rename. Finish the original
            # descriptor first, then follow its replacement from byte zero.
            opened = os.fstat(stream.fileno())
            if lines and lines[-1].endswith(b"\n") and stream.tell() < opened.st_size:
                continue
            try:
                active = os.stat(events.name)
            except FileNotFoundError:
                active = None
            if active and active.st_ino != opened.st_ino:
                if stream is not events:
                    stream.close()
                stream = open(events.name, "rb")
            else:
                time.sleep(.05)
    finally:
        if stream is not events:
            stream.close()


TMP = ".couchmix-dev-tmp"


class Desync(Exception):
    """A put that ended before its bytes did: what's still coming can't be
    told from commands, so the agent says why and ends."""


def free_at(d):
    st = os.statvfs(d)
    return st.f_bavail * st.f_frsize


def op_space(m):
    """What's free where path is going, the size of what's there now, and
    of a put's temp file left there (the next put to path reuses it)."""
    path = inside(m["path"])
    d = os.path.dirname(path)
    while not os.path.isdir(d):
        d = os.path.dirname(d)
    sizes = []
    for p in (path, path + TMP):
        try:
            sizes.append(os.path.getsize(p))
        except OSError:
            sizes.append(0)
    return {"ok": True, "free": free_at(d), "there": sizes[0], "tmp": sizes[1]}


def op_matches(m):
    path = inside(m["path"])
    if not os.path.isfile(path) or os.path.islink(path) or os.path.getsize(path) != m["size"]:
        return {"ok": True, "matches": False}
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return {"ok": True, "matches": digest.hexdigest() == m["sha256"]}


def op_put(m, inp):
    """The bytes into path + TMP, then renamed over path if the sender's
    closing line has the same hash and still stands by them. Whatever
    else happens the temp file goes: an ssh connection dropped mid-push
    left gigabytes of it. Free space is checked as it's written, every
    4 MiB, against reserve (the console's own downloads keep the same):
    a push alongside a download filled the card to 0."""
    path = inside(m["path"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + TMP
    left = int(m["size"])
    reserve = int(m.get("reserve") or 0)
    h = hashlib.sha256()
    # Stream dirty pages to disk every 4 MiB with a 16 MiB writeback window
    # (no mid-stream journal barriers on Linux; fdatasync fallback elsewhere)
    # so a running game's save fsync never stalls behind hundreds of MiB.
    sync = getattr(os, "fdatasync", os.fsync)
    use_writeback = _sync_file_range_raw is not None
    written = kicked = waited = since = 0
    try:
        with open(tmp, "wb") as f:
            while left:
                chunk = inp.read(min(left, 1 << 20))
                if not chunk:
                    raise Desync("the cart was cut short")
                f.write(chunk)
                h.update(chunk)
                n = len(chunk)
                left -= n
                written += n
                since += n
                if since >= 4 << 20:
                    f.flush()
                    if use_writeback:
                        if _writeback_fd(f.fileno(), kicked, written - kicked, False):
                            kicked = written
                            if kicked - waited >= 16 << 20:
                                span = kicked - (4 << 20) - waited
                                if span > 0:
                                    _writeback_fd(f.fileno(), waited, span, True)
                                    waited += span
                        else:
                            use_writeback = False
                            sync(f.fileno())
                    else:
                        sync(f.fileno())
                    since = 0
                    free = free_at(os.path.dirname(path))
                    if free < reserve:
                        raise Desync("the console's free space went under the %d MiB it keeps (%d MiB "
                                     "is free) while the cart was sent" % (reserve >> 20, free >> 20))
            f.flush()
            os.fsync(f.fileno())
        try:
            end = json.loads(inp.readline() or b"null")
        except ValueError:
            end = None
        if not isinstance(end, dict) or end.get("sha256") != h.hexdigest() or not end.get("keep"):
            raise ValueError("the cart changed while it was sent; nothing was replaced")
        # A rename: the supervisor never reads half a cart, and one still
        # unpacking the old cart keeps its file.
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"ok": True, "sha256": h.hexdigest()}


def remove(path):
    """A file, or a directory and everything in it."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.remove(path)


def op_aside(m):
    """path (a save: a directory, or a file) to path.reset, in place of
    what was kept there before."""
    path = inside(m["path"])
    if not os.path.lexists(path):
        return {"ok": True, "moved": False}
    remove(path + ".reset")
    os.replace(path, path + ".reset")
    return {"ok": True, "moved": True, "to": m["path"] + ".reset"}


def op_tail(m):
    if "run" in m:
        stem = m["run"]
        if (not isinstance(stem, str) or stem != os.path.basename(stem) or "\0" in stem
                or not RUN.fullmatch(stem + ".log")):
            return {"ok": False, "error": "invalid run name"}
        run = stem + ".log"
    else:
        run = newest_run("log")
    if not run:
        return {"ok": True, "run": None, "text": ""}
    with open(os.path.join(CM, "results", "runs", run), "rb") as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 64 * 1024))
        lines = f.read().decode("utf-8", "replace").splitlines()
    return {"ok": True, "run": run, "text": "\n".join(lines[-int(m.get("lines", 20)):])}


@lru_cache(maxsize=1)
def viewer_host_key():
    with open(VIEWER_KEYS, encoding="utf-8") as stream:
        keys = json.load(stream)
    key = keys.get("host") if isinstance(keys, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("invalid viewer host key")
    return key


def op_viewer_post(m):
    endpoint, payload, session = m.get("endpoint"), m.get("payload"), m.get("session")
    if (endpoint not in ("/_dev/build", "/_dev/reload") or not isinstance(payload, dict)
            or not isinstance(session, str) or not re.fullmatch(r"[!-~]{1,128}", session)):
        raise ValueError("invalid viewer event")
    for _ in range(2):
        client = http.client.HTTPConnection("127.0.0.1", 5901, timeout=0.4)
        try:
            headers = {"Content-Type": "application/json", "X-Couchmix-Dev": "1",
                       "X-Couchmix-Host": viewer_host_key(), "X-Couchmix-Session": session}
            client.request("POST", endpoint, json.dumps(payload), headers)
            response = client.getresponse()
            if response.status == 401:
                viewer_host_key.cache_clear()
                continue
            if response.status == 200:
                return {"ok": True, "reply": json.loads(response.read(256))}
        except (OSError, ValueError, http.client.HTTPException):
            pass
        finally:
            client.close()
        break
    return {"ok": True, "reply": None}


def main():
    sup = Sup()
    stages = set()
    qa_events = None

    @atexit.register
    def clean_stages():
        for path in stages:
            try:
                remove(path)
            except OSError:
                pass

    inp = sys.stdin.buffer
    while True:
        line = inp.readline()
        if not line:
            return
        try:
            m = json.loads(line)
        except ValueError:
            continue
        op = m.get("op")
        try:
            if op == "put":
                if re.fullmatch(r"carts/\.push-[0-9a-f]{16}\.cmx(?:\.json)?\.tmp", m["path"]):
                    stages.add(inside(m["path"]))
                r = op_put(m, inp)
            elif op == "sup":
                try:
                    sup.send(m["msg"])
                    r = {"ok": True}
                except OSError as e:
                    r = {"ok": False, "error": "no supervisor at %s (%s)" % (sock_path(), e)}
            elif op == "hello":
                r = {"ok": True, "home": os.path.expanduser("~"), "socket": sock_path(),
                     "python": sys.version.split()[0], "viewer": os.path.isfile(VIEWER_KEYS)}
            elif op == "viewer_post":
                r = op_viewer_post(m)
            elif op == "aside":
                r = op_aside(m)
            elif op == "space":
                r = op_space(m)
            elif op == "matches":
                r = op_matches(m)
            elif op == "delta_stage":
                if not re.fullmatch(r"\.push-[0-9a-f]{16}\.delta\.tmp", m["stage"]):
                    raise ValueError("invalid delta staging name")
                carts = inside("carts")
                os.makedirs(carts, exist_ok=True)
                path = os.path.join(carts, m["stage"])
                os.mkdir(path, mode=0o700)
                stages.add(path)
                r = {"ok": True}
            elif op == "rm":
                path = inside(m["path"])
                remove(path)
                stages.discard(path)
                r = {"ok": True}
            elif op == "memory":
                r = {"ok": True, "memory": game_memory(m.get("pid"))}
            elif op == "qa_mark":
                if qa_events is not None:
                    qa_events.close()
                qa_events = open(inside("results/events.jsonl"), "rb")
                qa_events.seek(0, 2)
                qa_since = time.monotonic()
                r = {"ok": True}
            elif op == "qa_transition":
                if qa_events is None:
                    raise ValueError("missing lifecycle checkpoint")
                try:
                    r = {"ok": True, "mode": qa_transition(m, qa_events, qa_since)}
                finally:
                    qa_events.close()
                    qa_events = None
            elif op == "stats":
                r = op_stats(m)
            elif op == "tail":
                r = op_tail(m)
            else:
                r = {"ok": False, "error": "unknown op %r" % op}
        except Desync as e:
            emit({"ok": False, "error": str(e), "r": m.get("id")})
            return
        except Exception as e:
            r = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        r["r"] = m.get("id")
        emit(r)


if __name__ == "__main__":
    main()
