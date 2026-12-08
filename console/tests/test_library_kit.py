"""Shared pieces for the library tests: native programs written byte by
byte (as much of an ELF as the validator reads), carts zipped around them,
zips built by hand for the cases zipfile won't write (lying sizes,
encryption flags, bombs, symlinks), a supervisor run in a subprocess with a
client for its socket, a fake bwrap that runs a fake game speaking the
shim's heartbeat, and a real cart (countcart, compiled here) for the tests
that run the real jail.

No tests in here; the test_library_* modules import it.
"""

import functools
import hashlib
import io
import json
import os
import platform
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import warnings
import zipfile
import zlib

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(CONSOLE, "tests")
CARTS = os.path.join(CONSOLE, "carts", "out")
for p in (CONSOLE, TESTS):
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

DEFAULT_MANIFEST = {"couchmix": 1, "id": "com.example.game", "name": "Test Cart", "version": "1.2.3",
                    "exec": ["bin/game"], "runtime": "couchmix-1"}
NATIVE_MANIFEST = DEFAULT_MANIFEST
# An add-on for DEFAULT_MANIFEST's game: data, no program.
ADDON_MANIFEST = {"couchmix": 1, "id": "com.example.winter-levels", "name": "Winter Levels", "version": "1.0.0",
                  "addon": {"for": "com.example.game"}}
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


def _metadata(z, manifest, cover):
    if manifest is None:
        return
    obj = dict(manifest)
    obj.pop("cart", None)
    obj.pop("cover", None)
    if cover is not None:
        obj["cover"] = "cover.png" if cover.startswith(b"\x89PNG") else "cover.jpg"
    z.writestr(entry("manifest.json", compression=zipfile.ZIP_STORED), json.dumps(obj).encode())
    if cover is not None:
        z.writestr(entry(obj["cover"], compression=zipfile.ZIP_STORED), cover)


def with_manifest(data, manifest, cover=None):
    """Repack a valid test cart with a different embedded manifest and artwork."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(buf, "w") as dest:
        infos = src.infolist()
        if infos and infos[0].filename == "manifest.json":
            previous = json.loads(src.read(infos[0]))
            infos = infos[2 if previous.get("cover") in ("cover.png", "cover.jpg") else 1:]
        _metadata(dest, manifest, cover)
        for info in infos:
            dest.writestr(info, src.read(info))
    return buf.getvalue()


def cart(*, manifest=DEFAULT_MANIFEST, cover=None, program=None, files=(), program_name="bin/game",
         compression=zipfile.ZIP_DEFLATED):
    """A .cmx as bytes with its manifest and optional artwork first.
    program: what's at program_name, 0755 (default elf()), or False
    for nothing there. files: more entries, (name, bytes) or (name, bytes,
    unix mode); a name ending in / is a directory; duplicates allowed."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names
        with zipfile.ZipFile(buf, "w", compression) as z:
            _metadata(z, manifest, cover)
            if program is not False:
                z.writestr(entry(program_name, stat.S_IFREG | 0o755, compression),
                           elf() if program is None else program)
            for f in files:
                n, data, mode = (*f, None) if len(f) == 2 else f
                z.writestr(entry(n, mode, compression), data)
    return buf.getvalue()


def cart_manifest(data, manifest=DEFAULT_MANIFEST, *, cart_url=None, release=None, sha256=None, size="auto"):
    """Build a .cmx.json manifest dict for cart bytes `data`."""
    obj = dict(manifest) if isinstance(manifest, dict) else {}
    if release is not None:
        obj["release"] = release
    c = {"sha256": sha256 if sha256 is not None else hashlib.sha256(data).hexdigest()}
    if cart_url is not None:
        c["url"] = cart_url
    if size == "auto":
        c["size"] = len(data)
    elif size is not None:
        c["size"] = size
    obj["cart"] = c
    return obj


def cart_manifest_bytes(data, manifest=DEFAULT_MANIFEST, **kw):
    """Build a .cmx.json manifest as UTF-8 JSON bytes."""
    if isinstance(manifest, bytes):
        return manifest
    if isinstance(manifest, str):
        return manifest.encode("utf-8")
    return json.dumps(cart_manifest(data, manifest, **kw)).encode("utf-8")


