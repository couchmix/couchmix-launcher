#!/usr/bin/env python3
"""Draws slice B's images: twelve 512 px covers, the focus glow and the
attract animation's blobs. Run once in the m4b-sim image (it has Pillow);
the output is committed under assets/.

  docker run --rm -v "$PWD":/spike m4b-sim python3 /spike/proto/b/make_assets.py

Covers are abstract key art with no text (the launcher writes the name),
drawn at 2x and scaled down so edges are smooth, with rounded corners.
"""

import math
import os
import random

from PIL import Image, ImageDraw, ImageFilter

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
SIZE = 512
SS = 2  # supersampling
S = SIZE * SS
RADIUS = 28


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def vgradient(top, bottom, size=S):
    img = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(img)
    for y in range(size):
        d.line([(0, y), (size, y)], fill=lerp(top, bottom, y / (size - 1)))
    return img


def radial(img, center, radius, color, alpha=1.0):
    """A soft radial glow added over img."""
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    steps = 60
    for i in range(steps, 0, -1):
        r = radius * i / steps
        a = int(255 * alpha * (1 - i / steps) ** 1.6)
        d.ellipse([center[0] - r, center[1] - r, center[0] + r, center[1] + r], fill=color + (a,))
    return Image.alpha_composite(img.convert("RGBA"), layer)


def over(img, draw_fn, blur=0):
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(layer))
    if blur:
        layer = layer.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(img.convert("RGBA"), layer)


# ── the twelve covers ──

def starfall(rnd):
    img = vgradient((14, 18, 52), (74, 34, 104))
    def stars(d):
        for _ in range(220):
            x, y = rnd.uniform(0, S), rnd.uniform(0, S * 0.8)
            r = rnd.choice((1.5, 2, 2.5, 3.5))
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rnd.randint(120, 255)))
    img = over(img, stars)
    def streaks(d):
        for _ in range(7):
            x, y = rnd.uniform(S * 0.1, S * 0.9), rnd.uniform(S * 0.05, S * 0.5)
            ln = rnd.uniform(120, 260)
            for k in range(30):
                t = k / 30
                d.line([(x - ln * t, y - ln * t * 0.55), (x - ln * (t + 0.04), y - ln * (t + 0.04) * 0.55)],
                       fill=(255, 236, 200, int(255 * (1 - t))), width=5)
    img = over(img, streaks)
    img = radial(img, (S * 0.68, S * 0.32), S * 0.3, (255, 220, 160), 0.5)
    def moon(d):
        cx, cy, r = S * 0.68, S * 0.32, S * 0.13
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 240, 210, 255))
        d.ellipse([cx - r * 0.55, cy - r * 1.15, cx + r * 1.45, cy + r * 0.85], fill=(0, 0, 0, 0))
    m = Image.new("RGBA", img.size, (0, 0, 0, 0))
    moon(ImageDraw.Draw(m))
    img = Image.alpha_composite(img, m)
    def hills(d):
        pts = [(0, S)]
        for i in range(41):
            x = S * i / 40
            pts.append((x, S * 0.82 + math.sin(i * 0.5) * 30 + math.sin(i * 1.3) * 14))
        pts.append((S, S))
        d.polygon(pts, fill=(10, 10, 30, 255))
    return over(img, hills)


def tidepool(rnd):
    img = vgradient((8, 92, 112), (4, 34, 60))
    img = radial(img, (S * 0.5, S * 0.42), S * 0.6, (120, 240, 230), 0.45)
    def ripples(d):
        cx, cy = S * 0.5, S * 0.45
        for i in range(1, 12):
            r = i * S * 0.055
            d.ellipse([cx - r, cy - r * 0.62, cx + r, cy + r * 0.62],
                      outline=(200, 255, 250, int(200 * (1 - i / 12))), width=6)
    img = over(img, ripples, blur=2)
    def bubbles(d):
        for _ in range(40):
            x, y = rnd.uniform(0, S), rnd.uniform(0, S)
            r = rnd.uniform(8, 40)
            d.ellipse([x - r, y - r, x + r, y + r], outline=(220, 255, 255, 170), width=4)
            d.ellipse([x - r * 0.45, y - r * 0.6, x - r * 0.1, y - r * 0.25], fill=(255, 255, 255, 180))
    return over(img, bubbles)


