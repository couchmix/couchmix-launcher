"""Install-time cart validation.

A cart is validated once, when it's downloaded, and the result goes into
the game's record; a launch only checks that the file is the one that was
installed. Standard library only. Every declared size is checked against
the caps before a byte is inflated, so a zip bomb costs nothing; the
structural checks read the manifest and the wasm only up to its export
section.

What's checked, and why (see docs/MILESTONE_003.md):

  The zip. Python's zipfile and the runner's miniz have to agree on what's
  in the archive, so anything they could read differently is refused:
  prepended data, duplicate names, names that differ only in case (miniz
  looks files up case-insensitively). Stored and deflate only, nothing
  encrypted, every declared size under the caps, and the entry count and
  the directory's size checked before zipfile builds an object per entry.
  One file over its cap is file_too_large; the whole cart over one of
  its caps, too_large. Archives over 4 GiB
  are zip64, which both read, and so are entries whose offset only their
  zip64 field gives (Python's zipfile writes them from 2 GiB on). With
  full=True (the
  install), every entry is then inflated once, output discarded, so a
  damaged or badly spliced download fails its CRC here and not mid-game.

  The manifest. Absent is fine (the runner has defaults). Present but not
  a JSON object is a damaged cart. The runner (cJSON) reads keys ignoring
  case and takes the first of two the same, Python's json the reverse, so
  keys that collide are refused and the rest are read case-insensitively.
  The runner plays ABI 4 only, so a manifest naming any other `abi` is
  refused: v1-v3 carts read v4's pads at the wrong offsets, and newer ones
  are unknown. A manifest that doesn't say, or no manifest (the spec makes
  it optional), is the runner's to judge: it checks the version the cart
  reports in wc_info_t and refuses a wrong one at load.

  The wasm. It must export wc_get_info, wc_render and memory (or import
  it, below); import only from modules the runner provides; not
  import wc_frame_yield while built with asyncify (the runner's stub never
  resumes it, so the cart hangs on its first frame); not import tags, a
  table it needs entries in, or a global the runner's stub (a mutable i32)
  can't stand in for, all of which fail to instantiate; not import
  env.invoke_* (stubbed to return 0, so every call through them is
  skipped); not use 64-bit memory or limits V8 won't compile; and start
  within the memory budget. Shared memory the cart defines itself is fine.
  GL functions the runner only stubs are listed as a note for the game
  page, not refused.

  An imported memory (since 2026-10-08), as the runner takes it: it builds
  the memory to the cart's own limits under whatever name the cart
  imports it, and takes it when the cart doesn't export one. Its maximum,
  if it has one, counts against the budget too. Only one memory then: the
  runner builds only the first imported one, and though it would run one
  beside memories the module defines, the budget is counted for one.

  Threaded carts (WASI threads, as wasm32-wasip1-threads builds them; the
  runner runs each thread as a node worker on the one memory): imported
  wasi.thread-spawn and exported wasi_thread_start, both or neither, and
  an imported memory that's shared (so it has a maximum, which is what
  all the threads may grow it to), and not from "wasi", whose imports
  the runner makes thread-spawn alone for a threaded cart. The runner
  refuses a threaded cart that breaks any of these. Anything else from
  "wasi" is refused as any module the runner only stubs is.

  Network domains, as the spec says: no wildcards, raw IPs (in any spelling
  the resolver would take as one), localhost, ports or schemes, and at most
  8 (the runner silently keeps the first 8).

    python3 validate.py CART.wasc [URL]     prints the result as JSON
"""

import hashlib
import ipaddress
import json
import os
import re
import string
import struct
import sys
import time
import zipfile
import zlib

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import urls  # noqa: E402

MiB = 1 << 20
GiB = 1 << 30
# What a cart may be (docs/MILESTONE_003.md, raised on 2026-10-07). The
# runner reads only an archive's central directory to open it, and an
# asset only when the cart asks for it, so the archive's own size costs
# nothing at launch: the download and the unpacked total are bounded by
# the card (and by how long a pass over the file takes: ~90 MiB/s on the
# Pi's SD card, at install only). What one entry may be is the runner's:
# an asset is loaded whole into the cart's memory, under the game's 1 GiB
# MemoryMax.
CAPS = {
    "wasc_bytes": 16 * GiB,       # the download
    # cart.wasm, uncompressed. The runner keeps it for the cart's life, V8
    # keeps its own copy and the code it compiles, and a data segment is
    # copied into the cart's memory: in the sim, under a 1 GiB limit, a
    # 128 MiB module peaked at 540-620 MiB before the cart did anything,
    # and a 256 MiB one at the limit. V8's own limit is 1 GiB.
    "wasm_bytes": 128 * MiB,
    # Any other single entry. Loaded whole into the cart's memory (the
    # ABI has no offset). 256 MiB until 2026-10-08: since milestone 019 a
    # long load sends progress on the heartbeat fd instead of looking like
    # a hang (up to --load-deadline, 30 s), and a WASI thread's load goes
    # straight into the shared memory. A cold 512 MiB load takes about
    # 6.5 s on the Pi and leaves about 350 MiB of the game's 1 GiB. The
    # reference host drops assets over 256 MiB, so a cart with a bigger
    # one plays here and not there.
    "entry_bytes": 512 * MiB,
    "total_bytes": 64 * GiB,      # everything, uncompressed
    # The reference host's MAX_ARCHIVE_ENTRIES: a cart it runs isn't
    # refused here for having many small assets. The quick check runs
    # under the supervisor's lock, and its cost is the entry count's.
    "entries": 100_000,
    # The central directory. zipfile reads it whole and keeps each entry's
    # extra field and comment, so its size is what the check costs in
    # memory, about twice over: the entry count alone doesn't bound it
    # (64 KiB comments). 100,000 entries with 255-byte names and zip64
    # fields are 33 MiB.
    "directory_bytes": 64 * MiB,
    "manifest_bytes": 1 * MiB,
}
# Whatever the caps say: the runner's wc_asset_size and wc_load_asset give
# sizes as int32 (wasmcart-native src/asset_loader.c), so a bigger entry
# reports a wrong size and can't be loaded.
RUNNER_ENTRY_MAX = (1 << 31) - 1
DEFAULT_MEMORY_BUDGET = 1024 * MiB
# The one cart ABI the runner plays (wasmcart-native's couchmix-v4:
# WC_MIN_ABI_VERSION and WC_ABI_VERSION are both 4).
ABI = 4
MAX_DOMAINS = 8
MAX_ENTRY_NAME = 255  # the runner copies manifest.entry into a char[256]
PAGE = 64 * 1024
ZIP_MAGIC = b"PK\x03\x04"
WASM_MAGIC = b"\0asm"
ALLOWED_MODULES = {"env", "gl", "wasi_snapshot_preview1", "wasi_unstable"}
# WASI threads: wasi.thread-spawn, the one import from "wasi" the runner
# provides (cart_host.cpp, 3b), and the export each thread starts in.
THREAD_SPAWN = ("wasi", "thread-spawn")
THREAD_START = "wasi_thread_start"
# A 32-bit memory's most pages (4 GiB): V8 won't compile a bigger limit.
MAX_PAGES = 65536

