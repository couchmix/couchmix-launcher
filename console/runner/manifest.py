"""A cart's manifest (.cmx.json) and its program, as the packer, the validator
and the runner read them (docs/DEVELOPING.md, "The cart").

A cart's first ZIP entry holds its manifest.json. An optional sibling
.cmx.json adds distribution fields and can override display metadata:

  {"couchmix": 1, "id": "com.example.blocks", "release": 2, "name": ...,
   "version": ..., "creator": ..., "description": ..., "cover": "cover.png",
   "players": 2, "exec": ["bin/game", "--fullscreen"],
   "env": {"GAME_DATA": "/app/assets"}, "runtime": "couchmix-1",
   "save": {"max_bytes": 67108864}, "native_scale": false,
   "cart": {"url": "game.cmx", "sha256": "<64 hex chars>", "size": 12345678}}

An add-on (docs/DEVELOPING.md, "Add-ons") is a cart of data for a game: it
has "addon" in place of "exec", naming its game's id, and the game sees it
read-only under /addons. It has no program, and the game-only fields
(runtime, env, save, players, native_scale, hardware) mean nothing on it:

  {"couchmix": 1, "id": "com.example.winter-levels", "release": 1,
   "name": "Winter Levels", "version": "1.0.0", "cover": "cover.png",
   "addon": {"for": "com.example.blocks"},
   "cart": {"url": "winter-levels-1.0.0.cmx", "sha256": "...", "size": 48211968}}

"id" names the game or add-on, lowercase and dotted ("com.example.blocks",
"alice.hard-mode"). It's what an add-on's "for" names and where the game
finds it (/addons/<id>); the library still keys a cart by its link, so two
copies of one id from different links are two games.

Every cart runs offline. The library's validator checks a cart against its
manifest at install; the supervisor checks them again at each launch.
Standard library only.
"""

import hashlib
import json
import os
import re
import stat
import struct
import urllib.parse

FORMAT = 1
# The libraries a cart's program may take for granted (docs/DEVELOPING.md,
# "What a cart can count on"). A console that gains another set names it
# here too.
NATIVE = "couchmix-1"
RUNTIMES = (NATIVE,)
MiB = 1 << 20
SAVE_DEFAULT = 64 * MiB
SAVE_CAP = 256 * MiB
SAVE_FILES_CAP = 10000
MAX_ARGS = 32
MAX_ENV = 32
MAX_ARG_LEN = 4096
MANIFEST_MAX = 64 * 1024
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
ID_MAX = 128
GAME, ADDON = "game", "addon"
# What only a game's manifest means: an add-on's are ignored (pack warns).
GAME_ONLY = ("runtime", "env", "save", "players", "native_scale", "hardware")
HARDWARE_TIERS = ("light", "standard", "high")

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
    "SDL_JOYSTICK_DISABLE_UDEV", "SDL_DYNAMIC_API", "SDL_NO_SIGNAL_HANDLERS",
))


class Refused(Exception):
    """A cart this console can't run, with the reason the library records
    and a sentence for the game page."""

    def __init__(self, reason, detail, *, manifest=None):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail
        self.manifest = manifest


def _no_dup_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise Refused("manifest_damaged", f"the manifest has the key {k[:64]!r} twice")
        seen.add(k)
    return dict(pairs)


def loads(data):
    """A manifest (.cmx.json)'s bytes as a dict, or Refused."""
    if len(data) > MANIFEST_MAX:
        raise Refused("manifest_damaged", f"manifest is over {MANIFEST_MAX >> 10} KiB")
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_no_dup_keys)
    except (UnicodeDecodeError, ValueError):
        raise Refused("manifest_damaged", "manifest isn't valid JSON") from None
    except RecursionError:
        raise Refused("manifest_damaged", "manifest is nested too deeply") from None
    if not isinstance(obj, dict):
        raise Refused("manifest_damaged", "manifest isn't a JSON object")
    return obj


def sidecar_path(cmx_path):
    """The sibling .cmx.json manifest path for a .cmx archive."""
    return f"{cmx_path}.json"


