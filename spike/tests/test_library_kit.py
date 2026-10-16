"""Shared pieces for the library tests: native programs written byte by
byte (as much of an ELF as the validator reads), carts zipped around them,
zips built by hand for the cases zipfile won't write (lying sizes,
encryption flags, bombs, symlinks), a supervisor run in a subprocess with a
client for its socket, and a fake runner that writes the runner's heartbeat
and log lines.

No tests in here; the test_library_* modules import it.
"""

import io
import json
import os
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
import warnings
import zipfile
import zlib

SPIKE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(SPIKE, "tests")
FIXTURES = os.path.join(TESTS, "fixtures")
CARTS = os.path.join(SPIKE, "carts", "out")
for p in (SPIKE, TESTS):
    if p not in sys.path:
        sys.path.insert(0, p)

MiB = 1 << 20


# ─── programs ─────────────────────────────────────────────────────────────

EM_AARCH64, EM_X86_64 = 183, 62
INTERP = "/lib/ld-linux-aarch64.so.1"
SDL2 = "libSDL2-2.0.so.0"
PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10


def elf(machine=EM_AARCH64, interp=INTERP, needed=(SDL2, "libc.so.6"), dynamic=True, etype=3, elfclass=2,
        pad=0, base=0x10000):
    """A program as far as the validator reads one: an ELF64 header, its
    program headers (PT_INTERP unless interp is None, one PT_LOAD mapping
    the whole file at base, PT_DYNAMIC unless dynamic is False), the
    interpreter's path, a string table, pad bytes of zeros (where gcc puts
    the code, before .dynamic), then the dynamic section: DT_NEEDED for
    each of needed, DT_STRTAB (an address, base + its offset), DT_STRSZ and
    DT_NULL. The defaults are a PIE linking SDL2 and libc, as gcc builds
    one on trixie aarch64."""
    interp_b = interp.encode() + b"\0" if interp is not None else b""
    strtab, offs = b"\0", []
    for n in needed:
        offs.append(len(strtab))
        strtab += n.encode() + b"\0"
    nph = 1 + (interp is not None) + bool(dynamic)
    off_interp = 64 + nph * 56
    off_str = off_interp + len(interp_b)
    off_dyn = -(-(off_str + len(strtab) + pad) // 8) * 8
    dyn = b""
    if dynamic:
        entries = [(DT_NEEDED, o) for o in offs] + [(DT_STRTAB, base + off_str), (DT_STRSZ, len(strtab)),
                                                     (DT_NULL, 0)]
        dyn = b"".join(struct.pack("<qQ", t, v) for t, v in entries)
    total = off_dyn + len(dyn)
    ph = []
    if interp is not None:
        ph.append((PT_INTERP, 4, off_interp, base + off_interp, base + off_interp, len(interp_b), len(interp_b), 1))
    ph.append((PT_LOAD, 5, 0, base, base, total, total, 0x10000))
    if dynamic:
        ph.append((PT_DYNAMIC, 6, off_dyn, base + off_dyn, base + off_dyn, len(dyn), len(dyn), 8))
    ident = b"\x7fELF" + bytes([elfclass, 1, 1, 0]) + bytes(8)
    head = struct.pack("<16sHHIQQQIHHHHHH", ident, etype, machine, 1, base + off_dyn, 64, 0, 0, 64, 56, nph,
                       64, 0, 0)
    out = head + b"".join(struct.pack("<IIQQQQQQ", *p) for p in ph) + interp_b + strtab
    return out + bytes(off_dyn - len(out)) + dyn


def x86_program():
    """The same game built for a PC."""
    return elf(machine=EM_X86_64, interp="/lib64/ld-linux-x86-64.so.2")


def static_program():
    """Statically linked: no interpreter, no dynamic section."""
    return elf(interp=None, dynamic=False)


def no_present_program():
    """Dynamically linked, but with none of SDL2, SDL3 or EGL."""
    return elf(needed=("libc.so.6", "libm.so.6"))


# ─── carts ────────────────────────────────────────────────────────────────

DEFAULT_MANIFEST = {"couchmix": 1, "name": "Test Cart", "version": "1.2.3", "exec": ["bin/game"],
                    "runtime": "couchmix-1"}
PNG = b"\x89PNG\r\n\x1a\n" + bytes(24)
DATE = (2026, 1, 1, 0, 0, 0)


def entry(name, mode=None, compression=zipfile.ZIP_DEFLATED):
    """A ZipInfo for name with a unix mode (default: a directory for a name
    ending in /, else a file, 0644)."""
    zi = zipfile.ZipInfo(name, DATE)
    zi.create_system = 3
    zi.compress_type = compression
    if mode is None:
        mode = stat.S_IFDIR | 0o755 if name.endswith("/") else stat.S_IFREG | 0o644
    zi.external_attr = mode << 16 | (0x10 if stat.S_ISDIR(mode) else 0)
    return zi


def cart(manifest=DEFAULT_MANIFEST, program=None, files=(), program_name="bin/game",
         compression=zipfile.ZIP_DEFLATED):
    """A .cmx as bytes. manifest: a dict, raw str or bytes, or None for
    none. program: what's at program_name, 0755 (default elf()), or False
    for nothing there. files: more entries, (name, bytes) or (name, bytes,
    unix mode); a name ending in / is a directory; duplicates allowed."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names
        with zipfile.ZipFile(buf, "w", compression) as z:
            if manifest is not None:
                raw = manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest)
                z.writestr(entry("manifest.json", compression=compression), raw)
            if program is not False:
                z.writestr(entry(program_name, stat.S_IFREG | 0o755, compression),
                           elf() if program is None else program)
            for f in files:
                n, data, mode = (*f, None) if len(f) == 2 else f
                z.writestr(entry(n, mode, compression), data)
    return buf.getvalue()


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


def raw_zip(entries, prefix=b""):
    """A zip built by hand. entries: dicts with name, data (what's stored),
    and optionally method, crc, usize (the declared uncompressed size),
    flags, mode (a unix mode, made on unix). Offsets are relative to the
    start of the zip, after prefix."""
    local, central = b"", b""
    for e in entries:
        nm = e["name"].encode()
        data = e["data"]
        method = e.get("method", 0)
        crc = e.get("crc", zlib.crc32(data) if method == 0 else 0)
        usize = e.get("usize", len(data))
        flags = e.get("flags", 0)
        made = (3 << 8 | 20) if "mode" in e else 20
        off = len(local)
        local += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, method, 0, 0x21,
                             crc, len(data), usize, len(nm), 0) + nm + data
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, made, 20, flags, method, 0, 0x21,
                               crc, len(data), usize, len(nm), 0, 0, 0, 0, e.get("mode", 0) << 16, off) + nm
    eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries),
                       len(central), len(local), 0)
    return prefix + local + central + eocd


def deflate(data):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def deflate_zeros(n, head=b""):
    """Raw deflate of head + n zero bytes, built in pieces so a bomb never
    sits in memory. Returns (stream, crc of the whole)."""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    out = [c.compress(head)]
    crc = zlib.crc32(head)
    zero = bytes(MiB)
    left = n
    while left:
        k = min(left, MiB)
        out.append(c.compress(zero[:k]))
        crc = zlib.crc32(zero[:k], crc)
        left -= k
    out.append(c.flush())
    return b"".join(out), crc


def bomb_cart(unpacked, declared=None, name="bin/game", head=None):
    """A cart whose entry name (the program, by default) really unpacks to
    `unpacked` bytes, head (a program) then zeros, and declares `declared`
    (default: the truth)."""
    head = elf() if head is None else head
    stream, crc = deflate_zeros(unpacked - len(head), head)
    entries = [{"name": "manifest.json", "data": json.dumps(DEFAULT_MANIFEST).encode()}]
    if name != "bin/game":
        entries.append({"name": "bin/game", "data": elf()})
    entries.append({"name": name, "data": stream, "method": 8, "crc": crc,
                    "usize": unpacked if declared is None else declared})
    return raw_zip(entries)


class _Holes(io.FileIO):
    """A file whose runs of zeros are skipped (holes), so a cart of
    gigabytes costs nothing on disk."""

    def write(self, b):
        if len(b) >= 65536 and bytes(b).count(0) == len(b):
            self.seek(len(b), io.SEEK_CUR)
            return len(b)
        return super().write(b)


def big_zip(path, assets, zip64_limit=None, late=True):
    """A cart at path with these assets ((name, size) of zeros, stored, in
    holes), then late.txt when late. zip64_limit: where zipfile starts
    giving offsets and sizes in their zip64 field (its own is 2 GiB - 1;
    0xFFFFFFFE gives them there only when the field can't hold them, as
    Info-ZIP, Go and Java do). Returns path."""
    old = zipfile.ZIP64_LIMIT
    if zip64_limit is not None:
        zipfile.ZIP64_LIMIT = zip64_limit
    zero = bytes(64 * MiB)
    try:
        with _Holes(path, "w+b") as fo, zipfile.ZipFile(fo, "w") as z:
            z.writestr("manifest.json", json.dumps(DEFAULT_MANIFEST))
            z.writestr(entry("bin/game", stat.S_IFREG | 0o755, zipfile.ZIP_STORED), elf())
            for nm, size in assets:
                zi = zipfile.ZipInfo(nm, date_time=(2026, 10, 7, 0, 0, 0))
                with z.open(zi, "w", force_zip64=size > (1 << 31)) as f:
                    left = size
                    while left:
                        k = min(left, len(zero))
                        f.write(zero[:k])
                        left -= k
            if late:
                z.writestr("late.txt", b"past the big ones\n" * 20)
    finally:
        zipfile.ZIP64_LIMIT = old
    return path


def patch_declared_size(data, entry, size):
    """Rewrite an entry's uncompressed size in both its local header and the
    central directory, leaving everything else alone."""
    b = bytearray(data)
    nm = entry.encode()
    i = 0
    while (i := b.find(b"PK\x03\x04", i)) != -1:
        n = struct.unpack_from("<H", b, i + 26)[0]
        if bytes(b[i + 30:i + 30 + n]) == nm:
            struct.pack_into("<I", b, i + 22, size)
        i += 4
    i = 0
    while (i := b.find(b"PK\x01\x02", i)) != -1:
        n = struct.unpack_from("<H", b, i + 28)[0]
        if bytes(b[i + 46:i + 46 + n]) == nm:
            struct.pack_into("<I", b, i + 24, size)
        i += 4
    return bytes(b)


def fixture(name):
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def spike_cart(name):
    with open(os.path.join(CARTS, name), "rb") as f:
        return f.read()


# ─── a supervisor to talk to ──────────────────────────────────────────────

SUPERVISOR = os.path.join(SPIKE, "supervisor", "couchmix_supervisor.py")


class Client:
    """One connection to the supervisor's socket. Every message it sends
    back (replies and broadcast events) is kept, in order."""

    def __init__(self, path, timeout=10):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock.connect(path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.msgs = []
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        buf = b""
        while True:
            try:
                data = self.sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.cond:
                    self.msgs.append({"event": "_closed"})
                    self.cond.notify_all()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                with self.cond:
                    self.msgs.append(json.loads(line))
                    self.cond.notify_all()

    def mark(self):
        with self.cond:
            return len(self.msgs)

    def wait(self, pred, since=0, timeout=10):
        deadline = time.monotonic() + timeout
        with self.cond:
            while True:
                for m in self.msgs[since:]:
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cond.wait(left)

    def call(self, cmd, timeout=15, **kw):
        since = self.mark()
        self.sock.sendall((json.dumps({"cmd": cmd, **kw}) + "\n").encode())
        r = self.wait(lambda m: m.get("reply_to") == cmd, since, timeout)
        if r is None:
            raise TimeoutError(f"no reply to {cmd}")
        return r

    def events(self, name, since=0, **match):
        with self.cond:
            return [m for m in self.msgs[since:] if m.get("event") == name
                    and all(m.get(k) == v for k, v in match.items())]

    def wait_event(self, name, since=0, timeout=10, **match):
        return self.wait(lambda m: m.get("event") == name and all(m.get(k) == v for k, v in match.items()),
                         since, timeout)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Supervisor:
    """The real supervisor in a subprocess, --no-scope, everything under root.
    scope=True runs each game in a systemd user scope, as on the Pi: that
    needs a user manager (the systemd sim, run-scope-tests.sh)."""

    def __init__(self, root, runner="bwrap", extra=(), env=None, scope=False):
        """runner: the bwrap the supervisor runs (fake_runner's stand-in, or
        the real one in the sim with user namespaces)."""
        self.root = root
        self.env = {**os.environ, **(env or {})}
        self.dirs = {k: os.path.join(root, k) for k in
                     ("carts", "results", "library", "downloads", "saves", "run")}
        for d in self.dirs.values():
            os.makedirs(d, exist_ok=True)
        self.sock = os.path.join(self.dirs["run"], "s.sock")
        self.cmd = [sys.executable, "-B", SUPERVISOR, "--scope" if scope else "--no-scope", "--focus", "none",
                    "--socket", self.sock, "--runtime-dir", self.dirs["run"],
                    "--carts", self.dirs["carts"], "--results", self.dirs["results"],
                    "--library", self.dirs["library"], "--downloads", self.dirs["downloads"],
                    "--saves", self.dirs["saves"], "--bwrap", runner,
                    "--video-driver", "offscreen", "--game-env", "SDL_AUDIODRIVER=dummy",
                    "--download-stall", "3",
                    "--download-reserve", "0", "--launch-deadline", "20", *extra]
        self.proc = None
        self.clients = []

    def start(self):
        if os.path.exists(self.sock):
            os.remove(self.sock)
        log = open(os.path.join(self.root, "supervisor.out"), "a")
        self.proc = subprocess.Popen(self.cmd, stdout=log, stderr=subprocess.STDOUT, env=self.env)
        log.close()
        deadline = time.monotonic() + 15
        while not os.path.exists(self.sock):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("supervisor didn't start:\n" + self.output())
            time.sleep(0.05)
        # The socket is bound before the reap and reconcile; the first reply
        # comes after them.
        c = self.client()
        c.call("status", timeout=30)
        return c

    def client(self):
        c = Client(self.sock)
        self.clients.append(c)
        return c

    def output(self):
        try:
            with open(os.path.join(self.root, "supervisor.out")) as f:
                return f.read()[-4000:]
        except OSError:
            return ""

    def kill(self, sig=signal.SIGKILL):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(sig)
            self.proc.wait(timeout=10)
        for c in self.clients:
            c.close()
        self.clients = []

    def children(self):
        """pids the supervisor left running: its game and its download."""
        out = []
        for name in ("couchmix-game.pid", "couchmix-fetch.pid"):
            try:
                with open(os.path.join(self.dirs["run"], name)) as f:
                    out.append(int(f.read().split()[0]))
            except (OSError, ValueError, IndexError):
                pass
        return out

    def cleanup(self):
        self.kill()
        for pid in self.children():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def events(self):
        """events.jsonl, with events.jsonl.1 before it once it has rotated."""
        out = []
        for name in ("events.jsonl.1", "events.jsonl"):
            try:
                with open(os.path.join(self.dirs["results"], name)) as f:
                    for line in f:
                        out.append(json.loads(line))
            except OSError:
                pass
        return out

    def record(self, gid):
        with open(os.path.join(self.dirs["library"], gid, "game.json")) as f:
            return json.load(f)

    def played(self, gid, profile="default"):
        """A profile's history in the record on disk: {} for none."""
        return self.record(gid).get("played", {}).get(profile, {})

    def profiles(self):
        with open(os.path.join(self.root, "profiles.json")) as f:
            return json.load(f)

    def cart_path(self, gid):
        """The installed cart: its tree."""
        return os.path.join(self.dirs["library"], gid, "root")

    def save_path(self, gid, profile="default"):
        """The game's saves: a directory, its /save."""
        return os.path.join(self.dirs["saves"], profile, gid)


FAKE_RUNNER = r'''#!/usr/bin/env python3
# A stand-in for bwrap and the game in its jail (milestone 021): reads the
# arguments the supervisor gives bwrap, says the jail's first process on
# --info-fd as bwrap does, and runs a fake game under a fake reaper there,
# as bwrap's reaper runs the game. The game does what <dir>/fake-mode says:
# the shim's heartbeat lines (I, F, S, P, R) on COUCHMIX_HEARTBEAT_FD, a
# pause on S from COUCHMIX_CONTROL_FD until R, a save into the directory
# bound at /save, and load progress (A) as a game may send it. Each start
# is recorded in fake-argv.jsonl (bwrap's arguments).
import ctypes, json, os, signal, sys, threading, time
here = os.path.dirname(os.path.abspath(__file__))
mpath = os.path.join(here, "fake-mode")
mode = open(mpath).read().strip() if os.path.exists(mpath) else "run"
argv = sys.argv[1:]
with open(os.path.join(here, "fake-argv.jsonl"), "a") as f:
    f.write(json.dumps(argv) + "\n")
ARITY = {"--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2, "--dev-bind-try": 2,
         "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1, "--dir": 1, "--proc": 1,
         "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1, "--info-fd": 1, "--remount-ro": 1}
env, binds, info_fd, cmd, i = {}, {}, None, [], 0
while i < len(argv):
    a = argv[i]
    if a == "--":
        cmd = argv[i + 1:]
        break
    n = ARITY.get(a, 0)
    if a == "--setenv":
        env[argv[i + 1]] = argv[i + 2]
    elif a in ("--bind", "--ro-bind", "--dev-bind"):
        binds[argv[i + 2]] = argv[i + 1]
    elif a == "--info-fd":
        info_fd = int(argv[i + 1])
    i += 1 + n
if mode == "jail_failed":
    print("bwrap: Creating new namespace failed: Operation not permitted", file=sys.stderr, flush=True)
    sys.exit(1)
save_dir = binds.get("/save")
us = lambda: int(time.monotonic() * 1e6)


def die_with(sig=signal.SIGKILL):
    # As the jail's processes die with its first: the kernel kills a pid
    # namespace's processes when its init goes.
    try:
        ctypes.CDLL(None).prctl(1, int(sig), 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError):
        pass


def game():
    die_with()
    if mode == "missing_library":
        print(f"{cmd[0]}: error while loading shared libraries: libfoo.so.1: cannot open shared object file: "
              "No such file or directory", file=sys.stderr, flush=True)
        os._exit(127)
    fd = int(env.get("COUCHMIX_HEARTBEAT_FD", "-1"))
    hb = os.fdopen(fd, "w", buffering=1) if fd >= 0 else open(os.devnull, "w")
    ctl = int(env.get("COUCHMIX_CONTROL_FD", "-1"))
    held, quitting = [], []

    def control():
        while ctl >= 0:
            c = os.read(ctl, 1)
            if not c:
                return
            if c == b"S":
                held.append(1)
            elif c == b"R":
                held.clear()
            elif c == b"Q":
                held.clear()
                quitting.append(1)
    threading.Thread(target=control, daemon=True).start()

    def spawn_until_refused(limit=512):
        gate = threading.Event()
        n = 0
        while n < limit:
            try:
                threading.Thread(target=gate.wait, daemon=True).start()
            except RuntimeError:
                print(f"fake: thread {n + 1} refused", flush=True)
                return n
            n += 1
        print(f"fake: {n} threads and none refused", flush=True)
        return n
    if mode == "threads_at_start":
        print("fake: starting", flush=True)
        spawn_until_refused()
        os.abort()
    if mode == "stall":
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "stall_deaf":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        print("fake: starting", flush=True)
        while True:
            time.sleep(1)
    if mode == "frame_after_term":
        term = []
        signal.signal(signal.SIGTERM, lambda *_: term.append(1))
        print("fake: starting", flush=True)
        while not term:
            time.sleep(0.02)
        hb.write(f"I 1 {16 << 20} {us()}\n")
        for frame in range(1, 6):
            hb.write(f"F {frame} {us()}\n")
            time.sleep(1 / 60)
        time.sleep(0.3)
        os._exit(0)
    if mode == "slow_start":
        time.sleep(1.0)
    if mode == "chatty":
        print("fake: a chatty game", flush=True)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))

    def big_load(n=1, size=256 << 20, steps=12):
        for k in range(1, steps + 1):
            time.sleep(0.25)
            if mode == "load_log":
                print(f"load {n} step {k} " + "x" * 65536, flush=True)
            hb.write(f"A {n} {us()} {size * k // steps} {size}\n")

    def endless_loads():
        n = 1
        while True:
            time.sleep(0.25)
            hb.write(f"A {n} {us()} {1 << 20} {1 << 20}\n")
            n += 1
    if mode == "load_first":
        big_load()
    if mode == "load_first_endless":
        endless_loads()
    hb.write(f"I 1 {int(env.get('COUCHMIX_SAVE_MAX', '0'))} {us()}\n")
    frame = 0
    suspended = False
    while not stop:
        if held:
            # The shim: the frame loop stopped, a P every half second.
            if not suspended:
                suspended = True
                hb.write(f"S {frame} {us()}\n")
            hb.write(f"P {frame} {us()}\n")
            time.sleep(0.25)
            continue
        if suspended:
            suspended = False
            if not quitting:
                hb.write(f"R {frame} {us()}\n")
        frame += 1
        hb.write(f"F {frame} {us()}\n")
        if frame == 1 and mode == "crash":
            os.kill(os.getpid(), signal.SIGSEGV)
        if frame == 5 and save_dir and mode != "no_save":
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"fakesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if frame == 10 and save_dir and mode == "big_save":
            with open(os.path.join(save_dir, "huge.bin"), "wb") as f:
                f.truncate(int(env.get("COUCHMIX_SAVE_MAX", "0")) + 1)
        if mode == "chatty":
            print(f"chatty {frame} " + "x" * 2000, flush=True)
        if frame == 30 and mode == "load_endless":
            endless_loads()
        if frame == 30 and mode in ("load", "load_log"):
            big_load()
        if frame == 30 and mode in ("load_twice", "load_stall", "load_flat", "load_quiet"):
            loads = [(1, 256 << 20, 12)] + ([(2, 128 << 20, 6)] if mode == "load_twice" else [])
            for n, size, steps in loads:
                for k in range(1, steps + 1):
                    time.sleep(0.25)
                    if mode == "load_quiet" and k > 4:
                        while True:
                            time.sleep(1)
                    done = size * k // steps
                    if mode == "load_stall":
                        done = min(done, size // 3)
                    if mode == "load_flat":
                        done = 0
                    hb.write(f"A {n} {us()} {done} {size}\n")
            while mode in ("load_stall", "load_flat"):
                time.sleep(0.25)
                hb.write(f"A 1 {us()} {done} {size}\n")
        if frame == 30 and mode == "spin":
            while True:
                pass
        if frame == 30 and mode.startswith("threads_"):
            spawn_until_refused()
            if mode == "threads_abort":
                os.abort()
            if mode == "threads_load":
                big_load()
            while mode == "threads_hang":
                time.sleep(1)
        if frame == 12 and mode == "exit_early":
            os._exit(0)
        time.sleep(1 / 60)
    if mode == "stuck_exit":
        print("fake: saved, and stuck on the way out", flush=True)
        while True:
            time.sleep(1)
    os._exit(0)


def status(st):
    code = os.waitstatus_to_exitcode(st)
    return 128 - code if code < 0 else code


reaper = os.fork()
if reaper == 0:
    if "--die-with-parent" in argv:
        die_with()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a pid namespace's init has no handler
    pid = os.fork()
    if pid == 0:
        try:
            game()
        finally:
            os._exit(1)
    _, st = os.waitpid(pid, 0)
    os._exit(status(st))
if info_fd is not None:
    os.write(info_fd, json.dumps({"child-pid": reaper}).encode())
    os.close(info_fd)
_, st = os.waitpid(reaper, 0)
sys.exit(status(st))
'''


def fake_runner(root):
    path = os.path.join(root, "fake-runner")
    with open(path, "w") as f:
        f.write(FAKE_RUNNER)
    os.chmod(path, 0o755)
    return path


def set_fake_mode(root, mode):
    with open(os.path.join(root, "fake-mode"), "w") as f:
        f.write(mode)
