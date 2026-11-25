"""A cart's manifest.json and its program, as the runner and the validator
read them (docs/MILESTONE_021.md, "The cart").

  {"couchmix": 1, "name": ..., "version": ..., "creator": ..., "description": ...,
   "cover": "cover.png", "players": 2,
   "exec": ["bin/game", "--fullscreen"], "env": {"GAME_DATA": "/app/assets"},
   "runtime": "couchmix-1", "save": {"max_bytes": 67108864},
   "native_scale": false,             (true: the game sees a 4K TV as it is, not as 1920x1080)
   "net": {"endpoints": [...]}}       (net: exact public-internet destinations)

The library's validator checks a cart against these at install, from the
zip; the supervisor checks them again at each launch, from the tree, since
a dev cart is copied by hand. Standard library only.
"""

import json
import os
import stat
import struct

from runner import network_policy

FORMAT = 1
RUNTIME = "couchmix-1"
RUNTIMES_DIR = "/usr/lib/couchmix/runtimes"
MiB = 1 << 20
SAVE_DEFAULT = 64 * MiB
SAVE_CAP = 256 * MiB
SAVE_FILES_CAP = 10000
MAX_ARGS = 32
MAX_ENV = 32
MAX_ARG_LEN = 4096
MANIFEST_MAX = 64 * 1024

# Console-owned built-in runtime adapters (docs/MILESTONE_022.md).
# An untrusted cartridge declaring one of these runtimes can only supply
# data under payload/ — never native executables, host paths, custom flags,
# custom environment variables, or outbound network endpoints.
WEB_KEYMAP_PRESETS = frozenset(("none", "arrows-zx", "arrows-space", "wasd-space", "wasd-jk"))