def ember_run(rnd):
    img = vgradient((255, 120, 60), (120, 20, 90))
    img = radial(img, (S * 0.5, S * 0.55), S * 0.45, (255, 230, 140), 0.6)
    def sun(d):
        cx, cy, r = S * 0.5, S * 0.52, S * 0.24
        for y in range(int(cy - r), int(cy + r)):
            t = (y - (cy - r)) / (2 * r)
            # bands cut out of the lower half
            if t > 0.5 and int((t - 0.5) * 18) % 2 == 1:
                continue
            w = math.sqrt(max(0, r * r - (y - cy) ** 2))
            d.line([(cx - w, y), (cx + w, y)], fill=lerp((255, 236, 120), (255, 90, 120), t) + (255,))
    img = over(img, sun)
    def ridge(d, base, amp, color, seed):
        r2 = random.Random(seed)
        pts = [(0, S)]
        x = 0
        while x <= S:
            pts.append((x, base - r2.uniform(0, amp)))
            x += r2.uniform(40, 110)
        pts += [(S, base - amp * 0.4), (S, S)]
        d.polygon(pts, fill=color)
    img = over(img, lambda d: ridge(d, S * 0.78, S * 0.2, (110, 24, 80, 255), 3))
    img = over(img, lambda d: ridge(d, S * 0.9, S * 0.16, (60, 10, 50, 255), 4))
    return img


def hexfield(rnd):
    img = vgradient((18, 26, 40), (8, 12, 20))
    img = radial(img, (S * 0.35, S * 0.4), S * 0.55, (40, 200, 255), 0.35)
    def hexes(d):
        r = S * 0.07
        h = r * math.sqrt(3)
        row = 0
        y = -h
        while y < S + h:
            x0 = 0 if row % 2 == 0 else 1.5 * r
            x = x0 - 3 * r
            while x < S + 3 * r:
                pts = [(x + r * math.cos(math.pi / 3 * k), y + r * math.sin(math.pi / 3 * k)) for k in range(6)]
                dist = math.hypot(x - S * 0.35, y - S * 0.4) / S
                a = max(30, int(230 - dist * 260))
                lit = rnd.random() < 0.12
                if lit:
                    d.polygon(pts, fill=(60, 220, 255, int(a * 0.55)))
                d.polygon(pts, outline=(90, 230, 255, a), width=5)
                x += 3 * r
            y += h / 2
            row += 1
    return over(img, hexes, blur=1)


def petal_drift(rnd):
    img = vgradient((255, 214, 226), (255, 244, 222))
    img = radial(img, (S * 0.7, S * 0.25), S * 0.5, (255, 255, 255), 0.6)
    def petals(d):
        cols = [(246, 130, 170), (250, 170, 190), (236, 100, 150), (255, 196, 120), (190, 150, 230)]
        for _ in range(70):
            x, y = rnd.uniform(-40, S + 40), rnd.uniform(-40, S + 40)
            r = rnd.uniform(18, 52)
            ang = rnd.uniform(0, math.pi)
            c = rnd.choice(cols)
            pts = []
            for k in range(24):
                t = 2 * math.pi * k / 24
                px, py = r * math.cos(t), r * 0.5 * math.sin(t)
                pts.append((x + px * math.cos(ang) - py * math.sin(ang), y + px * math.sin(ang) + py * math.cos(ang)))
            d.polygon(pts, fill=c + (rnd.randint(150, 235),))
    return over(img, petals, blur=1)


