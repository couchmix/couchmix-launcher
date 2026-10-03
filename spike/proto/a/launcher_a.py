#!/usr/bin/env python3
"""Couchmix launcher, slice A (milestone 004): pygame, tuned.

The milestone's shared slice: a library of twelve games with 512 px covers
and an always-on attract animation, a 150 ms eased focus move with scale
and glow, a game page with about 300 words, the URL keyboard, the Home menu
over a paused game with a full-screen dim that fades in, and toasts.

Two ways to draw, chosen by --renderer (gfx.py has the details):
  sw   (A)  pygame Surfaces composited in software, presented with
            pygame.display.update(dirty rects), vsynced by SDL_RENDER_VSYNC=1.
  gpu  (A2) pygame._sdl2.video Window, Renderer and Textures. Its window
            has an alpha channel, so Home dims the paused game itself.
Only the display and font modules are initialized: no mixer (whose stream
was most of the stand-in's idle CPU), no joystick.

Pads come from couchmix-input as positional presses; it sends Home to the
supervisor itself. Games, Home, Resume and Quit go through the supervisor
exactly as the stand-in launcher does. A keyboard works too (arrows, Enter,
Escape, F1 for Home, F2 for a test toast), for the sim.

While a game is starting or in front (supervisor state launching or
running) nothing is drawn or presented, after a single splash frame as the
game starts (see draw_splash). The loop sleeps until a socket or Wayland
has something for it: it waits on the Wayland display's fd and on a pipe
the socket threads write to, so a state change wakes it at once.

Logs to <results>/launcher.jsonl in the stand-in's format: launcher_start,
first_frame, state, painted (the first frame presented after each state
change, which the bench's home_resume reads; "launching" is the splash),
screen, focus_moved, toast, hidden (wakeups and presents after the splash
while a game was starting or in front: presents must be 0), and frames
every few seconds while animating (frame-time percentiles, dropped frames,
overall and per animation, the share of the screen uploaded, and the
caches' size).
"""

import argparse
import ctypes
import json
import math
import os
import queue
import random
import select
import socket
import sys
import threading
import time

T_EXEC = time.monotonic()
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "launcher"))  # osk.py, library_ui.py

# Before SDL initializes.
os.environ.setdefault("SDL_VIDEO_WAYLAND_WMCLASS", "couchmix-launcher")  # the Wayland app_id
os.environ.setdefault("SDL_VIDEO_X11_WMCLASS", "couchmix-launcher")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
os.environ.setdefault("SDL_RENDER_SCALE_QUALITY", "1")  # linear filtering when A2 scales a texture
# pygame imports numpy for surfarray whenever it's installed; nothing here
# uses it, and it costs memory.
sys.modules.setdefault("numpy", None)

import pygame  # noqa: E402

import catalog  # noqa: E402
import gfx  # noqa: E402
import library_ui as lib  # noqa: E402
import osk  # noqa: E402

BG = (16, 18, 26)
PANEL = (34, 38, 52)
PANEL_HI = (52, 58, 80)
FG = (238, 238, 244)
TEXT = (214, 217, 228)
DIM = (146, 152, 170)
ACCENT = (255, 196, 64)
WARN = (255, 120, 100)

FOCUS_S = 0.150  # the focus move
HERO_S = 0.150  # the hero crossfade, alongside it
DIM_S = 0.250  # Home's dim fade
DIM_ALPHA = 165
TOAST_IN_S, TOAST_HOLD_S, TOAST_OUT_S = 0.22, 3.5, 0.26
FRAMES_EVERY_S = 3.0
ADD_TIMEOUT_S = 10.0
HIDDEN = ("launching", "running")
COLS, ROWS = 6, 2
REPEATS = ("up", "down", "left", "right", "x", "lb", "rb")

REASONS = {
    "hang": "stopped responding", "launch_timeout": "took too long to start",
    "oom": "ran out of memory", "trap": "crashed", "crashed": "crashed",
    "load_failed": "could not be loaded", "force_quit": "was force quit",
    "quit_timeout": "did not quit in time and was stopped",
    "malformed": "is not a valid cartridge", "repeated_failures": "keeps failing, so it was blocked",
    "not_installed": "isn't installed", "unplayable": "can't be played on this console",
}


def ease(k):
    """Ease-out cubic on 0..1."""
    k = min(1.0, max(0.0, k))
    return 1 - (1 - k) ** 3


class Tween:
    """A value easing to a target over a duration."""

    def __init__(self, v=0.0, dur=FOCUS_S):
        self.a = self.b = v
        self.t0 = -1e9
        self.dur = dur

    def to(self, b, now):
        self.a = self.value(now)
        self.b = b
        self.t0 = now

    def value(self, now):
        return self.a + (self.b - self.a) * ease((now - self.t0) / self.dur)

    def active(self, now):
        return now - self.t0 < self.dur

    def settling(self, now):
        """Active, or just finished: its last frame may not be drawn yet."""
        return now - self.t0 < self.dur + 0.034


class RectTween:
    """A highlight moving from one rect to another."""

    def __init__(self):
        self.a = self.b = None
        self.t0 = -1e9

    def to(self, rect, now):
        rect = pygame.Rect(rect)
        if self.b is None:
            self.a = self.b = rect
            return
        if rect == self.b:
            return
        self.a = self.value(now)
        self.b = rect
        self.t0 = now

    def snap(self, rect):
        self.a = self.b = pygame.Rect(rect)
        self.t0 = -1e9

    def value(self, now):
        k = ease((now - self.t0) / FOCUS_S)
        a, b = self.a, self.b
        return pygame.Rect(round(a.x + (b.x - a.x) * k), round(a.y + (b.y - a.y) * k),
                           round(a.w + (b.w - a.w) * k), round(a.h + (b.h - a.h) * k))

    def active(self, now):
        return now - self.t0 < FOCUS_S

    def extent(self):
        return self.a.union(self.b)


class Waker:
    """A pipe the socket threads write to, so the main loop can sleep in
    select() on it and the Wayland fd together."""

    def __init__(self):
        self.r, self.w = os.pipe()
        os.set_blocking(self.r, False)
        os.set_blocking(self.w, False)

    def wake(self):
        try:
            os.write(self.w, b"x")
        except OSError:
            pass  # full: the loop is awake already

    def wait(self, fds, timeout):
        try:
            ready, _, _ = select.select([self.r] + fds, [], [], timeout)
        except InterruptedError:
            return []
        if self.r in ready:
            try:
                while os.read(self.r, 4096):
                    pass
            except BlockingIOError:
                pass
        return ready


class Client:
    """JSON lines over a Unix socket, reconnecting forever. Messages go to
    inbox, and each one wakes the main loop."""

    def __init__(self, path, inbox, waker):
        self.path = path
        self.inbox = inbox
        self.waker = waker
        self.sock = None
        self.lock = threading.Lock()
        threading.Thread(target=self.run, daemon=True).start()

    def put(self, msg):
        self.inbox.put(msg)
        self.waker.wake()

    def run(self):
        while True:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(self.path)
            except OSError:
                s.close()
                time.sleep(0.5)
                continue
            with self.lock:
                self.sock = s
            self.put({"event": "connected", "socket": True})
            buf = b""
            while True:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):
                        self.put(msg)
            with self.lock:
                self.sock = None
            self.put({"event": "disconnected", "socket": True})
            time.sleep(0.5)

    def send(self, **msg):
        msg.setdefault("t", time.monotonic())
        with self.lock:
            if not self.sock:
                return False
            try:
                self.sock.sendall((json.dumps(msg) + "\n").encode())
                return True
            except OSError:
                return False


# ── SDL and Wayland through ctypes, for what pygame doesn't expose ──

def _sdl():
    for name in ("libSDL2-2.0.so.0", "libSDL2.so"):
        try:
            return ctypes.CDLL(name)
        except OSError:
            pass
    return None


SDL = _sdl()


def wayland_fd(window_id):
    """The Wayland display's fd for this SDL window, or None (not Wayland)."""
    if not SDL:
        return None

    class Ver(ctypes.Structure):
        _fields_ = [("major", ctypes.c_uint8), ("minor", ctypes.c_uint8), ("patch", ctypes.c_uint8)]

    class Info(ctypes.Structure):  # SDL_SysWMinfo: version, subsystem, then the union
        _fields_ = [("version", Ver), ("subsystem", ctypes.c_int), ("display", ctypes.c_void_p),
                    ("rest", ctypes.c_uint8 * 64)]
    try:
        SDL.SDL_GetWindowFromID.restype = ctypes.c_void_p
        SDL.SDL_GetWindowFromID.argtypes = [ctypes.c_uint32]
        SDL.SDL_GetWindowWMInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Info)]
        win = SDL.SDL_GetWindowFromID(window_id)
        info = Info()
        SDL.SDL_GetVersion(ctypes.byref(info.version))
        if not win or not SDL.SDL_GetWindowWMInfo(win, ctypes.byref(info)) or info.subsystem != 6:
            return None  # 6: SDL_SYSWM_WAYLAND
        wl = ctypes.CDLL("libwayland-client.so.0")
        wl.wl_display_get_fd.argtypes = [ctypes.c_void_p]
        return wl.wl_display_get_fd(info.display)
    except (OSError, AttributeError):
        return None


