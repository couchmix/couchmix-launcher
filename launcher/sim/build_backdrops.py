"""Regenerate the bundled homescreen backdrops from the cover JPEGs (requires Pillow)."""

from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter


def main():
    covers = Path(__file__).resolve().parents[1] / "assets" / "covers"
    for cover in sorted(covers.glob("*.jpg")):
        with Image.open(cover) as image:
            square = image.convert("RGB").resize((720, 720), Image.Resampling.LANCZOS)
        softened = ImageEnhance.Color(square.filter(ImageFilter.GaussianBlur(9))).enhance(0.62)
        for mode, floor, contrast in (("light", 140, 0.43), ("dark", 17, 0.30)):
            folder = covers / mode
            folder.mkdir(exist_ok=True)
            tones = [int(floor + value * contrast) for value in range(256)]
            softened.point(tones * 3).save(folder / cover.name, quality=94)


if __name__ == "__main__":
    main()