def neon_grid(rnd):
    img = vgradient((24, 6, 48), (60, 10, 70))
    horizon = S * 0.52
    img = radial(img, (S * 0.5, horizon), S * 0.55, (255, 60, 200), 0.55)
    def grid(d):
        d.rectangle([0, horizon, S, S], fill=(20, 0, 36, 255))
        for i in range(-14, 15):
            d.line([(S * 0.5 + i * 18, horizon), (S * 0.5 + i * 170, S)], fill=(255, 70, 220, 230), width=4)
        y, step = horizon, 6.0
        while y < S:
            d.line([(0, y), (S, y)], fill=(255, 70, 220, 230), width=4)
            step *= 1.28
            y += step
    img = over(img, grid)
    def sun(d):
        cx, cy, r = S * 0.5, horizon - 10, S * 0.2
        for y in range(int(cy - r), int(cy)):
            t = (y - (cy - r)) / r
            if t > 0.45 and int(t * 14) % 2 == 1:
                continue
            w = math.sqrt(max(0, r * r - (y - cy) ** 2))
            d.line([(cx - w, y), (cx + w, y)], fill=lerp((255, 240, 120), (255, 60, 160), t) + (255,))
    return over(img, sun)


def canopy(rnd):
    img = vgradient((30, 70, 50), (8, 26, 20))
    img = radial(img, (S * 0.5, S * 0.15), S * 0.6, (220, 255, 170), 0.4)
    def trees(d, n, base, hmin, hmax, color):
        for _ in range(n):
            x = rnd.uniform(-50, S + 50)
            h = rnd.uniform(hmin, hmax)
            w = h * 0.38
            for k in range(3):
                top = base - h + k * h * 0.22
                d.polygon([(x, top), (x - w * (0.6 + k * 0.2), top + h * 0.45), (x + w * (0.6 + k * 0.2), top + h * 0.45)],
                          fill=color)
            d.rectangle([x - 8, base - h * 0.1, x + 8, base], fill=color)
    img = over(img, lambda d: trees(d, 12, S * 0.75, S * 0.35, S * 0.5, (36, 96, 64, 255)))
    img = over(img, lambda d: trees(d, 10, S * 0.92, S * 0.4, S * 0.6, (14, 48, 34, 255)))
    img = over(img, lambda d: d.rectangle([0, S * 0.9, S, S], fill=(10, 34, 24, 255)))
    def flies(d):
        for _ in range(45):
            x, y = rnd.uniform(0, S), rnd.uniform(S * 0.3, S * 0.95)
            r = rnd.uniform(4, 9)
            d.ellipse([x - r * 3, y - r * 3, x + r * 3, y + r * 3], fill=(230, 255, 120, 50))
            d.ellipse([x - r, y - r, x + r, y + r], fill=(250, 255, 180, 230))
    return over(img, flies, blur=1)


def dune_sea(rnd):
    img = vgradient((250, 196, 120), (236, 140, 80))
    img = radial(img, (S * 0.74, S * 0.24), S * 0.3, (255, 250, 220), 0.8)
    img = over(img, lambda d: d.ellipse([S * 0.66, S * 0.16, S * 0.82, S * 0.32], fill=(255, 250, 230, 255)))
    layers = [(S * 0.55, (232, 150, 86)), (S * 0.66, (214, 120, 70)), (S * 0.77, (190, 96, 60)), (S * 0.88, (160, 72, 50))]
    for i, (base, col) in enumerate(layers):
        def dune(d, base=base, col=col, i=i):
            pts = [(0, S)]
            for k in range(81):
                x = S * k / 80
                pts.append((x, base + math.sin(k * 0.16 + i * 1.7) * 34 + math.sin(k * 0.05 + i) * 40))
            pts.append((S, S))
            d.polygon(pts, fill=col + (255,))
        img = over(img, dune)
    return img


