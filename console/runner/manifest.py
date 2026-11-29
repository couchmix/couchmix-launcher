"""A cart's manifest.json and its program, as the packer, the validator
and the runner read them (docs/DEVELOPING.md, "The cart").

A native cart (couchmix-1, the default) runs its own aarch64 Linux
program, whatever engine built it:

  {"couchmix": 1, "name": ..., "version": ..., "creator": ..., "description": ...,
   "cover": "cover.png", "players": 2,
   "exec": ["bin/game", "--fullscreen"], "env": {"GAME_DATA": "/app/assets"},
   "save": {"max_bytes": 67108864},
   "native_scale": false}            (true: the game sees a 4K TV as it is, not as 1920x1080)

A Godot cart (couchmix-godot) is a Godot 4 pack the console's own export
template runs, so it ships no program:

  {"couchmix": 1, "runtime": "couchmix-godot", "adapter": "godot-4",
   "payload": "payload/game.pck", "renderer": "mobile", ...}

Every cart runs offline. The library's validator checks a cart against
these at install, from the zip; the supervisor checks them again at each
launch, from the tree, since a dev cart is copied by hand. Standard
library only.
"""

import json
import os
import struct

from runner import renderer as _renderer

FORMAT = 1
NATIVE = "couchmix-1"      # the cart's own program, any engine
GODOT = "couchmix-godot"   # a Godot 4 .pck on the console's template
RUNTIMES = (NATIVE, GODOT)
ADAPTER = "godot-4"
PAYLOAD_MAX = 1024 << 20   # a Godot cart's payload/
RUNTIMES_DIR = "/usr/lib/couchmix/runtimes"
JAIL_RUNTIMES = "/run/couchmix/runtimes"
MiB = 1 << 20
SAVE_DEFAULT = 64 * MiB
SAVE_CAP = 256 * MiB
SAVE_FILES_CAP = 10000
MAX_ARGS = 32
MAX_ENV = 32
MAX_ARG_LEN = 4096
MANIFEST_MAX = 64 * 1024

# The ELF machine carts are built for: the Pi's. (The sim is aarch64 too.)
EM_AARCH64 = 183
MACHINE = EM_AARCH64
# The runtime's dynamic loader, which a cart's program must name.
INTERP = "/lib/ld-linux-aarch64.so.1"

# What the runner sets itself, which a manifest's "env" may not. Mesa's
# cache is the console's to place and size (the jail's /var/cache/mesa),
# under its old names (MESA_GLSL_CACHE_*, which Mesa still reads) too.
ENV_PREFIXES = ("LD_", "COUCHMIX_", "XDG_", "WAYLAND_", "PULSE_", "PIPEWIRE_", "DBUS_", "MESA_SHADER_CACHE_",
                "MESA_DISK_CACHE_", "MESA_GLSL_CACHE_")
ENV_KEYS = frozenset((
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "DISPLAY", "TMPDIR",
    "SDL_VIDEODRIVER", "SDL_VIDEO_WAYLAND_WMCLASS", "SDL_VIDEO_X11_WMCLASS", "SDL_APP_ID",
    "SDL_APP_NAME", "SDL_AUDIO_DEVICE_APP_NAME", "SDL_JOYSTICK_HIDAPI",
    "SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",
    "SDL_JOYSTICK_DISABLE_UDEV", "SDL_DISKAUDIOFILE", "SDL_DYNAMIC_API", "SDL_NO_SIGNAL_HANDLERS",
))


class Refused(Exception):
    """A cart this console can't run, with the reason the library records
    and a sentence for the game page."""

    def __init__(self, reason, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _no_dup_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise Refused("manifest_damaged", f"manifest.json has the key {k[:64]!r} twice")
        seen.add(k)
    return dict(pairs)


def loads(data):
    """manifest.json's bytes as a dict, or Refused."""
    if len(data) > MANIFEST_MAX:
        raise Refused("manifest_damaged", f"manifest.json is over {MANIFEST_MAX >> 10} KiB")
    try:
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=_no_dup_keys)
    except (UnicodeDecodeError, ValueError):
        raise Refused("manifest_damaged", "manifest.json isn't JSON") from None
    except RecursionError:
        raise Refused("manifest_damaged", "manifest.json is nested too deeply") from None
    if not isinstance(obj, dict):
        raise Refused("manifest_damaged", "manifest.json isn't a JSON object")
    return obj