RUNTIME_ADAPTERS = {
    "couchmix-libretro": {
        "binary": "couchmix-libretro",
        "adapters": {
            "libretro-gb": {
                "core": "sameboy_libretro.so",
                "fallback_cores": ("gambatte_libretro.so", "mgba_libretro.so"),
                "extensions": (".gb",),
                "label": "GB",
            },
            "libretro-gbc": {
                "core": "sameboy_libretro.so",
                "fallback_cores": ("gambatte_libretro.so", "mgba_libretro.so"),
                "extensions": (".gbc",),
                "label": "GBC",
            },
            "libretro-gba": {
                "core": "mgba_libretro.so",
                "fallback_cores": (),
                "extensions": (".gba",),
                "label": "GBA",
            },
            "libretro-nes": {
                "core": "nestopia_libretro.so",
                "fallback_cores": (),
                "extensions": (".nes",),
                "label": "NES",
            },
            "libretro-snes": {
                "core": "bsnes_mercury_performance_libretro.so",
                "fallback_cores": ("bsnes_mercury_balanced_libretro.so",),
                "extensions": (".sfc", ".smc"),
                "label": "SNES",
            },
            "libretro-genesis": {
                "core": "blastem_libretro.so",
                "fallback_cores": ("clownmdemu_libretro.so",),
                "extensions": (".md", ".gen", ".bin", ".smd"),
                "label": "Genesis",
            },
            "libretro-arcade": {
                "core": "mame_libretro.so",
                "fallback_cores": (),
                "extensions": (".zip", ".fba"),
                "label": "Arcade",
            },
            "libretro-ps1": {
                "core": "pcsx_rearmed_libretro.so",
                "fallback_cores": ("swanstation_libretro.so",),
                "extensions": (".chd", ".cue", ".pbp", ".m3u", ".iso"),
                "label": "PS1",
                "hw_render": True,
                "max_payload_bytes": 2048 * MiB,
                "default_save_bytes": 32 * MiB,
            },
            "libretro-n64": {
                "core": "mupen64plus_next_libretro.so",
                "fallback_cores": ("parallel_n64_libretro.so",),
                "extensions": (".z64", ".n64", ".v64"),
                "label": "N64",
                "hw_render": True,
                "max_payload_bytes": 256 * MiB,
                "default_save_bytes": 32 * MiB,
            },
            "libretro-dreamcast": {
                "core": "flycast_libretro.so",
                "fallback_cores": (),
                "extensions": (".chd", ".cdi", ".gdi", ".cue", ".m3u"),
                "label": "Dreamcast",
                "hw_render": True,
                "max_payload_bytes": 2048 * MiB,
                "default_save_bytes": 64 * MiB,
            },
            "libretro-scummvm": {
                "core": "scummvm_libretro.so",
                "fallback_cores": (),
                "extensions": (".scummvm",),
                "label": "ScummVM",
                "max_payload_bytes": 4096 * MiB,
                "default_save_bytes": 64 * MiB,
            },
            "libretro-dosbox": {
                "core": "dosbox_pure_libretro.so",
                "fallback_cores": (),
                "extensions": (".dosz", ".zip", ".conf"),
                "label": "DOS",
                "max_payload_bytes": 2048 * MiB,
                "default_save_bytes": 64 * MiB,
            },
        },
        "max_payload_bytes": 128 * MiB,
        "default_save_bytes": 16 * MiB,
        "env": {},
    },
    "couchmix-tic80": {
        "binary": "couchmix-tic80",
        "adapters": {
            "tic80": {
                "extensions": (".tic",),
                "label": "TIC-80",
            },
        },
        "max_payload_bytes": 64 * MiB,
        "default_save_bytes": 16 * MiB,
        "env": {},
    },
    "couchmix-love": {
        "binary": "couchmix-love",
        "adapters": {
            "love": {
                "extensions": (".love",),
                "label": "LÖVE",
            },
        },
        "max_payload_bytes": 512 * MiB,
        "default_save_bytes": 64 * MiB,
        "env": {"XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"},
    },
    "couchmix-web": {
        "binary": "couchmix-web",
        "adapters": {
            "web-html5": {
                "extensions": (".html",),
                "label": "HTML5",
            },
        },
        "max_payload_bytes": 512 * MiB,
        "default_save_bytes": 64 * MiB,
        "env": {"XDG_DATA_HOME": "/save/webdata", "XDG_CONFIG_HOME": "/save/webdata"},
    },
    "couchmix-godot": {
        "binary": "couchmix-godot",
        "adapters": {
            "godot-4": {
                "extensions": (".pck",),
                "label": "Godot 4",
            },
        },
        "max_payload_bytes": 1024 * MiB,
        "default_save_bytes": 64 * MiB,
        "env": {"HOME": "/save", "XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"},
    },
    "couchmix-ruffle": {
        "binary": "couchmix-ruffle",
        "adapters": {
            "ruffle-swf": {
                "extensions": (".swf",),
                "label": "Flash",
            },
        },
        "max_payload_bytes": 256 * MiB,
        "default_save_bytes": 64 * MiB,
        "env": {"XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"},
    },
    "couchmix-portmaster": {
        "binary": "couchmix-portmaster",
        "adapters": {
            "portmaster": {
                "extensions": (".sh", ".json"),
                "label": "PortMaster",
            },
        },
        "max_payload_bytes": 2048 * MiB,
        "default_save_bytes": 128 * MiB,
        "env": {"XDG_DATA_HOME": "/save", "XDG_CONFIG_HOME": "/save"},
        "console_only": True,
    },
    "couchmix-chiaki": {
        "binary": "couchmix-chiaki",
        "adapters": {
            "chiaki-ps": {
                "extensions": (".json",),
                "label": "PS Remote",
            },
        },
        "max_payload_bytes": 1 * MiB,
        "default_save_bytes": 0,
        "network_mode": "lan_stream",
        "env": {"QT_QPA_PLATFORM": "wayland", "SDL_VIDEODRIVER": "wayland"},
        "console_only": True,
    },
    "couchmix-cloud": {
        "binary": "couchmix-cloud",
        "adapters": {
            "cloud-xcloud": {
                "extensions": (".json",),
                "label": "xCloud",
            },
            "cloud-gfn": {
                "extensions": (".json",),
                "label": "GeForce NOW",
            },
        },
        "max_payload_bytes": 1 * MiB,
        "default_save_bytes": 0,
        "network_mode": "public-internet",
        "env": {
            "HOME": "/run/cloud-profile",
            "XDG_DATA_HOME": "/run/cloud-profile",
            "XDG_CONFIG_HOME": "/run/cloud-profile",
        },
        "console_only": True,
    },
    "couchmix-moonlight": {
        "binary": "couchmix-moonlight",
        "adapters": {
            "moonlight": {
                "extensions": (".json",),
                "label": "Stream",
            },
        },
        "max_payload_bytes": 16 * 1024,
        "default_save_bytes": 0,
        "env": {},
        "console_only": True,
    },
}

