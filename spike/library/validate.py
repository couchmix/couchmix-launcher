"""Install-time cart validation.

A cart is validated once, when it's downloaded, and the result goes into
the game's record; a launch only checks the file's size and hash. Standard
library only, and it never inflates more of the archive than the manifest
and the wasm prefix up to the code section, so a zip bomb costs nothing.

What's checked, and why (see docs/MILESTONE_003.md):

  The zip. Python's zipfile and the runner's miniz have to agree on what's
  in the archive, so anything they could read differently is refused:
  prepended data, duplicate names, names that differ only in case (miniz
  looks files up case-insensitively). Stored and deflate only, nothing
  encrypted, and every declared size under the caps before a byte is read.

  The manifest. Absent is fine (the runner has defaults). Present but not
  a JSON object is a damaged cart. An `abi` above 3 is a cart made for a
  newer wasmcart: the runner would load it and read garbage input.

  The wasm. It must export wc_get_info, wc_render and memory; import only
  from modules the runner provides; not import wc_frame_yield (the runner
  stubs it and the cart hangs on its first frame); not import its memory
  (a LinkError), or use shared or 64-bit memory; and start within the
  memory budget. GL functions the runner only stubs are listed as a note
  for the game page, not refused.

  Network domains, as the spec says: no wildcards, raw IPs, localhost,
  ports or schemes, and at most 8 (the runner silently keeps the first 8).

    python3 validate.py CART.wasc [URL]     prints the result as JSON
"""

import hashlib
import ipaddress
import json
import os
import re
import sys
import time
import zipfile

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from library import urls  # noqa: E402

MiB = 1 << 20
CAPS = {
    "wasc_bytes": 256 * MiB,      # the download
    "wasm_bytes": 128 * MiB,      # cart.wasm, uncompressed
    "entry_bytes": 256 * MiB,     # any other single entry (assets load whole)
    "total_bytes": 1024 * MiB,    # everything, uncompressed
    "entries": 10_000,
    "manifest_bytes": 1 * MiB,
}
DEFAULT_MEMORY_BUDGET = 1024 * MiB
MAX_ABI = 3
MAX_DOMAINS = 8
PAGE = 64 * 1024
ZIP_MAGIC = b"PK\x03\x04"
WASM_MAGIC = b"\0asm"
ALLOWED_MODULES = {"env", "gl", "wasi_snapshot_preview1", "wasi_unstable"}

# Sections that come before the code section and can be skipped unread.
_CODE, _DATA = 10, 11
_KNOWN_SECTIONS = set(range(0, 14))


class Refused(Exception):
    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def mib(n):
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
    """Read a wasm module's sections up to the code section.

    Returns {"imports": [(module, name, kind, limits)], "exports": {name: kind},
    "memories": [(flags, min, max)], "prefix_bytes": n}."""
    s = _Stream(f, size)
    if s.read(4) != WASM_MAGIC:
        raise Refused("wasm_damaged", "cart.wasm isn't a WebAssembly module")
    if s.read(4) != b"\x01\x00\x00\x00":
        raise Refused("wasm_damaged", "cart.wasm is a WebAssembly version this console can't run")
    imports, exports, memories = [], {}, []
    while True:
        sid = s.byte()
        if sid is None or sid in (_CODE, _DATA):
            break
        if sid not in _KNOWN_SECTIONS:
            raise Refused("wasm_damaged", f"unknown section {sid} in cart.wasm")
        length = s.leb()
        if sid not in (2, 5, 7):
            s.skip(length)
            continue
        b = _Buf(s.read(length))
        count = b.leb()
        for _ in range(count):
            if sid == 2:
                mod, name = b.name(), b.name()
                kind = b.byte()
                lim = None
                if kind == 0:
                    b.leb()
                elif kind == 1:
                    b.byte()
                    lim = b.limits()
                elif kind == 2:
                    lim = b.limits()
                elif kind == 3:
                    b.byte()
                    b.byte()
                elif kind == 4:
                    b.byte()
                    b.leb()
                else:
                    raise Refused("wasm_damaged", f"unknown import kind {kind} in cart.wasm")
                imports.append((mod, name, kind, lim))
            elif sid == 5:
                memories.append(b.limits())
            else:
                name = b.name()
                kind = b.byte()
                b.leb()
                exports[name] = kind
    return {"imports": imports, "exports": exports, "memories": memories, "prefix_bytes": s.pos}


