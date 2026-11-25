"""Install-time cart validation, and unpacking a cart into the library.

A cart (docs/MILESTONE_021.md, "The cart") is a zip of a tree: a
manifest.json, the program it names (an aarch64 ELF, dynamically linked),
and whatever else the game reads. It's validated once, when it's
downloaded, then unpacked into library/<id>/root/ (extract) and the
archive deleted; a launch only checks that the tree is still there.
Standard library only. Every declared size is checked against the caps
before a byte is inflated, so a zip bomb costs nothing; the structural
checks read the manifest and the program up to its dynamic section.

What's checked, and why:

  The zip. Kept as it was when the runner read the archive with miniz:
  anything two zip readers could read differently is refused (prepended
  data, duplicate names, names that differ only in case). Stored and
  deflate only, nothing encrypted, every declared size under the caps,
  and the entry count and the directory's size checked before zipfile
  builds an object per entry. One file over its cap is file_too_large;
  the whole cart over one of its caps, too_large. Archives over 4 GiB are
  zip64, and so are entries whose offset only their zip64 field gives
  (Python's zipfile writes them from 2 GiB on). With full=True (the
  install), every entry is then inflated once, output discarded, so a
  damaged or badly spliced download fails its CRC here and not mid-game.

  The tree. Every name is a path inside the cart (no leading /, no empty,
  . or .. part), a file or a directory: no symlink, no special file, and
  no path that's both a file and a directory. Any of those is bad_tree.

  The manifest. Required, and read by runner/manifest.py, as the runner
  reads it at launch: its refusals (manifest_damaged, format_unsupported,
  runtime_unsupported, bad_exec, bad_env, save_too_large) are the
  validator's. net.endpoints uses the same canonical parser as launch;
  meta carries those endpoints and their network_policy_hash. The legacy
  domains field stays empty for record compatibility.

  The program. exec[0] is a file in the cart, under its own cap
  (file_too_large): an ELF64 aarch64 program (bad_elf), dynamically
  linked (static_binary) with the Pi's loader (bad_elf otherwise). Graphics
  libraries may be loaded at runtime, so DT_NEEDED is diagnostic only:
  the supervisor requires the shim to observe a frame before launch ends.

  The game page. name (else the URL's file name, else "Untitled game"),
  version, creator, description, players and the cover, as one-line text
  for the TV. A cover that isn't a PNG or JPEG file in the cart is a note,
  not a refusal.

validate() never raises for a bad cart. It returns a dict, JSON as it is:

  ok              True if the cart can be installed
  reason, detail  None, or the refusal reason (docs/MILESTONE_021.md, "The
                  runner contract") and a sentence for the game page
  size            the archive's bytes (None if it can't be read)
  full            whether every entry was inflated (the CRC pass)
  took_s          seconds the check took
  manifest        manifest.json as parsed, or None
  meta            the game page's: name, name_source (manifest, url or
                  default), version, players, creator, description, cover
                  (a path in the tree), notes (sentences), runtime,
                  save_max, endpoints ([{host, port, proto}]) and domains
                  (always [])
  program         {exec (the argv), path (exec[0]), bytes, compressed_bytes,
                  machine, interp, needed (DT_NEEDED)}, or None
  save_max        the bytes of saves the game may keep, or None
  runtime         the runtime it was built against ("couchmix-1"), or None
  files           how many files the tree has, or None
  unpacked_total  their bytes, unpacked, or None

    python3 validate.py CART.cmx [URL]          prints the result as JSON
    python3 validate.py CART.cmx --extract DIR  validates, then unpacks
"""

import collections
import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import string
import struct
import sys
import time
import zipfile
import zlib

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import urls  # noqa: E402
from runner import manifest as mf
from runner import network_policy  # noqa: E402

