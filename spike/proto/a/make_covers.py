#!/usr/bin/env python3
"""Draw the slice's twelve 512 px covers into covers/<slug>.webp.

Procedural art, one scene per catalog entry, so the covers are real images
of the usual size and weight without any licensing question. Needs numpy,
pygame (to write a PNG) and cwebp, so it runs in the sim image rather than
on the Pi; the WebP files are committed. From spike/:

  docker run --rm -v "$PWD":/spike couchmix-sim sh -c \
    'apt-get install -y webp >/dev/null; python3 /spike/proto/a/make_covers.py'
"""

import math
import os
import subprocess
import sys
import tempfile

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalog  # noqa: E402

N = 512
Y, X = np.mgrid[0:N, 0:N].astype(np.float32) + 0.5
RNG = np.random.default_rng(4)


def rgb(h):
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], np.float32) / 255


def vgrad(*stops):
    """Vertical gradient through (position 0..1, colour) stops."""
    t = Y / N
    out = np.zeros((N, N, 3), np.float32)
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        m = (t >= p0) & (t <= p1)
        k = ((t - p0) / max(p1 - p0, 1e-6))[..., None]
        out = np.where(m[..., None], rgb(c0) * (1 - k) + rgb(c1) * k, out)
    return out


def over(img, color, alpha):
    a = np.clip(alpha, 0, 1)[..., None]
    c = rgb(color) if isinstance(color, str) else color
    return img * (1 - a) + c * a


def add(img, color, alpha):
    return img + (rgb(color) if isinstance(color, str) else color) * np.clip(alpha, 0, None)[..., None]


def edge(d, soft=1.0):
    """Coverage from a signed distance (negative inside)."""
    return np.clip(0.5 - d / soft, 0, 1)


def circle(cx, cy, r):
    return np.hypot(X - cx, Y - cy) - r


def box(x0, y0, x1, y1, r=0.0):
    cx, cy, hx, hy = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 - r, (y1 - y0) / 2 - r
    qx, qy = np.abs(X - cx) - hx, np.abs(Y - cy) - hy
    return np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0) - r


def tri(p0, p1, p2):
    """Signed distance-ish to a triangle (exact enough for antialiasing)."""
    ds = []
    pts = [p0, p1, p2]
    gx, gy = sum(p[0] for p in pts) / 3, sum(p[1] for p in pts) / 3
    for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
        ex, ey = bx - ax, by - ay
        L = math.hypot(ex, ey)
        s = 1 if ((gx - ax) * ey - (gy - ay) * ex) < 0 else -1  # the centroid is inside
        ds.append(s * ((X - ax) * ey - (Y - ay) * ex) / L)
    return np.maximum(np.maximum(ds[0], ds[1]), ds[2])


def ridge(base, amp, freqs, seed):
    """A skyline y(x) from a few sines."""
    r = np.random.default_rng(seed)
    y = np.full(N, base, np.float32)
    for f in freqs:
        y += amp / f * np.sin(np.arange(N) * f * 2 * math.pi / N + r.uniform(0, 6.3))
    return y


def below(line, soft=1.2):
    return np.clip((Y - line[None, :]) / soft + 0.5, 0, 1)


def stars(img, n, seed, ymax=N, color="#ffffff", big=0.08):
    r = np.random.default_rng(seed)
    for _ in range(n):
        x, y = r.uniform(0, N), r.uniform(0, ymax)
        rad = r.uniform(0.6, 1.4) if r.random() > big else r.uniform(1.6, 2.4)
        img = add(img, color, edge(circle(x, y, rad), 1.2) * r.uniform(0.4, 1.0))
    return img


def glow(cx, cy, r):
    return np.exp(-((X - cx) ** 2 + (Y - cy) ** 2) / (2 * r * r))


# ── the scenes ──

