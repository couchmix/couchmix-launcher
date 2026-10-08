"""Shared pieces for the library tests: tiny wasm modules written byte by
byte, carts zipped around them, zips built by hand for the cases zipfile
won't write (lying sizes, encryption flags, bombs), a supervisor run in a
subprocess with a client for its socket, and a fake runner that writes the
runner's heartbeat and log lines.

No tests in here; the test_library_* modules import it.
"""

import io
import json
import os
import signal
import socket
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


# ─── wasm ─────────────────────────────────────────────────────────────────

def leb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def name(s):
    b = s.encode()
    return leb(len(b)) + b


def section(sid, payload):
    return bytes([sid]) + leb(len(payload)) + payload


def limits(lo, hi=None, flags=0):
    if hi is not None:
        flags |= 0x01
    return bytes([flags]) + leb(lo) + (leb(hi) if hi is not None else b"")


def imp_func(mod, field):
    return (mod, field, b"\x00" + leb(0))


def imp_mem(lo=1, hi=None, flags=0):
    return ("env", "memory", b"\x02" + limits(lo, hi, flags))


def imp_global(mod, field, valtype=0x7F, mutable=False):
    return (mod, field, bytes([0x03, valtype, int(mutable)]))


def imp_table(mod, field, lo=0, hi=None, elem=0x70):
    return (mod, field, bytes([0x01, elem]) + limits(lo, hi))


def imp_tag(mod, field):
    return (mod, field, b"\x04\x00" + leb(0))


def wasm(imports=(), funcs=("wc_get_info", "wc_render", "wc_init"), memory=(1, None, 0),
         export_memory=True, exports=(), customs=(), code=None, tail=b"", early=b""):
    """A module that's valid as far as the validator looks.

    imports: (module, name, desc) from imp_*; funcs: exported functions,
    defined here; memory: (min pages, max pages or None, extra flags) or
    None; exports: extra (name, kind, index); customs: custom sections
    (name, bytes) put after the exports, before the code section; early:
    raw bytes put right after the type section, before the imports; code:
    the code section's payload, or None for real empty bodies; tail: bytes
    after it."""
    out = b"\0asm\x01\x00\x00\x00"
    out += section(1, leb(1) + b"\x60\x00\x00")  # one type: () -> ()
    out += early
    if imports:
        out += section(2, leb(len(imports)) + b"".join(name(m) + name(f) + d for m, f, d in imports))
    out += section(3, leb(len(funcs)) + b"\x00" * len(funcs))
    if memory is not None:
        lo, hi, flags = memory
        out += section(5, leb(1) + limits(lo, hi, flags))
    nimp = sum(1 for _, _, d in imports if d[0] == 0)
    ex = [(f, 0, nimp + i) for i, f in enumerate(funcs)]
    if export_memory:
        ex.append(("memory", 2, 0))
    ex += list(exports)
    out += section(7, leb(len(ex)) + b"".join(name(n) + bytes([k]) + leb(i) for n, k, i in ex))
    for cname, payload in customs:
        out += section(0, name(cname) + payload)
    if code is None:
        code = leb(len(funcs)) + b"\x02\x00\x0b" * len(funcs)
    out += section(10, code)
    return out + tail


# ─── carts ────────────────────────────────────────────────────────────────

ABI = 4  # what the carts built here are for, and the runner plays
DEFAULT_MANIFEST = {"name": "Test Cart", "version": "1.2.3", "abi": ABI, "entry": "cart.wasm"}