def glacier(rnd):
    img = vgradient((200, 236, 255), (60, 120, 190))
    pts = [(rnd.uniform(0, S), rnd.uniform(0, S)) for _ in range(70)]
    pts += [(0, 0), (S, 0), (0, S), (S, S), (S / 2, 0), (0, S / 2), (S, S / 2), (S / 2, S)]
    def shards(d):
        # A cheap triangulation: each point to its two nearest neighbours.
        for p in pts:
            near = sorted(pts, key=lambda q: (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2)[1:3]
            t = (p[1] / S + rnd.uniform(-0.15, 0.15))
            c = lerp((235, 250, 255), (70, 130, 200), max(0, min(1, t)))
            d.polygon([p, near[0], near[1]], fill=c + (170,))
            d.line([p, near[0], near[1], p], fill=(255, 255, 255, 120), width=3)
    img = over(img, shards)
    return radial(img, (S * 0.3, S * 0.2), S * 0.4, (255, 255, 255), 0.5)


def orbital(rnd):
    img = vgradient((6, 8, 20), (16, 12, 40))
    def stars(d):
        for _ in range(260):
            x, y = rnd.uniform(0, S), rnd.uniform(0, S)
            r = rnd.choice((1, 1.5, 2, 3))
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rnd.randint(80, 230)))
    img = over(img, stars)
    cx, cy, r = S * 0.46, S * 0.54, S * 0.24
    img = radial(img, (cx, cy), r * 1.8, (90, 160, 255), 0.45)
    def orbits(d):
        for k, rr in enumerate((1.6, 2.1, 2.7)):
            d.ellipse([cx - r * rr, cy - r * rr * 0.4, cx + r * rr, cy + r * rr * 0.4],
                      outline=(160, 190, 255, 110 - k * 25), width=3)
    img = over(img, orbits)
    planet = vgradient((120, 200, 255), (40, 60, 160), size=int(2 * r))
    mask = Image.new("L", planet.size, 0)
    ImageDraw.Draw(mask).ellipse([0, 0, 2 * r - 1, 2 * r - 1], fill=255)
    pl = Image.new("RGBA", img.size, (0, 0, 0, 0))
    pl.paste(planet, (int(cx - r), int(cy - r)), mask)
    img = Image.alpha_composite(img, pl)
    def ring(d):
        d.ellipse([cx - r * 1.55, cy - r * 0.32, cx + r * 1.55, cy + r * 0.32], outline=(255, 220, 160, 220), width=14)
    img = over(img, ring)
    def moon(d):
        mx, my = cx + r * 2.1 * math.cos(-0.6), cy + r * 0.84 * math.sin(-0.6)
        d.ellipse([mx - 26, my - 26, mx + 26, my + 26], fill=(230, 230, 240, 255))
    return over(img, moon)


def pixel_pals(rnd):
    img = Image.new("RGBA", (S, S), (255, 214, 64, 255))
    d = ImageDraw.Draw(img)
    cell = S // 16
    for y in range(16):
        for x in range(16):
            if (x + y) % 2 == 0:
                d.rectangle([x * cell, y * cell, (x + 1) * cell - 1, (y + 1) * cell - 1], fill=(255, 200, 40, 255))
    sprite = [
        "....XXXXXX....",
        "..XXXXXXXXXX..",
        ".XXXXXXXXXXXX.",
        ".XXWWXXXXWWXX.",
        "XXXWKXXXXWKXXX",
        "XXXWKXXXXWKXXX",
        "XXXXXXXXXXXXXX",
        "XXPPXXXXXXPPXX",
        "XXXXXKKKKXXXXX",
        "XXXXXXKKXXXXXX",
        ".XXXXXXXXXXXX.",
        ".XX.XX..XX.XX.",
        ".XX.XX..XX.XX.",
    ]
    colors = {"X": (60, 180, 120), "W": (255, 255, 255), "K": (24, 30, 40), "P": (255, 130, 150)}
    px = S // 20
    ox, oy = (S - 14 * px) // 2, (S - 13 * px) // 2 + px
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).ellipse([ox, oy + 12.5 * px, ox + 14 * px, oy + 14.5 * px], fill=(120, 80, 0, 120))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(10)))
    d = ImageDraw.Draw(img)
    for row, line in enumerate(sprite):
        for col, ch in enumerate(line):
            if ch in colors:
                d.rectangle([ox + col * px, oy + row * px, ox + (col + 1) * px - 1, oy + (row + 1) * px - 1],
                            fill=colors[ch] + (255,))
    return img