def starfield_racer():
    img = vgrad((0, "#1a0b3d"), (0.45, "#6b1f6e"), (0.6, "#f2665a"), (0.62, "#1a0b3d"), (1, "#0d0620"))
    img = stars(img, 70, 1, ymax=260)
    sun = circle(256, 300, 120)
    bands = (np.sin((Y - 300) * 0.22) > -0.2) | (Y < 270)
    sun_col = vgrad((0, "#ffe46b"), (0.5, "#ffd15c"), (0.62, "#ff4f7b"), (1, "#ff4f7b"))
    a = edge(sun) * bands * (Y < 318)
    img = img * (1 - a[..., None]) + sun_col * a[..., None]
    img = add(img, "#ff6a6a", glow(256, 300, 130) * 0.35)
    floor = Y > 318
    # perspective grid
    z = 1.0 / np.maximum(Y - 318, 1) * 60
    lines_h = np.abs(np.sin(z * 3.0)) < 0.12 + 0.002 * (Y - 318)
    vx = (X - 256) / np.maximum(Y - 318, 1)
    lines_v = np.abs(np.sin(vx * 9)) < 0.08 + 0.004 * (Y - 318) / 10
    grid = (lines_h | lines_v) & floor
    img = over(img, "#ff4fd8", grid * np.clip((Y - 318) / 120, 0.3, 1.0))
    img = add(img, "#ff4fd8", glow(256, 320, 60) * 0.25 * floor)
    # road
    road = tri((236, 318), (276, 318), (390, 512)) < 0
    road |= tri((236, 318), (122, 512), (390, 512)) < 0
    img = over(img, "#130826", road * 0.85)
    dash = road & (np.abs(X - 256) < 2 + (Y - 318) * 0.02) & (np.sin(z * 2.2) > 0)
    img = over(img, "#ffe46b", dash * 1.0)
    return img


def lantern_keep():
    img = vgrad((0, "#0b1a3a"), (0.7, "#1d3468"), (1, "#0a1226"))
    img = stars(img, 90, 2, ymax=330)
    img = over(img, "#f3efd8", edge(circle(400, 110, 44)))
    img = over(img, "#0b1a3a", edge(circle(420, 98, 40)) * 0.9)
    img = add(img, "#8fb4ff", glow(400, 110, 90) * 0.18)
    keep = np.minimum(box(140, 220, 370, 512), box(110, 160, 170, 512))
    keep = np.minimum(keep, box(320, 140, 390, 512))
    keep = np.minimum(keep, tri((100, 165), (180, 165), (140, 95)))
    keep = np.minimum(keep, tri((312, 145), (398, 145), (355, 70)))
    cren = (np.sin(X * 0.5) > 0) & (Y > 206) & (Y < 222) & (X > 170) & (X < 322)
    keep = np.where(cren, -1, keep)
    hill = ridge(450, 30, (1, 2, 5), 7)
    img = over(img, "#070d1c", edge(keep))
    img = over(img, "#050912", below(hill))
    for (x, y) in [(140, 230), (140, 290), (355, 200), (355, 260), (230, 300), (280, 300), (255, 380)]:
        img = add(img, "#ffb347", glow(x, y, 26) * 0.55)
        img = over(img, "#ffd27a", edge(box(x - 7, y - 11, x + 7, y + 11, 6)))
    img = add(img, "#ff9a3c", glow(255, 470, 60) * 0.5)
    return img


def blocks_party():
    img = vgrad((0, "#12343b"), (1, "#0a1f24"))
    colors = ["#ff5d73", "#ffc145", "#59d2fe", "#7bd389", "#b388eb", "#ff8c42"]
    r = np.random.default_rng(3)
    cell = 52
    heights = [6, 8, 5, 9, 7, 4, 8, 6, 3]
    for col, hgt in enumerate(heights):
        for row in range(hgt):
            x0 = 22 + col * cell
            y0 = N - 20 - (row + 1) * cell
            c = colors[r.integers(len(colors))]
            img = over(img, "#000000", edge(box(x0 + 4, y0 + 6, x0 + cell + 2, y0 + cell + 4, 9), 3) * 0.35)
            img = over(img, c, edge(box(x0 + 2, y0 + 2, x0 + cell - 2, y0 + cell - 2, 9)))
            img = over(img, "#ffffff", edge(box(x0 + 9, y0 + 8, x0 + cell - 18, y0 + 14, 3)) * 0.35)
    # a falling piece
    for dx, dy in [(0, 0), (1, 0), (2, 0), (1, 1)]:
        x0, y0 = 170 + dx * cell, 40 + dy * cell
        img = over(img, "#ffffff", edge(box(x0 + 2, y0 + 2, x0 + cell - 2, y0 + cell - 2, 9)) * 0.92)
    img = add(img, "#59d2fe", glow(250, 80, 120) * 0.15)
    return img


