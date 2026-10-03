#!/usr/bin/env python3
"""The dev console (milestone 008, tasks 1 and 2), seen and driven only
through VNC from the Mac, the way Screen Sharing does: dev/rfb.py reads
frames and types.

  - The launcher's library is on screen after up, to dev/rfb.py and to a
    client that opens the way Screen Sharing does.
  - Enter on the probe's tile starts it, and its frame is on screen; the
    keyboard is the game's pad 0.
  - Home from the keyboard over a game: F1 opens the Home menu and Enter
    resumes; Escape opens it too, and Escape (back) resumes; F1 in the
    menu resumes (the launcher's own key: labwc's keybinds skip it).
  - labwc's default keys (Alt-F4, Alt-Tab) do nothing to the game.
  - Quit to library from the menu.
  - The state volume outlives the container: docker stop quits the game
    with a save, and after up the save, the logs and the library's place
    are still there, and the game plays on from its save.

Needs Docker and the couchmix-dev image (dev/Dockerfile says how to build
it); skips without them. From the repo root, with the Mac's own python3:

  python3 -m unittest discover -s dev/tests -v

Each class runs its own container and volume (couchmix-dev-test*), on a
free port, and removes both after. COUCHMIX_DEV_SHOTS=<dir> saves the
frames it checks as PNGs.
"""

import os
import struct
import time
import unittest

from devconsole import REPO, Console, have_image, rfb
from test_vnc_proxy import ScreenSharingLike

SHOTS = os.environ.get("COUCHMIX_DEV_SHOTS")

# What the screens are made of. probe.zig draws on (16, 16, 32), a bar
# that moves every frame, and a cell per button, lit while it's down.
PROBE_BG = (16, 16, 32)
PROBE_BAR = (80, 220, 120)
PROBE_LIT = (255, 200, 40)
# The launcher's colors (launcher/qml/Main.qml): text, the focused row's
# amber, and a background that's a gradient between cBgTop and cBg.
FG = (235, 235, 240)
ACCENT = (255, 196, 64)
WHITE = (255, 255, 255)


def launcher_bg(c):
    r, g, b = c
    return 17 <= r <= 27 and 19 <= g <= 31 and 27 <= b <= 44


def is_probe(f):
    return f.share(lambda c: c == PROBE_BG) > 0.5 and f.share(lambda c: c == PROBE_BAR) > 0


def is_library(f):
    """The library as a fresh console has it: the Couchmix title, the
    first tile focused (a white ring), and the launcher's background where
    there's nothing (the bottom right)."""
    w, h = f.width, f.height
    sx, sy = w / 1920, h / 1080  # laid out for 1080p, scaled
    title = f.crop(int(120 * sx), int(50 * sy), int(310 * sx), int(60 * sy))
    tile = f.crop(int(100 * sx), int(205 * sy), int(300 * sx), int(300 * sy))
    empty = f.crop(int(1500 * sx), int(620 * sy), int(380 * sx), int(320 * sy))
    return (title.share(lambda c: c == FG, 1) > 0.02 and tile.share(lambda c: c == WHITE, 1) > 0.01
            and empty.share(launcher_bg, 2) > 0.99 and f.share(lambda c: c == PROBE_BG) < 0.05)


