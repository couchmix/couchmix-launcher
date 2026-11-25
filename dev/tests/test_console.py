#!/usr/bin/env python3
"""The dev console (milestone 008, tasks 1 and 2), seen and driven only
through VNC from the Mac, the way Screen Sharing does: dev/rfb.py reads
frames and types.

  - The launcher's library is on screen after up, to dev/rfb.py and to a
    client that opens the way Screen Sharing does.
  - Enter on the probe's tile starts it, and its frame is on screen; the
    keyboard is the game's pad 0.
  - Home from the keyboard over a game: F1 suspends it and shows home,
    the game's tile first, and Enter resumes; Escape is Home too, and
    Escape (back) on home leaves the game suspended; F1 on home resumes
    (the launcher's own key: labwc's keybinds skip it).
  - labwc's default keys (Alt-F4, Alt-Tab) do nothing to the game.
  - Close game from its Options menu (F3, Start on a pad).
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
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import scratch
from devconsole import IMAGE, REPO, Console, have_image, rfb
from test_vnc_proxy import ScreenSharingLike

SHOTS = os.environ.get("COUCHMIX_DEV_SHOTS")

# What the screens are made of. The probe (console/carts) draws on (16, 16,
# 32), a bar that moves every frame, and a cell per button, lit while it's
# down.
PROBE_BG = (16, 16, 32)
PROBE_BAR = (80, 220, 120)
PROBE_LIT = (255, 200, 40)
# The launcher's room palettes across day and night scenes
# (couchmix_launcher/theme.py): light and dark grounds, text inks and
# focused row/card fills.
GROUNDS = ((244, 244, 241), (18, 19, 22))
TEXT_LIGHT = (25, 25, 21)
TEXT_DARK = (245, 245, 244)
FOCUS_TINTS = ((255, 210, 168), (159, 222, 255), (96, 49, 33), (56, 242, 222))


def near(ref, tol=3):
    return lambda c: all(abs(a - b) <= tol for a, b in zip(c, ref))


def is_text(c):
    return near(TEXT_LIGHT, 8)(c) or near(TEXT_DARK, 12)(c)


def is_ground(c):
    return any(near(g, 3)(c) for g in GROUNDS)


def is_focus_tint(c):
    return any(near(t, 4)(c) for t in FOCUS_TINTS)


def is_home(f):
    """Home (launcher/qml/BrowseShelves.qml and TopBar.qml), laid out for
    1080p and scaled: TopBar's "Home" heading at the top left and the
    "Continue Playing" shelf heading inside the glass pane. All games has no
    shelf heading at the top of the pane; a modal over home dims TopBar."""
    u = min(f.height / 1080, f.width / 1920)
    mark = f.crop(int(120 * u), int(45 * u), int(115 * u), int(42 * u))
    shelf = f.crop(int(120 * u), int(162 * u), int(280 * u), int(34 * u))
    return mark.share(is_text, 1) > 0.05 and shelf.share(is_text, 1) > 0.04 and not is_options(f)


def is_library(f):
    """The library as a fresh console has it: home, nothing suspended."""
    return is_home(f) and not suspended(f)


def suspended(f):
    """The Suspended badge (Tile.qml), a ground-coloured pill at the first
    shelf tile's top left."""
    u = min(f.height / 1080, f.width / 1920)
    pill = f.crop(int(140 * u), int(240 * u), int(175 * u), int(32 * u))
    return pill.share(is_ground, 1) > 0.45


def is_menu(f):
    """Home over the suspended game: Home suspends it and shows home, its
    tile first and focused, with the Suspended badge."""
    return is_home(f) and suspended(f)


def is_options(f):
    """The Options menu beside the first shelf tile (BrowseShelves.qml +
    OptionsMenu.qml): its focused row filled with focusTint, TopBar dimmed
    behind ModalBackdrop."""
    u = min(f.height / 1080, f.width / 1920)
    row = f.crop(int(470 * u), int(276 * u), int(420 * u), int(12 * u))
    mark = f.crop(int(120 * u), int(45 * u), int(115 * u), int(42 * u))
    return row.share(is_focus_tint, 1) > 0.8 and mark.share(is_text, 1) < 0.01


