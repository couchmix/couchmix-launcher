"""Which Godot renderer a game gets on this console (docs/AI_FIRST_ARCHITECTURE.md
3.1, numbers in console/bench/ROCK5C_BENCHMARK.md).

The jail decides, outside the game: the jail has no /proc/device-tree (it's
/sys/firmware), and a cart mustn't be able to pick past the policy.
couchmix-godot gets the answer as --renderer <preset> and turns it into
Godot's --rendering-method / --rendering-driver.

    preset, why = renderer.decide(man.renderer, environ)

The presets, lightest first:
  compatibility  gl_compatibility over GLES 3.x (opengl3_es). Runs on every
                 board (Mesa's v3d and panfrost cap desktop GL at 3.1, so
                 Godot's opengl3 would fail its EGL context and fall back to
                 GLES anyway). ~160-190 MiB.
  mobile         Godot's Mobile renderer over Vulkan. ~240-340 MiB.
  forward_plus   Clustered Forward+ over Vulkan. 537 MiB peak before assets.

The policy:
  - a board whose Vulkan driver qualified (Rockchip RK3588/RK3588S: the ROCK
    5C's Mali-G610 on panvk) defaults to mobile; the Raspberry Pi 5 (v3dv
    stalled >180 s compiling the mobile PBR scene), GPU-less siblings (RK3582)
    and unknown boards get compatibility;
  - under MOBILE_MIN_MEM of RAM, compatibility whatever the board;
  - forward_plus only when a cart asks for it, on a Vulkan board with
    FORWARD_PLUS_MIN_MEM (a 4 GB board; never on a 2 GB one);
  - a cart's manifest "renderer" is a request: it gets what it asks for or
    the heaviest preset the board allows below that, so asking for
    compatibility always works and asking for more never fails;
  - COUCHMIX_RENDERER (the supervisor's environment, for bring-up,
    benchmarks and tests) names the preset outright, cart and board aside.
"""

import os

COMPATIBILITY = "compatibility"
MOBILE = "mobile"
FORWARD_PLUS = "forward_plus"
PRESETS = (COMPATIBILITY, MOBILE, FORWARD_PLUS)  # lightest first
# What a manifest may say for each: Godot's own name for the GL renderer too.
ALIASES = {COMPATIBILITY: COMPATIBILITY, "gl_compatibility": COMPATIBILITY,
           MOBILE: MOBILE, FORWARD_PLUS: FORWARD_PLUS}
# Godot's --rendering-method and --rendering-driver for each (as
# couchmix_godot.c's table, and carts/godot/build.py's).
GODOT_FLAGS = {
    COMPATIBILITY: ("gl_compatibility", "opengl3_es"),
    MOBILE: ("mobile", "vulkan"),
    FORWARD_PLUS: ("forward_plus", "vulkan"),
}

ENV = "COUCHMIX_RENDERER"
DT_COMPATIBLE = "/proc/device-tree/compatible"
DT_MODEL = "/proc/device-tree/model"
RELEASE = "/etc/couchmix-release"
MEMINFO = "/proc/meminfo"

MiB = 1 << 20
GiB = 1 << 30
# MemTotal, which is under the label: a 2 GB ROCK 5C reports 1,967 MiB and
# a 4 GB board ~3,788 MiB.
MOBILE_MIN_MEM = 1536 * MiB
FORWARD_PLUS_MIN_MEM = 3 * GiB

# SoCs by device-tree compatible entry: (board kind, Vulkan is its default).
SOCS = {
    "rockchip,rk3588": ("rk3588", True),
    "rockchip,rk3588s": ("rk3588", True),
    # The ROCK 5C Lite's RK3582 usually has its Mali fused off.
    "rockchip,rk3582": ("rk3582", False),
    "brcm,bcm2712": ("bcm2712", False),
}
# /etc/couchmix-release's BOARD=, when there's no device tree to read.
RELEASE_BOARDS = {"rock5c": ("rk3588", True), "pi5": ("bcm2712", False)}


