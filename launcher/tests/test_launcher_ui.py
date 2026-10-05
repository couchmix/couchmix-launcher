#!/usr/bin/env python3
"""The launcher itself, headless: the backend and its QML in an offscreen
window, driven with pad presses and keys against the spike's fake library
supervisor (spike/tests/fake_library_supervisor.py). The stand-in's
Headless tests (spike/tests/test_launcher_ui.py), moved over, plus what
only the Qt launcher has: the clear frame before a launch, the gate
behind a game, toasts, and QML that never warns.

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
from driver import Driver, SPIKE, qt  # noqa: E402

sys.path.insert(0, os.path.join(SPIKE, "tests"))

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
                    r = {"ok": True, "carts": ["hang.wasc", "probe.wasc"]}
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

    def start_fake(self, play_seconds=0.6):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, carts=None, seed="demo", play_seconds=play_seconds,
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

    def test_add_a_game_with_the_pad_then_play_and_remove_it(self):
        la = self.ready()
        items = la.lib_items()
        self.assertEqual(items[0][1]["name"], "Probe")  # played most recently
        self.assertEqual([k for k, _ in items[-3:]], [("add",), ("controllers",), ("settings",)])
        self.shot("library")

        # Add a game is the tile before Controllers and Settings, at the end.
        self.tap("right", len(items) - 3)
        self.assertEqual(la.lib_items()[la.lib_index()][0], ("add",))
        self.tap("a")
        self.assertEqual(la.screen, "add")
        self.assertEqual(la.kb.text, "https://")
        self.tap("down", 4)  # the shortcut row
        self.tap("a")
        self.assertEqual(la.kb.text, "https://github.com/")
        # The real keyboard and the pad together: type, then fix it up.
        for ch in "me/demo/releases/download/v1/demo.wascx":
            self.key(0, ch)
        self.assertEqual(la.kb_view()["row"], -1, "typing moves focus to the field")
        self.tap("x")  # backspace
        self.tap("lb", 9)  # to just before "demo.wasc"
        self.tap("y")  # shift
        self.tap("down")  # back onto the grid, top row
        self.tap("down")  # q row
        self.tap("right", 2)  # e
        self.tap("a")
        self.assertEqual(la.kb.text, "https://github.com/me/demo/releases/download/v1/Edemo.wasc")
        self.shot("add-shift")
        self.tap("x")
        self.tap("y")
        self.assertFalse(la.kb.shift)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        gid = la.page
        self.assertEqual(self.logged("add_reply")[-1]["id"], gid)
        sub = self.logged("add_submit")[-1]
        self.assertEqual(sub["url"], "https://github.com/me/demo/releases/download/v1/demo.wasc")
        self.assertGreater(sub["inputs"], 10)
        self.assertGreater(sub["typed"], 10)

        # Progress, then installed.
        self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("state") == "downloading"))
        self.shot("game-downloading")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        seen = [r["state"] for r in self.logged("download_seen") if r["id"] == gid]
        self.assertEqual((seen[0], seen[-1]), ("connecting", "installed"))
        self.assertEqual(la.page_actions()[0], ("Play", "play"))
        self.shot("game-installed")

        # Play: the window clears, then the launch goes; the fake runs it
        # briefly and it comes back with a save.
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertIn(self.logged("launch_sent")[-1]["via"], ("frame", "timer"))
        self.assertTrue(self.pump(lambda: la.state == "idle" and lib.has_save(la.page_rec), timeout=5))
        self.assertEqual(la.screen, "game", "back on the game page after playing")
        self.assertTrue(lib.save_text(la.page_rec).startswith("Save data, last written just now"))
        self.assertEqual(self.logged("play_press")[-1]["id"], gid)
        self.assertEqual(self.logged("save_seen")[-1]["id"], gid)
        self.assertTrue(self.pump(lambda: self.logged("painted") and self.logged("painted")[-1]["state"] == "idle"))

        # Clear save data asks first; B keeps it.
        self.tap_to("Clear save data")
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "clear_save")
        self.shot("confirm-clear")
        self.tap("b")
        self.assertIsNone(la.confirm)
        self.assertEqual(la.screen, "game")
        self.tap("a")
        self.tap("a")
        self.assertTrue(self.pump(lambda: lib.save_text(la.page_rec) == "Cleared"))

        # Remove from library: back to the library, the game gone.
        self.assertNotIn("Clear save data", [a[0] for a in la.page_actions()])
        self.tap_to("Remove from library")
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "remove")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "library" and gid not in [g["id"] for g in la.games]))
        self.assertTrue(self.logged("remove_press"))

    def test_failed_download_explains_and_retries(self):
        la = self.ready()
        la.open_add()
        la.type_text("x.example/fail-offline/g.wasc", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game" and la.page_rec.get("state") == "failed"))
        tone, text, _, _ = lib.status(la.page_rec, la.downloads.get(la.page))
        self.assertEqual((tone, text), ("bad", lib.ERRORS["offline"]))
        self.assertEqual(la.page_actions()[0], ("Retry", "download"))
        self.assertEqual(self.logged("error_shown")[-1]["error"], "offline")
        self.shot("game-failed")
        self.tap("a")  # Retry
        self.assertTrue(self.pump(lambda: (la.downloads.get(la.page) or {}).get("state") == "connecting"))

    def test_refused_url_stays_on_the_keyboard(self):
        la = self.ready()
        la.open_add()
        la.type_text("ftp://example.com/x.wasc", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual((la.screen, la.add_error), ("add", lib.ADD_ERRORS["bad_scheme"]))
        self.shot("add-refused")
        la.kb = driver.osk.Keyboard()
        self.tap("start")  # nothing typed yet
        self.assertEqual(la.add_error, "Type the game's address first.")
        self.tap("b")
        self.assertEqual(la.screen, "library")
        self.assertEqual(la.lib_key, ("add",), "focus comes back to Add a game")

    def test_ctrl_v_pastes(self):
        la = self.ready()
        la.open_add()
        QGuiApplication.clipboard().setText("https://x.example/pasted.wasc\n")
        self.key(Qt.Key_V, "v", Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(la.kb.text, "https://x.example/pasted.wasc")
        self.assertEqual(self.logged("paste")[-1]["chars"], len("https://x.example/pasted.wasc"))
        self.key(Qt.Key_Home)
        self.assertEqual(la.kb.cursor, 0)

    def test_a_held_key_repeats_only_where_a_pad_would(self):
        """Holding Enter opens a game's page, and must not then press Remove
        in the confirm the next press opens. Held arrows still move."""
        la = self.ready()
        self.key(Qt.Key_Return)
        self.assertEqual(la.screen, "game")
        self.key(Qt.Key_Return, repeat=True)
        self.assertEqual(self.logged("play_press"), [], "the held Enter didn't press Play")
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Down, repeat=True)
        self.assertEqual(la.page_index(), 2)
        la.page_sel = "Remove from library"
        self.key(Qt.Key_Return)
        self.assertEqual(la.confirm["cmd"], "remove")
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

    def test_home_menu_over_a_game_and_nothing_drawn_behind_it(self):
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("a")  # Probe's page
        self.tap("a")  # Play
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.assertTrue(self.backend.gate.closed)
        swaps = self.backend.frames.count
        self.pump(timeout=0.5)
        self.assertEqual(self.backend.frames.count, swaps, "no frames while the game is in front")
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.logged("painted")
                                  and self.logged("painted")[-1]["state"] == "paused"))
        self.assertEqual(self.backend.look_, "menu")
        self.shot("home-menu")
        self.tap("down")
        self.assertEqual(la.menu_view()["focus"], 1)
        self.tap("up")
        self.tap("a")  # Resume
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused"))
        self.menu_to("Quit to library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.assertEqual(self.logged("hidden_frame"), [])

    def test_restart_from_the_home_menu(self):
        """Restart game: the same game again, with nothing of the library
        drawn in between, and frozen behind it after a clear frame."""
        self.start_fake(play_seconds=30)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games and la.look() == "content"))
        self.tap("a")  # Probe's page
        self.tap("a")  # Play
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
        self.menu_to("Restart game")
        self.shot("home-menu-restart")
        states, painted = len(self.logged("state")), len(self.logged("painted"))
        self.tap("a")
        self.assertEqual(self.backend.look_, "clear")
        self.assertTrue(self.pump(lambda: len(self.fake.launches) == 2 and la.state == "running"
                                  and self.backend.frozen_ and self.backend.gate.closed))
        self.assertEqual(self.fake.launches[0][0], self.fake.launches[1][0])
        self.assertNotIn("idle", [r["state"] for r in self.logged("state")[states:]])
        self.assertEqual(self.logged("painted")[painted:], [], "nothing drawn but the clear frame")
        self.assertEqual(self.logged("freeze_without_clear_frame"), [])
        self.assertEqual(self.logged("hidden_frame"), [])
        self.assertEqual(la.toasts_said, [])
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
        self.assertEqual(la.menu_view()["focus"], 0)
        self.fake_call({"cmd": "force_quit"})

    def test_browse_the_library_over_a_paused_game(self):
        """Browse library from the Home menu: the paused game first, its page
        with Resume; B goes back to the menu; Play on another game quits the
        paused one, then starts."""
        la = self.ready()
        hello = next(g["id"] for g in la.games if g["name"] == "Hello GL")
        probe = next(g["id"] for g in la.games if g["name"] == "Probe")
        self.assertNotEqual(la.lib_items()[0][0], ("game", hello))
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": hello})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
        self.shot("home-menu-five")
        self.menu_to("Browse library")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.look_ == "content" and not self.backend.frozen_))
        self.assertEqual(la.lib_items()[0][0], ("game", hello))
        self.assertEqual(self.backend.views["libFocus"], 0)
        tile = self.backend.tiles_.rows[0]
        self.assertEqual((tile["name"], tile["status"]), ("Hello GL", "Paused"))
        self.assertEqual(self.backend.views["hints"][-1], ["Home", "Resume"])
        self.shot("library-over-paused-game")
        self.tap("a")
        self.assertEqual(self.backend.views["page"]["actions"], ["Resume", "Restart game", "Quit game", "Back"])
        self.shot("page-of-the-paused-game")
        self.tap("b")
        self.tap("b")
        self.assertEqual(self.backend.look_, "menu")
        self.menu_to("Browse library")
        self.tap("a")
        la.open_game(probe)
        self.tap("a")  # Play
        self.assertEqual(self.backend.views["dialog"]["title"], "Quit Hello GL and play Probe?")
        self.shot("quit-and-play")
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
        self.tap("a")  # Probe's page
        t = time.monotonic()
        self.tap("a")  # Play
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
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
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
        self.tap("a")  # Probe's page
        self.tap("a")  # Play
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.fake_call({"cmd": "home"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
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
        self.assertTrue(self.pump(lambda: self.backend.look_ == "menu"))
        self.assertFalse(gate.still)
        self.assertEqual(gate.held, set())

    def test_home_and_resume_rebuild_nothing(self):
        """Home and Resume over a game that isn't first in the library: its
        tile moves to the front once, and the grid is never rebuilt.
        Nothing is handed to QML while the game is in front, even with
        "running" in before the clear frame. Rebuilt there and again at
        Home, the grid kept the UI thread from the menu for 100 ms on the
        Pi."""
        la = self.ready()
        b = self.backend
        game = la.games[-1]["id"]
        self.assertNotEqual(b.tiles_.rows[0]["key"], f"game:{game}")
        self.fake.args.play_seconds = 30
        self.fake_call({"cmd": "launch", "game": game})
        self.assertTrue(self.pump(lambda: la.state == "running" and b.frozen_))
        resets, moves, handed = [], [], []
        b.tiles_.modelReset.connect(lambda: resets.append(la.state))
        b.tiles_.rowsMoved.connect(lambda *a: moves.append(la.state))
        for name in b.VIEWS:
            getattr(b, name + "Changed").connect(lambda n=name: handed.append((n, la.state)))
        moved = []
        for _ in range(2):
            self.fake_call({"cmd": "home"})
            self.assertTrue(self.pump(lambda: la.state == "paused" and b.look_ == "menu" and not b.frozen_))
            self.assertEqual((b.tiles_.rows[0]["key"], b.tiles_.rows[0]["status"]), (f"game:{game}", "Paused"))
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

    def test_toasts_come_and_go(self):
        la = self.ready()
        self.fake_call({"cmd": "fake", "op": "event", "event": {"event": "download", "id": "nope",
                                                                "state": "installed"}})
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "The game is ready to play."))
        self.shot("library-toast")
        self.assertTrue(self.pump(lambda: self.backend.views.get("toast") == "", timeout=6))

    def test_repeats_and_the_players_line(self):
        la = self.ready()
        self.tap("right")
        for _ in range(3):
            self.button("right", repeat=True)
        self.assertEqual(la.lib_index(), 4)
        self.input({"event": "pads", "pads": [
            dict(self.PAD, battery="80%"), dict(self.PAD, key="p2", slot=1, name="DualSense", silent=True),
            dict(self.PAD, key="p3", slot=None, name="Unnumbered")]})
        self.assertEqual([p["slot"] for p in self.backend.views["players"]], [1, 2])
        self.assertEqual(la.toasts_said[-2:], ["DualSense (player 2) connected.", "Unnumbered connected."])
        self.shot("library-pads")
        self.backend.wrap(la.on_input_down)()
        self.assertEqual(la.pads, [])

    def test_every_game_page_renders(self):
        la = self.ready()
        for g in list(la.games):
            la.open_game(g["id"])
            self.assertTrue(self.pump(lambda: "save" in la.page_rec))  # the full record
            self.shot("game-" + lib.display_name(g).split()[0].lower())
            la.close_game()
        # And the library scrolled to the bottom.
        la.lib_key = ("controllers",)
        self.shot("library-bottom")

    def test_the_network_question_before_the_first_play(self):
        """Blocks Party asks for a scores server: its page has Allow and
        Deny, its first Play asks, and the answer reaches the supervisor
        before the launch does."""
        la = self.ready()
        gid = next(g["id"] for g in la.games if g.get("name") == "Blocks Party")
        la.lib_key = ("game", gid)
        self.tap("a")
        self.assertTrue(self.pump(lambda: "save" in la.page_rec))
        self.assertEqual([a[0] for a in la.page_actions()][:3], ["Play", "Allow network", "Deny network"])
        facts = {f["label"]: f["value"] for f in self.backend.views["page"]["facts"]}
        self.assertEqual(facts["Network use"], "Asks the first time you play")
        self.shot("game-network")
        self.tap("a")  # Play
        d = self.backend.views["dialog"]
        self.assertEqual((d["kind"], d["yes"], d["no"]), ("network", "Allow", "Not now"))
        self.assertIn("scores.blocksparty.example", d["body"])
        self.assertEqual(self.backend.look_, "content")
        self.shot("network-question")
        self.tap("b")  # Not now
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertEqual(self.fake.launches[-1], (gid, "deny"))
        self.assertTrue(self.pump(lambda: la.state == "idle" and la.look() == "content", timeout=8))
        self.assertTrue(self.pump(lambda: la.page_rec.get("network") == "deny"))
        self.assertEqual([a[0] for a in la.page_actions()][:2], ["Play", "Allow network"])
        self.tap("down")
        self.tap("a")  # Allow network
        self.assertTrue(self.pump(lambda: self.fake.games[gid]["network"] == "allow"))
        self.assertEqual(la.page_actions()[la.page_index()][0], "Deny network")
        self.tap("up")
        self.tap("a")  # Play: no question this time
        self.assertEqual(self.backend.views["dialog"], {})
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertEqual(self.fake.launches[-1], (gid, "allow"))

    def fake_bt(self):
        """couchmix-bt's pairing protocol, from spike/tests/fake_bt.py."""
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
        return [(r["player"], r["name"], r["status"]) for r in self.backend.views["pairing"].get("pads", [])]

    def test_two_pads_pair_in_one_visit(self):
        """Controllers, Pair controllers: one session the whole visit, each
        pad listed as it pairs and then by its player number, and B closes
        it."""
        la, bt = self.pairing_ready()
        la.lib_key = ("controllers",)
        self.tap("a")
        self.assertEqual(la.screen, "controllers")
        self.shot("controllers")
        self.tap("a")  # Pair controllers
        self.assertEqual(la.screen, "pairing")
        self.assertTrue(self.pump(lambda: bt.session and la.pair_session and la.pair_session["id"]))
        self.assertEqual({k: v for k, v in bt.sent("pair_start")[-1].items() if k != "t"},
                         {"cmd": "pair_start", "multi": True, "rssi_min": -85})
        self.assertTrue(self.item("pairDone").isVisible())
        self.shot("pairing")
        for i, (address, name) in enumerate([("E4:17:D8:00:00:01", "Pro Controller"),
                                             ("1C:A0:B8:00:00:02", "Wireless Controller")]):
            bt.advertise(address, name)
            self.assertTrue(self.pump(lambda: (name in [r[1] for r in self.rows()]
                                               and bt.paired.get(address)), timeout=5))
            pads = self.backend.console.pads + [{"key": address.lower(), "slot": i + 1, "name": name,
                                                 "battery": None, "has_home": True, "silent": False}]
            self.input({"event": "pads", "pads": pads})  # couchmix-input lists it
            self.assertTrue(self.pump(lambda: (f"P{i + 2}", name, "Paired") in self.rows()))
        self.assertEqual([r[0] for r in self.rows()], ["P1", "P2", "P3"])
        self.shot("pairing-two-paired")
        self.assertEqual(len(bt.sessions), 1, "one session the whole visit")
        self.assertEqual(bt.sent("pair_cancel"), [])
        self.tap("up")
        self.tap("x")
        self.assertEqual(la.screen, "pairing", "only B or Done closes it")
        self.tap("b")
        self.assertEqual(la.screen, "controllers")
        self.assertTrue(self.pump(lambda: bt.session is None and bt.sent("pair_cancel")))
        self.assertTrue(self.pump(lambda: la.pair_session is None))
        self.pump(timeout=0.3)
        self.assertEqual(len(bt.sessions), 1, "nothing scans once it's closed")
        self.assertTrue(self.pump(lambda: len(la.bt_pads) == 2))
        first = la.controller_items()[1][1][1]
        self.tap("down")
        self.tap("a")  # Forget the first pad
        self.assertEqual(self.logged("forget_press")[-1]["address"], first)
        self.tap("b")
        self.assertEqual(la.screen, "library")
        self.assertEqual(la.lib_key, ("controllers",), "focus comes back to Controllers")

    def test_pairing_against_couchmix_bt(self):
        """The same screen against couchmix_bt.py's fake backend: a pad put
        in pairing mode pairs on it, and B closes it and its session."""
        bt_sock = os.path.join(self.tmp, "bt.sock")
        bt = subprocess.Popen([sys.executable, os.path.join(SPIKE, "bt", "couchmix_bt.py"),
                               "--backend", "fake", "--socket", bt_sock, "--results", self.tmp,
                               "--supervisor-socket", self.sock, "--input-socket",
                               os.path.join(self.tmp, "no-input.sock"), "--connect-delay", "0.1"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(bt.wait)
        self.addCleanup(bt.terminate)
        self.start_fake()
        la = self.launcher(bt_socket=bt_sock)
        self.assertTrue(self.pump(lambda: la.has_library and la.bt.up, timeout=10))
        la.open_controllers()
        self.tap("a")  # Pair controllers
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"], timeout=5))
        bt_call(bt_sock, cmd="fake", op="advertise", address="E4:17:D8:00:06:01", name="Pro Controller",
                after=0.2)
        self.assertTrue(self.pump(lambda: "E4:17:D8:00:06:01" in la.pair_pads
                                  and la.pair_pads["E4:17:D8:00:06:01"]["state"] in ("connecting", "connected"),
                                  timeout=15))
        self.assertEqual(la.screen, "pairing")
        self.tap("b")
        self.assertEqual(la.screen, "controllers")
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
        self.assertIn("Hold the pairing button", self.item("pairLine").property("text"))
        self.tap("a")  # Done
        self.assertEqual(la.screen, "library")
        self.assertTrue(self.pump(lambda: bt.session is None))

    def test_a_brief_drop_shows_nothing(self):
        la, bt = self.pairing_ready()
        self.input({"event": "pads", "pads": []})
        self.pump(timeout=1.5)
        self.input({"event": "pads", "pads": [dict(self.PAD)]})
        self.pump(timeout=3.0)
        self.assertEqual(la.screen, "library")
        self.assertEqual(bt.sessions, [])

    def test_opens_after_the_last_pad_is_forgotten(self):
        la, bt = self.pairing_ready()
        bt.paired["E4:17:D8:00:00:05"] = {"name": "Pro Controller", "connected": True}
        self.input({"event": "pads", "pads": [dict(self.PAD, key="e4:17:d8:00:00:05", name="Pro Controller")]})
        la.open_controllers()
        self.assertTrue(self.pump(lambda: la.bt_pads))
        self.tap("down")
        self.tap("a")  # Forget Pro Controller: it disconnects
        self.assertTrue(self.pump(lambda: bt.sent("forget")))
        self.input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=5))
        self.assertTrue(self.pump(lambda: bt.session is not None))

    def test_over_a_game_whose_last_pad_dropped(self):
        """The game paused (couchmix-input told the supervisor), then the
        pairing screen over it, the game paused under it; B goes to the
        Home menu, and Resume carries on."""
        la, bt = self.pairing_ready()
        self.fake.args.play_seconds = 60
        self.fake_call({"cmd": "launch", "game": la.games[0]["id"]})
        self.assertTrue(self.pump(lambda: la.state == "running" and self.backend.frozen_))
        self.input({"event": "pads", "pads": []})
        self.fake_call({"cmd": "pad_lost", "key": "test-pad", "why": "removed"})
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
        self.assertIn("disconnected", la.menu_view()["notice"])
        self.assertEqual(la.screen, "library")
        self.assertTrue(self.pump(lambda: la.screen == "pairing" and self.backend.look_ == "content", timeout=5))
        self.assertEqual((la.state, self.fake.state), ("paused", "paused"))
        self.assertFalse(self.backend.frozen_)
        self.assertTrue(self.pump(lambda: bt.session is not None))
        self.shot("pairing-over-a-paused-game")
        self.input({"event": "pads", "pads": [dict(self.PAD)]})  # the pad's back
        self.tap("b")
        self.assertTrue(self.pump(lambda: self.backend.look_ == "menu"))
        self.assertTrue(self.pump(lambda: bt.session is None))
        self.assertEqual(la.menu_view()["focus"], 0)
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
        self.assertEqual(self.backend.views["hints"], [["×", "Select"]])
        self.backend.wrap(la.on_bt)({"event": "prompt", "id": 4, "request": "authorize_service",
                                     "address": "1C:A0:B8:00:00:01", "name": "Wireless Controller"})
        self.assertEqual(self.backend.views["buttons"], {"A": "×", "B": "○"})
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
        self.assertEqual([k for k, _ in la.lib_items()],
                         [("cart", "hang.wasc"), ("cart", "probe.wasc"), ("controllers",), ("settings",)])
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.logged("launch_sent")))
        self.assertEqual(self.logged("launch_press")[-1]["cart"], "probe.wasc")
        self.assertEqual(len(self.logged("library_unsupported")), 1)
        self.shot("legacy")

    def test_a_name_that_cant_be_drawn(self):
        la = self.ready()
        bad = {"id": "badbadbadbadbad0", "name": "Evil\x00Game\ud800\x1b[2J", "state": "installed",
               "url": "http://[::1/evil.wasc", "notes": ["a note with a \x00 in it"], "version": "1\x00"}
        la.games.insert(0, bad)
        la.lib_key = ("game", bad["id"])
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
        clear_of_hints("players")

        la.open_game(la.games[0]["id"])
        self.assertTrue(self.pump(lambda: "save" in la.page_rec))
        la.page_rec = dict(
            la.page_rec, name=long + " " + long, state="failed", version="1.0-" + "x" * 80, players=4,
            net_domains=[f"api{i}.{'sub' * 12}.example" for i in range(8)],
            url="http://x.example/" + "path/" * 60 + "game.wasc",
            error={"kind": "publisher_unavailable", "detail": "HTTP 503 " + "y" * 200},
            notes=[long + " " + long + " " + long, "players is 9 in the manifest"],
            stubbed_gl=["glBlitFramebuffer", "glTexStorage3D", "glDrawBuffers", "glReadBuffer", "glFenceSync"],
            has_save=True, save={"state": "saved", "last_saved": time.time()})
        clear_of_hints("about")
        details = clear_of_hints("details")
        self.assertIn("Network", [it.property("text") for it, _ in details], "the facts are still there")

        # The most buttons a page has: installed, save data, and a game that
        # asks for the network with no answer yet (Allow and Deny both).
        la.page_rec = dict(la.page_rec, state="installed", error=None, network=None)
        self.assertEqual(len(la.page_actions()), 7)
        la.page_idx, la.page_sel = 6, None
        buttons = clear_of_hints("buttons")
        labels = [it.property("text") for it, _ in buttons if it.property("text")]
        self.assertEqual(labels, [a[0] for a in la.page_actions()])
        boxes = sorted((self.box(it) for it in self.item("buttons").childItems()
                        if it.objectName() == "pageButton"), key=lambda b: b[1])
        self.assertEqual(len(boxes), 7)
        self.assertTrue(all(a[3] <= b[1] for a, b in zip(boxes, boxes[1:])), f"buttons overlap: {boxes}")
        self.shot("game-most-buttons")

        la.close_game()
        la.open_controllers()
        la.bt_pads = [{"address": f"AA:{i:02X}", "name": long, "connected": i % 2 == 0, "battery": 50 + i}
                      for i in range(9)]
        la.ctl_sel = len(la.controller_items()) - 1  # Back, the last row
        drawn = clear_of_hints("ctlList")
        menu = self.box(self.item("ctlList"))
        focus = self.box(self.item("menuHighlight"))
        self.assertTrue(menu[1] <= focus[1] and focus[3] <= menu[3], "the focused row is in view")
        rows = {}
        for it, b in drawn:
            if it.objectName() in ("menuLabel", "menuDetail"):
                rows.setdefault(it.parentItem().y(), {})[it.objectName()] = b
        self.assertTrue(any("menuDetail" in r for r in rows.values()))
        for r in rows.values():
            if "menuDetail" in r:
                self.assertLessEqual(r["menuLabel"][2], r["menuDetail"][0], "a name runs into its battery")
        clear_of_hints("ctlPlayers")

        # The pairing screen at its fullest: four players and four more
        # pairing, every name as long as can be.
        self.assertTrue(la.open_pairing("menu"))
        for i in range(4):
            la.pair_pads[f"AA:00:00:00:00:{i:02X}"] = {"n": i, "name": long, "state": "failed", "reason": ""}
        drawn = clear_of_hints("pairRows")
        self.assertEqual(len([it for it in self.item("pairRows").childItems() if it.objectName() == "pairRow"]), 8)
        self.shot("pairing-full")

    def test_a_cover_with_wide_stripes_still_shows_them(self):
        """zz022's cover has the widest stripes for its gap (28/256 and
        12/256 of the tile): both its colours show, not one plain block."""
        la = self.ready()
        spec = lib.cover("zz022", "Wide")
        self.assertEqual((spec["stripe_w"], spec["gap"]), (28, 12))
        la.games.insert(0, {"id": "zz022", "name": "Wide", "state": "installed", "last_played": time.time()})
        la.lib_key = ("game", "zz022")
        img = self.draw()
        seen = {"bg": 0, "stripe": 0}
        for x in range(140, 230, 3):  # the tile's top left, clear of its initials
            for y in range(244, 330, 3):
                c = img.pixelColor(x, y)
                for k in seen:
                    if sum(abs(a - b) for a, b in zip((c.red(), c.green(), c.blue()), spec[k])) < 12:
                        seen[k] += 1
        self.assertGreater(seen["bg"], 30, seen)
        self.assertGreater(seen["stripe"], 30, seen)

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
        self.assertEqual(self.backend.views["libFocus"], 1)
        self.tap("right")
        self.assertEqual(self.backend.views["libFocus"], 2)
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
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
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
        self.assertTrue(self.pump(lambda: la.state == "paused" and self.backend.look_ == "menu"))
        self.fake_call({"cmd": "force_quit"})

    def test_hours_of_play_level_off(self):
        """What the soak does for hours, in cycles: a launch, Home and
        Resume, Home and Browse library and Resume from the game's page,
        Quit or Force quit, now and then a pad unplugged and plugged back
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
            wait(lambda: la.state == "paused" and b.look_ == "menu" and not b.frozen_, "the Home menu")

        def in_front():
            wait(lambda: la.state == "running" and b.frozen_, "the game in front")

        def cycle(i):
            self.fake_call({"cmd": "launch", "game": games[i % len(games)]})
            in_front()
            home()
            self.tap("a")  # Resume
            in_front()
            home()
            self.menu_to("Browse library")
            self.tap("a")
            wait(lambda: b.look_ == "content" and la.screen == "library", "the library")
            self.tap("a")  # the paused game's page
            self.tap("a")  # Resume
            in_front()
            home()
            self.menu_to("Force quit" if i % 2 else "Quit to library")
            self.tap("a")
            wait(lambda: la.state == "idle" and la.look() == "content", "back in the library")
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


if __name__ == "__main__":
    unittest.main()