def is_gl_import(mod, name, kind):
    """The runner's own test (cart_host.cpp): anything from "gl", or an env
    function named gl<Capital>."""
    return mod == "gl" or (mod == "env" and kind == 0 and len(name) > 2
                           and name.startswith("gl") and name[2].isupper())


def check_wasm(facts, budget):
    """Refuse a module the runner can't run. Returns (gl, stubbed_gl, mem)."""
    ex = facts["exports"]
    for fn in ("wc_get_info", "wc_render"):
        if ex.get(fn) != 0:
            raise Refused("wasm_missing_export", f"cart.wasm doesn't export the function {fn}")
    if ex.get("memory") != 2:
        raise Refused("wasm_missing_export", "cart.wasm doesn't export its memory")
    gl, stubbed = False, []
    for mod, name, kind, lim in facts["imports"]:
        if mod not in ALLOWED_MODULES:
            raise Refused("wasm_bad_import",
                          f"cart.wasm imports from {mod!r}, which this console doesn't provide")
        if mod == "env" and name == "wc_frame_yield":
            raise Refused("wasm_frame_yield",
                          "the cart needs wc_frame_yield, which this console doesn't support")
        if kind == 2:
            raise Refused("wasm_memory", "cart.wasm imports its memory instead of defining it")
        if is_gl_import(mod, name, kind):
            gl = True
            if kind == 0 and name not in RUNNER_GL:
                stubbed.append(name)
    if not facts["memories"]:
        raise Refused("wasm_memory", "cart.wasm defines no memory")
    flags, lo, hi = facts["memories"][0]
    if flags & 0x04:
        raise Refused("wasm_memory", "cart.wasm uses 64-bit memory")
    if flags & 0x02:
        raise Refused("wasm_memory", "cart.wasm uses shared memory")
    mem = {"mem_min_bytes": lo * PAGE, "mem_max_bytes": None if hi is None else hi * PAGE}
    if lo * PAGE > budget:
        raise Refused("memory_over_budget",
                      f"the cart needs {mib(lo * PAGE)} of memory to start; the limit is {mib(budget)}")
    return gl, sorted(set(stubbed)), mem


# ─── manifest ─────────────────────────────────────────────────────────────

