#!/usr/bin/env python3
"""The colours and covers against the mockups' own (docs/design/): their
theme() and cover(), run by node (design_reference.js), are in
design_reference.json. Standard library only:

  python3 -m unittest tests.test_theme      (from launcher/)
"""

import json
import os
import re
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_launcher import brand, covers, theme  # noqa: E402

with open(os.path.join(HERE, "design_reference.json")) as f:
    REF = json.load(f)


class Theme(unittest.TestCase):
    def test_graphite_light_and_dark_as_the_mockups_have_them(self):
        for mode in ("light", "dark"):
            ours, theirs = theme.THEMES[mode], REF["theme"][mode]
            for k, v in theirs.items():
                if k in ("scrim", "dim"):
                    continue
                self.assertEqual(ours[k], v, f"{mode} {k}")

    def test_focus_colors_for_each_room(self):
        for scene, fill in (("dawn", "#FFD2A8"), ("midday", "#9FDEFF"), ("golden-hour", "#FFD2A8"),
                            ("dusk", "#603121"), ("late-night", "#38F2DE")):
            t = theme.room_theme(scene)
            self.assertEqual(t["focusTint"], fill)
            for ink in ("focusText", "focusDetail", "focusWarning"):
                self.assertGreaterEqual(theme.contrast(t[ink], fill), 4.5, (scene, ink))

    def test_menus_dim_the_scene_in_both_palettes(self):
        for mode in ("light", "dark"):
            scrim = theme.THEMES[mode]["scrim"]
            self.assertEqual(scrim[3:], theme.GRAPHITE["dark"][1:])
            self.assertLess(int(scrim[1:3], 16), 128)
            self.assertGreater(int(scrim[1:3], 16), 0)

    def test_the_ring_and_text_clear_their_contrast(self):
        for mode in ("light", "dark"):
            t = theme.THEMES[mode]
            self.assertGreaterEqual(theme.contrast(t["ring"], t["ground"]), 3.2, mode)
            for k in ("text", "muted", "sky", "coral"):
                self.assertGreaterEqual(theme.contrast(t[k], t["ground"]), 4.5, f"{mode} {k}")
            self.assertGreaterEqual(theme.contrast(t["muted"], t["raised"]), 4.5, mode)

    def test_text_on_the_panels_clears_it_too(self):
        """Not the mockups' (they draw neither): muted on a focused row,
        coral on a panel or a focused row, 4.5:1 in light as in dark
        (milestone 014's review); in dark, the mockups' own colours."""
        for mode in ("light", "dark"):
            t = theme.THEMES[mode]
            for bg in ("ground", "raised", "raised2", "focusTint"):
                for k in ("mutedOnFocus", "coralOnPanel"):
                    self.assertGreaterEqual(theme.contrast(t[k], t[bg]), 4.5, f"{mode} {k} on {bg}")
        light, dark = theme.THEMES["light"], theme.THEMES["dark"]
        self.assertEqual((light["mutedOnFocus"], light["coralOnPanel"]), ("#5A5A54", "#7D5002"))
        self.assertEqual((dark["mutedOnFocus"], dark["coralOnPanel"]), (dark["muted"], dark["coral"]))


def css(style):
    """A CSS declaration list as {property: value}."""
    out = {}
    for part in style.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def px(v):
    return float(v.replace("px", ""))


