"""Controller navigation within and across the Home viewport in the launcher."""
import os
import sys
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from test_library_screens import Base, qt  # noqa: E402


@unittest.skipIf(qt is None, "requires PySide6")
class HomeShelfNavigation(Base, unittest.TestCase):

    def start_empty(self):
        """The launcher on a library with nothing in it: no game, no dev cart."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="empty", play_seconds=600,
                                                   launch_seconds=0.2))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content"))
        return la

    def test_an_empty_library_says_how_to_get_a_game_on(self):
        la = self.start_empty()
        browse = la.home_view()["browse"]
        self.assertEqual([r["title"] for r in browse["rows"]], ["Get started"])
        self.assertEqual([c["kind"] for c in browse["rows"][0]["cards"]], ["add", "devmode"])
        self.assertIn("developer mode", browse["hint"])
        self.draw()
        feed = self.item("homeShelfFeed")
        hint = next(child for row in feed.childItems() for child in row.childItems()
                    if child.objectName() == "homeEmptyHint")
        self.assertTrue(hint.isVisible())
        self.assertEqual(hint.property("text"), browse["hint"])
        self.assertTrue(hint.property("lineCount") <= 3, hint.property("lineCount"))
        # Add a game opens Add a game; B comes back to Home.
        self.tap("a")
        self.assertEqual(la.screen, "add")
        self.tap("home")
        self.assertEqual(la.screen, "home")
        # Developer mode opens its screen, and B goes back Home, not to
        # Settings.
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "devmode")
        self.tap("b")
        self.assertEqual(la.screen, "home")

    def test_a_library_with_games_has_no_hint(self):
        la = self.start(seed="design")
        self.assertEqual(la.home_view()["browse"]["hint"], "")
        self.assertNotIn("Get started", [r["title"] for r in la.home_view()["browse"]["rows"]])

    def test_library_and_search_from_the_home_header(self):
        la = self.start(seed="design")
        self.tap("up")
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.screen, "all")
        self.tap("x")
        self.tap("y")
        label = self.item("librarySelection")
        self.assertTrue(label.isVisible())
        self.assertEqual(label.property("text"), "Installed  ·  A–Z")
        self.tap("home")
        self.tap("up")
        self.tap("right", 2)
        self.tap("a")
        self.assertEqual(la.screen, "search")
        self.tap("a")
        self.assertTrue(la.editing_search)
        self.backend.wrap(la.type_text)("plan")
        self.tap("start")
        self.assertEqual([card["name"] for card in la.home_view()["browse"]["cards"]], ["Planetoid"])

    def test_game_options_keep_only_the_selected_cover_bright(self):
        self.start(seed="design")
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        tiles = self.continue_playing_tiles()
        for column in (0, 5):
            self.tap("right", column)
            before = self.draw()
            sample = []
            for tile in (tiles[column], tiles[5-column]):
                left, top, right, bottom = self.box(tile)
                sample.append((round((left + right) / 2), round((top + bottom) / 2)))
            self.tap("start")
            after = self.draw()
            self.assertEqual(before.pixelColor(*sample[0]), after.pixelColor(*sample[0]))
            self.assertNotEqual(before.pixelColor(*sample[1]), after.pixelColor(*sample[1]))
            self.tap("b")

    def test_last_row_stops_at_the_bottom_padding(self):
        self.start(seed="design")
        feed = self.item("homeShelfFeed")
        glass = self.item("mainPaneGlass")
        last = len(self.la.home_view()["browse"]["rows"]) - 1
        self.tap("down", last)
        self.pump(timeout=.35)
        self.assertEqual(self.la.shelf, last)
        end = feed.y()
        self.assertFalse(self.item("homeBottomFade").isVisible())

        # Moving focus up leaves the last row at its resting card size.
        self.tap("up")
        self.pump(timeout=.35)
        self.assertEqual(feed.y(), end)
        card_bottom = max(bounds[3] for _, bounds in self.drawn(feed))
        self.assertAlmostEqual(self.box(glass)[3] - card_bottom, glass.property("padding"))

        self.tap("up")
        self.pump(timeout=.35)
        self.assertGreater(feed.y(), end)
        self.assertTrue(self.item("homeBottomFade").isVisible())

    def test_shelf_fades_only_toward_the_outer_edge(self):
        self.start(seed="design")
        self.tap("down", 2)
        self.pump(timeout=.3)
        for name in ("homeTopFade", "homeBottomFade"):
            with self.subTest(name=name):
                grab = self.item(name).grabToImage()
                self.assertTrue(self.pump(lambda: not grab.image().isNull()))
                image = grab.image()
                alpha = [image.pixelColor(image.width() // 2, y).alpha() for y in range(image.height())]
                if name == "homeBottomFade":
                    alpha.reverse()
                self.assertGreater(alpha[0], 240)
                self.assertLess(alpha[-1], 16)
                self.assertTrue(all(inner <= outer + 1 for outer, inner in zip(alpha, alpha[1:])), alpha)

    def test_window_only_moves_when_focus_crosses_an_edge(self):
        self.start(seed="design")
        feed = self.item("homeShelfFeed")
        viewport = feed.parentItem()
        glass = self.item("mainPaneGlass")
        top = feed.y()
        self.assertAlmostEqual(self.box(feed)[1] - self.box(glass)[1], glass.property("padding"))
        self.assertFalse(self.item("homeTopFade").isVisible())
        self.assertTrue(self.item("homeBottomFade").isVisible())
        self.tap("down")
        self.pump(timeout=.3)
        self.assertEqual(self.la.shelf, 1)
        self.assertEqual(feed.y(), top)

        # Couch Co-op, the last shelf, isn't all in view: the feed moves up
        # until it is, and no further.
        self.tap("down")
        self.pump(timeout=.3)
        middle = feed.y()
        self.assertLess(middle, top)
        self.assertGreaterEqual(middle + viewport.property("pitch"), viewport.property("edgeFadeHeight"))
        self.assertTrue(self.item("homeTopFade").isVisible())
        self.assertFalse(self.item("homeBottomFade").isVisible())
        self.tap("up")
        self.pump(timeout=.3)
        self.assertEqual(self.la.shelf, 1)
        self.assertEqual(feed.y(), middle)

        self.tap("up")
        self.pump(timeout=.3)
        self.assertEqual(self.la.screen, "home")
        self.assertEqual(feed.y(), top)