def read_file(path, *, label="manifest"):
    """Read and parse a manifest JSON file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        if not hasattr(os, "O_NOFOLLOW") and os.path.islink(path):
            raise Refused("manifest_damaged", f"{label} is a symlink")
        fd = os.open(path, flags | getattr(os, "O_BINARY", 0))
    except OSError as e:
        raise Refused("manifest_damaged", f"can't read {label} ({e.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("manifest_damaged", f"{label} isn't a regular file")
        if st.st_size > MANIFEST_MAX:
            raise Refused("manifest_damaged", f"{label} is over {MANIFEST_MAX >> 10} KiB")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            raw = f.read(MANIFEST_MAX + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    return loads(raw)


def path_inside(s):
    """A relative path inside the tree: no leading /, no empty, . or ..
    component."""
    if not isinstance(s, str) or not s or s.startswith("/") or "\0" in s:
        return False
    if os.name == "nt" and ("\\" in s or ":" in s):
        return False
    return all(part not in ("", ".", "..") for part in s.split("/"))


def local_asset_path(ref):
    """Decode a manifest asset URL into a path relative to the cart directory."""
    if not isinstance(ref, str):
        return None
    try:
        url = urllib.parse.urlsplit(ref.strip())
    except ValueError:
        return None
    path = urllib.parse.unquote(url.path)
    if url.scheme or url.netloc or path.startswith("/") or "\\" in path:
        return None
    parts = path.split("/")
    if parts[-1] == "." or any(p == ".." or re.match(r"^[A-Za-z]:", p) for p in parts):
        return None
    relative = "/".join(p for p in parts if p != ".")
    return relative if path_inside(relative) else None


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


def id_problem(v, what='"id"'):
    """Why v isn't a cart id, or None when it is one."""
    if not isinstance(v, str) or not v:
        return f"{what} isn't a name like \"com.example.blocks\""
    if len(v) > ID_MAX:
        return f"{what} is over {ID_MAX} characters"
    if ID_RE.fullmatch(v) is None:
        return (f"{what} {v[:ID_MAX]!r} isn't lowercase letters, digits and dashes in two or more "
                "dotted parts, like \"com.example.blocks\"")
    return None


def valid_id(v):
    return id_problem(v) is None


def manifest_kind(obj):
    """"addon" or "game", for a manifest that has passed Manifest(); a
    guess for any other dict (whichever of "addon" and "exec" it has)."""
    return ADDON if isinstance(obj, dict) and obj.get("addon") is not None and obj.get("exec") is None else GAME


