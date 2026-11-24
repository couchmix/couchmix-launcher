#!/usr/bin/env python3
"""The launcher itself, headless: the backend and its QML in an offscreen
window, driven with pad presses and keys against the fake library
supervisor (console/tests/fake_library_supervisor.py): the screens, the
clear frame before a launch, the gate behind a game, toasts, and QML
that never warns.

Needs PySide6: in the sim, from the repo root,

  docker run --rm -v "$PWD":/repo -w /repo/launcher m5-sim python3 -m unittest -v tests.test_launcher_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import gc
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import driver  # noqa: E402
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))

if qt:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from couchmix_launcher import console
    from couchmix_launcher import library_ui as lib


def bt_call(path, **msg):
    """One command to couchmix-bt, and its reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall((json.dumps(msg) + "\n").encode())
        f = s.makefile("rb")
        while True:
            reply = json.loads(f.readline())
            if reply.get("reply_to") == msg["cmd"]:
                return reply


class StubLegacy:
    """A milestone 001/002 supervisor: list and status, nothing else."""

    def __init__(self, path):
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            conn, _ = self.srv.accept()
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        buf = b""
        while True:
            data = conn.recv(65536)
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                cmd = json.loads(line).get("cmd")
                if cmd == "list":
                    r = {"ok": True, "carts": ["hang.cmx", "probe.cmx"]}
                elif cmd == "status":
                    r = {"ok": True, "state": "idle", "slots": {}}
                else:
                    r = {"ok": False, "error": f"unknown command {cmd!r}"}
                r["reply_to"] = cmd
                conn.sendall((json.dumps(r) + "\n").encode())


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class Headless(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m5ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def start_fake(self, play_seconds=0.6, seed="demo", carts=None):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, carts=carts, seed=seed, play_seconds=play_seconds,
                                     launch_seconds=0.5)
        self.fake = fls.Fake(args)
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)

    def fake_call(self, msg):
        """Send the fake supervisor a command on a connection of our own."""
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()

    def ready(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        return la

    def test_generated_cover_stays_inside_the_rounded_corners(self):
        carts = os.path.join(self.tmp, "carts")
        os.mkdir(carts)
        # This cart's generated motif has a rectangular clip at the top right.
        open(os.path.join(carts, "base-profile.cmx"), "w").close()
        self.start_fake(seed="empty", carts=carts)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.carts and la.look() == "content"))
        row = self.item("homeRow")
        tile = next(item for item in row.parentItem().childItems() if item.property("name") == "Base Profile")
        self.view.rootObject().setProperty("focusPulseAmount", 0.0)
        for width, height in ((1920, 1080), (1280, 720)):
            with self.subTest(width=width):
                self.view.resize(width, height)
                tile.setOpacity(1)
                self.pump(timeout=0.4)
                shown = self.draw()
                left, top, right, bottom = map(round, self.box(tile))
                tile.setOpacity(0)
                background = self.draw()
                # Include the outermost row and column; a fractional canvas
                # side used to leave a one-pixel square around the curve.
                for x in (*range(left - 1, left + 4), *range(right - 4, right + 1)):
                    for y in (*range(top - 1, top + 4), *range(bottom - 4, bottom + 1)):
                        self.assertEqual(shown.pixel(x, y), background.pixel(x, y), (x, y))
                self.assertNotEqual(shown.pixel(right - 30, top + 30), background.pixel(right - 30, top + 30))

    def test_held_game_pulses_while_its_neighbor_stays_still(self):
        self.ready()
        self.draw()
        tiles = sorted((t for t in self.item("homeRow").parentItem().childItems()
                        if t.objectName() == "homeTile"), key=lambda t: t.property("index"))

        def width(tile):
            left, _, right, _ = self.box(tile)
            return right - left

        # Observe two crests and the trough between them without another press.
        neighbor = width(tiles[1])
        for reached in (lambda: width(tiles[0]) > 540, lambda: width(tiles[0]) < 523,
                        lambda: width(tiles[0]) > 540):
            self.assertTrue(self.pump(reached, timeout=3))
            self.assertAlmostEqual(width(tiles[1]), neighbor)
            left, _, right, _ = self.box(tiles[0])
            self.assertAlmostEqual((left + right) / 2, tiles[0].x() + tiles[0].width() / 2, delta=0.01)
        self.tap("right")
        self.assertTrue(self.pump(lambda: width(tiles[1]) > 540, timeout=3))
        self.assertAlmostEqual(width(tiles[0]), neighbor)

    def test_add_a_game_with_the_pad_then_play_and_remove_it(self):
        la = self.ready()
        self.assertEqual(la.row_items()[0][1]["name"], "Probe")  # played most recently
        self.assertEqual(la.row_items()[-1][0], ("all",))
        self.shot("home")

        # Add a game is the last of All games, the last tile on home.
        self.tap("right", len(la.row_items()) - 1)
        self.tap("a")
        self.assertEqual(la.screen, "all")
        self.shot("all-games")
        items = la.all_items()
        self.assertEqual(items[-1][0], ("add",))
        self.tap("down")
        self.tap("right", len(items) - 1 - console.COLS)
        self.assertEqual(la.all_items()[la.all_index()][0], ("add",))
        self.tap("a")
        self.assertEqual(la.screen, "add")
        self.assertEqual(la.kb.text, "https://")
        self.tap("down", 4)  # the shortcut row
        self.tap("a")
        self.assertEqual(la.kb.text, "https://github.com/")
        # The real keyboard and the pad together: type, then fix it up.
        for ch in "me/demo/releases/download/v1/demo.cmxx":
            self.key(0, ch)
        self.assertEqual(la.kb_view()["row"], -1, "typing moves focus to the field")
        self.tap("x")  # backspace
        self.tap("lb", 8)  # to just before "demo.cmx"
        self.tap("y")  # shift
        self.tap("down")  # back onto the grid, top row
        self.tap("down")  # q row
        self.tap("right", 2)  # e
        self.tap("a")
        self.assertEqual(la.kb.text, "https://github.com/me/demo/releases/download/v1/Edemo.cmx")
        self.shot("add-shift")
        self.tap("x")
        self.tap("y")
        self.assertFalse(la.kb.shift)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        gid = la.page
        self.assertEqual(self.logged("add_reply")[-1]["id"], gid)
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], "https://github.com/me/demo/releases/download/v1/demo.cmx")
        self.assertGreater(sub["inputs"], 10)
        self.assertGreater(sub["typed"], 10)

        # Game info shows the download's progress, then installed.
        self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("state") == "downloading"))
        self.shot("game-downloading")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        seen = [r["state"] for r in self.logged("download_seen") if r["id"] == gid]
        self.assertEqual((seen[0], seen[-1]), ("connecting", "installed"))
        self.shot("game-installed")

        # B: back to All games, on it. A: the window clears, then the
        # launch goes; the fake runs it briefly and it comes back with a save.
        self.tap("b")
        self.assertEqual((la.screen, la.all_items()[la.all_index()][0]), ("all", ("game", gid)))
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertIn(self.logged("launch_sent")[-1]["via"], ("frame", "timer"))
        self.assertTrue(self.pump(lambda: la.state == "idle" and lib.has_save(la.game_rec(gid) or {}), timeout=5))
        self.assertEqual(la.screen, "all", "back where it started from")
        self.assertEqual(self.logged("play_press")[-1]["id"], gid)
        self.assertEqual(self.logged("save_seen")[-1]["id"], gid)
        self.assertTrue(self.pump(lambda: self.logged("painted") and self.logged("painted")[-1]["state"] == "idle"))

        # Game info, from its Options: Clear save data asks first; B keeps it.
        self.tap("start")
        self.tap("a")  # Game info
        self.assertTrue(self.pump(lambda: lib.has_save(la.page_rec or {})))
        self.tap_to("Clear save data")
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "clear_save")
        self.shot("confirm-clear")
        self.tap("b")
        self.assertIsNone(la.confirm)
        self.assertEqual(la.screen, "game")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["focus"], "no", "on Cancel: it can't be taken back")
        self.tap("a")
        self.assertIsNone(la.confirm, "A on Cancel")
        self.tap("a")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_fact(la.page_rec) == "Cleared"))
        self.assertNotIn("Clear save data", [a[0] for a in la.page_actions()])

        # Delete, from its Options: back in All games without it.
        self.tap("b")
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"], ["Game info", "Delete"])
        self.tap("down")
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "remove")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "all" and gid not in [g["id"] for g in la.games]))
        self.assertTrue(self.logged("remove_press"))

    def test_failed_download_explains_and_retries(self):
        la = self.ready()
        la.open_all()
        la.open_add()
        la.type_text("x.example/fail-offline/g.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game" and la.page_rec.get("state") == "failed"))
        self.assertEqual(self.backend.views["pageStatus"]["status"], lib.ERRORS["offline"])
        self.assertEqual(self.logged("error_shown")[-1]["error"], "offline")
        self.shot("game-failed")
        gid = la.page
        self.tap("b")
        tile = next(t for t in self.backend.all_.rows if t["key"] == f"game:{gid}")
        self.assertEqual((tile["badge"], tile["tone"]), ("Download failed", "coral"))
        self.tap("a")  # A on a failed download: again
        self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("state") == "connecting"))

    def test_refused_url_stays_on_the_keyboard(self):
        la = self.ready()
        la.open_all()
        la.open_add()
        la.type_text("ftp://example.com/x.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))
        self.shot("add-refused")
        la.kb = driver.osk.Keyboard()
        self.tap("start")  # nothing typed yet
        self.assertEqual(la.add_error, "Type the game's address first.")
        self.tap("b")
        self.assertEqual(la.screen, "all")
        self.assertEqual(la.all_key, ("add",), "focus comes back to Add a game")

    def test_ctrl_v_pastes(self):
        la = self.ready()
        la.open_add()
        QGuiApplication.clipboard().setText("https://x.example/pasted.cmx\n")
        self.key(Qt.Key_V, "v", Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(la.kb.text, "https://x.example/pasted.cmx")
        self.assertEqual(self.logged("paste")[-1]["chars"], len("https://x.example/pasted.cmx"))
        self.key(Qt.Key_Home)
        self.assertEqual(la.kb.cursor, 0)

    def test_a_held_key_repeats_only_where_a_pad_would(self):
        """A held key that repeats on a pad (the arrows) repeats; one that
        doesn't (Enter, Options) doesn't: a held Enter must not press Delete
        in the confirm its first press opened, nor a held Options close the
        menu it opened."""
        la = self.ready()
        self.key(Qt.Key_F3)  # Options
        self.assertEqual(self.backend.views["options"]["items"], ["Game info", "Delete"])
        self.key(Qt.Key_F3, repeat=True)
        self.assertIsNotNone(la.opts, "the held key didn't close it again")
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Down, repeat=True)
        self.assertEqual(self.backend.views["options"]["focus"], 1)
        self.key(Qt.Key_Return)
        self.assertEqual(la.confirm["cmd"], "remove")
        self.key(Qt.Key_Left)  # onto Delete
        for _ in range(5):
            self.key(Qt.Key_Return, repeat=True)
        self.assertIsNotNone(la.confirm, "the held Enter didn't answer the question")
        self.assertEqual(self.logged("remove_press"), [])
        self.key(Qt.Key_Escape)
        self.assertIsNone(la.confirm)

    def test_duplicate_opens_the_existing_game(self):
        la = self.ready()
        probe = next(g for g in la.games if g["name"] == "Probe")
        la.open_add()
        la.type_text(probe["url"], paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        self.assertEqual(la.page, probe["id"])
        self.assertIn("already in your library", la.toasts_said[-1])

    def test_pad_home_is_left_to_couchmix_input(self):
        """couchmix-input pauses the game itself; the launcher sending home
        too would get an error back."""
        la = self.ready()
        sent = []
        orig = la.sup.send
        la.sup.send = lambda **m: sent.append(m["cmd"]) or orig(**m)
        la.state = "running"
        self.input({"event": "press", "action": "home", "slot": 0, "key": "test-pad", "sent": "home"})
        self.assertNotIn("home", sent)
        self.assertEqual(self.logged("home_press")[-1]["sent"], "home")
        # F1 on a real keyboard isn't a pad: the launcher sends it.
        self.key(Qt.Key_F1)
        self.assertEqual(sent, ["home"])
        la.state = "idle"

    def test_home_over_a_game_and_nothing_drawn_behind_it(self):
        """Home suspends the game: home, its tile first, focused and marked
        Suspended. A on it resumes; its Options' Close game quits it."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("right")
        self.tap("a")  # Hello GL starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertTrue(self.backend.gate.closed)
        swaps = self.backend.frames.count
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frames while the game is in front")
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.logged("painted")
                                  and self.logged("painted")[-1]["state"] == "paused"))
        self.assertEqual((self.backend.look_, la.screen), ("content", "home"))
        tile = self.backend.row_.rows[0]
        self.assertEqual((tile["name"], tile["badge"]), ("Hello GL", "Suspended"))
        self.assertEqual(self.backend.views["home"], {
            "focus": 0, "bar": "", "ring": True, "backdrop": "hello-gl.jpg",
        })
        self.assertEqual(self.backend.views["hints"], [["≡", "Options"], ["A", "Resume"]])
        self.shot("home-suspended")
        self.tap("right")
        self.assertEqual(self.backend.views["home"]["focus"], 1)
        self.tap("left")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.tap("start")
        self.assertEqual(self.backend.views["options"]["items"][0], "Close game")
        self.shot("options-suspended")
        self.tap("a")  # Close game
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.assertEqual(self.backend.row_.rows[la.row_index()]["badge"], "")
        self.assertEqual(self.logged("hidden_frame"), [])

    def test_a_restart_from_elsewhere_draws_nothing(self):
        """The supervisor's restart, from a tool (the launcher has no Restart
        game since milestone 014): the same game again, with nothing of home
        drawn in between, and frozen behind it after a clear frame."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        states, painted = len(self.logged("state")), len(self.logged("painted"))
        self.fake_call({"cmd": "restart"})
        self.assertTrue(self.pump(lambda: len(self.fake.launches) == 2 and la.state == "running"
                                  and self.backend.frozen_ and self.backend.gate.closed))
        self.assertEqual(self.fake.launches[0][0], self.fake.launches[1][0])
        self.assertNotIn("idle", [r["state"] for r in self.logged("state")[states:]])
        self.assertEqual(self.logged("painted")[painted:], [], "nothing drawn but the clear frame")
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(self.logged("hidden_frame"), [])
        self.assertEqual(la.toasts_said, [])
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.assertEqual(self.backend.views["home"]["focus"], 0)
        self.fake_call({"cmd": "force_quit"})

    def test_another_game_over_a_suspended_one(self):
        """A on another game while one is suspended asks to close it first,
        then starts the other."""
        la = self.ready()
        hello = next(g["id"] for g in la.games if g["name"] == "Hello GL")
        probe = next(g["id"] for g in la.games if g["name"] == "Probe")
        self.assertNotEqual(la.row_items()[0][0], ("game", hello))
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": hello})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"
                                  and not self.backend.frozen_))
        self.assertEqual(la.row_items()[0][0], ("game", hello))
        self.assertEqual(la.row_items()[1][0], ("game", probe))
        self.tap("right")
        self.tap("a")
        self.assertEqual(self.backend.views["dialog"]["title"], "Close Hello GL and start Probe?")
        self.shot("close-and-start")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running" and len(self.fake.launches) == 2))
        self.assertEqual([x[0] for x in self.fake.launches], [hello, probe])
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.fake_call({"cmd": "force_quit"})

    def test_a_slow_start_shows_the_starting_screen(self):
        """A game that takes more than a second: its cover, "Starting
        Probe..." and a sweeping bar, until the game's first frame. The
        supervisor holds the game's window below ours until we've drawn a
        clear frame and said "cleared"."""
        self.start_fake(play_seconds=30)
        self.fake.args.launch_seconds = 1.8
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        t = time.monotonic()
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "launching" and self.backend.frozen_))
        self.assertTrue(self.pump(lambda: la.raise_held))
        self.assertEqual(self.logged("launch_shown"), [])
        self.assertTrue(self.pump(lambda: self.logged("launch_shown")))
        self.assertGreater(self.logged("launch_shown")[-1]["t"] - t, 1.0)
        self.assertEqual(self.backend.look_, "launching")
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.pump(lambda: self.backend.gate.still),
                        "exposes held once it's out: the game's window maps below ours")
        self.assertEqual(self.item("launchTitle").property("text"), "Starting Probe...")
        self.assertTrue(self.item("launchCover").isVisible())
        self.assertIn("progress", self.backend.anims)
        self.shot("starting")
        # "loaded", a moment before the first frame, leaves it up (held);
        # the first frame clears it, it freezes on that, then "cleared".
        self.assertTrue(self.pump(lambda: self.logged("cleared_sent")))
        loaded = self.logged("loaded_seen")[-1]
        running = next(r for r in self.logged("state") if r["state"] == "running")
        shown = self.logged("launch_shown")[-1]
        frozen = [r for r in self.logged("frozen") if r["t"] > shown["t"]]
        self.assertEqual(len(frozen), 1)
        self.assertEqual((self.backend.look_, frozen[0]["state"]), ("clear", "running"))
        self.assertGreater(frozen[0]["t"], running["t"])
        self.assertGreater(running["t"], loaded["t"])
        self.assertGreaterEqual(self.logged("cleared_sent")[-1]["t"], frozen[0]["t"])
        self.assertTrue(self.pump(lambda: self.fake.raises))
        self.assertEqual(self.fake.raises, ["cleared"])
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertNotIn("progress", self.backend.anims)
        swaps = self.backend.frames.count
        self.pump(timeout=0.3)
        self.assertEqual(self.backend.frames.count, swaps)
        self.assertEqual(self.logged("hidden_frame"), [])
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.fake_call({"cmd": "force_quit"})

    def test_a_fast_start_is_raised_when_cleared(self):
        """The usual launch: the window clears and freezes before the game's
        first frame, so "cleared" goes the moment the game runs, and the
        supervisor raises it then. Swaps are timed from the launch until
        the freeze."""
        from couchmix_launcher.backend import FREEZE_FALLBACK_MS
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.assertFalse(self.backend.watching)
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "launching" and la.raise_held))
        self.assertTrue(self.backend.watching or self.backend.frozen_)
        self.assertTrue(self.pump(lambda: self.backend.frozen_))
        self.assertEqual(self.backend.freeze_timer.interval(), FREEZE_FALLBACK_MS)
        self.assertFalse(self.backend.watching)
        self.assertTrue(self.pump(lambda: self.logged("cleared_sent")))
        running = next(r for r in self.logged("state") if r["state"] == "running")
        self.assertGreaterEqual(self.logged("cleared_sent")[-1]["t"], running["t"])
        self.assertLess(self.logged("frozen")[-1]["t"], running["t"])
        self.assertTrue(self.pump(lambda: self.fake.raises))
        self.assertEqual(self.fake.raises, ["cleared"])
        self.assertEqual(self.logged("launch_shown"), [])
        self.assertEqual(self.logged("slow_swap"), [])
        self.fake_call({"cmd": "force_quit"})

    def test_no_cleared_for_a_freeze_without_a_clear_frame(self):
        """Held below us, the game waits for a clear frame: the fallback
        waits past the supervisor's own timeout, and a freeze on it says
        nothing, so the game isn't raised early over a stale screen."""
        from couchmix_launcher.backend import FREEZE_HELD_FALLBACK_MS
        self.start_fake(play_seconds=30)
        self.fake.args.launch_seconds = 3
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        gid = la.games[0]["id"]
        self.fake_call({"cmd": "launch", "game": gid})
        self.assertTrue(self.pump(lambda: self.logged("launch_shown") and la.raise_held))
        # The game's first frame, as the supervisor would say it, and no
        # clear frame drawn yet.
        self.sup_msg({"event": "state", "state": "running", "game": gid, "cart": None})
        self.assertEqual(self.backend.look_, "clear")
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.backend.freeze_timer.isActive())
        self.assertEqual(self.backend.freeze_timer.interval(), FREEZE_HELD_FALLBACK_MS)
        self.backend.freeze_anyway()
        self.assertTrue(self.backend.frozen_)
        self.assertTrue(self.logged("freeze_without_clear_frame")[-1]["held"])
        self.pump(timeout=0.3)
        self.assertEqual(self.logged("cleared_sent"), [])
        self.fake_call({"cmd": "force_quit"})

    def test_a_launch_by_someone_else_freezes_after_a_clear_frame(self):
        """A game started from outside the launcher (the bench, a tool): the
        library was on screen, so a clear frame goes out before the gate
        closes, or a later Home would raise the library over the game. A
        fast start shows no starting screen."""
        la = self.ready()
        self.assertTrue(self.pump(lambda: self.logged("first_content")))
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and la.state == "launching"))
        self.assertEqual(self.backend.look_, "clear")
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertTrue(self.backend.frozen_)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(self.logged("launch_shown"), [])
        swaps = self.backend.frames.count
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frames once frozen")
        self.fake_call({"cmd": "force_quit"})

    def test_an_expose_while_resuming_is_held(self):
        """The game is in front before the supervisor says it's running, and
        losing focus to it brings an expose: drawn, its frame would wait on
        a frame callback the covered window never gets, with the GUI thread
        blocked. Held instead, and given back if the Resume is refused."""
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QExposeEvent, QRegion
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("a")  # Probe starts
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        gate = self.backend.gate
        send = la.sup.send
        la.sup.send = lambda **m: True  # the supervisor hasn't answered yet
        self.tap("a")  # Resume
        self.assertTrue(la.resume_pending and gate.still and not gate.closed)
        self.pump(timeout=0.3)  # the clear frame is drawn
        self.assertEqual(self.backend.look_, "clear")
        QGuiApplication.sendEvent(self.view, QExposeEvent(QRegion(0, 0, 1920, 1080)))
        self.assertEqual(gate.held, {QEvent.Type.Expose})
        la.sup.send = send
        self.sup_msg({"reply_to": "resume", "ok": False, "error": "no paused game (state paused)"})
        self.assertTrue(self.pump(lambda: self.backend.look_ == "content"))
        self.assertFalse(gate.still)
        self.assertEqual(gate.held, set())

    def test_home_and_resume_rebuild_nothing(self):
        """Home and Resume over a game that isn't first on home: its tile
        moves to the front once, and the row is never rebuilt. Nothing is
        handed to QML while the game is in front, even with "running" in
        before the clear frame. Rebuilt there and again at Home, the grid
        kept the UI thread from the menu for 100 ms on the Pi."""
        la = self.ready()
        b = self.backend
        game = la.games[-1]["id"]
        self.assertNotEqual(b.row_.rows[0]["key"], f"game:{game}")
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": game})
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        resets, moves, handed = [], [], []
        for model in (b.row_, b.all_):
            model.modelReset.connect(lambda: resets.append(la.state))
        b.row_.rowsMoved.connect(lambda *a: moves.append(la.state))
        for name in b.VIEWS:
            getattr(b, name + "Changed").connect(lambda n=name: handed.append((n, la.state)))
        moved = []
        for _ in range(2):
            self.fake_call({"cmd": "home"})
            self.assertTrue(self.pump(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_))
            self.assertEqual((b.row_.rows[0]["key"], b.row_.rows[0]["badge"]), (f"game:{game}", "Suspended"))
            moved.append(len(moves))
            # Resume, and the supervisor's "running" in before a frame is drawn.
            send = la.sup.send
            la.sup.send = lambda **m: True
            self.input({"event": "press", "action": "confirm", "slot": 0, "key": "test-pad"})
            self.assertEqual(b.look_, "clear")
            self.sup_msg({"event": "state", "state": "running", "game": game, "cart": None})
            self.assertFalse(b.frozen_, "no clear frame yet")
            la.sup.send = send
            self.fake_call({"cmd": "resume"})
            self.assertTrue(self.pump(lambda: b.frozen_))
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(resets, [])
        self.assertEqual([h for h in handed if h[1] != "paused"], [])
        self.assertGreater(moved[0], 0)
        self.assertEqual(moved[1], moved[0], "in place since the first Home")
        self.assertEqual(set(moves), {"paused"})
        self.fake_call({"cmd": "force_quit"})
        self.assertTrue(self.pump(lambda: la.state == "idle" and b.look_ == "content"))
        self.assertEqual(resets, [])

    def test_home_over_a_game_off_the_row_rebuilds_nothing(self):
        """Home over a game that isn't on home's row (past its twelve, as a
        dev cart is in a big library): its tile comes in at the front and
        the twelfth goes, one insert and one remove, and every other tile
        stays. A rebuilt row recreated every tile and its cover: 40-65 ms
        of the first Home after each start on the Pi. Closing the game
        puts the row back the same way."""
        carts = os.path.join(self.tmp, "carts")
        os.makedirs(carts)
        for i in range(6):
            open(os.path.join(carts, f"zz-cart{i}.cmx"), "w").close()
        self.start_fake(carts=carts)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.carts and la.look() == "content"))
        b = self.backend
        on_row = [k for k, _ in la.row_items()]
        off = next(k for k, _ in la.game_items() if k not in on_row)
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "cart": off[1]})
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        changes = []
        b.row_.modelReset.connect(lambda: changes.append("reset"))
        b.row_.rowsInserted.connect(lambda *a: changes.append("insert"))
        b.row_.rowsRemoved.connect(lambda *a: changes.append("remove"))
        home = self.item("homeRow").parentItem()

        def tiles():
            """Home's tiles, left to right (the Repeater's items are its
            parent's children)."""
            found = [t for t in home.childItems() if t.objectName() == "homeTile"]
            return sorted(found, key=lambda t: t.property("x"))
        before = tiles()
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_))
        self.assertEqual(sorted(changes), ["insert", "remove"])
        self.assertEqual([r["key"] for r in b.row_.rows], [":".join(k) for k, _ in la.row_items()])
        self.assertEqual((b.row_.rows[0]["key"], b.row_.rows[0]["badge"]), (":".join(off), "Suspended"))
        after = tiles()
        self.assertEqual([t.property("name") for t in after], [r["name"] for r in b.row_.rows])
        self.assertEqual(len([t for t in after if t not in before]), 1, "one new tile")
        self.assertEqual(len([t for t in before if t not in after]), 1, "one tile gone, the rest kept")
        self.shot("home-suspended-off-the-row")
        changes.clear()
        self.fake_call({"cmd": "force_quit"})
        self.assertTrue(self.pump(lambda: la.state == "idle" and b.look_ == "content"))
        self.assertEqual(sorted(changes), ["insert", "remove"])
        self.assertEqual([r["key"] for r in b.row_.rows], [":".join(k) for k in on_row])

    def test_toasts_come_and_go(self):
        self.ready()
        self.fake_call({"cmd": "fake", "op": "event", "event": {"event": "download", "id": "nope",
                                                                "state": "installed"}})
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "The game is ready to play."))
        self.shot("library-toast")
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "", timeout=6))

    def test_nav_pills_keep_their_gap_when_focus_reverses_mid_slide(self):
        self.ready()
        self.tap("up")
        self.tap("right")
        self.draw()
        clock, library, avatar, gear = [self.item(name) for name in ("clock", "library", "avatar", "gear")]
        heading, divider, first = (self.box(self.item(name)) for name in ("pageHeading", "headerDivider", "library"))
        self.assertLess(heading[2], divider[0])
        self.assertLess(divider[2], first[0])
        self.assertAlmostEqual(heading[1] + heading[3], first[1] + first[3], delta=2)
        clock_left = self.box(clock)[0]
        gap = 28 * self.view.rootObject().property("u")
        for direction in ("right", "left", "right"):
            self.tap(direction)
            for _ in range(4):
                self.pump(timeout=0.016)
                self.view.grabWindow()
                c, l, a, g = (self.box(it) for it in (clock, library, avatar, gear))
                self.assertLess(l[2], c[0])
                self.assertAlmostEqual(c[0], clock_left, delta=1)
                self.assertAlmostEqual(a[0] - c[2], gap, delta=1)
                self.assertAlmostEqual(g[0] - a[2], gap, delta=1)
        self.draw()
        self.assertGreater(gear.width(), avatar.width() * 3)
        settled = self.box(gear)
        for _ in range(4):
            self.pump(timeout=0.22)
            self.assertEqual(self.box(gear), settled)

    def test_up_to_the_top_bar_the_tile_goes_back_to_its_size(self):
        """With the avatar or gear focused, the selected game tile is the
        others' size and has no ring: only what A presses is highlighted.
        Down again, it grows back (milestone 015)."""
        la = self.ready()
        home = self.item("homeRow").parentItem()

        def first():
            tiles = sorted((t for t in home.childItems() if t.objectName() == "homeTile"),
                           key=lambda t: t.property("x"))
            return next(t for t in tiles if t.property("x") >= 119)

        self.draw()
        self.assertEqual((round(first().property("size")), first().property("ring")), (520, True))
        self.tap("up")
        self.assertEqual(la.bar, "library")
        self.assertTrue(self.item("library").property("on"))
        self.tap("right")
        self.assertEqual(la.bar, "avatar")
        self.draw()
        t = first()
        self.assertEqual((round(t.property("size")), t.property("ring")), (368, False))
        second = sorted((x for x in home.childItems() if x.objectName() == "homeTile"),
                        key=lambda x: x.property("x"))
        xs = [round(x.property("x")) for x in second if x.property("x") >= 119][:2]
        self.assertEqual(xs, [120, 120 + 368 + 40], "the row closes up behind it")
        self.shot("home-avatar")
        self.tap("left")
        self.assertEqual(la.bar, "library")
        self.assertTrue(self.item("library").property("on"))
        self.tap("right", 2)
        self.assertEqual(la.bar, "gear")
        self.assertEqual(round(first().property("size")), 368)
        self.assertEqual(self.item("pageHeading").property("text"), "Library")
        self.assertEqual(la.screen, "home")
        self.tap("a")
        self.assertEqual(self.item("pageHeading").property("text"), "Settings")
        self.tap("b")
        self.shot("settings-tab")
        self.tap("b")
        self.draw()
        self.assertEqual((round(first().property("size")), first().property("ring")), (520, True))

    def test_repeats_and_the_players_line(self):
        la = self.ready()
        self.tap("right")
        for _ in range(3):
            self.button("right", repeat=True)
        self.assertEqual(la.row_index(), 4)
        self.input({"event": "pads", "pads": [
            dict(self.PAD, battery="80%"), dict(self.PAD, key="p2", slot=1, name="DualSense", silent=True),
            dict(self.PAD, key="p3", slot=None, name="Unnumbered")]})
        self.assertEqual([p["slot"] for p in la.numbered()], [0, 1])
        self.assertEqual(la.toasts_said[-2:], ["DualSense (player 2) connected.", "Unnumbered connected."])
        self.backend.wrap(la.on_input_down)()
        self.assertEqual(la.pads, [])

    def test_every_game_page_renders(self):
        la = self.ready()
        for g in list(la.games):
            la.open_game(g["id"])
            self.assertTrue(self.pump(lambda: "save" in la.page_rec))  # the full record
            self.shot("game-" + lib.display_name(g).split()[0].lower())
            la.close_game()
        # And home at the end of its row, and All games.
        la.row_key = ("all",)
        self.shot("home-end")
        la.open_all()
        self.shot("all-games")

    def test_the_network_question_before_the_first_play(self):
        """Blocks Party asks for a scores server: its first start asks, the
        answer reaches the supervisor before the launch does, and Game info
        has Allow (or Deny) after."""
        la = self.ready()
        gid = next(g["id"] for g in la.games if g.get("name") == "Blocks Party")
        la.row_key = ("game", gid)
        self.tap("a")
        d = self.backend.views["dialog"]
        self.assertEqual((d["kind"], d["yes"], d["no"]), ("network", "Allow connections", "Play offline"))
        self.assertIn("scores.blocksparty.example", d["body"])
        self.assertEqual(self.backend.look_, "content")
        self.shot("network-question")
        self.tap("right")
        self.tap("a")  # Play offline
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertEqual(self.fake.launches[-1], (gid, "deny"))
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.tap("start")
        self.tap("a")  # Game info
        self.assertTrue(self.pump(lambda: "save" in la.page_rec and la.page_rec.get("network") == "deny"))
        self.assertEqual([a[0] for a in la.page_actions()][:2], ["Play", "Allow network"])
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Network use"], "Not allowed. It plays offline.")
        self.shot("game-network")
        self.tap_to("Allow network")
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Confirm the listed connections.
        self.assertTrue(self.pump(lambda: self.fake.games[gid]["network"] == "allow"))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Deny network")
        self.tap("b")
        self.tap("a")  # no question this time
        self.assertEqual(self.backend.views["dialog"], {})
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertEqual(self.fake.launches[-1], (gid, "allow"))

    def fake_bt(self):
        """couchmix-bt's pairing protocol, from console/tests/fake_bt.py."""
        import fake_bt
        bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(bt.close)
        return bt

    def pairing_ready(self, pads=None):
        """The fake supervisor and couchmix-bt, and the launcher talking to
        both; pads: couchmix-input's first list (the test pad by default)."""
        bt = self.fake_bt()
        self.start_fake()
        la = self.launcher(bt_socket=bt.path)
        if pads is not None:
            self.input({"event": "pads", "pads": pads})
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up and la.look() == "content", timeout=10))
        return la, bt

    def rows(self):
        return [(r["label"] + (" · " + r["player"] if r["player"] else ""), r["status"]) for r in self.backend.views["pairing"].get("pads", [])]

    def test_two_pads_pair_in_one_visit(self):
        """Settings, Controllers, Pair a controller: one session the whole
        visit, each pad listed as it pairs and then by its player number,
        and B closes it."""
        la, bt = self.pairing_ready()
        la.open_settings("controllers")
        self.tap("a")  # among them, on Pair a controller
        self.shot("settings-controllers-pair")
        self.tap("a")
        self.assertEqual(la.screen, "pairing")
        self.assertTrue(self.pump(lambda: bt.session and la.pair_session and la.pair_session["id"]))
        self.assertEqual({k: v for k, v in bt.sent("pair_start")[-1].items() if k != "t"},
                         {"cmd": "pair_start", "multi": True, "rssi_min": -85})
        self.assertTrue(self.item("pairDone").isVisible())
        self.shot("pairing")
        for i, (address, name) in enumerate([("E4:17:D8:00:00:01", "Pro Controller"),
                                             ("1C:A0:B8:00:00:02", "Wireless Controller")]):
            bt.advertise(address, name)
            self.assertTrue(self.pump(lambda: (name in [r[0] for r in self.rows()]
                                               and bt.paired.get(address)), timeout=5))
            pads = self.backend.console.pads + [{"key": address.lower(), "slot": i + 1, "name": name,
                                                 "battery": None, "has_home": True, "silent": False}]
            self.input({"event": "pads", "pads": pads})  # couchmix-input lists it
            self.assertTrue(self.pump(lambda: (f"{name} · Player {i + 2}", "") in self.rows()))
        self.assertEqual([r[0] for r in self.rows()], ["Xbox 360 Controller · Player 1", "Pro Controller · Player 2",
                                                       "Wireless Controller · Player 3"])
        self.shot("pairing-two-paired")
        self.assertEqual(len(bt.sessions), 1, "one session the whole visit")
        self.assertEqual(bt.sent("pair_cancel"), [])
        self.tap("up")
        self.tap("x")
        self.assertEqual(la.screen, "pairing", "only B or Done closes it")
        self.tap("b")
        self.assertEqual((la.screen, la.section(), la.pane_key), ("settings", "controllers", ("pair",)))
        self.assertTrue(self.pump(lambda: bt.session is None and bt.sent("pair_cancel")))
        self.assertTrue(self.pump(lambda: la.pair_session is None))
        self.pump(timeout=0.3)
        self.assertEqual(len(bt.sessions), 1, "nothing scans once it's closed")
        self.assertTrue(self.pump(lambda: len(la.bt_pads) == 2))
        self.tap("down", 3)  # past Change player order and the test's pad (by cable, player 1)
        self.tap("a")  # connected: Test and Forget (milestone 016)
        self.assertEqual([r["label"] for r in self.backend.views["picker"]["rows"]], ["Test", "Forget"])
        self.tap("down")
        self.tap("a")  # Forget it?
        self.assertEqual(self.backend.views["dialog"]["title"], "Forget Pro Controller?")
        self.shot("dialog-forget")
        self.tap("left")
        self.tap("a")
        self.assertEqual(self.logged("forget_press")[-1]["address"], "E4:17:D8:00:00:01")
        self.assertTrue(self.pump(lambda: bt.sent("forget")))
        self.tap("b")
        self.assertEqual((la.screen, la.pane), ("settings", False), "back to Settings' sections")

    def test_pairing_against_couchmix_bt(self):
        """The same screen against couchmix_bt.py's fake backend: a pad put
        in pairing mode pairs on it, and B closes it and its session."""
        bt_sock = os.path.join(self.tmp, "bt.sock")
        bt = subprocess.Popen([sys.executable, os.path.join(CONSOLE, "bt", "couchmix_bt.py"),
                               "--backend", "fake", "--socket", bt_sock, "--results", self.tmp,
                               "--connect-delay", "0.1"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(bt.wait)
        self.addCleanup(bt.terminate)
        self.start_fake()
        la = self.launcher(bt_socket=bt_sock)
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up, timeout=10))
        la.open_settings("controllers")
        self.tap("a")
        self.tap("a")  # Pair a controller
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"], timeout=5))
        bt_call(bt_sock, cmd="fake", op="advertise", address="E4:17:D8:00:06:01", name="Pro Controller",
                after=0.2)
        self.assertTrue(self.pump(lambda: "E4:17:D8:00:06:01" in la.pair_pads
                                  and la.pair_pads["E4:17:D8:00:06:01"]["state"] in ("connecting", "connected"),
                                  timeout=15))
        self.assertEqual(la.screen, "pairing")
        self.tap("b")
        self.assertEqual(la.screen, "settings")
        self.assertTrue(self.pump(lambda: not (bt_call(bt_sock, cmd="status").get("session")), timeout=5),
                        "nothing scans once it's closed")
        self.assertIn("E4:17:D8:00:06:01", [p["address"] for p in bt_call(bt_sock, cmd="list")["pads"]])

    def test_opens_by_itself_with_no_pad(self):
        """At start with no controller: the pairing screen after the
        grace, saying to wake a paired pad or pair a new one. It stays when
        one connects, until Done."""
        la, bt = self.pairing_ready(pads=[])
        t0 = time.monotonic()
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))
        self.assertGreaterEqual(time.monotonic() - t0, 2.0, "not before the grace")
        self.assertEqual(self.logged("pair_open")[-1]["why"], "no_controller")
        self.assertTrue(self.pump(lambda: bt.session and bt.session["multi"]))
        self.assertEqual(self.item("pairLine").property("text"),
                         "Press a button on a paired controller, or hold the pairing button on a new one.")
        self.shot("pairing-no-controller")
        self.input({"event": "pads", "pads": [dict(self.PAD)]})  # a paired pad wakes
        self.pump(timeout=0.5)
        self.assertEqual(la.screen, "pairing", "it stays until it's closed")
        self.assertEqual(self.rows(), [("Xbox 360 Controller · Player 1", "")])
        self.tap("a")  # Done
        self.assertEqual(la.screen, "home")
        self.assertTrue(self.pump(lambda: bt.session is None))

    def test_a_brief_drop_shows_nothing(self):
        la, bt = self.pairing_ready()
        self.input({"event": "pads", "pads": []})
        self.pump(timeout=1.5)
        self.input({"event": "pads", "pads": [dict(self.PAD)]})
        self.pump(timeout=3.0)
        self.assertEqual(la.screen, "home")
        self.assertEqual(bt.sessions, [])

    def test_opens_after_the_last_pad_is_forgotten(self):
        la, bt = self.pairing_ready()
        bt.paired["E4:17:D8:00:00:05"] = {"name": "Pro Controller", "connected": True}
        self.input({"event": "pads", "pads": [dict(self.PAD, key="e4:17:d8:00:00:05", name="Pro Controller")]})
        la.open_settings("controllers")
        self.assertTrue(self.pump(lambda: la.bt_pads))
        self.tap("a")
        self.tap("down", 2)
        self.tap("a")  # Test and Forget
        self.tap("down")
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Forget Pro Controller: it disconnects
        self.assertTrue(self.pump(lambda: bt.sent("forget")))
        self.input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=5))
        self.assertTrue(self.pump(lambda: bt.session is not None))

    def test_over_a_game_whose_last_pad_dropped(self):
        """The game suspended (couchmix-input told the supervisor), then the
        pairing screen over home, the game paused under it; B goes back to
        home, and A on the game's tile carries on."""
        la, bt = self.pairing_ready()
        self.fake.args.play_seconds = 60
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.input({"event": "pads", "pads": []})
        self.fake_call({"cmd": "pad_lost", "key": "test-pad", "why": "removed"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.assertEqual(la.screen, "home")
        self.assertTrue(self.pump(lambda: "disconnected" in self.backend.views["toast"]))
        self.assertTrue(self.pump(lambda: la.screen == "pairing" and self.backend.look_ == "content", timeout=5))
        self.assertEqual((la.state, self.fake.state), ("paused", "paused"))
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.pump(lambda: bt.session is not None))
        self.shot("pairing-over-a-paused-game")
        self.input({"event": "pads", "pads": [dict(self.PAD)]})  # the pad's back
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "home" and self.backend.look_ == "content"))
        self.assertTrue(self.pump(lambda: bt.session is None))
        self.assertEqual(self.backend.views["home"]["focus"], 0)
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertEqual(self.logged("hidden_frame"), [])
        self.fake_call({"cmd": "force_quit"})

    def test_the_power_button_opens_the_power_menu(self):
        la, bt = self.pairing_ready()
        self.backend.wrap(la.power_pressed)()
        self.assertTrue(self.pump(lambda: self.item("powerMenu").isVisible()))
        self.assertEqual(self.backend.views["powerScreen"]["focus"], 2)
        self.shot("power-menu")
        self.assertNotEqual(la.screen, "pairing")
        self.assertEqual(bt.sessions, [])
        self.tap("a")  # Cancel
        self.assertFalse(self.item("powerMenu").isVisible())
        self.key(Qt.Key_PowerOff)  # a keyboard's power key
        self.assertTrue(self.item("powerMenu").isVisible())
        self.tap("b")
        self.assertFalse(self.item("powerMenu").isVisible())
        # On the Pi one press of the button comes both ways, from its evdev
        # node and from labwc as a key: one press (milestone 013).
        n = len(self.logged("power_button"))
        self.backend.wrap(la.power_pressed)("button")
        self.key(Qt.Key_PowerOff)
        self.assertTrue(self.item("powerMenu").isVisible())
        self.assertEqual([r["via"] for r in self.logged("power_button")[n:]], ["button"])
        self.assertEqual([r["via"] for r in self.logged("power_button_echo")], ["key"])
        self.tap("b")
        self.assertFalse(self.item("powerMenu").isVisible())

    def test_a_playstation_pads_buttons_in_the_hints(self):
        la = self.ready()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="playstation")]})
        self.tap("right")
        self.assertEqual(self.backend.views["hints"], [["≡", "Options"], ["×", "Start"]])
        self.shot("home-playstation")
        self.backend.wrap(la.on_bt)({"event": "prompt", "id": 4, "request": "authorize_service",
                                     "address": "1C:A0:B8:00:00:01", "name": "Wireless Controller"})
        self.shot("prompt-playstation")
        self.backend.wrap(la.on_bt)({"event": "prompt_closed", "id": 4})

    def test_a_prompt_over_the_library(self):
        la = self.ready()
        self.backend.wrap(la.on_bt)({"event": "prompt", "id": 4, "request": "authorize_service",
                                     "address": "1C:A0:B8:00:00:01", "name": "Wireless Controller"})
        self.assertEqual(self.backend.views["dialog"]["kind"], "prompt")
        self.shot("prompt")

    def test_falls_back_without_a_library(self):
        StubLegacy(self.sock)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library is False and la.carts and la.look() == "content"))
        self.assertEqual([k for k, _ in la.row_items()], [("cart", "hang.cmx"), ("cart", "probe.cmx"), ("all",)])
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.logged("launch_sent")))
        self.assertEqual(self.logged("launch_press")[-1]["cart"], "probe.cmx")
        self.assertEqual(len(self.logged("library_unsupported")), 1)
        self.shot("legacy")

    def test_a_name_that_cant_be_drawn(self):
        la = self.ready()
        bad = {"id": "badbadbadbadbad0", "name": "Evil\x00Game\ud800\x1b[2J", "state": "installed",
               "url": "http://[::1/evil.cmx", "notes": ["a note with a \x00 in it"], "version": "1\x00"}
        la.games.insert(0, bad)
        la.row_key = ("game", bad["id"])
        self.draw()
        la.open_game(bad["id"])
        la.page_rec = dict(bad, save={"state": "saved", "mtime": time.time()})
        self.draw()
        la.say(bad["name"] + " is ready to play.")
        self.draw()

    def test_long_text_fits_at_1080p(self):
        """Names, addresses and notes as long as the sockets allow, four
        players, and more paired pads than the screen has rows: nothing runs
        off the screen or under the button hints."""
        la = self.ready()
        long = "Super Ultra Mega Extreme Championship Edition Wireless Controller XL"

        def clear_of_hints(name):
            self.draw()
            hints = self.box(self.item("hints"))
            drawn = self.drawn(self.item(name))
            self.assertTrue(drawn, name)
            for it, (left, top, right, bottom) in drawn:
                where = f"{name}: {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
                self.assertTrue(left >= 0 and top >= 0 and right <= 1920 and bottom <= 1080, where)
                self.assertFalse(left < hints[2] and right > hints[0] and top < hints[3] and bottom > hints[1],
                                 f"{where} is under the hints at {hints}")
            return drawn

        self.input({"event": "pads", "pads": [
            {"key": f"k{i}", "slot": i, "name": long, "battery": "80%", "silent": i == 2} for i in range(4)]})
        la.games[0]["name"] = long + " " + long
        clear_of_hints("topBar")  # home: the row runs off the right edge by design
        la.open_game(la.games[0]["id"])
        self.assertTrue(self.pump(lambda: "save" in la.page_rec))
        la.page_rec = dict(
            la.page_rec, name=long + " " + long, state="failed", version="1.0-" + "x" * 80, players=4,
            endpoints=[{"host": f"api{i}.{'sub' * 12}.example", "port": 443, "proto": "tcp"} for i in range(8)],
            network_policy_hash="test-policy", network=None,
            url="http://x.example/" + "path/" * 60 + "game.cmx",
            error={"kind": "publisher_unavailable", "detail": "HTTP 503 " + "y" * 200},
            notes=[long + " " + long + " " + long, "players is 9 in the manifest"],
            stubbed_gl=["glBlitFramebuffer", "glTexStorage3D", "glDrawBuffers", "glReadBuffer", "glFenceSync"],
            has_save=True, save={"state": "saved", "last_saved": time.time()})
        clear_of_hints("about")
        details = clear_of_hints("details")
        self.assertIn("Connection", [it.property("text") for it, _ in details], "the facts are still there")

        # The most buttons Game info has: Play anyway (blocked), Allow and
        # Deny (a game that asks for the network, with no answer yet),
        # Delete and Clear save data.
        la.page_rec = dict(la.page_rec, state="installed", error=None, network=None)
        la.blocked.add(la.page)
        self.assertEqual(len(la.page_actions()), 5)
        la.page_idx, la.page_sel = 4, None
        buttons = clear_of_hints("buttons")
        labels = [it.property("text") for it, _ in buttons if it.property("text")]
        self.assertEqual(labels, [a[0] for a in la.page_actions()])
        boxes = sorted((self.box(it) for it in self.item("buttons").childItems()
                        if it.objectName() == "pageButton"), key=lambda b: b[1])
        self.assertEqual(len(boxes), 5)
        self.assertTrue(all(a[3] <= b[1] for a, b in zip(boxes, boxes[1:])), f"buttons overlap: {boxes}")
        self.shot("game-most-buttons")

        la.close_game()
        la.open_settings("controllers")
        la.bt_pads = [{"address": f"AA:{i:02X}", "name": long, "connected": i % 2 == 0, "battery": 50 + i}
                      for i in range(9)]
        self.tap("a")  # among them
        self.tap("down", 13)  # to the last pad: the list scrolls to it
        drawn = clear_of_hints("setPane")
        rows = {}
        for it, b in drawn:
            if it.objectName() in ("setRowLabel", "setRowDetail"):
                rows.setdefault(self.box(it.parentItem()), {})[it.objectName()] = b
        self.assertTrue(any("setRowDetail" in r for r in rows.values()))
        for r in rows.values():
            if "setRowDetail" in r:
                self.assertLessEqual(r["setRowLabel"][2], r["setRowDetail"][0], "a name runs into its battery")
        self.assertEqual(sum(1 for r in la.settings_view()["groups"][-1]["rows"] if r["focused"]), 1,
                         "the focused row is in view")
        self.shot("settings-controllers-full")

        # The pairing screen at its fullest: four players and four more
        # pairing, every name as long as can be: as many as fit.
        self.assertTrue(la.open_pairing("menu"))
        for i in range(4):
            la.pair_pads[f"AA:00:00:00:00:{i:02X}"] = {"n": i, "name": long, "state": "failed", "reason": ""}
        drawn = clear_of_hints("pairPage")
        self.assertEqual(len([it for it in self.item("pairRows").childItems() if it.objectName() == "pairRow"]),
                         console.PAIR_ROWS)
        self.assertGreaterEqual(self.box(self.item("pairTitle"))[1], 160, "clear of a two-line notification")
        self.shot("pairing-full")

    def test_a_bug_on_one_message_doesnt_stop_the_screen(self):
        """A handler or a view that raises is logged once and skipped: what
        comes after it still reaches the screen."""
        la = self.ready()
        real = la.on_download

        def boom(msg):
            if msg.get("id") == "boom":
                raise KeyError("boom")
            real(msg)
        la.on_download = boom
        self.sup_msg({"event": "download", "id": "boom", "state": "installed"})
        self.sup_msg({"event": "download", "id": "nope", "state": "installed"})
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "The game is ready to play."))
        self.assertEqual([e["where"] for e in self.logged("error")], ["handler"])
        la.hints = lambda: 1 / 0
        self.tap("right")
        self.assertEqual(self.backend.views["home"]["focus"], 1)
        self.tap("right")
        self.assertEqual(self.backend.views["home"]["focus"], 2)
        self.assertEqual([e["where"] for e in self.logged("error")], ["handler", "hints"])

    def test_the_power_button_is_watched_from_the_first_frame(self):
        """Its scan, systemd-inhibit and python3-evdev's import (which pulls
        in asyncio) were 0.15 s of the launcher's cold start at boot, before
        its first frame (milestone 011). Now they come right after it."""
        from unittest import mock
        from couchmix_launcher import backend as be
        made = []

        class Button:
            def __init__(self, on_press, parent=None):
                made.append(time.monotonic())
                self.on_press = on_press
                self.closed = False

            def close(self):
                self.closed = True

        with mock.patch.object(be, "PowerButton", Button):
            self.start_fake()
            self.launcher(power=True, before_show=lambda b: self.assertIsNone(b.power))
            self.assertTrue(self.pump(lambda: made and self.logged("first_frame")))
            self.pump(timeout=0.2)
        self.assertEqual(len(made), 1)
        self.assertIsInstance(self.backend.power, Button)
        self.assertGreaterEqual(made[0], self.logged("first_frame")[0]["t"])
        self.backend.power.on_press()  # the power menu
        self.assertTrue(self.pump(lambda: self.logged("power_button") and self.backend.console.power_menu))

    def test_starts_clear_under_a_running_game(self):
        """A launcher restarted while a game is in front draws nothing over
        it: its first frame is clear, then it freezes."""
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)  # launching, then running after 0.5 s
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertEqual(self.logged("first_content"), [])
        self.assertTrue(self.logged("refocus_game"))
        self.fake_call({"cmd": "force_quit"})

    def test_starts_clear_when_it_hears_running_before_its_first_expose(self):
        """The same, when the supervisor's "running" arrives before the
        window's first expose. The gate, still while a game runs, held that
        expose: the window never mapped until Home, nothing handed the focus
        back, and the next Home waited for a first frame (launcher/sim/
        drive.py systemd failed about one run in two)."""
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)
        running = {"reply_to": "status", "ok": True, "state": "running", "game": None, "cart": None,
                   "pid": None, "pause_mode": "coop", "slots": {}}
        held = []

        def hear_running_first(backend):
            self.sup_msg(running)
            held.append(backend.gate.still)
        la = self.launcher(before_show=hear_running_first)
        # Offscreen, Qt draws a first frame without the expose, so ask the
        # gate: it mustn't be holding exposes yet.
        self.assertEqual(held, [False], "the first expose would be held")
        self.assertTrue(self.pump(lambda: self.logged("first_frame") and self.backend.frozen_))
        self.assertEqual(self.logged("first_content"), [])
        self.assertTrue(self.logged("refocus_game"))
        self.assertEqual(la.state, "running")
        self.fake_call({"cmd": "force_quit"})

    def detached(self):
        """Stands in for QProcess.startDetached in the backend: the commands
        it would have run."""
        from couchmix_launcher import backend
        ran = []
        real = backend.QProcess

        class Fake:
            @staticmethod
            def startDetached(prog, args):
                ran.append([prog] + list(args))
                return True
        backend.QProcess = Fake
        self.addCleanup(setattr, backend, "QProcess", real)
        return ran

    def test_a_restart_under_a_game_asks_the_supervisor_for_the_focus(self):
        """Restarted under a running game, the launcher hands the focus back
        through the supervisor, which owns it and gives it to the game only
        while the game is still in front. Its own wlrctl, a process of its
        own, landed up to 240 ms later in the soak: after a Home pressed
        meanwhile had raised the menu, which it then covered, so the menu
        was gone and the Resume after it froze without a clear frame."""
        ran = self.detached()
        self.start_fake(play_seconds=30)
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and self.fake.refocused))
        self.assertEqual(self.fake.refocused, ["running"])
        self.assertTrue(self.logged("refocus_game"))
        self.pump(timeout=0.2)
        self.assertEqual(ran, [])
        self.assertEqual(la.toasts_said, [])
        self.fake_call({"cmd": "force_quit"})

    def test_a_supervisor_without_refocus_gets_wlrctl(self):
        """A supervisor from before "refocus": wlrctl, as before, and no
        toast for the refusal."""
        ran = self.detached()
        self.start_fake(play_seconds=30)
        self.fake.no_refocus = True
        self.fake_call({"cmd": "launch", "game": next(iter(self.fake.games))})
        time.sleep(0.8)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: self.backend.frozen_ and ran))
        self.assertEqual(ran, [["wlrctl", "toplevel", "focus", "app_id:couchmix-game"]])
        self.assertEqual(la.toasts_said, [])
        self.fake_call({"cmd": "force_quit"})

    def test_a_resume_under_a_frame_in_flight_freezes_on_a_clear_frame(self):
        """Resume with a frame of ours in flight: the game's window covers
        ours before that frame's callback, which wlroots never sends a
        covered surface, and Qt Wayland holds the window's update requests
        until it comes. The clear frame never came, and the launcher froze
        on its fallback over a stale menu: every Resume inside the menu's
        fade-in in the sim, and in milestone 010's soak after a launcher
        restart. Here the update requests are held the same way, all but
        the one the backend posts itself once the clear frame is late: it
        has to draw the clear frame and freeze on it all the same."""
        from PySide6.QtCore import QEvent, QObject
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        test = self

        class Covered(QObject):
            def eventFilter(self, obj, ev):
                return ev.type() == QEvent.Type.UpdateRequest and not test.logged("clear_nudged")
        covered = Covered()
        self.view.installEventFilter(covered)  # after the gate, so it sees each event first
        self.addCleanup(self.view.removeEventFilter, covered)
        swaps = self.backend.frames.count
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_, timeout=2))
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertGreater(self.backend.frames.count, swaps, "a clear frame was drawn")
        self.assertTrue(self.backend.clear_drawn)
        self.assertFalse(self.backend.clear_fallback)
        self.view.removeEventFilter(covered)
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        self.fake_call({"cmd": "force_quit"})

    def test_wakes_the_size_of_its_screen(self):
        """The screen off, the TV turned on came back at its own 4K, and
        couchmix-system set 1080p again 0.6 s later. Asleep, the launcher
        drew nothing at 4K, so labwc took it to be the size it last drew
        and sent nothing for 1080p: it woke 4K on a 1080p screen, its UI at
        double size (seen on the Pi; see render.Gate.fit). Waking, the
        window takes its screen's size. The offscreen platform won't
        resize a fullscreen window, so this one only says it's fullscreen."""
        from PySide6.QtGui import QWindow
        la = self.ready()
        b = self.backend
        self.view.visibility = lambda: QWindow.Visibility.FullScreen
        b.wrap(la.go_dark)("off", 900)
        self.assertTrue(self.pump(lambda: b.frozen_))
        self.view.resize(3840, 2160)  # labwc's 4K configure, as Qt Wayland applies it
        self.pump(timeout=0.1)
        self.assertEqual(self.view.rootObject().width(), 1920, "held while asleep")
        self.tap("right")  # wakes it
        self.assertTrue(self.pump(lambda: not b.frozen_))
        self.pump(timeout=0.2)
        size = self.view.screen().size()
        root = self.view.rootObject()
        self.assertEqual(self.view.size(), size)
        self.assertEqual((root.width(), root.height()), (size.width(), size.height()))
        self.assertEqual(self.logged("window_fit")[-1]["was"], [3840, 2160])

    def test_a_stale_configure_while_awake_is_fitted_too(self):
        """The fit at waking isn't the end of it (the review of the hands-on
        fixes): wlroots kept labwc's 4K, and labwc's next configure for
        anything else (focus, as Home comes back from a game) said 4K
        again, on a 1080p screen. Any size other than the screen's is
        fitted, and the UI is never laid out at it meanwhile."""
        from PySide6.QtGui import QWindow
        la = self.ready()
        b = self.backend
        self.view.visibility = lambda: QWindow.Visibility.FullScreen
        b.wrap(la.go_dark)("off", 900)
        self.assertTrue(self.pump(lambda: b.frozen_))
        self.view.resize(3840, 2160)
        self.tap("right")
        self.assertTrue(self.pump(lambda: not b.frozen_))
        self.pump(timeout=0.2)
        size = self.view.screen().size()
        root = self.view.rootObject()
        widths = []
        root.widthChanged.connect(lambda: widths.append(root.width()))
        self.view.resize(3840, 2160)  # labwc's focus configure, with the size wlroots kept
        self.pump(timeout=0.3)
        self.assertEqual(self.view.size(), size)
        self.assertEqual((root.width(), root.height()), (size.width(), size.height()))
        self.assertEqual(widths, [], "never laid out at 4K")
        self.assertEqual([r["was"] for r in self.logged("window_fit")], [[3840, 2160], [3840, 2160]])

    def test_hours_of_play_level_off(self):
        """What the soak does for hours, in cycles: a launch, Home and
        Resume, Home and along the row and its Options and Resume, Close
        game or a force quit, now and then a pad unplugged and plugged back
        and the library's set of games changing (every tile rebuilt).
        Once settled, more cycles add next to nothing: a delegate kept
        alive, a JS object kept per Home or a list that only grows would
        show here. The Pi's soak saw the launcher grow 11 MB in its first
        two hours, then level off (milestone 010)."""
        la = self.ready()
        b = self.backend
        self.fake.args.play_seconds = 3600
        self.fake.args.launch_seconds = 0.05
        hello = next(g["id"] for g in la.games if g["name"] == "Hello GL")
        games = [g["id"] for g in la.games if g.get("state") == "installed" and g["name"] != "Save Hog"]

        def wait(cond, what):
            self.assertTrue(self.pump(cond, timeout=8), what)

        def home():
            self.fake_call({"cmd": "home"})
            wait(lambda: la.state == "paused" and b.look_ == "content" and not b.frozen_, "home, suspended")

        def in_front():
            wait(lambda: la.state == "running" and b.frozen_, "the game in front")

        def cycle(i):
            self.fake_call({"cmd": "launch", "game": games[i % len(games)]})
            in_front()
            home()
            self.tap("a")  # Resume
            in_front()
            home()
            self.tap("right")  # along the row, its Options and back
            self.tap("start")
            self.tap("b")
            self.tap("left")
            self.tap("start")
            self.tap("b")
            self.tap("a")  # Resume
            in_front()
            home()
            if i % 2:
                self.fake_call({"cmd": "force_quit"})
            else:
                self.tap("start")
                self.tap("a")  # Close game
            wait(lambda: la.state == "idle" and la.look() == "content", "back on home")
            if i % 3 == 0:
                self.input({"event": "pads", "pads": []})
                self.input({"event": "pads", "pads": [dict(self.PAD)]})
            if i % 4 == 1:
                self.fake_call({"cmd": "remove", "id": hello})
                wait(lambda: hello not in [g["id"] for g in la.games], "Hello GL removed")
                self.fake_call({"cmd": "fake", "op": "seed", "seed": "demo"})
                wait(lambda: hello in [g["id"] for g in la.games], "Hello GL back")

        def measure():
            self.pump(timeout=0.2)
            gc.collect()
            with open("/proc/self/status") as f:
                anon = next(int(line.split()[1]) for line in f if line.startswith("RssAnon:"))
            return anon / 1024, len(gc.get_objects())

        for i in range(20):  # settling: caches, the JS heap, malloc's high-water
            cycle(i)
        anon0, objects0 = measure()
        for i in range(20, 50):
            cycle(i)
        anon1, objects1 = measure()
        # Settled, 30 cycles grew 0.4-0.8 MB in m5-sim, and 85-94 objects,
        # the fake's own (a download thread per reseed, its launches list).
        # With deleteLater never run, every dropped delegate kept: 12 MB.
        self.assertLess(anon1 - anon0, 3.0, f"{anon0:.1f} MB to {anon1:.1f} MB")
        self.assertLess(objects1 - objects0, 300, f"{objects0} to {objects1} Python objects")
        self.assertLessEqual(len(la.toasts_said), console.TOASTS_KEPT)
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])