_LABEL = re.compile(r"^[a-z0-9_]([a-z0-9_-]*[a-z0-9_])?$")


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
    if not all(_LABEL.match(lb) for lb in host.rstrip(".").split(".")):
        return "not a domain name"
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
    if not isinstance(name, str) or not name.strip():
        name, source = (urls.file_stem(url) if url else ""), "url"
        if not name:
            name, source = "Untitled game", "default"
    name = " ".join(name.split())[:100]
    version = m.get("version")
    version = version.strip()[:40] if isinstance(version, str) and version.strip() else None
    players = m.get("players", 1)
    if isinstance(players, bool) or not isinstance(players, int) or not 1 <= players <= 4:
        if "players" in m:
            notes.append(f"players is {players!r} in the manifest; the console treats it as 1")
        players = None
    return {"name": name, "name_source": source, "version": version, "players": players,
            # Not in the ABI v3 manifest; the game page says "Not provided".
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


# ─── the whole cart ───────────────────────────────────────────────────────

def _check_zip(path, caps):
    with open(path, "rb") as f:
        if f.read(4) != ZIP_MAGIC:
            raise Refused("not_a_zip", "this isn't a cartridge (it isn't a zip archive)")
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError, EOFError) as e:
        raise Refused("zip_damaged", f"the cartridge's archive is damaged ({e})") from None
    infos = z.infolist()
    if len(infos) > caps["entries"]:
        z.close()
        raise Refused("too_large", f"the cartridge has {len(infos)} files; the limit is {caps['entries']}")
    names, folded = set(), set()
    total = 0
    for i in infos:
        if i.filename in names:
            z.close()
            raise Refused("zip_ambiguous", f"the cartridge has two files named {i.filename!r}")
        if i.filename.casefold() in folded:
            z.close()
            raise Refused("zip_ambiguous",
                          f"the cartridge has two files whose names differ only in case ({i.filename!r})")
        names.add(i.filename)
        folded.add(i.filename.casefold())
        if i.flag_bits & 0x1:
            z.close()
            raise Refused("zip_unsupported", f"{i.filename!r} in the cartridge is encrypted")
        if i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            z.close()
            raise Refused("zip_unsupported",
                          f"{i.filename!r} uses compression method {i.compress_type}; only stored and deflate are supported")
        if i.file_size > caps["entry_bytes"]:
            z.close()
            raise Refused("too_large", f"{i.filename!r} unpacks to {mib(i.file_size)}; the limit is {mib(caps['entry_bytes'])}")
        total += i.file_size
    if total > caps["total_bytes"]:
        z.close()
        raise Refused("too_large", f"the cartridge unpacks to {mib(total)}; the limit is {mib(caps['total_bytes'])}")
    if infos and min(i.header_offset for i in infos) != 0:
        z.close()
        raise Refused("zip_ambiguous", "the cartridge has data in front of its archive")
    by_fold = {i.filename.casefold(): i for i in infos}
    return z, by_fold, total


def _read_manifest(z, by_fold, caps):
    info = by_fold.get("manifest.json")
    if info is None:
        return None
    if info.file_size > caps["manifest_bytes"]:
        raise Refused("manifest_damaged", f"manifest.json is {mib(info.file_size)}; the limit is {mib(caps['manifest_bytes'])}")
    try:
        raw = z.read(info)
    except (zipfile.BadZipFile, OSError, EOFError, ValueError) as e:
        raise Refused("zip_damaged", f"manifest.json can't be read ({e})") from None
    try:
        manifest = json.loads(raw)
    except ValueError as e:
        raise Refused("manifest_damaged", f"manifest.json isn't valid JSON ({e})") from None
    if not isinstance(manifest, dict):
        raise Refused("manifest_damaged", "manifest.json isn't a JSON object")
    return manifest


def validate(path, url=None, memory_budget=DEFAULT_MEMORY_BUDGET, caps=None):
    """Validate a .wasc. Never raises for a bad cart: returns a dict with
    ok, reason, detail, size, meta (for the game page), wasm facts, the raw
    manifest and took_s."""
    caps = {**CAPS, **(caps or {})}
    t0 = time.monotonic()
    res = {"ok": False, "reason": None, "detail": None, "size": None, "meta": None,
           "manifest": None, "wasm": None, "took_s": None}
    z = None
    try:
        try:
            size = os.path.getsize(path)
        except OSError as e:
            raise Refused("missing", f"can't read the cartridge ({e.strerror})") from None
        res["size"] = size
        if size > caps["wasc_bytes"]:
            raise Refused("too_large", f"the cartridge is {mib(size)}; the limit is {mib(caps['wasc_bytes'])}")
        z, by_fold, total = _check_zip(path, caps)
        manifest = _read_manifest(z, by_fold, caps)
        res["manifest"] = manifest
        meta = page_meta(manifest, url)
        res["meta"] = meta
        abi = manifest_abi(manifest)
        meta["abi"] = abi
        if abi is not None and abi > MAX_ABI:
            raise Refused("abi_unsupported",
                          f"made for a newer wasmcart (ABI v{abi}); this console runs v1-v{MAX_ABI}")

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

        entry = (manifest or {}).get("entry")
        entry = entry if isinstance(entry, str) and entry else "cart.wasm"
        info = by_fold.get(entry.casefold())
        if info is None:
            raise Refused("no_wasm", f"the cartridge has no {entry}")
        if info.file_size > caps["wasm_bytes"]:
            raise Refused("too_large", f"{entry} unpacks to {mib(info.file_size)}; the limit is {mib(caps['wasm_bytes'])}")
        try:
            with z.open(info) as f:
                facts = parse_wasm_prefix(f, info.file_size)
        except (zipfile.BadZipFile, OSError, EOFError, ValueError) as e:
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
        res["ok"] = True
    except Refused as r:
        res["reason"], res["detail"] = r.reason, r.detail
    except Exception as e:  # noqa: BLE001 -- zlib.error and anything else odd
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