def write_cart(path, data, manifest=DEFAULT_MANIFEST, **kw):
    """Write a .cmx file and its sibling .cmx.json manifest (unless manifest is None)."""
    path = os.fspath(path)
    write(path, data)
    if manifest is not None:
        write(path + ".json", cart_manifest_bytes(data, manifest, cart_url=os.path.basename(path), **kw))
    return path


def write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    return path


def raw_zip(entries, prefix=b"", manifest=DEFAULT_MANIFEST):
    """A zip built by hand. entries: dicts with name, data (what's stored),
    and optionally method, crc, usize (the declared uncompressed size),
    flags, mode (a unix mode, made on unix). Offsets are relative to the
    start of the zip, after prefix."""
    if manifest is not None:
        entries = [{"name": "manifest.json", "data": json.dumps(manifest).encode()}, *entries]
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
    entries = []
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
            _metadata(z, DEFAULT_MANIFEST, None)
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
    write(path + ".json", json.dumps(DEFAULT_MANIFEST).encode("utf-8"))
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


def console_cart(name):
    with open(os.path.join(CARTS, name), "rb") as f:
        return f.read()


def put_cart(directory, name, data=None, manifest=DEFAULT_MANIFEST):
    """A dev cart in a --carts directory: data (default cart()) as
    directory/name plus sibling directory/<name>.json. Returns name."""
    raw = cart(manifest=manifest) if data is None else data
    path = os.path.join(directory, name)
    write_cart(path, raw, manifest=manifest)
    return name


def put_tree(directory, name, manifest=DEFAULT_MANIFEST, program=None, files=()):
    """A dev cart that's a tree, as couchmix-dev leaves one: directory/name/
    with manifest.json, bin/game (default elf()) and files ((path, bytes)).
    Returns name."""
    root = os.path.join(directory, name)
    os.makedirs(os.path.join(root, "bin"))
    with open(os.path.join(root, "manifest.json"), "w") as f:
        json.dump(manifest, f)
    with open(os.path.join(root, "bin", "game"), "wb") as f:
        f.write(elf() if program is None else program)
    os.chmod(os.path.join(root, "bin", "game"), 0o755)
    for rel, data in files:
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        with open(os.path.join(root, rel), "wb") as f:
            f.write(data)
    return name


