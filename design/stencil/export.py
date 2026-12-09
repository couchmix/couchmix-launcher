"""Rebuild website logo.webp and hero.webp from one shared spray-painted COUCHMIX stencil impression.

Both assets use the exact same painted pixels from design/stencil/couchmix-sprayed.webp
(sprayed directly from website/assets/couchmix.svg), with logo.webp keeping COUCHMIX on
one line and hero.webp stacking COUCH over MIX behind design/stencil/hardware.webp.
"""

from hashlib import sha256
from pathlib import Path
import re

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
SITE = HERE.parents[1] / "website"
ASSETS = SITE / "assets"

# Split between COUCH (x<=814) and MIX (x>=907) in couchmix-sprayed.webp (1344x756).
SPLIT_X = 860
# Vertical slice capturing full overspray above cap line (y~296) and drips below (y~495).
TOP_Y = 250
BOT_Y = 532


def load_painted_parts():
    """Extract COUCH and MIX as clean RGBA layers with #101012 ink + authentic overspray alpha."""
    with Image.open(HERE / "couchmix-sprayed.webp") as src:
        rgb = np.asarray(src.convert("RGB"), dtype=np.float32)

    lum = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    # Preserve authentic velvety matte-black tone, fine aerosol grain, and feathery overspray;
    # cleanly zero out only the pure white scan floor (>=250).
    alpha = np.clip((250.0 - lum) / 238.0, 0.0, 1.0)
    # Keep rich dense ink deep matte black (#101012) while keeping grey/mist variation intact
    rgba = np.zeros((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    rgba[:, :, 0] = 16
    rgba[:, :, 1] = 16
    rgba[:, :, 2] = 18
    rgba[:, :, 3] = np.uint8(np.round(alpha * 255.0))
    full = Image.fromarray(rgba, mode="RGBA")

    couch = full.crop((16, TOP_Y, SPLIT_X, BOT_Y))
    mix = full.crop((SPLIT_X, TOP_Y, full.width - 16, BOT_Y))
    return couch, mix


def build_logo(couch: Image.Image, mix: Image.Image) -> Image.Image:
    """Composite COUCH and MIX onto one line at the tight couchmix.svg kerning."""
    # In the sprayed sheet, COUCH ink spans x=36..798 (relative to crop x=16),
    # and MIX ink spans x=47..418 (relative to crop x=860).
    # In couchmix.svg, the gap between H right edge (1145) and M left edge (1178) is 33/251 = 0.131 * cap_h (~22px here).
    mix_offset_x = 798 + 22 - 47  # 773
    total_w = mix_offset_x + mix.width
    total_h = couch.height

    canvas = Image.new("RGBA", (total_w, total_h), (16, 16, 18, 0))
    canvas.alpha_composite(couch, (0, 0))
    canvas.alpha_composite(mix, (mix_offset_x, 0))

    # Tightly crop empty transparent margins while preserving full overspray and drips
    bbox = canvas.getbbox()
    if bbox:
        pad = 6
        x0 = max(0, bbox[0] - pad)
        y0 = max(0, bbox[1] - pad)
        x1 = min(canvas.width, bbox[2] + pad)
        y1 = min(canvas.height, bbox[3] + pad)
        canvas = canvas.crop((x0, y0, x1, y1))

    # Export crisp Retina single-line nav wordmark
    target_w = 880
    target_h = round(canvas.height * (target_w / canvas.width))
    return canvas.resize((target_w, target_h), Image.Resampling.LANCZOS)


def paste_rgba(base: Image.Image, layer: Image.Image, dx: int, dy: int) -> None:
    """Alpha-composite layer onto base cleanly even when dx or dy is negative."""
    sx = max(0, -dx)
    sy = max(0, -dy)
    tx = max(0, dx)
    ty = max(0, dy)
    base.alpha_composite(layer, dest=(tx, ty), source=(sx, sy))


def build_hero(couch: Image.Image, mix: Image.Image) -> Image.Image:
    """Stack COUCH over MIX using the exact same painted impression behind hardware.webp."""
    with Image.open(HERE / "hardware.webp") as hw_im:
        hardware = hw_im.convert("RGBA")

    # Scale painted impression to match the hero's monumental cap height (~246px, matching couchmix.svg 251px)
    scale = 1.485
    couch_big = couch.resize(
        (round(couch.width * scale), round(couch.height * scale)),
        Image.Resampling.LANCZOS,
    )
    mix_big = mix.resize(
        (round(mix.width * scale), round(mix.height * scale)),
        Image.Resampling.LANCZOS,
    )

    hero = Image.new("RGBA", hardware.size, "white")
    # Optically left-align round C (core left x~59) with straight M stem (core left x~61)
    # so the stacked COUCH / MIX sits cleanly aligned on the left edge behind the console.
    paste_rgba(hero, couch_big, -20, -28)
    paste_rgba(hero, mix_big, -12, 266)
    hero.alpha_composite(hardware)
    return hero.convert("RGB")


def export():
    couch, mix = load_painted_parts()

    logo = build_logo(couch, mix)
    logo.save(ASSETS / "logo.webp", lossless=True, method=6)

    hero = build_hero(couch, mix)
    hero.save(ASSETS / "hero.webp", quality=94, method=6)

    page = SITE / "index.html"
    html = page.read_text()
    for name, image in [("logo", logo), ("hero", hero)]:
        url = f"assets/{name}.webp"
        version = sha256((SITE / url).read_bytes()).hexdigest()[:8]
        tag = rf'(<img\b[^>]*?src="){re.escape(url)}(?:\?v=[0-9a-f]+)?("[^>]*>)'

        def update(match):
            element = match[1] + url + "?v=" + version + match[2]
            element = re.sub(r'\bwidth="\d+"', f'width="{image.width}"', element)
            return re.sub(r'\bheight="\d+"', f'height="{image.height}"', element)

        html, count = re.subn(tag, update, html)
        if count < 1:
            raise ValueError(f"Expected at least one {name} image in {page}")
    page.write_text(html)
    print(f"logo.webp: {logo.size} ({(ASSETS / 'logo.webp').stat().st_size} bytes)")
    print(f"hero.webp: {hero.size} ({(ASSETS / 'hero.webp').stat().st_size} bytes)")


if __name__ == "__main__":
    export()