def neon_drift():
    img = vgrad((0, "#07060f"), (1, "#141030"))
    for k, (col, ph, amp, yb) in enumerate([("#00e5ff", 0.0, 70, 190), ("#ff2bd6", 1.3, 90, 270),
                                            ("#9dff3c", 2.4, 60, 350), ("#ffb000", 3.1, 80, 420)]):
        yc = yb + amp * np.sin(X / N * 2 * math.pi * 0.9 + ph) * (0.4 + X / N)
        d = np.abs(Y - yc)
        img = add(img, col, np.exp(-(d / 14) ** 2) * 0.55)
        img = add(img, col, np.exp(-(d / 2.2) ** 2) * 1.0)
    # wet street reflection
    img = img * np.where(Y > 470, 0.6, 1.0)[..., None]
    img = add(img, "#2a1f5c", glow(256, 512, 200) * 0.4)
    return img


def probe():
    img = vgrad((0, "#02030a"), (1, "#0b1030"))
    img = stars(img, 160, 5)
    cx, cy, R = 300, 300, 150
    d = circle(cx, cy, R)
    bands = 0.5 + 0.5 * np.sin((Y - cy) * 0.09 + np.sin((X - cx) * 0.02) * 1.5)
    planet = over(np.zeros_like(img) + rgb("#c96f3b"), "#f2c48d", bands * 0.6)
    shade = np.clip(((X - cx) * -0.6 + (Y - cy) * -0.8) / R * 0.7 + 0.55, 0.08, 1.0)
    planet = planet * shade[..., None]
    a = edge(d)
    img = img * (1 - a[..., None]) + planet * a[..., None]
    img = add(img, "#f2a65a", np.exp(-np.maximum(d, 0) / 14) * 0.35 * (d > 0))
    # rings: an ellipse band, hidden behind the planet on its top half
    u, v = (X - cx), (Y - cy) * 3.2 + (X - cx) * 0.9
    rr = np.hypot(u, v)
    ring = ((rr > 200) & (rr < 290)) * (0.55 + 0.25 * np.sin(rr * 0.35))
    front = (v > 0) | (d > 0)
    img = over(img, "#e8d2b0", ring * front * 0.85)
    # the probe
    img = over(img, "#d8dde6", edge(box(98, 108, 122, 124, 3)))
    img = over(img, "#5ab0ff", edge(box(70, 112, 96, 120, 1)))
    img = over(img, "#5ab0ff", edge(box(124, 112, 150, 120, 1)))
    img = add(img, "#5ab0ff", glow(110, 116, 18) * 0.4)
    return img


def tidepool():
    img = vgrad((0, "#7fe0d6"), (0.35, "#1e9aa8"), (1, "#0a3a52"))
    for k in range(6):
        x0 = 60 + k * 85
        ray = tri((x0, -10), (x0 + 40, -10), (x0 - 80, 520)) < 0
        img = add(img, "#e8fff9", ray * 0.07)
    sand = ridge(420, 26, (1, 3, 6), 11)
    img = over(img, "#e3c58f", below(sand))
    img = over(img, "#c9a66b", below(sand + 30) * 0.6)
    r = np.random.default_rng(6)
    for _ in range(26):
        x, y, rad = r.uniform(20, 492), r.uniform(30, 400), r.uniform(4, 16)
        img = over(img, "#d9fbff", edge(np.abs(circle(x, y, rad)) - 1.2) * 0.8)
        img = over(img, "#ffffff", edge(circle(x - rad * 0.35, y - rad * 0.35, rad * 0.22)) * 0.8)
    # a starfish
    sx, sy = 330, 440
    ang = np.arctan2(Y - sy, X - sx)
    rad = 24 + 20 * np.cos(5 * ang) ** 2
    img = over(img, "#ff7a59", edge(np.hypot(X - sx, Y - sy) - rad, 1.5))
    # weed
    for wx in (90, 120, 430):
        sway = wx + 12 * np.sin(Y * 0.04 + wx)
        img = over(img, "#2f8f4e", edge(np.abs(X - sway) - 5) * (Y > 300) * (Y < 470))
    return img