@unittest.skipIf(qt is None, "needs PySide6 (run it in the m5-sim image)")
class Design(Driver, unittest.TestCase):
    """Home, a suspended game and its Options menu against the mockups'
    screenshots (docs/design/shots), in light and dark: the launcher
    against the fake's design seed, the mockups' own library (their ids,
    so their covers), on a Nintendo pad as the mockups draw its +. What's
    left is the clock, which says the time, and the edges of shapes and
    letters, drawn by Qt here and by Chrome there."""

    MOCKS = os.path.join(os.path.dirname(CONSOLE), "docs", "design", "shots")
    CLOCK = ((1460, 34, 1634, 98),)
    MOST = 0.01  # of pixels that may differ by more than 40 in a channel

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m14ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def matches(self, mock, name):
        img = self.draw_still()
        if self.shots:
            img.save(os.path.join(self.shots, name + ".png"))
        share = self.differs(img, os.path.join(self.MOCKS, mock + ".png"), skip=self.CLOCK)
        self.assertLess(share, self.MOST, f"{name}: {share:.2%} of it differs from {mock}")

    def test_home_suspended_and_options_in_both_modes(self):
        import fake_library_supervisor as fls
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, carts=None, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        la = self.launcher()
        self.input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertTrue(self.pump(lambda: la.games and la.look() == "content" and la.downloads.get("snowline")))
        self.assertEqual([g["name"] for g in la.games][:3], ["Breakout", "Planetoid", "Snowline"])
        for mode in ("light", "dark"):
            self.look(mode)
            self.matches(f"G-Home-{mode}", f"design-home-{mode}")
        self.tap("right")
        self.tap("a")  # Planetoid starts
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "content"))
        for mode in ("light", "dark"):
            self.look(mode)
            self.matches(f"G-Suspended-{mode}", f"design-suspended-{mode}")
            self.tap("start")
            self.matches(f"G-Options-{mode}", f"design-options-{mode}")
            self.tap("b")
        self.fake_call({"cmd": "force_quit"})

    def fake_call(self, msg):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall((json.dumps(msg) + "\n").encode())
        s.recv(65536)
        s.close()


if __name__ == "__main__":
    unittest.main()