def is_menu(f):
    """The Home menu: its focused row in amber over the dimmed game."""
    right = f.crop(f.width * 2 // 3, 0, f.width // 3, f.height)
    dark = right.share(lambda c: max(c) < 24, 2) > 0.9
    return f.share(lambda c: c == ACCENT) > 0.01 and dark


def bar_x(f):
    """Where the probe's moving bar is, by its color along its row."""
    y = int(f.height * (180 - 24 + 8) / 180)
    row = f.crop(0, y, f.width, 1)
    xs = [x for x in range(f.width) if row.pixel(x, 0) == PROBE_BAR]
    return xs[0] if xs else None


def lit(f):
    return f.share(lambda c: c == PROBE_LIT, 2)


def need_image(cls):
    return unittest.skipUnless(have_image(), "needs Docker and the couchmix-dev image (see dev/Dockerfile)")(cls)


class Base(unittest.TestCase):
    name = "couchmix-dev-test"

    @classmethod
    def setUpClass(cls):
        cls.con = Console(cls.name, cls.name + "-state")
        cls.con.kill()
        cls.con.drop_volume()

    @classmethod
    def tearDownClass(cls):
        cls.con.kill()
        cls.con.drop_volume()

    def shot(self, f, name):
        if SHOTS and f is not None:
            os.makedirs(SHOTS, exist_ok=True)
            f.save(os.path.join(SHOTS, f"{self.name}-{name}.png"))

    def see(self, pred, name, timeout=10.0):
        """Wait for a frame pred accepts; fail with the last one saved."""
        f = self.vnc.wait(pred, timeout=timeout, every=0.05)
        self.shot(f or self.vnc.last, name)
        self.assertIsNotNone(f, f"{name}: not on screen after {timeout}s"
                                f"{' (last frame in ' + SHOTS + ')' if SHOTS else ''}")
        return f

    def wait_log(self, name, pred, since, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hits = [e for e in self.con.jsonl(name, since) if pred(e)]
            if hits:
                return hits
            time.sleep(0.1)
        return []


@need_image
class Keyboard(Base):
    """One console for the whole flow, in order."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.con.seed("probe.wasc")
        cls.con.up()
        cls.vnc = cls.con.vnc()

    @classmethod
    def tearDownClass(cls):
        cls.vnc.close()
        super().tearDownClass()

    def test_1_the_library_is_on_screen(self):
        f = self.see(is_library, "library", timeout=30)
        self.assertEqual((f.width, f.height), (1920, 1080))

    def test_1_screen_sharing_gets_in(self):
        """Opened the way Screen Sharing opens (RFB 3.3, VNC authentication,
        ZRLE wanted): through vnc-proxy, a whole frame in raw."""
        self.see(is_library, "library", timeout=30)
        c = ScreenSharingLike(self.con.port)
        try:
            c.handshake()
            self.assertEqual(c.first_update(), [(0, 0, 1920, 1080, 0)])
        finally:
            c.close()
        rgb = bytearray(1920 * 1080 * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = c.pixels[2::4], c.pixels[1::4], c.pixels[0::4]
        f = rfb.Frame(1920, 1080, bytes(rgb))
        self.shot(f, "screen-sharing")
        self.assertTrue(is_library(f))

    def test_2_enter_plays_the_probe_and_the_keyboard_is_pad_0(self):
        self.see(is_library, "library", timeout=30)
        since = self.con.clock()
        self.vnc.tap("Return")
        self.see(is_probe, "probe")
        self.assertTrue(self.wait_log("events.jsonl", lambda e: e.get("kind") == "first_frame", since))
        self.assertEqual(self.con.sup("status")["state"], "running")
        # Z is A, held: its cell lights, and goes out on release.
        self.vnc.key("z", True)
        self.see(lambda f: is_probe(f) and lit(f) > 0, "probe-a-held", timeout=3)
        self.vnc.key("z", False)
        self.see(lambda f: is_probe(f) and lit(f) == 0, "probe-a-released", timeout=3)

    def test_3_f1_opens_the_home_menu_and_enter_resumes(self):
        self.see(is_probe, "probe")
        since = self.con.clock()
        self.vnc.tap("F1")
        self.see(is_menu, "f1-menu")
        home = self.wait_log("events.jsonl", lambda e: e.get("kind") == "cmd" and e.get("cmd") == "home", since)
        self.assertEqual(home[0].get("via"), "keyboard", "Home came from labwc's keybind")
        self.assertEqual(self.con.sup("status")["state"], "paused")
        self.vnc.tap("Return")
        self.see(is_probe, "enter-resumed")
        self.assertEqual(self.con.sup("status")["state"], "running")
        self.assert_moving()

    def test_4_escape_is_home_over_the_game_and_back_in_the_menu(self):
        self.see(is_probe, "probe")
        self.vnc.tap("Escape")
        self.see(is_menu, "escape-menu")
        self.vnc.tap("Escape")
        self.see(is_probe, "escape-resumed")
        self.assert_moving()
        self.assertEqual(self.con.sup("status")["state"], "running", "Escape didn't quit the game")

    def test_5_f1_in_the_menu_resumes(self):
        self.see(is_probe, "probe")
        self.vnc.tap("F1")
        self.see(is_menu, "f1-menu-again")
        since = self.con.clock()
        self.vnc.tap("F1")
        self.see(is_probe, "f1-resumed")
        # The launcher had the key, not labwc's keybind.
        self.assertTrue(self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "home_press"
                                      and e.get("source") == "keyboard" and e.get("state") == "paused", since))
        cmds = [e["cmd"] for e in self.con.jsonl("events.jsonl", since) if e.get("kind") == "cmd"]
        self.assertIn("resume", cmds)
        self.assertNotIn("home", cmds)

    def test_6_no_labwc_default_keys_over_the_game(self):
        """labwc loads its default keybinds when a config has none, or (it
        turns out) has a <default> element: then Alt-F4 closes the game
        and Alt-Tab switches windows."""
        self.see(is_probe, "probe")
        for mod, key in (("Alt_L", "F4"), ("Alt_L", "Tab")):
            self.vnc.key(mod, True)
            self.vnc.tap(key)
            self.vnc.key(mod, False)
        time.sleep(0.5)
        self.see(is_probe, "after-alt-keys")
        self.assertEqual(self.con.sup("status")["state"], "running")

    def test_7_quit_to_library_from_the_menu(self):
        self.see(is_probe, "probe")
        self.vnc.tap("F1")
        self.see(is_menu, "menu-for-quit")
        for _ in range(3):  # Resume, Browse library, Restart game, Quit to library
            self.vnc.tap("Down")
            time.sleep(0.15)
        self.vnc.tap("Return")
        self.see(is_library, "library-after-quit")
        self.assertEqual(self.con.sup("status")["state"], "idle")

    def assert_moving(self):
        """The bar moves: the game runs, it isn't a frozen picture."""
        a = bar_x(self.vnc.frame())
        time.sleep(0.3)
        b = bar_x(self.vnc.frame())
        self.assertIsNotNone(a)
        self.assertNotEqual(a, b)


@need_image
class Clipboard(Base):
    """The Mac's clipboard into Add a game: a viewer sends its clipboard
    as ClientCutText, wayvnc puts it on the Wayland clipboard, and Ctrl+V
    in the launcher pastes it."""
    name = "couchmix-dev-test-c"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.con.up()
        cls.vnc = cls.con.vnc()

    @classmethod
    def tearDownClass(cls):
        cls.vnc.close()
        super().tearDownClass()

    def test_paste_a_url_into_add_a_game(self):
        self.see(is_library, "library", timeout=30)
        since = self.con.clock()
        self.vnc.tap("Return")  # no games: the first tile is Add a game
        self.assertTrue(self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "add_open", since))
        url = "https://example.com/games/from-the-mac.wasc"
        self.vnc.cut(url)
        time.sleep(0.3)
        self.vnc.key("Control_L", True)
        self.vnc.tap("v")
        self.vnc.key("Control_L", False)
        pasted = self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "paste", since)
        self.assertEqual(pasted[0]["chars"], len(url))
        self.vnc.tap("Return")
        add = self.wait_log("events.jsonl", lambda e: e.get("kind") == "cmd" and e.get("cmd") == "add", since)
        self.assertEqual(add[0]["url"], url)