def moss_and_mortar():
    img = vgrad((0, "#fff3d6"), (0.55, "#ffd9a8"), (1, "#f2b880"))
    img = over(img, "#fff8e8", edge(circle(120, 120, 46)))
    for k, (base, col) in enumerate([(300, "#9cc58a"), (350, "#6fa86a"), (410, "#4c8a53"), (465, "#2f6b3f")]):
        img = over(img, col, below(ridge(base, 40 - k * 6, (1, 2, 4), 20 + k)))
        if k == 1:
            # the tower, on the second hill
            img = over(img, "#b9b0a3", edge(box(300, 170, 360, 330, 3)))
            img = over(img, "#8a8175", edge(box(300, 170, 360, 330, 3)) * (np.sin(Y * 0.5) > 0.8) * 0.5)
            img = over(img, "#7a4b3a", edge(tri((290, 175), (370, 175), (330, 120))))
            img = over(img, "#3b2a24", edge(box(322, 280, 338, 330, 7)))
            img = over(img, "#3b2a24", edge(box(318, 205, 342, 228, 3)))
            img = over(img, "#5f9c5a", edge(circle(306, 172, 14)) * 0.8)
    for (x, y) in [(80, 380), (150, 400), (440, 360)]:
        img = over(img, "#f7f0e0", edge(box(x - 18, y - 12, x + 18, y + 12, 2)))
        img = over(img, "#a3452f", edge(tri((x - 24, y - 10), (x + 24, y - 10), (x, y - 32))))
    return img


def paper_kites():
    img = vgrad((0, "#2d1b4e"), (0.45, "#e0607e"), (0.75, "#ffb27a"), (1, "#ffe0a3"))
    img = add(img, "#ffd1a1", glow(256, 470, 140) * 0.5)
    sea = Y > 440
    img = over(img, "#3b3a6b", sea * 0.85)
    img = add(img, "#ffd1a1", sea * (np.sin(Y * 1.3 + np.sin(X * 0.05) * 3) > 0.7) * 0.3)
    for (cx, cy, s, col, tailc) in [(160, 150, 60, "#ffe066", "#ff6b6b"), (330, 110, 48, "#4ecdc4", "#ffe066"),
                                    (380, 260, 40, "#ff6b6b", "#4ecdc4")]:
        k1 = tri((cx, cy - s), (cx + s * 0.7, cy), (cx, cy + s * 1.2))
        k2 = tri((cx, cy - s), (cx, cy + s * 1.2), (cx - s * 0.7, cy))
        img = over(img, col, edge(k1))
        img = over(img, "#ffffff", edge(k2) * 0.25)
        img = over(img, col, edge(k2) * 0.75)
        # tail
        tx = cx + 8 * np.sin((Y - cy) * 0.05)
        tail = (np.abs(X - tx) < 1.5) & (Y > cy + s * 1.2) & (Y < cy + s * 1.2 + 120)
        img = over(img, "#2d1b4e", tail * 0.7)
        for j in range(4):
            by = cy + s * 1.2 + 25 + j * 26
            bx = cx + 8 * math.sin((by - cy) * 0.05)
            img = over(img, tailc, edge(tri((bx - 7, by - 5), (bx + 7, by - 5), (bx, by + 6))))
    return img


def hollow_pines():
    img = vgrad((0, "#cfe3e0"), (0.5, "#8fb3b0"), (1, "#3d5c5c"))
    layers = [(250, "#7fa3a0", 0.95), (320, "#5e8582", 1.0), (390, "#3f6461", 1.0), (460, "#22403e", 1.0)]
    for k, (base, col, a) in enumerate(layers):
        line = ridge(base, 30, (1, 3), 30 + k)
        m = below(line)
        r = np.random.default_rng(40 + k)
        for _ in range(9 + k * 2):
            x = r.uniform(0, N)
            h = r.uniform(60, 120) * (0.6 + k * 0.25)
            yb = line[int(x) % N] + 10
            m = np.maximum(m, edge(tri((x - h * 0.28, yb), (x + h * 0.28, yb), (x, yb - h))))
        img = over(img, col, m * a)
        img = over(img, "#e6f2ef", np.exp(-((Y - base + 10) / 30) ** 2) * 0.22)
    return img


def deep_signal():
    img = vgrad((0, "#050b1f"), (1, "#0d1b3d"))
    img = stars(img, 60, 9)
    sx, sy = 360, 150
    d = np.hypot(X - sx, Y - sy)
    rings = np.exp(-((np.mod(d, 46) - 23) / 2.5) ** 2) * np.exp(-d / 260)
    img = add(img, "#ffb547", rings * 0.9)
    img = add(img, "#ffb547", glow(sx, sy, 20) * 1.0)
    # the dish
    img = over(img, "#0a1430", below(ridge(460, 14, (1, 2), 9)))
    dish = np.maximum(circle(150, 360, 90), -(Y - (360 + (X - 150) * 0.55)))
    img = over(img, "#c8d3e6", edge(dish))
    img = over(img, "#8796b3", edge(dish + 6) * 0.6)
    img = over(img, "#c8d3e6", edge(box(140, 380, 160, 470, 2)))
    img = over(img, "#c8d3e6", edge(np.abs((Y - 360) - (X - 150) * -1.2) - 2) * (X > 150) * (X < 200) * (Y < 360))
    img = add(img, "#ffb547", glow(196, 302, 8) * 0.9)
    return img


