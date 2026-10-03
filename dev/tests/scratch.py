"""A scratch game project for couchmix-dev's tests, and how to read its
screen.

The game fills its 64x36 screen with the color in src/game.cfg and draws
its save's frame counter along the top in binary: 16 cells, white for 1,
black for 0. So one frame over VNC says which build is on screen and
whether the save came with it. It logs "scratch: color rrggbb" at init.

Its build is build.py, run in Docker (in the dev image, which has
python3), so the Mac needs no toolchain: it writes the wasm module byte
by byte and packs out/scratch.wasc, the same bytes for the same source.
A color that isn't six hex digits fails the build.
"""

import json
import os

W, H = 64, 36
BITS = 16
WHITE, BLACK = (255, 255, 255), (0, 0, 0)

BUILD_PY = r'''
"""Packs out/scratch.wasc from src/game.cfg."""
import json, os, re, sys, zipfile

W, H, BITS = 64, 36, 16
INFO, SAVE, TEXT, FB = 1024, 1100, 1200, 4096
MAGIC = 0x5C7A7C40
WHITE, BLACK = 0xFFFFFFFF, 0xFF000000


def leb(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | 0x80 if n else b)
        if not n:
            return bytes(out)


def sleb(n):
    n = n - (1 << 32) if n >= 1 << 31 else n
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        if (n == 0 and not b & 0x40) or (n == -1 and b & 0x40):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def vec(items):
    return leb(len(items)) + b"".join(items)


def sec(sid, payload):
    return bytes([sid]) + leb(len(payload)) + payload


def name(s):
    return leb(len(s)) + s.encode()


def body(code, locals_=b"\x00"):
    return leb(len(locals_) + len(code) + 1) + locals_ + code + b"\x0b"


def i32(n):
    return b"\x41" + sleb(n)


def get(i):
    return bytes([0x20, i])


def put(i):
    return bytes([0x21, i])


LOAD, STORE = b"\x28\x02\x00", b"\x36\x02\x00"
NE, LT_U, GE_U = b"\x47", b"\x49", b"\x4f"
ADD, SUB, DIV_U, REM_U, AND, SHL, SHR_U = b"\x6a", b"\x6b", b"\x6e", b"\x70", b"\x71", b"\x74", b"\x76"
IF, IF_I32, ELSE, END, LOOP = b"\x04\x40", b"\x04\x7f", b"\x05", b"\x0b", b"\x03\x40"

cfg = open("src/game.cfg").read()
m = re.search(r"^color\s*=\s*(\S*)", cfg, re.M)
if not m or not re.fullmatch(r"[0-9a-fA-F]{6}", m.group(1)):
    print("src/game.cfg: color must be six hex digits (rrggbb), not %r" % (m.group(1) if m else None),
          file=sys.stderr)
    sys.exit(1)
hexcolor = m.group(1).lower()
color = 0xFF000000 | int(hexcolor, 16)
text = ("scratch: color %s" % hexcolor).encode()

# Locals: 0 the pixel, 1 x, 2 y, 3 its color.
render = (
    # A save that isn't ours (or none) starts the counter at zero.
    i32(SAVE) + LOAD + i32(MAGIC) + NE + IF
    + i32(SAVE) + i32(MAGIC) + STORE + i32(SAVE + 4) + i32(0) + STORE + END
    + i32(SAVE + 4) + i32(SAVE + 4) + LOAD + i32(1) + ADD + STORE
    + i32(0) + put(0) + LOOP
    + get(0) + i32(W) + REM_U + put(1) + get(0) + i32(W) + DIV_U + put(2)
    + i32(color) + put(3)
    # The counter: 3x4 cells from (8, 2), the high bit first.
    + get(2) + i32(2) + GE_U + get(2) + i32(6) + LT_U + AND
    + get(1) + i32(8) + GE_U + AND + get(1) + i32(8 + 3 * BITS) + LT_U + AND + IF
    + i32(SAVE + 4) + LOAD + i32(BITS - 1) + get(1) + i32(8) + SUB + i32(3) + DIV_U + SUB + SHR_U
    + i32(1) + AND + IF_I32 + i32(WHITE) + ELSE + i32(BLACK) + END + put(3)
    + END
    + get(0) + i32(2) + SHL + i32(FB) + ADD + get(3) + STORE
    + get(0) + i32(1) + ADD + b"\x22\x00" + i32(W * H) + LT_U + b"\x0d\x00"
    + END)
init = i32(TEXT) + i32(len(text)) + b"\x10\x00"  # wc_log(text)

# wc_info_t (ABI 3): version, width, height, fb, then audio (none), input
# (none), the save region and its size, and nothing else.
info = b"".join(n.to_bytes(4, "little") for n in (3, W, H, FB, 0, 0, 0, 0, SAVE, 8) + (0,) * 7)
module = (b"\0asm\x01\x00\x00\x00"
          + sec(1, vec([b"\x60\x00\x01\x7f", b"\x60\x00\x00", b"\x60\x02\x7f\x7f\x00"]))
          + sec(2, vec([name("env") + name("wc_log") + b"\x00\x02"]))
          + sec(3, vec([b"\x00", b"\x01", b"\x01"]))
          + sec(5, vec([b"\x00\x01"]))
          + sec(7, vec([name("memory") + b"\x02\x00", name("wc_get_info") + b"\x00\x01",
                        name("wc_init") + b"\x00\x02", name("wc_render") + b"\x00\x03"]))
          + sec(10, vec([body(i32(INFO)), body(init), body(render, b"\x01\x04\x7f")]))
          + sec(11, vec([b"\x00" + i32(INFO) + END + leb(len(info)) + info,
                         b"\x00" + i32(TEXT) + END + leb(len(text)) + text])))

os.makedirs("out", exist_ok=True)
with zipfile.ZipFile("out/scratch.wasc.tmp", "w") as z:
    # Fixed times: the same source makes the same cart.
    for name_, data in (("manifest.json", json.dumps({"name": "Scratch", "version": "1.0", "abi": 3})),
                        ("cart.wasm", module)):
        z.writestr(zipfile.ZipInfo(name_, date_time=(2026, 1, 1, 0, 0, 0)), data)
os.replace("out/scratch.wasc.tmp", "out/scratch.wasc")
print("out/scratch.wasc: color %s, %d bytes of wasm" % (hexcolor, len(module)))
'''


def build_command(image):
    """The project's build: build.py in the dev image, on this directory."""
    return f'docker run --rm --network none -v "$PWD":/w -w /w --entrypoint python3 {image} build.py'


def make(d, color):
    """The project's sources, in d (couchmix-dev init writes the rest)."""
    os.makedirs(os.path.join(d, "src"), exist_ok=True)
    with open(os.path.join(d, "build.py"), "w") as f:
        f.write(BUILD_PY.lstrip())
    set_color(d, color)


def set_color(d, color):
    with open(os.path.join(d, "src", "game.cfg"), "w") as f:
        f.write(f"# The scratch game\ncolor = {color}\n")


def rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def cell(f, x, y):
    """The middle of the cart's pixel (x, y) in a full-screen frame."""
    return f.pixel(int((x + 0.5) * f.width / W), int((y + 0.5) * f.height / H))


def color_of(f):
    return cell(f, W // 2, H - 6)


def counter(f):
    """The save's counter as drawn, or None if this isn't the game."""
    n = 0
    for b in range(BITS):
        c = cell(f, 8 + 3 * b + 1, 3)
        if c not in (WHITE, BLACK):
            return None
        n = n << 1 | (c == WHITE)
    return n


def config(d):
    with open(os.path.join(d, "couchmix-dev.json")) as f:
        return json.load(f)