# The walk stops at the export section, the last one it needs, or at
# anything that only comes after it. A module is a dozen sections plus a
# few custom ones; thousands of empty custom sections are a way to make
# Python spin (3.5 s per 16 MiB of zeros on the Pi), not a cart.
_EXPORT = 7
_AFTER_EXPORTS = {8, 9, 10, 11, 12}
_KNOWN_SECTIONS = set(range(0, 14))
MAX_SECTIONS = 1000
MAX_PARSED_SECTION = 16 * MiB  # imports, memories, exports: read whole

# The runner's import stubs (cart_host.cpp): what each kind can stand in for.
_I32, _FUNCREF = 0x7F, 0x70

# miniz and cJSON compare names with ASCII tolower, nothing more.
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def fold(s):
    return s.translate(_ASCII_LOWER)


class Refused(Exception):
    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def mib(n):
    """A size for a detail line: bytes, MiB, or GiB from 1 GiB up."""
    if n >= GiB:
        return f"{n / GiB:.1f}".removesuffix(".0") + " GiB"
    return f"{n / MiB:.0f} MiB" if n >= MiB else f"{n} bytes"


# ─── wasm prefix parsing ──────────────────────────────────────────────────

class _Stream:
    """Reads a wasm module from a file object, counting what it inflates."""

    def __init__(self, f, limit):
        self.f = f
        self.limit = limit
        self.pos = 0

    def read(self, n):
        if self.pos + n > self.limit:
            raise Refused("wasm_damaged", "cart.wasm ends in the middle of a section")
        out = bytearray()
        while len(out) < n:
            chunk = self.f.read(min(n - len(out), MiB))
            if not chunk:
                raise Refused("wasm_damaged", "cart.wasm ends in the middle of a section")
            out += chunk
        self.pos += n
        return bytes(out)

    def skip(self, n):
        while n:
            k = min(n, MiB)
            self.read(k)
            n -= k

    def byte(self):
        """One byte, or None at the end of the module."""
        if self.pos >= self.limit:
            return None
        b = self.f.read(1)
        if not b:
            return None
        self.pos += 1
        return b[0]

    def leb(self):
        result = shift = 0
        for _ in range(5):
            b = self.byte()
            if b is None:
                raise Refused("wasm_damaged", "cart.wasm ends in the middle of a section header")
            result |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return result
        raise Refused("wasm_damaged", "bad section size in cart.wasm")


class _Buf:
    """Parses one section already read into memory."""

    def __init__(self, data):
        self.d = data
        self.p = 0

    def byte(self):
        if self.p >= len(self.d):
            raise Refused("wasm_damaged", "a section of cart.wasm is cut short")
        b = self.d[self.p]
        self.p += 1
        return b

    def leb(self, max_bytes=5):
        result = shift = 0
        for _ in range(max_bytes):
            b = self.byte()
            result |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return result
        raise Refused("wasm_damaged", "bad number in cart.wasm")

    def name(self):
        n = self.leb()
        if self.p + n > len(self.d):
            raise Refused("wasm_damaged", "a name in cart.wasm is cut short")
        raw = self.d[self.p:self.p + n]
        self.p += n
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            raise Refused("wasm_damaged", "a name in cart.wasm isn't UTF-8") from None

    def limits(self):
        """(flags, min, max or None). 64-bit memories use 64-bit numbers."""
        flags = self.byte()
        if flags & ~0x07:
            raise Refused("wasm_damaged", f"unknown limits flags {flags:#x} in cart.wasm")
        width = 10 if flags & 0x04 else 5
        lo = self.leb(width)
        hi = self.leb(width) if flags & 0x01 else None
        return flags, lo, hi


