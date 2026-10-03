#!/usr/bin/env python3
"""Draw the slice's 12 cover images: 512x512 WebP, no text on them.

No manifest has a cover yet, so the slice ships its own art, drawn here from
code so it can be regenerated. Each is painted at 2x and scaled down. Needs
Pillow and numpy, so run it in Docker (from spike/proto/c):

  docker run --rm -v "$PWD":/c -w /c python:3.13-slim \
    sh -c 'pip -q install pillow numpy && python tools/make_covers.py app/covers'
"""

import math
import os
import random
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

S = 1024  # painted at 2x
OUT = 512


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def vgrad(stops, w=S, h=S):
    """A vertical gradient through [(pos 0..1, "#rrggbb")]."""
    ys = np.linspace(0, 1, h)
    pos = [p for p, _ in stops]
    cols = np.array([hexrgb(c) for _, c in stops], dtype=float)
    out = np.stack([np.interp(ys, pos, cols[:, i]) for i in range(3)], axis=1)
    img = np.repeat(out[:, None, :], w, axis=1)
    return Image.fromarray(img.astype(np.uint8), "RGB")


def radial(size, center, radius, color, alpha=1.0, power=2.0):
    """An RGBA layer: color fading out from center."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    d = np.sqrt((xx - center[0]) ** 2 + (yy - center[1]) ** 2) / radius
    a = np.clip(1 - d, 0, 1) ** power * alpha
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., :3] = hexrgb(color)
    rgba[..., 3] = (a * 255).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA")


def over(base, layer):
    return Image.alpha_composite(base.convert("RGBA"), layer)


def stars(img, rng, n, ymax=1.0, color="#ffffff"):
    d = ImageDraw.Draw(img)
    c = hexrgb(color)
    for _ in range(n):
        x, y = rng.uniform(0, S), rng.uniform(0, S * ymax)
        r = rng.choice([1, 1, 1, 2, 2, 3])
        a = rng.randint(90, 255)
        d.ellipse((x - r, y - r, x + r, y + r), fill=c + (a,))
    return img


def ridge(rng, y0, rough, n=9):
    """A mountain ridge by midpoint displacement: S+1 heights."""
    pts = [y0 + rng.uniform(-rough, rough), y0 + rng.uniform(-rough, rough)]
    amp = rough
    for _ in range(n):
        new = []
        for a, b in zip(pts, pts[1:]):
            new += [a, (a + b) / 2 + rng.uniform(-amp, amp)]
        new.append(pts[-1])
        pts = new
        amp *= 0.55
    xs = np.linspace(0, S, len(pts))
    return np.interp(np.arange(S + 1), xs, pts)


def fill_below(img, heights, color):
    d = ImageDraw.Draw(img)
    poly = [(x, heights[x]) for x in range(0, S + 1, 2)] + [(S, S), (0, S)]
    d.polygon(poly, fill=color)


# ── the covers ──

def neon_drift(rng):
    img = vgrad([(0, "#12052e"), (0.45, "#5b1a6e"), (0.62, "#d8436b"), (0.62, "#0b0420"), (1, "#1a0838")])
    img = img.convert("RGBA")
    img = stars(img, rng, 90, 0.5)
    # A striped sun on the horizon.
    sun = Image.new("RGBA", (S, S))
    sg = vgrad([(0, "#ffe46b"), (1, "#ff3d8b")], 440, 440).convert("RGBA")
    mask = Image.new("L", (440, 440))
    md = ImageDraw.Draw(mask)
    md.ellipse((0, 0, 439, 439), fill=255)
    for i in range(7):
        y = 230 + i * 30
        md.rectangle((0, y, 440, y + 4 + i * 3), fill=0)
    sun.paste(sg, (292, 200), mask)
    img = over(img, radial((S, S), (512, 420), 420, "#ff4f9a", 0.55))
    img = Image.alpha_composite(img, sun)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 634, S, S), fill=(11, 4, 32, 255))
    hz = 634
    for i in range(-16, 17):  # the floor's grid, to a vanishing point
        d.line((512 + i * 18, hz, 512 + i * 150, S), fill=(54, 230, 255, 200), width=3)
    y, step = hz, 8
    while y < S:
        d.line((0, y, S, y), fill=(255, 79, 200, 210), width=3)
        step *= 1.32
        y += step
    return img.convert("RGB")


def peaks(rng):
    img = vgrad([(0, "#1d2b53"), (0.5, "#7e6b9e"), (0.75, "#f2a984"), (1, "#f6d5a8")]).convert("RGBA")
    img = over(img, radial((S, S), (700, 330), 230, "#fff3d6", 0.6))
    d = ImageDraw.Draw(img)
    d.ellipse((660, 290, 740, 370), fill=(255, 246, 225, 255))
    layers = ["#9a7fa6", "#7a5f8c", "#5a4572", "#3c2d55", "#231a38"]
    for i, col in enumerate(layers):
        h = ridge(rng, 430 + i * 110, 140 - i * 15)
        fill_below(img, h, col)
        # a little mist above each layer
        img = over(img, radial((S, S), (rng.uniform(0, S), 470 + i * 110), 380, "#f6d5a8", 0.12))
    return img.convert("RGB")


def moonlit_tide(rng):
    img = vgrad([(0, "#04102a"), (0.55, "#173a6b"), (1, "#0a1d3c")]).convert("RGBA")
    img = stars(img, rng, 120, 0.55)
    img = over(img, radial((S, S), (360, 300), 330, "#9ec9ff", 0.45))
    d = ImageDraw.Draw(img)
    d.ellipse((280, 220, 440, 380), fill=(240, 246, 255, 255))
    d.ellipse((330, 250, 360, 280), fill=(210, 222, 240, 255))
    d.ellipse((380, 300, 400, 320), fill=(214, 226, 244, 255))
    for i in range(9):  # waves, back to front
        y0 = 560 + i * 52
        amp = 10 + i * 3
        k = 0.012 + rng.uniform(0, 0.004)
        ph = rng.uniform(0, 6.28)
        top = [(x, y0 + amp * math.sin(x * k + ph)) for x in range(0, S + 8, 8)]
        shade = 30 + i * 9
        d.polygon(top + [(S, S), (0, S)], fill=(8, shade // 2 + 20, shade + 40, 255))
        d.line(top, fill=(150, 200, 255, 70 + i * 12), width=3)
    for i in range(14):  # the moon's reflection
        y = 580 + i * 30
        w = 120 - i * 5 + rng.uniform(-20, 20)
        d.rounded_rectangle((360 - w / 2, y, 360 + w / 2, y + 6), 3, fill=(230, 240, 255, 150 - i * 7))
    return img.convert("RGB")


def blocks_party(rng):
    img = vgrad([(0, "#2ec4b6"), (1, "#167d8a")]).convert("RGBA")
    img = over(img, radial((S, S), (512, 420), 600, "#cbf3f0", 0.35))
    d = ImageDraw.Draw(img)
    pal = ["#ff6b6b", "#ffd93d", "#6bcB77", "#4d96ff", "#c77dff", "#ff9f43"]
    a = 70  # cube edge
    ox, oy = 512, 300

    def iso(x, y, z):
        return (ox + (x - y) * a * 0.866, oy + (x + y) * a * 0.5 - z * a)

    def shade(c, f):
        r, g, b = hexrgb(c)
        return (int(r * f), int(g * f), int(b * f), 255)

    cubes = []
    for x in range(5):
        for y in range(5):
            hgt = max(0, 4 - max(x, y)) + (1 if rng.random() < 0.3 else 0)
            for z in range(hgt):
                cubes.append((x, y, z))
    cubes.sort(key=lambda c: (c[0] + c[1], c[2]))
    for x, y, z in cubes:
        c = pal[(x * 3 + y * 5 + z * 2) % len(pal)]
        top = [iso(x, y, z + 1), iso(x + 1, y, z + 1), iso(x + 1, y + 1, z + 1), iso(x, y + 1, z + 1)]
        left = [iso(x, y + 1, z + 1), iso(x + 1, y + 1, z + 1), iso(x + 1, y + 1, z), iso(x, y + 1, z)]
        right = [iso(x + 1, y, z + 1), iso(x + 1, y + 1, z + 1), iso(x + 1, y + 1, z), iso(x + 1, y, z)]
        d.polygon(top, fill=shade(c, 1.0))
        d.polygon(left, fill=shade(c, 0.72))
        d.polygon(right, fill=shade(c, 0.55))
        d.line(top + [top[0]], fill=(255, 255, 255, 90), width=2)
    for _ in range(40):  # confetti
        x, y = rng.uniform(0, S), rng.uniform(0, S)
        c = hexrgb(rng.choice(pal))
        ang = rng.uniform(0, math.pi)
        dx, dy = 14 * math.cos(ang), 14 * math.sin(ang)
        d.line((x - dx, y - dy, x + dx, y + dy), fill=c + (230,), width=7)
    return img.convert("RGB")


def ringworld(rng):
    img = vgrad([(0, "#0b0618"), (1, "#1c0f33")]).convert("RGBA")
    img = over(img, radial((S, S), (250, 800), 600, "#6a2c91", 0.5))
    img = over(img, radial((S, S), (850, 200), 450, "#1f6f8b", 0.45))
    img = stars(img, rng, 220)
    cx, cy, r = 540, 520, 250
    # The ring behind the planet.
    ring = Image.new("RGBA", (S, S))
    rd = ImageDraw.Draw(ring)
    for i in range(10):
        w = 470 + i * 14
        rd.ellipse((cx - w, cy - w * 0.22, cx + w, cy + w * 0.22),
                   outline=(255, 214, 150, 140 - i * 8), width=5)
    back = ring.crop((0, 0, S, cy))
    img.alpha_composite(back, (0, 0))
    # The planet: bands, then a shadow.
    yy, xx = np.mgrid[0:S, 0:S]
    dx, dy = (xx - cx) / r, (yy - cy) / r
    inside = dx ** 2 + dy ** 2 <= 1
    band = (np.sin(dy * 9 + np.sin(dx * 3) * 0.6) + 1) / 2
    base = np.array(hexrgb("#e07a5f"), float)
    alt = np.array(hexrgb("#f2cc8f"), float)
    col = base[None, None, :] * (1 - band[..., None]) + alt[None, None, :] * band[..., None]
    light = np.clip(1.15 - np.sqrt((dx + 0.45) ** 2 + (dy + 0.45) ** 2) * 0.75, 0.15, 1.1)
    col = np.clip(col * light[..., None], 0, 255)
    planet = np.zeros((S, S, 4), np.uint8)
    planet[..., :3] = col.astype(np.uint8)
    planet[..., 3] = (inside * 255).astype(np.uint8)
    img = Image.alpha_composite(img, Image.fromarray(planet, "RGBA"))
    front = ring.crop((0, cy, S, S))
    img.alpha_composite(front, (0, cy))
    d = ImageDraw.Draw(img)
    sx, sy = 230, 250  # a small courier ship with a trail
    for i in range(12):
        d.ellipse((sx - 40 - i * 14, sy + 12 + i * 6, sx - 30 - i * 14, sy + 22 + i * 6),
                  fill=(120, 230, 255, 200 - i * 15))
    d.polygon([(sx + 40, sy), (sx - 30, sy - 20), (sx - 20, sy + 30)], fill=(235, 240, 255, 255))
    return img.convert("RGB")


def fogwood(rng):
    img = vgrad([(0, "#c9d6c3"), (0.6, "#8fa89b"), (1, "#3d5a50")]).convert("RGBA")
    img = over(img, radial((S, S), (760, 260), 300, "#fff9e6", 0.55))
    rows = ["#9ab3a5", "#7d9a8c", "#5f8070", "#426656", "#2a4a3d", "#16302a"]
    for i, col in enumerate(rows):
        d = ImageDraw.Draw(img)
        base = 420 + i * 105
        x = rng.uniform(-60, 0)
        while x < S + 60:
            h = rng.uniform(170, 300) * (0.8 + i * 0.08)
            w = h * rng.uniform(0.32, 0.42)
            for t in range(4):  # tiers of a pine
                ty = base - h + t * h * 0.22
                tw = w * (0.45 + t * 0.2)
                d.polygon([(x, ty), (x - tw / 2, ty + h * 0.38), (x + tw / 2, ty + h * 0.38)], fill=col)
            d.rectangle((x - 6, base - 20, x + 6, base + 30), fill=col)
            x += w * rng.uniform(0.55, 0.9)
        d.rectangle((0, base + 20, S, S), fill=col)
        img = over(img, radial((S, S), (rng.uniform(0, S), base + 30), 700, "#dfe8de", 0.22))
    return img.convert("RGB")


def dune_runner(rng):
    img = vgrad([(0, "#f7b267"), (0.45, "#f79d65"), (0.6, "#f4845f"), (1, "#c8553d")]).convert("RGBA")
    img = over(img, radial((S, S), (300, 330), 300, "#fff1c1", 0.7))
    d = ImageDraw.Draw(img)
    d.ellipse((220, 250, 380, 410), fill=(255, 245, 214, 255))
    cols = [("#e9a25f", "#c97b45"), ("#dc8b4b", "#b5663a"), ("#c9743d", "#9a512f"), ("#a85a30", "#7a3d24")]
    for i, (lit, dark) in enumerate(cols):
        y0 = 520 + i * 120
        amp = 70 - i * 8
        k = 0.004 + i * 0.0012
        ph = rng.uniform(0, 6.28)
        crest = [(x, y0 + amp * math.sin(x * k + ph) + 20 * math.sin(x * k * 3.1 + ph)) for x in range(0, S + 8, 8)]
        d.polygon(crest + [(S, S), (0, S)], fill=dark)
        # The lit side: the crest shifted, so one slope catches the sun.
        lit_poly = [(x - 40, y + 30) for x, y in crest]
        d.polygon(crest + lit_poly[::-1], fill=lit)
    for i in range(3):  # a runner's dust trail
        d.ellipse((620 + i * 50, 560 - i * 8, 660 + i * 50, 580 - i * 8), fill=(255, 230, 190, 160 - i * 40))
    d.polygon([(600, 560), (620, 520), (640, 560)], fill=(60, 30, 25, 255))
    return img.convert("RGB")


def shape_shift(rng):
    img = Image.new("RGBA", (S, S), hexrgb("#f4ecd8") + (255,))
    d = ImageDraw.Draw(img)
    pal = ["#e63946", "#f4a261", "#2a9d8f", "#264653", "#e9c46a", "#1d3557"]
    n = 4
    c = S // n
    for gy in range(n):
        for gx in range(n):
            x0, y0 = gx * c, gy * c
            kind = rng.randrange(5)
            col = hexrgb(rng.choice(pal)) + (255,)
            col2 = hexrgb(rng.choice(pal)) + (255,)
            if kind == 0:
                corner = rng.randrange(4)
                cx = x0 + (c if corner in (1, 2) else 0)
                cy = y0 + (c if corner in (2, 3) else 0)
                d.pieslice((cx - c, cy - c, cx + c, cy + c), 0, 360, fill=col)
            elif kind == 1:
                d.ellipse((x0 + 20, y0 + 20, x0 + c - 20, y0 + c - 20), fill=col)
                d.ellipse((x0 + c / 3, y0 + c / 3, x0 + 2 * c / 3, y0 + 2 * c / 3), fill=col2)
            elif kind == 2:
                d.rectangle((x0, y0, x0 + c, y0 + c), fill=col)
                start = rng.choice([0, 90, 180, 270])
                d.pieslice((x0, y0, x0 + c, y0 + c), start, start + 180, fill=col2)
            elif kind == 3:
                for s in range(4):
                    d.rectangle((x0, y0 + s * c / 4, x0 + c, y0 + s * c / 4 + c / 8), fill=col)
            else:
                d.polygon([(x0, y0 + c), (x0 + c / 2, y0), (x0 + c, y0 + c)], fill=col)
    img = img.crop((0, 0, S, S))
    return img.convert("RGB")


def starfield_racer(rng):
    img = vgrad([(0, "#05010f"), (0.48, "#28104a"), (0.52, "#ff6f3c"), (0.53, "#0a0614"), (1, "#120a24")]).convert("RGBA")
    img = stars(img, rng, 200, 0.5)
    img = over(img, radial((S, S), (512, 520), 520, "#ff6f3c", 0.35))
    d = ImageDraw.Draw(img)
    hz = 535
    d.polygon([(500, hz), (524, hz), (900, S), (124, S)], fill=(30, 22, 48, 255))
    d.line((500, hz, 124, S), fill=(0, 229, 255, 255), width=6)
    d.line((524, hz, 900, S), fill=(0, 229, 255, 255), width=6)
    y, step = hz + 4, 6
    while y < S:  # dashes down the middle
        t = (y - hz) / (S - hz)
        d.polygon([(511 - 2 - t * 6, y), (513 + 2 + t * 6, y),
                   (513 + 2 + t * 8, y + step * 0.6), (511 - 2 - t * 8, y + step * 0.6)], fill=(255, 230, 120, 255))
        step *= 1.35
        y += step * 1.4
    for _ in range(60):  # speed streaks
        x = rng.uniform(0, S)
        y = rng.uniform(560, S)
        ln = rng.uniform(40, 160)
        ang = math.atan2(y - hz, x - 512)
        d.line((x, y, x + ln * math.cos(ang), y + ln * math.sin(ang)),
               fill=(180, 160, 255, rng.randint(60, 160)), width=2)
    # The racer, from behind.
    d.rounded_rectangle((440, 830, 584, 900), 18, fill=(240, 60, 110, 255))
    d.rounded_rectangle((462, 800, 562, 846), 14, fill=(255, 120, 150, 255))
    d.rectangle((450, 880, 480, 892), fill=(255, 40, 40, 255))
    d.rectangle((544, 880, 574, 892), fill=(255, 40, 40, 255))
    return img.convert("RGB")


def deep_kelp(rng):
    img = vgrad([(0, "#3fc1c9"), (0.4, "#16697a"), (1, "#062a3a")]).convert("RGBA")
    rays = Image.new("RGBA", (S, S))
    rd = ImageDraw.Draw(rays)
    for _ in range(7):
        x = rng.uniform(100, 900)
        w = rng.uniform(30, 90)
        rd.polygon([(x, 0), (x + w, 0), (x + w * 3 - 200, S), (x - 200, S)], fill=(220, 255, 250, 40))
    img = Image.alpha_composite(img, rays.filter(ImageFilter.GaussianBlur(14)))
    d = ImageDraw.Draw(img)
    for i in range(14):  # kelp
        x0 = rng.uniform(0, S)
        col = (30 + i * 4, 120 + i * 5, 80, 255)
        pts = []
        top = rng.uniform(250, 600)
        for y in range(S, int(top), -10):
            sway = 28 * math.sin(y * 0.015 + i) * (S - y) / S
            pts.append((x0 + sway, y))
        if len(pts) > 1:
            d.line(pts, fill=col, width=int(rng.uniform(10, 22)), joint="curve")
            for j in range(0, len(pts) - 4, 6):  # leaves
                px, py = pts[j]
                x1, x2 = (px, px + 40) if j % 12 else (px - 40, px)
                d.ellipse((x1, py - 8, x2, py + 8), fill=col)
    for _ in range(45):  # bubbles
        x, y, r = rng.uniform(0, S), rng.uniform(0, S), rng.uniform(4, 18)
        d.ellipse((x - r, y - r, x + r, y + r), outline=(220, 255, 255, 170), width=3)
        d.ellipse((x - r * 0.4, y - r * 0.5, x - r * 0.05, y - r * 0.15), fill=(255, 255, 255, 180))
    # A small fish.
    fx, fy = 640, 470
    d.ellipse((fx - 50, fy - 22, fx + 40, fy + 22), fill=(255, 166, 43, 255))
    d.polygon([(fx + 30, fy), (fx + 80, fy - 30), (fx + 80, fy + 30)], fill=(255, 140, 30, 255))
    d.ellipse((fx - 34, fy - 8, fx - 22, fy + 4), fill=(20, 20, 40, 255))
    return img.convert("RGB")


def lantern_keep(rng):
    img = vgrad([(0, "#1b1f3b"), (0.55, "#53354a"), (0.8, "#a64942"), (1, "#ff7844")]).convert("RGBA")
    img = stars(img, rng, 100, 0.45)
    d = ImageDraw.Draw(img)
    hill = ridge(rng, 860, 50)
    sil = (16, 12, 26, 255)
    # Towers, walls and crenellations.
    towers = [(250, 470, 110), (420, 380, 130), (610, 300, 150), (790, 450, 110)]
    for x, top, w in towers:
        d.rectangle((x - w / 2, top, x + w / 2, S), fill=sil)
        for k in range(4):
            cx = x - w / 2 + k * w / 3.4
            d.rectangle((cx, top - 26, cx + w / 7, top), fill=sil)
        d.polygon([(x - w / 2 - 14, top - 26), (x, top - 26 - w * 0.9), (x + w / 2 + 14, top - 26)], fill=sil)
    d.rectangle((180, 620, 860, S), fill=sil)
    for k in range(18):
        d.rectangle((180 + k * 38, 596, 180 + k * 38 + 20, 620), fill=sil)
    fill_below(img, hill, (10, 8, 18, 255))
    # The lantern in the high window, and its glow.
    img = over(img, radial((S, S), (610, 420), 260, "#ffb347", 0.55))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((592, 396, 628, 448), 14, fill=(255, 214, 120, 255))
    for wx, wy in ((250, 560), (420, 500), (790, 560), (330, 700), (700, 700)):
        d.rectangle((wx - 9, wy - 14, wx + 9, wy + 14), fill=(255, 190, 90, 230))
    for _ in range(30):  # fireflies
        x, y = rng.uniform(0, S), rng.uniform(700, S)
        img = over(img, radial((S, S), (x, y), 18, "#fff3a0", 0.8)) if rng.random() < 0.25 else img
        d = ImageDraw.Draw(img)
        d.ellipse((x - 3, y - 3, x + 3, y + 3), fill=(255, 245, 160, 255))
    return img.convert("RGB")


def petalfall(rng):
    img = vgrad([(0, "#0f3d2e"), (1, "#062019")]).convert("RGBA")
    img = over(img, radial((S, S), (512, 512), 520, "#2d6a4f", 0.6))
    d = ImageDraw.Draw(img)
    cx, cy = 512, 500
    rings = [(12, 330, "#ff8fab"), (10, 250, "#fb6f92"), (8, 170, "#ffc2d1"), (6, 95, "#ffb703")]
    for n, rad, col in rings:
        c = hexrgb(col) + (255,)
        off = rng.uniform(0, math.pi)
        for k in range(n):
            ang = off + k * 2 * math.pi / n
            px, py = cx + rad * 0.55 * math.cos(ang), cy + rad * 0.55 * math.sin(ang)
            petal = Image.new("RGBA", (int(rad), int(rad * 0.5)))
            pd = ImageDraw.Draw(petal)
            pd.ellipse((0, 0, rad - 1, rad * 0.5 - 1), fill=c)
            pd.line((rad * 0.1, rad * 0.25, rad * 0.9, rad * 0.25), fill=(255, 255, 255, 90), width=3)
            petal = petal.rotate(-math.degrees(ang), expand=True, resample=Image.BICUBIC)
            img.alpha_composite(petal, (int(px - petal.width / 2), int(py - petal.height / 2)))
    d = ImageDraw.Draw(img)
    d.ellipse((cx - 40, cy - 40, cx + 40, cy + 40), fill=(255, 221, 120, 255))
    for k in range(16):
        ang = k * 2 * math.pi / 16
        d.ellipse((cx + 26 * math.cos(ang) - 5, cy + 26 * math.sin(ang) - 5,
                   cx + 26 * math.cos(ang) + 5, cy + 26 * math.sin(ang) + 5), fill=(200, 110, 40, 255))
    for _ in range(26):  # falling petals
        x, y = rng.uniform(0, S), rng.uniform(0, S)
        r = rng.uniform(10, 22)
        petal = Image.new("RGBA", (int(r * 2), int(r)))
        ImageDraw.Draw(petal).ellipse((0, 0, r * 2 - 1, r - 1), fill=hexrgb("#ffc2d1") + (200,))
        petal = petal.rotate(rng.uniform(0, 360), expand=True, resample=Image.BICUBIC)
        img.alpha_composite(petal, (int(x), int(y)))
    return img.convert("RGB")


COVERS = [
    ("neon-drift", neon_drift),
    ("peaks-of-aurel", peaks),
    ("moonlit-tide", moonlit_tide),
    ("blocks-party", blocks_party),
    ("ringworld-courier", ringworld),
    ("fogwood", fogwood),
    ("dune-runner", dune_runner),
    ("shape-shift", shape_shift),
    ("starfield-racer", starfield_racer),
    ("deep-kelp", deep_kelp),
    ("lantern-keep", lantern_keep),
    ("petalfall", petalfall),
]


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "app/covers"
    os.makedirs(out, exist_ok=True)
    for i, (name, paint) in enumerate(COVERS):
        rng = random.Random(1000 + i)
        img = paint(rng).resize((OUT, OUT), Image.LANCZOS)
        path = os.path.join(out, f"{name}.webp")
        img.save(path, "WEBP", quality=86, method=6)
        print(path, os.path.getsize(path))


if __name__ == "__main__":
    main()