@need_image
class Persistence(Base):
    """savecart (the wasmcart fixture) writes a counter into its save every
    frame. The runner saves only every 10 s and on exit, so a save that's
    there right after docker stop was written by the stop."""
    name = "couchmix-dev-test-p"
    SAVE = "/home/couch/couchmix/saves/default/dev-savecart.sav"

    def counter(self):
        data = self.con.read(self.SAVE)
        self.assertIsNotNone(data, "no save")
        magic, n = struct.unpack("<II", data)
        self.assertEqual(magic, 0x5A5EDA7A)
        return n

    def play(self, seconds):
        self.assertTrue(self.con.sup("launch", cart="savecart.wasc")["ok"])
        deadline = time.monotonic() + 15
        while self.con.sup("status")["state"] != "running":
            self.assertLess(time.monotonic(), deadline, "savecart never ran")
            time.sleep(0.1)
        time.sleep(seconds)

    def test_down_and_up_keep_the_state(self):
        con = self.con
        con.up()
        con.copy_in(os.path.join(REPO, "spike/tests/fixtures/savecart.wasc"), "/home/couch/couchmix/carts/")
        self.play(1.5)
        took = con.down()
        self.assertLess(took, 10, "docker stop waited out its timeout")
        con.up()
        first = self.counter()
        self.assertGreater(first, 30, "the stop saved about 1.5 s of frames")
        runs = con.exec("ls", "/home/couch/couchmix/results/runs").stdout.split()
        self.assertTrue(any(r.endswith("-savecart.log") for r in runs), runs)
        self.assertTrue(any(e.get("kind") == "terminated" and e.get("cart") == "savecart.wasc"
                            for e in con.jsonl("events.jsonl")), "the last session's events are kept")
        self.assertIsNotNone(con.read("/home/couch/couchmix/launcher-state.json"))
        # It plays on from the save, not from zero.
        self.play(1.0)
        self.assertTrue(con.sup("quit")["ok"])
        deadline = time.monotonic() + 10
        while con.sup("status")["state"] != "idle":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.1)
        self.assertGreater(self.counter(), first + 30)

    def test_down_saves_a_game_paused_with_sigstop(self):
        # The bench's sigstop checks leave the supervisor in that mode, and
        # a stopped runner holds its SIGTERM until something continues it.
        con = self.con
        con.kill()
        con.drop_volume()
        con.up()
        con.copy_in(os.path.join(REPO, "spike/tests/fixtures/savecart.wasc"), "/home/couch/couchmix/carts/")
        self.assertTrue(con.sup("set_pause_mode", mode="sigstop")["ok"])
        self.play(1.5)
        self.assertTrue(con.sup("home")["ok"])
        took = con.down()
        con.up()
        self.assertGreater(self.counter(), 30, "the stop continued the paused game, and it saved")
        self.assertLess(took, 5, "the game ended at once")


if __name__ == "__main__":
    unittest.main()
