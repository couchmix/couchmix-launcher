#!/usr/bin/env python3
"""The launcher against the real supervisor and library: MILESTONE_003's
task 7 flow, with a pretend pad in place of the bench's uinput one.

Pad presses type a cart's URL on the on-screen keyboard (the presses
osk.plan() works out), the cart downloads from the fault server, plays in
the real runner, is uninstalled and downloaded again, and plays on from its
save; then it's removed and added again, and the save is back. Also: what
the game page says for a 404, an ABI 3 cart, a cart the runner can't run,
an address that doesn't resolve, and a second download while one is going.

Needs the library side of milestone 003 (spike/library, tests/fault_server.py
and tests/test_library_kit.py) and pygame, and wasmcart-run for the play
parts; it skips what it can't run. Everything is ABI 4: the play parts need
m009-carts' v4 savecart fixture and a v4 runner. In the sim, from spike/:

  docker run --rm --network none -v "$PWD":/spike -w /spike couchmix-sim \\
    python3 tests/test_launcher_library.py

With COUCHMIX_SCREENS=<dir> it saves the screens it renders there.
"""

import os
import shutil
import struct
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "launcher"))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from test_launcher_ui import Driver, cl  # noqa: E402

import library_ui as lib  # noqa: E402

try:
    from fault_server import FaultServer
    from test_library_kit import Supervisor, cart, fake_runner, fixture, set_fake_mode
except ImportError:  # the library isn't on this branch yet
    FaultServer = None

RUNNER = shutil.which("wasmcart-run")
SAVECART_MAGIC = 0x5A5EDA7A


@unittest.skipIf(cl is None, "needs pygame (run it in the sim image)")
@unittest.skipIf(FaultServer is None, "needs the library (spike/library, tests/test_library_kit.py)")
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
        self.tmp = tempfile.mkdtemp(prefix="m3ui-lib-")
        self.sup = Supervisor(self.tmp, runner=self.runner or fake_runner(self.tmp))
        self.sup.start()
        self.sock = self.sup.sock
        self.shots = os.environ.get("COUCHMIX_SCREENS")
        self.launcher()
        self.assertTrue(self.pump(lambda: self.la.has_library), self.sup.output())

    def tearDown(self):
        self.sup.cleanup()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add_by_pasting(self, path):
        """Add a game the quick way (pad typing is tested once)."""
        la = self.la
        la.open_add()
        la.kb = cl.osk.Keyboard("")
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
        la.kb = cl.osk.Keyboard("")
        la.type_text("ftp://example.com/x.wasc", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))

    def test_a_name_pygame_cant_draw(self):
        self.add_by_pasting("/evil.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.la.draw(self.la.surface)
        self.la.close_game()
        self.la.draw(self.la.surface)

    def test_a_game_that_keeps_failing_can_be_played_anyway(self):
        la = self.la
        gid = self.add_by_pasting("/game.wasc")
        self.assertEqual(self.settle()[1], "Ready to play.")
        set_fake_mode(self.tmp, "trap")
        for _ in range(3):  # the supervisor's --max-failures
            n = len(self.logged("state"))
            self.tap_to("Play")
            self.tap("a")
            self.assertTrue(self.pump(lambda: len(self.logged("state")) > n and la.state == "idle"
                                      and la.message and "crashed" in la.message, 15), self.sup.output())
        self.tap_to("Play")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_actions()[0] == ("Play anyway", "play")), la.message)
        self.assertIn("keeps failing", la.message)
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
        self.assertIn("is downloading; download this one when it's done", la.toast[0])
        self.assertEqual(lib.status(la.page_rec)[1], "Not installed. Download it to play.")
        self.tap_to("Download")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.message))
        self.assertTrue(la.message.endswith("is downloading. Wait for it to finish, or cancel it first."),
                        la.message)
        # Cancel the big one from its page: what it got is deleted, and the
        # next Download starts over.
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "downloading"))
        self.tap_to("Cancel download")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertEqual(la.page_actions()[0], ("Download", "download"))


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
        self.assertEqual(la.page_actions()[la.page_index(la.page_actions())][0], "Play")
        seen = len(self.logged("save_seen"))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running", 20), self.sup.output())
        self.assertTrue(self.pump(lambda: len(self.logged("save_seen")) > seen, 10), self.sup.output())
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused", 10), self.sup.output())
        self.shot("real-home")
        self.tap("down")
        self.tap("a")  # Quit to library
        self.assertTrue(self.pump(lambda: la.state == "idle", 15), self.sup.output())
        self.assertTrue(self.pump(lambda: lib.has_save(la.page_rec)))
        self.assertEqual(la.screen, "game")

    def test_add_play_uninstall_reinstall_remove_readd(self):
        la = self.la
        url = self.srv.url("/savecart.wasc")

        # Add a game: the first item in an empty library. Type the URL with
        # the pad, and Start adds it.
        self.assertEqual(la.lib_items()[0][0], ("add",))
        self.tap("a")
        self.type_with_pad(url)
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        gid = la.page
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], url)
        self.assertEqual(sub["inputs"], len(cl.osk.plan(url)) - 1)  # all but Start's release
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
        self.assertIn("Its save data is kept", la.toast[0])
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
        self.tap_to("Remove from library")
        self.tap("a")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "library" and gid not in [g["id"] for g in la.games]))
        self.assertIn("Its save data is kept", la.toast[0])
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


if __name__ == "__main__":
    unittest.main()
