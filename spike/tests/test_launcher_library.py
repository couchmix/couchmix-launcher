#!/usr/bin/env python3
"""The launcher against the real supervisor and library: MILESTONE_003's
task 7 flow, with a pretend pad in place of the bench's uinput one.

Pad presses type a cart's URL on the on-screen keyboard (the presses
osk.plan() works out), the cart (the native savecart) downloads from the
fault server, plays in the real jail, is uninstalled and downloaded again,
and plays on from its save; then it's removed and added again, and the
save is back. Also: what the game page says for a 404, a cart for a newer
format, a static program the console can't run, an address that doesn't
resolve, and a second download while one is going.

Needs the library side of milestone 003 (spike/library, tests/fault_server.py
and tests/test_library_kit.py) and pygame. The play parts also need the
real jail (the kit's jail_works(): bwrap able to make its namespaces,
python3-seccomp, the shim, cc with SDL2) and a Wayland compositor for the
games' windows. It skips what it can't run. In the sim, from spike/:

  docker run --rm --network none --security-opt seccomp=unconfined \\
    --security-opt apparmor=unconfined --security-opt systempaths=unconfined \\
    -v "$PWD":/spike -w /spike couchmix-sim sh -c \\
    '. sim/start-labwc.sh && python3 tests/test_launcher_library.py'

Docker's seccomp and AppArmor profiles and its masked /proc are off so
bwrap can make a game's jail; start-labwc.sh starts labwc headless. The
launcher stays on SDL's dummy driver whatever start-labwc.sh exports. The
jail takes the shim from COUCHMIX_SHIM if it's set, else runner/'s own
build if there is one (make -C runner), else the image's.

With COUCHMIX_SCREENS=<dir> it saves the screens it renders there.
"""

import os
import re
import shutil
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "launcher"))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

# The launcher headless, though start-labwc.sh exports Wayland for the
# games: the supervisor gives them their driver itself (--video-driver).
os.environ["SDL_VIDEODRIVER"] = "dummy"

from test_launcher_ui import Driver, cl  # noqa: E402

import library_ui as lib  # noqa: E402

try:
    from fault_server import FaultServer
    from test_library_kit import Supervisor, cart, fake_runner, fixture, jail_works, set_fake_mode, spike_cart
except ImportError:  # the library isn't on this branch yet
    FaultServer = None

JAIL = FaultServer is not None and jail_works()
SAVECART_MAGIC = 0x5A5EDA7A


def compositor():
    """The Wayland compositor's socket (start-labwc.sh's labwc), or None."""
    d = os.environ.get("WAYLAND_DISPLAY")
    if not d:
        return None
    p = d if d.startswith("/") else os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), d)
    return p if os.path.exists(p) else None


@unittest.skipIf(cl is None, "needs pygame (run it in the sim image)")
@unittest.skipIf(FaultServer is None, "needs the library (spike/library, tests/test_library_kit.py)")
class Base(Driver):
    runner = None  # the fake runner, unless a class says otherwise
    sup_args = ()  # more of the supervisor's arguments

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
        self.tmp = tempfile.mkdtemp(prefix="m3ui-lib-")
        self.sup = Supervisor(self.tmp, runner=self.runner or fake_runner(self.tmp), extra=self.sup_args)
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
        self.srv.always("/missing.cmx", {"kind": "status", "code": 404})
        self.add_by_pasting("/missing.cmx")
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
        self.srv.put("/missing.cmx", cart())
        self.tap("a")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_refused_carts_say_why(self):
        self.add_by_pasting("/newer.cmx")
        self.assertEqual(self.settle()[:2], ("bad", lib.UNPLAYABLE["format_unsupported"]))
        self.assertNotIn("Play", [a[0] for a in self.la.page_actions()])
        self.shot("real-newer")
        self.la.close_game()
        self.add_by_pasting("/static.cmx")
        self.assertEqual(self.settle()[1], lib.UNPLAYABLE["static_binary"])
        self.assertNotIn("Play", [a[0] for a in self.la.page_actions()])
        self.la.close_game()
        self.add_by_pasting("/game.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_an_address_that_doesnt_resolve(self):
        """Offline, or a name that doesn't exist: either way a sentence
        and Retry, whether the store files it as failed or not_installed."""
        la = self.la
        la.open_add()
        la.type_text("nowhere.invalid/game.cmx")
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
        la.type_text("ftp://example.com/x.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))

    def test_a_name_pygame_cant_draw(self):
        self.add_by_pasting("/evil.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.la.draw(self.la.surface)
        self.la.close_game()
        self.la.draw(self.la.surface)

    def test_a_game_that_keeps_failing_can_be_played_anyway(self):
        la = self.la
        gid = self.add_by_pasting("/game.cmx")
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
        self.srv.always("/big.cmx", {"rate": 256 * 1024})
        big = self.add_by_pasting("/big.cmx")
        self.assertTrue(self.pump(lambda: (la.downloads.get(big) or {}).get("state") == "downloading"))
        la.close_game()
        self.add_by_pasting("/game.cmx")
        self.assertIn("is downloading; download this one when it's done", la.toast[0])
        self.assertEqual(lib.status(la.page_rec)[1], "Not installed. Download it to play.")
        self.tap_to("Download")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.message))
        self.assertTrue(la.message.endswith("is downloading. Wait for it to finish, or cancel it first."),
                        la.message)
        # Cancel the big one from its page: it keeps the part to resume.
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "downloading"))
        self.tap_to("Cancel download")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertEqual(la.page_actions()[0], ("Resume download", "download"))


