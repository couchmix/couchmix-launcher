#!/usr/bin/env python3
"""Unit tests for couchmix_launcher/brand.py: SVG parsing, path hardening,
dimension clamping, and requestImage error handling.
"""

import os
import shutil
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from couchmix_launcher import brand  # noqa: E402


class _FakeFormat:
    Format_ARGB32_Premultiplied = 1


class _FakeQImage:
    Format = _FakeFormat

    def __init__(self, *args):
        if not args:
            self._w, self._h, self._null = 0, 0, True
        else:
            self._w, self._h = int(args[0]), int(args[1])
            self._null = self._w <= 0 or self._h <= 0
        self.filled = None

    def isNull(self):
        return self._null

    def width(self):
        return self._w

    def height(self):
        return self._h

    def fill(self, color):
        self.filled = color


class _FakeQColor:
    def __init__(self, *args):
        self.args = args


class _FakeQPointF:
    def __init__(self, x, y):
        self.x, self.y = x, y


class _FakeQPainterPath:
    def setFillRule(self, _rule):
        pass

    def moveTo(self, _x, _y):
        pass

    def lineTo(self, _x, _y):
        pass

    def cubicTo(self, *_a):
        pass

    def closeSubpath(self):
        pass


class _FakeQPainter:
    class RenderHint:
        Antialiasing = 1

    def __init__(self, _img):
        pass

    def setRenderHint(self, _hint, _on=True):
        pass

    def translate(self, _dx, _dy):
        pass

    def scale(self, _sx, _sy):
        pass

    def setPen(self, _pen):
        pass

    def fillPath(self, _path, _color):
        pass

    def end(self):
        pass


class _FakeSize:
    def __init__(self, w=0, h=0):
        self._w, self._h = w, h

    def width(self):
        return self._w

    def height(self):
        return self._h

    def setWidth(self, w):
        self._w = w

    def setHeight(self, h):
        self._h = h


_FAKE_QT = types.SimpleNamespace(
    FillRule=types.SimpleNamespace(OddEvenFill=0, WindingFill=1),
    GlobalColor=types.SimpleNamespace(transparent=0),
    PenStyle=types.SimpleNamespace(NoPen=0),
)


class BrandSvgHardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="brand-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        if brand.QImage is None:
            for attr, val in (
                ("QImage", _FakeQImage),
                ("QColor", _FakeQColor),
                ("QPointF", _FakeQPointF),
                ("QPainterPath", _FakeQPainterPath),
                ("QPainter", _FakeQPainter),
                ("Qt", _FAKE_QT),
            ):
                p = mock.patch.object(brand, attr, val)
                p.start()
                self.addCleanup(p.stop)

    def _size(self, w, h):
        if brand.QImage is not _FakeQImage:
            from PySide6.QtCore import QSize
            return QSize(w, h)
        return _FakeSize(w, h)

    def write_svg(self, name, content):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def test_real_wordmark_assets_parse(self):
        for name in ("couchmix-wordmark.svg", "couchmix-wordmark-white.svg"):
            path = brand.safe_svg_path(brand.ASSETS, name)
            svg = brand.read_svg(path)
            _bx, _by, bw, bh = svg["box"]
            self.assertGreater(bw, 0)
            self.assertGreater(bh, 0)
            self.assertTrue(svg["paths"])

    def test_safe_svg_path_rejects_traversal_symlinks_and_non_svg(self):
        valid = self.write_svg("ok.svg", '<svg viewBox="0 0 10 10"><path d="M 0 0 L 5 5 Z" fill="#fff"/></svg>')
        self.assertEqual(brand.safe_svg_path(self.tmp, "ok.svg"), os.path.realpath(valid))

        outside = os.path.join(tempfile.gettempdir(), f"outside-{os.getpid()}.svg")
        with open(outside, "w", encoding="utf-8") as f:
            f.write('<svg viewBox="0 0 10 10"/>')
        self.addCleanup(lambda: os.path.exists(outside) and os.unlink(outside))

        os.symlink(valid, os.path.join(self.tmp, "link_in.svg"))
        os.symlink(outside, os.path.join(self.tmp, "link_out.svg"))
        os.mkdir(os.path.join(self.tmp, "dir.svg"))
        self.write_svg(".hidden.svg", '<svg viewBox="0 0 10 10"/>')
        self.write_svg("not_svg.txt", '<svg viewBox="0 0 10 10"/>')

        for bad in ("", "../outside.svg", "sub/ok.svg", "sub\\ok.svg", "ok.svg/..",
                    ".hidden.svg", "not_svg.txt", "missing.svg", "link_in.svg", "link_out.svg", "dir.svg", None, 123):
            with self.assertRaises((OSError, ValueError, TypeError), msg=f"accepted {bad!r}"):
                brand.safe_svg_path(self.tmp, bad)

    def test_read_svg_validates_viewbox_and_path_numbers(self):
        cases = [
            ("no_vb.svg", '<svg><path d="M 0 0 L 1 1"/></svg>'),
            ("short_vb.svg", '<svg viewBox="0 0 10"><path d="M 0 0 L 1 1"/></svg>'),
            ("zero_w.svg", '<svg viewBox="0 0 0 10"><path d="M 0 0 L 1 1"/></svg>'),
            ("neg_h.svg", '<svg viewBox="0 0 10 -5"><path d="M 0 0 L 1 1"/></svg>'),
            ("nan_vb.svg", '<svg viewBox="0 0 nan 10"><path d="M 0 0 L 1 1"/></svg>'),
            ("inf_vb.svg", '<svg viewBox="0 0 inf 10"><path d="M 0 0 L 1 1"/></svg>'),
            ("trailing_d.svg", '<svg viewBox="0 0 10 10"><path d="Z 1 2" fill="#fff"/></svg>'),
            ("bad_xml.svg", '<svg viewBox="0 0 10 10"><path d="M 0 0"'),
        ]
        for name, xml in cases:
            p = self.write_svg(name, xml)
            with self.assertRaises((ET.ParseError, ValueError), msg=f"accepted {name}"):
                brand.read_svg(p)

    def test_request_image_clamps_dimensions_and_returns_empty_on_errors(self):
        self.write_svg("good.svg", '<svg viewBox="0 0 100 50"><path d="M 0 0 L 10 10 C 1 2 3 4 5 6 Z" fill="#ffffff"/></svg>')
        self.write_svg("broken.svg", '<svg viewBox="0 0 0 50"><path d="M 0 0 L 10 10 Z"/></svg>')
        self.write_svg("corrupt.svg", "<svg><unclosed>")

        imgs = brand.Images(self.tmp)
        out = self._size(0, 0)
        huge = imgs.requestImage("good.svg?x=1", out, self._size(999999, 888888))
        self.assertFalse(huge.isNull())
        self.assertEqual((huge.width(), huge.height()), (brand.MAX_IMAGE_SIDE, brand.MAX_IMAGE_SIDE))
        self.assertEqual((out.width(), out.height()), (brand.MAX_IMAGE_SIDE, brand.MAX_IMAGE_SIDE))

        out2 = self._size(0, 0)
        default_sz = imgs.requestImage("good.svg", out2, self._size(0, -5))
        self.assertFalse(default_sz.isNull())
        self.assertEqual((default_sz.width(), default_sz.height()), (100, 50))

        out3 = self._size(0, 0)
        aspect_w = imgs.requestImage("good.svg", out3, self._size(0, 50000))
        self.assertEqual((aspect_w.width(), aspect_w.height()), (brand.MAX_IMAGE_SIDE, brand.MAX_IMAGE_SIDE))

        for bad_id in ("missing.svg", "../good.svg", "broken.svg", "corrupt.svg", "", None):
            empty = imgs.requestImage(bad_id, self._size(0, 0), self._size(100, 50))
            self.assertTrue(empty.isNull(), f"expected null QImage for {bad_id!r}")

        # Guard against bw <= 0 or bh <= 0 even if svgs cache were poisoned.
        imgs.svgs["zero.svg"] = ((0.0, 0.0, 0.0, -1.0), [])
        empty = imgs.requestImage("zero.svg", self._size(0, 0), self._size(100, 50))
        self.assertTrue(empty.isNull())


if __name__ == "__main__":
    unittest.main()