MiB = 1 << 20
GiB = 1 << 30
# What a cart may be (docs/MILESTONE_003.md, raised on 2026-10-07). The
# download, and the tree it unpacks to, are bounded by the card (and by
# how long a pass over the file takes: ~90 MiB/s on the Pi's SD card).
CAPS = {
    "cart_bytes": 16 * GiB,       # the download
    # The program, unpacked. It's mapped, not read whole, so this bounds
    # what the check reads to get to its dynamic section (at its end, in
    # the files gcc writes) and what a game's binary plausibly is: an
    # engine's export template is tens of MiB.
    "program_bytes": 256 * MiB,
    # Any one file. 512 MiB since 2026-10-08, when a wasm cart loaded each
    # asset whole into its memory; a native game reads at offsets, so this
    # could rise.
    "entry_bytes": 512 * MiB,
    "total_bytes": 64 * GiB,      # everything, unpacked
    # The reference wasm host's MAX_ARCHIVE_ENTRIES, kept. The quick check
    # runs under the supervisor's lock, and its cost is the entry count's.
    "entries": 100_000,
    # The central directory. zipfile reads it whole and keeps each entry's
    # extra field and comment, so its size is what the check costs in
    # memory, about twice over: the entry count alone doesn't bound it
    # (64 KiB comments). 100,000 entries with 255-byte names and zip64
    # fields are 33 MiB.
    "directory_bytes": 64 * MiB,
    "manifest_bytes": mf.MANIFEST_MAX,
}
# The loader a cart's program names: the Pi's glibc, which the jail binds
# in from the host (/lib/ld-linux-aarch64.so.1 on trixie; no /lib64).
INTERP = mf.INTERP
# A name the kernel takes: each part at most 255 bytes, the whole under PATH_MAX.
NAME_PART_MAX = 255
NAME_MAX = 4000
MAX_ENDPOINTS = network_policy.MAX_ENDPOINTS
COVER_MAX = 8 * MiB
_IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")
ZIP_MAGIC = b"PK\x03\x04"
ELF_MAGIC = b"\x7fELF"

# miniz and cJSON compare names with ASCII tolower, nothing more.
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

# One class for the runner's refusals and the validator's.
Refused = mf.Refused


def fold(s):
    return s.translate(_ASCII_LOWER)


def mib(n):
    """A size for a detail line: bytes, MiB, or GiB from 1 GiB up."""
    if n >= GiB:
        return f"{n / GiB:.1f}".removesuffix(".0") + " GiB"
    return f"{n / MiB:.0f} MiB" if n >= MiB else f"{n} bytes"


# ─── the game page ────────────────────────────────────────────────────────

def _line(v, limit):
    """v as one line of text for the TV, or None."""
    return (urls.display_text(v, limit) or None) if isinstance(v, str) else None


def _paragraphs(v, limit):
    """v as lines of text for the TV (blank ones dropped), or None."""
    if not isinstance(v, str):
        return None
    lines = (urls.display_text(ln, limit) for ln in v.replace("\r\n", "\n").split("\n"))
    return "\n".join(ln for ln in lines if ln)[:limit] or None


def page_meta(obj, url):
    """What the game page shows, from whatever the manifest holds: it's
    built before the manifest's rules are checked, so a refused cart's page
    still has its name."""
    m = obj if isinstance(obj, dict) else {}
    notes = []
    name, source = _line(m.get("name"), 100), "manifest"
    if not name:
        name, source = (urls.file_stem(url) if url else ""), "url"
        if not name:
            name, source = "Untitled game", "default"
    players = m.get("players", 1)
    whole = isinstance(players, int) and not isinstance(players, bool) or (
        isinstance(players, float) and players.is_integer())
    if whole and 1 <= players <= 8:
        players = int(players)
    else:
        # The runner (runner/manifest.py) takes anything else as 1.
        notes.append(f"players is {players!r:.40} in the manifest; the console treats it as 1")
        players = None
    return {"name": name, "name_source": source, "version": _line(m.get("version"), 40), "players": players,
            "creator": _line(m.get("creator"), 100), "description": _paragraphs(m.get("description"), 1000),
            "cover": None, "notes": notes, "runtime": None, "save_max": None, "endpoints": [], "domains": [], "network_policy_hash": network_policy.policy_hash([])}


# ─── refusals judged again later ──────────────────────────────────────────

