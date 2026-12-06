#!/usr/bin/env python3
"""All games, Game info and Add a game in the launcher, headless:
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

    def start(self, seed="demo", layout="nintendo", carts=None):
        """The fake library supervisor with seed (and the dev carts in
        carts), and the launcher on a pad of layout."""
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=carts, seed=seed, play_seconds=600,
                                                   launch_seconds=0.2))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout=layout)]})
        self.assertTrue(self.pump(lambda: la.has_library and (la.games or la.carts) and la.look() == "content"))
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
        self.assertTrue(self.pump(lambda: (la.downloads.get("snowline") or {}).get("state") == "downloading"))
        # From home: its last tile.
        self.tap("right", len(la.row_items()) - 1)
        self.tap("a")
        self.assertEqual((la.screen, la.all_index()), ("all", 0))
        self.assertEqual([t["name"] for t in self.backend.all_.rows],
                         [*(lib.display_name(g) for g in la.games), "Add your own games"])
        snow = next(t for t in self.backend.all_.rows if t["key"] == "game:snowline")
        self.assertEqual((snow["brief"], snow["tone"], snow["icon"], snow["progress"]), ("", "sky", "busy", 0.35))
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
                gid = f"extra{i:02d}"
                self.fake.games[gid] = dict(id=gid, url=f"https://x.example/{gid}.cmx", name=f"Extra {i + 1}",
                                            state="installed", has_cart=True, size=1_000_000, players=1,
                                            version="1", net_domains=[], network=None, added=now - 99 * 86400)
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
        self.more_games(8)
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
        la.open_all()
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

    def test_badges(self):
        """Active downloads have an icon-only badge, including before the size is known."""
        la = self.start()
        la.open_all()
        self.assertTrue(self.pump(lambda: any(t["badge"].startswith("Downloading")
                                              for t in self.backend.all_.rows)))
        rows = {t["name"]: t for t in self.backend.all_.rows}
        self.assertEqual((rows["missing"]["brief"], rows["missing"]["tone"]), ("Failed", "coral"))
        self.assertEqual((rows["Neon Drift"]["brief"], rows["Neon Drift"]["tone"]), ("Can't play", "coral"))
        self.assertEqual((rows["Lantern Keep"]["brief"], rows["Lantern Keep"]["tone"]), ("", "muted"))
        # A download whose size isn't known: no percentage, ever.
        with self.fake.lock:
            self.fake.games["nosize1"] = dict(id="nosize1", url="https://x.example/nosize/game.cmx", name="No Size",
                                              state="not_installed", network=None, added=time.time(),
                                              _plan={"speed": 0})
            self.fake.start_download("nosize1")
        self.fake.changed()
        self.assertTrue(self.pump(lambda: (la.downloads.get("nosize1") or {}).get("state") == "downloading"))
        tile = next(t for t in self.backend.all_.rows if t["key"] == "game:nosize1")
        self.assertEqual((tile["badge"], tile["brief"], tile["progress"]), ("Downloading", "", -1.0))
        self.draw()
        disc = [b for b in (self.box(it) for it in self.under("allView", "tileBadge") if it.isVisible())
                if b[2] - b[0] < 60]
        self.assertTrue(disc, "a download with no percentage is its icon in a disc")
        self.assertEqual(round(disc[0][2] - disc[0][0]), round(disc[0][3] - disc[0][1]))
        self.both("all-games-badges")

    def test_download_progress_changes_the_badge_ring(self):
        la = self.start()
        la.open_all()
        gid = next(game["id"] for game in la.games if lib.display_name(game) == "Lantern Keep")
        self.pump(timeout=.4)  # let the Library pane settle before sampling its tiles
        samples = []
        for got in (25, 75):
            self.fake.emit(gid, "downloading", got, 100)
            self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("got") == got))
            image = self.draw()
            badge = next(item for item in self.under("allView", "tileBadge")
                         if item.isVisible() and item.parentItem().property("name") == "Lantern Keep")
            self.assertEqual(badge.property("words"), "")
            self.assertEqual(badge.width(), badge.height())
            left, top, right, bottom = self.box(badge)
            # Six o'clock changes from the faint track to the filled arc.
            ring_point = round((left + right) / 2), round(bottom - (bottom - top) * .08)
            ring = image.pixelColor(*ring_point)
            left, top, right, bottom = self.box(badge.parentItem())
            cover = image.pixelColor(round((left + right) / 2), round(bottom - 6))
            samples.append((ring, cover))
        self.assertNotEqual(samples[0][0], samples[1][0])
        self.assertEqual(samples[0][1], samples[1][1])
        for scene in ("dawn", "midday", "golden-hour", "dusk", "late-night"):
            with self.subTest(scene=scene):
                self.backend.wrap(la.set_background)(scene)
                fill = self.draw().pixelColor(*ring_point)
                self.assertEqual(fill.name().upper(), la.theme_view()["focusTint"])


@unittest.skipIf(qt is None, "needs PySide6")
class GameInfo(Base, unittest.TestCase):
    def open(self, name):
        la = self.la
        gid = next(g["id"] for g in la.games if lib.display_name(g).startswith(name))
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))  # the full record
        return gid

    def test_hardware_note_stays_visible_on_a_full_game_page(self):
        la = self.start()
        self.open("Probe")
        warning = "Made for faster consoles — may run slowly on this one."
        la.page_rec["hardware_compat"] = {"status": "warn", "warnings": [warning]}
        la.page_rec["notes"] = ["Publisher note."] * 10
        self.view.resize(1280, 720)
        drawn = self.on_screen("hardwareNote", size=(1280, 720))
        self.assertEqual(drawn[0][0].property("text"), warning)
        self.assertIn("Play", self.backend.views["page"]["actions"])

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
                self.assertEqual(len(buttons), 4)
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

    def test_every_state_in_both_modes(self):
        """Installed, asking for the network, downloading, failed, can't be
        played, not installed with a save, and a name too long to fit:
        only the available facts and every button in view."""
        la = self.start()
        for name in ("Probe", "Blocks Party", "starfield", "missing", "Neon Drift", "Lantern Keep",
                     "The Extraordinarily"):
            self.open(name)
            v = self.backend.views["page"]
            values = [f["value"] for f in v["facts"]]
            self.assertFalse({"Creator", "Description", "Details"} & {f["label"] for f in v["facts"]}, name)
            self.assertFalse({lib.NOT_PROVIDED, lib.NOT_KNOWN} & set(values), name)
            self.assertIn("Delete", v["actions"], name)
            for part in ("about", "buttons", "details"):
                self.on_screen(part)
            drawn = [it.property("text") for it, _ in self.drawn(self.item("buttons")) if it.property("text")]
            self.assertEqual(drawn, v["actions"], name)
            self.both("game-info-" + name.split()[0].lower())
            la.close_game()
        # Installed, with a save: Play first, its save's age.
        self.open("Probe")
        self.assertEqual(self.backend.views["page"]["actions"],
                         ["Play", "Check for updates", "Block internet", "Delete", "Clear save data"])
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Save data"], "Last written 20 minutes ago")

    def test_toggle_internet_and_clear_shared_downloads_from_the_controller(self):
        la = self.start()
        gid = self.open("Probe")
        with self.fake.lock:
            self.fake.games[gid]["data_bytes"] = 2_000_000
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

    def test_downloading_then_ready(self):
        la = self.start()
        self.open("Lantern Keep")
        self.tap("a")  # Download
        self.assertTrue(self.pump(lambda: (la.downloads.get(la.page) or {}).get("state") == "downloading"))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Pause download")
        self.assertEqual(self.backend.views["pageStatus"]["icon"], "busy")
        self.both("game-info-downloading")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        self.assertEqual(la.page_actions()[0][0], "Play")
        self.shot("game-info-ready")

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
        self.assertEqual(self.backend.views["pageStatus"]["icon"], "pause")
        self.both("game-info-suspended")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "quit"})


@unittest.skipIf(qt is None, "needs PySide6")
class AddGame(Base, unittest.TestCase):
    def test_in_both_modes(self):
        la = self.start()
        la.open_all()
        la.open_add_link()
        self.on_screen("keys")
        keys = self.under("keys", "key")
        self.assertEqual(len(keys), len(osk.layout_keys(osk.LAYOUT)))
        self.both("add")

        # The focus is on the key the keyboard says: Add game, on the bottom-right rail.
        self.tap("down", 5)
        self.tap("left")  # wraps from col 0 to Add game on the right rail
        self.assertEqual(la.kb.focused().action, osk.DONE)
        self.draw()
        done = next(k for k in keys if k.property("done"))
        self.assertEqual([key for key in keys if key.property("selected")], [done])
        left, _, right, _ = self.box(done)
        self.assertGreater(right - left, done.width())
        self.tap("y")  # one-shot shift
        self.assertEqual((self.backend.views["kb"]["shiftMode"], self.backend.views["kb"]["note"]),
                         (osk.SHIFT_ONCE, ""))
        self.both("add-shift-done")
        self.tap("y")  # caps lock
        self.assertEqual((self.backend.views["kb"]["shiftMode"], self.backend.views["kb"]["note"]),
                         (osk.SHIFT_LOCK, ""))
        self.tap("y")  # off

        # Waiting for the supervisor's answer, then what it refused.
        la.add_pending = la.clock()
        self.backend.refresh()
        self.assertEqual((self.backend.views["kb"]["note"], self.backend.views["kb"]["tone"]), ("Adding...", "busy"))
        self.both("add-adding")
        la.add_pending = None
        la.type_text("ftp://example.com/x.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual(self.backend.views["kb"]["note"], lib.ADD_ERRORS["bad_scheme"])
        self.on_screen("addNote")
        self.both("add-refused")

    def test_a_long_address_scrolls_with_the_caret(self):
        la = self.start()
        la.open_add_link()
        la.type_text("x.example/" + "long/" * 80 + "game.cmx", paste=True)
        self.draw()
        field = self.box(self.item("addField"))
        caret = self.box(self.item("caret"))
        self.assertTrue(field[0] < caret[0] and caret[2] < field[2], f"the caret at {caret} in {field}")
        self.shot("add-long")
        self.key(0x01000010)  # Home: the caret to the start, and the field scrolls back
        self.draw()
        caret = self.box(self.item("caret"))
        self.assertLess(caret[0] - field[0], 40)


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
        la.open_add_link()
        for part in ("addField", "keys"):
            self.on_screen(part, (1280, 720))
        self.shot("add-1280x720")


@unittest.skipIf(qt is None, "needs PySide6")
class CoverArt(Base, unittest.TestCase):
    """A cart's cover art, a real PNG, drawn on its tile, in Game info and
    on the starting screen: a library game's cover_file and a dev cart's
    entry in the list's covers."""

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
        self.fake_call({"cmd": "fake", "op": "cover", "id": "breakout", "file": art})
        self.assertTrue(self.pump(lambda: la.game_rec("breakout").get("cover_file") == art))
        self.assertTrue(self.art_on(self.tile_named("Breakout")))
        self.assertFalse(self.art_on(self.tile_named("Planetoid")), "only the game with art")
        self.both("cover-art-home")
        la.open_game("breakout")
        self.assertTrue(self.pump(lambda: la.screen == "game" and self.backend.views["page"].get("cover", {})
                                  .get("image")))
        self.assertTrue(self.art_on(self.item("pageCover")))
        self.shot("cover-art-game-info")
        self.tap("b")
        self.fake.args.launch_seconds = 4.0
        self.fake_call({"cmd": "launch", "game": "breakout"})
        self.assertTrue(self.pump(lambda: self.backend.look_ == "launching", 4))
        self.assertTrue(self.art_on(self.item("launchCover")))
        self.shot("cover-art-starting")
        self.fake_call({"cmd": "quit"})

    def test_a_dev_carts_cover_on_its_tile(self):
        carts = os.path.join(self.tmp, "carts")
        tree = os.path.join(carts, "walls")
        os.makedirs(tree)
        with open(os.path.join(tree, "manifest.json"), "w") as f:
            json.dump({"name": "Walls", "cover": "art/cover.png"}, f)
        os.makedirs(os.path.join(tree, "art"))
        self.png(os.path.join(tree, "art", "cover.png"), self.ART)
        os.makedirs(os.path.join(carts, "plain"))
        with open(os.path.join(carts, "plain", "manifest.json"), "w") as f:
            json.dump({"name": "Plain"}, f)
        la = self.start("empty", carts=carts)
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        self.assertTrue(self.pump(lambda: la.carts == ["plain", "walls"] and "walls" in la.cart_covers))
        self.assertTrue(self.art_on(self.tile_named("Walls")))
        self.assertFalse(self.art_on(self.tile_named("Plain")))
        self.shot("cover-art-dev-cart")


if __name__ == "__main__":
    unittest.main()
