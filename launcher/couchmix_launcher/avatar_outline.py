"""Render a round focus outline from an avatar PNG's alpha channel."""

import re
from functools import lru_cache
from math import isqrt
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQuick import QQuickImageProvider

from .profiles import AVATARS

ART = Path(__file__).resolve().parent.parent / "assets" / "avatars"


def disk_offsets(radius):
    for dy in range(-radius, radius + 1):
        half_width = isqrt(radius * radius - dy * dy)
        for dx in range(-half_width, half_width + 1):
            yield dx, dy


@lru_cache(maxsize=64)
def expanded_alpha(avatar, radius):
    source = QImage(str(ART / (avatar.lower() + ".png")))
    if source.isNull():
        return QImage()

    # The PNG defines the silhouette. Threshold once without dithering so the
    # tinted stroke is solid even along translucent edges of the artwork.
    mask = source.convertToFormat(QImage.Format_Alpha8)
    mask.reinterpretAsFormat(QImage.Format_Grayscale8)
    mask = mask.convertToFormat(QImage.Format_Mono, Qt.ThresholdDither).convertToFormat(QImage.Format_RGB32)
    w, h = mask.width(), mask.height()

    # A small morphological opening keeps the focus stroke on substantial
    # features. The original whiskers and antennae are painted on top.
    cleanup = 2
    padded = mask.copy(-cleanup, -cleanup, w + 2 * cleanup, h + 2 * cleanup)
    eroded = QImage(w, h, QImage.Format_RGB32)
    eroded.fill(QColor("white"))
    with QPainter(eroded) as painter:
        painter.setCompositionMode(QPainter.CompositionMode_Darken)
        for dx, dy in disk_offsets(cleanup):
            painter.drawImage(dx - cleanup, dy - cleanup, padded)

    # Restore the eroded edge and expand it by the focus radius in one pass.
    dilated = QImage(w + 2 * radius, h + 2 * radius, QImage.Format_RGB32)
    dilated.fill(QColor("black"))
    with QPainter(dilated) as painter:
        painter.setCompositionMode(QPainter.CompositionMode_Lighten)
        for dx, dy in disk_offsets(cleanup + radius):
            painter.drawImage(radius + dx, radius + dy, eroded)
    return dilated.convertToFormat(QImage.Format_Grayscale8)


class AvatarOutlines(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.ImageType.Image)

    def requestImage(self, image_id, size, requested_size):
        match = re.fullmatch(r"([^/]+)/([1-9]|1[0-6])/([0-9A-Fa-f]{6})", image_id)
        if not match or match[1] not in AVATARS:
            return QImage()
        mask = expanded_alpha(match[1], int(match[2]))
        if mask.isNull():
            return QImage()
        image = QImage(mask.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor("#" + match[3]))
        image.setAlphaChannel(mask)
        size.setWidth(image.width())
        size.setHeight(image.height())
        return image