def parse_wasm_prefix(f, size):
    """Read a wasm module's sections up to its export section.

    Returns {"imports": [(module, name, kind, desc)], "exports": {name: kind},
    "memories": [(flags, min, max)], "prefix_bytes": n}. desc is the limits
    for a memory, (element type, limits) for a table, (value type, mutable)
    for a global, None otherwise."""
    s = _Stream(f, size)
    if s.read(4) != WASM_MAGIC:
        raise Refused("wasm_damaged", "cart.wasm isn't a WebAssembly module")
    if s.read(4) != b"\x01\x00\x00\x00":
        raise Refused("wasm_damaged", "cart.wasm is a WebAssembly version this console can't run")
    imports, exports, memories = [], {}, []
    for _ in range(MAX_SECTIONS):
        sid = s.byte()
        if sid is None or sid in _AFTER_EXPORTS:
            break
        if sid not in _KNOWN_SECTIONS:
            raise Refused("wasm_damaged", f"unknown section {sid} in cart.wasm")
        length = s.leb()
        if sid not in (2, 5, 7):
            s.skip(length)
            continue
        if length > MAX_PARSED_SECTION:
            raise Refused("wasm_damaged", f"section {sid} of cart.wasm is {mib(length)}; "
                                          f"the limit is {mib(MAX_PARSED_SECTION)}")
        b = _Buf(s.read(length))
        count = b.leb()
        for _ in range(count):
            if sid == 2:
                mod, name = b.name(), b.name()
                kind = b.byte()
                desc = None
                if kind == 0:
                    b.leb()
                elif kind == 1:
                    desc = (b.byte(), b.limits())
                elif kind == 2:
                    desc = b.limits()
                elif kind == 3:
                    desc = (b.byte(), b.byte())
                elif kind == 4:
                    b.byte()
                    b.leb()
                else:
                    raise Refused("wasm_damaged", f"unknown import kind {kind} in cart.wasm")
                imports.append((mod, name, kind, desc))
            elif sid == 5:
                memories.append(b.limits())
            else:
                name = b.name()
                kind = b.byte()
                b.leb()
                exports[name] = kind
        if sid == _EXPORT:
            break
    else:
        raise Refused("wasm_damaged", f"cart.wasm has more than {MAX_SECTIONS} sections before its code")
    return {"imports": imports, "exports": exports, "memories": memories, "prefix_bytes": s.pos}


def is_gl_import(mod, name, kind):
    """The runner's own test (cart_host.cpp): anything from "gl", or an env
    function named gl<Capital>."""
    return mod == "gl" or (mod == "env" and kind == 0 and len(name) > 2
                           and name.startswith("gl") and name[2].isupper())


def check_limits(lo, hi, shared):
    """Refuse memory limits V8 won't compile (the runner's compile error)."""
    if shared and hi is None:
        raise Refused("wasm_memory", "cart.wasm's memory is shared but has no maximum")
    if hi is not None and lo > hi:
        raise Refused("wasm_memory", f"cart.wasm's memory starts at {lo} pages, more than its maximum of {hi}")
    if max(lo, hi or 0) > MAX_PAGES:
        raise Refused("wasm_memory", f"cart.wasm's memory goes up to {max(lo, hi or 0)} pages; "
                                     f"WebAssembly's limit is {MAX_PAGES} (4 GiB)")


def check_wasm(facts, budget):
    """Refuse a module the runner can't run. Returns (gl, stubbed_gl, mem)."""
    ex = facts["exports"]
    for fn in ("wc_get_info", "wc_render"):
        if ex.get(fn) != 0:
            raise Refused("wasm_missing_export", f"cart.wasm doesn't export the function {fn}")
    mem_imports = [(mod, name, desc) for mod, name, kind, desc in facts["imports"] if kind == 2]
    # The runner takes the exported memory, else the one it built for the
    # import: a cart that imports it needn't export it.
    if ex.get("memory", 2) != 2 or ("memory" not in ex and not mem_imports):
        raise Refused("wasm_missing_export", "cart.wasm doesn't export its memory")
    # wc_frame_yield only matters to a cart built with asyncify: the stub
    # returns without unwinding, and the cart waits forever for its rewind.
    # Elsewhere the import is a harmless no-op.
    asyncify = "wc_yield_buffer" in ex or any(n.startswith("asyncify_") for n in ex)
    gl, stubbed, threaded = False, [], False
    for mod, name, kind, desc in facts["imports"]:
        if (mod, name) == THREAD_SPAWN and kind == 0:
            threaded = True
            continue
        if kind == 2:
            # A memory, under whatever module and name: the runner builds
            # it there, to its own limits (below). From "gl" it makes the
            # cart a GL cart, as any import from "gl" does.
            gl = gl or is_gl_import(mod, name, kind)
            continue
        if mod == THREAD_SPAWN[0]:
            raise Refused("wasm_bad_import", f"cart.wasm imports {mod}.{name}; from {mod!r} this console "
                                             f"provides only the function {THREAD_SPAWN[1]}")
        if mod not in ALLOWED_MODULES:
            raise Refused("wasm_bad_import",
                          f"cart.wasm imports from {mod!r}, which this console doesn't provide")
        if mod == "env" and name == "wc_frame_yield" and asyncify:
            raise Refused("wasm_frame_yield",
                          "the cart needs wc_frame_yield, which this console doesn't support")
        if kind == 0 and mod == "env" and name.startswith("invoke_"):
            raise Refused("wasm_bad_import",
                          f"cart.wasm imports {name}, for C++ exceptions or setjmp, "
                          "which this console doesn't support")
        # The stub table is funcref, empty, with no maximum.
        if kind == 1 and (desc[0] != _FUNCREF or desc[1][1] > 0 or desc[1][2] is not None):
            raise Refused("wasm_bad_import", f"cart.wasm imports a table ({mod}.{name}) this console can't provide")
        if kind == 3 and desc != (_I32, 1):
            raise Refused("wasm_bad_import", f"cart.wasm imports a global ({mod}.{name}) this console can't provide")
        if kind == 4:
            raise Refused("wasm_bad_import", f"cart.wasm imports an exception tag ({mod}.{name}), "
                                             "which this console doesn't provide")
        if is_gl_import(mod, name, kind):
            gl = True
            if kind == 0 and name not in RUNNER_GL:
                stubbed.append(name)
    # The runner's own checks (cart_host.cpp, 3b): the two come in pairs,
    # and the threads share an imported memory.
    started = ex.get(THREAD_START) == 0
    if threaded and not started:
        raise Refused("wasm_missing_export", f"cart.wasm imports wasi.thread-spawn but doesn't export "
                                             f"{THREAD_START}; WASI threads need both")
    if started and not threaded:
        raise Refused("wasm_bad_import", f"cart.wasm exports {THREAD_START} but doesn't import "
                                         "wasi.thread-spawn; WASI threads need both")
    if mem_imports:
        # One memory. The runner builds only the first memory import (a
        # second gets a one-page stub). It would run one beside memories
        # the module defines (V8 has multi-memory), but the budget is
        # counted for one: there, a policy refusal, not the runner's.
        if len(mem_imports) > 1 or facts["memories"]:
            raise Refused("wasm_memory", "cart.wasm has more than one memory")
        mod, name, (flags, lo, hi) = mem_imports[0]
        if threaded and mod == THREAD_SPAWN[0]:
            # The runner gives a threaded cart's "wasi" imports thread-spawn
            # alone, so this memory isn't there when the cart links.
            raise Refused("wasm_memory", f"cart.wasm imports its memory as {mod}.{name}; a threaded cart's "
                                         f"imports from {mod!r} are thread-spawn alone")
    elif threaded:
        raise Refused("wasm_memory", "cart.wasm uses WASI threads but defines its memory; a threaded "
                                     "cart imports it, shared (--import-memory --shared-memory)")
    elif not facts["memories"]:
        raise Refused("wasm_memory", "cart.wasm defines no memory")
    else:
        flags, lo, hi = facts["memories"][0]
    if flags & 0x04:
        raise Refused("wasm_memory", "cart.wasm uses 64-bit memory")
    shared = bool(flags & 0x02)
    if threaded and not shared:
        raise Refused("wasm_memory", "cart.wasm uses WASI threads but its memory isn't shared; "
                                     "a threaded cart's must be (--shared-memory)")
    check_limits(lo, hi, shared)
    mem = {"mem_min_bytes": lo * PAGE, "mem_max_bytes": None if hi is None else hi * PAGE,
           "mem_shared": shared, "mem_imported": bool(mem_imports), "threads": threaded}
    if lo * PAGE > budget:
        raise Refused("memory_over_budget",
                      f"the cart needs {mib(lo * PAGE)} of memory to start; the limit is {mib(budget)}")
    # An imported memory's maximum counts too (the user's call,
    # 2026-10-08). A threaded cart's is shared, so it declares one (a
    # shared memory must; Rust's wasip1-threads target links with 1 GiB):
    # a figure chosen for it, unlike the 4 GiB most carts leave, and what
    # all its threads may grow it to.
    if mem_imports and hi is not None and hi * PAGE > budget:
        raise Refused("memory_over_budget",
                      f"the cart's memory can grow to {-(-hi * PAGE // MiB)} MiB; the limit is {budget >> 20} MiB")
    return gl, sorted(set(stubbed)), mem