class Board:
    """What the policy needs to know about the board."""

    def __init__(self, kind="unknown", vulkan=False, model=""):
        self.kind, self.vulkan, self.model = kind, vulkan, model

    def __repr__(self):
        return f"Board({self.kind!r}, vulkan={self.vulkan}, model={self.model!r})"


def _read(path, limit=4096):
    try:
        with open(path, "rb") as f:
            return f.read(limit)
    except OSError:
        return None


def detect_board(compatible=DT_COMPATIBLE, model=DT_MODEL, release=RELEASE):
    """The board, from the device tree's compatible list (NUL-separated,
    most specific first; the SoC entry decides), else its BOARD= in
    /etc/couchmix-release, else unknown."""
    raw_model = _read(model, 256)
    name = raw_model.split(b"\0")[0].decode("utf-8", "replace").strip() if raw_model else ""
    raw = _read(compatible)
    if raw:
        for entry in raw.decode("utf-8", "replace").lower().split("\0"):
            if entry.strip() in SOCS:
                kind, vulkan = SOCS[entry.strip()]
                return Board(kind, vulkan, name)
        return Board("unknown", False, name)
    text = _read(release)
    if text:
        for line in text.decode("utf-8", "replace").splitlines():
            if line.startswith("BOARD="):
                b = line.partition("=")[2].strip().strip("\"'")
                if b in RELEASE_BOARDS:
                    kind, vulkan = RELEASE_BOARDS[b]
                    return Board(kind, vulkan, name or b)
    return Board("unknown", False, name)


def mem_total(meminfo=MEMINFO):
    """MemTotal in bytes, or None."""
    text = _read(meminfo, 8192)
    if not text:
        return None
    for line in text.decode("ascii", "replace").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            try:
                return int(parts[1]) * (1024 if parts[2:3] == ["kB"] else 1)
            except (IndexError, ValueError):
                return None
    return None


def normalize(value):
    """A manifest's or the environment's renderer as a preset, or None."""
    if isinstance(value, str):
        return ALIASES.get(value.strip().lower())
    return None


def ceiling(board, mem):
    """The heaviest preset this board may run."""
    if not board.vulkan or (mem is not None and mem < MOBILE_MIN_MEM):
        return COMPATIBILITY
    if mem is not None and mem >= FORWARD_PLUS_MIN_MEM:
        return FORWARD_PLUS
    return MOBILE


def choose(board, mem, requested=None, override=None):
    """(preset, why) for a cart asking for requested (a preset or None) on
    board with mem bytes of RAM (None: unknown, which rules out
    forward_plus). override, a preset, wins outright."""
    forced = normalize(override)
    if forced:
        return forced, f"{ENV}={forced}"
    top = ceiling(board, mem)
    rank = PRESETS.index
    ram = f"{mem // MiB} MiB" if mem is not None else "unknown"
    where = f"{board.kind} board ({ram} RAM)"
    want = normalize(requested)
    if want is None:
        return min(top, MOBILE, key=rank), f"the default for this {where}"
    if rank(want) <= rank(top):
        return want, "the cart's request"
    return top, f"the cart asked for {want}; this {where} allows {top}"


def decide(requested=None, environ=None, *, compatible=DT_COMPATIBLE, model=DT_MODEL,
           release=RELEASE, meminfo=MEMINFO):
    """(preset, why) on this console, as choose()."""
    env = os.environ if environ is None else environ
    override = normalize(env.get(ENV))
    if override:
        return choose(Board(), None, requested, override)
    return choose(detect_board(compatible, model, release), mem_total(meminfo), requested)


def godot_args(preset):
    """Godot's flags for preset, as couchmix-godot passes them."""
    method, driver = GODOT_FLAGS[preset]
    return ["--rendering-method", method, "--rendering-driver", driver]
