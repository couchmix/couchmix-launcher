"""The wordmark, from the user's SVGs (launcher/assets, copies of
docs/brand), for QML's Image: image://brand/couchmix-wordmark.svg, with
sourceSize the size it's drawn at.

Qt's SVG image plugin isn't among the launcher's packages, and these files
are one path each of absolute M, L, C and Z, so they're read here and
filled with QPainter at exactly the requested size: crisp at any TV mode,
from the outlines themselves.

read_svg() is plain Python (tests/test_brand.py); Images needs PySide6.
"""

import math
import os
import re
import stat
import xml.etree.ElementTree as ET

ASSETS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
TOKEN = re.compile(r"[A-DF-Za-df-z]|-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")  # e is an exponent
ARGS = {"M": 2, "L": 2, "C": 6, "Z": 0}
MAX_IMAGE_SIDE = 4096


def safe_svg_path(folder, name):
    """Resolve a plain filename inside folder, refusing traversal, hidden
    files, symlinks, and missing or non-regular files."""
    if not isinstance(name, str) or not isinstance(folder, (str, os.PathLike)):
        raise TypeError("SVG folder and name must be strings")
    clean = name.split("?", 1)[0]
    if (not clean or clean.startswith(".") or "/" in clean or "\\" in clean or ".." in clean
            or os.path.basename(clean) != clean or not clean.lower().endswith(".svg")):
        raise ValueError(f"unsafe SVG name {name!r}")
    folder_real = os.path.realpath(folder)
    candidate = os.path.join(folder, clean)
    st = os.lstat(candidate)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"SVG {clean!r} is not a regular file")
    real = os.path.realpath(candidate)
    if os.path.commonpath([folder_real, real]) != folder_real:
        raise ValueError(f"SVG {clean!r} resolves outside {folder_real!r}")
    return real


def read_svg(path):
    """{"box": (x, y, w, h), "paths": [{"fill", "evenodd", "ops": [(cmd,
    [numbers]), ...]}]}. Only what the wordmark uses: absolute M, L, C, Z
    (anything else raises ValueError)."""
    if not isinstance(path, (str, os.PathLike)):
        raise TypeError("SVG path must be a path or string")
    path_str = os.fspath(path)
    if not path_str:
        raise ValueError("empty SVG path")
    st = os.lstat(path_str)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"not a regular file: {path_str!r}")
    root = ET.parse(path_str).getroot()
    vb = root.get("viewBox")
    if not isinstance(vb, str):
        raise ValueError("missing viewBox")
    box = tuple(float(v) for v in vb.replace(",", " ").split())
    if len(box) != 4 or not all(math.isfinite(v) for v in box):
        raise ValueError(f"invalid viewBox {vb!r}")
    if box[2] <= 0 or box[3] <= 0:
        raise ValueError(f"non-positive viewBox {box!r}")
    paths = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "path":
            continue
        ops, cmd, nums = [], None, []
        for tok in TOKEN.findall(el.get("d", "") or ""):
            if tok.isalpha():
                if tok not in ARGS:
                    raise ValueError(f"path command {tok!r} isn't supported")
                if cmd and nums:
                    raise ValueError(f"{cmd} has {len(nums)} numbers left over")
                cmd = tok
                if tok == "Z":
                    ops.append(("Z", []))
                continue
            val = float(tok)
            if not math.isfinite(val):
                raise ValueError(f"non-finite path coordinate {tok!r}")
            nums.append(val)
            if cmd is None:
                raise ValueError("a path starts with a number")
            if len(nums) == ARGS[cmd]:
                ops.append((cmd, nums))
                nums = []
                if cmd == "M":
                    cmd = "L"  # more pairs after a move are lines
        if cmd and nums:
            raise ValueError(f"{cmd} has {len(nums)} numbers left over")
        fill = el.get("fill", "#000000")
        if not isinstance(fill, str):
            raise ValueError("invalid fill")
        paths.append({"fill": fill, "evenodd": el.get("fill-rule") == "evenodd", "ops": ops})
    return {"box": box, "paths": paths}


try:
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
    from PySide6.QtQuick import QQuickImageProvider
except ImportError:  # the logic tests run without Qt
    QQuickImageProvider = object
    QPointF = Qt = QColor = QImage = QPainter = QPainterPath = None


class Images(QQuickImageProvider):
    """image://brand/<file in assets>: the file filled at the requested
    size (its own aspect ratio inside it), transparent around it."""

    def __init__(self, folder=ASSETS):
        if QQuickImageProvider is not object:
            super().__init__(QQuickImageProvider.ImageType.Image)
        self.folder = folder
        self.svgs = {}

    def svg(self, name):
        if not isinstance(name, str):
            raise TypeError("SVG name must be a string")
        clean = name.split("?", 1)[0]
        if clean not in self.svgs:
            path = safe_svg_path(self.folder, clean)
            svg = read_svg(path)
            bx, by, bw, bh = svg["box"]
            if bw <= 0 or bh <= 0:
                raise ValueError(f"non-positive viewBox {svg['box']!r}")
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
            self.svgs[clean] = (svg["box"], shapes)
        return self.svgs[clean]

    def requestImage(self, name, size, requested):
        try:
            (bx, by, bw, bh), shapes = self.svg(name)
            if bw <= 0 or bh <= 0 or not all(math.isfinite(v) for v in (bx, by, bw, bh)):
                return QImage()
            rw = requested.width() if requested is not None else 0
            rh = requested.height() if requested is not None else 0
            if rw <= 0 and rh <= 0:
                w, h = round(bw), round(bh)
            elif rw <= 0:
                h = max(1, min(MAX_IMAGE_SIDE, int(rh)))
                w = round(h * bw / bh)
            elif rh <= 0:
                w = max(1, min(MAX_IMAGE_SIDE, int(rw)))
                h = round(w * bh / bw)
            else:
                w, h = int(rw), int(rh)
            w = max(1, min(MAX_IMAGE_SIDE, w))
            h = max(1, min(MAX_IMAGE_SIDE, h))
            img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
            if img.isNull():
                return QImage()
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
        except (OSError, ET.ParseError, ValueError, TypeError):
            return QImage()
