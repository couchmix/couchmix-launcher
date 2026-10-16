#!/usr/bin/env python3
"""The launcher against the real supervisor and library: milestone 003's
task 7 flow, moved over from the stand-in (spike/tests/test_launcher_library.py)
to drive the Qt launcher, with presses injected the way couchmix-input
sends them (driver.py).

Pad presses type a cart's URL on the on-screen keyboard (the presses
osk.plan() works out), the cart downloads from the fault server, plays in
the real runner, is deleted (milestone 015: the game and its cart go, the
save stays) and added again, and plays on from its save. Also: what
Game info says for a 404, a cart for a newer format, a static program the
console can't run, an address that doesn't resolve, and a second download
while one is going.

Needs the spike's library side (spike/library, tests/fault_server.py,
tests/test_library_kit.py), PySide6, and the real runner for the play
parts; it skips what it can't run. In the sim, from the repo root:

  docker run --rm --network none -v "$PWD":/repo -w /repo/launcher m5-sim \\
    python3 -m unittest -v tests.test_launcher_library

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, SPIKE, qt  # noqa: E402

sys.path.insert(0, os.path.join(SPIKE, "tests"))
sys.path.insert(0, SPIKE)

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402

try:
    from fault_server import FaultServer
    from test_library_kit import Supervisor, cart, fake_runner, fixture, set_fake_mode, spike_cart
except ImportError:  # the library isn't on this branch
    FaultServer = None

RUNNER = shutil.which("wasmcart-run")
SAVECART_MAGIC = 0x5A5EDA7A


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
@unittest.skipIf(FaultServer is None, "needs the library (spike/library, spike/tests/test_library_kit.py)")
class Base(Driver):
    runner = None  # the fake runner, unless a class says otherwise

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.srv.put("/savecart.cmx", fixture("savecart.cmx"))
        cls.srv.put("/newer.cmx", cart(manifest={"name": "Newer Game", "couchmix": 2, "exec": ["bin/game"]}))
        cls.srv.put("/static.cmx", spike_cart("static.cmx"))
        cls.srv.put("/game.cmx", cart())
        cls.srv.put("/evil.cmx", cart(manifest={"name": "Evil\u0000Game\ud800", "couchmix": 1,
                                                "exec": ["bin/game"]}))
        cls.srv.put("/big.cmx", cart(files=[("blob.bin", os.urandom(2 << 20))]))

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.srv.clear()
        self.tmp = tempfile.mkdtemp(prefix="m5-lib-")
        self.sup = Supervisor(self.tmp, runner=self.runner or fake_runner(self.tmp))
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
        """Add a game the quick way (pad typing is tested once): from All
        games, and it opens in Game info."""
        la = self.la
        la.open_all()
        la.open_add()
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
        self.assertEqual(lib.network_text(rec), lib.NOT_KNOWN)
        self.assertEqual(self.backend.views["pageStatus"]["status"], lib.ERRORS["not_found"])
        self.shot("real-not-found")
        # The fault goes away; A on its tile downloads it again.
        self.srv.clear()
        self.srv.put("/missing.cmx", cart())
        self.tap("b")
        self.assertEqual(self.la.a_does(("game", gid)), "Download")
        self.tap("a")
        self.la.open_game(gid)
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_refused_carts_say_why(self):
        gid = self.add_by_pasting("/newer.cmx")
        self.assertEqual(self.settle()[:2], ("bad", lib.UNPLAYABLE["format_unsupported"]))
        self.assertEqual(self.la.a_does(("game", gid)), "Game info", "A on it says why, it doesn't start")
        self.shot("real-newer")
        self.la.close_game()
        self.add_by_pasting("/static.cmx")
        self.assertEqual(self.settle()[1], lib.UNPLAYABLE["static_binary"])
        self.la.close_game()
        self.add_by_pasting("/game.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_an_address_that_doesnt_resolve(self):
        """Offline, or a name that doesn't exist: either way a sentence,
        and A on its tile downloads again, whether the store files it as
        failed or not_installed."""
        la = self.la
        la.open_all()
        la.open_add()
        la.type_text("nowhere.invalid/game.cmx")
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        tone, text, _, _ = self.settle(timeout=40)
        self.assertEqual(tone, "bad")
        self.assertIn(text, lib.ERRORS.values())
        self.assertEqual(la.a_does(("game", la.page)), "Download")

    def test_a_refused_address_stays_on_the_keyboard(self):
        la = self.la
        la.open_add()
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

    def test_one_download_at_a_time(self):
        la = self.la
        self.srv.always("/big.cmx", {"rate": 256 * 1024})
        big = self.add_by_pasting("/big.cmx")
        self.assertTrue(self.pump(lambda: (la.downloads.get(big) or {}).get("state") == "downloading"))
        la.close_game()
        self.add_by_pasting("/game.cmx")
        self.assertTrue(self.said("is downloading; download this one when it's done"))
        self.assertEqual(lib.status(la.page_rec)[1], "Not installed. Download it to play.")
        self.tap("b")
        self.tap("a")  # A on it: Download
        self.assertTrue(self.said("is downloading. Wait for it to finish, or cancel it first."))
        # Cancel the big one from its Options: it keeps the part to resume,
        # and Discard download is there for the space.
        self.on_tile(big)
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"][1], "Cancel download")
        self.tap("down")
        self.tap("a")
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertTrue(lib.resumable(la.page_rec))
        self.assertEqual([a[0] for a in lib.actions(la.page_rec)][:2], ["Resume download", "Discard download"])
        self.assertTrue(os.listdir(self.sup.dirs["downloads"]))


@unittest.skipIf(RUNNER is None, "needs wasmcart-run (the couchmix-sim image has it)")
class Play(Base, unittest.TestCase):
    """savecart counts frames in its 8-byte save: magic, then the counter."""
    runner = RUNNER

    def counter(self, gid):
        with open(self.sup.save_path(gid), "rb") as f:
            data = f.read()
        magic, n = struct.unpack("<II", data)
        self.assertEqual(magic, SAVECART_MAGIC)
        return n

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
        self.assertEqual(self.backend.views["home"]["focus"], 0)
        self.assertEqual(self.backend.row_.rows[0]["badge"], "Suspended")
        self.shot("real-home")
        self.tap("start")
        self.tap("a")  # Close game
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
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
        self.type_with_pad(url)
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        gid = la.page
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], url)
        self.assertEqual(sub["inputs"], len(osk.plan(url)) - 1)  # all but Start
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertEqual(lib.version_text(la.page_rec), "1.0.0")
        self.assertEqual(lib.save_text(la.page_rec), "No save data")
        self.shot("real-installed")

        # Play, and come back with a save.
        self.tap("b")
        self.play_and_quit(gid)
        first = self.counter(gid)
        self.assertGreater(first, 10)
        self.assertTrue(lib.save_text(la.game_rec(gid)).startswith("Save data, last written"))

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
        second = self.counter(gid)
        self.assertGreater(second, first)

        # Clear save data, in Game info (it asks first, on Cancel), moves it
        # aside; the page says so.
        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in (la.page_rec or {})))
        self.tap_to("Clear save data")
        self.tap("a")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_text(la.page_rec) == "Cleared"))
        self.assertFalse(os.path.exists(self.sup.save_path(gid)))
        saves = os.listdir(os.path.dirname(self.sup.save_path(gid)))
        self.assertTrue(any(n.startswith(gid + ".sav.cleared-") for n in saves), saves)
        self.shot("real-cleared")

    def test_a_restart_from_elsewhere(self):
        """The supervisor's restart, from a tool (the launcher has no Restart
        game since milestone 014): the runner saves as it quits, the same
        game starts again from that save, and home never shows."""
        la = self.la
        gid = self.add_by_pasting("/savecart.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("b")
        self.tap("a")  # A on it
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.pump(timeout=2.5)
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "content", 10), self.sup.output())
        states = len(self.logged("state"))
        self.assertTrue(self.sup.client().call("restart").get("ok"), self.sup.output())
        self.assertTrue(self.pump(lambda: len([e for e in self.sup.events() if e["kind"] == "launch"]) == 2
                                  and la.state == "running", 20), self.sup.output())
        before = self.counter(gid)  # the save the first run left
        self.assertGreater(before, 10)
        self.assertNotIn("idle", [r["state"] for r in self.logged("state")[states:]])
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.pump(timeout=0.8)
        self.close_game()
        self.assertGreater(self.counter(gid), before, "the second run played on from the save")
        self.assertEqual(la.screen, "home")

    def test_home_suspends_and_another_game_closes_it(self):
        """Home: home, the suspended game first; A on it resumes. A on
        another game asks to close the suspended one, which quits with its
        save, and starts the other."""
        la = self.la
        self.srv.put("/probe.cmx", spike_cart("probe.cmx"))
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
        self.assertEqual(self.backend.row_.rows[0]["badge"], "Suspended")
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
        ends = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual((ends[-1]["game"], ends[-1]["reason"]), (gid, "quit"))
        self.assertGreater(self.counter(gid), 10, "saved as it quit")
        self.close_game()

    @unittest.skip("milestone 021: needs a native cart that takes about 2 s to start; the kit's slow_cart was wasm")
    def test_a_slow_start(self):
        """A game that takes about 2 s to start: the starting screen from a
        second in, cleared as soon as the game is loaded (the I line before
        its first frame), with the launcher frozen on that clear frame
        before the game is in front."""
        from test_library_kit import slow_cart
        la = self.la
        self.srv.put("/slow.cmx", slow_cart(1_000_000_000, title="Slowpoke"))
        self.add_by_pasting("/slow.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("b")
        t = time.monotonic()
        self.tap("a")  # A on it
        self.assertTrue(self.pump(lambda: self.logged("launch_shown"), 10), self.sup.output())
        self.assertGreater(self.logged("launch_shown")[-1]["t"] - t, 1.0)
        self.assertEqual(self.backend.views["launch"]["title"], "Starting Slowpoke...")
        self.shot("real-starting")
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        loaded = self.logged("loaded_seen")[-1]["t"]
        # The supervisor's own times: when the launcher hears "loaded" can be
        # a millisecond past the first frame on a busy machine.
        info = [e for e in self.sup.events() if e["kind"] == "runner_info"][-1]["t"]
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]["t"]
        frozen = self.logged("frozen")[-1]
        self.assertLess(info, first, "loaded comes before the first frame")
        self.assertGreater(frozen["t"], loaded)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.close_game()

    @unittest.skip("milestone 021: every game is offline; a game's network is the next milestone's")
    def test_the_network_question_reaches_the_runner(self):
        """A game that dials a host its manifest grants: its first start
        asks, Not now runs it with the runner refusing the dial, and Allow
        in Game info lets the next run dial. The dial needs no DNS: the
        runner's answer to wc_peer_open is all the cart logs."""
        from test_library_kit import peer_cart
        la = self.la
        self.srv.put("/dial.cmx", peer_cart("ws://peer.test:9/", ["peer.test"], title="Dialer"))
        gid = self.add_by_pasting("/dial.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertTrue(self.pump(lambda: "network" in la.page_rec))  # the full record
        self.assertEqual(lib.network_use_text(la.page_rec), "Asks the first time you play")

        def run(answer=None):
            n = len([e for e in self.sup.events() if e["kind"] == "launch"])
            self.on_tile(gid)
            self.tap("a")
            if answer:
                self.assertEqual(self.backend.views["dialog"]["kind"], "network")
                self.shot("real-network-question")
                self.tap(answer)
            self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
            self.close_game()
            launches = [e for e in self.sup.events() if e["kind"] == "launch"]
            self.assertEqual(len(launches), n + 1)
            with open(launches[-1]["log"]) as f:
                return launches[-1], f.read()

        launch, log = run("b")  # Not now
        self.assertIn("--no-net", launch["cmd"])
        self.assertIn("networking is off for this cart", log)
        self.assertIn("peer open: refused", log)
        self.assertTrue(self.pump(lambda: (la.game_rec(gid) or {}).get("network") == "deny"))
        self.assertEqual(self.sup.record(gid)["network"], "deny")

        la.open_game(gid)
        self.assertTrue(self.pump(lambda: "save" in la.page_rec or "network" in la.page_rec))
        self.tap_to("Allow network")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.sup.record(gid)["network"] == "allow"), self.sup.output())
        la.close_game()
        launch, log = run()  # no question now
        self.assertNotIn("--no-net", launch["cmd"])
        self.assertIn("peer open: ok", log)


if __name__ == "__main__":
    unittest.main()
