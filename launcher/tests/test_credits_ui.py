#!/usr/bin/env python3
"""Settings > About > Game asset credits (credits.py, qml/Credits.qml):
About's last row opens the Toybox's asset credits, its packs' credit lines
grouped by license, the licenses that ask for credit first; A opens a
license's full text, scrolled with the pad; B goes back to the list, then
to About; a Toybox without credits.json, or with one that can't be read,
says so.

The credits are a fixture credits.json in a pretend Toybox, in the shape
the asset tooling writes (console/toybox/assets/credits.json). The Console
tests need only the standard library; the window's need PySide6, and run
against the fake library supervisor and the real couchmix-system:

  QT_QPA_PLATFORM=offscreen PYTHONPATH=.:../console python3 -m unittest tests.test_credits_ui   (from launcher/)

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))
sys.path.insert(0, HERE)

from couchmix_launcher import credits  # noqa: E402
from couchmix_launcher.console import SECTIONS, safe  # noqa: E402
from test_console import TO_GEAR  # noqa: E402
from test_console_settings import SystemBase  # noqa: E402

MIT = """MIT License

Copyright (c) 2024 Example Author

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED.
"""
# Long enough to scroll: a page is credits.TEXT_SHOWN lines.
OFL = "SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007\n\n" + "\n".join(
    f"Clause {n}: the font software may be used, studied, modified and redistributed freely." for n in range(1, 41))
CC_BY = ('"Space Kit" by Example Studio (https://example.org/space-kit), licensed under CC BY 4.0 '
         '(https://creativecommons.org/licenses/by/4.0/). Models converted to .glb and downsized textures.')


def pack(name, lic, attribution=None, author="Kenney", categories=("props",), files=3):
    urls = {"CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
            "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
            "MIT": "https://opensource.org/license/mit", "OFL-1.1": "https://openfontlicense.org/"}
    return {"name": name, "author": author, "license": lic, "license_url": urls.get(lic, ""),
            "source_url": f"https://example.org/{name.lower().replace(' ', '-')}",
            "attribution": attribution or f"{name} by {author} ({lic})", "categories": list(categories),
            "files": files}


PACKS = sorted([
    pack("Space Kit", "CC-BY-4.0", CC_BY, author="Example Studio", categories=("props", "env")),
    pack("Kenney Fonts", "OFL-1.1", "Kenney Fonts, Copyright (c) 2021 Kenney (www.kenney.nl), SIL OFL 1.1",
         categories=("fonts",)),
    pack("Tiny Tween", "MIT", "Tiny Tween, Copyright (c) 2024 Example Author, MIT License", author="Example Author",
         categories=("sdk",)),
    pack("KayKit Adventurers", "CC0-1.0", author="Kay Lousberg", categories=("characters",), files=6),
    pack("Kenney Impact Sounds", "CC0-1.0", categories=("sfx",), files=12),
], key=lambda p: p["name"])


def write_toybox(root, packs=PACKS, texts=None, raw=None):
    """A pretend Toybox at root with assets/credits.json (or raw bytes
    there instead); returns root."""
    os.makedirs(os.path.join(root, "assets"), exist_ok=True)
    path = os.path.join(root, "assets", "credits.json")
    if raw is not None:
        with open(path, "wb") as f:
            f.write(raw)
        return root
    doc = {"version": 1, "packs": packs,
           "license_texts": {"MIT": MIT, "OFL-1.1": OFL} if texts is None else texts}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
    return root


class Helpers(unittest.TestCase):
    def test_wrap_keeps_paragraphs_and_breaks_long_words(self):
        lines = credits.wrap("one two three\n\n\n\nfour\n    indented line\n" + "x" * 250, safe, width=20)
        self.assertEqual(lines[:5], ["one two three", "", "four", "    indented line", "x" * 20])
        self.assertEqual("".join(lines[5:]), "x" * 230)
        self.assertTrue(all(len(line) <= 20 for line in lines))
        self.assertEqual(credits.wrap("a\tb\x07c\r\n\r\n", safe), ["a   bc"], "tabs, controls, CRs")

    def test_window(self):
        h = [64, 64, 104, 64, 64]
        self.assertEqual(credits.window(h, 0, 0, budget=200, gap=4), (0, 2))
        self.assertEqual(credits.window(h, 2, 0, budget=200, gap=4), (1, 3), "the focus comes into view")
        self.assertEqual(credits.window(h, 4, 3, budget=200, gap=4), (3, 5))
        self.assertEqual(credits.window(h, 3, 1, budget=200, gap=4), (2, 4))
        self.assertEqual(credits.window([900], 0, 0), (0, 1), "one taller than the page still shows")
        self.assertEqual(credits.window([], 0, 0), (0, 0))

    def test_find_toybox(self):
        tmp = tempfile.mkdtemp(prefix="credits-")
        self.addCleanup(shutil.rmtree, tmp)
        a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b")
        os.makedirs(b)
        self.assertEqual(credits.find_toybox({}, (a, b)), b, "the first that's there")
        self.assertEqual(credits.find_toybox({"COUCHMIX_TOYBOX_DIR": tmp}, (a, b)), tmp, "the override first")
        self.assertIsNone(credits.find_toybox({}, (a,)))
        self.assertEqual(credits.credits_path({}, (b,)), os.path.join(b, "assets", "credits.json"))
        self.assertEqual(credits.TOYBOX_PLACES[0], "/usr/share/couchmix/toybox")
        self.assertEqual(credits.TOYBOX_PLACES[1], os.path.join(REPO, "console", "toybox"), "the dev tree's")

    def test_read_checks_every_field(self):
        tmp = tempfile.mkdtemp(prefix="credits-")
        self.addCleanup(shutil.rmtree, tmp)
        path = os.path.join(write_toybox(tmp, packs=[
            pack("Good", "MIT"), {"name": "No license"}, "not a pack", {"name": "Bad id", "license": "MIT; rm"},
            {"name": "Bare", "license": "CC0-1.0", "files": True, "categories": "x"}]), "assets", "credits.json")
        packs, texts, error = credits.read_credits(path, safe)
        self.assertIsNone(error)
        self.assertEqual([p["name"] for p in packs], ["Good", "Bare"])
        self.assertEqual((packs[1]["attribution"], packs[1]["files"], packs[1]["categories"]), ("Bare", 0, []))
        self.assertEqual(sorted(texts), ["MIT", "OFL-1.1"])
        for raw, why in ((b"{", credits.UNREADABLE), (b'{"version": 2, "packs": []}', credits.UNREADABLE),
                         (b'{"version": 1, "packs": {}}', credits.UNREADABLE), (b"\xff\xfe", credits.UNREADABLE),
                         (b'{"version": 1, "packs": []}', credits.EMPTY),
                         (b'{"version": 1, "packs": [{"name": 1}]}', credits.UNREADABLE)):
            write_toybox(tmp, raw=raw)
            self.assertEqual(credits.read_credits(path, safe)[2], why, raw)
        self.assertEqual(credits.read_credits(os.path.join(tmp, "nope.json"), safe)[2], credits.MISSING)
        self.assertEqual(credits.read_credits(None, safe)[2], credits.MISSING)


class Screen(SystemBase):
    """The Console's side: About's row, the presses, the views."""

    def setUp(self):
        super().setUp()
        self.box = tempfile.mkdtemp(prefix="credits-")
        self.addCleanup(shutil.rmtree, self.box)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COUCHMIX_TOYBOX_DIR", None)
        self.c.credits_places = (self.box,)

    def to_credits(self, **toybox):
        write_toybox(self.box, **toybox)
        c = self.settings()
        self.to("about", "Game asset credits")
        self.press("confirm")
        self.assertEqual(c.screen, "credits")
        return c

    def view(self):
        return self.c.credits_view()

    def test_about_ends_with_the_credits_row(self):
        c = self.settings()
        self.to("about")
        rows = [r for g in c.settings_view()["groups"] for r in g["rows"]]
        self.assertEqual((rows[-1]["kind"], rows[-1]["label"]), ("link", "Game asset credits"))
        self.assertEqual(rows[0]["label"], "Launcher", "the version line stays first")

    def test_the_row_is_there_without_couchmix_system(self):
        self.system.up = False
        c = self.connect()
        self.press(*TO_GEAR, "confirm")
        self.to("about")
        groups = c.settings_view()["groups"]
        self.assertEqual(groups[0]["note"], c.NO_SYSTEM)
        self.assertEqual([r["label"] for r in groups[1]["rows"]], ["Game asset credits"])
        write_toybox(self.box)
        self.press("confirm", "confirm")
        self.assertEqual(c.screen, "credits")
        self.assertEqual(self.view()["message"], "")

    def test_grouped_by_license_credit_first(self):
        self.to_credits()
        v = self.view()
        self.assertEqual((v["title"], v["line"], v["message"], v["reading"]),
                         ("Game asset credits", credits.LIST_LINE, "", False))
        heads = [(r["lines"][0], r["detail"]) for r in self.c.credits_ui["rows"] if r["kind"] == "license"]
        self.assertEqual(heads, [("Creative Commons Attribution 4.0", "1 pack"), ("MIT License", "1 pack"),
                                 ("SIL Open Font License 1.1", "1 pack"),
                                 ("CC0 1.0 Universal (public domain)", "2 packs")])
        packs = [" ".join(r["lines"]) for r in self.c.credits_ui["rows"] if r["kind"] == "pack"]
        self.assertEqual(packs[0], CC_BY, "the credit line whole, if wrapped")
        self.assertEqual(packs[-2:], ["KayKit Adventurers by Kay Lousberg (CC0-1.0)",
                                      "Kenney Impact Sounds by Kenney (CC0-1.0)"])
        self.assertTrue(all(len(line) <= credits.WRAP for r in self.c.credits_ui["rows"] for line in r["lines"]))
        self.assertEqual(v["more"], "1–7 of 9", "the last two on the next page")
        self.assertGreater(len(v["rows"][1]["lines"]), 1, "the CC-BY line wraps")
        self.assertEqual([r["focused"] for r in v["rows"]][:2], [True, False])
        self.assertEqual(self.kinds("credits_open")[-1]["packs"], 5)

    def test_a_opens_a_license_and_b_comes_back(self):
        c = self.to_credits()
        self.press("down", "down", "down")  # MIT's pack line
        self.assertEqual(self.view()["rows"][3]["lines"][0],
                         "Tiny Tween, Copyright (c) 2024 Example Author, MIT License")
        self.press("confirm")
        v = self.view()
        self.assertEqual((v["title"], v["reading"], v["line"], v["rows"]), ("MIT License", True, credits.TEXT_LINE, []))
        self.assertEqual(v["text"][:3], ["MIT License", "", "Copyright (c) 2024 Example Author"])
        self.assertIn("Permission is hereby granted, free of charge,", v["text"][4])
        self.assertEqual(v["more"], "", "it fits")
        self.press("down", "right")
        self.assertEqual(self.view()["text"][0], "MIT License", "nothing to scroll")
        self.press("back")
        v = self.view()
        self.assertFalse(v["reading"])
        self.assertTrue(v["rows"][3]["focused"], "where it was")
        self.press("back")
        self.assertEqual((c.screen, c.section(), c.pane, self.focused()),
                         ("settings", "about", True, "Game asset credits"))
        self.assertIsNone(c.credits_ui)

    def test_a_long_license_scrolls(self):
        self.to_credits()
        self.press("down", "down", "down", "down")  # OFL's head
        self.press("confirm")
        v = self.view()
        n = len(credits.wrap(OFL, safe))
        self.assertEqual(n, 42)
        self.assertEqual(v["title"], "SIL Open Font License 1.1")
        self.assertEqual(len(v["text"]), credits.TEXT_SHOWN)
        self.assertEqual(v["more"], f"Lines 1–{credits.TEXT_SHOWN} of {n}")
        self.press("down")
        self.assertEqual(self.view()["text"][0], "Clause 2: the font software may be used, studied, modified and "
                                                 "redistributed freely.")
        self.press("rb")
        self.assertEqual(self.view()["more"], f"Lines {1 + 3 + 14}–{3 + 14 + 15} of {n}")
        self.press("right", "right", "down")
        self.assertEqual(self.view()["more"], f"Lines {n - 14}–{n} of {n}", "stops at the end")
        self.press("left", "lb", "lb", "up")
        self.assertEqual(self.view()["more"], f"Lines 1–{credits.TEXT_SHOWN} of {n}", "and at the top")

    def test_a_license_with_no_text_says_where_it_is(self):
        self.to_credits()
        self.press("confirm")  # CC-BY 4.0: credits.json has no text for it
        v = self.view()
        self.assertEqual(v["text"], ["The full text of this license is at:",
                                     "https://creativecommons.org/licenses/by/4.0/"])

    def test_a_long_list_pages_and_keeps_the_focus_in_view(self):
        many = [pack(f"Pack {n:02}", "CC0-1.0") for n in range(30)]
        self.to_credits(packs=many)
        v = self.view()
        shown = len(v["rows"])
        self.assertEqual(shown, (credits.LIST_H + credits.ROW_GAP) // (64 + credits.ROW_GAP))
        self.assertEqual(v["more"], f"1–{shown} of 31")
        for _ in range(12):
            self.press("down")
        v = self.view()
        self.assertTrue(v["rows"][-1]["focused"], "the focus at the bottom of the page")
        self.assertEqual(v["rows"][-1]["lines"], ["Pack 11 by Kenney (CC0-1.0)"])
        self.press("rb")
        self.assertEqual(self.c.credits_ui["focus"], 12 + shown - 1)
        self.press("rb", "rb", "rb")
        v = self.view()
        self.assertEqual((self.c.credits_ui["focus"], v["more"]), (30, f"{31 - shown + 1}–31 of 31"))
        self.press("lb", "lb", "lb", "lb", "lb")
        self.assertEqual((self.c.credits_ui["focus"], self.view()["more"]), (0, f"1–{shown} of 31"))

    def test_missing_and_malformed(self):
        c = self.to_credits(raw=b'{"version": 1, "packs": [')
        v = self.view()
        self.assertEqual((v["message"], v["rows"], v["line"]), (credits.UNREADABLE, [], ""))
        self.press("down", "confirm")
        self.assertEqual(c.screen, "settings", "A or B goes back")
        os.remove(os.path.join(self.box, "assets", "credits.json"))
        self.press("confirm")
        self.assertEqual(self.view()["message"], credits.MISSING)
        self.press("back")
        self.c.credits_places = (os.path.join(self.box, "no-toybox"),)
        self.press("confirm")
        self.assertEqual(self.view()["message"], credits.MISSING, "no Toybox at all")
        self.assertEqual(self.kinds("credits_open")[-1]["path"], None)

    def test_home_leaves_and_a_game_hides_it(self):
        c = self.to_credits()
        c.on_sup({"event": "state", "state": "running", "cart": "x"})
        self.assertEqual(c.credits_view(), {}, "nothing over a game")
        c.to_home()
        self.assertEqual((c.screen, c.credits_ui), ("home", None))


try:
    from driver import Driver, CONSOLE, qt
except ImportError:  # no PySide6 on the path the driver needs
    Driver, qt = object, None

if qt:
    from test_settings_ui import System


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class Headless(Driver, unittest.TestCase):
    """The window: driven with the pad, from the top bar's gear."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="creditsui-")
        self.sock = os.path.join(self.tmp, "sup.sock")
        self.toybox = os.path.join(self.tmp, "toybox")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COUCHMIX_TOYBOX_DIR", None)

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, system=True):
        sys.path.insert(0, os.path.join(CONSOLE, "tests"))
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="demo", play_seconds=600))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        self.sys = None
        if system:
            self.sys = System(self.tmp, self.sock)
            self.addCleanup(self.sys.close)
        la = self.launcher(system_socket=self.sys.path if system else None)
        la.credits_places = (self.toybox,)
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content"
                                  and (not system or la.sys_info), timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def to_credits_row(self):
        """Settings > About, on its last row."""
        la = self.la
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.tap("down", [s for s, _ in SECTIONS].index("about"))
        self.assertEqual(la.section(), "about")
        self.tap("a")
        for _ in range(20):
            if (la.pane_key or ("",))[0] == "credits":
                break
            self.tap("down")
        self.assertEqual(la.pane_key, ("credits",))

    def texts(self, name):
        """The visible items named name, in the order they're drawn
        (a Repeater's aren't QObject children: walked as drawn)."""
        out = []

        def walk(it):
            if not it.isVisible():
                return
            if it.objectName() == name:
                out.append(it)
            for child in it.childItems():
                walk(child)
        walk(self.item("creditsScreen"))
        return out

    def on_screen(self, name):
        """What item name draws is on the window, and its words whole."""
        self.draw()
        w, h = self.view.width(), self.view.height()
        drawn = self.drawn(self.item(name))
        self.assertTrue(drawn, name)
        for it, (left, top, right, bottom) in drawn:
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h, where)
            if it.property("truncated") is not None:
                self.assertFalse(it.property("truncated"), where)

    def both(self, name, then=None):
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def test_the_credits_with_the_pad(self):
        write_toybox(self.toybox)
        la = self.ready()
        self.to_credits_row()
        self.both("settings-about-credits", lambda m: self.on_screen("setPane"))
        # A Pi 5's About, its model and throttling too: twelve rows, and
        # the glass still ends where every page's does (120 px up).
        self.pump(timeout=0.3)
        self.backend.wrap(la.on_system)({
            "reply_to": "info", "ok": True, "uptime_s": 120, "temperature_c": 51.0,
            "throttled": {"raw": "0x0", "now": [], "since_boot": []},
            "versions": {"runner": "440d811b6b0a", "launcher": "11c2ae0f00ba", "system": "11c2ae0f00ba",
                         "console": "11c2ae0f00ba", "model": "Raspberry Pi 5 Model B Rev 1.0",
                         "os": "Debian GNU/Linux 13 (trixie)", "kernel": "6.12.47+rpt-rpi-2712", "labwc": "0.8.4"}})
        self.assertEqual(len(la.settings_view()["groups"][0]["rows"]), 12)
        self.both("settings-about-credits-pi5", lambda m: self.on_screen("setPane"))
        self.assertLessEqual(self.box(self.item("mainPaneGlass"))[3], 960.5)
        self.assertTrue([it for it, _ in self.drawn(self.item("setPane")) if it.objectName() == "setChevron"],
                        "the row's chevron")
        self.tap("a")
        self.assertEqual(la.screen, "credits")
        self.pump(lambda: self.item("creditsScreen").property("opacity") == 1, timeout=2)
        self.both("credits-list", lambda m: self.on_screen("creditsScreen"))
        self.assertEqual(self.item("creditsTitle").property("text"), "Game asset credits")
        words = [t.property("text") for t in self.texts("creditsRowLine")]
        self.assertIn("Creative Commons Attribution 4.0", words)
        self.assertIn("SIL Open Font License 1.1", words)
        self.assertIn("CC0 1.0 Universal (public domain)", words)
        self.assertEqual(self.item("creditsMore").property("text"), "1–7 of 9", "the rest on the next page")
        self.assertEqual(" ".join(w for w in words if w and CC_BY.find(w) >= 0), CC_BY, "the CC-BY line whole")
        rows = self.texts("creditsRow")
        self.assertTrue(rows[0].property("focused"))

        # MIT's pack line; A opens MIT's text.
        self.tap("down", 3)
        self.assertTrue(self.texts("creditsRow")[3].property("focused"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.item("creditsText").isVisible(), timeout=2))
        self.assertEqual(self.item("creditsTitle").property("text"), "MIT License")
        lines = [t.property("text") for t in self.texts("creditsTextLine")]
        self.assertTrue(any(line.startswith("Permission is hereby granted") for line in lines), lines)
        self.assertFalse(self.item("creditsList").isVisible())
        self.both("credits-mit", lambda m: self.on_screen("creditsScreen"))

        # B: the list, where it was; OFL's, long, scrolls.
        self.tap("b")
        self.assertTrue(self.pump(lambda: self.item("creditsList").isVisible(), timeout=2))
        self.assertTrue(self.texts("creditsRow")[3].property("focused"))
        self.tap("down")
        self.tap("a")
        self.pump(timeout=0.1)
        self.assertEqual(self.item("creditsMore").property("text"), "Lines 1–15 of 42")
        self.tap("down")
        self.tap("rb")
        self.pump(timeout=0.1)
        self.assertEqual(self.item("creditsMore").property("text"), "Lines 18–32 of 42")
        first = self.texts("creditsTextLine")[0].property("text")
        self.assertTrue(first.startswith("Clause 16:"), first)
        self.on_screen("creditsScreen")

        # B: the list; down to its end, which scrolls into view.
        self.tap("b")
        self.tap("down", 4)
        self.pump(timeout=0.1)
        words = [t.property("text") for t in self.texts("creditsRowLine")]
        self.assertEqual(words[-1], "Kenney Impact Sounds by Kenney (CC0-1.0)")
        self.assertTrue(self.texts("creditsRow")[-1].property("focused"))
        self.assertEqual(self.item("creditsMore").property("text"), "3–9 of 9")
        self.both("credits-list-end", lambda m: self.on_screen("creditsScreen"))

        # B: About again, on the credits row.
        self.tap("b")
        self.assertEqual((la.screen, la.section(), la.pane_key), ("settings", "about", ("credits",)))
        self.assertTrue(self.pump(lambda: not self.item("creditsScreen").isVisible(), timeout=2))
        opened = self.logged("credits_open")
        self.assertEqual((opened[-1]["packs"], opened[-1]["error"]), (5, None))

    def test_missing_then_malformed(self):
        la = self.ready(system=False)
        self.to_credits_row()
        self.tap("a")
        self.assertEqual(la.screen, "credits")
        self.pump(timeout=0.1)
        self.assertTrue(self.item("creditsMessage").isVisible())
        self.assertEqual(self.item("creditsMessage").property("text"), credits.MISSING)
        self.assertFalse(self.item("creditsList").isVisible())
        self.both("credits-missing", lambda m: self.on_screen("creditsScreen"))
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        write_toybox(self.toybox, raw=b"not json")
        self.tap("a")
        self.pump(timeout=0.1)
        self.assertEqual(self.item("creditsMessage").property("text"), credits.UNREADABLE)
        self.on_screen("creditsScreen")
        self.tap("b")
        self.assertEqual(la.screen, "settings")


if __name__ == "__main__":
    unittest.main()