def sunny_side_golf():
    img = vgrad((0, "#69b7ff"), (0.5, "#bfe3ff"), (1, "#bfe3ff"))
    img = over(img, "#ffffff", edge(circle(110, 90, 30)) * 0.9)
    img = over(img, "#ffffff", edge(circle(145, 80, 38)) * 0.9)
    img = over(img, "#ffffff", edge(circle(180, 95, 26)) * 0.9)
    img = over(img, "#fff4b0", edge(circle(420, 80, 40)))
    img = add(img, "#fff4b0", glow(420, 80, 80) * 0.3)
    for k, (base, col) in enumerate([(260, "#8fd16f"), (330, "#6cbf4f"), (410, "#4fa63a")]):
        img = over(img, col, below(ridge(base, 50, (1, 2), 50 + k)))
        img = over(img, "#ffffff", np.exp(-((Y - ridge(base, 50, (1, 2), 50 + k)[None, :] - 8) / 6) ** 2) * 0.12)
    # the green and the flag
    img = over(img, "#3e8f2f", edge(np.hypot((X - 330) / 2.4, Y - 352) - 28))
    img = over(img, "#173d12", edge(np.hypot((X - 336) / 1.6, Y - 352) - 6))
    img = over(img, "#f7f7f7", edge(box(334, 230, 338, 352, 1)))
    img = over(img, "#ff4d4d", edge(tri((338, 232), (338, 266), (384, 249))))
    img = over(img, "#ffffff", edge(circle(150, 448, 13)))
    img = over(img, "#d9d9d9", edge(circle(154, 452, 9)) * 0.4)
    return img


def comet_kitchen():
    img = vgrad((0, "#1b0f2e"), (1, "#3a1d4f"))
    img = stars(img, 120, 12)
    # the comet's tail along a diagonal
    u = ((X - 380) * -0.8 + (Y - 140) * 0.6)
    v = ((X - 380) * 0.6 + (Y - 140) * 0.8)
    tail = np.exp(-(v / (8 + np.maximum(u, 0) * 0.18)) ** 2) * np.exp(-np.maximum(u, 0) / 260) * (u > -10)
    img = add(img, "#7fe7ff", tail * 0.9)
    img = add(img, "#ffffff", glow(380, 140, 18) * 1.2)
    # a diner on the comet: a little cabin with a lit window
    img = over(img, "#e85d75", edge(box(320, 150, 400, 200, 10)))
    img = over(img, "#ffe9a8", edge(box(336, 162, 362, 184, 4)))
    img = over(img, "#ffffff", edge(box(330, 140, 390, 152, 5)))
    img = over(img, "#e85d75", edge(circle(160, 380, 70)) * 0.0)
    # an orange planet below
    d = circle(150, 470, 170)
    img = over(img, "#ff9f43", edge(d))
    img = over(img, "#e67e22", edge(d) * (np.sin(X * 0.05 + Y * 0.02) > 0.6) * 0.5)
    img = add(img, "#ff9f43", np.exp(-np.maximum(d, 0) / 20) * 0.3 * (d > 0))
    return img


SCENES = [starfield_racer, lantern_keep, blocks_party, neon_drift, probe, tidepool, moss_and_mortar,
          paper_kites, hollow_pines, deep_signal, sunny_side_golf, comet_kitchen]


def finish(img):
    img = np.clip(img, 0, 1)
    # a little grain, so gradients don't band
    img = img + RNG.normal(0, 0.008, img.shape).astype(np.float32)
    return (np.clip(img, 0, 1) * 255 + 0.5).astype(np.uint8)


def main():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "covers")
    os.makedirs(out, exist_ok=True)
    assert len(SCENES) == len(catalog.ENTRIES)
    for scene, entry in zip(SCENES, catalog.ENTRIES):
        pix = finish(scene())
        surf = pygame.surfarray.make_surface(pix.transpose(1, 0, 2))
        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            pygame.image.save(surf, tmp.name)
            dst = os.path.join(out, entry[0] + ".webp")
            subprocess.run(["cwebp", "-quiet", "-q", "88", "-m", "6", tmp.name, "-o", dst], check=True)
        print(dst, os.path.getsize(dst))


if __name__ == "__main__":
    main()