def parse_hardware(value):
    """Keep the requirements this format understands. Unknown graphics APIs
    stay in the any-of list so the console can evaluate the alternatives."""
    if not isinstance(value, dict):
        raise Refused("manifest_damaged", '"hardware" must be an object')
    out = {}
    if "graphics" in value:
        graphics = value["graphics"]
        if not isinstance(graphics, dict) or not graphics:
            raise Refused("manifest_damaged", '"hardware.graphics" must be a non-empty object')
        for api, version in graphics.items():
            if not isinstance(api, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", api):
                raise Refused("manifest_damaged", '"hardware.graphics" needs lowercase API names')
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", version):
                raise Refused("manifest_damaged", f'"hardware.graphics.{api}" needs a version like "3.1"')
        out["graphics"] = dict(graphics)
    if "memory_mb" in value:
        memory = value["memory_mb"]
        if type(memory) is not int or not 1 <= memory <= 1_048_576:
            raise Refused("manifest_damaged", '"hardware.memory_mb" must be an integer from 1 to 1048576 MiB')
        out["memory_mb"] = memory
    if "tier" in value:
        if value["tier"] not in HARDWARE_TIERS:
            raise Refused("manifest_damaged", '"hardware.tier" must be "light", "standard", or "high"')
        out["tier"] = value["tier"]
    return out


class Manifest:
    """What the runner needs from a manifest, checked: a game's (kind
    "game", with a program) or an add-on's (kind "addon", is_addon, with
    addon_for its game's id and no program).

    require_id=False reads a manifest installed before "id" was required:
    a missing or bad id is None then, instead of refused. Everything new
    (a download, a pack, a dev push) is read with it required."""

    def __init__(self, obj, *, require_id=True):
        fmt = obj.get("couchmix")
        if isinstance(fmt, bool) or not isinstance(fmt, (int, float)):
            raise Refused("manifest_damaged", "the manifest has no \"couchmix\" format number")
        if fmt != FORMAT:
            raise Refused("format_unsupported", f"made for cart format {fmt}; this console plays format {FORMAT}")
        name = obj.get("name")
        self.name = name if isinstance(name, str) else None

        ident = obj.get("id")
        problem = 'the manifest has no "id" (a name like "com.example.blocks")' if ident is None \
            else id_problem(ident)
        if problem and require_id:
            raise Refused("bad_id", problem)
        self.id = None if problem else ident

        addon = obj.get("addon")
        if addon is not None and obj.get("exec") is not None:
            raise Refused("bad_addon", "the manifest has both \"exec\" and \"addon\": "
                                       "a cart is a game or an add-on, not both")
        if addon is not None:
            if not isinstance(addon, dict):
                raise Refused("bad_addon", "\"addon\" isn't an object")
            problem = id_problem(addon.get("for"), '"addon"."for"')
            if problem:
                raise Refused("bad_addon", f"{problem}: it names the id of the game the add-on is for")
            self.kind = ADDON
            self.addon_for = addon["for"]
            # The game-only fields mean nothing here: not read, not refused.
            self.ignored = [k for k in GAME_ONLY if k in obj]
            self.runtime = None
            self.exec = None
            self.env = {}
            self.save_max = None
            self.native_scale = False
            self.hardware = None
        else:
            self.kind = GAME
            self.addon_for = None
            self.ignored = []
            self._game(obj)

        release = obj.get("release")
        if release is not None:
            if not _whole(release) or int(release) < 1:
                raise Refused("manifest_damaged", '"release" must be a positive whole number')
            release = int(release)
        self.release = release

        cover = obj.get("cover")
        self.cover = cover if isinstance(cover, str) and cover.strip() else None

    def _game(self, obj):
        self.hardware = parse_hardware(obj["hardware"]) if "hardware" in obj else None
        runtime = obj.get("runtime", NATIVE)
        if not isinstance(runtime, str):
            raise Refused("manifest_damaged", "\"runtime\" isn't a string")
        if runtime not in RUNTIMES:
            raise Refused("runtime_unsupported",
                          f"built for runtime {runtime[:64]}; this console has {', '.join(RUNTIMES)}")
        self.runtime = runtime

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
    def is_addon(self):
        return self.kind == ADDON

    @property
    def program(self):
        """The program's path in the tree; None for an add-on, which has none."""
        return None if self.is_addon else self.exec[0]

    def check_files(self, files):
        """The tree's (rel, size) pairs checked against the manifest: the
        program there and not empty, or for an add-on, some file at all (an
        empty zip isn't a cart). Returns the bytes the files take."""
        total = count = 0
        found = False
        for rel, size in files:
            total += size
            count += 1
            if rel == self.program:
                found = True
                if not size:
                    raise Refused("bad_exec", f"the program {rel} is empty")
        if self.is_addon and not count:
            raise Refused("bad_tree", "the add-on has no files")
        if not self.is_addon and not found:
            raise Refused("bad_exec", f"the program {self.program} is missing")
        return total

    def not_a_game(self):
        """The Refused for running an add-on on its own."""
        return Refused("bad_addon", f"this is an add-on for {self.addon_for}, not a game: "
                                    "it's played from inside its game")

    def host_exec(self):
        """The game's command in the jail: its exec, from /app."""
        if self.is_addon:
            raise self.not_a_game()
        return ["/app/" + self.exec[0], *self.exec[1:]]


def identity_change(old_obj, new_obj):
    """Why a manifest can't replace an installed one (an update), or None:
    a game can't become an add-on or the other way, an add-on can't change
    its game, and an id can't change once there is one. old_obj is read as
    installed (it may predate "id"), new_obj must have passed Manifest."""
    if not isinstance(old_obj, dict):
        return None
    old_kind, new_kind = manifest_kind(old_obj), manifest_kind(new_obj)
    if old_kind != new_kind:
        return (f"the update turns this {'add-on' if old_kind == ADDON else 'game'} into "
                f"{'an add-on' if new_kind == ADDON else 'a game'}")
    if old_kind == ADDON:
        old_addon = old_obj.get("addon")
        new_addon = new_obj.get("addon")
        old_for = old_addon.get("for") if isinstance(old_addon, dict) else None
        new_for = new_addon.get("for") if isinstance(new_addon, dict) else None
        if old_for != new_for:
            return f"the update moves this add-on from {str(old_for)[:ID_MAX]} to {str(new_for)[:ID_MAX]}"
    old_id = old_obj.get("id")
    if valid_id(old_id) and old_id != new_obj.get("id"):
        return f"the update changes the id from {old_id} to {str(new_obj.get('id'))[:ID_MAX]}"
    return None


# ─── the program ──────────────────────────────────────────────────────────

PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10
ELF_HEAD = 64
MAX_PHDRS = 256
MAX_DYNAMIC = 64 * 1024
MIN_PAGE_ALIGN = 16 * 1024  # 16 KiB: Pi 5's kernel_2712 page size, so a cart runs on every board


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


# ─── remote .cmx.json sidecar helpers ─────────────────────────────────────

_GiB = 1 << 30


def _mib(n):
    if n >= _GiB:
        return f"{n / _GiB:.1f}".removesuffix(".0") + " GiB"
    return f"{n / MiB:.0f} MiB" if n >= MiB else f"{n} bytes"


def looks_like_json(head, content_type=""):
    """Heuristic sniff before reading up to MANIFEST_MAX bytes from a stream."""
    if head[:4] in (b"PK\x03\x04", b"\x7fELF"):
        return False
    stripped = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if stripped.startswith(b"<"):
        return False
    if stripped.startswith((b"{", b"[")):
        return True
    return "json" in (content_type or "").lower()


def resolve_base_url(chain, fallback=None):
    """Choose the base URL for resolving relative links in a .cmx.json manifest.

    Returns the last URL in chain ([request_url, *redirect_hops]) that has no
    query string, so hosts that redirect assets to signed blob URLs (such as
    GitHub Releases) resolve relative links against the release/tag URL rather
    than the signed blob URL.
    """
    urls_in_chain = [u for u in chain if isinstance(u, str) and u]
    for u in reversed(urls_in_chain):
        if "?" not in u.split("#", 1)[0]:
            return u
    if fallback is not None:
        return fallback
    return urls_in_chain[-1] if urls_in_chain else ""


def _resolve_link(raw_url, base_url, field_name, *, allow_http=False):
    from library import urls

    if (
        not isinstance(raw_url, str)
        or not raw_url.strip()
        or len(raw_url.encode("utf-8", errors="surrogatepass")) > 4096
        or any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_url)
    ):
        raise Refused("manifest_damaged", f'manifest "{field_name}" must be a non-empty URL string')
    try:
        resolved = urllib.parse.urljoin(base_url, raw_url.strip())
        norm = urls.normalize(resolved)
    except urls.BadURL as e:
        raise Refused("manifest_damaged", f'manifest "{field_name}" is not valid: {e.detail}') from None
    except ValueError as e:
        raise Refused("manifest_damaged", f'manifest "{field_name}" is not valid: {e}') from None
    if not allow_http and norm.startswith("http://"):
        raise Refused("manifest_damaged", f'an https manifest cannot point to an http "{field_name}"')
    return norm