def rainfall(rnd):
    img = vgradient((30, 40, 80), (10, 14, 30))
    img = radial(img, (S * 0.5, S * 0.7), S * 0.6, (255, 170, 90), 0.3)
    def city(d):
        x = 0
        while x < S:
            w = rnd.uniform(50, 120)
            h = rnd.uniform(S * 0.2, S * 0.5)
            d.rectangle([x, S * 0.78 - h, x + w, S * 0.78], fill=(16, 20, 42, 255))
            for wy in range(int(S * 0.78 - h + 16), int(S * 0.78 - 10), 26):
                for wx in range(int(x + 10), int(x + w - 12), 22):
                    if rnd.random() < 0.35:
                        d.rectangle([wx, wy, wx + 10, wy + 12], fill=(255, 200, 110, 220))
            x += w + rnd.uniform(4, 16)
        d.rectangle([0, S * 0.78, S, S], fill=(12, 16, 34, 255))
    img = over(img, city)
    def reflections(d):
        for _ in range(60):
            x, y = rnd.uniform(0, S), rnd.uniform(S * 0.8, S)
            d.line([(x, y), (x + rnd.uniform(20, 60), y)], fill=(255, 190, 110, 90), width=4)
        for _ in range(14):
            x, y = rnd.uniform(0, S), rnd.uniform(S * 0.82, S * 0.98)
            r = rnd.uniform(16, 50)
            d.ellipse([x - r, y - r * 0.25, x + r, y + r * 0.25], outline=(170, 200, 255, 120), width=3)
    img = over(img, reflections)
    def rain(d):
        for _ in range(240):
            x, y = rnd.uniform(-50, S), rnd.uniform(-50, S)
            ln = rnd.uniform(30, 70)
            d.line([(x, y), (x + ln * 0.25, y + ln)], fill=(190, 210, 255, rnd.randint(70, 160)), width=3)
    return over(img, rain)


COVERS = [starfall, tidepool, ember_run, hexfield, petal_drift, neon_grid,
          canopy, dune_sea, glacier, orbital, pixel_pals, rainfall]


def finish(img):
    """Vignette, scale to 512 and round the corners."""
    img = img.convert("RGBA")
    vig = Image.new("L", img.size, 0)
    ImageDraw.Draw(vig).ellipse([-S * 0.25, -S * 0.25, S * 1.25, S * 1.25], fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(S * 0.12))
    dark = Image.new("RGBA", img.size, (0, 0, 0, 90))
    dark.putalpha(Image.eval(vig, lambda v: int(90 * (1 - v / 255))))
    img = Image.alpha_composite(img, dark)
    img = img.resize((SIZE, SIZE), Image.LANCZOS)
    mask = Image.new("L", (SIZE * 4, SIZE * 4), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, SIZE * 4 - 1, SIZE * 4 - 1], RADIUS * 4, fill=255)
    img.putalpha(mask.resize((SIZE, SIZE), Image.LANCZOS))
    return img


def glow():
    """The focus glow, for a BorderImage with 64 px borders: a soft rounded
    rectangle in the accent colour, stretched by the launcher."""
    n = 192
    img = Image.new("RGBA", (n, n), (255, 196, 64, 0))
    a = Image.new("L", (n, n), 0)
    ImageDraw.Draw(a).rounded_rectangle([56, 56, n - 57, n - 57], 24, fill=255)
    a = a.filter(ImageFilter.GaussianBlur(18))
    img.putalpha(a)
    return img


def blob(color):
    n = 256
    img = Image.new("RGBA", (n, n), color + (0,))
    a = Image.new("L", (n, n), 0)
    d = ImageDraw.Draw(a)
    for i in range(64, 0, -1):
        r = n / 2 * i / 64
        d.ellipse([n / 2 - r, n / 2 - r, n / 2 + r, n / 2 + r], fill=int(255 * (1 - i / 64) ** 1.5))
    img.putalpha(a.filter(ImageFilter.GaussianBlur(4)))
    return img


def main():
    os.makedirs(os.path.join(OUT, "covers"), exist_ok=True)
    for i, fn in enumerate(COVERS):
        img = finish(fn(random.Random(1000 + i)))
        path = os.path.join(OUT, "covers", f"{i + 1:02d}-{fn.__name__.replace('_', '-')}.png")
        img.save(path, optimize=True)
        print(path, os.path.getsize(path))
    glow().save(os.path.join(OUT, "glow.png"), optimize=True)
    for name, col in (("a", (90, 80, 255)), ("b", (20, 200, 190)), ("c", (240, 70, 170))):
        blob(col).save(os.path.join(OUT, f"blob-{name}.png"), optimize=True)


if __name__ == "__main__":
    main()