# The refusals for what this console has: the cart format and the runtime
# (runner/manifest.py). The store judges these again at every start, so a
# console that gains a runtime takes its carts.
RUNTIME_REASONS = ("format_unsupported", "runtime_unsupported")
_INTERNAL_ONLY_RUNTIMES = frozenset((
    "couchmix-moonlight",
    "couchmix-portmaster",
    "couchmix-chiaki",
    "couchmix-cloud",
))
_STREAMING_INTERNAL_RUNTIMES = frozenset((
    "couchmix-moonlight",
    "couchmix-chiaki",
    "couchmix-cloud",
))
_INTERNAL_RUNTIME_SOURCE_KIND = {
    "couchmix-moonlight": "moonlight",
    "couchmix-portmaster": "portmaster",
    "couchmix-chiaki": "chiaki",
    "couchmix-cloud": "cloud",
}


def _check_untrusted_runtime(obj):
    if not isinstance(obj, dict):
        return
    rt = obj.get("runtime")
    internal = getattr(mf, "INTERNAL_RUNTIMES", _INTERNAL_ONLY_RUNTIMES)
    if isinstance(rt, str) and (rt in internal or rt in _INTERNAL_ONLY_RUNTIMES):
        raise Refused("runtime_unsupported",
                      f"{rt} is a console-only internal runtime and cannot be used by untrusted cartridges")


def runtime_refusal(obj, allow_streaming=False, *, allow_internal_runtime=False, source_kind=None):
    """(reason, detail) when a manifest (as parsed) names a cart format or
    runtime this console doesn't have, else None.

    Console-only internal runtimes (`couchmix-moonlight`, `couchmix-portmaster`,
    `couchmix-chiaki`, `couchmix-cloud`) are refused unless explicitly permitted
    via `allow_internal_runtime=True` or a matching console-owned `source_kind`
    (or `allow_streaming=True` for streaming runtimes only)."""
    if not isinstance(obj, dict):
        return None
    rt = obj.get("runtime")
    internal = getattr(mf, "INTERNAL_RUNTIMES", _INTERNAL_ONLY_RUNTIMES) | _INTERNAL_ONLY_RUNTIMES
    is_internal = isinstance(rt, str) and rt in internal
    if source_kind is not None:
        if is_internal:
            expected_kind = _INTERNAL_RUNTIME_SOURCE_KIND.get(rt)
            if expected_kind is None or source_kind != expected_kind:
                return (
                    "runtime_unsupported",
                    f"{rt} requires a console-managed {expected_kind or 'internal'} source",
                )
            allow_internal = True
        else:
            allow_internal = False
    elif allow_internal_runtime:
        allow_internal = True
    elif allow_streaming and isinstance(rt, str) and rt in _STREAMING_INTERNAL_RUNTIMES:
        allow_internal = True
    else:
        allow_internal = False

    try:
        if not allow_internal:
            _check_untrusted_runtime(obj)
        m = mf.Manifest(obj, allow_internal_runtime=allow_internal)
    except Refused as r:
        if r.reason in RUNTIME_REASONS:
            return r.reason, r.detail
    else:
        if m.is_builtin_runtime and m.network_mode != "offline" and not allow_internal:
            return (
                "runtime_unsupported",
                f"streaming runtime {m.runtime} cannot be installed from an untrusted cartridge archive",
            )
    return None


# Refusals from rules since removed: the old wasm ABI checks, and the
# native graphics dependency heuristic, which rejected dlopen-based
# engines. A cart refused for one is judged again when downloaded.
GONE_REASONS = frozenset((
    "abi_unsupported", "abi_too_new", "no_wasm", "wasm_damaged", "wasm_missing_export", "wasm_bad_import",
    "wasm_frame_yield", "wasm_memory", "memory_over_budget", "bad_net_domains", "save_invalid", "no_present",
))
# A size in a detail line, as mib() writes it.
_SIZE = r"(\d+(?:\.\d+)?) (bytes|MiB|GiB)"
_OVER_CAP = re.compile(rf"^(.+?) (is|unpacks to) {_SIZE}; the limit is {_SIZE}$")
_UNITS = {"bytes": 1, "MiB": MiB, "GiB": GiB}