def sha256_file(path, tick=None):
    """The file's SHA-256. tick() is called every 32 MiB, for a caller that
    has to show it's alive meanwhile (a 256 MiB cart read cold from an SD
    card takes seconds)."""
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while chunk := f.read(MiB):
            h.update(chunk)
            n += 1
            if tick and n % 32 == 0:
                tick()
    return h.hexdigest()


# GL functions the runner implements: gl_table in src/gl_imports.cpp on the
# couchmix branch of wasmcart-native (171370a). Any other GL import is
# stubbed and returns 0. Update this when the runner's table grows.
RUNNER_GL = frozenset("""
glActiveTexture glAttachShader glBeginTransformFeedback glBindAttribLocation glBindBuffer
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
glDeleteBuffers glDeleteFramebuffers glDeleteProgram glDeleteQueries glDeleteRenderbuffers
glDeleteSamplers glDeleteShader glDeleteSync glDeleteTextures glDeleteVertexArrays
glDepthFunc glDepthMask glDepthRangef glDetachShader glDisable glDisableVertexAttribArray
glDiscardFramebufferEXT glDrawArrays glDrawArraysIndirect glDrawArraysInstanced
glDrawArraysInstancedBaseInstance glDrawArraysInstancedBaseInstanceEXT glDrawBuffers
glDrawElements glDrawElementsIndirect glDrawElementsInstanced
glDrawElementsInstancedBaseVertexBaseInstance glDrawElementsInstancedBaseVertexBaseInstanceEXT
glEnable glEnableVertexAttribArray glEndTransformFeedback glFenceSync glFinish glFlush
glFramebufferRenderbuffer glFramebufferTexture2D glFramebufferTextureLayer glFrontFace
glGenBuffers glGenFramebuffers glGenQueries glGenRenderbuffers glGenSamplers glGenTextures
glGenVertexArrays glGenerateMipmap glGetActiveAttrib glGetActiveUniform
glGetActiveUniformBlockiv glGetActiveUniformsiv glGetAttribLocation glGetBooleanv
glGetDebugMessageLog glGetDebugMessageLogKHR glGetError glGetFloatv glGetInteger64v
glGetIntegerv glGetInternalformativ glGetMultisamplefv glGetProgramInfoLog glGetProgramiv
glGetQueryObjecti64v glGetQueryObjecti64vEXT glGetQueryObjectui64v glGetQueryObjectui64vEXT
glGetShaderInfoLog glGetShaderiv glGetString glGetStringi glGetSynciv glGetTexLevelParameteriv
glGetUniformBlockIndex glGetUniformLocation glHint glInvalidateFramebuffer glIsBuffer
glIsEnabled glIsProgram glIsShader glIsTexture glLineWidth glLinkProgram glMapBufferOES
glMapBufferRange glMemoryBarrier glMultiDrawArraysIndirect glMultiDrawArraysIndirectEXT
glMultiDrawElementsIndirect glMultiDrawElementsIndirectEXT glObjectLabel glObjectLabelKHR
glPatchParameteri glPixelStorei glPolygonOffset glPopDebugGroup glPopDebugGroupKHR
glPushDebugGroup glPushDebugGroupKHR glQueryCounterEXT glReadBuffer glReadPixels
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
