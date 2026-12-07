#!/usr/bin/env python3
"""All games and Game info in the launcher, headless:
drawn in light and dark modes and checked for what they show and where:
nothing off the screen, the focus where the console says.

Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_library_screens

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from couchmix_launcher import console, osk
    from couchmix_launcher import library_ui as lib

MODES = ("light", "dark")


class Base(Driver):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="library-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start(self, seed="demo", layout="nintendo"):
        """The library socket peer and the launcher on the requested controller layout."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed=seed, play_seconds=600,
                                                   launch_seconds=0.2))
        self.addCleanup(self.fake.close)
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout=layout)]})
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        return la

    def both(self, name):
        """A shot of what's on screen in light and in dark, back in light."""
        for mode in MODES:
            self.look(mode)
            self.shot(f"{name}-{mode}")
        self.look("light")

    def fake_call(self, msg):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()

    def on_screen(self, name, size=(1920, 1080)):
        """The named item and its children fit on the screen."""
        self.draw()

        drawn = self.drawn(self.item(name))
        self.assertTrue(drawn, name)
        for it, (left, top, right, bottom) in drawn:
            where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
            self.assertTrue(left >= 0 and top >= 0 and right <= size[0] and bottom <= size[1], where)
        return drawn

    def under(self, name, kind):
        """The items named kind anywhere under the item named name."""
        out = []

        def walk(it):
            for child in it.childItems():
                if child.objectName() == kind:
                    out.append(child)
                walk(child)
        walk(self.item(name))
        return out


@unittest.skipIf(qt is None, "needs PySide6")
class Design(Base, unittest.TestCase):
    """Library content, glass and footer visibility in both room palettes."""

    def test_all_games_in_both_modes(self):
        la = self.start("design")
        # From home: its last tile.
        self.tap("right", len(la.row_items()) - 1)
        self.tap("a")
        self.assertEqual((la.screen, la.all_index()), ("all", 0))
        self.assertEqual([t["name"] for t in self.backend.all_.rows],
                         [lib.display_name(g) for g in la.games])
        for mode in MODES:
            self.look(mode)
            self.shot(f"design-all-{mode}")
            self.assertTrue(self.item("mainPaneGlass").isVisible())


@unittest.skipIf(qt is None, "needs PySide6")
class AllGames(Base, unittest.TestCase):
    def more_games(self, n):
        """n more installed games, played longest ago."""
        now = time.time()
        with self.fake.lock:
            for i in range(n):
                gid = f"dev:extra{i:02d}"
                self.fake.games[gid] = dict(id=gid, source="dev", title=f"Extra {i + 1}",
                                            state="installed", pinned=True, size=1_000_000,
                                            last_played=now - 99 * 86400)
        self.fake.changed()

    def tiles(self):
        """The grid's tiles that are drawn: [(item, box)]."""
        return [(t, self.box(t)) for t in self.under("allView", "allTile") if t.isVisible()]

    def test_two_whole_rows_the_next_peeking_and_the_grid_slides_to_it(self):
        """Two rows, whole, and the next peeking in under
        them, its top quarter in view, so it's plain there's more.
        Its badges wait until it's in view: the clip would
        cut through them."""
        la = self.start()
        self.more_games(12)
        self.assertTrue(self.pump(lambda: len(la.all_items()) > 2 * console.COLS))
        la.open_all()
        self.draw()
        view = self.box(self.item("allView"))
        row_top = round(self.tiles()[1][1][1])  # an unfocused tile in the first row
        peek_top = row_top + 2 * (246 + 40)
        self.assertEqual(round(view[1]), row_top - 28)
        whole = [(t, b) for t, b in self.tiles() if round(b[1]) < peek_top]
        peek = [(t, b) for t, b in self.tiles() if round(b[1]) == peek_top]
        self.assertEqual(len(whole), 2 * console.COLS)
        self.assertEqual(len(peek), min(console.COLS, len(la.all_items()) - 2 * console.COLS))
        self.assertEqual(round(view[3]) - peek_top, round(246 / 4), "a quarter of a tile")
        self.assertTrue(all(t.property("badge") == "" for t, _ in peek), "no badges cut in half")
        self.assertEqual(len(self.tiles()), len(whole) + len(peek), "nothing below the peek")
        self.both("all-games-more")

        # Down twice: the grid slides up a row, and the row that left is
        # clipped at the view's top, under the heading.
        self.tap("down", 2)
        self.assertEqual((la.all_index(), self.backend.views["allGames"]["row"]), (2 * console.COLS, 1))
        self.draw()
        focused = next(b for t, b in self.tiles() if t.property("focused"))
        self.assertAlmostEqual((focused[1] + focused[3]) / 2, row_top + 286 + 123, places=3, msg="center of the second row")
        self.assertGreaterEqual(focused[3] - focused[1], 266)
        self.assertLess(focused[3], peek_top, "pulse stays above the next row")
        self.assertGreaterEqual(min(round(b[1]) for it, b in self.drawn(self.item("allView"))), round(view[1]))
        self.shot("all-games-scrolled")
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["on"], "all")
        self.both("all-games-options-scrolled")
        self.tap("b")
        self.tap("up", 2)
        self.assertEqual(self.backend.views["allGames"]["row"], 0)

    def test_options_beside_its_tile_inside_the_margins(self):
        la = self.start()
        self.more_games(console.COLS)
        self.assertTrue(self.pump(lambda: len(la.games) > console.COLS))
        la.open_all()
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        for i, (key, _) in enumerate(la.all_items()[:console.COLS]):
            la.all_key, la.all_idx = key, i
            self.tap("start")
            self.draw()
            menu = self.box(self.item("allOptions"))
            tile = next(b for t, b in self.tiles() if t.property("focused"))
            self.assertTrue(menu[0] >= 120 and menu[2] <= 1800, f"column {i}: the menu at {menu}")
            self.assertTrue(menu[0] >= tile[2] + 39 or menu[2] <= tile[0] - 39,
                            f"column {i}: the menu at {menu} over its tile at {tile}")
            self.assertLessEqual(menu[3], 976, f"column {i}: the menu at {menu}")
            if i == 3:
                self.both("all-games-options-left")
            self.tap("b")
            self.assertEqual(self.backend.views["options"], {})