def refusal_lifted(reason, detail, caps=None):
    """Whether a cart refused for (reason, detail) may be taken by today's
    rules (caps: the supervisor's): one file, the program or the whole cart
    over a cap that's higher now, and not over today's, or a reason no rule
    gives any more. Downloaded again, it's judged in full.
    A refusal by today's rules is never lifted, so a game refused again
    stays refused."""
    caps = {**CAPS, **(caps or {})}
    if reason in GONE_REASONS:
        return True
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
            # An asset is named with its quotes, the program after "the
            # program"; anything else was a wasm cart's cart.wasm.
            if what.startswith("the program "):
                cap = caps["program_bytes"]
            elif what[:1] in "'\"":
                cap = caps["entry_bytes"]
            else:
                return True
        else:
            # The download, or everything unpacked; not the directory.
            cap = {("the cartridge", "is"): caps["cart_bytes"],
                   ("the cartridge", "unpacks to"): caps["total_bytes"]}.get((what, verb))
        return cap is not None and limit < cap and size <= cap
    return False


# ─── the zip ──────────────────────────────────────────────────────────────

# An entry's 32-bit local header offset is checked against the archive's
# size the way miniz checks it. 0xFFFFFFFF means the offset is in the
# entry's zip64 field, which zipfile reads later: Python's zipfile writes
# offsets that way from 2 GiB on.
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


def _check_zip(src, caps, *, defer_payload_cap=False):
    with src.open() as f:
        if f.read(4) != ZIP_MAGIC:
            raise Refused("not_a_zip", "this isn't a cartridge (it isn't a zip archive)")
    _count_entries(src, caps)
    try:
        z = zipfile.ZipFile(src.for_zipfile())
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise Refused("zip_damaged", f"the cartridge's archive is damaged ({e})") from None
    try:
        return (z, *_check_entries(z.infolist(), caps, defer_payload_cap=defer_payload_cap))
    except Refused:
        z.close()
        raise


def _check_entries(infos, caps, *, defer_payload_cap=False):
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
        limit = caps["entry_bytes"]
        if i.file_size > limit and not (defer_payload_cap and i.filename.startswith("payload/")):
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


# ─── the tree ─────────────────────────────────────────────────────────────

def _check_tree(infos):
    """The archive as a tree: every entry a file or a directory at a path
    inside it, and no path both. Returns ({path: info} for the files, the
    set of directories, given or implied by a file's path); bad_tree for
    anything else."""
    files, dirs = {}, set()
    for i in infos:
        name = i.filename
        is_dir = name.endswith("/")
        path = name[:-1] if is_dir else name
        if not mf.path_inside(path):
            raise Refused("bad_tree", f"{name[:200]!r} isn't a path inside the cartridge")
        if len(path.encode()) > NAME_MAX or any(len(p.encode()) > NAME_PART_MAX for p in path.split("/")):
            raise Refused("bad_tree", f"{name[:200]!r} in the cartridge is a name too long for the card")
        # The unix mode, when the archive gives one (zero when it doesn't).
        kind = stat.S_IFMT(i.external_attr >> 16)
        if kind == stat.S_IFLNK:
            raise Refused("bad_tree", f"{name!r} in the cartridge is a symlink")
        if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
            raise Refused("bad_tree", f"{name!r} in the cartridge isn't a file or a directory")
        if kind and (kind == stat.S_IFDIR) != is_dir:
            raise Refused("bad_tree", f"{name!r} in the cartridge says it's a "
                                      f"{'directory' if kind == stat.S_IFDIR else 'file'} and isn't")
        if is_dir:
            if i.file_size:
                raise Refused("bad_tree", f"{name!r} in the cartridge is a directory with data in it")
            dirs.add(path)
        else:
            files[path] = i
        parts = path.split("/")
        dirs.update("/".join(parts[:k]) for k in range(1, len(parts)))
    both = dirs & files.keys()
    if both:
        raise Refused("bad_tree", f"{min(both)!r} in the cartridge is both a file and a directory")
    return files, dirs


