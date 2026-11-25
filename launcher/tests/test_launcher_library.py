#!/usr/bin/env python3
"""The launcher against the real supervisor and library: milestone 003's
task 7 flow, with presses injected the way couchmix-input sends them
(driver.py).

Pad presses type a cart's URL on the on-screen keyboard (the presses
osk.plan() works out), the cart (the native savecart) downloads from the
fault server, plays in the real jail, is deleted (milestone 015: the game
and its cart go, the save stays) and added again, and plays on from its
save. Also: what Game info says for a 404, a cart for a newer format, a
static program the console can't run, an address that doesn't resolve,
and a second download while one is going.

Needs the library side (console/library, tests/fault_server.py,
tests/test_library_kit.py) and PySide6. The play parts also need the real
jail (the kit's jail_works(): bwrap able to make its namespaces,
python3-seccomp, the shim, cc with SDL2) and a Wayland compositor for the
games' windows. It skips what it can't run. In the sim, from the repo root:

  docker run --rm --network none --security-opt seccomp=unconfined \\
    --security-opt apparmor=unconfined --security-opt systempaths=unconfined \\
    -e CONSOLE=/repo/console -v "$PWD":/repo -w /repo/launcher m5-sim sh -c \\
    '. ../console/sim/start-labwc.sh && python3 -m unittest -v tests.test_launcher_library'

Docker's seccomp and AppArmor profiles and its masked /proc are off so
bwrap can make a game's jail; start-labwc.sh starts labwc headless. The
launcher stays on Qt's offscreen platform. The jail takes the shim from
COUCHMIX_SHIM if it's set, else console/runner's own build if there is one
(make -C console/runner), else the image's.

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, CONSOLE)

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402

try:
    from fault_server import FaultServer
    from test_library_kit import (BENCHCART, Supervisor, cart, fake_runner, fixture, jail_works, set_fake_mode,
                                  console_cart)
except ImportError:  # the library isn't on this branch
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


def slow_cart(seconds, name):
    """benchcart (console/bench/benchcart) as a cart that spins for seconds
    before it starts SDL, as the bench's starting-screen check makes it."""
    with zipfile.ZipFile(BENCHCART) as z:
        manifest = json.loads(z.read("manifest.json"))
        program = z.read("bin/benchcart")
    manifest.update(name=name, exec=["bin/benchcart", "--slow-start", str(seconds)])
    return cart(manifest=manifest, program=program, program_name="bin/benchcart")


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
@unittest.skipIf(FaultServer is None, "needs the library (console/library, console/tests/test_library_kit.py)")
class Base(Driver):
    runner = None  # the fake runner, unless a class says otherwise
    sup_args = ()  # more of the supervisor's arguments

    @classmethod
    def setUpClass(cls):
        cls.srv = FaultServer().start()
        cls.srv.put("/savecart.cmx", fixture("savecart.cmx"))
        cls.srv.put("/newer.cmx", cart(manifest={"name": "Newer Game", "couchmix": 2, "exec": ["bin/game"]}))
        cls.srv.put("/static.cmx", console_cart("static.cmx"))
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
        # Home requests every catalog on connection. Use the catalogs' offline
        # seeds by pointing their endpoints at missing routes on the fault server.
        env = {
            "COUCHMIX_PORTMASTER_MANIFEST_URL": self.srv.url("/portmaster/ports.json"),
            "COUCHMIX_HOMEBREW_HUB_API_BASE": self.srv.url("/homebrew-hub"),
            "COUCHMIX_TIC80_BASE_URL": self.srv.url("/tic80"),
        }
        self.sup = Supervisor(self.tmp, runner=self.runner or fake_runner(self.tmp), extra=self.sup_args, env=env)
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
    def test_full_catalog_travels_over_the_supervisor_socket_in_bounded_pages(self):
        la = self.la
        self.assertTrue(self.pump(lambda: all(la.catalog_loaded.values())))
        path = "/portmaster/ports.json"
        games = [{"slug": f"test-{i:04}", "title": f"Test {i:04}", "ready_to_run": True,
                  "description": "界" * 240} for i in range(750)]
        self.srv.put(path, json.dumps(games).encode())
        self.srv.always(path, {"content_type": "application/json"})
        frames = []
        on_page = la.on_catalog_page

        def record(msg):
            frames.append((msg["cursor"], msg["next_cursor"], len(json.dumps(msg))))
            on_page(msg)

        la.on_catalog_page = record
        la.fetch_catalog_tab(force=True, catalog="portmaster")
        self.assertTrue(self.pump(lambda: frames and "portmaster" not in la.catalog_pending))
        self.assertTrue(la.sup.up)
        self.assertGreater(len(frames), 1)
        self.assertEqual([cursor for cursor, _, _ in frames], list(range(len(frames))))
        self.assertIsNone(frames[-1][1])
        self.assertLess(max(n for _, _, n in frames), 1024 * 1024)
        self.assertGreater(sum(n for _, _, n in frames), 1024 * 1024)
        self.assertEqual([g["item_id"] for g in la.catalog_games["portmaster"]], [g["slug"] for g in games])

        # A supervisor predating paging ignores the cursor on the first request
        # and sends the entire catalog in one frame.
        la.on_catalog_page = on_page
        send = la.sup.send
        def unpaged(**msg):
            if msg.get("cmd") == "catalog_list":
                msg.pop("cursor", None)
            return send(**msg)
        la.sup.send = unpaged
        la.fetch_catalog_tab(force=True, catalog="portmaster")
        self.assertTrue(self.pump(lambda: "portmaster" not in la.catalog_pending))
        self.assertTrue(la.sup.up)
        self.assertIsNone(la.catalog_error["portmaster"])
        self.assertTrue(la.catalog_loaded["portmaster"])

    def test_installed_cart_metadata_reaches_home_and_genre_search(self):
        name = "Doubles Circuit"
        self.srv.put("/doubles.cmx", cart(manifest={
            "name": name, "couchmix": 1, "runtime": "couchmix-1", "exec": ["bin/game"],
            "players": 2, "genres": ["Arcade"], "tags": ["indie"],
        }))
        gid = self.add_by_pasting("/doubles.cmx")
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.la.to_home()
        rows = {row["title"]: row["cards"] for row in self.la.home_view()["browse"]["rows"]}
        for title in ("Couch Co-op", "Old School Classics", "Indie Gems & Quick Play"):
            self.assertIn(name, [card["name"] for card in rows[title]], title)
        self.la.start_search("Arcade")
        self.assertIn(("game", gid), [key for key, _ in self.la.entries(self.la.shelf)])
        self.la.start_search("Racing")
        self.assertNotIn(("game", gid), [key for key, _ in self.la.entries(self.la.shelf)])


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
        self.srv.put("/missing.cmx", cart())
        self.tap("b")
        self.tap("a")
        self.la.open_game(gid)
        self.assertEqual(self.settle()[1], "Ready to play.")

    def test_refused_carts_say_why(self):
        gid = self.add_by_pasting("/newer.cmx")
        self.assertEqual(self.settle()[:2], ("bad", lib.UNPLAYABLE["format_unsupported"]))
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
        self.assertEqual(self.backend.views["options"]["items"][1], "Pause download")
        self.tap("down")
        self.tap("a")
        la.open_game(big)
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "not_installed", 10))
        self.pump(timeout=0.3)
        self.assertTrue(lib.resumable(la.page_rec))
        self.assertEqual([a[0] for a in lib.actions(la.page_rec)][:2], ["Resume download", "Discard download"])
        self.assertTrue(os.listdir(self.sup.dirs["downloads"]))


