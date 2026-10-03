"""Drawing for slice A: one small interface, two backends.

SoftCanvas (A) is pygame as tuned as it goes: everything is composited into
the display surface in software, but only inside the rects that changed,
and pygame.display.update(rects) hands SDL just those, so it uploads the
span they enclose instead of the whole 8 MB frame that flip() sends.

GpuCanvas (A2) keeps every image as a texture and draws whole frames
through pygame._sdl2.video's Renderer (GLES2 on the Pi), so scaling and
blending happen on the GPU. Its window has an alpha channel, so the Home
menu can dim the paused game itself instead of a picture of it.

Images are made once as Surfaces and kept by key. The scene code draws
through Img handles and doesn't know which backend it's on.
"""

import collections
import os

import pygame


class Img:
    """A drawable image: a Surface (A) or a texture made from one (A2)."""
    __slots__ = ("surf", "tex", "w", "h")

    def __init__(self, surf):
        self.surf = surf
        self.tex = None
        self.w, self.h = surf.get_size()


class LRU(collections.OrderedDict):
    """Least recently used goes first, past limit entries or, with a size
    function, past limit bytes."""

    def __init__(self, limit, size=None):
        super().__init__()
        self.limit = limit
        self.size = size
        self.total = 0

    def get(self, key):
        v = super().get(key)
        if v is not None:
            self.move_to_end(key)
        return v

    def put(self, key, v):
        if self.size:
            self.total += self.size(v)
        self[key] = v
        self.move_to_end(key)
        while len(self) > 1 and (self.total if self.size else len(self)) > self.limit:
            _, old = self.popitem(last=False)
            if self.size:
                self.total -= self.size(old)


class Canvas:
    """What both backends share: the image and text caches."""

    def __init__(self, size):
        self.w, self.h = size
        self.images = {}
        # Rendered lines of text. A game page's are 30-odd lines of 100 KB+.
        self.texts = LRU(8 << 20, size=lambda img: img.w * img.h * 4)
        self.frames = 0  # presents, all told

    def image(self, key, make):
        img = self.images.get(key)
        if img is None:
            img = self.images[key] = Img(self.prepare(make()))
        return img

    def has(self, key):
        return key in self.images

    def held_mb(self):
        """What the caches hold, in MB of pixels: images, text, and (A) the
        scaled tiles and solid fills. On A2 images and text are textures:
        GPU memory on the Pi, but RAM under the sim's llvmpipe."""
        def mb(imgs):
            return round(sum(i.w * i.h * 4 for i in imgs) / 1e6, 1)
        out = {"images": mb(self.images.values()), "text": mb(self.texts.values())}
        for name in ("scaled", "solids"):
            cache = getattr(self, name, None)
            if cache is not None:
                out[name] = round(sum(sf.get_width() * sf.get_height() * 4 for sf in cache.values()) / 1e6, 1)
        return out

    def drop(self, prefix):
        for k in [k for k in self.images if isinstance(k, tuple) and k[0] == prefix]:
            del self.images[k]

    def text(self, font, text, color):
        key = (id(font), text, color)
        img = self.texts.get(key)
        if img is None:
            img = Img(self.prepare(font.render(text, True, color)))
            self.texts.put(key, img)
        return img

    def prepare(self, surf):
        return surf


def unset_alpha(surf):
    """Undo set_alpha(a). set_alpha(None) would also turn off blending on
    a per-pixel alpha surface, so later blits copied its alpha 0 as black."""
    surf.set_alpha(255 if surf.get_flags() & pygame.SRCALPHA else None)