def refresh_hz():
    if SDL:
        class Mode(ctypes.Structure):
            _fields_ = [("format", ctypes.c_uint32), ("w", ctypes.c_int), ("h", ctypes.c_int),
                        ("refresh_rate", ctypes.c_int), ("driverdata", ctypes.c_void_p)]
        m = Mode()
        try:
            if SDL.SDL_GetCurrentDisplayMode(0, ctypes.byref(m)) == 0 and m.refresh_rate > 0:
                return m.refresh_rate
        except AttributeError:
            pass
    return 60


def clipboard_text():
    if SDL:
        try:
            SDL.SDL_GetClipboardText.restype = ctypes.c_void_p
            SDL.SDL_free.argtypes = [ctypes.c_void_p]
            p = SDL.SDL_GetClipboardText()
            if p:
                try:
                    return ctypes.string_at(p).decode("utf-8", "replace")
                finally:
                    SDL.SDL_free(p)
        except (OSError, AttributeError):
            pass
    return ""


def safe(text, limit=300):
    text = str(text)[:limit]
    return text if text.isprintable() else "".join(c for c in text if c.isprintable())


def fit(font, text, width):
    text = safe(text)
    if font.size(text)[0] <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.size(text[:mid] + "…")[0] <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def wrap(font, text, width):
    lines, cur = [], ""
    for word in safe(text, 4000).split():
        t = f"{cur} {word}" if cur else word
        if cur and font.size(t)[0] > width:
            lines.append(cur)
            cur = word
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines


def pretty_cart(name):
    stem = name.rsplit(".", 1)[0]
    return " ".join(w[:1].upper() + w[1:] for w in stem.replace("_", " ").replace("-", " ").split()) or name


class Tile:
    """One square in the grid: a library game, a dev cart, or a sample."""

    def __init__(self, key, name, kind, cat, rec=None):
        self.key, self.name, self.kind, self.cat, self.rec = key, name, kind, cat, rec
        self.t = Tween()

    def meta(self):
        genre = catalog.ENTRIES[self.cat][2]
        if self.kind == "cart":
            return f"{genre}  ·  Dev cart {self.key[1]}"
        if self.kind == "sample":
            return f"{genre}  ·  Sample"
        state = (self.rec or {}).get("state")
        return f"{genre}  ·  {state.replace('_', ' ').capitalize()}" if state and state != "installed" else genre


class Fonts:
    def __init__(self, u):
        reg = gfx.font_path("DejaVuSans.ttf") or gfx.font_path("FreeSans.ttf")
        bold = gfx.font_path("DejaVuSans-Bold.ttf") or reg
        mono = gfx.font_path("DejaVuSansMono.ttf") or reg

        def f(path, px):
            return pygame.font.Font(path, max(10, round(px * u)))
        self.logo = f(bold, 44)
        self.hero = f(bold, 62)
        self.title = f(bold, 56)
        self.big = f(bold, 46)
        self.body = f(reg, 32)
        self.body_b = f(bold, 32)
        self.small = f(reg, 26)
        self.small_b = f(bold, 24)
        self.mono = f(mono, 40)
        self.key = f(reg, 36)