def cart(manifest=DEFAULT_MANIFEST, wasm_bytes=None, files=(), wasm_name="cart.wasm",
         compression=zipfile.ZIP_DEFLATED):
    """A .wasc as bytes. manifest: dict, raw str/bytes, or None for none.
    files: extra (name, bytes), duplicates allowed."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names
        with zipfile.ZipFile(buf, "w", compression) as z:
            if manifest is not None:
                raw = manifest if isinstance(manifest, (str, bytes)) else json.dumps(manifest)
                z.writestr("manifest.json", raw)
            if wasm_bytes is not False:
                z.writestr(wasm_name, wasm() if wasm_bytes is None else wasm_bytes)
            for n, data in files:
                z.writestr(n, data)
    return buf.getvalue()


def sleb(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if (n == 0 and not b & 0x40) or (n == -1 and b & 0x40):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def peer_cart(addr, domains, title="Peer Cart"):
    """A cart that runs on the real runner and, in wc_init, dials addr with
    wc_peer_open and logs "peer open: ok" or "peer open: refused". It sets
    WC_FLAG_NET_PEER; the manifest grants domains."""
    INFO, ADDR, OPENED, REFUSED, FB = 1024, 2048, 2304, 2336, 4096
    opened, refused = b"peer open: ok", b"peer open: refused"

    def i32(n):
        return b"\x41" + sleb(n)

    def body(code):
        b = b"\x00" + code + b"\x0b"
        return leb(len(b)) + b

    def vec(items):
        return leb(len(items)) + b"".join(items)

    # wc_info_t: version, width, height, fb, the audio ring (none), input,
    # save, save size, time, host info, flags (WC_FLAG_NET_PEER).
    info = struct.pack("<13I", ABI, 8, 8, FB, 0, 0, 0, 0, 0, 0, 0, 0, 1 << 1)
    types = vec([b"\x60\x02\x7f\x7f\x01\x7f", b"\x60\x02\x7f\x7f\x00", b"\x60\x00\x01\x7f", b"\x60\x00\x00"])
    imports = vec([name("env") + name("wc_peer_open") + b"\x00" + leb(0),
                   name("env") + name("wc_log") + b"\x00" + leb(1)])
    exports = vec([name("memory") + b"\x02" + leb(0), name("wc_get_info") + b"\x00" + leb(2),
                   name("wc_init") + b"\x00" + leb(3), name("wc_render") + b"\x00" + leb(4)])
    init = (i32(ADDR) + i32(len(addr)) + b"\x10" + leb(0) + i32(0) + b"\x48"  # open, < 0?
            + b"\x04\x40" + i32(REFUSED) + i32(len(refused)) + b"\x10" + leb(1)
            + b"\x05" + i32(OPENED) + i32(len(opened)) + b"\x10" + leb(1) + b"\x0b")
    segs = [(INFO, info), (ADDR, addr.encode()), (OPENED, opened), (REFUSED, refused)]
    module = (b"\0asm\x01\x00\x00\x00" + section(1, types) + section(2, imports)
              + section(3, vec([leb(2), leb(3), leb(3)])) + section(5, vec([limits(1)]))
              + section(7, exports) + section(10, vec([body(i32(INFO)), body(init), body(b"")]))
              + section(11, vec([b"\x00" + i32(a) + b"\x0b" + leb(len(d)) + d for a, d in segs])))
    return cart(manifest={"name": title, "version": "1.0", "abi": ABI, "net": {"domains": list(domains)}},
                wasm_bytes=module)



def init_cart(title, init, locals_=b"\x00", version=ABI, manifest_abi=ABI):
    """A cart that runs on the real runner: an 8x8 screen it never draws
    on, and init as the body of its wc_init (locals_ declares its locals).
    version is what its wc_info_t says from the start; manifest_abi None
    leaves abi out of the manifest."""
    INFO, FB = 1024, 4096

    def body(code, decl=b"\x00"):
        b = decl + code + b"\x0b"
        return leb(len(b)) + b

    def vec(items):
        return leb(len(items)) + b"".join(items)

    info = struct.pack("<13I", version, 8, 8, FB, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    types = vec([b"\x60\x00\x01\x7f", b"\x60\x00\x00"])
    exports = vec([name("memory") + b"\x02" + leb(0), name("wc_get_info") + b"\x00" + leb(0),
                   name("wc_init") + b"\x00" + leb(1), name("wc_render") + b"\x00" + leb(2)])
    module = (b"\0asm\x01\x00\x00\x00" + section(1, types) + section(3, vec([leb(0), leb(1), leb(1)]))
              + section(5, vec([limits(1)])) + section(7, exports)
              + section(10, vec([body(b"\x41" + sleb(INFO)), body(init, locals_), body(b"")]))
              + section(11, vec([b"\x00\x41" + sleb(INFO) + b"\x0b" + leb(len(info)) + info])))
    manifest = {"name": title, "version": "1.0"}
    if manifest_abi is not None:
        manifest["abi"] = manifest_abi
    return cart(manifest=manifest, wasm_bytes=module)


def old_cart(title="Old Cart", version=3):
    """A cart built for another ABI whose manifest doesn't say so, like
    Chromium B.S.U.: the validator lets it through, and the runner refuses
    it when it reads version from its wc_info_t."""
    return init_cart(title, b"", version=version, manifest_abi=None)


def stall_cart(title="Stall Cart"):
    """Never finishes starting: wc_init spins forever, so there's never a
    frame."""
    return init_cart(title, b"\x03\x40\x0c\x00\x0b")  # loop, br 0, end


def slow_cart(count, title="Slow Cart"):
    """Slow to start: wc_init counts to count (unsigned 32-bit), then the
    cart runs. Counting to 2e9 took about 2 s in the Docker sim."""
    n = count - (1 << 32) if count >= 1 << 31 else count
    # local.get 0, i32.const 1, i32.add, local.tee 0, i32.const n, i32.lt_u, br_if 0
    step = b"\x20\x00\x41\x01\x6a\x22\x00\x41" + sleb(n) + b"\x49\x0d\x00"
    return init_cart(title, b"\x03\x40" + step + b"\x0b", locals_=b"\x01\x01\x7f")


# What thread_cart logs, in order, when its thread runs.
THREAD_LINES = ("thread cart: spawning", "thread cart: thread running", "thread cart: the main thread saw it")


def thread_cart_wasm(memory=(1, 16, 0x02), imported=True, spawn=True, start=True, export_memory=True,
                     memory_import=("env", "memory"), also_define=None):
    """A WASI-threads module, as wasm32-wasip1-threads builds them: it
    imports env.memory (shared) and wasi.thread-spawn, and exports
    wasi_thread_start. wc_init logs THREAD_LINES[0] and spawns a thread,
    which logs THREAD_LINES[1] and sets a flag with an atomic store;
    wc_render logs THREAD_LINES[2] once it sees the flag. An 8x8 screen it
    never draws on.

    memory: (min pages, max pages or None, flags), 0x02 shared, 0x04
    64-bit (the addresses are then i64). imported: the memory is imported
    as memory_import (module, name), else the module defines it. spawn:
    import wasi.thread-spawn (else wc_init only logs); start: export
    wasi_thread_start. also_define: a second memory's (min, max, flags),
    defined after the first."""
    INFO, FB, FLAG, TEXT = 1024, 4096, 8192, 12288
    lo, hi, flags = memory
    wide = bool(flags & 0x04)

    def addr(n):  # an address, i64 in a 64-bit memory
        return (b"\x42" if wide else b"\x41") + sleb(n)

    def vec(items):
        return leb(len(items)) + b"".join(items)

    def body(code):
        b = b"\x00" + code + b"\x0b"
        return leb(len(b)) + b

    texts, at = [], TEXT
    for t in THREAD_LINES + ("thread cart: spawn failed",):
        texts.append((at, t.encode()))
        at += len(t) + 1
    log_fn = 0
    spawn_fn = 1 if spawn else None
    first = 1 + int(spawn)  # the first defined function: after wc_log and thread-spawn

    def log(k):
        p, b = texts[k]
        return b"\x41" + sleb(p) + b"\x41" + sleb(len(b)) + b"\x10" + leb(log_fn)

    # Types: 0 () -> i32, 1 () -> (), 2 (i32, i32) -> () for wc_log and
    # wasi_thread_start, 3 (i32) -> i32 for thread-spawn.
    types = vec([b"\x60\x00\x01\x7f", b"\x60\x00\x00", b"\x60\x02\x7f\x7f\x00", b"\x60\x01\x7f\x01\x7f"])
    imports = [name("env") + name("wc_log") + b"\x00" + leb(2)]
    if spawn:
        imports.append(name("wasi") + name("thread-spawn") + b"\x00" + leb(3))
    if imported:
        imports.append(name(memory_import[0]) + name(memory_import[1]) + b"\x02" + limits(lo, hi, flags))
    store, load = b"\xfe\x17\x02\x00", b"\xfe\x10\x02\x00"  # i32.atomic.store / load
    init = log(0)
    if spawn:
        # i32.const 0, call thread-spawn, i32.const 0, i32.lt_s, if: log it failed
        init += b"\x41\x00\x10" + leb(spawn_fn) + b"\x41\x00\x48\x04\x40" + log(3) + b"\x0b"
    thread = log(1) + addr(FLAG) + b"\x41\x01" + store
    render = (addr(FLAG) + load + b"\x41\x01\x46\x04\x40"           # flag == 1?
              + addr(FLAG) + b"\x41\x02" + store + log(2) + b"\x0b")  # then 2, and say so once
    funcs = [leb(0), leb(1), leb(1)] + ([leb(2)] if start else [])
    codes = [body(b"\x41" + sleb(INFO)), body(init), body(render)] + ([body(thread)] if start else [])
    exports = [name("wc_get_info") + b"\x00" + leb(first), name("wc_init") + b"\x00" + leb(first + 1),
               name("wc_render") + b"\x00" + leb(first + 2)]
    if start:
        exports.append(name("wasi_thread_start") + b"\x00" + leb(first + 3))
    if export_memory:
        exports.append(name("memory") + b"\x02\x00")
    info = struct.pack("<13I", ABI, 8, 8, FB, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    segs = [(INFO, info)] + texts
    defined = ([] if imported else [limits(lo, hi, flags)]) + ([limits(*also_define)] if also_define else [])
    return (b"\0asm\x01\x00\x00\x00" + section(1, types) + section(2, vec(imports)) + section(3, vec(funcs))
            + (section(5, vec(defined)) if defined else b"")
            + section(7, vec(exports)) + section(10, vec(codes))
            # Active segments: each thread's instance writes them again, the
            # same bytes. (wasm-ld makes a shared memory's passive, and
            # writes them once.)
            + section(11, vec([b"\x00" + addr(a) + b"\x0b" + leb(len(d)) + d for a, d in segs])))


def thread_cart(title="Thread Cart", **kw):
    """A threaded cart (thread_cart_wasm, with kw) zipped with a manifest."""
    return cart(manifest={"name": title, "version": "1.0", "abi": ABI}, wasm_bytes=thread_cart_wasm(**kw))


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


def raw_zip(entries, prefix=b""):
    """A zip built by hand. entries: dicts with name, data (what's stored),
    and optionally method, crc, usize (the declared uncompressed size),
    flags. Offsets are relative to the start of the zip, after prefix."""
    local, central = b"", b""
    for e in entries:
        nm = e["name"].encode()
        data = e["data"]
        method = e.get("method", 0)
        crc = e.get("crc", zlib.crc32(data) if method == 0 else 0)
        usize = e.get("usize", len(data))
        flags = e.get("flags", 0)
        off = len(local)
        local += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, method, 0, 0x21,
                             crc, len(data), usize, len(nm), 0) + nm + data
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, flags, method, 0, 0x21,
                               crc, len(data), usize, len(nm), 0, 0, 0, 0, 0, off) + nm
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


def bomb_cart(unpacked, declared=None, head=None):
    """cart.wasm that really unpacks to `unpacked` bytes and declares
    `declared` (default: the truth)."""
    head = wasm() if head is None else head
    stream, crc = deflate_zeros(unpacked - len(head), head)
    return raw_zip([
        {"name": "manifest.json", "data": json.dumps(DEFAULT_MANIFEST).encode()},
        {"name": "cart.wasm", "data": stream, "method": 8, "crc": crc,
         "usize": unpacked if declared is None else declared},
    ])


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
            z.writestr("cart.wasm", wasm())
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

    def __init__(self, root, runner="wasmcart-run", extra=(), save_every=1, env=None, scope=False):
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
                    "--saves", self.dirs["saves"], "--runner", runner,
                    "--video-driver", "offscreen", "--game-env", "SDL_AUDIODRIVER=dummy",
                    "--save-every", str(save_every), "--download-stall", "3",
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
        return os.path.join(self.dirs["library"], gid, "cart.wasc")

    def save_path(self, gid, profile="default"):
        return os.path.join(self.dirs["saves"], profile, gid + ".sav")


FAKE_RUNNER = r'''#!/usr/bin/env python3
# A stand-in for wasmcart-run: does what <dir>/fake-mode says, writes
# heartbeat lines like the real one, pauses on SIGUSR1 and resumes on
# SIGUSR2 as the couchmix runner does, and records how it was started (its
# arguments, and the player slots it was given).
import json, os, signal, sys, time
here = os.path.dirname(os.path.abspath(__file__))
mpath = os.path.join(here, "fake-mode")
mode = open(mpath).read().strip() if os.path.exists(mpath) else "run"
with open(os.path.join(here, "fake-argv.jsonl"), "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.path.join(here, "fake-slots.jsonl"), "a") as f:
    f.write(json.dumps(os.environ.get("COUCHMIX_PAD_SLOTS")) + "\n")
fd = int(os.environ.get("COUCHMIX_HEARTBEAT_FD", "-1"))
hb = os.fdopen(fd, "w", buffering=1) if fd >= 0 else open(os.devnull, "w")
us = lambda: int(time.monotonic() * 1e6)
# The real runner's lines (wasmcart-native couchmix branch): a refusal fails
# the load, and main() then says "failed to load". abi is a v3 cart, abi_new
# one from a wasmcart newer than the runner.
if mode in ("abi", "abi_new"):
    print("wasmcart: loading cart", flush=True)
    print(f"wasmcart: ABI version mismatch: cart={3 if mode == 'abi' else 5}, host supports 4-4. "
          "Rebuild the cart against the current wasmcart.h.", flush=True)
    print(f"wasmcart: failed to load {sys.argv[1]}", flush=True)
    sys.exit(1)
if mode == "save_too_large":
    print("wasmcart: save region too large: 8388608 bytes, this host keeps at most 4194304", flush=True)
    print(f"wasmcart: failed to load {sys.argv[1]}", flush=True)
    sys.exit(1)
if mode == "save_oob":
    print("wasmcart: save region out of bounds: 64 bytes at 4294967200, memory is 65536 bytes", flush=True)
    print(f"wasmcart: failed to load {sys.argv[1]}", flush=True)
    sys.exit(1)
if mode == "locked_then_crash":
    # The check after wc_init: logged, the save locked, the load goes on;
    # then the cart dies before its first frame for its own reasons.
    print("wasmcart: save region out of bounds: 64 bytes at 4294967200, memory is 65536 bytes", flush=True)
    print("wasmcart: loaded Test Cart (320x240, 2D, ABI v4)", flush=True)
    sys.exit(1)
if mode == "trap":
    hb.write(f"F 1 {us()}\n")
    print("wasmcart: cart trapped, exiting", flush=True)
    sys.exit(1)
def spawn_until_refused(limit=512):
    """Threads that wait forever, until the kernel refuses one (a scope's
    TasksMax): how many it started. Bounded, for a run without a limit."""
    import threading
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
    # Refused a thread as it starts, and gone at once, scope and all: the
    # case the watchdog can miss. (The real runner waits for node's
    # workers instead, and that hang is caught.)
    print("wasmcart: loading cart", flush=True)
    spawn_until_refused()
    os.abort()
if mode == "stall":
    # Stuck in wc_init: loaded, but never a frame.
    print("wasmcart: loading cart", flush=True)
    hb.write(f"I 4 8 {us()}\n")
    while True:
        time.sleep(1)
if mode == "stall_deaf":
    # Stuck in wc_init, and deaf to SIGTERM there.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("wasmcart: loading cart", flush=True)
    while True:
        time.sleep(1)
if mode == "frame_after_term":
    # Stuck in wc_init until a SIGTERM, then its first frames on the way out.
    term = []
    signal.signal(signal.SIGTERM, lambda *_: term.append(1))
    print("wasmcart: loading cart", flush=True)
    while not term:
        time.sleep(0.02)
    for frame in range(1, 6):
        hb.write(f"F {frame} {us()}\n")
        time.sleep(1 / 60)
    time.sleep(0.3)
    sys.exit(0)
if mode == "slow_start":
    time.sleep(1.0)  # a long wc_init that does end
if mode == "chatty":
    print("wasmcart: loading a chatty cart", flush=True)
if mode == "moved":
    print("wasmcart: save region moved during wc_init (8 bytes at 1024, then 8 at 2048): "
          "not saving, so the save on disk survives", flush=True)
save = sys.argv[sys.argv.index("--save") + 1] if "--save" in sys.argv and mode != "moved" else None
stop = []
signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
held = []  # suspended by the supervisor
signal.signal(signal.SIGUSR1, lambda *_: held.append(1))
signal.signal(signal.SIGUSR2, lambda *_: held.clear())
def big_load(n=1, size=256 << 20, steps=12):
    """One long asset load, as the runner reports it (wasmcart-native's
    "A <load> <us> <done> <total>"): 3 s, the bytes moving four times a
    second. SIGTERM and SIGUSR1 wait for it, as in the real one."""
    for i in range(1, steps + 1):
        time.sleep(0.25)
        if mode == "load_log":
            print(f"load {n} step {i} " + "x" * 65536, flush=True)
        hb.write(f"A {n} {us()} {size * i // steps} {size}\n")
def endless_loads():
    """A cart stuck in a loop that loads a 1 MiB asset inside one frame (a
    retry of a load that fails its CRC, say): a new load number, all its
    bytes in, four times a second, for ever."""
    n = 1
    while True:
        time.sleep(0.25)
        hb.write(f"A {n} {us()} {1 << 20} {1 << 20}\n")
        n += 1
# The loads in wc_init, before the cart is loaded (the runner reports
# those too): load_first's take 3 s, load_first_endless's never end.
if mode == "load_first":
    big_load()
if mode == "load_first_endless":
    endless_loads()
hb.write(f"I 4 8 {us()}\n")
frame = 0
suspended = False
while not stop:
    if held:
        # No frames while suspended, but a heartbeat every 250 ms.
        if not suspended:
            suspended = True
            hb.write(f"S {frame} {us()}\n")
        hb.write(f"P {frame} {us()}\n")
        time.sleep(0.25)
        continue
    if suspended:
        suspended = False
        hb.write(f"R {frame} {us()}\n")
    frame += 1
    hb.write(f"F {frame} {us()}\n")
    if frame == 5 and save:
        with open(save + ".tmp", "wb") as f:
            f.write(b"fakesave")
        os.replace(save + ".tmp", save)
        hb.write(f"W {frame} {us()}\n")
    if frame == 6:
        hb.write(f"E 0 {us()} write_failed\n")
    if frame == 7 and mode == "set_aside":
        hb.write(f"E 0 {us()} save_set_aside\n")
    if frame == 8 and mode == "locked":
        print("wasmcart: save region out of bounds: 64 bytes at 4294967200, memory is 65536 bytes", flush=True)
    if frame == 12 and mode == "locked":
        sys.exit(0)
    if mode == "chatty":
        print(f"chatty {frame} " + "x" * 2000, flush=True)
    if frame == 30 and mode == "load_endless":
        endless_loads()
    if frame == 30 and mode in ("load", "load_log"):
        big_load()  # 3 s without a frame, then frames again
    if frame == 30 and mode in ("load_twice", "load_stall", "load_flat", "load_quiet"):
        # load_stall's bytes stop after 1 s but its lines go on; load_flat's
        # never move off 0; load_quiet's lines stop after 1 s, as a read
        # stuck on the card would; load_twice has two loads, back to back.
        loads = [(1, 256 << 20, 12)] + ([(2, 128 << 20, 6)] if mode == "load_twice" else [])
        for n, size, steps in loads:
            for i in range(1, steps + 1):
                time.sleep(0.25)
                if mode == "load_quiet" and i > 4:
                    while True:
                        time.sleep(1)
                done = size * i // steps
                if mode == "load_stall":
                    done = min(done, size // 3)
                if mode == "load_flat":
                    done = 0
                hb.write(f"A {n} {us()} {done} {size}\n")
        while mode in ("load_stall", "load_flat"):
            time.sleep(0.25)
            hb.write(f"A 1 {us()} {done} {size}\n")
    if frame == 30 and mode == "spin":
        # A cart that loops forever inside wc_render, on the main thread.
        while True:
            pass
    if frame == 30 and mode.startswith("threads_"):
        # A thread leak mid-game, until one is refused; then it aborts, or
        # hangs as the real runner does (waiting for a thread that never
        # started), or plays on as it does without SDL's audio thread.
        spawn_until_refused()
        if mode == "threads_abort":
            os.abort()
        if mode == "threads_load":
            big_load()  # refused mid-frame, with a long load still to go in it
        while mode == "threads_hang":
            time.sleep(1)
    time.sleep(1 / 60)
if mode == "stuck_exit":
    # Saved, then stuck on the way out, as the real one was in node's
    # platform teardown.
    print("wasmcart: shutting down", flush=True)
    while True:
        time.sleep(1)
sys.exit(0)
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