def path_inside(s):
    """A relative path inside the tree: no leading /, no empty, . or ..
    component."""
    if not isinstance(s, str) or not s or s.startswith("/") or "\0" in s:
        return False
    return all(part not in ("", ".", "..") for part in s.split("/"))


def env_key_allowed(k):
    if not isinstance(k, str) or not k or len(k) > 128:
        return False
    if not (k[0].isascii() and (k[0].isalpha() or k[0] == "_")):
        return False
    if not all(c.isascii() and (c.isalnum() or c == "_") for c in k):
        return False
    return not k.startswith(ENV_PREFIXES) and k not in ENV_KEYS


def _whole(v):
    return isinstance(v, int) and not isinstance(v, bool) or isinstance(v, float) and v.is_integer()


class Manifest:
    """What the runner needs from a manifest, checked."""

    def __init__(self, obj):
        fmt = obj.get("couchmix")
        if isinstance(fmt, bool) or not isinstance(fmt, (int, float)):
            raise Refused("manifest_damaged", "manifest.json has no \"couchmix\" format number")
        if fmt != FORMAT:
            raise Refused("format_unsupported", f"made for cart format {fmt}; this console plays format {FORMAT}")
        self.raw = obj
        name = obj.get("name")
        self.name = name if isinstance(name, str) else None

        runtime = obj.get("runtime", NATIVE)
        if not isinstance(runtime, str):
            raise Refused("manifest_damaged", "\"runtime\" isn't a string")
        if runtime not in RUNTIMES:
            raise Refused("runtime_unsupported",
                          f"built for runtime {runtime[:64]}; this console has {NATIVE} and {GODOT}")
        self.runtime = runtime
        self.is_native = runtime == NATIVE
        # No cart reaches the network: the jail has none to give it.
        if obj.get("net") not in (None, {}, {"endpoints": []}):
            raise Refused("manifest_damaged", "carts run offline; \"net\" can't name endpoints")
        if obj.get("keymap") is not None:
            raise Refused("manifest_damaged", "\"keymap\" isn't a field this console reads")
        self.adapter = None
        self.payload = None
        self.renderer = None

        if self.is_native:
            exe = obj.get("exec")
            if not isinstance(exe, list) or not exe:
                raise Refused("bad_exec", "\"exec\" isn't a list with the program first")
            if len(exe) > MAX_ARGS:
                raise Refused("bad_exec", f"\"exec\" has more than {MAX_ARGS} items")
            for a in exe:
                if not isinstance(a, str) or len(a.encode()) > MAX_ARG_LEN or "\0" in a:
                    raise Refused("bad_exec", f"\"exec\" has an item that isn't a string of at most {MAX_ARG_LEN} bytes")
            if not path_inside(exe[0]):
                raise Refused("bad_exec", f"the program {exe[0][:200]!r} isn't a path inside the cart")
            self.exec = list(exe)
            env = obj.get("env", {})
            if not isinstance(env, dict):
                raise Refused("bad_env", "\"env\" isn't an object")
            if len(env) > MAX_ENV:
                raise Refused("bad_env", f"\"env\" has more than {MAX_ENV} keys")
            for k, v in env.items():
                if not env_key_allowed(k):
                    raise Refused("bad_env", f"\"env\" may not set {k[:128]}")
                if not isinstance(v, str) or len(v.encode()) > MAX_ARG_LEN or "\0" in v:
                    raise Refused("bad_env", f"\"env\": {k} isn't a string of at most {MAX_ARG_LEN} bytes")
            self.env = dict(env)
            for key in ("adapter", "payload", "renderer"):
                if obj.get(key) is not None:
                    raise Refused("manifest_damaged", f"\"{key}\" is for {GODOT} carts; this one runs its own program")
        else:
            if "exec" in obj:
                raise Refused("bad_exec", "a Godot cart runs the console's template, not a program of its own")
            if obj.get("env", {}) != {}:
                raise Refused("bad_env", "a Godot cart cannot set environment variables")
            self.exec = None
            self.env = {}
            self.adapter = obj.get("adapter")
            if self.adapter != ADAPTER:
                raise Refused("runtime_unsupported", f"a {GODOT} cart needs adapter {ADAPTER}")
            self.payload = obj.get("payload")
            if (not path_inside(self.payload) or not self.payload.startswith("payload/")
                    or not self.payload.lower().endswith(".pck")):
                raise Refused("bad_exec", "a Godot cart needs a .pck file under payload/")
            # The renderer the cart asks for (runner/renderer.py): a request
            # the console grants up to what the board allows. None: the
            # board's default. Anything but a preset's name is refused.
            r = obj.get("renderer")
            self.renderer = None if r is None else _renderer.normalize(r)
            if r is not None and self.renderer is None:
                raise Refused("manifest_damaged",
                              "\"renderer\" isn't \"compatibility\", \"mobile\" or \"forward_plus\"")

        save = obj.get("save", {})
        if not isinstance(save, dict):
            raise Refused("manifest_damaged", "\"save\" isn't an object")
        mb = save.get("max_bytes", SAVE_DEFAULT)
        if not _whole(mb) or mb < 0:
            raise Refused("manifest_damaged", "\"save\".\"max_bytes\" isn't a whole number of bytes")
        if mb > SAVE_CAP:
            raise Refused("save_too_large",
                          f"wants {mb / MiB:.0f} MiB of saves; this console allows {SAVE_CAP // MiB} MiB")
        self.save_max = int(mb)

        # A 4K TV is a 1920x1080 screen to a game: the shim hides its
        # scale (COUCHMIX_HIDE_SCALE, jail.py). With this, nothing is
        # hidden, and a game that draws at its window's size in pixels
        # draws at the TV's.
        native = obj.get("native_scale", False)
        if not isinstance(native, bool):
            raise Refused("manifest_damaged", "\"native_scale\" isn't true or false")
        self.native_scale = native

    @property
    def program(self):
        """The file in the tree the cart is: a native cart's program, a
        Godot cart's pack."""
        return self.exec[0] if self.is_native else self.payload

    def check_files(self, files):
        """The tree's (rel, size) pairs checked against the manifest; the
        bytes the cart's own files take. A native cart's tree is its own:
        the program must be there and not empty. A Godot cart is its
        manifest, its cover and payload/, the pack among it."""
        cover = self.raw.get("cover")
        total = 0
        found = False
        for rel, size in files:
            if rel == self.program:
                found = True
                if not size:
                    raise Refused("bad_exec", f"the {'program' if self.is_native else 'payload'} {rel} is empty")
            if self.is_native:
                total += size
            elif rel.startswith("payload/"):
                total += size
            elif rel != "manifest.json" and rel != cover:
                raise Refused("bad_tree", f"{rel} is outside the cart's payload")
        if not found:
            raise Refused("bad_exec", f"the {'program' if self.is_native else 'payload'} {self.program} is missing")
        if not self.is_native and total > PAYLOAD_MAX:
            raise Refused("file_too_large", f"payload exceeds the {GODOT} size cap")
        return total

    def host_exec(self, renderer=None):
        """The game's command in the jail. A native cart's is its exec, from
        /app; a Godot cart's is the adapter's, and renderer, a preset the
        jail chose (runner/renderer.py), becomes its --renderer."""
        if self.is_native:
            return ["/app/" + self.exec[0], *self.exec[1:]]
        cmd = [os.path.join(JAIL_RUNTIMES, GODOT), "--adapter", self.adapter, "/app/" + self.payload]
        if renderer is not None:
            cmd += ["--renderer", renderer]
        return cmd