def turn(x, y, c, rot):
    dx, dy = x - c, y - c
    for _ in range(rot // 90 % 4):
        dx, dy = -dy, dx
    return c + dx, c + dy


def mockup_shape(shape):
    """What one of the mockups' shapes draws, from its CSS: the box, the
    colour, and the disc's centre and radius (or the triangle's corner)
    and the rectangle it's seen through, in the cover's coordinates."""
    box = css(shape["box"])
    x, y, s = px(box["left"]), px(box["top"]), px(box["width"])
    rot = int(re.match(r"rotate\((-?\d+)deg\)", box["transform"]).group(1))
    st = css(shape["inner"])
    if "inset" in st:
        i = px(st["inset"])
        x0, y0, x1, y1 = i, i, s - i, s - i
    else:
        x0 = px(st["left"]) if "left" in st else None
        y0 = px(st["top"]) if "top" in st else None
        w = px(st["width"]) if "width" in st else None
        h = px(st["height"]) if "height" in st else None
        x1 = s - px(st["right"]) if "right" in st else x0 + w
        y1 = s - px(st["bottom"]) if "bottom" in st else y0 + h
        x0 = x1 - w if x0 is None else x0
        y0 = y1 - h if y0 is None else y0
    border = 0.0
    if "border" in st:
        bw, _, color = st["border"].split()
        border = px(bw)
    else:
        color = st["background"]
    out = {"box": [x, y, s, rot], "color": color, "border": border}
    radius = st.get("border-radius")
    if "clip-path" in st:
        cx, cy, r, clip = x0, y0, None, (x0, y0, x1, y1)
        out["tri"] = True
    elif radius == "50%":
        cx, cy, r, clip = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, None
    else:
        tl, tr, br, bl = (px(v) for v in radius.split())
        if tl and tr:  # a dome, flat side down
            cx, cy, r = x0 + tl, y0 + tl, tl
        elif tr and br:  # a half disc, flat side left
            cx, cy, r = x1 - tr, y0 + tr, tr
        else:  # a quarter, round at its top left
            cx, cy, r = x0 + tl, y0 + tl, tl
        clip = (x0, y0, x1, y1)
    cx, cy = turn(cx, cy, s / 2, rot)
    out.update(cx=x + cx, cy=y + cy, r=r)
    if clip:
        a, b = turn(clip[0], clip[1], s / 2, rot), turn(clip[2], clip[3], s / 2, rot)
        out["clip"] = (x + min(a[0], b[0]), y + min(a[1], b[1]), x + max(a[0], b[0]), y + max(a[1], b[1]))
    return out


class Covers(unittest.TestCase):
    def test_the_same_family_and_shapes_as_the_mockups_for_the_same_id(self):
        for ref in REF["covers"]:
            gid = ref["id"]
            with self.subTest(id=gid):
                ours = covers.cover(gid)
                self.assertEqual((ours["bg"], ours["title"], ours["glow"]), (ref["bg"], ref["title"], ref["glow"]))
                self.assertEqual(len(ours["shapes"]), len(ref["shapes"]))
                for mine, theirs in zip(ours["shapes"], map(mockup_shape, ref["shapes"])):
                    self.assertEqual(mine["box"], theirs["box"])
                    self.assertEqual(mine["color"], theirs["color"])
                    self.assertAlmostEqual(mine["border"], theirs["border"], 3)
                    self.assertEqual(mine["fill"], theirs["border"] == 0)
                    # The disc's centre (or the triangle's corner), seen
                    # through the same rectangle.
                    cx = mine["x"] + mine["rx"] + mine["rw"] / 2
                    cy = mine["y"] + mine["ry"] + mine["rh"] / 2
                    self.assertAlmostEqual(cx, theirs["cx"], 2)
                    self.assertAlmostEqual(cy, theirs["cy"], 2)
                    if theirs.get("tri"):
                        self.assertEqual((mine["rot"], mine["clip"]), (45, True))
                        self.assertAlmostEqual(mine["rw"], theirs["box"][2] * 2 ** 0.5, 2)
                    else:
                        self.assertAlmostEqual(mine["rw"] / 2, theirs["r"], 2)
                        self.assertAlmostEqual(mine["radius"], theirs["r"], 2)
                    if "clip" in theirs:
                        self.assertTrue(mine["clip"])
                        for a, b in zip((mine["x"], mine["y"], mine["x"] + mine["w"], mine["y"] + mine["h"]),
                                        theirs["clip"]):
                            self.assertAlmostEqual(a, b, 2)
                    else:
                        self.assertFalse(mine["clip"])

    def test_every_family_and_hero_turns_up(self):
        seen, heroes = set(), set()
        for i in range(400):
            c = covers.cover(f"game-{i}")
            seen.add(c["bg"])
            heroes.add(len([s for s in c["shapes"] if s["box"][2] == 200]))
        self.assertEqual(len(seen), len(covers.FAMILIES))
        self.assertEqual(heroes, {1, 2, 3}, "one-, two- and three-part big shapes")

    def test_everything_stays_on_the_cover(self):
        for i in range(200):
            for s in covers.cover(f"g{i}")["shapes"]:
                self.assertGreaterEqual(min(s["x"], s["y"]), 0)
                self.assertLessEqual(max(s["x"] + s["w"], s["y"] + s["h"]), 400)


class Wordmark(unittest.TestCase):
    """The user's SVGs, as brand.py reads them to draw the wordmark."""

    def test_both_read(self):
        for name, fill in (("couchmix-wordmark.svg", "#17191d"), ("couchmix-wordmark-white.svg", "#ffffff")):
            svg = brand.read_svg(os.path.join(brand.ASSETS, name))
            self.assertEqual(svg["box"], (-2, -2, 925, 163))
            self.assertEqual([(p["fill"], p["evenodd"]) for p in svg["paths"]], [(fill, True)])
            ops = svg["paths"][0]["ops"]
            self.assertEqual(ops[0][0], "M")
            self.assertGreater(len(ops), 50)
            self.assertTrue(all(len(n) == {"M": 2, "L": 2, "C": 6, "Z": 0}[c] for c, n in ops))

    def test_the_same_as_docs_brand(self):
        docs = os.path.join(os.path.dirname(os.path.dirname(HERE)), "docs", "brand")
        for name in ("couchmix-wordmark.svg", "couchmix-wordmark-white.svg"):
            with open(os.path.join(docs, name)) as a, open(os.path.join(brand.ASSETS, name)) as b:
                self.assertEqual(a.read(), b.read(), name)

    def test_what_it_cant_draw_it_says(self):
        path = os.path.join(tempfile.mkdtemp(), "x.svg")
        with open(path, "w") as f:
            f.write('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0 Q1 1 2 2"/></svg>')
        with self.assertRaises(ValueError):
            brand.read_svg(path)


if __name__ == "__main__":
    unittest.main()