def manifest_sha256(obj):
    """Canonical SHA-256 hex digest of a parsed manifest JSON object."""
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def resolve_cover(obj, base_url, *, allow_http=False):
    """Resolve optional external artwork. An invalid cover contributes a display note."""
    cover_url = None
    cover_note = None
    raw_cover = obj.get("cover")
    if raw_cover is not None:
        if not isinstance(raw_cover, str) or not raw_cover.strip():
            cover_note = f"the cover {str(raw_cover)[:100]!r} isn't a valid image link"
        else:
            try:
                cover_url = _resolve_link(raw_cover, base_url, "cover", allow_http=allow_http)
            except Refused as r:
                cover_note = r.detail

    return cover_url, cover_note


def parse_remote(raw_or_obj, base_url, *, allow_http=False, max_cart_bytes=None, require_id=True):
    """Parse and validate a remote .cmx.json manifest.

    Validates all execution rules (Manifest), required cart.sha256, optional
    cart.url (defaulting to the sibling .cmx when base_url ends in .cmx.json),
    optional cart.size, and optional cover URL (non-fatal note if invalid).
    The result says what the cart is: "kind" ("game" or "addon"), "id", and
    "addon_for" (an add-on's game's id, else None). require_id=False is
    Manifest's, for a manifest published before "id" was required.
    """
    from library import urls

    obj = loads(raw_or_obj) if isinstance(raw_or_obj, (bytes, bytearray)) else raw_or_obj
    if not isinstance(obj, dict):
        raise Refused("manifest_damaged", "manifest isn't a JSON object")

    m = Manifest(obj, require_id=require_id)

    cart = obj.get("cart")
    if not isinstance(cart, dict):
        raise Refused("manifest_damaged", 'manifest has no "cart" object')

    sha = cart.get("sha256")
    if not isinstance(sha, str) or SHA256_RE.fullmatch(sha) is None:
        raise Refused(
            "manifest_damaged",
            'manifest "cart.sha256" must be a 64-character hex SHA-256 digest',
        )
    sha = sha.lower()

    raw_url = cart.get("url")
    if raw_url is None:
        derived = urls.cart_url_from_manifest(base_url) if base_url else None
        if not derived:
            raise Refused("manifest_damaged", 'manifest "cart.url" is required')
        cart_url = derived
        if not allow_http and cart_url.startswith("http://"):
            raise Refused("manifest_damaged", "an https manifest cannot point to an http cartridge")
    else:
        cart_url = _resolve_link(raw_url, base_url, "cart.url", allow_http=allow_http)

    size = cart.get("size")
    if size is not None:
        if not _whole(size) or int(size) <= 0:
            raise Refused("manifest_damaged", 'manifest "cart.size" must be a positive whole number of bytes')
        size = int(size)
        if max_cart_bytes is not None and size > max_cart_bytes:
            raise Refused(
                "too_large",
                f"the cartridge is {_mib(size)}; the limit is {_mib(max_cart_bytes)}",
            )

    cover_url, cover_note = resolve_cover(obj, base_url, allow_http=allow_http)

    return {
        "manifest": obj,
        "manifest_sha256": manifest_sha256(obj),
        "base_url": base_url,
        "release": m.release,
        "save_max": m.save_max,
        "hardware": m.hardware,
        "kind": m.kind,
        "id": m.id,
        "addon_for": m.addon_for,
        "cart": {
            "url": cart_url,
            "sha256": sha,
            "size": size,
        },
        "cover_url": cover_url,
        "cover_note": cover_note,
    }