class Layout:
    """Everything's position, from the screen size (designed at 1080p)."""

    def __init__(self, w, h):
        u = self.u = h / 1080
        self.w, self.h = w, h
        self.mx = round(96 * u)
        R = pygame.Rect
        self.header_y = round(44 * u)
        self.banner = R(self.mx, round(122 * u), w - 2 * self.mx, round(300 * u))
        self.banner_r = round(26 * u)
        self.drift = round(44 * u)
        self.S = round(232 * u) // 2 * 2
        self.SF = round(self.S * 1.12) // 2 * 2
        self.tile_r = round(20 * u)
        self.glow_m = round(30 * u)
        gap_x = (w - 2 * self.mx - COLS * self.S) / (COLS - 1)
        self.grid_top = round(488 * u)
        self.row_pitch = self.S + round(50 * u)
        self.tiles = [R(round(self.mx + c * (self.S + gap_x)), self.grid_top + r * self.row_pitch, self.S, self.S)
                      for r in range(ROWS) for c in range(COLS)]
        self.footer_y = h - round(30 * u)
        self.pill_h = round(64 * u)
        # game page: two columns of text, the first under the cover, title
        # and buttons, the second from the top
        self.col_gap = round(64 * u)
        self.col_w = (w - 2 * self.mx - self.col_gap) // 2
        self.page_top = round(60 * u)
        self.page_cover = R(self.mx, self.page_top, round(224 * u), round(224 * u))
        self.page_x = self.page_cover.right + round(36 * u)
        self.page_title_w = self.mx + self.col_w - self.page_x
        self.page_cols = [(self.mx, self.page_cover.bottom + round(40 * u)),
                          (self.mx + self.col_w + self.col_gap, self.page_top)]
        self.page_text_bottom = h - round(28 * u)
        self.line_h = round(39 * u)
        self.button_h = round(68 * u)
        # keyboard
        self.field = R(self.mx, round(178 * u), w - 2 * self.mx, round(92 * u))
        self.kb_top = round(352 * u)
        self.kb_gap = round(12 * u)
        self.kb_bottom = h - round(84 * u)
        # Home menu
        self.card = R(0, 0, round(780 * u), round(540 * u))
        self.card.center = (w // 2, h // 2)
        self.item_h = round(84 * u)
        # toast
        self.toast_y = round(30 * u)
        self.toast_h = round(76 * u)


class Launcher:
    def __init__(self, args):
        self.args = args
        os.makedirs(args.results, exist_ok=True)
        self.log_f = open(os.path.join(args.results, "launcher.jsonl"), "a", buffering=1)
        self.waker = Waker()
        self.inbox = queue.Queue()
        self.client = Client(args.socket, self.inbox, self.waker)
        self.input_inbox = queue.Queue()
        self.input = Client(args.input_socket, self.input_inbox, self.waker)
        self.connected = False
        self.state = "idle"
        self.state_since = time.monotonic()
        self.cart = None
        self.game = None
        self.has_library = None
        self.games = []
        self.carts = []
        self.pads = []
        self.pads_seen = False
        self.tiles = []
        self.focus = ("grid", 0)
        self.col_memory = 0
        self.screen = "library"
        self.page = None  # the Tile whose page is open
        self.page_sel = 0
        self.page_lines = []
        self.menu_sel = 0
        self.kb = None
        self.kb_scroll = 0
        self.add_error = None
        self.add_pending = None
        self.add_opened = 0.0
        self.toast_text = None
        self.toast_t0 = 0.0
        self.toast_until = 0.0
        self.repeater = osk.Repeater()
        self.pending_paint = None
        self.first_frame = False
        # animation
        self.hero_cur = self.hero_prev = 0
        self.hero_t = Tween(1.0, HERO_S)
        self.pill_t = Tween(0.0)
        self.hl = RectTween()  # the moving highlight: page buttons, keyboard, Home menu
        self.hl_prev = None
        self.hl_drawn = None
        self.dim_t0 = -1e9
        self.motes = []
        self.blurbs = {}
        # frames
        self.full = True
        self.dirty = []
        self.animating = False
        self.last_present = None
        self.samples = []  # (dt, tags)
        self.uploads = []  # the share of the screen each animation frame sent
        self.samples_t0 = time.monotonic()
        self.hidden_wakeups = 0
        self.hidden_presents = 0
        self.splash = False
        self.wl_fd = None
        self.wl_wakes = 0  # Wayland-only wakeups in the current second
        self.wl_window = 0.0

    def log(self, kind, **fields):
        self.log_f.write(json.dumps({"t": time.monotonic(), "kind": kind, **fields}) + "\n")

    # ── setup ──
    def setup(self):
        pygame.display.init()
        pygame.font.init()
        a = self.args
        size = tuple(int(v) for v in a.size.split("x")) if a.windowed else (0, 0)
        if a.renderer == "gpu":
            from pygame._sdl2 import video
            if a.translucent:
                pygame.display.gl_set_attribute(pygame.GL_ALPHA_SIZE, 8)
            if a.windowed:
                self.window = video.Window("Couchmix", size=size)
            else:
                info = pygame.display.Info()
                self.window = video.Window("Couchmix", size=(info.current_w, info.current_h),
                                           fullscreen_desktop=True)
            self.renderer = video.Renderer(self.window, accelerated=1, vsync=a.vsync)
            self.c = gfx.GpuCanvas(self.renderer, self.window.size, a.translucent)
            win_id = self.window.id
        else:
            surf = pygame.display.set_mode(size, 0 if a.windowed else pygame.FULLSCREEN)
            pygame.display.set_caption("Couchmix")
            self.c = gfx.SoftCanvas(surf)
            from pygame._sdl2 import video
            # Kept for good: pygame stores a borrowed pointer to it in the
            # SDL window, and its window events would read it after a GC.
            self.window = video.Window.from_display_module()
            win_id = self.window.id
        pygame.mouse.set_visible(False)
        pygame.key.stop_text_input()
        self.wl_fd = wayland_fd(win_id)
        self.hz = refresh_hz()
        self.period = 1.0 / self.hz
        self.timer_paced = not a.vsync
        self.tick_at = 0.0
        w, h = self.c.w, self.c.h
        self.L = Layout(w, h)
        self.F = Fonts(self.L.u)
        self.log("launcher_start", size=[w, h], driver=pygame.display.get_driver(), renderer=a.renderer,
                 vsync=a.vsync, translucent=bool(self.c.translucent), refresh_hz=self.hz,
                 wayland_fd=self.wl_fd is not None, pid=os.getpid(),
                 since_exec_s=round(time.monotonic() - T_EXEC, 3))
        self.load_art()
        self.rebuild_tiles()
        self.make_motes()

    def cover(self, cat):
        """A cover at full size, from disk: kept only as long as it's used."""
        path = os.path.join(self.args.covers, catalog.ENTRIES[cat][0] + ".webp")
        try:
            return pygame.image.load(path)
        except (pygame.error, FileNotFoundError) as e:
            self.log("cover_missing", path=path, error=str(e))
            img = pygame.Surface((512, 512))
            img.fill(PANEL_HI)
            return img

    def load_art(self):
        """The covers, at the two sizes the grid shows them (each tile is
        drawn from the bigger one while it scales) and as a 32 px thumbnail
        for the blurred backdrops, and the shared bits. The 512 px decodes
        aren't kept."""
        L = self.L
        c = self.c
        self.thumbs = []
        for i in range(len(catalog.ENTRIES)):
            cov = self.cover(i)
            c.image(("tile", i, L.S), lambda: gfx.rounded(pygame.transform.smoothscale(cov, (L.S, L.S)), L.tile_r))
            c.image(("tile", i, L.SF), lambda: gfx.rounded(pygame.transform.smoothscale(cov, (L.SF, L.SF)),
                                                           L.tile_r))
            self.thumbs.append(pygame.transform.smoothscale(cov, (32, 32)))
        self.shadow = c.image("shadow", lambda: gfx.halo((L.S, L.S), L.tile_r, L.glow_m, (0, 0, 0), 0.55))
        self.glow = c.image("glow", lambda: gfx.halo((L.SF, L.SF), L.tile_r, L.glow_m, ACCENT, 0.75))
        self.ring_w = max(2, round(4 * L.u))
        self.corners = [c.image(("corner", i), lambda i=i: gfx.corner_cutouts(L.banner_r, BG)[i]) for i in range(4)]
        b = L.banner
        # Dark on the left, where the hero text is, clearing to the right.
        shade = [(0, (10, 12, 20, 235)), (0.45, (10, 12, 20, 170)), (1, (10, 12, 20, 30))]
        self.overlay = c.image("overlay", lambda: gfx.hgrad(b.size, shade))
        self.mote_imgs = [c.image(("mote", r), lambda r=r: gfx.halo((r, r), r // 2, r, (255, 244, 214), 1.0))
                          for r in (round(5 * L.u), round(8 * L.u), round(12 * L.u))]

    def band(self, cat):
        """The attract animation's backdrop for a cover: the cover blurred
        and stretched into a band bigger than the banner, so it can drift."""
        L = self.L
        b = L.banner
        size = (b.w + 2 * L.drift, b.h + 2 * L.drift)

        def make():
            small = pygame.transform.smoothscale(self.thumbs[cat], (16, 16))
            rows = max(2, round(16 * size[1] / size[0]))
            strip = small.subsurface((0, (16 - rows) // 2, 16, rows))
            return gfx.blur(pygame.transform.smoothscale(strip, size), 6)
        img = self.c.image(("band", cat), make)
        # Keep two: the current one and the one fading out.
        for k in [k for k in self.c.images if isinstance(k, tuple) and k[0] == "band"]:
            if k[1] not in (self.hero_cur, self.hero_prev):
                del self.c.images[k]
        return img

    def make_motes(self):
        b = self.L.banner
        r = random.Random(7)
        self.motes = [(r.uniform(0.48, 0.97) * b.w, r.uniform(8, 26) * self.L.u, r.uniform(8, 30) * self.L.u,
                       r.uniform(0, 6.3), r.uniform(0.2, 0.6), r.randrange(3), r.uniform(0, b.h))
                      for _ in range(18)]

    # ── the tiles ──
    def rebuild_tiles(self):
        """Library games (recently played first), then dev carts, up to
        twelve; samples fill the rest. Each borrows a catalog entry by a
        hash of its key, so it keeps its cover."""
        entries = []
        if self.has_library:
            for g in self.games:
                entries.append((("game", g["id"]), lib.display_name(g), "game", g))
        for cname in self.carts:
            entries.append((("cart", cname), pretty_cart(cname), "cart", None))
        entries = entries[:COLS * ROWS]
        used = set()
        tiles = []
        for key, name, kind, rec in entries:
            cat = sum(ord(ch) for ch in "/".join(key)) % len(catalog.ENTRIES)
            while cat in used:
                cat = (cat + 1) % len(catalog.ENTRIES)
            used.add(cat)
            tiles.append(Tile(key, name, kind, cat, rec))
        for cat in range(len(catalog.ENTRIES)):
            if len(tiles) >= COLS * ROWS:
                break
            if cat not in used:
                tiles.append(Tile(("sample", str(cat)), catalog.ENTRIES[cat][1], "sample", cat))
        old = {t.key: t for t in self.tiles}
        focused_key = self.tiles[self.focus[1]].key if self.tiles and self.focus[0] == "grid" else None
        placeholder = all(t.kind == "sample" for t in self.tiles)
        for t in tiles:
            if t.key in old:
                t.t = old[t.key].t
        self.tiles = tiles
        if self.focus[0] == "grid":
            # Focus stays on its game when the list changes; before the
            # first answer the grid was only samples, so start at the top.
            idx = next((i for i, t in enumerate(tiles) if t.key == focused_key), None)
            if placeholder or idx is None:
                idx = 0 if placeholder else min(self.focus[1], len(tiles) - 1)
            self.focus = ("grid", idx)
        now = time.monotonic()
        for i, t in enumerate(self.tiles):
            want = 1.0 if self.focus == ("grid", i) else 0.0
            if t.t.b != want:
                t.t.to(want, now)
        if self.focus[0] == "grid":
            self.set_hero(self.tiles[self.focus[1]].cat, now, fade=False)
        self.invalidate()

    def set_hero(self, cat, now, fade=True):
        if cat == self.hero_cur:
            return
        self.hero_prev, self.hero_cur = self.hero_cur, cat
        if fade:
            self.hero_t = Tween(0.0, HERO_S)
            self.hero_t.to(1.0, now)
        else:
            self.hero_t = Tween(1.0, HERO_S)

    # ── invalidation ──
    def invalidate(self, rect=None):
        if rect is None:
            self.full = True
        else:
            self.dirty.append(pygame.Rect(rect))

    def tile_extent(self, i):
        r = pygame.Rect(0, 0, self.L.SF, self.L.SF)
        r.center = self.L.tiles[i].center
        return r.inflate(2 * self.L.glow_m, 2 * self.L.glow_m)

    def pill_rect(self):
        L = self.L
        img = self.c.text(self.F.body, "+  Add a game", FG)
        r = pygame.Rect(0, 0, img.w + round(56 * L.u), L.pill_h)
        r.midright = (L.w - L.mx, L.header_y + self.F.logo.get_height() // 2)
        return r

    # ── input ──
    def handle_input(self, msg):
        ev = msg.get("event")
        if ev == "pads":
            self.on_pads(msg.get("pads") or [])
        elif ev == "disconnected" and msg.get("socket"):
            self.pads = []
            self.pads_seen = False
            self.invalidate()
        elif ev == "press":
            action = msg.get("action")
            self.log("pad_button", action=action, slot=msg.get("slot"), repeat=msg.get("repeat"))
            if action == "home":
                # couchmix-input has paused or resumed the game already.
                self.log("home_press", source=f"pad{msg.get('slot')}", state=self.state, sent=msg.get("sent"))
            elif action:
                self.press(action, f"pad{msg.get('slot')}")

    def on_pads(self, pads):
        before = {p.get("key"): p for p in self.pads}
        after = {p.get("key"): p for p in pads}
        if self.pads_seen:
            for k, p in after.items():
                if k not in before and isinstance(p.get("slot"), int):
                    self.say(f"Player {p['slot'] + 1}: {p.get('name') or 'controller'} connected")
            for k, p in before.items():
                if k not in after:
                    self.say(f"{p.get('name') or 'A controller'} disconnected")
        self.pads = pads
        self.pads_seen = True
        self.invalidate()

    def press(self, action, source):
        now = time.monotonic()
        if action == "home":  # keyboard: the supervisor pauses or resumes
            self.log("home_press", source=source, state=self.state)
            if self.state in HIDDEN:
                self.client.send(cmd="home", t=now)
            elif self.state == "paused":
                self.client.send(cmd="resume", t=now)
            return
        if self.state in HIDDEN:
            return
        if self.state == "paused":
            return self.press_menu(action, source, now)
        if action == "select":
            return self.say("Toast test: " + time.strftime("%H:%M:%S"))
        if self.screen == "page":
            return self.press_page(action, now)
        if self.screen == "add":
            return self.press_add(action, now)
        return self.press_library(action, now)

    def move_focus(self, new, now):
        old = self.focus
        if new == old:
            return
        self.focus = new
        for f, v in ((old, 0.0), (new, 1.0)):
            if f[0] == "grid":
                self.tiles[f[1]].t.to(v, now)
            else:
                self.pill_t.to(v, now)
        if new[0] == "grid":
            self.col_memory = new[1] % COLS
            self.set_hero(self.tiles[new[1]].cat, now)
        self.log("focus_moved", screen="library", **{"from": list(old), "to": list(new)})

    def press_library(self, action, now):
        f = self.focus
        n = len(self.tiles)
        if f[0] == "add":
            if action == "down":
                self.move_focus(("grid", min(self.col_memory, n - 1)), now)
            elif action == "confirm":
                self.open_add()
            return
        i = f[1]
        r, col = divmod(i, COLS)
        if action == "left" and col > 0:
            self.move_focus(("grid", i - 1), now)
        elif action == "right" and col < COLS - 1 and i + 1 < n:
            self.move_focus(("grid", i + 1), now)
        elif action == "up":
            self.move_focus(("grid", i - COLS) if r > 0 else ("add",), now)
        elif action == "down" and r < ROWS - 1 and i + COLS < n:
            self.move_focus(("grid", i + COLS), now)
        elif action == "confirm":
            self.open_page(self.tiles[i])

    # ── game page ──
    def open_page(self, tile):
        L, c = self.L, self.c
        self.page = tile
        self.page_sel = 0
        # One page's pictures at a time.
        if not c.has(("pagecover", tile.cat)):
            c.drop("pagecover")
            c.drop("pageband")
            c.image(("pageband", tile.cat), lambda: self.make_page_band(tile.cat))
            c.image(("pagecover", tile.cat), lambda: gfx.rounded(
                pygame.transform.smoothscale(self.cover(tile.cat), L.page_cover.size), L.tile_r))
        self.set_screen("page")
        self.page_lines, words, cut = self.layout_page(tile.cat)
        self.hl.snap(self.button_rects()[0])
        self.log("page_open", key=list(tile.key), cat=tile.cat, words=words, cut=cut)

    def layout_page(self, cat):
        """Flow the blurb and sections into two columns. Returns the words
        laid out and whether any had to be left off."""
        L, F = self.L, self.F
        out = [(F.body, line, TEXT) for line in wrap(F.body, catalog.ENTRIES[cat][3], L.col_w)]
        for head, body in catalog.SECTIONS:
            out.append(None)  # a third of a line's space
            out.append((F.body_b, head, FG))
            out += [(F.body, line, TEXT) for line in wrap(F.body, body, L.col_w)]
        lines, col, words = [], 0, 0
        x, y = L.page_cols[0]
        for item in out:
            if item is None:
                if y != L.page_cols[col][1]:
                    y += L.line_h // 3
                continue
            # Start a heading in the next column rather than leave it at the
            # bottom of this one on its own.
            last_room = y + 2 * L.line_h > L.page_text_bottom
            if y + L.line_h > L.page_text_bottom or (item[0] is F.body_b and last_room):
                col += 1
                if col == len(L.page_cols):
                    return lines, words, True
                x, y = L.page_cols[col]
            lines.append((item[0], item[1], item[2], x, y))
            y += L.line_h
            words += len(item[1].split())
        return lines, words, False

    def button_rects(self):
        L, F = self.L, self.F
        x = L.page_x
        y = L.page_cover.bottom - L.button_h
        out = []
        for label in ("Play", "Back"):
            w = F.body.size(label)[0] + round(96 * L.u)
            out.append(pygame.Rect(x, y, w, L.button_h))
            x += w + round(20 * L.u)
        return out

    def press_page(self, action, now):
        rects = self.button_rects()
        if action in ("left", "right"):
            sel = max(0, min(1, self.page_sel + (1 if action == "right" else -1)))
            if sel != self.page_sel:
                self.log("focus_moved", screen="page", **{"from": self.page_sel, "to": sel})
                self.page_sel = sel
                self.hl.to(rects[sel], now)
        elif action == "back":
            self.set_screen("library")
        elif action == "confirm":
            if self.page_sel == 1:
                self.set_screen("library")
            else:
                self.play(self.page)

    def play(self, tile):
        self.log("play_press", key=list(tile.key))
        if tile.kind == "sample":
            return self.say("This is a sample tile, so there's nothing to play.")
        self.prepare_backdrop(tile.cat)
        if tile.kind == "game":
            self.client.send(cmd="launch", game=tile.key[1])
        else:
            self.client.send(cmd="launch", cart=tile.key[1])

    # ── add a game ──
    def open_add(self):
        self.kb = osk.Keyboard()
        self.kb_scroll = 0
        self.add_error = None
        self.add_pending = None
        self.add_opened = time.monotonic()
        self.set_screen("add")
        self.hl.snap(self.key_rect(self.kb.focused()))
        pygame.key.start_text_input()
        self.log("add_open")

    def close_add(self):
        self.kb = None
        self.c.drop("keys")
        pygame.key.stop_text_input()
        self.set_screen("library")

    def key_rect(self, key):
        L = self.L
        if key is None:
            return L.field
        unit = (L.w - 2 * L.mx - (osk.COLS - 1) * L.kb_gap) / osk.COLS
        kh = (L.kb_bottom - L.kb_top - (len(osk.LAYOUT) - 1) * L.kb_gap) // len(osk.LAYOUT)
        row = next(r for r, keys in enumerate(osk.LAYOUT) if key in keys)
        return pygame.Rect(round(L.mx + key.col * (unit + L.kb_gap)), L.kb_top + row * (kh + L.kb_gap),
                           round(key.span * unit + (key.span - 1) * L.kb_gap), kh)

    def press_add(self, action, now):
        kb = self.kb
        if action == "back":
            self.log("add_cancel", took_s=round(now - self.add_opened, 2))
            return self.close_add()
        if self.add_pending:
            return
        before = (kb.text, kb.cursor, kb.shift)
        old_key = kb.focused()
        moves = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
        if action in moves:
            kb.move(*moves[action])
        elif action == "confirm":
            if kb.press() == "submit":
                return self.submit_add()
        elif action == "start":
            return self.submit_add()
        elif action == "x":
            kb.backspace()
        elif action == "y":
            kb.toggle_shift()
        elif action in ("lb", "rb"):
            kb.caret(-1 if action == "lb" else 1)
        if kb.focused() is not old_key:
            labels = [getattr(k, "label", "field") for k in (old_key, kb.focused())]
            self.log("focus_moved", screen="add", **{"from": labels[0], "to": labels[1]})
            self.hl_prev = old_key
            self.hl.to(self.key_rect(kb.focused()), now)
        if (kb.text, kb.cursor, kb.shift) != before:
            self.add_error = None
            if kb.shift != before[2]:
                self.invalidate()
            else:
                self.invalidate(self.field_extent())

    def field_extent(self):
        return pygame.Rect(self.L.field.x, self.L.field.y, self.L.field.w,
                           self.L.kb_top - self.L.field.y - self.L.kb_gap).inflate(8, 8)

    def type_text(self, text, paste=False):
        if self.screen != "add" or not self.kb or self.add_pending or self.state != "idle":
            return
        if self.kb.type_text(text, paste=paste):
            self.hl_prev = self.kb.focused()
            self.kb.focus_field()
            self.hl.to(self.L.field, time.monotonic())
            self.add_error = None
        elif paste:
            self.add_error = "There's nothing to paste."
        self.invalidate(self.field_extent())

    def submit_add(self):
        kb = self.kb
        if not kb.ready():
            self.add_error = "Type the game's address first."
            self.invalidate(self.field_extent())
            return
        url = kb.value()
        self.log("add_submit", url=url, took_s=round(time.monotonic() - self.add_opened, 2),
                 inputs=kb.inputs, typed=kb.typed, pasted=kb.pasted)
        if self.client.send(cmd="add", url=url):
            self.add_pending = time.monotonic()
        else:
            self.add_error = "The console isn't answering. Try again in a moment."
        self.invalidate(self.field_extent())

    # ── Home menu ──
    MENU = (("Resume", "resume"), ("Quit game", "quit"), ("Force quit", "force_quit"))

    def item_rects(self):
        L = self.L
        top = L.card.y + round(176 * L.u)
        return [pygame.Rect(L.card.x + round(40 * L.u), top + i * (L.item_h + round(10 * L.u)),
                            L.card.w - round(80 * L.u), L.item_h) for i in range(len(self.MENU))]

    def press_menu(self, action, source, now):
        n = len(self.MENU)
        if action in ("up", "down"):
            old = self.menu_sel
            self.menu_sel = (self.menu_sel + (1 if action == "down" else -1)) % n
            self.log("focus_moved", screen="home", **{"from": old, "to": self.menu_sel})
            self.hl.to(self.item_rects()[self.menu_sel], now)
        elif action == "back":
            self.log("resume_press", source=source)
            self.client.send(cmd="resume", t=now)
        elif action == "confirm":
            cmd = self.MENU[self.menu_sel][1]
            if cmd == "resume":
                self.log("resume_press", source=source)
            self.client.send(cmd=cmd, t=now)

    def prepare_backdrop(self, cat):
        """A's Home menu can't show the paused game (its window is opaque),
        so it dims a full-screen blur of the game's cover instead. Made
        when the game starts, not when Home is pressed."""
        if self.c.translucent or self.c.has(("backdrop", cat)):
            return
        self.c.drop("backdrop")
        w, h = self.c.w, self.c.h

        def make():
            strip = self.thumbs[cat].subsurface((0, 7, 32, 18))
            return gfx.blur(pygame.transform.smoothscale(strip, (w, h)), 8)
        self.c.image(("backdrop", cat), make)

    def cat_of_running(self):
        for t in self.tiles:
            if (t.kind == "game" and t.key[1] == self.game) or (t.kind == "cart" and t.key[1] == self.cart):
                return t.cat
        return self.page.cat if self.page else self.hero_cur

    # ── toast ──
    def say(self, text):
        now = time.monotonic()
        if not (self.toast_text and now < self.toast_until):
            self.toast_t0 = now
        self.toast_text = safe(text, 200)
        self.toast_until = now + TOAST_IN_S + TOAST_HOLD_S
        self.log("toast", text=self.toast_text)
        self.invalidate(self.toast_extent())

    def toast_rect(self, now):
        """(rect, alpha), or None when no toast shows."""
        if not self.toast_text:
            return None
        L = self.L
        img = self.c.text(self.F.body, self.toast_text, FG)
        w = img.w + round(72 * L.u)
        if now < self.toast_t0 + TOAST_IN_S:
            k = ease((now - self.toast_t0) / TOAST_IN_S)
            y, a = L.toast_y - round((1 - k) * 40 * L.u), k
        elif now < self.toast_until:
            y, a = L.toast_y, 1.0
        elif now < self.toast_until + TOAST_OUT_S:
            y, a = L.toast_y, 1 - (now - self.toast_until) / TOAST_OUT_S
        else:
            return None
        r = pygame.Rect(0, y, w, L.toast_h)
        r.centerx = L.w // 2
        return r, int(255 * max(0.0, min(1.0, a)))

    def toast_extent(self):
        L = self.L
        return pygame.Rect(0, 0, L.w, L.toast_y + L.toast_h + 4)

    # ── supervisor ──
    def set_screen(self, name):
        if name != self.screen:
            self.flush_frames(time.monotonic())  # one screen per frames record
            self.last_present = None
            self.screen = name
            self.repeater.clear()
            self.log("screen", screen=name)
        self.invalidate()

    def handle_msg(self, msg):
        ev, rt = msg.get("event"), msg.get("reply_to")
        if ev == "connected":
            self.connected = True
            self.has_library = None
            for cmd in ("list", "status", "library"):
                self.client.send(cmd=cmd)
        elif ev == "disconnected":
            self.connected = False
            self.add_pending = None
        elif ev == "state":
            self.on_state(msg["state"], msg.get("cart"), msg.get("game"))
        elif ev in ("terminated", "rejected"):
            reason = msg.get("reason")
            if reason not in ("quit", "exited"):
                self.say(f"{self.title_of(msg)} {REASONS.get(reason, reason)}.")
            self.client.send(cmd="list")
            self.client.send(cmd="library")
        elif ev == "library_changed":
            self.client.send(cmd="library")
        elif ev == "download" and msg.get("state") in ("installed", "failed"):
            name = self.title_of({"game": msg.get("id")})
            self.say(f"{name} is ready to play." if msg["state"] == "installed" else f"{name} didn't download.")
            self.client.send(cmd="library")
        elif rt == "list" and msg.get("ok"):
            self.carts = list(msg.get("carts") or [])
            self.rebuild_tiles()
        elif rt == "status" and msg.get("ok"):
            if msg.get("state") != self.state:
                self.on_state(msg["state"], msg.get("cart"), msg.get("game"))
        elif rt == "library":
            if msg.get("ok"):
                self.has_library = True
                games = msg.get("games") if msg.get("games") is not None else msg.get("library") or []
                self.games = lib.sort_games([g for g in games if isinstance(g, dict) and g.get("id")])
            else:
                self.has_library = False
            self.rebuild_tiles()
        elif rt == "add":
            self.on_add(msg)
        elif rt == "launch" and not msg.get("ok") and not msg.get("reason"):
            # A refusal with a reason came as "rejected" first, and was said then.
            self.say(msg.get("detail") or msg.get("error") or "That didn't start.")

    def on_state(self, state, cart, game):
        now = time.monotonic()
        prev = self.state
        if prev in HIDDEN and state not in HIDDEN:
            self.log("hidden", s=round(now - self.state_since, 3), wakeups=self.hidden_wakeups,
                     presents=self.hidden_presents)
        if state in HIDDEN and prev not in HIDDEN:
            self.hidden_wakeups = 0
            self.hidden_presents = 0
            # One last frame as the game starts (see draw_splash), then none.
            self.splash = state == "launching"
        if state != prev:
            self.flush_frames(now)  # the Home menu's frames apart from the screen's under it
            self.last_present = None
        self.state, self.cart, self.game = state, cart, game
        self.state_since = now
        self.pending_paint = state
        self.log("state", state=state, prev=prev)
        if state in HIDDEN:
            self.repeater.clear()
        if state == "idle":
            self.c.drop("backdrop")
        else:
            self.prepare_backdrop(self.cat_of_running())  # once per game
        if state == "paused" and prev != "paused":
            self.menu_sel = 0
            self.dim_t0 = now
            self.hl.snap(self.item_rects()[0])
        elif prev == "paused":
            self.snap_hl()
        self.invalidate()

    def snap_hl(self):
        """Put the moving highlight where the current screen's focus is."""
        if self.screen == "page":
            self.hl.snap(self.button_rects()[self.page_sel])
        elif self.screen == "add" and self.kb:
            self.hl.snap(self.key_rect(self.kb.focused()))

    def on_add(self, msg):
        self.add_pending = None
        if self.screen != "add":
            return
        if not msg.get("ok"):
            self.add_error = lib.add_error(msg)
            self.log("add_refused", error=msg.get("error"), reason=msg.get("reason"))
            self.invalidate(self.field_extent())
            return
        self.log("add_reply", id=msg.get("id"), duplicate=bool(msg.get("duplicate")))
        self.close_add()
        self.say("That game is already in your library." if msg.get("duplicate")
                 else "Added. It's downloading now.")
        self.client.send(cmd="library")

    def title_of(self, msg):
        gid = msg.get("game") or msg.get("id")
        for t in self.tiles:
            if t.kind == "game" and t.key[1] == gid:
                return t.name
        g = next((g for g in self.games if g.get("id") == gid), None)
        if g:
            return lib.display_name(g)
        return pretty_cart(msg.get("cart")) if msg.get("cart") else "The game"

    # ── drawing ──
    def draw_scene(self, now):
        if self.state in HIDDEN:
            self.draw_splash()
            return
        if self.state == "paused":
            self.draw_home(now)
        elif self.screen == "page":
            self.draw_page(now)
        elif self.screen == "add":
            self.draw_add(now)
        else:
            self.draw_library(now)
        t = self.toast_rect(now)
        if t:
            rect, a = t
            self.round_fill(rect, rect.h // 2, PANEL_HI, a)
            img = self.c.text(self.F.body, self.toast_text, FG)
            self.c.draw(img, rect.centerx - img.w // 2, rect.centery - img.h // 2, a)

    def round_fill(self, rect, radius, color, alpha=255):
        """A rounded rect from three fills and four corner images, so it
        costs the same at any size, on both backends."""
        rect = pygame.Rect(rect)
        r = max(1, min(radius, rect.w // 2, rect.h // 2))
        c = self.c
        col = color[:3] + (alpha,)
        corners = [c.image(("rc", r, color[:3], i), lambda i=i: self._corner(r, color[:3], i)) for i in range(4)]
        c.fill((rect.x + r, rect.y, rect.w - 2 * r, rect.h), col)
        c.fill((rect.x, rect.y + r, r, rect.h - 2 * r), col)
        c.fill((rect.right - r, rect.y + r, r, rect.h - 2 * r), col)
        c.draw(corners[0], rect.x, rect.y, alpha)
        c.draw(corners[1], rect.right - r, rect.y, alpha)
        c.draw(corners[2], rect.x, rect.bottom - r, alpha)
        c.draw(corners[3], rect.right - r, rect.bottom - r, alpha)

    @staticmethod
    def _corner(r, color, i):
        disc = gfx.rounded_rect((2 * r, 2 * r), r, color)
        return disc.subsurface(((i % 2) * r, (i // 2) * r, r, r)).copy()

    def draw_header(self, now):
        L, F, c = self.L, self.F, self.c
        c.draw(c.text(F.logo, "Couchmix", FG), L.mx, L.header_y)
        pill = self.pill_rect()
        k = self.pill_t.value(now)
        self.round_fill(pill, pill.h // 2, PANEL)
        if k > 0:
            self.round_fill(pill, pill.h // 2, ACCENT, int(255 * k))
        for color, a in ((FG, 1 - k), (BG, k)):
            img = c.text(F.body, "+  Add a game", color)
            c.draw(img, pill.centerx - img.w // 2, pill.centery - img.h // 2, int(255 * a))
        if not self.connected:
            img = c.text(F.small, "Waiting for the console…", DIM)
            c.draw(img, pill.x - img.w - round(32 * L.u), pill.centery - img.h // 2)

    def draw_banner(self, now):
        L, F, c = self.L, self.F, self.c
        b = L.banner
        if not c.visible(b):
            return
        m = L.drift
        ox = m + round(m * math.sin(now * 2 * math.pi / 26))
        oy = m + round(m * 0.7 * math.sin(now * 2 * math.pi / 19 + 1))
        k = self.hero_t.value(now)
        if k < 1:
            c.draw(self.band(self.hero_prev), b.x, b.y, src=(ox, oy, b.w, b.h))
        c.draw(self.band(self.hero_cur), b.x, b.y, int(255 * k) if k < 1 else 255, src=(ox, oy, b.w, b.h))
        c.draw(self.overlay, b.x, b.y)
        for x0, speed, sway, ph, tw, size, y0 in self.motes:
            img = self.mote_imgs[size]
            span = b.h + img.h
            y = b.bottom - ((now * speed + y0) % span)
            x = b.x + x0 + sway * math.sin(now * 0.7 + ph)
            edge_k = min(1.0, (y - b.y) / (b.h * 0.25), (b.bottom - y - img.h) / (b.h * 0.25))
            a = int(255 * max(0.0, edge_k) * (0.55 + 0.45 * math.sin(now * tw * 6 + ph)))
            if a > 4 and b.x < x < b.right - img.w:
                c.draw(img, round(x), round(y), a)
        # The focused game's name and blurb, crossfading with the art.
        tx = b.x + round(56 * L.u)
        for cat, a in ((self.hero_prev, 1 - k), (self.hero_cur, k)):
            if a <= 0.01:
                continue
            tile = next((t for t in self.tiles if t.cat == cat), None)
            name = tile.name if tile else catalog.ENTRIES[cat][1]
            meta = tile.meta() if tile else catalog.ENTRIES[cat][2]
            y = b.y + round(50 * L.u)
            img = c.text(F.hero, fit(F.hero, name, round(b.w * 0.6)), FG)
            c.draw(img, tx, y, int(255 * a))
            y += img.h + round(6 * L.u)
            img = c.text(F.body, meta, ACCENT)
            c.draw(img, tx, y, int(255 * a))
            y += img.h + round(18 * L.u)
            for line in self.hero_blurb(cat):
                img = c.text(F.body, line, TEXT)
                c.draw(img, tx, y, int(255 * a))
                y += L.line_h
        r = L.banner_r
        for i, (x, y) in enumerate(((b.x, b.y), (b.right - r, b.y), (b.x, b.bottom - r), (b.right - r, b.bottom - r))):
            c.draw(self.corners[i], x, y)

    def hero_blurb(self, cat):
        """The first two lines of the blurb, for the banner."""
        if cat not in self.blurbs:
            F, w = self.F, round(self.L.banner.w * 0.56)
            lines = wrap(F.body, catalog.ENTRIES[cat][3], w)
            if len(lines) > 2:
                # Cut the second line at a word, with an ellipsis.
                words = lines[1].split()
                while words and F.body.size(" ".join(words) + "…")[0] > w:
                    words.pop()
                lines = [lines[0], " ".join(words).rstrip(",;:") + "…"]
            self.blurbs[cat] = lines
        return self.blurbs[cat]

    def draw_tile(self, i, tile, now):
        L, c = self.L, self.c
        base = L.tiles[i]
        if not c.visible(self.tile_extent(i)):
            return
        k = tile.t.value(now)
        size = L.S + round((L.SF - L.S) * k / 2) * 2
        r = pygame.Rect(0, 0, size, size)
        r.center = base.center
        sh = self.shadow
        c.draw(sh, base.centerx - sh.w // 2, base.centery - sh.h // 2 + round(8 * L.u))
        if k > 0.01:
            g = self.glow
            c.draw(g, base.centerx - g.w // 2, base.centery - g.h // 2, int(255 * k))
            # The ring: a lighter rounded rect just bigger than the cover.
            self.round_fill(r.inflate(2 * self.ring_w, 2 * self.ring_w), L.tile_r + self.ring_w,
                            (255, 236, 190), int(255 * k))
        if size == L.S:
            c.draw(c.images[("tile", tile.cat, L.S)], r.x, r.y)
        else:
            c.draw_scaled(c.images[("tile", tile.cat, L.SF)], r)
        if tile.kind != "game":
            label = "Dev cart" if tile.kind == "cart" else "Sample"
            img = c.text(self.F.small_b, label, FG)
            pad = round(10 * L.u)
            br = pygame.Rect(r.x + pad, r.bottom - pad - img.h - pad, img.w + 2 * pad, img.h + pad)
            self.round_fill(br, br.h // 2, (12, 14, 20), 200)
            c.draw(img, br.x + pad, br.y + pad // 2)

    def draw_footer(self):
        L, F, c = self.L, self.F, self.c
        y = L.footer_y
        x = L.mx
        numbered = sorted((p for p in self.pads if isinstance(p.get("slot"), int)), key=lambda p: p["slot"])
        if not numbered:
            img = c.text(F.small, "No controllers connected", DIM)
            c.draw(img, x, y - img.h)
        for p in numbered:
            label = f"P{p['slot'] + 1}"
            img = c.text(F.small_b, label, ACCENT)
            c.draw(img, x, y - img.h)
            x += img.w + round(10 * L.u)
            img = c.text(F.small, fit(F.small, p.get("name") or "Controller", round(300 * L.u)), TEXT)
            c.draw(img, x, y - img.h)
            x += img.w + round(36 * L.u)
        img = c.text(F.small, "A  Open      Select  Test toast", DIM)
        c.draw(img, L.w - L.mx - img.w, y - img.h)

    def draw_library(self, now):
        self.c.clear(BG)
        self.draw_header(now)
        self.draw_banner(now)
        for i, tile in enumerate(self.tiles):
            self.draw_tile(i, tile, now)
        self.draw_footer()

    def draw_page(self, now):
        L, F, c = self.L, self.F, self.c
        tile = self.page
        c.clear(BG)
        c.draw(c.images[("pageband", tile.cat)], 0, 0)
        c.draw(c.images[("pagecover", tile.cat)], L.page_cover.x, L.page_cover.y)
        x, y = L.page_x, L.page_cover.y - round(6 * L.u)
        for line in self.title_lines(tile.name):
            img = c.text(F.big, line, FG)
            c.draw(img, x, y)
            y += img.h
        img = c.text(F.small, fit(F.small, tile.meta(), L.page_title_w), ACCENT)
        c.draw(img, x, y + round(4 * L.u))
        rects = self.button_rects()
        for r in rects:
            self.round_fill(r, round(16 * L.u), PANEL)
        hl = self.hl.value(now)
        self.round_fill(hl, round(16 * L.u), ACCENT)
        for r, label in zip(rects, ("Play", "Back")):
            color = BG if hl.colliderect(r) and abs(hl.centerx - r.centerx) < r.w // 2 else FG
            img = c.text(F.body, label, color)
            c.draw(img, r.centerx - img.w // 2, r.centery - img.h // 2)
        for font, text, color, x, y in self.page_lines:
            c.draw(c.text(font, text, color), x, y)

    def title_lines(self, name):
        """The page's title in up to two lines beside the cover."""
        F, w = self.F, self.L.page_title_w
        lines = wrap(F.big, name, w)
        if len(lines) > 2:
            lines = [lines[0], fit(F.big, " ".join(lines[1:]), w)]
        return [fit(F.big, line, w) for line in lines[:2]] or [""]

    def make_page_band(self, cat):
        """The page's header: the cover blurred across the top, fading into
        the background."""
        w, h = self.c.w, round(420 * self.L.u)
        strip = self.thumbs[cat].subsurface((0, 10, 32, 7))
        band = gfx.blur(pygame.transform.smoothscale(strip, (w, h)), 6)
        fade = gfx.vgrad((w, h), [(0, BG + (150,)), (0.55, BG + (205,)), (1, BG + (255,))])
        band.blit(fade, (0, 0))
        return band

    def draw_add(self, now):
        L, F, c = self.L, self.F, self.c
        kb = self.kb
        c.clear(BG)
        img = c.text(F.big, "Add a game", FG)
        c.draw(img, L.mx, round(56 * L.u))
        hint = c.text(F.small, "Type the address of a .wasc file. A keyboard works too, and Ctrl+V pastes.", DIM)
        c.draw(hint, L.mx, round(56 * L.u) + img.h + round(10 * L.u))
        field = L.field
        on_field = kb.row == osk.FIELD
        bw = round(4 * L.u) if on_field else round(2 * L.u)
        self.round_fill(field, round(14 * L.u), ACCENT if on_field else DIM)
        self.round_fill(field.inflate(-2 * bw, -2 * bw), round(14 * L.u) - bw, PANEL)
        inner = field.inflate(-round(70 * L.u), 0)
        widths = [F.mono.size(ch)[0] for ch in kb.text]
        start, end = osk.view(widths, kb.cursor, inner.w - 6, self.kb_scroll)
        self.kb_scroll = start
        img = c.text(F.mono, kb.text[start:end] or " ", FG)
        c.draw(img, inner.x, field.centery - img.h // 2)
        cx = inner.x + sum(widths[start:kb.cursor])
        ch = F.mono.get_height()
        c.fill((cx - 1, field.centery - ch // 2, max(3, round(4 * L.u)), ch), ACCENT)
        y = field.bottom + round(14 * L.u)
        if self.add_pending:
            line, color = "Adding…", (110, 175, 255)
        elif self.add_error:
            line, color = self.add_error, WARN
        elif kb.shift:
            line, color = "Shift is on: letters are capitals.", ACCENT
        else:
            line, color = None, None
        if line:
            c.draw(c.text(F.small, fit(F.small, line, field.w), color), L.mx, y)
        # The keys: one picture of them all, the highlight over it.
        base = c.image(("keys", kb.shift), lambda: self.make_keys(kb.shift))
        c.draw(base, L.mx, L.kb_top)
        if kb.row != osk.FIELD or self.hl.active(now):
            hl = self.hl.value(now)
            self.round_fill(hl, round(10 * L.u), ACCENT)
            k = ease((now - self.hl.t0) / FOCUS_S)
            for key, a in ((self.hl_prev, 1 - k), (kb.focused(), k)):
                if key is None or a <= 0.02:
                    continue
                kr = self.key_rect(key)
                if not hl.colliderect(kr):
                    continue
                cap = key.caption(kb.shift)
                font = F.key if len(cap) == 1 else F.small
                img = c.text(font, cap, BG)
                c.draw(img, kr.centerx - img.w // 2, kr.centery - img.h // 2, int(255 * a))
        img = c.text(F.small, "A  Type     Y  Shift     X  Delete     LB/RB  Move cursor     "
                              "Start  Add     B  Cancel", DIM)
        c.draw(img, L.w - L.mx - img.w, L.h - round(30 * L.u) - img.h)

    def make_keys(self, shift):
        L, F = self.L, self.F
        w = L.w - 2 * L.mx
        surf = pygame.Surface((w, L.kb_bottom - L.kb_top), pygame.SRCALPHA)
        for row in osk.LAYOUT:
            for key in row:
                r = self.key_rect(key).move(-L.mx, -L.kb_top)
                fill = (54, 104, 74) if key.action == osk.DONE else PANEL
                surf.blit(gfx.rounded_rect(r.size, round(10 * L.u), fill), r)
                if key.action == osk.SHIFT and shift:
                    ring = gfx.rounded_rect(r.size, round(10 * L.u), ACCENT)
                    ring.blit(gfx.rounded_rect(r.inflate(-8, -8).size, round(10 * L.u) - 4, (255, 255, 255)),
                              (4, 4), special_flags=pygame.BLEND_RGBA_SUB)
                    surf.blit(ring, r)
                cap = key.caption(shift)
                font = F.key if len(cap) == 1 else F.small
                img = font.render(cap, True, ACCENT if key.action == osk.SHIFT and shift else FG)
                surf.blit(img, img.get_rect(center=r.center))
        return surf

    def draw_splash(self):
        """The frame left on screen while the game starts: what the Home
        menu's first frame will have under its card (A: the blurred cover;
        A2: nothing, so the game shows). When Home raises the launcher,
        labwc shows this buffer until the menu is drawn, so there's no
        flash of the screen the game was started from."""
        c = self.c
        if c.translucent:
            c.clear((0, 0, 0, 0))
            return
        key = ("backdrop", self.cat_of_running())
        if c.has(key):
            c.draw(c.images[key], 0, 0)
        else:
            c.clear(BG)

    def draw_home(self, now):
        L, F, c = self.L, self.F, self.c
        self.draw_splash()
        k = ease((now - self.dim_t0) / DIM_S)
        c.fill((0, 0, L.w, L.h), (0, 0, 0, int(DIM_ALPHA * k)))
        card = L.card
        self.round_fill(card, round(28 * L.u), PANEL)
        x = card.x + round(48 * L.u)
        img = c.text(F.small_b, "PAUSED", ACCENT)
        c.draw(img, x, card.y + round(40 * L.u))
        name = self.title_of({"game": self.game, "cart": self.cart})
        img = c.text(F.big, fit(F.big, name, card.w - round(96 * L.u)), FG)
        c.draw(img, x, card.y + round(78 * L.u))
        rects = self.item_rects()
        hl = self.hl.value(now)
        self.round_fill(hl, round(14 * L.u), ACCENT)
        for r, (label, _) in zip(rects, self.MENU):
            on = hl.colliderect(r) and abs(hl.centery - r.centery) < r.h // 2
            img = c.text(F.body, label, BG if on else FG)
            c.draw(img, r.x + round(28 * L.u), r.centery - img.h // 2)
        img = c.text(F.small, "A  Select     B  Resume", DIM)
        c.draw(img, card.centerx - img.w // 2, card.bottom - round(30 * L.u) - img.h)

    # ── the loop ──
    def animate(self, now):
        """Invalidate what moves this frame. Returns the animations running."""
        tags = []
        if self.state == "paused":
            if now - self.dim_t0 < DIM_S + 0.02:
                tags.append("fade")
                self.invalidate()
            if self.hl.active(now) or self.hl_drawn != self.hl.value(now):
                tags.append("focus")
                self.invalidate(self.hl.extent().inflate(8, 8))
        elif self.screen == "library":
            tags.append("attract")
            self.invalidate(self.L.banner)
            for i, t in enumerate(self.tiles):
                if t.t.settling(now):
                    self.invalidate(self.tile_extent(i))
                    if "focus" not in tags:
                        tags.append("focus")
            if self.pill_t.settling(now):
                self.invalidate(self.pill_rect().inflate(8, 8))
                if "focus" not in tags:
                    tags.append("focus")
        elif self.screen in ("page", "add"):
            if self.hl.active(now) or self.hl_drawn != self.hl.value(now):
                tags.append("focus")
                ext = self.hl.extent().inflate(8, 8)
                if self.screen == "page":
                    ext = ext.unionall(self.button_rects()).inflate(8, 8)
                self.invalidate(ext)
        if self.toast_text:
            if now > self.toast_until + TOAST_OUT_S:
                self.toast_text = None  # gone: one last frame without it
                self.invalidate(self.toast_extent())
            elif now < self.toast_t0 + TOAST_IN_S + 0.034 or now >= self.toast_until:
                tags.append("toast")
                self.invalidate(self.toast_extent())
        return tags

    def frame(self, now, tags, splash=False):
        regions = self.c.regions(self.dirty, self.full)
        self.full = False
        self.dirty = []
        for r in regions:
            self.c.clip(r)
            self.draw_scene(now)
        self.c.clip(None)
        self.hl_drawn = self.hl.value(now) if self.hl.b else None
        self.c.present(regions)
        t = time.monotonic()
        if self.state in HIDDEN and not splash:  # never, by run(); counted so the log shows it
            self.hidden_presents += 1
        if tags and self.last_present is not None:
            self.samples.append((t - self.last_present, tuple(tags)))
            span = regions[0].unionall(regions[1:])  # what SDL uploads (A); the whole frame (A2)
            self.uploads.append(span.w * span.h / (self.c.w * self.c.h))
        self.last_present = t if tags else None
        if not self.first_frame:
            self.first_frame = True
            self.log("first_frame", since_exec_s=round(t - T_EXEC, 3), screen=self.screen)
        if self.pending_paint:
            self.log("painted", state=self.pending_paint)
            self.pending_paint = None
        if t - self.samples_t0 >= FRAMES_EVERY_S:
            self.flush_frames(t)

    def flush_frames(self, now):
        if self.samples:
            def stats(ds):
                ds = sorted(ds)

                def p(q):
                    return round(ds[min(len(ds) - 1, int(round(q / 100 * (len(ds) - 1))))] * 1000, 2)
                dropped = sum(max(0, round(d / self.period) - 1) for d in ds)
                return {"n": len(ds), "p50_ms": p(50), "p95_ms": p(95), "p99_ms": p(99),
                        "max_ms": round(ds[-1] * 1000, 2), "dropped": dropped}
            by = {}
            for tag in ("attract", "focus", "fade", "toast"):
                ds = [d for d, tags in self.samples if tag in tags]
                if ds:
                    by[tag] = stats(ds)
            self.log("frames", screen="home" if self.state == "paused" else self.screen,
                     period_ms=round(self.period * 1000, 2), presents=self.c.frames,
                     upload_pct=round(100 * sum(self.uploads) / max(1, len(self.uploads)), 1),
                     **stats([d for d, _ in self.samples]), by=by, held_mb=self.c.held_mb())
        self.samples = []
        self.uploads = []
        self.samples_t0 = now

    def handle_pygame(self, ev):
        if ev.type == pygame.QUIT:
            return False
        now = time.monotonic()
        if ev.type == pygame.KEYDOWN:
            mods = getattr(ev, "mod", 0)
            if self.screen == "add" and ev.key == pygame.K_v and mods & (pygame.KMOD_CTRL | pygame.KMOD_META):
                self.type_text(clipboard_text(), paste=True)
            elif ev.key in KEYS:
                action = KEYS[ev.key]
                self.press(action, "keyboard")
                if action in REPEATS:
                    self.repeater.down(("key", ev.key), action, now)
        elif ev.type == pygame.KEYUP:
            self.repeater.up(("key", ev.key))
        elif ev.type == pygame.TEXTINPUT:
            self.type_text(ev.text)
        elif ev.type == pygame.WINDOWFOCUSGAINED:
            self.log("focus_gained", state=self.state)
        elif ev.type == pygame.WINDOWFOCUSLOST:
            self.log("focus_lost", state=self.state)
        elif ev.type in (pygame.WINDOWEXPOSED, pygame.WINDOWSIZECHANGED, pygame.VIDEOEXPOSE):
            self.invalidate()
        return True

    def drain(self):
        for box, handler in ((self.input_inbox, self.handle_input), (self.inbox, self.handle_msg)):
            while True:
                try:
                    msg = box.get_nowait()
                except queue.Empty:
                    break
                handler(msg)

    def next_timeout(self, now):
        """How long the loop may sleep: until a held key repeats, a toast
        moves, or the add command times out. None: until woken."""
        ts = []
        if self.repeater.held:
            ts.append(min(h[1] for h in self.repeater.held.values()))
        if self.toast_text and now < self.toast_until:
            ts.append(self.toast_until)
        if self.add_pending:
            ts.append(self.add_pending + ADD_TIMEOUT_S)
        if not ts:
            return None
        return max(0.0, min(ts) - now)

    def run(self):
        self.setup()
        while True:
            for ev in pygame.event.get():
                if not self.handle_pygame(ev):
                    return
            self.drain()
            now = time.monotonic()
            for action in self.repeater.due(now):
                self.press(action, "repeat")
            if self.add_pending and now - self.add_pending > ADD_TIMEOUT_S:
                self.add_pending = None
                self.add_error = "The console didn't answer. Try again."
                self.invalidate()
            if self.state in HIDDEN:
                # Draw nothing while a game is in front.
                if self.splash:
                    self.splash = False
                    self.full = True
                    self.frame(now, [], splash=True)
                else:
                    self.hidden_wakeups += 1
                self.full, self.dirty = False, []
                self.animating = False
            else:
                tags = self.animate(now)
                self.animating = bool(tags)
                if self.full or self.dirty:
                    self.frame(now, tags)
                else:
                    self.last_present = None
            if self.animating:
                # The vsynced present paces the loop. Without vsync (or if
                # it isn't working: frames come back to back) a timer does.
                recent = sorted(d for d, _ in self.samples[-9:])
                if not self.timer_paced and len(recent) == 9 and recent[4] < self.period * 0.5:
                    self.timer_paced = True
                    self.log("vsync_not_pacing", median_ms=round(recent[4] * 1000, 2))
                if self.timer_paced:  # as pygame's Clock.tick: frame starts a period apart
                    left = self.tick_at + self.period - time.monotonic()
                    if left > 0:
                        time.sleep(left)
                    self.tick_at = time.monotonic()
                continue
            if pygame.event.peek():
                continue  # read off the socket while presenting
            self.wait(self.next_timeout(time.monotonic()))

    def wait(self, timeout):
        fds = [self.wl_fd] if self.wl_fd is not None else []
        if not fds and (timeout is None or timeout > 0.05):
            timeout = 0.05  # no Wayland fd to wake on: poll for window events
        ready = self.waker.wait(fds, timeout)
        # A Wayland fd that stays readable after SDL pumped it would spin
        # this loop; back off rather than burn a core.
        if fds and self.wl_fd in ready:
            now = time.monotonic()
            if now - self.wl_window > 1.0:
                self.wl_window, self.wl_wakes = now, 0
            self.wl_wakes += 1
            if self.wl_wakes == 300:
                self.log("wayland_spin")
            if self.wl_wakes >= 300:
                time.sleep(0.01)


KEYS = {pygame.K_UP: "up", pygame.K_DOWN: "down", pygame.K_LEFT: "left", pygame.K_RIGHT: "right",
        pygame.K_RETURN: "confirm", pygame.K_KP_ENTER: "confirm", pygame.K_ESCAPE: "back",
        pygame.K_F1: "home", pygame.K_HOME: "home", pygame.K_F2: "select", pygame.K_BACKSPACE: "x",
        pygame.K_PAGEUP: "lb", pygame.K_PAGEDOWN: "rb", pygame.K_TAB: "y"}


def main():
    rt = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--renderer", choices=["sw", "gpu"], default="sw",
                   help="sw: software surfaces and dirty rects (A); gpu: _sdl2.video textures (A2)")
    p.add_argument("--vsync", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--translucent", action=argparse.BooleanOptionalAction, default=True,
                   help="gpu only: Home dims the paused game itself (default on)")
    p.add_argument("--socket", default=os.path.join(rt, "couchmix.sock"))
    p.add_argument("--input-socket", default=os.path.join(rt, "couchmix-input.sock"))
    p.add_argument("--results", default=os.path.expanduser("~/couchmix/results"))
    p.add_argument("--covers", default=os.path.join(HERE, "covers"))
    p.add_argument("--windowed", action="store_true")
    p.add_argument("--size", default="1280x720", help="window size with --windowed")
    args = p.parse_args()
    if args.vsync:
        os.environ.setdefault("SDL_RENDER_VSYNC", "1")
    if args.renderer == "sw":
        args.translucent = False  # the window surface has no alpha
    if args.translucent:
        # Read when SDL's video starts, so before pygame.display.init().
        os.environ["SDL_VIDEO_EGL_ALLOW_TRANSPARENCY"] = "1"
    try:
        Launcher(args).run()
    finally:
        pygame.quit()  # before interpreter teardown, which can crash in SDL


if __name__ == "__main__":
    main()