# ─── manifest ─────────────────────────────────────────────────────────────

_LABEL = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$")
_NUMERIC_LABEL = re.compile(r"^(0x[0-9a-f]*|[0-9]+)$")


def check_domain(d):
    """None if d is an acceptable allowlist entry, else why not."""
    if not isinstance(d, str) or not d.strip():
        return "not a domain name"
    d = d.strip().lower()
    if "*" in d:
        return "wildcards aren't allowed"
    if "://" in d or re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", d):
        return "a scheme isn't allowed"
    if "/" in d:
        return "a path isn't allowed"
    host = d
    try:
        ipaddress.ip_address(host.strip("[]"))
        return "raw IP addresses aren't allowed"
    except ValueError:
        pass
    if ":" in host:
        return "a port isn't allowed"
    if host.rstrip(".") == "localhost" or host.rstrip(".").endswith(".localhost"):
        return "localhost isn't allowed"
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return "not a domain name"
    # A single label (a LAN name) is allowed: the spec doesn't forbid it.
    labels = host.rstrip(".").split(".")
    if len(host.rstrip(".")) > 253 or not all(len(lb) <= 63 and _LABEL.match(lb) for lb in labels):
        return "not a domain name"
    # "127.1", "2130706433" and "0x7f.1" aren't names: inet_aton and the
    # WHATWG URL parser (which the runner's WebSocket uses) read a host
    # whose last label is a number as an IPv4 address.
    if _NUMERIC_LABEL.match(labels[-1]):
        return "raw IP addresses aren't allowed"
    return None


def net_domains(manifest):
    """The allowlist the runner will read: net.domains, else net.websocket."""
    net = manifest.get("net") if isinstance(manifest, dict) else None
    if not isinstance(net, dict):
        return None
    doms = net.get("domains")
    if not isinstance(doms, list):
        doms = net.get("websocket")
    return doms if isinstance(doms, list) else None


def page_meta(manifest, url):
    """What the game page shows, with the display rules from the plan."""
    m = manifest or {}
    notes = []
    name, source = m.get("name"), "manifest"
    name = urls.display_text(name) if isinstance(name, str) else ""
    if not name:
        name, source = (urls.file_stem(url) if url else ""), "url"
        if not name:
            name, source = "Untitled game", "default"
    version = m.get("version")
    version = (urls.display_text(version, 40) or None) if isinstance(version, str) else None
    players = m.get("players", 1)
    if isinstance(players, bool) or not isinstance(players, int) or not 1 <= players <= 4:
        if "players" in m:
            # The runner reads a number's integer part (cJSON's valueint)
            # into an unsigned slot count, unclamped, and anything else as 1.
            number = isinstance(players, (int, float)) and not isinstance(players, bool)
            try:
                as_one = not number or int(players) in (0, 1)
            except (OverflowError, ValueError):
                as_one = False
            notes.append(f"players is {players!r} in the manifest; " +
                         ("the console treats it as 1" if as_one else "it isn't a number of players the console can use"))
        players = None
    return {"name": name, "name_source": source, "version": version, "players": players,
            # Not in the manifest (ABI 4, wasmcart 0.31.0's SPEC.md); the
            # game page says "Not provided".
            "creator": None, "description": None, "cover": None, "notes": notes}