def _read_manifest(z, files, caps):
    info = files.get("manifest.json")
    if info is None:
        raise Refused("manifest_damaged", "the cartridge has no manifest.json")
    limit = min(caps["manifest_bytes"], mf.MANIFEST_MAX)
    if info.file_size > limit:
        raise Refused("manifest_damaged", f"manifest.json is {mib(info.file_size)}; the limit is {mib(limit)}")
    try:
        raw = z.read(info)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
        raise Refused("zip_damaged", f"manifest.json can't be read ({e})") from None
    try:
        return mf.loads(raw)
    except RecursionError:
        # json's own limit, which 64 KiB of "[" is well past.
        raise Refused("manifest_damaged", "manifest.json is nested too deeply") from None


class _Member:
    """read(offset, n) over one entry, for runner.manifest.elf_info: seeks
    in a stored entry, and inflates up to the offset in a deflated one."""

    def __init__(self, z, info, what):
        self.f = z.open(info)
        self.what = what

    def read(self, off, n):
        try:
            self.f.seek(off)
            return self.f.read(n)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
            raise Refused("zip_damaged", f"{self.what} can't be read ({e})") from None

    def close(self):
        self.f.close()


def _cover(obj, files, z, notes):
    """The cover's path in the tree, if it's a PNG or JPEG file there; a
    note on the game page if it isn't."""
    c = obj.get("cover")
    if c is None:
        return None
    if not isinstance(c, str) or not mf.path_inside(c) or c not in files:
        notes.append(f"the cover {str(c)[:100]!r} isn't a file in the cartridge")
        return None
    info = files[c]
    if info.file_size > COVER_MAX:
        notes.append(f"the cover {c!r} is {mib(info.file_size)}; the limit is {mib(COVER_MAX)}")
        return None
    try:
        with z.open(info) as f:
            head = f.read(8)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError, zlib.error) as e:
        raise Refused("zip_damaged", f"the cover {c!r} can't be read ({e})") from None
    if not head.startswith(_IMAGE_MAGIC):
        notes.append(f"the cover {c!r} isn't a PNG or JPEG image")
        return None
    return c


