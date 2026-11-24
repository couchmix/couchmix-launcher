"""Regenerate the bundled homescreen backdrops from the cover JPEGs (requires Pillow)."""

from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter


def main():
    covers = Path(__file__).resolve().parents[1] / "assets" / "covers"
    glass = covers / "glass"
    glass.mkdir(exist_ok=True)
    for cover in sorted(covers.glob("*.jpg")):
        with Image.open(cover) as image:
            square = image.convert("RGB").resize((720, 720), Image.Resampling.LANCZOS)
        # Glass receives its tint in RoomGlass, just like the room illustrations.
        # Keep this small, more strongly blurred sample independent of the time of day.
        sample = square.resize((320, 320), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(8))
        ImageEnhance.Color(sample).enhance(0.62).save(glass / cover.name, quality=90)
        softened = ImageEnhance.Color(square.filter(ImageFilter.GaussianBlur(9))).enhance(0.62)
        for mode, floor, contrast in (("light", 140, 0.43), ("dark", 17, 0.30)):
            folder = covers / mode
            folder.mkdir(exist_ok=True)
            tones = [int(floor + value * contrast) for value in range(256)]
            softened.point(tones * 3).save(folder / cover.name, quality=94)


if __name__ == "__main__":
    main()