@unittest.skipIf(qt is None, "needs PySide6")
class GameInfo(Base, unittest.TestCase):
    def open(self, name):
        la = self.la
        gid = next(g["id"] for g in la.games if lib.display_name(g).startswith(name))
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))  # the full record
        return gid


    def test_header_cover_and_actions_share_a_left_edge(self):
        self.start(seed="design")
        self.open("Mansion")
        self.look("light")
        for height in (720, 1080):
            self.view.resize(height * 16 // 9, height)
            for action in ("up", "down"):
                self.tap(action)
                frame = self.draw()
                cover_left = round(self.box(self.item("pageCover"))[0])
                self.assertEqual(cover_left, frame.width() // 16)
                buttons = self.under("buttons", "pageButton")
                self.assertEqual(len(buttons), len(self.la.page_actions()))
                self.assertEqual(round(self.box(self.item("homeTab"))[0]), cover_left)
                for item in buttons:
                    _, top, _, bottom = self.box(item)
                    # Scan nearby columns for the first visible stroke, including
                    # the side bearing of the glyph and the live focus transform.
                    first_ink = next((x for x in range(cover_left - 15, cover_left + 40)
                                      if any(frame.pixelColor(x, y).lightness() < 75
                                             for y in range(round(top) + 2, round(bottom) - 1))), None)
                    self.assertIsNotNone(first_ink, item.objectName())
                    self.assertAlmostEqual(first_ink, cover_left, delta=1, msg=item.objectName())

    def test_room_glass_is_tinted_once_in_both_modes(self):
        from PySide6.QtGui import QImage

        self.start(seed="design")
        self.open("Mansion")
        for mode, scene, opacity in (("light", "midday", 0.43), ("dark", "late-night", 0.35)):
            self.look(mode)
            frame = self.draw()
            root = self.view.rootObject()
            texture = root.property("glassTexture").toLocalFile()
            self.assertTrue(texture.endswith(f"/room/glass/{scene}.jpg"))
            art = QImage(texture)
            self.assertFalse(art.isNull())
            # Sample unobstructed glass in the right half of the panel. The room
            # fills the screen, zoomed about its bottom-right corner.
            x, y = 1500, 320
            w, h = (side * root.property("roomZoom") for side in (frame.width(), frame.height()))
            source = art.pixelColor(int((x - frame.width() + w) / w * art.width()),
                                    int((y - frame.height() + h) / h * art.height()))
            ground = root.property("ground")
            actual = frame.pixelColor(x, y).getRgb()[:3]
            for value, bg, fg in zip(actual, ground.getRgb(), source.getRgb()):
                self.assertAlmostEqual(value, bg + opacity * (fg - bg), delta=3)


    def test_the_focus_moves_with_the_buttons(self):
        la = self.start()
        self.open("Blocks Party")
        self.assertEqual(la.page_actions()[0][0], "Play")
        self.tap("down")
        self.draw()
        buttons = self.under("buttons", "pageButton")
        self.assertEqual([i for i, button in enumerate(buttons) if button.property("focused")], [1])
        button = buttons[1]
        left, _, right, _ = self.box(button)
        self.assertGreater(right - left, button.width())
        self.shot("game-info-focus")

    def test_toggle_internet_and_clear_shared_downloads_from_the_controller(self):
        la = self.start()
        gid = self.open("Probe")
        with self.fake.lock:
            self.fake.games[gid]["data_bytes"] = 2_000_000
            self.fake.mine(self.fake.games[gid])["save"] = {"state": "saved"}
            self.fake.changed()
        self.assertTrue(self.pump(lambda: la.page_rec.get("has_data")))
        self.tap_to("Block internet")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("internet") is False))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Allow internet")
        self.tap_to("Clear downloaded data")
        self.tap("a")
        self.assertEqual(la.dialog_view()["focus"], "no")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("has_data") is False))
        self.assertIn("Clear save data", self.backend.views["page"]["actions"])
        self.assertNotIn("Clear downloaded data", self.backend.views["page"]["actions"])


    def test_suspended(self):
        la = self.start()
        gid = next(g["id"] for g in la.games if g.get("name") == "Probe")
        la.row_key = ("game", gid)
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.tap("start")
        self.tap("down")
        self.tap("a")  # Game info
        self.assertEqual((la.screen, la.page), ("game", gid))
        self.assertEqual(la.page_actions()[0], ("Resume", "resume"))
        self.assertIn("Resume", self.backend.views["page"]["actions"])
        self.both("game-info-suspended")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "quit"})


