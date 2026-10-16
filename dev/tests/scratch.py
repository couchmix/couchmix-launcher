"""A scratch game project for couchmix-dev's tests, and how to read its
screen.

The game fills the screen with the color in src/game.cfg, on a 64x36 grid
scaled up, and draws its save's frame counter along the top in binary: 16
cells, white for 1, black for 0. So one frame over VNC says which build is
on screen and whether the save came with it. It logs "scratch: color
rrggbb" as it starts, and writes its save, $HOME/counter (a magic number,
then the counter), as it quits.

Its build is build.py, run in Docker (in the dev image, which has gcc and
SDL2's headers, as the sim image does), so the Mac needs no toolchain: it
compiles the game, an SDL2 program in C, into the tree out/scratch with its
manifest.json beside it, the same bytes for the same source, and
couchmix-dev packs the tree. A color that isn't six hex digits fails the
build. "build.py --needs-missing" builds out/missing instead: the same game
linked against a library the cart doesn't ship and the console doesn't have.
"""

import json
import os

W, H = 64, 36
BITS = 16
WHITE, BLACK = (255, 255, 255), (0, 0, 0)
MAGIC = 0x5C7A7C40
SAVE_FILE = "counter"  # in the game's saves directory

GAME_C = r"""
#include <SDL.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define W 64
#define H 36
#define BITS 16
#define MAGIC 0x5C7A7C40u

static char path[4096], part[4200];
static uint32_t counter;

static void load(void) {
    uint32_t v[2];
    FILE *f = fopen(path, "rb");
    if (!f)
        return;
    if (fread(v, 4, 2, f) == 2 && v[0] == MAGIC)
        counter = v[1];
    fclose(f);
}

static void save(void) {
    uint32_t v[2] = {MAGIC, counter};
    FILE *f = fopen(part, "wb");
    if (!f)
        return;
    int ok = fwrite(v, 4, 2, f) == 2;
    if (fclose(f) == 0 && ok)
        rename(part, path);
}

int main(void) {
    const char *home = getenv("HOME");
    snprintf(path, sizeof path, "%s/counter", home ? home : ".");
    snprintf(part, sizeof part, "%s.part", path);
    fprintf(stderr, "scratch: color %06x\n", COLOR);
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        fprintf(stderr, "scratch: %s\n", SDL_GetError());
        return 1;
    }
    SDL_Window *win = SDL_CreateWindow("Scratch", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED,
                                       W * 20, H * 20, SDL_WINDOW_FULLSCREEN_DESKTOP);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, 0) : NULL;
    if (!r) {
        fprintf(stderr, "scratch: %s\n", SDL_GetError());
        return 1;
    }
    SDL_RenderSetLogicalSize(r, W, H);
    load();
    for (;;) {
        SDL_Event e;
        /* A SIGTERM comes as SDL_QUIT: save, then go. */
        while (SDL_PollEvent(&e))
            if (e.type == SDL_QUIT) {
                save();
                SDL_Quit();
                return 0;
            }
        counter++;
        SDL_SetRenderDrawColor(r, COLOR >> 16, (COLOR >> 8) & 255, COLOR & 255, 255);
        SDL_RenderClear(r);
        /* The counter: 3x4 cells from (8, 2), the high bit first. */
        for (int b = 0; b < BITS; b++) {
            int on = counter >> (BITS - 1 - b) & 1;
            SDL_SetRenderDrawColor(r, on ? 255 : 0, on ? 255 : 0, on ? 255 : 0, 255);
            SDL_Rect cell = {8 + 3 * b, 2, 3, 4};
            SDL_RenderFillRect(r, &cell);
        }
        SDL_RenderPresent(r);
        SDL_Delay(15);
    }
}
"""

BUILD_PY = r'''
"""Builds the tree out/scratch from src/game.cfg (dev/tests/scratch.py)."""
import json, os, re, subprocess, sys

GAME_C = %r

missing = "--needs-missing" in sys.argv[1:]
cfg = open("src/game.cfg").read()
m = re.search(r"^color\s*=\s*(\S*)", cfg, re.M)
if not m or not re.fullmatch(r"[0-9a-fA-F]{6}", m.group(1)):
    print("src/game.cfg: color must be six hex digits (rrggbb), not %%r" %% (m.group(1) if m else None),
          file=sys.stderr)
    sys.exit(1)
hexcolor = m.group(1).lower()
tree = "out/missing" if missing else "out/scratch"
libs = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True, text=True,
                      check=True).stdout.split()
if missing:
    # A library the game links and the cart doesn't ship.
    subprocess.run(["gcc", "-shared", "-fPIC", "-x", "c", "-", "-o", "/tmp/libscratchgone.so"],
                   input="int scratch_gone(void) { return 1; }\n", text=True, check=True)
    libs += ["-L/tmp", "-Wl,--no-as-needed", "-lscratchgone"]
os.makedirs(tree + "/bin", exist_ok=True)
# Built beside the tree and moved in: a failed build leaves the tree as it was.
subprocess.run(["gcc", "-O2", "-DCOLOR=0x" + hexcolor, "-x", "c", "-", "-x", "none", "-o", "out/game.part"]
               + libs, input=GAME_C, text=True, check=True)
os.replace("out/game.part", tree + "/bin/game")
manifest = {"couchmix": 1, "name": "Scratch", "version": "1.0", "exec": ["bin/game"], "runtime": "couchmix-1"}
with open(tree + "/manifest.json", "w") as f:
    json.dump(manifest, f, indent=2)
    f.write("\n")
print("%%s: color %%s, %%d bytes of program" %% (tree, hexcolor, os.path.getsize(tree + "/bin/game")))
''' % GAME_C


def build_command(image, *args):
    """The project's build: build.py in the dev image, on this directory."""
    return " ".join([f'docker run --rm --network none -v "$PWD":/w -w /w --entrypoint python3 {image} build.py',
                     *args])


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
    """The middle of the game's cell (x, y) in a full-screen frame."""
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


def read_save(data):
    """The counter in the game's save file, or None if it isn't one."""
    if data is None or len(data) != 8:
        return None
    magic, n = int.from_bytes(data[:4], "little"), int.from_bytes(data[4:], "little")
    return n if magic == MAGIC else None


def config(d):
    with open(os.path.join(d, "couchmix-dev.json")) as f:
        return json.load(f)
