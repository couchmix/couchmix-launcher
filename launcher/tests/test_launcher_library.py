#!/usr/bin/env python3
"""The launcher against the real supervisor and library, with presses
injected the way couchmix-input sends them (driver.py).
With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from keyboard_driver import plan_url

from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, CONSOLE)

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402

from fault_server import FaultServer  # noqa: E402
from test_library_kit import (DEFAULT_MANIFEST, Supervisor, cart, cart_manifest_bytes, countcart, countcart_count,
                              fake_runner, jail_works, set_fake_mode)  # noqa: E402


def seccomp_works():
    """Whether this interpreter has python3-seccomp. The kit's Supervisor
    runs the supervisor with sys.executable, and even a fake runner's
    launch goes through the jail's seccomp filter: without it every launch
    is refused as a sandbox error (a venv made without
    --system-site-packages has no seccomp)."""
    try:
        from runner import jail
    except ImportError:
        return False
    return jail.seccomp is not None


def compositor():
    """The Wayland compositor's socket (start-labwc.sh's labwc), or None."""
    d = os.environ.get("WAYLAND_DISPLAY")
    if not d:
        return None
    p = d if d.startswith("/") else os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), d)
    return p if os.path.exists(p) else None


@unittest.skipIf(qt is None, "needs PySide6")
class Base(Driver):
    runner = None
    sup_args = ()

    @classmethod
    def publish_cart(cls, path, data, **metadata):
        cls.srv.put(path, data)
        manifest = cart_manifest_bytes(data, {**DEFAULT_MANIFEST, **metadata}, cart_url=os.path.basename(path))
        cls.srv.put(path + ".json", manifest)

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.addClassCleanup(cls.srv.stop)
        cls.publish_cart("/newer.cmx", cart(), name="Newer Game", couchmix=2)
        cls.publish_cart("/game.cmx", cart())
        cls.publish_cart("/evil.cmx", cart(), name="Evil\u0000Game\ud800")
        cls.publish_cart("/big.cmx", cart(files=[("blob.bin", os.urandom(2 << 20))]))

    def setUp(self):
        self.srv.clear()
        self.tmp = tempfile.mkdtemp(prefix="library-")
        self.sup = Supervisor(self.tmp, runner=self.runner or fake_runner(self.tmp), extra=self.sup_args)
        self.sup.start()
        self.sock = self.sup.sock
        self.launcher()
        self.assertTrue(self.pump(lambda: self.la.has_library and self.la.look() == "content"),
                        self.sup.output())

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])
        self.sup.cleanup()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_by_pasting(self, path):
        """Add a game by pasting its URL: from All
        games, and it opens in Game info."""
        la = self.la
        la.open_all()
        la.open_add_link()
        la.kb = osk.Keyboard("")
        la.type_text(self.srv.url(path), paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        return la.page

    def on_tile(self, gid):
        """All games, focused on the game's tile."""
        self.la.open_all()
        self.la.all_key = ("game", gid)
        self.pump(timeout=0.05)


    def close_game(self):
        """Home over the game, then its Options' Close game."""
        la = self.la
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content", 10), self.sup.output())
        self.assertEqual(la.screen, "home")
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"][0], "Close game")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
        self.assertEqual(self.last_end()["reason"], "quit", self.sup.output())

    def last_end(self):
        """The supervisor's last terminated event, or {}."""
        ends = [e for e in self.sup.events() if e["kind"] == "terminated"]
        return ends[-1] if ends else {}

    def settle(self, timeout=20):
        """Until the open game's download has ended and the page has the
        record that says so."""
        la = self.la
        ok = self.pump(lambda: (la.page_rec or {}).get("state") not in (None, "downloading")
                       and lib.state_of(la.page_rec, la.downloads.get(la.page)) != "downloading",
                       timeout)
        self.assertTrue(ok, self.sup.output())
        self.pump(timeout=0.3)  # the follow-up game reply
        return lib.status(la.page_rec, la.downloads.get(la.page))

    def said(self, text, timeout=5):
        """A toast containing text was said."""
        return self.pump(lambda: any(text in t for t in self.la.toasts_said), timeout)