class SoftCanvas(Canvas):
    def __init__(self, surface):
        super().__init__(surface.get_size())
        self.s = surface
        self.scaled = LRU(24)  # tiles caught mid-tween, by size
        self.solids = LRU(8)
        self.translucent = False

    def prepare(self, surf):
        return surf.convert_alpha() if surf.get_flags() & pygame.SRCALPHA else surf.convert()

    # ── a frame ──
    def regions(self, dirty, full):
        """The rects to redraw this frame: everything, or the dirty rects
        merged where they touch (SDL uploads the span they enclose anyway,
        but compositing the gap between them would be wasted)."""
        screen = pygame.Rect(0, 0, self.w, self.h)
        if full:
            return [screen]
        rects = [screen.clip(r) for r in dirty]
        rects = [r for r in rects if r.w > 0 and r.h > 0]
        merged = []
        for r in sorted(rects, key=lambda r: (r.y, r.x)):
            for i, m in enumerate(merged):
                if m.inflate(8, 8).colliderect(r):
                    merged[i] = m.union(r)
                    break
            else:
                merged.append(r)
        if len(merged) > 4:
            merged = [merged[0].unionall(merged[1:])]
        return merged

    def clip(self, rect):
        self.s.set_clip(rect)

    def visible(self, rect):
        c = self.s.get_clip()
        return c.colliderect(rect)

    def present(self, regions):
        pygame.display.update(regions)
        self.frames += 1

    # ── drawing ──
    def clear(self, color):
        self.s.fill(color[:3])

    def fill(self, rect, color):
        rect = pygame.Rect(rect)
        if len(color) < 4 or color[3] >= 255:
            self.s.fill(color[:3], rect)
            return
        if color[3] <= 0:
            return
        if color[:3] == (0, 0, 0):
            # A dim: multiply in place, no full-screen surface to blend from.
            m = 255 - color[3]
            self.s.fill((m, m, m), rect, special_flags=pygame.BLEND_RGB_MULT)
            return
        key = (rect.w, rect.h, color[:3])
        solid = self.solids.get(key)
        if solid is None:
            solid = pygame.Surface(rect.size).convert()
            solid.fill(color[:3])
            self.solids.put(key, solid)
        solid.set_alpha(color[3])
        self.s.blit(solid, rect)

    def draw(self, img, x, y, alpha=255, src=None):
        if alpha <= 0:
            return
        surf = img.surf
        if alpha < 255:
            surf.set_alpha(alpha)
        self.s.blit(surf, (x, y), src)
        if alpha < 255:
            unset_alpha(surf)

    def draw_scaled(self, img, rect, alpha=255):
        rect = pygame.Rect(rect)
        if rect.size == (img.w, img.h):
            return self.draw(img, rect.x, rect.y, alpha)
        if alpha <= 0 or not self.visible(rect):
            return
        key = (id(img), rect.w, rect.h)
        surf = self.scaled.get(key)
        if surf is None:
            surf = pygame.transform.smoothscale(img.surf, rect.size)
            self.scaled.put(key, surf)
        if alpha < 255:
            surf.set_alpha(alpha)
        self.s.blit(surf, rect)
        if alpha < 255:
            unset_alpha(surf)


class GpuCanvas(Canvas):
    def __init__(self, renderer, size, translucent):
        super().__init__(size)
        self.r = renderer
        self.translucent = translucent
        from pygame._sdl2 import video
        self.Texture = video.Texture

    def tex(self, img):
        if img.tex is None:
            img.tex = self.Texture.from_surface(self.r, img.surf)
            img.tex.blend_mode = 1  # SDL_BLENDMODE_BLEND, so alpha mod works on opaque images
            img.surf = None  # the texture has it now
        return img.tex

    def regions(self, dirty, full):
        return [pygame.Rect(0, 0, self.w, self.h)]

    def clip(self, rect):
        pass

    def visible(self, rect):
        return True

    def present(self, regions):
        self.r.present()
        self.frames += 1

    def clear(self, color):
        self.r.draw_blend_mode = 0
        self.r.draw_color = tuple(color) + (255,) * (4 - len(color))
        self.r.clear()

    def fill(self, rect, color):
        a = color[3] if len(color) > 3 else 255
        if a <= 0:
            return
        self.r.draw_blend_mode = 1 if a < 255 else 0
        self.r.draw_color = (color[0], color[1], color[2], a)
        self.r.fill_rect(pygame.Rect(rect))

    def draw(self, img, x, y, alpha=255, src=None):
        if alpha <= 0:
            return
        t = self.tex(img)
        t.alpha = alpha
        if src is None:
            t.draw(dstrect=(x, y, img.w, img.h))
        else:
            src = pygame.Rect(src)
            t.draw(srcrect=src, dstrect=(x, y, src.w, src.h))

    def draw_scaled(self, img, rect, alpha=255):
        if alpha <= 0:
            return
        t = self.tex(img)
        t.alpha = alpha
        t.draw(dstrect=pygame.Rect(rect))