def compare_update(installed_sha256, installed_release, remote_info, *, installed_manifest_sha256=None):
    """Classify a remote sidecar or embedded manifest relative to the install.

    Returns "rollback", "up_to_date", or "update_available".
    """
    remote_release = remote_info.get("release")
    if installed_release is not None:
        if remote_release is None or remote_release < installed_release:
            return "rollback"
    cart_sha = remote_info["cart"]["sha256"]
    if cart_sha is None:
        # A standalone cart cannot include its own archive checksum.
        if remote_release is not None and (installed_release is None or remote_release > installed_release):
            return "update_available"
        if installed_manifest_sha256 and remote_info["manifest_sha256"] == installed_manifest_sha256.lower():
            return "up_to_date"
        return "update_available"
    if installed_sha256 and cart_sha == installed_sha256.lower():
        remote_man_sha = remote_info.get("manifest_sha256")
        if installed_manifest_sha256 and remote_man_sha and remote_man_sha != installed_manifest_sha256.lower():
            return "update_available"
        return "up_to_date"
    return "update_available"


def build_sidecar(cmx_path, manifest_obj, *, cart_url=None, release=None):
    """Build a complete .cmx.json dict for a packed .cmx archive."""
    h = hashlib.sha256()
    with open(cmx_path, "rb") as f:
        while chunk := f.read(MiB):
            h.update(chunk)
    size = os.path.getsize(cmx_path)

    out = dict(manifest_obj)
    if release is not None:
        if not _whole(release) or int(release) < 1:
            raise ValueError("release must be a positive integer")
        out["release"] = int(release)
    out["cart"] = {
        "url": cart_url or urllib.parse.quote(os.path.basename(cmx_path), safe="-._~"),
        "sha256": h.hexdigest(),
        "size": size,
    }
    return out