def validate(path, url=None, caps=None, full=True, progress=None, source=None):
    """Validate a .cmx. Never raises for a bad cart: returns the dict the
    module's docstring describes.

    full=False skips inflating every entry (the CRC check), for a caller
    holding the supervisor's lock: that's a pass over the whole file, a
    minute and a half per 8 GiB on the Pi. Everything else is the same, and
    costs what the entry count does. progress(done, total) follows the full
    pass (see _inflate_all). source, in place of path: where else the cart
    is read from (see _File); a BaseException it raises isn't a refusal,
    and passes through."""
    caps = {**CAPS, **(caps or {})}
    t0 = time.monotonic()
    res = {"ok": False, "reason": None, "detail": None, "size": None, "full": full, "took_s": None,
           "manifest": None, "meta": None, "program": None, "save_max": None, "runtime": None,
           "files": None, "unpacked_total": None}
    z = None
    try:
        try:
            src = source or _File(path)
        except OSError as e:
            raise Refused("missing", f"can't read the cartridge ({e.strerror})") from None
        size = src.size
        res["size"] = size
        if size > caps["cart_bytes"]:
            raise Refused("too_large", f"the cartridge is {mib(size)}; the limit is {mib(caps['cart_bytes'])}")
        z, _, total = _check_zip(src, caps, defer_payload_cap=True)
        files, dirs = _check_tree(z.infolist())
        res["files"], res["unpacked_total"] = len(files), total

        obj = _read_manifest(z, files, caps)
        res["manifest"] = obj
        meta = res["meta"] = page_meta(obj, url)
        _check_untrusted_runtime(obj)
        m = mf.Manifest(obj)
        res["runtime"] = meta["runtime"] = m.runtime
        meta["adapter"] = m.adapter
        res["save_max"] = meta["save_max"] = m.save_max
        meta["endpoints"] = m.endpoints
        meta["network_policy_hash"] = m.network_policy_hash

        if m.is_builtin_runtime:
            if m.network_mode != "offline":
                raise Refused(
                    "runtime_unsupported",
                    f"streaming runtime {m.runtime} cannot be installed from an untrusted cartridge archive",
                )
            max_payload = mf.max_payload_bytes(m.runtime, m.adapter)
            payload = m.payload
            cover_rel = obj.get("cover") if isinstance(obj.get("cover"), str) and mf.path_inside(obj.get("cover")) else None
            for rel in sorted(files):
                if rel != "manifest.json" and not rel.startswith("payload/") and rel != cover_rel:
                    raise Refused("bad_tree",
                                  f"built-in runtime cartridge may not include {rel!r} outside payload/")
            info = files.get(payload)
            if info is None:
                raise Refused("bad_exec", f"the payload {payload} is a directory" if payload in dirs else
                                          f"the cartridge has no {payload}, the payload its manifest names")
            if info.file_size <= 0:
                raise Refused("bad_exec", f"the payload {payload!r} is empty")
            if info.file_size > max_payload:
                raise Refused("file_too_large",
                              f"the payload {payload!r} unpacks to {mib(info.file_size)}; "
                              f"the limit is {mib(max_payload)}")
            for rel, f_info in sorted(files.items()):
                if rel != payload and rel.startswith("payload/") and f_info.file_size > max_payload:
                    raise Refused("file_too_large",
                                  f"{rel!r} unpacks to {mib(f_info.file_size)}; "
                                  f"the limit is {mib(max_payload)}")
            res["program"] = {"exec": m.exec, "path": payload, "bytes": info.file_size,
                              "compressed_bytes": info.compress_size,
                              "runtime": m.runtime, "adapter": m.adapter}
        else:
            for rel, f_info in sorted(files.items()):
                if rel.startswith("payload/") and f_info.file_size > caps["entry_bytes"]:
                    raise Refused("file_too_large",
                                  f"{rel!r} unpacks to {mib(f_info.file_size)}; "
                                  f"the limit is {mib(caps['entry_bytes'])}")
            exe = m.exec[0]
            what = f"the program {exe}"
            info = files.get(exe)
            if info is None:
                raise Refused("bad_exec", f"{what} is a directory" if exe in dirs else
                                          f"the cartridge has no {exe}, the program its manifest names")
            if info.file_size > caps["program_bytes"]:
                raise Refused("file_too_large", f"the program {exe!r} unpacks to {mib(info.file_size)}; "
                                                f"the limit is {mib(caps['program_bytes'])}")
            member = _Member(z, info, what)
            try:
                elf = mf.elf_info(member.read, info.file_size, what)
            finally:
                member.close()
            res["program"] = {"exec": m.exec, "path": exe, "bytes": info.file_size,
                              "compressed_bytes": info.compress_size, **elf}
            if elf["interp"] != INTERP:
                raise Refused("bad_elf", f"{what} asks for the loader {elf['interp'][:200]}; "
                                         f"this console's is {INTERP}")
            for rel, lib_info in sorted(files.items()):
                if rel != exe and mf.is_bundled_lib(rel):
                    lib_what = f"the library {rel}"
                    lib_member = _Member(z, lib_info, lib_what)
                    try:
                        mf.check_shared_lib(lib_member.read, lib_info.file_size, lib_what)
                    finally:
                        lib_member.close()
        meta["cover"] = _cover(obj, files, z, meta["notes"])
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
    res["took_s"] = round(time.monotonic() - t0, 4)
    return res


# ─── unpacking ────────────────────────────────────────────────────────────

# Unpacking streams dirty pages to flash as it goes so a big cart doesn't
# pile up hundreds of MiB of dirty cache behind a running game's save fsync,
# without forcing an ext4 journal barrier every 4 MiB:
#   - On Linux, sync_file_range(WRITE) starts async writeback every SYNC_BYTES
#     and a sliding WAIT_BEFORE window caps in-flight dirty data at
#     WRITEBACK_WINDOW with zero journal commits.
#   - At batch boundaries, waiting for writeback on every file in the batch
#     before calling fsync() resolves delayed allocations first, so the first
#     fsync commits one journal transaction and the rest are kernel no-ops.
#   - On platforms without sync_file_range, fall back to fdatasync per SYNC_BYTES.
SYNC_BYTES = 4 * MiB
WRITEBACK_WINDOW = 16 * MiB
SYNC_FILES = 256
fdatasync = getattr(os, "fdatasync", os.fsync)  # macOS has no fdatasync