def is_probe(f):
    return f.share(lambda c: c == PROBE_BG) > 0.5 and f.share(lambda c: c == PROBE_BAR) > 0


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
        cls.con.seed("probe.cmx")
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

    def test_3_f1_suspends_the_game_and_enter_resumes(self):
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

    def test_4_escape_is_home_over_the_game_and_back_on_home(self):
        self.see(is_probe, "probe")
        self.vnc.tap("Escape")
        self.see(is_menu, "escape-menu")
        self.assertEqual(self.con.sup("status")["state"], "paused")
        # Back on home does nothing: the game stays suspended, not quit.
        since = self.con.clock()
        self.vnc.tap("Escape")
        time.sleep(0.5)
        self.see(is_menu, "escape-on-home")
        self.assertEqual(self.con.sup("status")["state"], "paused", "Escape on home did something")
        cmds = [e["cmd"] for e in self.con.jsonl("events.jsonl", since) if e.get("kind") == "cmd"]
        self.assertEqual([c for c in cmds if c != "status"], [])
        self.vnc.tap("Return")
        self.see(is_probe, "escape-resumed")
        self.assert_moving()
        self.assertEqual(self.con.sup("status")["state"], "running")

    def test_5_f1_on_home_resumes(self):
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

    def test_7_close_game_from_its_options(self):
        self.see(is_probe, "probe")
        self.vnc.tap("F1")
        self.see(is_menu, "menu-for-close")
        self.vnc.tap("F3")  # Options: Close game is first
        self.see(is_options, "options")
        self.vnc.tap("Return")
        self.see(is_library, "library-after-close")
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
        self.vnc.tap("Return")  # no games: Continue Playing's one card is All games
        self.assertTrue(self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "screen"
                                      and e.get("screen") == "all", since))
        self.vnc.tap("Return")  # and All games' one tile opens Add a game's source chooser
        self.assertTrue(self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "screen"
                                      and e.get("screen") == "add", since))
        self.vnc.tap("Down")
        self.vnc.tap("Down")  # Enter a game link (ADD_SOURCES[2])
        self.vnc.tap("Return")
        self.assertTrue(self.wait_log("launcher.jsonl", lambda e: e.get("kind") == "add_open", since))
        url = "https://example.com/games/from-the-mac.cmx"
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
    """The scratch game (scratch.py) counts frames, and writes its save only
    as it quits, so a save that's there right after docker stop was
    written by the stop."""
    name = "couchmix-dev-test-p"
    SAVE = "/home/couch/couchmix/saves/default/dev-scratch/" + scratch.SAVE_FILE

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Built in the dev image as couchmix-dev's tests build it, and
        # packed here as couchmix-dev packs it.
        cls.tmp = tempfile.mkdtemp(prefix="couchmix-dev-test-p-")
        scratch.make(cls.tmp, "3050c0")
        subprocess.run(scratch.build_command(IMAGE), shell=True, cwd=cls.tmp, check=True, capture_output=True,
                       timeout=120)
        sys.path.insert(0, os.path.join(REPO, "console"))
        from runner import pack
        cls.cart = os.path.join(cls.tmp, "scratch.cmx")
        pack.pack(os.path.join(cls.tmp, "out", "scratch"), cls.cart)

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def counter(self):
        n = scratch.read_save(self.con.read(self.SAVE))
        self.assertIsNotNone(n, "no save")
        return n

    def play(self, seconds):
        self.assertTrue(self.con.sup("launch", cart="scratch.cmx")["ok"])
        deadline = time.monotonic() + 15
        while self.con.sup("status")["state"] != "running":
            self.assertLess(time.monotonic(), deadline, "scratch never ran")
            time.sleep(0.1)
        time.sleep(seconds)

    def test_down_and_up_keep_the_state(self):
        con = self.con
        con.up()
        con.copy_in(self.cart, "/home/couch/couchmix/carts/")
        self.play(1.5)
        took = con.down()
        self.assertLess(took, 10, "docker stop waited out its timeout")
        con.up()
        first = self.counter()
        self.assertGreater(first, 30, "the stop saved about 1.5 s of frames")
        runs = con.exec("ls", "/home/couch/couchmix/results/runs").stdout.split()
        self.assertTrue(any(r.endswith("-scratch.log") for r in runs), runs)
        self.assertTrue(any(e.get("kind") == "terminated" and e.get("cart") == "scratch.cmx"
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
        # a stopped game holds its SIGTERM until something continues it.
        con = self.con
        con.kill()
        con.drop_volume()
        con.up()
        con.copy_in(self.cart, "/home/couch/couchmix/carts/")
        self.assertTrue(con.sup("set_pause_mode", mode="sigstop")["ok"])
        self.play(1.5)
        self.assertTrue(con.sup("home")["ok"])
        took = con.down()
        con.up()
        self.assertGreater(self.counter(), 30, "the stop continued the paused game, and it saved")
        self.assertLess(took, 5, "the game ended at once")


if __name__ == "__main__":
    unittest.main()
