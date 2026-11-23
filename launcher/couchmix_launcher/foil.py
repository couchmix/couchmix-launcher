"""Two reflection colors from the room or game backdrop currently on screen."""

import colorsys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QSize, QUrl
from PySide6.QtGui import QImageReader

ASSETS = Path(__file__).resolve().parents[1] / "assets"


@lru_cache(maxsize=128)
def backdrop_colors(url, light):
    path = Path(QUrl(url).toLocalFile()).resolve()
    reader = QImageReader(str(path))
    reader.setScaledSize(QSize(40, 32))
    image = reader.read() if path.is_relative_to(ASSETS) and path.suffix == ".jpg" else None

    # Group similar hues across the scene. Weight by chroma so a grey wall or
    # a white title does not drown out colors that the eye actually notices.
    bins = 36
    votes = [0.0] * bins
    chromas = []
    if image and not image.isNull():
        for y in range(image.height()):
            for x in range(image.width()):
                color = image.pixelColor(x, y)
                r, g, b, _ = color.getRgbF()
                chroma = max(r, g, b) - min(r, g, b)
                chromas.append(chroma)
                votes[round(color.hsvHueF() * bins) % bins] += chroma ** 2

    weights = [votes[i] + .5 * (votes[i - 1] + votes[(i + 1) % bins]) for i in range(bins)]
    primary = max(range(bins), key=weights.__getitem__)
    # Look for a distinct second hue. Monochromatic artwork gets a nearby
    # hue for the tilt of the foil, and monochrome artwork stays silver.
    candidates = [i for i in range(bins) if 3 <= (i - primary) % bins <= bins - 3]
    secondary = max(candidates, key=weights.__getitem__)
    if weights[secondary] < .10 * weights[primary]:
        secondary = (primary + 2) % bins
    chromas.sort()
    strength = min(.73, 4.5 * chromas[int(len(chromas) * .85)]) if chromas else 0.0
    def tone(bucket, level):
        rgb = colorsys.hls_to_rgb(bucket / bins, level, strength)
        return "#" + "".join(f"{round(c * 255):02x}" for c in rgb)

    return [tone(primary, .34 if light else .65), tone(secondary, .43 if light else .72)]