_SYNC_FILE_RANGE_WAIT_BEFORE = 1
_SYNC_FILE_RANGE_WRITE = 2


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
    """Trigger or await page writeback without a journal barrier. Returns False
    if sync_file_range is unavailable on this platform or filesystem."""
    fn = _sync_file_range_raw
    if fn is None:
        return False
    flags = _SYNC_FILE_RANGE_WAIT_BEFORE if wait else _SYNC_FILE_RANGE_WRITE
    if fn(fd, offset, nbytes, flags) == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.ENOSYS, errno.EINVAL, errno.ESPIPE, errno.EOPNOTSUPP):
        return False
    raise OSError(err, os.strerror(err))


def _wait_writeback_path(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        _writeback_fd(fd, 0, 0, wait=True)
    finally:
        os.close(fd)


def _fsync_path(path):
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def extract(path, dest, progress=None, metrics=None):
    """Unpack the cart at path, already validated, into dest, which mustn't
    exist (its parent must). Regular files and directories only, nothing
    else is made: files 0755 when their zip mode has an exec bit or they're
    the program (exec[0]), 0644 otherwise; directories 0755. Every file and
    directory is fsynced before it returns. The tree's rules are checked
    again on the way, and each file's CRC as it's read.

    progress(done, total) is called as it goes, in bytes unpacked. Returns
    {"files", "dirs", "bytes"}. Raises Refused (zip_damaged, bad_tree, a
    manifest refusal) for a cart that isn't what validate() passed, and
    OSError for the disk; either way, and on any BaseException (a cancel),
    dest is removed before it raises."""
    started, cpu_started = time.monotonic(), time.process_time()
    costs = {"read_decode_s": 0.0, "write_s": 0.0, "sync_s": 0.0,
             "file_create_s": 0.0}

    def timed(stage, operation, *args):
        before = time.monotonic()
        try:
            return operation(*args)
        finally:
            costs[stage] += time.monotonic() - before

    use_writeback = _sync_file_range_raw is not None
    pending_wb = collections.deque()  # (path, unawaited_bytes) across closed files
    pending_wb_bytes = 0

    def drain_writeback(target_bytes):
        nonlocal pending_wb_bytes
        while pending_wb and pending_wb_bytes > target_bytes:
            p, n = pending_wb.popleft()
            pending_wb_bytes -= n
            timed("sync_s", _wait_writeback_path, p)

    def sync_batch(batch):
        nonlocal pending_wb_bytes
        if not batch:
            return
        if use_writeback and len(batch) > 1:
            drain_writeback(0)
        elif use_writeback:
            pending_wb.clear()
            pending_wb_bytes = 0
        for p in batch:
            timed("sync_s", _fsync_path, p)

    done, files, dirs = 0, {}, set()
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            files, dirs = _check_tree(infos)
            raw_man = _read_manifest(z, files, CAPS)
            _check_untrusted_runtime(raw_man)
            man = mf.Manifest(raw_man)
            if man.is_builtin_runtime and man.network_mode != "offline":
                raise Refused(
                    "runtime_unsupported",
                    f"streaming runtime {man.runtime} cannot be installed from an untrusted cartridge archive",
                )
            exe = None if man.is_builtin_runtime else man.exec[0]
            total = sum(i.file_size for i in files.values())
            os.mkdir(dest, 0o755)
            try:
                os.chmod(dest, 0o755)
                for d in sorted(dirs):  # a parent sorts before its children
                    p = os.path.join(dest, *d.split("/"))
                    os.mkdir(p, 0o755)
                    os.chmod(p, 0o755)
                done = since = 0
                batch = []
                for i in infos:
                    if i.filename.endswith("/"):
                        continue
                    name = i.filename
                    mode = 0o755 if (i.external_attr >> 16) & 0o111 or name == exe else 0o644
                    target = os.path.join(dest, *name.split("/"))
                    fd = timed("file_create_s", os.open, target,
                               os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                    file_written = kicked = waited = 0
                    with os.fdopen(fd, "wb") as out:
                        try:
                            with z.open(i) as f:
                                while chunk := timed("read_decode_s", f.read, MiB):
                                    timed("write_s", out.write, chunk)
                                    n = len(chunk)
                                    done += n
                                    file_written += n
                                    since += n
                                    if use_writeback:
                                        if file_written - kicked >= SYNC_BYTES:
                                            timed("write_s", out.flush)
                                            if timed("sync_s", _writeback_fd, out.fileno(),
                                                     kicked, file_written - kicked, False):
                                                kicked = file_written
                                                if pending_wb_bytes + (kicked - waited) >= WRITEBACK_WINDOW:
                                                    drain_writeback(max(0, SYNC_BYTES - (kicked - waited)))
                                                if kicked - waited >= WRITEBACK_WINDOW:
                                                    span = kicked - SYNC_BYTES - waited
                                                    if span > 0:
                                                        timed("sync_s", _writeback_fd, out.fileno(),
                                                              waited, span, True)
                                                        waited += span
                                            else:
                                                use_writeback = False
                                                pending_wb.clear()
                                                pending_wb_bytes = 0
                                                timed("sync_s", fdatasync, out.fileno())
                                                sync_batch(batch)
                                                batch, since = [], 0
                                    elif since >= SYNC_BYTES:
                                        timed("write_s", out.flush)
                                        timed("sync_s", fdatasync, out.fileno())
                                        sync_batch(batch)
                                        batch, since = [], 0
                                    if progress:
                                        progress(done, total)
                        except (zipfile.BadZipFile, EOFError, ValueError, zlib.error) as e:
                            raise Refused("zip_damaged", f"{name!r} in the cartridge is damaged ({e})") from None
                        timed("write_s", out.flush)
                        os.fchmod(out.fileno(), mode)
                        if use_writeback and file_written > kicked:
                            if timed("sync_s", _writeback_fd, out.fileno(),
                                     kicked, file_written - kicked, False):
                                kicked = file_written
                            else:
                                use_writeback = False
                                pending_wb.clear()
                                pending_wb_bytes = 0
                    if use_writeback and kicked > waited:
                        pending_wb.append((target, kicked - waited))
                        pending_wb_bytes += kicked - waited
                        if pending_wb_bytes >= WRITEBACK_WINDOW:
                            drain_writeback(SYNC_BYTES)
                    batch.append(target)
                    if len(batch) >= SYNC_FILES:
                        sync_batch(batch)
                        batch, since = [], 0
                sync_batch(batch)
                for d in sorted(dirs, reverse=True):  # children before their parent
                    timed("sync_s", _fsync_path, os.path.join(dest, *d.split("/")))
                timed("sync_s", _fsync_path, dest)
                if progress:
                    progress(total, total)
            except BaseException:
                shutil.rmtree(dest, ignore_errors=True)
                raise
    finally:
        if metrics is not None:
            metrics.update(costs, took_s=time.monotonic() - started,
                           cpu_s=time.process_time() - cpu_started, files=len(files),
                           directories=len(dirs), bytes_written=done,
                           compressed_bytes_read=sum(i.compress_size for i in files.values()))
    return {"files": len(files), "dirs": len(dirs), "bytes": done}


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


def main(argv):
    if len(argv) < 1 or argv[0].startswith("-"):
        sys.exit(__doc__.strip().rsplit("\n\n", 1)[-1])
    if len(argv) == 3 and argv[1] == "--extract":
        out = validate(argv[0])
        if out["ok"]:
            try:
                out["extracted"] = extract(argv[0], argv[2])
            except Refused as r:
                out.update(ok=False, reason=r.reason, detail=r.detail)
            except OSError as e:
                out.update(ok=False, reason="extract_failed", detail=str(e))
    else:
        out = validate(argv[0], argv[1] if len(argv) > 1 else None)
    print(json.dumps(out, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
