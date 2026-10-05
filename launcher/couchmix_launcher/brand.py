"""The wordmark, from the user's SVGs (launcher/assets, copies of
docs/brand), for QML's Image: image://brand/couchmix-wordmark.svg, with
sourceSize the size it's drawn at.

Qt's SVG image plugin isn't among the launcher's packages, and these files
are one path each of absolute M, L, C and Z, so they're read here and
filled with QPainter at exactly the requested size: crisp at any TV mode,
from the outlines themselves.

read_svg() is plain Python (tests/test_brand.py); Images needs PySide6.
"""

import os
import re
import xml.etree.ElementTree as ET

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
TOKEN = re.compile(r"[A-DF-Za-df-z]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")  # e is an exponent
ARGS = {"M": 2, "L": 2, "C": 6, "Z": 0}


def read_svg(path):
    """{"box": (x, y, w, h), "paths": [{"fill", "evenodd", "ops": [(cmd,
    [numbers]), ...]}]}. Only what the wordmark uses: absolute M, L, C, Z
    (anything else raises ValueError)."""
    root = ET.parse(path).getroot()
    box = tuple(float(v) for v in root.get("viewBox").replace(",", " ").split())
    paths = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "path":
            continue
        ops, cmd, nums = [], None, []
        for tok in TOKEN.findall(el.get("d", "")):
            if tok.isalpha():
                if tok not in ARGS:
                    raise ValueError(f"path command {tok!r} isn't supported")
                if cmd and nums:
                    raise ValueError(f"{cmd} has {len(nums)} numbers left over")
                cmd = tok
                if tok == "Z":
                    ops.append(("Z", []))
                continue
            nums.append(float(tok))
            if cmd is None:
                raise ValueError("a path starts with a number")
            if len(nums) == ARGS[cmd]:
                ops.append((cmd, nums))
                nums = []
                if cmd == "M":
                    cmd = "L"  # more pairs after a move are lines
        paths.append({"fill": el.get("fill", "#000000"), "evenodd": el.get("fill-rule") == "evenodd", "ops": ops})
    return {"box": box, "paths": paths}


try:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
    from PySide6.QtQuick import QQuickImageProvider
except ImportError:  # the logic tests run without Qt
    QQuickImageProvider = object


class Images(QQuickImageProvider):
    """image://brand/<file in assets>: the file filled at the requested
    size (its own aspect ratio inside it), transparent around it."""

    def __init__(self, folder=ASSETS):
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.folder = folder
        self.svgs = {}

    def svg(self, name):
        if name not in self.svgs:
            path = os.path.join(self.folder, os.path.basename(name))
            svg = read_svg(path)
            shapes = []
            for p in svg["paths"]:
                qp = QPainterPath()
                qp.setFillRule(Qt.FillRule.OddEvenFill if p["evenodd"] else Qt.FillRule.WindingFill)
                for cmd, n in p["ops"]:
                    if cmd == "M":
                        qp.moveTo(n[0], n[1])
                    elif cmd == "L":
                        qp.lineTo(n[0], n[1])
                    elif cmd == "C":
                        qp.cubicTo(QPointF(n[0], n[1]), QPointF(n[2], n[3]), QPointF(n[4], n[5]))
                    else:
                        qp.closeSubpath()
                shapes.append((qp, QColor(p["fill"])))
            self.svgs[name] = (svg["box"], shapes)
        return self.svgs[name]

    def requestImage(self, name, size, requested):
        (bx, by, bw, bh), shapes = self.svg(name.split("?", 1)[0])
        w, h = requested.width(), requested.height()
        if w <= 0 and h <= 0:
            w, h = round(bw), round(bh)
        elif w <= 0:
            w = round(h * bw / bh)
        elif h <= 0:
            h = round(w * bh / bw)
        img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        k = min(w / bw, h / bh)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate((w - bw * k) / 2, (h - bh * k) / 2)
        p.scale(k, k)
        p.translate(-bx, -by)
        p.setPen(Qt.PenStyle.NoPen)
        for path, color in shapes:
            p.fillPath(path, color)
        p.end()
        if size is not None:
            size.setWidth(w)
            size.setHeight(h)
        return img