class Shelves(Base, unittest.TestCase):
    sup_args = ("--hardware-profile", '{"graphics":{"gles":"2.0"},"tier":"light"}')

    def test_catalog_discovery_install_and_unfollow(self):
        games = [{"manifest": f"game-{i}.cmx.json", "note": f"Pick {i}"} for i in range(7)]
        doc = {"couchmix_catalog": 1, "name": "Co-op", "games": games}
        self.srv.put("/studio/catalog.json", json.dumps(doc).encode())
        data = cart()
        self.srv.put("/studio/coop.cmx", data)
        for i, entry in enumerate(games):
            self.srv.put("/studio/" + entry["manifest"],
                         cart_manifest_bytes(data, {**DEFAULT_MANIFEST, "name": f"Game {i}"}, cart_url="coop.cmx"))
        la = self.la
        la.open_add_link()
        la.type_text(self.srv.url("/studio/catalog.json"), paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "catalog" and len(la.catalog_entries) == 6))
        self.assertEqual(la.catalog_view()["title"], "Co-op")
        self.assertEqual(la.games, [])
        self.assertEqual(self.srv.requests("/studio/game-6.cmx.json"), [])
        self.tap("rb")
        self.assertTrue(self.pump(lambda: la.catalog_view()["cards"] and la.catalog_view()["cards"][0]["name"] == "Game 6"))
        self.assertEqual(self.item("catalogNote").property("text"),
                         "Hardware requirements not specified — may run slowly on this console. Pick 6")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        self.assertEqual(self.settle()[1], "Ready to play.")
        gid = la.page
        self.tap("b")
        self.assertEqual((la.screen, la.catalog_index), ("catalog", 6))
        self.assertTrue(self.pump(lambda: la.catalog_view()["cards"] and
                                 la.catalog_view()["cards"][0]["badge"] == "Installed"))

        # Another publisher's listing opens the same installed game.
        studio_id = la.catalog_id
        curator_url = self.srv.url("/picks.json")
        self.srv.put("/picks.json", json.dumps({
            "couchmix_catalog": 1, "name": "Picks",
            "games": [{"manifest": self.srv.url("/studio/game-6.cmx.json")}],
        }).encode())
        la.open_add_link(catalog=True)
        la.type_text(curator_url, paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "catalog" and la.catalog_id != studio_id and la.catalog_entries))
        self.assertEqual(la.catalog_view()["cards"][0]["badge"], "Installed")
        self.tap("a")
        self.assertEqual((la.screen, la.page, len(la.games)), ("game", gid, 1))
        self.tap("b")
        self.tap("b")
        la.choose(("catalog", studio_id))
        self.tap("rb")

        # A refreshed shelf may shrink while we are viewing its last row.
        self.srv.put("/studio/catalog.json", json.dumps({**doc, "games": []}).encode())
        self.tap("down")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.catalog_view()["count"] == 0 and not la.catalog_entries))
        self.assertEqual(la.catalog_view()["status"], "This catalog has no games yet.")
        self.tap("right")
        self.tap("a")
        self.assertEqual(la.dialog_view()["yes"], "Unfollow")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "all" and studio_id not in la.catalogs))
        self.assertEqual(la.game_rec(gid)["state"], "installed")

    def test_installed_cart_metadata_reaches_home_and_search(self):
        name = "Doubles Circuit"
        self.publish_cart("/doubles.cmx", cart(), name=name, players=2)
        gid = self.add_by_pasting("/doubles.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.la.to_home()
        rows = {row["title"]: row["cards"] for row in self.la.home_view()["browse"]["rows"]}
        self.assertIn(name, [card["name"] for card in rows["Couch Co-op"]])
        self.la.start_search()
        self.la.type_text("circuit")
        self.assertIn(("game", gid), [key for key, _ in self.la.entries(self.la.shelf)])
        self.la.search_keys.clear()
        self.la.type_text("racing")
        self.assertNotIn(("game", gid), [key for key, _ in self.la.entries(self.la.shelf)])

    def test_a_carts_cover_reaches_its_tile_and_page(self):
        """The manifest's cover, installed: the store hands it over as
        cover_file, in the summary and the game reply, and both show it."""
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QColor, QImage
        img = QImage(32, 32, QImage.Format.Format_RGB32)
        img.fill(QColor("#e0109a"))
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(img.save(buf, "PNG"))
        buf.close()
        self.srv.put("/art/cover.png", bytes(data))
        self.publish_cart("/covered.cmx", cart(), name="Covered", cover="art/cover.png")
        gid = self.add_by_pasting("/covered.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        la = self.la
        self.assertTrue(self.pump(lambda: (la.page_rec or {}).get("cover_file")), la.page_rec)
        path = la.page_rec["cover_file"]
        self.assertEqual(path, os.path.join(self.sup.dirs["library"], gid, "cover.png"))
        with open(path, "rb") as f:
            self.assertEqual(f.read(), bytes(data))
        uri = pathlib.Path(path).as_uri()
        self.assertEqual(self.backend.views["page"]["cover"]["image"], uri)
        summary = next(g for g in self.sup.client().call("library")["games"] if g["id"] == gid)
        self.assertEqual(summary.get("cover_file"), path, "the library's summary has it too")
        self.assertEqual(la.tile(("game", gid), summary)["cover"]["image"], uri)


class Errors(Base, unittest.TestCase):
    def test_not_found(self):
        self.srv.always("/missing.cmx", {"kind": "status", "code": 404})
        gid = self.add_by_pasting("/missing.cmx")
        tone, text, detail, _ = self.settle()
        self.assertEqual((tone, text), ("bad", lib.ERRORS["not_found"]))
        self.assertIn("404", detail)
        rec = self.la.page_rec
        # Never downloaded, so nothing from the manifest is known.
        self.assertEqual(lib.players_text(rec), lib.NOT_KNOWN)
        self.assertEqual(self.backend.views["pageStatus"]["status"], lib.ERRORS["not_found"])
        self.shot("real-not-found")
        # The fault goes away; A on its tile downloads it again.
        self.srv.clear()
        self.publish_cart("/missing.cmx", cart())
        self.tap("b")
        self.tap("a")
        self.la.open_game(gid)
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_unsupported_cart_format_says_why(self):
        self.add_by_pasting("/newer.cmx")
        self.assertEqual(self.settle()[:2], ("bad", lib.UNPLAYABLE["format_unsupported"]))
        self.shot("real-newer")
        self.la.close_game()
        self.add_by_pasting("/game.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_an_address_that_doesnt_resolve(self):
        """Offline, or a name that doesn't exist: either way a sentence,
        and A on its tile downloads again, whether the store files it as
        failed or not_installed."""
        la = self.la
        la.open_all()
        la.open_add_link()
        la.type_text("nowhere.invalid/game.cmx")
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        tone, text, _, _ = self.settle(timeout=40)
        self.assertEqual(tone, "bad")
        self.assertIn(text, lib.ERRORS.values())

    def test_a_refused_address_stays_on_the_keyboard(self):
        la = self.la
        la.open_add_link()
        la.kb = osk.Keyboard("")
        la.type_text("ftp://example.com/x.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))
        self.assertEqual(self.backend.views["kb"]["note"], lib.ADD_ERRORS["bad_scheme"])

    def test_a_name_that_cant_be_drawn(self):
        self.add_by_pasting("/evil.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.draw()
        self.la.close_game()
        self.draw()

    @unittest.skipUnless(seccomp_works(), "launching needs python3-seccomp in this interpreter")
    def test_a_game_that_keeps_failing_can_be_played_anyway(self):
        la = self.la
        gid = self.add_by_pasting("/game.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("b")  # All games, on it
        set_fake_mode(self.tmp, "trap")
        for i in range(3):  # the supervisor's --max-failures
            n = len(self.logged("state"))
            self.tap("a")
            self.assertTrue(self.pump(lambda: len(self.logged("state")) > n and la.state == "idle"
                                      and sum("crashed" in t for t in la.toasts_said) > i, 15),
                            self.sup.output())
        self.tap("a")
        self.assertTrue(self.pump(lambda: gid in la.blocked), la.toasts_said)
        self.assertTrue(self.said("keeps failing"))
        self.tap("a")  # Game info, which says so
        self.assertEqual((la.screen, la.page_actions()[0]), ("game", ("Play anyway", "play")))
        set_fake_mode(self.tmp, "run")
        self.tap("a")  # Play anyway
        self.assertTrue(self.pump(lambda: la.state == "running", 15), self.sup.output())
        self.assertEqual(la.game, gid)

    def test_concurrent_downloads_and_pause_resume(self):
        la = self.la
        self.srv.always("/big.cmx", {"rate": 256 * 1024})
        big = self.add_by_pasting("/big.cmx")
        self.assertTrue(self.pump(lambda: (la.downloads.get(big) or {}).get("state") == "downloading"))
        la.close_game()
        small = self.add_by_pasting("/game.cmx")
        self.assertTrue(self.pump(lambda: (la.page_rec or {}).get("id") == small
                                  and la.page_rec.get("state") == "installed", 15))
        self.assertEqual((la.downloads.get(big) or {}).get("state"), "downloading")
        self.tap("b")
        # Cancel the big one from its Options: it keeps the part to resume,
        # and Discard download is there for the space.
        self.on_tile(big)
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"][1], "Pause download")
        self.tap("down")
        self.tap("a")
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertTrue(lib.resumable(la.page_rec))
        self.assertEqual([a[0] for a in lib.actions(la.page_rec)][:2], ["Resume download", "Discard download"])
        self.assertTrue(os.listdir(self.sup.dirs["downloads"]))


@unittest.skipUnless(jail_works(), "requires the game sandbox (bwrap, seccomp, an aarch64 machine)")
@unittest.skipUnless(compositor(), "requires a Wayland compositor")
class Play(Base, unittest.TestCase):
    runner = "bwrap"
    sup_args = ("--video-driver", "wayland")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.publish_cart("/savecart.cmx", countcart(), name="Save Cart")

    def counter(self, gid, save_dir=None):
        return countcart_count(save_dir or self.sup.save_path(gid))

    def found(self):
        """The count savecart's last run found in its save as it started
        (its log's init line), 0 for none. A bigger count after a run
        doesn't show it played on: a fresh start can count past the last."""
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        with open(launch["log"], errors="replace") as f:
            log = f.read()
        m = re.search(r"^countcart: from (\d+)$", log, re.M)
        self.assertTrue(m, log)
        return int(m.group(1))

    def play_and_quit(self, gid):
        """A on its tile in All games, then Home and Close game."""
        la = self.la
        self.assertEqual(la.all_items()[la.all_index()][0], ("game", gid))
        seen = len(self.logged("save_seen"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_), "nothing drawn while the game is in front")
        self.assertTrue(self.pump(lambda: len(self.logged("save_seen")) > seen, 10), self.sup.output())
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content", 10), self.sup.output())
        self.assertTrue(self.pump(lambda: self.logged("painted")[-1]["state"] == "paused"))
        self.assertEqual(self.shelf_index(), 0)
        self.assertEqual(self.shelf_cards()[0]["badge"], "Suspended")
        self.shot("real-home")
        self.tap("start")
        self.tap("a")  # Close game
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
        end = self.last_end()
        self.assertEqual((end.get("game"), end.get("reason")), (gid, "quit"), self.sup.output())
        self.assertTrue(self.pump(lambda: lib.has_save(la.game_rec(gid) or {})))
        self.assertEqual(la.screen, "home")
        self.on_tile(gid)

    def test_add_play_delete_readd_and_play_on(self):
        la = self.la
        url = self.srv.url("/savecart.cmx")

        # An empty library: home has All games, and All games has Add a
        # game. Type the URL with the pad, and Start adds it.
        self.assertEqual([k for k, _ in la.row_items()], [("all",)])
        self.tap("a")
        self.assertEqual([k for k, _ in la.all_items()], [("add",)])
        self.tap("a")
        self.choose_game_link()
        self.type_with_pad(url)
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        gid = la.page
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], url)
        self.assertEqual(sub["inputs"], len(plan_url(url)) - 1)  # all but Start
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertEqual(lib.version_text(la.page_rec), DEFAULT_MANIFEST["version"])
        self.assertIsNone(lib.save_fact(la.page_rec))
        self.shot("real-installed")

        # Play, and come back with a save.
        self.tap("b")
        self.play_and_quit(gid)
        self.assertEqual(self.found(), 0)
        first = self.counter(gid)
        self.assertGreater(first, 10)
        self.assertTrue(lib.save_fact(la.game_rec(gid)).startswith("Last written"))

        # Delete, from its Options: it asks, on Cancel (A there keeps it);
        # left and A take the game and its cart, and the save stays.
        n = len(la.toasts_said)
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"], ["Game info", "Delete"])
        self.tap("down")
        self.tap("a")
        self.assertEqual((la.confirm["cmd"], self.backend.views["dialog"]["focus"]), ("remove", "no"))
        self.tap("a")
        self.assertIsNone(la.confirm)
        self.assertIn(gid, [g["id"] for g in la.games], "A on Cancel kept it")
        self.tap("start")
        self.tap("down")
        self.tap("a")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: gid not in [g["id"] for g in la.games]))
        self.assertTrue(self.pump(lambda: any("Its save data is kept" in t for t in la.toasts_said[n:])))
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))
        self.assertTrue(os.path.exists(self.sup.save_path(gid)))
        self.assertEqual(self.counter(gid), first)

        # Added again: the same game, its save back, and it plays on.
        self.add_by_pasting("/savecart.cmx")
        self.assertEqual(la.page, gid)
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertTrue(lib.has_save(la.page_rec))
        self.tap("b")
        self.play_and_quit(gid)
        self.assertEqual(self.found(), first, "it started from its save")
        second = self.counter(gid)
        self.assertGreater(second, first)

        # Clear save data, in Game info (it asks first, on Cancel), moves
        # the save directory aside, whole; the page says so.
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))
        self.tap_to("Clear save data")
        self.tap("a")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_fact(la.page_rec) == "Cleared"))
        self.assertFalse(os.path.exists(self.sup.save_path(gid)))
        saves = os.listdir(os.path.dirname(self.sup.save_path(gid)))
        self.assertIn(gid + ".cleared-1", saves)
        self.assertEqual(self.counter(gid, self.sup.save_path(gid) + ".cleared-1"), second)
        self.shot("real-cleared")

    def test_home_suspends_and_another_game_closes_it(self):
        """Home: home, the suspended game first; A on it resumes. A on
        another game asks to close the suspended one, which quits with its
        save, and starts the other."""
        la = self.la
        self.publish_cart("/probe.cmx", countcart(), name="Probe", exec=["bin/game", "probe"])
        probe = self.add_by_pasting("/probe.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        gid = self.add_by_pasting("/savecart.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("b")
        self.tap("a")  # savecart starts
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.pump(timeout=1.0)
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content", 10))
        self.assertEqual((la.screen, la.row_items()[0][0]), ("home", ("game", gid)))
        self.assertEqual(self.shelf_cards()[0]["badge"], "Suspended")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running", 10), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "runner_resumed"])

        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content", 10))
        self.tap("right")  # probe, the next most recent
        self.assertEqual(la.row_items()[la.row_index()][0], ("game", probe))
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "switch")
        self.tap("a")  # Close and start
        self.assertTrue(self.pump(lambda: la.state == "running" and la.game == probe, 20), self.sup.output())
        end = self.last_end()
        self.assertEqual((end["game"], end["reason"]), (gid, "quit"), self.sup.output())
        self.assertGreater(self.counter(gid), 10, "saved as it quit")
        self.close_game()


if __name__ == "__main__":
    unittest.main()