@unittest.skipUnless(JAIL, "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, and cc "
                           "with SDL2 (the sim, with Docker's seccomp, AppArmor and masked /proc off)")
@unittest.skipUnless(compositor(), "needs a Wayland compositor for the games (sim/start-labwc.sh)")
class Play(Base, unittest.TestCase):
    """The real bwrap and the shim. savecart counts the frames it presents
    in savecart.sav in its save directory (its HOME): 8 bytes, the magic
    then the count."""
    runner = "bwrap"
    # Games on Wayland, as on the console, not the kit's offscreen driver:
    # there SDL_Quit in a GL game can wait on llvmpipe's threads, which
    # spin (SDL 2.32.4, Mesa 26.2, the sim, 2026-10-16), and the quit ends
    # in quit_timeout, after its save. Outside the jail savecart did that
    # 10 times in 10; through the jail, in some quits and not others.
    sup_args = ("--video-driver", "wayland")

    def counter(self, gid, save_dir=None):
        """The count in savecart's save: in the game's save directory, or
        in save_dir (one Clear save moved aside)."""
        with open(os.path.join(save_dir or self.sup.save_path(gid), "savecart.sav"), "rb") as f:
            data = f.read()
        magic, n = struct.unpack("<II", data)
        self.assertEqual(magic, SAVECART_MAGIC)
        return n

    def found(self):
        """The count savecart's last run found in its save as it started
        (its log's init line), 0 for none. A bigger count after a run
        doesn't show it played on: a fresh start can count past the last."""
        launch = [e for e in self.sup.events() if e["kind"] == "launch"][-1]
        with open(launch["log"], errors="replace") as f:
            log = f.read()
        m = re.search(r"^savecart: init, count=(\d+)$", log, re.M)
        self.assertTrue(m, log)
        return int(m.group(1))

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
        # It quit, with its save: not killed at the quit grace.
        ends = [e for e in self.sup.events() if e["kind"] == "terminated"]
        self.assertEqual(ends[-1]["reason"], "quit", self.sup.output())
        self.assertTrue(self.pump(lambda: lib.has_save(la.page_rec)))
        self.assertEqual(la.screen, "game")

    def test_add_play_uninstall_reinstall_remove_readd(self):
        la = self.la
        url = self.srv.url("/savecart.cmx")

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
        self.assertEqual(self.found(), 0)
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
        self.assertEqual(self.found(), first, "it started from its save")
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
        self.add_by_pasting("/savecart.cmx")
        self.assertEqual(la.page, gid)
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertTrue(lib.has_save(la.page_rec))

        # Clear save data (it asks first) moves the save directory aside,
        # whole; the page says so.
        self.tap_to("Clear save data")
        self.tap("a")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_text(la.page_rec) == "Cleared"))
        self.assertFalse(os.path.exists(self.sup.save_path(gid)))
        saves = os.listdir(os.path.dirname(self.sup.save_path(gid)))
        self.assertIn(gid + ".cleared-1", saves)
        self.assertEqual(self.counter(gid, self.sup.save_path(gid) + ".cleared-1"), second)
        self.shot("real-cleared")


if __name__ == "__main__":
    unittest.main()