# ─── the program ──────────────────────────────────────────────────────────

PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10
ELF_HEAD = 64
MAX_PHDRS = 256
MAX_DYNAMIC = 64 * 1024
MIN_PAGE_ALIGN = 16 * 1024  # 16 KiB: Pi 5's kernel_2712 page size, so couchmix-1 carts run on every board


def is_bundled_lib(rel):
    """Whether rel names a shared library in the cart's lib/ directory."""
    if not rel.startswith("lib/"):
        return False
    base = rel.rsplit("/", 1)[-1]
    return base.endswith(".so") or ".so." in base


def elf_info(read, size, what="the program", *, require_interp=True):
    """The program's ELF facts: {"machine", "interp", "needed"}, from
    read(offset, n) -> bytes (a file, or a zip member read into memory).
    Refused if it isn't a dynamically linked ELF64 for this machine whose
    loadable segments satisfy 16 KiB page alignment (Pi 5 + ROCK 5C).
    DT_NEEDED is diagnostic, not a rendering check: engines can load EGL
    or Vulkan with dlopen. The launch deadline requires an actual present
    through the shim, whichever libraries the program links at startup."""
    head = read(0, ELF_HEAD)
    if len(head) < ELF_HEAD or head[:4] != b"\x7fELF":
        raise Refused("bad_elf", f"{what} isn't an ELF program")
    if head[4] != 2 or head[5] != 1:
        raise Refused("bad_elf", f"{what} isn't a 64-bit little-endian program")
    (e_type, e_machine, _, _, e_phoff, _, _, _, e_phentsize, e_phnum) = struct.unpack_from(
        "<HHIQQQIHHH", head, 16)
    if e_machine != MACHINE:
        raise Refused("bad_elf", f"{what} is built for another machine (ELF machine {e_machine}, "
                                 f"this console is {MACHINE}, aarch64)")
    if e_type not in ((2, 3) if require_interp else (3,)):
        raise Refused("bad_elf", f"{what} isn't an executable" if require_interp else f"{what} isn't a shared library")
    if e_phentsize != 56 or not 0 < e_phnum <= MAX_PHDRS or e_phoff + e_phnum * 56 > size:
        raise Refused("bad_elf", f"{what} has a damaged header")
    ph = read(e_phoff, e_phnum * 56)
    if len(ph) < e_phnum * 56:
        raise Refused("bad_elf", f"{what} has a damaged header")
    loads, interp, dynamic = [], None, None
    for i in range(e_phnum):
        p_type, _, p_offset, p_vaddr, _, p_filesz, p_memsz, p_align = struct.unpack_from("<IIQQQQQQ", ph, i * 56)
        if p_type == PT_LOAD:
            if (p_filesz > 0 or p_memsz > 0) and (
                p_align < MIN_PAGE_ALIGN or (p_vaddr - p_offset) % MIN_PAGE_ALIGN != 0
            ):
                raise Refused(
                    "bad_elf",
                    f"{what} isn't aligned for 16 KiB pages (PT_LOAD p_align=0x{p_align:x}, "
                    f"(p_vaddr - p_offset) mod {MIN_PAGE_ALIGN} = {(p_vaddr - p_offset) % MIN_PAGE_ALIGN}; "
                    "link with -Wl,-z,max-page-size=16384)",
                )
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == PT_INTERP and p_filesz < 256 and p_offset + p_filesz <= size:
            interp = read(p_offset, p_filesz).rstrip(b"\0").decode("utf-8", "replace")
        elif p_type == PT_DYNAMIC and p_filesz <= MAX_DYNAMIC and p_offset + p_filesz <= size:
            dynamic = read(p_offset, p_filesz)
    if not loads:
        raise Refused("bad_elf", f"{what} has no loadable segments")
    if require_interp and interp is None:
        raise Refused("static_binary", f"{what} is statically linked; a cart's program is dynamically linked, "
                                       "so the console can see its frames")
    needed = []
    if dynamic:
        entries = [struct.unpack_from("<qQ", dynamic, o) for o in range(0, len(dynamic) - 15, 16)]
        strtab = strsz = None
        offs = []
        for tag, val in entries:
            if tag == DT_NULL:
                break
            if tag == DT_STRTAB:
                strtab = val
            elif tag == DT_STRSZ:
                strsz = val
            elif tag == DT_NEEDED:
                offs.append(val)
        if strtab is not None and strsz is not None and strsz <= MAX_DYNAMIC:
            base = next((off + strtab - va for va, off, sz in loads if va <= strtab < va + sz), None)
            if base is not None and base + strsz <= size:
                table = read(base, strsz)
                for o in offs[:256]:
                    end = table.find(b"\0", o)
                    if 0 <= o < len(table) and end > o:
                        needed.append(table[o:end].decode("utf-8", "replace"))
    return {"machine": e_machine, "interp": interp, "needed": needed}


def check_shared_lib(read, size, what="the library"):
    """Validate an ELF shared library in lib/ for architecture and 16 KiB page
    alignment. Non-ELF files (linker scripts or tiny test fixtures) are ignored."""
    if size < ELF_HEAD or read(0, 4) != b"\x7fELF":
        return None
    return elf_info(read, size, what, require_interp=False)


def check_interp(info, what="the program"):
    """Refused unless the program asks for the runtime's loader."""
    if info["interp"] != INTERP:
        raise Refused("bad_elf", f"{what} asks for the loader {info['interp'][:100]}; this console's is {INTERP}")