# ── images made once ──

def aa_mask(size, radius, scale=4):
    """A white rounded-rect alpha mask with smooth corners: drawn big, then
    scaled down."""
    w, h = size
    big = pygame.Surface((w * scale, h * scale), pygame.SRCALPHA)
    pygame.draw.rect(big, (255, 255, 255, 255), big.get_rect(), border_radius=radius * scale)
    return pygame.transform.smoothscale(big, size)


def rounded(surf, radius):
    """surf with its corners cut round (a new SRCALPHA surface)."""
    out = pygame.Surface(surf.get_size(), pygame.SRCALPHA)
    out.blit(surf, (0, 0))
    out.blit(aa_mask(surf.get_size(), radius), (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    return out


def rounded_rect(size, radius, color):
    s = pygame.Surface(size, pygame.SRCALPHA)
    s.fill(color[:3] + (255,))
    s.blit(aa_mask(size, radius), (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    if len(color) > 3 and color[3] < 255:
        s.fill((255, 255, 255, color[3]), special_flags=pygame.BLEND_RGBA_MULT)
    return s


def blur(surf, factor):
    """A cheap blur: down by factor, then back up, twice."""
    w, h = surf.get_size()
    small = (max(1, w // factor), max(1, h // factor))
    for _ in range(2):
        surf = pygame.transform.smoothscale(pygame.transform.smoothscale(surf, small), (w, h))
    return surf


def halo(size, radius, margin, color, strength=1.0):
    """A soft glow around a size rounded rect, margin px each side."""
    w, h = size
    s = pygame.Surface((w + 2 * margin, h + 2 * margin), pygame.SRCALPHA)
    s.blit(rounded_rect((w + margin // 2, h + margin // 2), radius + margin // 4,
                        color[:3] + (int(255 * strength),)), (margin * 3 // 4, margin * 3 // 4))
    return blur(s, max(2, margin // 3))


def corner_cutouts(radius, color):
    """Four images that paint color outside a rounded corner: laid over a
    picture's corners they round it against a plain background."""
    r = radius
    full = pygame.Surface((2 * r, 2 * r), pygame.SRCALPHA)
    full.fill(color[:3] + (255,))
    hole = aa_mask((2 * r, 2 * r), r)
    hole.fill((0, 0, 0, 255), special_flags=pygame.BLEND_RGB_MULT)  # keep only alpha
    # alpha = 255 - mask alpha
    inv = pygame.Surface((2 * r, 2 * r), pygame.SRCALPHA)
    inv.fill((255, 255, 255, 255))
    inv.blit(hole, (0, 0), special_flags=pygame.BLEND_RGBA_SUB)
    full.blit(inv, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
    return [full.subsurface((0, 0, r, r)).copy(), full.subsurface((r, 0, r, r)).copy(),
            full.subsurface((0, r, r, r)).copy(), full.subsurface((r, r, r, r)).copy()]


def hgrad(size, stops):
    """A horizontal RGBA gradient through (position 0..1, rgba) stops."""
    w, h = size
    line = pygame.Surface((256, 1), pygame.SRCALPHA)
    for x in range(256):
        t = x / 255
        for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
            if p0 <= t <= p1:
                k = (t - p0) / max(p1 - p0, 1e-6)
                line.set_at((x, 0), tuple(int(a + (b - a) * k) for a, b in zip(c0, c1)))
                break
    return pygame.transform.smoothscale(line, (w, h))


def vgrad(size, stops):
    """The same, top to bottom."""
    w, h = size
    return pygame.transform.rotate(hgrad((h, w), stops), -90)


def font_path(name):
    for d in ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/truetype/freefont"):
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    return None
