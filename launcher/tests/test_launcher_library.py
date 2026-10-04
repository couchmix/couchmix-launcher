#!/usr/bin/env python3
"""The launcher against the real supervisor and library: milestone 003's
task 7 flow, moved over from the stand-in (spike/tests/test_launcher_library.py)
to drive the Qt launcher, with presses injected the way couchmix-input
sends them (driver.py).

Pad presses type a cart's URL on the on-screen keyboard (the presses
osk.plan() works out), the cart downloads from the fault server, plays in
the real runner, is uninstalled and downloaded again, and plays on from its
save; then it's removed and added again, and the save is back. Also: what
the game page says for a 404, an ABI 3 cart, a cart the runner can't run,
an address that doesn't resolve, and a second download while one is going.

Needs the spike's library side (spike/library, tests/fault_server.py,
tests/test_library_kit.py), PySide6, and wasmcart-run for the play parts;
it skips what it can't run. Everything is ABI 4: the play parts need
m009-carts' v4 savecart fixture and a v4 runner. In the sim, from the repo
root:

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
    from test_library_kit import (Supervisor, cart, fake_runner, fixture, peer_cart, set_fake_mode, slow_cart,
                                  spike_cart)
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
        cls.srv.put("/savecart.wasc", fixture("savecart.wasc"))
        cls.srv.put("/v4.wasc", fixture("hello-v4.wasc"))
        cls.srv.put("/v3.wasc", cart(manifest={"name": "Old Game", "abi": 3}))
        cls.srv.put("/yield.wasc", fixture("yieldcart.wasc"))
        cls.srv.put("/game.wasc", cart())
        cls.srv.put("/evil.wasc", cart(manifest={"name": "Evil\u0000Game\ud800", "abi": 4}))
        cls.srv.put("/big.wasc", cart(files=[("blob.bin", os.urandom(2 << 20))]))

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
        """Add a game the quick way (pad typing is tested once)."""
        la = self.la
        la.open_add()
        la.kb = osk.Keyboard("")
        la.type_text(self.srv.url(path), paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        return la.page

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
        self.srv.always("/missing.wasc", {"kind": "status", "code": 404})
        self.add_by_pasting("/missing.wasc")
        tone, text, detail, _ = self.settle()
        self.assertEqual((tone, text), ("bad", lib.ERRORS["not_found"]))
        self.assertIn("404", detail)
        rec = self.la.page_rec
        # Never downloaded, so nothing from the manifest is known.
        self.assertEqual(lib.players_text(rec), lib.NOT_KNOWN)
        self.assertEqual(lib.network_text(rec), lib.NOT_KNOWN)
        self.assertEqual(self.la.page_actions()[0], ("Retry", "download"))
        self.assertEqual(self.backend.views["pageStatus"]["status"], lib.ERRORS["not_found"])
        self.shot("real-not-found")
        # The fault goes away; Retry installs it.
        self.srv.clear()
        self.srv.put("/missing.wasc", cart())
        self.tap("a")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_v3_and_yield_carts_say_why(self):
        self.add_by_pasting("/v3.wasc")
        self.assertEqual(self.settle()[:2], ("bad", lib.UNPLAYABLE["abi_unsupported"]))
        self.assertNotIn("Play", [a[0] for a in self.la.page_actions()])
        self.shot("real-v3")
        self.la.close_game()
        # Needs m009-carts' v4 yieldcart.wasc: the v3 one is refused for its ABI first.
        self.add_by_pasting("/yield.wasc")
        self.assertEqual(self.settle()[1], lib.UNPLAYABLE["wasm_frame_yield"])
        self.la.close_game()
        self.add_by_pasting("/v4.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_an_address_that_doesnt_resolve(self):
        """Offline, or a name that doesn't exist: either way a sentence
        and Retry, whether the store files it as failed or not_installed."""
        la = self.la
        la.open_add()
        la.type_text("nowhere.invalid/game.wasc")
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        tone, text, _, _ = self.settle(timeout=40)
        self.assertEqual(tone, "bad")
        self.assertIn(text, lib.ERRORS.values())
        self.assertEqual(la.page_actions()[0], ("Retry", "download"))

    def test_a_refused_address_stays_on_the_keyboard(self):
        la = self.la
        la.open_add()
        la.kb = osk.Keyboard("")
        la.type_text("ftp://example.com/x.wasc", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))
        self.assertEqual(self.backend.views["kb"]["note"], lib.ADD_ERRORS["bad_scheme"])

    def test_a_name_that_cant_be_drawn(self):
        self.add_by_pasting("/evil.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.draw()
        self.la.close_game()
        self.draw()

    def test_a_game_that_keeps_failing_can_be_played_anyway(self):
        la = self.la
        gid = self.add_by_pasting("/game.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        set_fake_mode(self.tmp, "trap")
        for i in range(3):  # the supervisor's --max-failures
            n = len(self.logged("state"))
            self.tap_to("Play")
            self.tap("a")
            self.assertTrue(self.pump(lambda: len(self.logged("state")) > n and la.state == "idle"
                                      and sum("crashed" in t for t in la.toasts_said) > i, 15),
                            self.sup.output())
        self.tap_to("Play")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_actions()[0] == ("Play anyway", "play")), la.toasts_said)
        self.assertTrue(self.said("keeps failing"))
        set_fake_mode(self.tmp, "run")
        self.tap_to("Play anyway")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running", 15), self.sup.output())
        self.assertEqual(la.game, gid)

    def test_one_download_at_a_time(self):
        la = self.la
        self.srv.always("/big.wasc", {"rate": 256 * 1024})
        big = self.add_by_pasting("/big.wasc")
        self.assertTrue(self.pump(lambda: (la.downloads.get(big) or {}).get("state") == "downloading"))
        la.close_game()
        self.add_by_pasting("/game.wasc")
        self.assertTrue(self.said("is downloading; download this one when it's done"))
        self.assertEqual(lib.status(la.page_rec)[1], "Not installed. Download it to play.")
        self.tap_to("Download")
        self.tap("a")
        self.assertTrue(self.said("is downloading. Wait for it to finish, or cancel it first."))
        # Cancel the big one from its page: it keeps the part to resume.
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "downloading"))
        self.tap_to("Cancel download")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertEqual(la.page_actions()[0], ("Resume download", "download"))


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

    def play_and_quit(self):
        """Play from the game page, then Home, Quit to library."""
        la = self.la
        self.assertEqual(la.page_actions()[la.page_index()][0], "Play")
        seen = len(self.logged("save_seen"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_), "nothing drawn while the game is in front")
        self.assertTrue(self.pump(lambda: len(self.logged("save_seen")) > seen, 10), self.sup.output())
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10), self.sup.output())
        self.assertTrue(self.pump(lambda: self.logged("painted")[-1]["state"] == "paused"))
        self.shot("real-home")
        self.menu_to("Quit to library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
        self.assertTrue(self.pump(lambda: lib.has_save(la.page_rec)))
        self.assertEqual(la.screen, "game")

    def test_add_play_uninstall_reinstall_remove_readd(self):
        la = self.la
        url = self.srv.url("/savecart.wasc")

        # Add a game: the first tile in an empty library. Type the URL with
        # the pad, and Start adds it.
        self.assertEqual(la.lib_items()[la.lib_index()][0], ("add",))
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
        self.play_and_quit()
        first = self.counter(gid)
        self.assertGreater(first, 10)
        self.assertTrue(lib.save_text(la.page_rec).startswith("Save data, last written"))

        # Uninstall (it asks first): the save stays.
        self.tap_to("Uninstall")
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "uninstall")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed"))
        self.assertTrue(self.said("Its save data is kept"))
        self.assertTrue(lib.has_save(la.page_rec))
        self.assertEqual(self.counter(gid), first)
        self.assertFalse(os.path.exists(self.sup.cart_path(gid)))

        # Download it again, and it plays on from the save.
        self.tap_to("Download")
        self.tap("a")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap_to("Play")
        self.play_and_quit()
        second = self.counter(gid)
        self.assertGreater(second, first)

        # Remove it from the library: the save stays, and adding the same
        # address again finds it.
        n = len(la.toasts_said)
        self.tap_to("Remove from library")
        self.tap("a")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "library" and gid not in [g["id"] for g in la.games]))
        self.assertTrue(self.pump(lambda: any("Its save data is kept" in t for t in la.toasts_said[n:])))
        self.assertEqual(self.counter(gid), second)
        self.add_by_pasting("/savecart.wasc")
        self.assertEqual(la.page, gid)
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertTrue(lib.has_save(la.page_rec))

        # Clear save data (it asks first) moves it aside; the page says so.
        self.tap_to("Clear save data")
        self.tap("a")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_text(la.page_rec) == "Cleared"))
        self.assertFalse(os.path.exists(self.sup.save_path(gid)))
        saves = os.listdir(os.path.dirname(self.sup.save_path(gid)))
        self.assertTrue(any(n.startswith(gid + ".sav.cleared-") for n in saves), saves)
        self.shot("real-cleared")

    def test_restart_from_the_home_menu(self):
        """Home, Restart game: the runner saves as it quits, the same game
        starts again from that save, and the library never shows."""
        la = self.la
        gid = self.add_by_pasting("/savecart.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("a")  # Play
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.pump(timeout=2.5)
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10), self.sup.output())
        self.menu_to("Restart game")
        states = len(self.logged("state"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: len([e for e in self.sup.events() if e["kind"] == "launch"]) == 2
                                  and la.state == "running", 20), self.sup.output())
        before = self.counter(gid)  # the save the first run left
        self.assertGreater(before, 10)
        self.assertNotIn("idle", [r["state"] for r in self.logged("state")[states:]])
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.pump(timeout=0.8)
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
        self.menu_to("Quit to library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
        self.assertGreater(self.counter(gid), before, "the second run played on from the save")
        self.assertEqual(la.screen, "game")

    def test_browse_the_library_over_the_paused_game(self):
        """Home, Browse library: the paused game first, Resume from its page;
        then Play on another game quits the paused one (with its save) and
        starts the other."""
        la = self.la
        self.srv.put("/probe.wasc", spike_cart("probe.wasc"))
        probe = self.add_by_pasting("/probe.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        gid = self.add_by_pasting("/savecart.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.tap("a")  # Play savecart
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.pump(timeout=1.0)
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
        self.menu_to("Browse library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.look_ == "content"))
        self.assertEqual(la.lib_items()[0][0], ("game", gid))
        self.assertEqual(self.backend.tiles_.rows[0]["status"], "Paused")
        self.tap("a")  # its page
        self.assertEqual(la.page_actions()[0], ("Resume", "resume"))
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running", 10), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.assertTrue([e for e in self.sup.events() if e["kind"] == "runner_resumed"])

        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
        self.menu_to("Browse library")
        self.tap("a")
        self.tap("right")  # probe, the next most recent
        self.assertEqual(la.lib_items()[la.lib_index()][0], ("game", probe))
        self.tap("a")
        self.tap("a")  # Play
        self.assertEqual(la.confirm["cmd"], "switch")
        self.tap("a")  # Quit and play
        self.assertTrue(self.pump(lambda: la.state == "running" and la.game == probe, 20), self.sup.output())
        ends = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual((ends[-1]["game"], ends[-1]["reason"]), (gid, "quit"))
        self.assertGreater(self.counter(gid), 10, "saved as it quit")
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
        self.menu_to("Quit to library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())

    def test_a_slow_start(self):
        """A cart whose wc_init takes about 2 s: the starting screen from a
        second in, cleared as soon as the runner has loaded the cart (its I
        line), with the launcher frozen on that clear frame before the game
        is in front."""
        la = self.la
        self.srv.put("/slow.wasc", slow_cart(1_000_000_000, title="Slowpoke"))
        self.add_by_pasting("/slow.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        t = time.monotonic()
        self.tap("a")  # Play
        self.assertTrue(self.pump(lambda: self.logged("launch_shown"), 10), self.sup.output())
        self.assertGreater(self.logged("launch_shown")[-1]["t"] - t, 1.0)
        self.assertEqual(self.backend.views["launch"]["title"], "Starting Slowpoke...")
        self.shot("real-starting")
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        loaded = self.logged("loaded_seen")[-1]["t"]
        first = [e for e in self.sup.events() if e["kind"] == "first_frame"][-1]["t"]
        frozen = self.logged("frozen")[-1]
        self.assertLess(loaded, first, "loaded comes before the first frame")
        self.assertGreater(frozen["t"], loaded)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
        self.menu_to("Quit to library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())

    def test_the_network_question_reaches_the_runner(self):
        """A game that dials a host its manifest grants: the first Play
        asks, Not now runs it with the runner refusing the dial, and Allow
        on the page lets the next run dial. The dial needs no DNS: the
        runner's answer to wc_peer_open is all the cart logs."""
        la = self.la
        self.srv.put("/dial.wasc", peer_cart("ws://peer.test:9/", ["peer.test"], title="Dialer"))
        gid = self.add_by_pasting("/dial.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertTrue(self.pump(lambda: "network" in la.page_rec))  # the full record
        self.assertEqual(lib.network_use_text(la.page_rec), "Asks the first time you play")

        def run(answer=None):
            n = len([e for e in self.sup.events() if e["kind"] == "launch"])
            self.tap_to("Play")
            self.tap("a")
            if answer:
                self.assertEqual(self.backend.views["dialog"]["kind"], "network")
                self.shot("real-network-question")
                self.tap(answer)
            self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
            self.tap("home")
            self.assertTrue(self.pump(lambda: la.state == "paused" and la.look() == "menu", 10))
            self.menu_to("Quit to library")
            self.tap("a")
            self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
            launches = [e for e in self.sup.events() if e["kind"] == "launch"]
            self.assertEqual(len(launches), n + 1)
            with open(launches[-1]["log"]) as f:
                return launches[-1], f.read()

        launch, log = run("b")  # Not now
        self.assertIn("--no-net", launch["cmd"])
        self.assertIn("networking is off for this cart", log)
        self.assertIn("peer open: refused", log)
        self.assertTrue(self.pump(lambda: la.page_rec.get("network") == "deny"))
        self.assertEqual(self.sup.record(gid)["network"], "deny")

        self.tap_to("Allow network")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.sup.record(gid)["network"] == "allow"), self.sup.output())
        launch, log = run()  # no question now
        self.assertNotIn("--no-net", launch["cmd"])
        self.assertIn("peer open: ok", log)


if __name__ == "__main__":
    unittest.main()