@unittest.skipUnless(JAIL, "needs the real jail: bwrap with user namespaces, python3-seccomp, the shim, and cc "
                           "with SDL2 (m5-sim, with Docker's seccomp, AppArmor and masked /proc off)")
@unittest.skipUnless(compositor(), "needs a Wayland compositor for the games (console/sim/start-labwc.sh)")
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
        self.tap("down", 2)
        self.tap("a")
        self.type_with_pad(url)
        self.assertTrue(self.pump(lambda: la.screen == "game"), la.add_error)
        gid = la.page
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], url)
        self.assertEqual(sub["inputs"], len(osk.plan(url)) - 1)  # all but Start
        self.assertEqual(self.settle()[1], "Ready to play.")
        self.assertEqual(lib.version_text(la.page_rec), "1.0.0")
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

    def test_a_restart_from_elsewhere(self):
        """The supervisor's restart, from a tool (the launcher has no Restart
        game since milestone 014): the game saves as it quits, the same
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
        end = self.last_end()
        self.assertEqual((end.get("game"), end.get("reason")), (gid, "quit"), self.sup.output())
        before = self.found()  # the save the first run left, as the second found it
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
        self.srv.put("/probe.cmx", console_cart("probe.cmx"))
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

    def test_a_slow_start(self):
        """A game that takes about 2 s to start: the starting screen from a
        second in, cleared as soon as the game is loaded (the shim's I line,
        at its first present, before that frame's F), with the launcher
        frozen on that clear frame before the game is in front."""
        la = self.la
        self.srv.put("/slow.cmx", slow_cart(2, "Slowpoke"))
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


if __name__ == "__main__":
    unittest.main()