@unittest.skipIf(qt is None, "needs PySide6")
class At720p(Base, unittest.TestCase):
    """A TV in 720p: the same screens, scaled, still on the screen and
    fully on screen."""

    def test_the_three_screens(self):
        la = self.start()
        self.view.resize(1280, 720)
        la.open_all()
        self.on_screen("allView", (1280, 720))
        self.shot("all-games-1280x720")
        la.open_game(next(g["id"] for g in la.games if g.get("name") == "Blocks Party"))
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))
        for part in ("about", "buttons", "details"):
            self.on_screen(part, (1280, 720))
        self.shot("game-info-1280x720")
        la.close_game()


@unittest.skipIf(qt is None, "needs PySide6")
class CoverArt(Base, unittest.TestCase):
    """A console-owned cover drawn on the shelf, game page and launch screen."""

    ART = "#e0109a"

    def png(self, path, color):
        from PySide6.QtGui import QColor, QImage
        img = QImage(64, 64, QImage.Format.Format_RGB32)
        img.fill(QColor(color))
        self.assertTrue(img.save(path, "PNG"))
        return path

    def art_on(self, item, color=ART):
        """Whether item's cover shows color a third of the way down its
        middle, clear of the name and its shade: the image, drawn (the
        Canvas loads it on its own time)."""
        from PySide6.QtGui import QColor
        want = QColor(color)
        for _ in range(15):
            img = self.draw()
            left, top, right, bottom = self.box(item)
            got = img.pixelColor(round((left + right) / 2), round(top + (bottom - top) / 3))
            if max(abs(got.red() - want.red()), abs(got.green() - want.green()),
                   abs(got.blue() - want.blue())) <= 4:
                return True
        return False

    def tile_named(self, name):
        return next(t for t in self.continue_playing_tiles() if t.property("name") == name)

    def test_a_library_games_cover_on_its_tile_its_page_and_the_starting_screen(self):
        la = self.start("design")
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        art = self.png(os.path.join(self.tmp, "cover.png"), self.ART)
        self.assertFalse(self.art_on(self.tile_named("Breakout")), "the generated cover first")
        self.fake_call({"cmd": "fake", "op": "cover", "id": "dev:breakout", "file": art})
        self.assertTrue(self.pump(lambda: la.game_rec("dev:breakout").get("cover_file") == art))
        self.assertTrue(self.art_on(self.tile_named("Breakout")))
        self.assertFalse(self.art_on(self.tile_named("Planetoid")), "only the game with art")
        self.both("cover-art-home")
        la.open_game("dev:breakout")
        self.assertTrue(self.pump(lambda: la.screen == "game" and self.backend.views["page"].get("cover", {})
                                  .get("image")))
        self.assertTrue(self.art_on(self.item("pageCover")))
        self.shot("cover-art-game-info")
        self.tap("b")
        self.fake.args.launch_seconds = 4.0
        self.fake_call({"cmd": "launch", "game": "dev:breakout"})
        self.assertTrue(self.pump(lambda: self.backend.look_ == "launching", 4))
        self.assertTrue(self.art_on(self.item("launchCover")))
        self.shot("cover-art-starting")
        self.fake_call({"cmd": "quit"})


if __name__ == "__main__":
    unittest.main()