def manifest_abi(manifest):
    """The manifest's abi as an int, or None. cJSON reads any number with
    valueint, so 4.0 counts as 4; anything that isn't a number is absent."""
    abi = (manifest or {}).get("abi")
    if isinstance(abi, bool) or not isinstance(abi, (int, float)):
        return None
    try:
        return int(abi)
    except (OverflowError, ValueError):
        return None


def abi_refusal(abi):
    """(reason, detail) when a cart built for this ABI can't run here, else
    None. None for abi too: the manifest doesn't say, and the runner checks
    what the cart reports. The supervisor words the runner's own refusal
    with this as well. abi_unsupported is an older cart (or one whose
    version isn't one, as a cart that never sets it reports 0),
    abi_too_new a newer one."""
    if abi is None or abi == ABI:
        return None
    if abi > ABI:
        return "abi_too_new", f"built for wasmcart ABI {abi}; this console plays ABI {ABI}"
    if abi < 1:
        return "abi_unsupported", f"the cart gives ABI {abi}, which isn't a wasmcart version; this console plays ABI {ABI}"
    return "abi_unsupported", f"built for wasmcart ABI {abi}; this console plays ABI {ABI}"


# A size in a detail line, as mib() writes it.
_SIZE = r"(\d+(?:\.\d+)?) (bytes|MiB|GiB)"
_OVER_CAP = re.compile(rf"^(.+?) (is|unpacks to) {_SIZE}; the limit is {_SIZE}$")
_UNITS = {"bytes": 1, "MiB": MiB, "GiB": GiB}
# What only the rules before 2026-10-08 said, when a cart imported its
# memory or anything from "wasi" (517c05a), or imported it under another
# name than env.memory, or without threads (578fd6d): (reason, prefix,
# suffix). Nothing says these now.
_GONE_RULES = (
    ("wasm_memory", "cart.wasm imports its memory instead of defining it", ""),
    ("wasm_memory", "cart.wasm imports its memory as ", "; a threaded cart's is env.memory"),
    ("wasm_bad_import", "cart.wasm imports from 'wasi', which this console doesn't provide", ""),
)


def refusal_lifted(reason, detail, caps=None):
    """Whether a cart refused for (reason, detail) may be taken by today's
    rules (caps: the supervisor's): one file or the whole cart over a cap
    that's higher now, and not over today's, or a rule about an imported
    memory or WASI threads that's gone. Downloaded again, it's judged in
    full. A refusal by today's rules is never lifted, so a game refused
    again stays refused."""
    caps = {**CAPS, **(caps or {})}
    if not isinstance(detail, str):
        return False
    if reason in ("file_too_large", "too_large"):
        m = _OVER_CAP.match(detail)
        if not m:
            return False
        what, verb = m.group(1), m.group(2)
        size = float(m.group(3)) * _UNITS[m.group(4)]
        limit = float(m.group(5)) * _UNITS[m.group(6)]
        if reason == "file_too_large":
            # An asset is named with its quotes, cart.wasm without.
            cap = min(caps["entry_bytes"], RUNNER_ENTRY_MAX) if what[:1] in "'\"" else caps["wasm_bytes"]
        else:
            # The download, or everything unpacked; not the directory.
            cap = {("the cartridge", "is"): caps["wasc_bytes"],
                   ("the cartridge", "unpacks to"): caps["total_bytes"]}.get((what, verb))
        return cap is not None and limit < cap and size <= cap
    return any(reason == r and detail.startswith(pre) and detail.endswith(suf) for r, pre, suf in _GONE_RULES)


# ─── the whole cart ───────────────────────────────────────────────────────

# An entry's 32-bit local header offset is checked against the archive's
# size the way miniz (the runner's zip reader) checks it. 0xFFFFFFFF means
# the offset is in the entry's zip64 field, which zipfile reads later:
# Python's zipfile writes offsets that way from 2 GiB on. The runner reads
# them since the fork's zip64-local-header-offset fix (couchmix 02efd2f);
# before it, miniz checked the sentinel itself and failed to open the zip.
_ZIP32_MAX = 0xFFFFFFFF
_LOCAL_HEADER = 30


