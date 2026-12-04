#!/usr/bin/env python3
"""Theme palettes, contrast invariants, and procedural covers. Standard library only:

  python3 -m unittest tests.test_theme      (from launcher/)
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from couchmix_launcher import covers, theme  # noqa: E402


class Theme(unittest.TestCase):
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
        for mode in ("light", "dark"):
            t = theme.THEMES[mode]
            for bg in ("ground", "raised", "raised2", "focusTint"):
                for k in ("focusDetail", "coralOnPanel"):
                    self.assertGreaterEqual(theme.contrast(t[k], t[bg]), 4.5, f"{mode} {k} on {bg}")
        light, dark = theme.THEMES["light"], theme.THEMES["dark"]
        self.assertEqual((light["focusDetail"], light["coralOnPanel"]), ("#5A5A54", "#7D5002"))
        self.assertEqual((dark["focusDetail"], dark["coralOnPanel"]), (dark["muted"], dark["coral"]))


class Covers(unittest.TestCase):
    def test_cover_is_deterministic_and_complete(self):
        first = covers.cover("breakout")
        self.assertEqual(first, covers.cover("breakout"))
        self.assertIn(first["bg"], {f["bg"] for f in covers.FAMILIES})
        self.assertTrue(first["shapes"])
        for shape in first["shapes"]:
            for key in ("x", "y", "w", "h", "clip", "rx", "ry", "rw", "rh", "radius", "rot", "border", "color", "fill"):
                self.assertIn(key, shape)

    def test_every_family_turns_up(self):
        seen = {covers.cover(f"game-{i}")["bg"] for i in range(400)}
        self.assertEqual(seen, {f["bg"] for f in covers.FAMILIES})

    def test_hero_motifs(self):
        parts = {"circle": 1, "rainbow": 3, "sunrise": 2, "target": 3, "eclipse": 2, "quarter": 1}
        for kind in covers.HEROES:
            shapes = covers.Shapes()
            shapes.motif(kind, 0, 0, 200, 90, "black", "white", "gray")
            self.assertEqual(len(shapes.out), parts[kind], kind)

    def test_everything_stays_on_the_cover(self):
        for i in range(200):
            for s in covers.cover(f"g{i}")["shapes"]:
                self.assertGreaterEqual(min(s["x"], s["y"]), 0)
                self.assertLessEqual(max(s["x"] + s["w"], s["y"] + s["h"]), 400)


if __name__ == "__main__":
    unittest.main()