INTERNAL_RUNTIMES = frozenset((
    "couchmix-moonlight",
    "couchmix-portmaster",
    "couchmix-chiaki",
    "couchmix-cloud",
))
ALL_RUNTIMES = frozenset((RUNTIME, *RUNTIME_ADAPTERS.keys()))
CART_RUNTIMES = frozenset(r for r in ALL_RUNTIMES if r not in INTERNAL_RUNTIMES)


def adapter_spec(runtime, adapter):
    """Return (runtime_spec, adapter_spec) or (None, None)."""
    rt = RUNTIME_ADAPTERS.get(runtime)
    if not rt:
        return None, None
    ad = rt["adapters"].get(adapter)
    return (rt, ad) if ad else (rt, None)


def max_payload_bytes(runtime, adapter=None):
    """Return the per-adapter payload cap if configured, else the runtime cap."""
    rt, ad = adapter_spec(runtime, adapter)
    if not rt:
        return None
    if ad and "max_payload_bytes" in ad:
        return ad["max_payload_bytes"]
    return rt["max_payload_bytes"]


def adapter_label(runtime, adapter=None):
    """Short TV-readable runtime badge label."""
    if runtime == RUNTIME:
        return "Cartridge"
    _, ad = adapter_spec(runtime, adapter)
    if ad and ad.get("label"):
        return ad["label"]
    return {
        "couchmix-libretro": "Homebrew",
        "couchmix-tic80": "TIC-80",
        "couchmix-love": "LÖVE",
        "couchmix-web": "HTML5",
        "couchmix-godot": "Godot",
        "couchmix-ruffle": "Flash",
        "couchmix-portmaster": "PortMaster",
        "couchmix-chiaki": "PS Remote",
        "couchmix-cloud": "Cloud",
        "couchmix-moonlight": "Stream",
    }.get(runtime, "Game")