def _count_entries(src, caps):
    """Walk the central directory's headers and count them, before zipfile
    builds an object for each. zipfile's own loop runs to the directory's
    size, whatever count the archive claims, and a big cart of 46-byte
    headers would be gigabytes of ZipInfo. Each is checked the way miniz
    checks it on the way, too."""
    archive = src.size
    with src.open() as f:
        try:
            end = zipfile._EndRecData(f)
        except OSError:
            end = None
        if not end:
            raise Refused("zip_damaged", "the cartridge's archive is damaged (no central directory)")
        size_cd, offset_cd = end[zipfile._ECD_SIZE], end[zipfile._ECD_OFFSET]
        if size_cd > caps["directory_bytes"]:
            raise Refused("too_large", f"the cartridge's directory is {mib(size_cd)}; "
                                       f"the limit is {mib(caps['directory_bytes'])}")
        if end[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
            # Where a zip64 end record says it is moved between 3.13
            # releases (Debian's 3.13.5 and 3.13.7 differ), so trust the
            # directory's own offset: data in front of the archive is
            # refused anyway, and then it's off.
            start = offset_cd
            f.seek(start)
            if size_cd and f.read(4) != b"PK\x01\x02":
                raise Refused("zip_ambiguous", "the cartridge has data in front of its archive")
        else:
            # The directory ends where the end record starts, wherever the
            # archive itself starts (zipfile's own reckoning).
            start = end[zipfile._ECD_LOCATION] - size_cd
        if start < 0:
            raise Refused("zip_damaged", "the cartridge's archive is damaged (bad central directory)")
        f.seek(start)
        n = pos = 0
        while pos < size_cd:
            hdr = f.read(46)
            if len(hdr) < 46 or hdr[:4] != b"PK\x01\x02":
                raise Refused("zip_damaged", "the cartridge's archive is damaged (bad central directory)")
            name_len, extra_len, comment_len = struct.unpack_from("<HHH", hdr, 28)
            comp, = struct.unpack_from("<I", hdr, 20)
            local, = struct.unpack_from("<I", hdr, 42)
            if comp != _ZIP32_MAX and local != _ZIP32_MAX and local + _LOCAL_HEADER + comp > archive:
                nm = f.read(name_len).decode("utf-8", "replace")
                raise Refused("zip_damaged", f"the cartridge's archive is damaged ({nm!r} is past its end)")
            f.seek(name_len + extra_len + comment_len, os.SEEK_CUR)
            pos += 46 + name_len + extra_len + comment_len
            n += 1
            if n > caps["entries"]:
                raise Refused("too_large", f"the cartridge has more than {caps['entries']} files")


class _File:
    """A cart on disk. The fetch worker's precheck passes validate()
    something else with the same three: the cart on its server, read with
    Range requests (fetch.RangeSource)."""

    def __init__(self, path):
        self.path = path
        self.size = os.path.getsize(path)

    def open(self):
        return open(self.path, "rb")

    def for_zipfile(self):
        return self.path


def _check_zip(src, caps):
    with src.open() as f:
        if f.read(4) != ZIP_MAGIC:
            raise Refused("not_a_zip", "this isn't a cartridge (it isn't a zip archive)")
    _count_entries(src, caps)
    try:
        z = zipfile.ZipFile(src.for_zipfile())
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise Refused("zip_damaged", f"the cartridge's archive is damaged ({e})") from None
    try:
        return (z, *_check_entries(z.infolist(), caps))
    except Refused:
        z.close()
        raise


def _check_entries(infos, caps):
    if len(infos) > caps["entries"]:
        raise Refused("too_large", f"the cartridge has {len(infos)} files; the limit is {caps['entries']}")
    names, folded = set(), set()
    total = 0
    for i in infos:
        if i.filename in names:
            raise Refused("zip_ambiguous", f"the cartridge has two files named {i.filename!r}")
        # miniz's rule (ASCII case only) and Unicode's: refusing a few more
        # archives than strictly needed is cheaper than a wrong guess.
        keys = {fold(i.filename), i.filename.casefold()}
        if keys & folded:
            raise Refused("zip_ambiguous",
                          f"the cartridge has two files whose names differ only in case ({i.filename!r})")
        names.add(i.filename)
        folded |= keys
        if i.flag_bits & 0x1:
            raise Refused("zip_unsupported", f"{i.filename!r} in the cartridge is encrypted")
        if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Refused("zip_unsupported",
                          f"{i.filename!r} uses compression method {i.compress_type}; only stored and deflate are supported")
        limit = min(caps["entry_bytes"], RUNNER_ENTRY_MAX)
        if i.file_size > limit:
            # One file, not the game: file_too_large, which the launcher
            # says apart from a game that's too big.
            raise Refused("file_too_large",
                          f"{i.filename!r} unpacks to {mib(i.file_size)}; the limit is {mib(limit)}")
        total += i.file_size
    if total > caps["total_bytes"]:
        raise Refused("too_large", f"the cartridge unpacks to {mib(total)}; the limit is {mib(caps['total_bytes'])}")
    if infos and min(i.header_offset for i in infos) != 0:
        raise Refused("zip_ambiguous", "the cartridge has data in front of its archive")
    # Looked up the way miniz does: ASCII case ignored.
    by_fold = {fold(i.filename): i for i in infos}
    return by_fold, total


def _manifest_object(pairs):
    """json's object hook: keys folded the way cJSON compares them, and two
    keys that fold the same refused, since cJSON takes the first and json
    the last (a second "net" could hide the domains the runner uses)."""
    out = {}
    for k, v in pairs:
        f = fold(k)
        if f in out:
            raise Refused("manifest_damaged", f"manifest.json has the key {k!r} twice "
                                              "(keys that differ only in case count as the same)")
        out[f] = v
    return out


def _read_manifest(z, by_fold, caps):
    info = by_fold.get("manifest.json")
    if info is None:
        return None
    if info.file_size > caps["manifest_bytes"]:
        raise Refused("manifest_damaged", f"manifest.json is {mib(info.file_size)}; the limit is {mib(caps['manifest_bytes'])}")
    try:
        raw = z.read(info)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
        raise Refused("zip_damaged", f"manifest.json can't be read ({e})") from None
    try:
        # UTF-8 only, as cJSON reads it: json.loads would also take UTF-16
        # or a BOM, and read a manifest the runner can't.
        manifest = json.loads(raw.decode("utf-8"), object_pairs_hook=_manifest_object)
    except ValueError as e:
        raise Refused("manifest_damaged", f"manifest.json isn't valid JSON ({e})") from None
    if not isinstance(manifest, dict):
        raise Refused("manifest_damaged", "manifest.json isn't a JSON object")
    return manifest


def _entry_name(manifest):
    entry = (manifest or {}).get("entry")
    if not isinstance(entry, str) or not entry:
        return "cart.wasm"
    # The runner copies it into 255 bytes and compares raw bytes; past that,
    # or with a NUL in it, it would look for a different file.
    if not entry.isascii() or len(entry) > MAX_ENTRY_NAME or any(ord(c) < 0x20 for c in entry):
        raise Refused("manifest_damaged", f"manifest.json names an entry ({entry[:60]!r}) "
                                          "this console can't look up")
    return entry


def _inflate_all(z, progress=None):
    """Read every entry to its end, output thrown away: zipfile checks each
    CRC there. Bounded by the declared sizes, which are under the caps.
    progress(done, total) is called as it goes, in bytes of the archive
    read, so its pace is the card's."""
    infos = z.infolist()
    total = sum(i.compress_size for i in infos)
    done = 0
    for i in infos:
        try:
            with z.open(i) as f:
                got = 0
                while chunk := f.read(MiB):
                    got += len(chunk)
                    if progress:
                        progress(done + i.compress_size * got // max(i.file_size, 1), total)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
            raise Refused("zip_damaged", f"{i.filename!r} in the cartridge is damaged ({e})") from None
        done += i.compress_size
    if progress:
        progress(total, total)


def validate(path, url=None, memory_budget=DEFAULT_MEMORY_BUDGET, caps=None, full=True, progress=None,
             source=None):
    """Validate a .wasc. Never raises for a bad cart: returns a dict with
    ok, reason, detail, size, meta (for the game page), wasm facts, the raw
    manifest and took_s.

    full=False skips inflating every entry (the CRC check), for a caller
    holding the supervisor's lock: that's a pass over the whole file, a
    minute and a half per 8 GiB on the Pi. Everything else is the same, and
    costs what the entry count does. progress(done, total) follows the full
    pass (see _inflate_all). source, in place of path: where else the cart
    is read from (see _File); a BaseException it raises isn't a refusal,
    and passes through."""
    caps = {**CAPS, **(caps or {})}
    t0 = time.monotonic()
    res = {"ok": False, "reason": None, "detail": None, "size": None, "meta": None,
           "manifest": None, "wasm": None, "full": full, "took_s": None}
    z = None
    try:
        try:
            src = source or _File(path)
        except OSError as e:
            raise Refused("missing", f"can't read the cartridge ({e.strerror})") from None
        size = src.size
        res["size"] = size
        if size > caps["wasc_bytes"]:
            raise Refused("too_large", f"the cartridge is {mib(size)}; the limit is {mib(caps['wasc_bytes'])}")
        z, by_fold, total = _check_zip(src, caps)
        manifest = _read_manifest(z, by_fold, caps)
        res["manifest"] = manifest
        meta = page_meta(manifest, url)
        res["meta"] = meta
        abi = manifest_abi(manifest)
        meta["abi"] = abi
        refusal = abi_refusal(abi)
        if refusal:
            raise Refused(*refusal)

        doms = net_domains(manifest)
        meta["domains"] = [d for d in (doms or []) if isinstance(d, str)]
        if doms is not None:
            if len(doms) > MAX_DOMAINS:
                raise Refused("bad_net_domains",
                              f"the cart lists {len(doms)} network domains; at most {MAX_DOMAINS} are allowed")
            for d in doms:
                why = check_domain(d)
                if why:
                    raise Refused("bad_net_domains", f"network domain {d!r}: {why}")

        entry = _entry_name(manifest)
        info = by_fold.get(fold(entry))
        if info is None:
            raise Refused("no_wasm", f"the cartridge has no {entry}")
        if info.file_size > caps["wasm_bytes"]:
            raise Refused("file_too_large",
                          f"{entry} unpacks to {mib(info.file_size)}; the limit is {mib(caps['wasm_bytes'])}")
        try:
            with z.open(info) as f:
                facts = parse_wasm_prefix(f, info.file_size)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
            raise Refused("zip_damaged", f"{entry} can't be read ({e})") from None
        gl, stubbed, mem = check_wasm(facts, memory_budget)
        meta["gl"] = gl
        meta["stubbed_gl"] = stubbed
        if stubbed:
            shown = ", ".join(stubbed[:6]) + (" and more" if len(stubbed) > 6 else "")
            meta["notes"].append(f"uses {len(stubbed)} GL function(s) this console only stubs "
                                 f"({shown}); it may not draw correctly")
        res["wasm"] = {"entry": info.filename, "bytes": info.file_size,
                       "compressed_bytes": info.compress_size,
                       "prefix_bytes": facts["prefix_bytes"], "imports": len(facts["imports"]),
                       "unpacked_total": total, **mem}
        if full:
            _inflate_all(z, progress)
        res["ok"] = True
    except Refused as r:
        res["reason"], res["detail"] = r.reason, r.detail
    except Exception as e:  # noqa: BLE001 -- anything else odd in a hostile archive
        res["reason"], res["detail"] = "zip_damaged", f"the cartridge can't be read ({type(e).__name__}: {e})"
    finally:
        if z is not None:
            z.close()
    if res["meta"] is None:
        res["meta"] = page_meta(None, url)
        res["meta"]["abi"] = None
        res["meta"]["domains"] = []
    res["meta"].setdefault("domains", [])
    res["meta"].setdefault("gl", False)
    res["meta"].setdefault("stubbed_gl", [])
    res["took_s"] = round(time.monotonic() - t0, 4)
    return res


def sha256_file(path, tick=None, progress=None):
    """The file's SHA-256. tick() is called every 32 MiB, for a caller that
    has to show it's alive meanwhile (a cart read cold from the Pi's SD
    card goes at ~90 MiB/s). progress(done, total) every MiB, in bytes."""
    h = hashlib.sha256()
    n = 0
    total = os.path.getsize(path) if progress else 0
    with open(path, "rb") as f:
        while chunk := f.read(MiB):
            h.update(chunk)
            n += 1
            if tick and n % 32 == 0:
                tick()
            if progress:
                progress(min(n * MiB, total), total)
    return h.hexdigest()


def cart_id(st):
    """What says an installed cart is the file that was validated, without
    reading it: the fetch worker renames it in read-only and nothing
    rewrites it, so a change of contents is a change of these. A list, as
    it's kept in JSON."""
    return [st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns]


def same_contents(kept, now):
    """Two cart_ids of the same contents, as far as can be told without
    reading them: the size and the modification time. A copy that keeps
    its times (cp -a, rsync -a, a restore) has a new inode and ctime, as
    rsync's own quick check assumes. A write changes the mtime."""
    return (isinstance(kept, list) and len(kept) == 4 and isinstance(now, list) and len(now) == 4
            and kept[0] == now[0] and kept[2] == now[2])


# GL imports registered by gl_table in src/gl_imports.cpp at the pinned
# wasmcart-native 139619c (228 entries). Registration does not guarantee a
# context capability: timer extensions and counter bits are checked at run
# time, and unsupported timer calls report GL errors. Any other GL import
# uses the runner's fallback stub. Update this when the runner's table grows.
RUNNER_GL = frozenset("""
glActiveTexture glAttachShader glBeginQuery glBeginQueryEXT glBeginTransformFeedback glBindAttribLocation glBindBuffer
glBindBufferBase glBindBufferRange glBindFragDataLocation glBindFragDataLocationIndexed
glBindFramebuffer glBindRenderbuffer glBindSampler glBindTexture glBindVertexArray
glBlendBarrier glBlendBarrierKHR glBlendColor glBlendEquation glBlendEquationSeparate
glBlendFunc glBlendFuncSeparate glBlitFramebuffer glBufferData glBufferSubData
glCheckFramebufferStatus glClear glClearBufferfv glClearColor glClearDepthf glClearStencil
glClearTexImage glClearTexImageEXT glClearTexSubImage glClearTexSubImageEXT glClientWaitSync
glColorMask glCompileShader glCompressedTexImage2D glCompressedTexImage3D
glCompressedTexSubImage2D glCompressedTexSubImage3D glCopyBufferSubData glCopyTexSubImage2D
glCreateProgram glCreateShader glCullFace glDebugMessageCallback glDebugMessageCallbackKHR
glDebugMessageControl glDebugMessageControlKHR glDebugMessageInsert glDebugMessageInsertKHR
glDeleteBuffers glDeleteFramebuffers glDeleteProgram glDeleteQueries glDeleteQueriesEXT glDeleteRenderbuffers
glDeleteSamplers glDeleteShader glDeleteSync glDeleteTextures glDeleteVertexArrays
glDepthFunc glDepthMask glDepthRangef glDetachShader glDisable glDisableVertexAttribArray
glDiscardFramebufferEXT glDrawArrays glDrawArraysIndirect glDrawArraysInstanced
glDrawArraysInstancedBaseInstance glDrawArraysInstancedBaseInstanceEXT glDrawBuffers
glDrawElements glDrawElementsIndirect glDrawElementsInstanced
glDrawElementsInstancedBaseVertexBaseInstance glDrawElementsInstancedBaseVertexBaseInstanceEXT
glEnable glEnableVertexAttribArray glEndQuery glEndQueryEXT glEndTransformFeedback glFenceSync glFinish glFlush
glFramebufferRenderbuffer glFramebufferTexture2D glFramebufferTextureLayer glFrontFace
glGenBuffers glGenFramebuffers glGenQueries glGenQueriesEXT glGenRenderbuffers glGenSamplers glGenTextures
glGenVertexArrays glGenerateMipmap glGetActiveAttrib glGetActiveUniform
glGetActiveUniformBlockiv glGetActiveUniformsiv glGetAttribLocation glGetBooleanv
glGetDebugMessageLog glGetDebugMessageLogKHR glGetError glGetFloatv glGetInteger64v glGetInteger64vEXT
glGetIntegerv glGetInternalformativ glGetMultisamplefv glGetProgramInfoLog glGetProgramiv
glGetQueryObjecti64v glGetQueryObjecti64vEXT glGetQueryObjectiv glGetQueryObjectivEXT
glGetQueryObjectui64v glGetQueryObjectui64vEXT glGetQueryObjectuiv glGetQueryObjectuivEXT
glGetQueryiv glGetQueryivEXT
glGetShaderInfoLog glGetShaderiv glGetString glGetStringi glGetSynciv glGetTexLevelParameteriv
glGetUniformBlockIndex glGetUniformLocation glHint glInvalidateFramebuffer glIsBuffer
glIsEnabled glIsProgram glIsQuery glIsQueryEXT glIsShader glIsTexture glLineWidth glLinkProgram glMapBufferOES
glMapBufferRange glMemoryBarrier glMultiDrawArraysIndirect glMultiDrawArraysIndirectEXT
glMultiDrawElementsIndirect glMultiDrawElementsIndirectEXT glObjectLabel glObjectLabelKHR
glPatchParameteri glPixelStorei glPolygonOffset glPopDebugGroup glPopDebugGroupKHR
glPushDebugGroup glPushDebugGroupKHR glQueryCounter glQueryCounterEXT glReadBuffer glReadPixels
glRenderbufferStorage glRenderbufferStorageMultisample glSamplerParameterf glSamplerParameteri
glScissor glShaderSource glStencilFunc glStencilFuncSeparate glStencilMask
glStencilMaskSeparate glStencilOp glStencilOpSeparate glTexBuffer glTexBufferRange
glTexImage2D glTexImage3D glTexParameterf glTexParameteri glTexParameteriv glTexStorage2D
glTexStorage3D glTexSubImage2D glTexSubImage3D glTextureBarrier glTextureBarrierNV
glTransformFeedbackVaryings glUniform1f glUniform1fv glUniform1i glUniform1iv glUniform1ui
glUniform1uiv glUniform2f glUniform2fv glUniform2i glUniform2iv glUniform3f glUniform3fv
glUniform3i glUniform3iv glUniform4f glUniform4fv glUniform4i glUniform4iv
glUniformBlockBinding glUniformMatrix2fv glUniformMatrix3fv glUniformMatrix4fv glUnmapBuffer
glUseProgram glValidateProgram glVertexAttrib4fv glVertexAttribDivisor glVertexAttribI4ui
glVertexAttribIPointer glVertexAttribPointer glViewport glWindowRectanglesEXT
""".split())


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__.strip().rsplit("\n", 1)[-1].strip())
    out = validate(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(json.dumps(out, indent=2))
    sys.exit(0 if out["ok"] else 1)