def bwrap_args(argv):
    """bwrap's arguments as the fake reads them: {"env": --setenv's,
    "binds": destination -> source (--bind, --ro-bind[-try], --dev-bind),
    "ro": the --ro-bind[-try] destinations, "flags": switches and launch barriers,
    "cmd": what runs in the jail}. argv is bwrap's arguments, without
    its name."""
    env, binds, ro, flags, cmd, i = {}, {}, set(), [], [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            cmd = argv[i + 1:]
            break
        n = BWRAP_ARITY.get(a, 0)
        if a == "--setenv":
            env[argv[i + 1]] = argv[i + 2]
        elif a in ("--bind", "--ro-bind", "--ro-bind-try", "--dev-bind"):
            binds[argv[i + 2]] = argv[i + 1]
            if a in ("--ro-bind", "--ro-bind-try"):
                ro.add(argv[i + 2])
        elif n == 0 or a == "--block-fd":
            flags.append(a)
        i += 1 + n
    return {"env": env, "binds": binds, "ro": ro, "flags": flags, "cmd": cmd}


BWRAP_ARITY = {"--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2,
               "--dev-bind-try": 2, "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1,
               "--dir": 1, "--proc": 1, "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1,
               "--info-fd": 1, "--remount-ro": 1, "--ro-bind-data": 2, "--block-fd": 1, "--sync-fd": 1}


def fake_starts(root):
    """Each start of the fake bwrap under root, in order, as bwrap_args()."""
    try:
        with open(os.path.join(root, "fake-argv.jsonl")) as f:
            return [bwrap_args(json.loads(line)) for line in f]
    except FileNotFoundError:
        return []


def fake_pids(root):
    """Each fake jail's pids, in order: {"jail": its first process, "game"}."""
    try:
        with open(os.path.join(root, "fake-pids.jsonl")) as f:
            return [json.loads(line) for line in f]
    except FileNotFoundError:
        return []


# ─── a supervisor to talk to ──────────────────────────────────────────────

SUPERVISOR = os.path.join(CONSOLE, "supervisor", "couchmix_supervisor.py")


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
        # shutdown first: on Linux a close doesn't end the recv() _read is
        # blocked in, and the supervisor wouldn't see this client go.
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class Supervisor:
    """The real supervisor in a subprocess, --no-scope, everything under root.
    scope=True runs each game in a systemd user scope, as on the Pi: that
    needs a user manager (the systemd sim, run-scope-tests.sh)."""

    def __init__(self, root, runner="bwrap", extra=(), env=None, scope=False, allow_private=True):
        """runner: the bwrap the supervisor runs (fake_runner's stand-in, or
        the real one in the sim with user namespaces)."""
        self.root = root
        self.env = {**os.environ, **(env or {})}
        self.dirs = {k: os.path.join(root, k) for k in
                     ("carts", "results", "library", "downloads", "saves", "run")}
        for d in self.dirs.values():
            os.makedirs(d, exist_ok=True)
        if runner != "bwrap" and "COUCHMIX_SHIM" not in self.env:
            from runner import jail
            if jail.find_shim() is None:
                shim = os.path.join(self.dirs["run"], "couchmix-shim.so")
                open(shim, "wb").close()
                self.env["COUCHMIX_SHIM"] = shim
        self.sock = os.path.join(self.dirs["run"], "s.sock")
        entry = SUPERVISOR if runner == "bwrap" else __file__
        self.cmd = [sys.executable, "-B", entry, "--scope" if scope else "--no-scope", "--focus", "none",
                    "--socket", self.sock, "--runtime-dir", self.dirs["run"],
                    "--carts", self.dirs["carts"], "--results", self.dirs["results"],
                    "--library", self.dirs["library"], "--downloads", self.dirs["downloads"],
                    "--saves", self.dirs["saves"], "--bwrap", runner,
                    # Offscreen GL is Mesa's llvmpipe, whose worker threads
                    # can leave a GL game hung in SDL_Quit after it saves
                    # (then killed at the quit grace): one thread, none hang.
                    "--drm", "", "--video-driver", "offscreen", "--game-env", "SDL_AUDIODRIVER=dummy",
                    "--game-env", "LP_NUM_THREADS=0",
                    "--download-stall", "3",
                    "--download-reserve", "0", "--launch-deadline", "20",
                    *(("--allow-private",) if allow_private else ()), *extra]
        self.proc = None
        self.clients = []
        self.log_client = None  # sync_log's own connection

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

    def pidfile(self):
        """The game's pidfile as the supervisor writes it: {"bwrap", "unit",
        "game", "jail"} (pids 0 when it didn't know them yet), or None."""
        try:
            with open(os.path.join(self.dirs["run"], "couchmix-game.pid")) as f:
                b, unit, game, jail = f.read().split()[:4]
            return {"bwrap": int(b), "unit": None if unit == "-" else unit, "game": int(game), "jail": int(jail)}
        except (OSError, ValueError):
            return None

    def children(self):
        """pids the supervisor left running: its game's (bwrap, the game and
        the jail's first process) and its download's."""
        out = []
        game = self.pidfile()
        if game:
            out += [p for p in (game["bwrap"], game["game"], game["jail"]) if p]
        try:
            with open(os.path.join(self.dirs["run"], "couchmix-fetch.pid")) as f:
                for line in f:
                    parts = line.split()
                    if parts:
                        out.append(int(parts[0]))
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

    def sync_log(self, timeout=10):
        """Every event the supervisor has logged so far in events.jsonl: it
        writes them from a thread of its own (JsonLog), a moment after the
        reply or event they go with. Nothing to wait for once it has
        stopped: SIGTERM flushes the log, SIGKILL loses what was queued."""
        if not self.proc or self.proc.poll() is not None:
            return
        if self.log_client is None or self.log_client not in self.clients:
            try:
                self.log_client = self.client()
            except OSError:
                return
        try:
            self.log_client.call("sync_log", timeout=timeout)
        except (OSError, TimeoutError):
            pass  # gone meanwhile: what's in the file is all there is

    def events(self):
        """events.jsonl, with events.jsonl.1 before it once it has rotated:
        everything logged before the call, while the supervisor runs."""
        self.sync_log()
        out = []
        for name in ("events.jsonl.1", "events.jsonl"):
            try:
                with open(os.path.join(self.dirs["results"], name)) as f:
                    for line in f:
                        if line.endswith("\n"):  # a concurrent append may still be in progress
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

    def cache_path(self, name):
        """A game's shader cache (name: its id, or dev-<cart>): its
        /var/cache/mesa, beside the saves."""
        return os.path.join(self.root, "caches", name)


FAKE_RUNNER = r'''#!/usr/bin/env python3
# A stand-in for bwrap and the game in its jail: reads the
# arguments the supervisor gives bwrap, says the jail's first process on
# --info-fd as bwrap does, and runs a fake game under a fake reaper there,
# as bwrap's reaper runs the game. The game does what <dir>/fake-mode says:
# the shim's heartbeat lines (I, F, S, R) on COUCHMIX_HEARTBEAT_FD, a
# pause on S from COUCHMIX_CONTROL_FD until R, a save into the directory
# bound at /save, and load progress (A) as a game may send it. Each start
# is recorded in fake-argv.jsonl (bwrap's arguments), and its jail's pids
# in fake-pids.jsonl. bwrap exits as the game did, a signal as 128 + n.
#
# Modes: run; stall (no frame, dies on SIGTERM); stall_deaf (ignores it);
# frame_after_term; slow_start (1 s before its first frame); chatty (2 KB of
# log a frame); crash, or trap (SIGSEGV after frame 1); crash_after_log
# (the loader's and bwrap's lines after its frames, then exit 127);
# missing_library (the loader's line, exit 127, before anything);
# jail_failed (bwrap's own failure, exit 1, no game); no_save; save_on_quit
# (its one save as it quits, not at frame 5); big_save (a
# save past COUCHMIX_SAVE_MAX at frame 10; big_save_late at frame 90); many_saves (10,001 files at
# frame 10); cache (128 KiB into its shader cache, bound at
# /var/cache/mesa, at frame 3, as Mesa writes it); big_cache (a file past
# the cache's 256 MiB cap there at frame 10); exit_early (exit 0 at frame
# 12); stuck_exit (never exits after a quit); spin (a loop at frame 30);
# load, load_log, load_twice, load_stall, load_flat, load_quiet,
# load_endless (at frame 30), load_first, load_first_endless (before the
# first frame); threads_play, threads_hang, threads_abort, threads_load
# (threads until one is refused, at frame 30), threads_at_start; slow_info
# (bwrap says the jail's pid 2 s late; the game stalls, as in stall);
# glfw (no SIGTERM handler, as GLFW has none: SIGTERM kills it; it saves
# and exits when its window is closed, which the kit's wlrctl says with
# <dir>/fake-closed; its window is <dir>/fake-window from its first frame;
# a Q writes <dir>/fake-q, "closed" or "open", as the window was then);
# glfw_deaf (the same, but it takes no notice of the close); glfw_slow
# (2.4 s to save once closed); glfw_load (a 5 s load at frame 30, which
# the close waits for); glfw_gone (closed, it takes its window down first,
# then saves 1.5 s later); slow_present (a game taking 1.8 s to present,
# before it stops at an S); stuck_paused (ignores resume and quit);
# drawn (the shim's D lines, the size it draws at, at frames 2 to 5:
# 1920x1080 twice, then 1280x720, then one that isn't numbers);
# drawn_exit (1920x1080 at frame 2, 1280x720 at frame 3, and an exit at
# frame 4).
import ctypes, json, os, signal, sys, threading, time
here = os.path.dirname(os.path.abspath(__file__))
mpath = os.path.join(here, "fake-mode")
mode = open(mpath).read().strip() if os.path.exists(mpath) else "run"
argv = sys.argv[1:]
with open(os.path.join(here, "fake-argv.jsonl"), "a") as f:
    f.write(json.dumps(argv) + "\n")
ARITY = {"--setenv": 2, "--bind": 2, "--ro-bind": 2, "--ro-bind-try": 2, "--dev-bind": 2, "--dev-bind-try": 2,
         "--symlink": 2, "--file": 2, "--perms": 1, "--size": 1, "--tmpfs": 1, "--dir": 1, "--proc": 1,
         "--dev": 1, "--chdir": 1, "--hostname": 1, "--seccomp": 1, "--info-fd": 1, "--remount-ro": 1,
         "--ro-bind-data": 2, "--block-fd": 1, "--sync-fd": 1}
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
cache_dir = binds.get("/var/cache/mesa")
xdg_cache_dir = binds.get("/var/cache/xdg")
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
    # The reaper's SIG_IGN isn't the game's: a game dies of SIGTERM unless
    # it handles it, as SDL's does.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if mode == "missing_library":
        print(f"{cmd[0]}: error while loading shared libraries: libfoo.so.1: cannot open shared object file: "
              "No such file or directory", file=sys.stderr, flush=True)
        os._exit(127)
    fd = int(env.get("COUCHMIX_HEARTBEAT_FD", "-1"))

    class Heartbeat:
        """As the shim's: a supervisor that's gone (EPIPE) doesn't end the
        game, which plays on until the next supervisor stops it."""
        def __init__(self, f):
            self.f = f

        def write(self, line):
            try:
                self.f.write(line)
            except OSError:
                pass
    hb = Heartbeat(os.fdopen(fd, "w", buffering=1) if fd >= 0 else open(os.devnull, "w"))
    glfw = mode in ("glfw", "glfw_deaf", "glfw_slow", "glfw_load", "glfw_gone")
    window, closed = os.path.join(here, "fake-window"), os.path.join(here, "fake-closed")
    for f in (window, closed, os.path.join(here, "fake-q")):
        if os.path.exists(f):
            os.remove(f)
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
                if glfw:
                    with open(os.path.join(here, "fake-q"), "w") as f:
                        f.write("closed" if os.path.exists(closed) else "open")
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
    if mode in ("stall", "slow_info"):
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
    if not glfw:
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
    suspended = noticed = False
    while not stop:
        if held and mode == "slow_present" and not suspended and not noticed:
            # A slow frame (saving or compiling a shader) delays the next pause checkpoint.
            noticed = True
            time.sleep(1.8)
            frame += 1
            hb.write(f"F {frame} {us()}\n")
            continue
        if held:
            if not suspended:
                suspended = True
                hb.write(f"S {frame} {us()}\n")
            while mode == "stuck_paused":
                time.sleep(1)
            time.sleep(0.25)
            continue
        noticed = False
        if suspended:
            suspended = False
            if not quitting:
                hb.write(f"R {frame} {us()}\n")
        frame += 1
        hb.write(f"F {frame} {us()}\n")
        if frame == 1 and glfw:
            open(window, "w").close()
        if glfw and mode != "glfw_deaf" and os.path.exists(closed):
            break
        if frame == 1 and mode in ("crash", "trap"):
            os.kill(os.getpid(), signal.SIGSEGV)
        if frame == 3 and mode == "crash_after_log":
            print(f"{cmd[0]}: error while loading shared libraries: liblate.so.1: cannot open shared object "
                  "file: No such file or directory", flush=True)
            print("bwrap: not the jail's: a line of the game's own", flush=True)
            os._exit(127)
        if mode == "drawn" and 2 <= frame <= 5:
            hb.write({2: f"D 1920 1080 {us()}\n", 3: f"D 1920 1080 {us()}\n", 4: f"D 1280 720 {us()}\n",
                      5: f"D wide high {us()}\n"}[frame])
        if mode == "drawn_exit" and 2 <= frame <= 4:
            if frame == 4:
                os._exit(0)
            hb.write({2: f"D 1920 1080 {us()}\n", 3: f"D 1280 720 {us()}\n"}[frame])
        if frame == 3 and mode == "junk":
            # Anything a game could write: a 32 MiB line, bytes that aren't
            # UTF-8, a frame that isn't a number, an "SR" line.
            hb.write("x" * (32 << 20) + "\n")
            try:
                hb.f.buffer.write(b"\xff\xfe junk\n")
                hb.f.buffer.flush()
            except OSError:
                pass
            hb.write(f"F three {us()}\n")
            hb.write(f"SR 3 {us()}\n")
        if frame == 5 and save_dir and mode not in ("no_save", "save_on_quit") and not glfw:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"fakesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if (frame, mode) in ((10, "big_save"), (90, "big_save_late")) and save_dir:
            with open(os.path.join(save_dir, "huge.bin"), "wb") as f:
                f.truncate(int(env.get("COUCHMIX_SAVE_MAX", "0")) + 1)
        if frame == 3 and cache_dir and mode == "cache":
            os.makedirs(os.path.join(cache_dir, "mesa_shader_cache_db", "part0"), exist_ok=True)
            with open(os.path.join(cache_dir, "mesa_shader_cache_db", "part0", "mesa_cache.db"), "wb") as f:
                f.write(b"s" * (128 << 10))
            if xdg_cache_dir:
                with open(os.path.join(xdg_cache_dir, "app.cache"), "wb") as f:
                    f.write(b"x" * (64 << 10))
        if frame == 10 and cache_dir and mode == "big_cache":
            with open(os.path.join(cache_dir, "huge.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and xdg_cache_dir and mode == "big_xdg_cache":
            with open(os.path.join(xdg_cache_dir, "huge-xdg.bin"), "wb") as f:
                f.truncate((256 << 20) + 1)
        if frame == 10 and save_dir and mode == "many_saves":
            os.makedirs(os.path.join(save_dir, "many"), exist_ok=True)
            for n in range(10001):
                open(os.path.join(save_dir, "many", str(n)), "w").close()
        if mode == "chatty":
            print(f"chatty {frame} " + "x" * 2000, flush=True)
        if frame == 30 and mode == "load_endless":
            endless_loads()
        if frame == 30 and mode in ("load", "load_log"):
            big_load()
        if frame == 30 and mode == "glfw_load":
            big_load(steps=20)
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
    if mode == "save_on_quit" and save_dir:
        with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
            f.write(b"quitsave")
        os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
    if glfw:
        if mode == "glfw_slow":
            time.sleep(2.4)
        if mode == "glfw_gone":
            os.remove(window)
            time.sleep(1.5)
        if save_dir:
            with open(os.path.join(save_dir, "save.tmp"), "wb") as f:
                f.write(b"closesave")
            os.replace(os.path.join(save_dir, "save.tmp"), os.path.join(save_dir, "save.bin"))
        if os.path.exists(window):
            os.remove(window)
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
    with open(os.path.join(here, "fake-pids.jsonl"), "a") as f:
        f.write(json.dumps({"jail": os.getpid(), "game": pid}) + "\n")
    _, st = os.waitpid(pid, 0)
    os._exit(status(st))
if info_fd is not None:
    if mode == "slow_info":
        time.sleep(2.0)  # a bwrap slow to say its jail's pid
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


FAKE_WLRCTL = r'''#!/bin/sh
# A stand-in for wlrctl, on the supervisor's PATH: each call goes in
# <dir>/fake-wlrctl.log. "toplevel close" tells the fake game its window
# was closed (fake-closed), and fails as wlrctl does when there's no such
# window (no fake-window: the game hasn't drawn, or has gone). With
# <dir>/fake-wlrctl-hang a close hangs instead, as a wlrctl that gets no
# answer.
here="$(dirname "$(dirname "$(readlink -f "$0")")")"
echo "$*" >> "$here/fake-wlrctl.log"
if [ "$1 $2" = "toplevel close" ]; then
  [ -e "$here/fake-wlrctl-hang" ] && exec sleep 5
  [ -e "$here/fake-window" ] || exit 1
  touch "$here/fake-closed"
fi
exit 0
'''


def fake_wlrctl(root):
    """The kit's wlrctl in <root>/bin: put that first on the supervisor's
    PATH. -> the directory."""
    d = os.path.join(root, "bin")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "wlrctl")
    with open(path, "w") as f:
        f.write(FAKE_WLRCTL)
    os.chmod(path, 0o755)
    return d


def fake_wlrctl_calls(root):
    try:
        with open(os.path.join(root, "fake-wlrctl.log")) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def set_fake_mode(root, mode):
    with open(os.path.join(root, "fake-mode"), "w") as f:
        f.write(mode)


# ─── a real cart, for the real jail ───────────────────────────────────────

COUNTCART_C = r'''/* countcart: the library tests' real cart, built by test_library_kit.py.
 * It counts its frames in its save, /save/counter, a decimal number: read
 * at the start, written every --save-every frames (default 30) and on quit,
 * each time to a temp file renamed over it. --crash-at N raises SIGSEGV on
 * frame N; --stall never draws; --frames N exits 0 after N frames.
 * Logs "countcart:" lines. */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static long counter;

static void save(void)
{
    FILE *f = fopen("/save/counter.tmp", "w");
    if (!f) {
        printf("countcart: can't save: %m\n");
        return;
    }
    fprintf(f, "%ld\n", counter);
    fflush(f);
    fsync(fileno(f));
    fclose(f);
    rename("/save/counter.tmp", "/save/counter");
}

int main(int argc, char **argv)
{
    long crash_at = 0, frames = 0, every = 30;
    int stall = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : "0";
        if (!strcmp(a, "--stall"))
            stall = 1;
        else if (!strcmp(a, "--crash-at"))
            crash_at = atol(v), i++;
        else if (!strcmp(a, "--frames"))
            frames = atol(v), i++;
        else if (!strcmp(a, "--save-every"))
            every = atol(v), i++;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    FILE *f = fopen("/save/counter", "r");
    if (f) {
        if (fscanf(f, "%ld", &counter) != 1)
            counter = 0;
        fclose(f);
    }
    printf("countcart: from %ld\n", counter);
    if (stall) {
        printf("countcart: stalling\n");
        for (;;)
            pause();
    }
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("countcart: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *w = SDL_CreateWindow("countcart", 0, 0, 160, 90, 0);
    SDL_Renderer *r = w ? SDL_CreateRenderer(w, -1, SDL_RENDERER_SOFTWARE) : NULL;
    if (!r) {
        printf("countcart: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    for (long frame = 1; !frames || frame <= frames; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                save();
                printf("countcart: quit at %ld\n", counter);
                return 0;
            }
        counter++;
        SDL_SetRenderDrawColor(r, frame % 256, 40, 80, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
        if (frame == crash_at) {
            printf("countcart: crashing at frame %ld\n", frame);
            raise(SIGSEGV);
        }
        if (every > 0 && frame % every == 0)
            save();
        SDL_Delay(16);
    }
    save();
    return 0;
}
'''

_jail = []


@functools.lru_cache(maxsize=1)
def countcart(manifest=DEFAULT_MANIFEST):
    """Build and pack the SDL2 counter game. Its arguments go in the sidecar."""
    with tempfile.TemporaryDirectory(prefix="countcart-") as d:
        src = os.path.join(d, "countcart.c")
        with open(src, "w") as f:
            f.write(COUNTCART_C)
        sdl = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True,
                             text=True, check=True).stdout.split()
        out = os.path.join(d, "game")
        subprocess.run(["cc", "-O1", "-Wall", "-o", out, src, *sdl], check=True, capture_output=True)
        with open(out, "rb") as f:
            return cart(program=f.read(), manifest=manifest)


def countcart_count(save_dir):
    """The counter in countcart's save, or None without one. A save that
    isn't a whole number fails the test that reads it."""
    try:
        with open(os.path.join(save_dir, "counter")) as f:
            text = f.read()
    except FileNotFoundError:
        return None
    if not text.endswith("\n") or not text.strip().isdigit():
        raise AssertionError(f"a torn save: {text!r}")
    return int(text)


def jail_works():
    """Whether the real jail can run here: bwrap able to make its
    namespaces and its own /proc (the sim with user namespaces, as
    run-library-tests.sh starts it), python3-seccomp, the shim, and cc
    with SDL2 for countcart. And an aarch64 machine: countcart is built
    here, and the validator takes only aarch64 programs."""
    if _jail:
        return _jail[0]
    ok = False
    try:
        from runner import jail
        if (platform.machine() in ("aarch64", "arm64") and shutil.which("bwrap") and shutil.which("cc") and jail.seccomp is not None and jail.find_shim()
                and subprocess.run(["pkg-config", "--exists", "sdl2"]).returncode == 0):
            r = subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                                "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True)
            ok = r.returncode == 0
    except (ImportError, OSError):
        ok = False
    _jail.append(ok)
    return ok


if __name__ == "__main__":
    # The fake bwrap records the mounts and flags but creates no namespace.
    # Only the fake runner uses this entry point. Real-jail cases exercise
    # the production network handshake.
    from unittest.mock import patch
    from supervisor import couchmix_supervisor
    with patch.object(couchmix_supervisor.cartjail.Jail, "start_network", lambda self: None):
        couchmix_supervisor.main()