def detect_godot_pck_version(data):
    """Parse a Godot GDPC pack header and return (adapter, (major, minor, patch))
    or (None, None) if not a supported Godot 4 PCK header.
    Godot 3 is unsupported because the console jail is Wayland-only."""
    if not isinstance(data, (bytes, bytearray, memoryview)) or len(data) < 20:
        return None, None
    if bytes(data[:4]) != b"GDPC":
        return None, None
    format_version, major, minor, patch = struct.unpack_from("<4I", data, 4)
    if format_version > 16:
        return None, None
    if major == 4:
        return "godot-4", (major, minor, patch)
    return None, None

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
    "COUCHMIX_LIVE_STREAM",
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

    def __init__(self, obj, *, allow_internal_runtime=False):
        fmt = obj.get("couchmix")
        if isinstance(fmt, bool) or not isinstance(fmt, (int, float)):
            raise Refused("manifest_damaged", "manifest.json has no \"couchmix\" format number")
        if fmt != FORMAT:
            raise Refused("format_unsupported", f"made for cart format {fmt}; this console plays format {FORMAT}")
        self.raw = obj
        try:
            self.endpoints = network_policy.canonical_endpoints(obj)
        except network_policy.PolicyError as error:
            raise Refused("manifest_damaged", str(error)) from None
        self.network_policy_hash = network_policy.policy_hash(self.endpoints)
        name = obj.get("name")
        self.name = name if isinstance(name, str) else None

        runtime = obj.get("runtime", RUNTIME)
        if not isinstance(runtime, str):
            raise Refused("manifest_damaged", "\"runtime\" isn't a string")
        if runtime != RUNTIME and runtime not in RUNTIME_ADAPTERS:
            raise Refused("runtime_unsupported", f"built for runtime {runtime[:64]}; this console has {RUNTIME}")
        rt_entry = RUNTIME_ADAPTERS.get(runtime)
        if rt_entry and (rt_entry.get("console_only") or runtime in INTERNAL_RUNTIMES) and not allow_internal_runtime:
            raise Refused("runtime_unsupported",
                          f"runtime {runtime[:64]} is reserved for console-managed runtimes")
        self.runtime = runtime
        self.is_builtin_runtime = runtime in RUNTIME_ADAPTERS
        self.network_mode = "offline"
        self.hw_render = False
        self.is_internal_runtime = runtime in INTERNAL_RUNTIMES
        self.adapter = None
        self.payload = None
        self.keymap = None

        if self.is_builtin_runtime:
            rt_spec = RUNTIME_ADAPTERS[runtime]
            self.network_mode = rt_spec.get("network_mode", "offline")
            if "exec" in obj:
                raise Refused("bad_exec", f"built-in runtime {runtime} may not specify \"exec\"")
            if "env" in obj and obj["env"] != {}:
                raise Refused("bad_env", f"built-in runtime {runtime} may not set \"env\"")
            if self.endpoints and self.network_mode == "offline":
                raise Refused("manifest_damaged", f"built-in runtime {runtime} cartridges are offline only")
            adapter = obj.get("adapter")
            if not isinstance(adapter, str) or adapter not in rt_spec["adapters"]:
                raise Refused("runtime_unsupported",
                              f"adapter {str(adapter)[:64]!r} isn't supported by runtime {runtime}")
            ad_spec = rt_spec["adapters"][adapter]
            self.hw_render = bool(ad_spec.get("hw_render", False))
            payload = obj.get("payload")
            if not isinstance(payload, str) or not path_inside(payload) or not payload.startswith("payload/"):
                raise Refused("bad_exec", f"\"payload\" {str(payload)[:200]!r} must be a path under payload/")
            low = payload.lower()
            if not any(low.endswith(ext) for ext in ad_spec["extensions"]):
                raise Refused("bad_exec",
                              f"payload {payload[:200]!r} doesn't match allowed extensions {ad_spec['extensions']}")
            if adapter == "web-html5" and os.path.basename(low) != "index.html":
                raise Refused("bad_exec", "web-html5 payload must point to an index.html file")
            keymap = obj.get("keymap")
            if keymap is not None:
                if (runtime not in ("couchmix-web", "couchmix-ruffle")
                        or not isinstance(keymap, str)
                        or keymap not in WEB_KEYMAP_PRESETS):
                    raise Refused("manifest_damaged", f"\"keymap\" {str(keymap)[:64]!r} isn't a supported preset")
                self.keymap = keymap
            self.adapter = adapter
            self.payload = payload
            self.exec = [payload]
            self.env = {}
        else:
            exe = obj.get("exec")
            if not isinstance(exe, list) or not exe:
                raise Refused("bad_exec", "\"exec\" isn't a list with the program first")
            if len(exe) > MAX_ARGS:
                raise Refused("bad_exec", f"\"exec\" has more than {MAX_ARGS} items")
            for a in exe:
                if not isinstance(a, str) or len(a.encode()) > MAX_ARG_LEN or "\0" in a:
                    raise Refused("bad_exec", f"\"exec\" has an item that isn't a string of at most {MAX_ARG_LEN} bytes")
            if any(a == "--script-budget-profile" or a.startswith("--script-budget-profile=") for a in exe):
                raise Refused("bad_exec", "\"exec\" may not select a developer script budget profile")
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
        if self.is_builtin_runtime:
            rt_spec = RUNTIME_ADAPTERS[runtime]
            ad_spec = rt_spec["adapters"][self.adapter]
            default_save = ad_spec.get("default_save_bytes", rt_spec["default_save_bytes"])
        else:
            default_save = SAVE_DEFAULT
        mb = save.get("max_bytes", default_save)
        if not _whole(mb) or mb < 0:
            raise Refused("manifest_damaged", "\"save\".\"max_bytes\" isn't a whole number of bytes")
        if mb > SAVE_CAP:
            raise Refused("save_too_large",
                          f"wants {mb / MiB:.0f} MiB of saves; this console allows {SAVE_CAP // MiB} MiB")
        self.save_max = int(mb)

        players = obj.get("players", 1)
        self.players = int(players) if _whole(players) and 1 <= players <= 8 else 1

        # A 4K TV is a 1920x1080 screen to a game: the shim hides its
        # scale (COUCHMIX_HIDE_SCALE, jail.py). With this, nothing is
        # hidden, and a game that draws at its window's size in pixels
        # draws at the TV's.
        native = obj.get("native_scale", False)
        if not isinstance(native, bool):
            raise Refused("manifest_damaged", "\"native_scale\" isn't true or false")
        self.native_scale = native

    def host_exec(self, runtimes_dir=RUNTIMES_DIR):
        """Return the fixed console-owned argv inside the jail for a built-in runtime."""
        if not self.is_builtin_runtime:
            return ["/app/" + self.exec[0], *self.exec[1:]]
        rt_spec = RUNTIME_ADAPTERS[self.runtime]
        binary = os.path.join(runtimes_dir, rt_spec["binary"])
        app_payload = "/app/" + self.payload
        if self.runtime in ("couchmix-libretro", "couchmix-godot", "couchmix-cloud"):
            return [binary, "--adapter", self.adapter, app_payload]
        if self.runtime == "couchmix-web":
            cmd = [binary, "--root", "/app/payload", "--entry", app_payload]
            if self.keymap and self.keymap != "none":
                cmd += ["--keymap", self.keymap]
            return cmd
        if self.runtime == "couchmix-ruffle":
            return [binary, "--keymap", self.keymap or "none", app_payload]
        return [binary, app_payload]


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


def check_tree(root, *, allow_internal_runtime=False, runtimes_dir=None, check_program=True):
    """Validate an unpacked cart tree's manifest.json (and optionally its
    program/payload). Internal console-only runtimes such as couchmix-moonlight
    are refused unless allow_internal_runtime=True is passed explicitly."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        tfd = os.open(root, flags | getattr(os, "O_DIRECTORY", 0))
    except OSError as e:
        raise Refused("bad_tree", f"can't open cart directory ({e.strerror})") from None
    try:
        try:
            mfd = os.open("manifest.json", flags, dir_fd=tfd)
        except OSError as e:
            raise Refused("manifest_damaged", f"can't read manifest.json ({e.strerror})") from None
    finally:
        os.close(tfd)
    try:
        st = os.fstat(mfd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused("manifest_damaged", "manifest.json isn't a regular file")
        if st.st_size > MANIFEST_MAX:
            raise Refused("manifest_damaged", f"manifest.json is over {MANIFEST_MAX >> 10} KiB")
        raw = os.pread(mfd, MANIFEST_MAX + 1, 0)
    finally:
        os.close(mfd)
    man = Manifest(loads(raw), allow_internal_runtime=allow_internal_runtime)
    if check_program:
        from runner import jail
        jail.check_program(root, man, runtimes_dir=runtimes_dir)
    return man
