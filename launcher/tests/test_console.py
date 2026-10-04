#!/usr/bin/env python3
"""Unit tests for couchmix_launcher/console.py: the launcher's logic, with
fake sockets and timers. Standard library only, so they run anywhere:

  python3 -m unittest tests.test_console      (from launcher/)
"""

import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from couchmix_launcher import library_ui as lib  # noqa: E402
from couchmix_launcher import osk  # noqa: E402
from couchmix_launcher.console import COLS, TOASTS_KEPT, Console, safe  # noqa: E402
from couchmix_launcher.log import Log  # noqa: E402

NOW = 1_800_000_000.0


class Sock:
    def __init__(self, up=True):
        self.up = up
        self.sent = []

    def send(self, **msg):
        if not self.up:
            return False
        self.sent.append(msg)
        return True

    def cmds(self):
        return [m["cmd"] for m in self.sent]

    def last(self, cmd):
        return next((m for m in reversed(self.sent) if m["cmd"] == cmd), None)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def game(gid, name, state="installed", **kw):
    return {"id": gid, "name": name, "state": state, "url": f"https://x.example/{gid}.wasc", **kw}


GAMES = [
    game("a1", "Alpha", last_played=NOW - 100),
    game("b2", "Beta", state="not_installed", added=NOW - 50),
    game("c3", "Gamma", state="downloading", added=NOW - 10),
    game("d4", "Delta", state="failed", error={"kind": "not_found", "detail": "HTTP 404"}),
]


class Base(unittest.TestCase):
    def setUp(self):
        self.sup, self.inp, self.bt = Sock(), Sock(), Sock()
        self.logged = []
        self.timers = []
        self.clock = Clock()
        self.c = Console(self.sup, self.inp, self.bt, self.log, self.timer, clock=self.clock)

    def log(self, kind, **fields):
        self.logged.append({"kind": kind, **fields})

    def timer(self, seconds, fn):
        self.timers.append((self.clock() + seconds, fn))

    def advance(self, seconds):
        self.clock.t += seconds
        due = [t for t in self.timers if t[0] <= self.clock()]
        self.timers = [t for t in self.timers if t[0] > self.clock()]
        for _, fn in due:
            fn()

    def kinds(self, kind):
        return [r for r in self.logged if r["kind"] == kind]

    def connect(self, games=GAMES, carts=(), state="idle"):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "list", "ok": True, "carts": list(carts)})
        c.on_sup({"reply_to": "status", "ok": True, "state": state})
        c.on_sup({"reply_to": "library", "ok": True, "games": [dict(g) for g in games]})
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"}]})
        return c

    def press(self, *actions):
        for a in actions:
            self.c.press(a, "pad0")


class Look(Base):
    def test_clear_until_the_supervisor_says_whats_in_front(self):
        self.assertEqual(self.c.look(), "clear")
        self.c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        self.assertEqual(self.c.look(), "content")

    def test_clear_under_a_running_game(self):
        self.c.on_sup({"reply_to": "status", "ok": True, "state": "running", "game": "a1"})
        self.assertEqual(self.c.look(), "clear")

    def test_no_supervisor_shows_the_library_after_a_while(self):
        self.advance(1.0)
        self.assertEqual(self.c.look(), "clear")
        self.advance(1.0)
        self.assertEqual(self.c.look(), "content")
        self.assertTrue(self.kinds("state_unknown"))

    def test_paused_is_the_menu(self):
        self.connect()
        self.c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(self.c.look(), "menu")
        self.assertEqual(self.c.menu_view()["name"], "Alpha")


class Library(Base):
    def test_recently_played_first_then_add_controllers_and_settings(self):
        c = self.connect(carts=["probe.wasc"])
        keys = [k for k, _ in c.lib_items()]
        self.assertEqual(keys[0], ("game", "a1"))
        self.assertEqual(keys[-4:], [("cart", "probe.wasc"), ("add",), ("controllers",), ("settings",)])
        tiles = c.tiles()
        self.assertEqual([t["key"] for t in tiles][-3:], ["add", "controllers", "settings"])
        self.assertEqual(tiles[0]["status"], "")  # installed says nothing
        self.assertEqual(next(t for t in tiles if t["key"] == "game:d4")["status"], "Download failed")
        self.assertEqual(next(t for t in tiles if t["key"] == "controllers")["status"], "1 connected")
        cover = tiles[0]["cover"]
        self.assertRegex(cover["bg"], r"^#[0-9a-f]{6}$")
        self.assertEqual(cover["initials"], "A")

    def test_grid_moves(self):
        games = [game(f"g{i}", f"Game {i}") for i in range(7)]
        c = self.connect(games=games)  # 7 games, Add, Controllers, Settings: two rows of five
        self.press("left")
        self.assertEqual(c.lib_index(), 0)
        self.press("right", "right")
        self.assertEqual(c.lib_index(), 2)
        self.press("down")
        self.assertEqual(c.lib_index(), 2 + COLS)
        self.press("down")  # no row below
        self.assertEqual(c.lib_index(), 2 + COLS)
        self.press("up")
        self.assertEqual(c.lib_index(), 2)
        self.press("right", "right", "right")  # into the next row
        self.assertEqual(c.lib_index(), 5)
        moved = self.kinds("focus_moved")[-1]
        self.assertEqual((moved["screen"], moved["from"], moved["to"]), ("library", 4, 5))

    def test_down_onto_a_short_last_row(self):
        games = [game(f"g{i}", f"Game {i}") for i in range(5)]
        c = self.connect(games=games)  # 5 games + 3: the last row has three
        self.press("right", "right", "right", "right", "down")
        self.assertEqual(c.lib_index(), 7, "the last tile, under the end of the row")

    def test_focus_follows_the_game_when_the_order_changes(self):
        c = self.connect()
        self.press("right")  # Gamma, the most recently added
        self.assertEqual(c.lib_items()[c.lib_index()][0], ("game", "c3"))
        played = [dict(g) for g in GAMES]
        played[2]["last_played"] = NOW
        c.on_sup({"reply_to": "library", "ok": True, "games": played})
        self.assertEqual(c.lib_index(), 0)
        self.assertEqual(c.lib_items()[0][0], ("game", "c3"))

    def test_empty_library(self):
        c = self.connect(games=[])
        self.assertTrue(c.header_view()["empty"])
        self.assertEqual([k for k, _ in c.lib_items()], [("add",), ("controllers",), ("settings",)])
        self.press("confirm")
        self.assertEqual(c.screen, "add")

    def test_a_pushed_cart_gets_a_tile_at_once(self):
        c = self.connect(carts=["probe.wasc"])
        self.sup.sent.clear()
        c.on_sup({"event": "carts_changed"})
        self.assertEqual(self.sup.cmds(), ["list"])
        c.on_sup({"reply_to": "list", "ok": True, "carts": ["mygame.wasc", "probe.wasc"]})
        self.assertIn(("cart", "mygame.wasc"), [k for k, _ in c.lib_items()])

    def test_a_supervisor_without_a_library(self):
        c = self.c
        c.on_sup_up()
        c.on_sup({"reply_to": "list", "ok": True, "carts": ["hang.wasc", "probe.wasc"]})
        c.on_sup({"reply_to": "status", "ok": True, "state": "idle"})
        c.on_sup({"reply_to": "library", "ok": False, "error": "unknown command 'library'"})
        self.assertIs(c.has_library, False)
        self.assertEqual([k for k, _ in c.lib_items()],
                         [("cart", "hang.wasc"), ("cart", "probe.wasc"), ("controllers",), ("settings",)])
        self.press("right", "confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "cart": "probe.wasc"})
        self.assertEqual(len(self.kinds("library_unsupported")), 1)

    def test_storage_and_connection_in_the_header(self):
        c = self.connect()
        c.on_sup({"reply_to": "storage", "ok": True, "free": 41_200_000_000})
        self.assertEqual(c.header_view()["status"], "41.2 GB free")
        self.sup.up = False
        c.on_sup_down()
        self.assertEqual(c.header_view(), {"status": "Waiting for the console...", "connected": False,
                                           "empty": False})


class GamePage(Base):
    def open(self, gid):
        c = self.connect()
        c.lib_key = ("game", gid)
        self.press("confirm")
        self.assertEqual((c.screen, c.page), ("game", gid))
        self.assertEqual(self.sup.last("game"), {"cmd": "game", "id": gid})
        return c

    def test_the_page_says_what_the_record_says(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": True, "game": game(
            "a1", "Alpha", version="1.2", size=5_000_000, players=2, net_domains=["s.example"],
            save={"state": "saved", "last_saved": None}, has_save=True)})
        v, st = c.page_view(), c.page_status_view()
        self.assertEqual((v["name"], st["status"], st["tone"]), ("Alpha", "Ready to play.", "ok"))
        facts = {f["label"]: f["value"] for f in v["facts"]}
        self.assertEqual(facts["Version"], "1.2")
        self.assertEqual(facts["Players"], "Up to 2 players")
        self.assertEqual(facts["Network"], "s.example")
        self.assertEqual(facts["Save data"], "Save data")
        self.assertEqual(facts["Creator"], lib.NOT_PROVIDED)
        self.assertEqual(v["actions"], ["Play", "Uninstall", "Remove from library", "Clear save data", "Back"])
        self.assertEqual(st["progress"], -2.0)

    def test_unknown_until_downloaded(self):
        c = self.open("d4")
        v, st = c.page_view(), c.page_status_view()
        self.assertEqual((st["status"], st["detail"]), (lib.ERRORS["not_found"], "HTTP 404"))
        self.assertIn("Details", [f["label"] for f in v["facts"]])
        self.assertEqual(v["actions"][0], "Retry")

    def test_progress(self):
        c = self.open("c3")
        c.on_sup({"event": "download", "id": "c3", "state": "connecting"})
        self.assertEqual(c.page_status_view()["progress"], -1.0)
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 10, "total": 100})
        page = c.page_view()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 25, "total": 100})
        self.assertEqual(c.page_status_view()["progress"], 0.25)
        self.assertEqual(c.page_view(), page, "progress alone leaves the rest of the page as it was")
        self.assertEqual(next(t for t in c.tiles() if t["key"] == "game:c3")["progress"], 0.25)

    def test_buttons_wrap_and_back_returns_focus(self):
        c = self.open("a1")
        n = len(c.page_actions())
        self.press("up")
        self.assertEqual(c.page_index(), n - 1)
        self.press("down")
        self.assertEqual(c.page_index(), 0)
        self.press("back")
        self.assertEqual(c.screen, "library")
        self.assertEqual(c.lib_items()[c.lib_index()][0], ("game", "a1"))

    def test_confirm_before_uninstall_and_b_keeps_it(self):
        c = self.open("a1")
        self.press("down", "confirm")  # Uninstall
        self.assertEqual(c.dialog_view()["kind"], "confirm")
        self.assertEqual(c.dialog_view()["title"], "Uninstall Alpha?")
        self.assertEqual(c.hints()[0], ("A", "Yes"))
        self.press("back")
        self.assertEqual(c.dialog_view(), {})
        self.assertNotIn("uninstall", self.sup.cmds())
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.last("uninstall"), {"cmd": "uninstall", "id": "a1"})
        c.on_sup({"reply_to": "uninstall", "ok": True, "save_kept": True})
        self.assertEqual(c.toasts_said[-1], "Uninstalled Alpha. Its save data is kept.")

    def test_remove_goes_back_to_the_library(self):
        c = self.open("b2")
        self.press("down", "confirm", "confirm")  # Remove from library, yes
        c.on_sup({"reply_to": "remove", "ok": True})
        self.assertEqual(c.screen, "library")
        self.assertNotIn("b2", [g["id"] for g in c.games])

    def test_refused_command_says_why(self):
        c = self.open("b2")
        self.press("confirm")  # Download
        c.on_sup({"reply_to": "download", "ok": False, "error": "busy", "busy": "c3"})
        self.assertEqual(c.toasts_said[-1], "Gamma is downloading. Wait for it to finish, or cancel it first.")

    def test_play_anyway_after_repeated_failures(self):
        c = self.open("a1")
        c.on_sup({"event": "rejected", "game": "a1", "reason": "repeated_failures"})
        self.assertIn("Choose Play anyway", c.toasts_said[-1])
        self.assertEqual(c.page_view()["actions"][0], "Play anyway")
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "reset_failures")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})

    def test_a_game_that_left_the_library_closes_its_page(self):
        c = self.open("a1")
        c.on_sup({"reply_to": "game", "ok": False, "error": "no_such_game"})
        self.assertEqual(c.screen, "library")
        self.assertEqual(c.toasts_said[-1], "That game isn't in the library anymore.")


NETTY = game("n5", "Netty", version="1.0", players=1, net_domains=["scores.example", "chat.example"],
             network=None, last_played=NOW)


class Network(Base):
    """A game that asks for network domains: Allow and Deny on its page,
    and the question before its first Play."""

    def open(self, **kw):
        rec = dict(NETTY, **kw)
        c = self.connect(games=[rec] + GAMES)
        c.lib_key = ("game", "n5")
        self.press("confirm")
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(rec)})
        return c

    def labels(self):
        return [a[0] for a in self.c.page_actions()]

    def test_the_page_lists_the_domains_and_both_answers(self):
        c = self.open()
        facts = {f["label"]: f["value"] for f in c.page_view()["facts"]}
        self.assertEqual(facts["Network"], "scores.example, chat.example")
        self.assertEqual(facts["Network use"], "Asks the first time you play")
        self.assertEqual(self.labels(), ["Play", "Allow network", "Deny network", "Uninstall",
                                         "Remove from library", "Back"])

    def test_allow_then_deny_on_the_page(self):
        c = self.open()
        self.press("down", "confirm")  # Allow network
        self.assertEqual(self.sup.last("set_network"), {"cmd": "set_network", "id": "n5", "allow": True})
        self.assertEqual(self.labels(), ["Play", "Deny network", "Uninstall", "Remove from library", "Back"])
        self.assertEqual(self.labels()[c.page_index()], "Deny network", "the opposite takes the focus")
        facts = {f["label"]: f["value"] for f in c.page_view()["facts"]}
        self.assertEqual(facts["Network use"], "Allowed")
        self.assertEqual(c.games[0]["network"], "allow", "the library's copy too")
        c.on_sup({"reply_to": "set_network", "ok": True, "network": "allow"})
        self.assertEqual(c.toasts_said, [])
        self.press("confirm")  # Deny network
        self.assertEqual(self.sup.last("set_network"), {"cmd": "set_network", "id": "n5", "allow": False})
        self.assertEqual(self.labels(), ["Play", "Allow network", "Uninstall", "Remove from library", "Back"])
        self.assertEqual(self.labels()[c.page_index()], "Allow network")
        self.assertEqual({f["label"]: f["value"] for f in c.page_view()["facts"]}["Network use"],
                         "Not allowed. It plays offline.")

    def test_a_refused_answer_says_why_and_reloads(self):
        c = self.open()
        self.press("down", "confirm")
        n = self.sup.cmds().count("library")
        c.on_sup({"reply_to": "set_network", "ok": False, "error": "running", "detail": "quit the game first"})
        self.assertEqual(c.toasts_said[-1], "Quit the game first.")
        self.assertEqual(self.sup.cmds().count("library"), n + 1)
        self.assertEqual(self.sup.last("game"), {"cmd": "game", "id": "n5"})
        self.assertEqual(c.pending.get("set_network"), [])

    def test_the_first_play_asks_and_allow_launches_after_the_answer(self):
        c = self.open()
        self.press("confirm")  # Play
        d = c.dialog_view()
        self.assertEqual((d["kind"], d["title"], d["yes"], d["no"]),
                         ("network", "Let Netty use the network?", "Allow", "Not now"))
        self.assertIn("scores.example and chat.example", d["body"])
        self.assertIsNone(c.launch_cmd)
        self.assertNotIn("set_network", self.sup.cmds())
        self.assertEqual(c.look(), "content")
        self.press("down", "left")  # the dialog has only A and B
        self.assertTrue(c.dialog_view())
        self.press("confirm")  # Allow
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(self.sup.last("set_network"), {"cmd": "set_network", "id": "n5", "allow": True})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})
        c.send_launch("frame")
        cmds = self.sup.cmds()
        self.assertLess(cmds.index("set_network"), cmds.index("launch"), "the answer goes first")
        self.assertEqual(self.kinds("network_answer")[-1], {"kind": "network_answer", "id": "n5", "allow": True})

    def test_not_now_plays_offline_and_isnt_asked_again(self):
        c = self.open()
        self.press("confirm", "back")  # Play, Not now
        self.assertEqual(self.sup.last("set_network"), {"cmd": "set_network", "id": "n5", "allow": False})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "n5"})
        c.on_sup({"event": "state", "state": "running", "game": "n5"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(self.labels()[0], "Play")
        self.press("confirm")  # Play again: no question
        self.assertEqual(c.dialog_view(), {})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})

    def test_an_answered_game_isnt_asked(self):
        for answer in ("allow", "deny"):
            self.setUp()
            c = self.open(network=answer)
            self.press("confirm")
            self.assertEqual(c.dialog_view(), {}, answer)
            self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"}, answer)

    def test_no_question_without_domains_or_from_an_older_supervisor(self):
        c = self.open(net_domains=[])
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})
        self.setUp()
        rec = {k: v for k, v in NETTY.items() if k != "network"}
        c = self.connect(games=[rec])
        c.lib_key = ("game", "n5")
        self.press("confirm")
        c.on_sup({"reply_to": "game", "ok": True, "game": dict(rec)})
        self.assertNotIn("Allow network", self.labels())
        self.assertNotIn("Network use", [f["label"] for f in c.page_view()["facts"]])
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})

    def test_play_anyway_asks_too(self):
        c = self.open()
        c.on_sup({"event": "rejected", "game": "n5", "reason": "repeated_failures"})
        self.press("confirm")  # Play anyway
        self.assertEqual(self.sup.cmds()[-1], "reset_failures")
        self.assertEqual(c.dialog_view()["kind"], "network")
        self.press("confirm")
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "n5"})

    def test_no_supervisor_when_answering(self):
        c = self.open()
        self.press("confirm")
        self.sup.up = False
        self.press("confirm")
        self.assertEqual(c.dialog_view(), {})
        self.assertIsNone(c.launch_cmd)
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")
        self.assertEqual(c.page_rec["network"], None, "nothing was kept")

    def test_leaving_the_page_drops_the_question(self):
        c = self.open()
        self.press("confirm")
        c.on_sup({"reply_to": "game", "ok": False, "error": "no_such_game", "id": "n5"})
        self.assertEqual((c.screen, c.dialog_view()), ("library", {}))


class Launching(Base):
    def test_clear_first_then_launch(self):
        c = self.connect()
        self.press("confirm", "confirm")  # Alpha's page, Play
        self.assertEqual(c.look(), "clear")
        self.assertNotIn("launch", self.sup.cmds())
        self.press("down")  # nothing on screen: ignored
        self.assertEqual(c.page_index(), 0)
        c.send_launch("frame")
        self.assertEqual(self.sup.last("launch"), {"cmd": "launch", "game": "a1"})
        self.assertEqual(self.kinds("launch_sent")[-1]["via"], "frame")
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.advance(2)
        self.assertEqual(c.look(), "clear", "a fast start never shows the starting screen")
        self.press("confirm")  # the game owns the pad
        self.assertEqual(self.sup.cmds().count("launch"), 1)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen), ("content", "game"))

    def test_a_slow_start_shows_the_starting_screen(self):
        """From a second in. With no hold from the supervisor (here it never
        answers hold_raise), only until the runner has loaded the cart: then
        clear again, before the game's window shows over ours."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(0.9)
        self.assertEqual(c.look(), "clear")
        self.advance(0.2)
        self.assertEqual(c.look(), "launching")
        v = c.launch_view()
        self.assertEqual((v["title"], v["cover"]["initials"], v["note"]), ("Starting Alpha...", "A", ""))
        self.press("down")  # nothing to choose
        self.assertEqual(c.page_index(), 0)
        self.advance(4)
        self.assertEqual(c.launch_view()["note"], "Some games take a while to start.")
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.assertEqual(self.kinds("loaded_seen")[-1]["game"], "a1")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.look(), "clear")

    def test_the_game_waits_below_until_the_window_is_clear(self):
        """A launch asks the supervisor to hold the game's window below ours
        from its first frame. Held, the starting screen stays past "loaded"
        until that frame (a Godot cart: seconds), and "cleared" goes once,
        when the backend has frozen on a clear frame."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.sup.cmds()[-1], "hold_raise")
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.sup.cmds().count("hold_raise"), 1, "once a launch")
        self.advance(1.1)
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(3)
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Starting Alpha..."))
        c.raise_cleared()  # not before the game's first frame
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual((c.look(), c.launch_view()), ("clear", {}))
        self.assertNotIn("cleared", self.sup.cmds())
        c.raise_cleared()
        c.raise_cleared()
        self.assertEqual(self.sup.cmds().count("cleared"), 1)
        self.assertEqual(self.kinds("cleared_sent")[-1]["state"], "running")

    def test_a_supervisor_that_wont_hold_the_game(self):
        """An older supervisor: "loaded" clears the screen, as before."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": False, "error": "unknown command 'hold_raise'"})
        self.advance(1.1)
        self.assertEqual(c.look(), "launching")
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.raise_cleared()
        self.assertNotIn("cleared", self.sup.cmds())
        self.assertEqual(c.toasts_said, [], "nothing for the player to act on")
        self.assertEqual(self.kinds("command_refused")[-1]["cmd"], "hold_raise")

    def test_a_fast_start_says_cleared_at_its_first_frame(self):
        """The usual launch: no starting screen, the window clear (and the
        backend frozen on it) before the game's first frame, so "cleared"
        goes as soon as the game runs."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(0.3)
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.raise_cleared()
        self.assertEqual(self.sup.cmds()[-1], "cleared")

    def test_a_supervisor_restarted_mid_launch(self):
        """Its status says idle: the launch is over, and the next one gets
        its own starting screen clock, not the dead one's."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        self.advance(1.5)
        self.assertEqual(c.look(), "launching")
        c.on_sup_down()
        self.assertFalse(c.raise_held)
        self.advance(2)
        self.connect()  # back, and idle
        self.assertIsNone(c.starting)
        self.assertEqual(c.look(), "content")
        self.press("confirm")  # Play again, on the page still up
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(0.5)
        self.assertEqual(c.look(), "clear", "a fast start shows no starting screen")
        self.advance(0.6)
        self.assertEqual(c.look(), "launching")

    def test_a_launch_that_fails_drops_the_hold(self):
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"reply_to": "hold_raise", "ok": True})
        c.on_sup({"event": "terminated", "game": "a1", "reason": "crashed"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertFalse(c.raise_held)
        c.raise_cleared()
        self.assertNotIn("cleared", self.sup.cmds())

    def test_loaded_before_the_screen_is_due(self):
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.advance(1.5)  # a first frame that takes its time
        self.assertEqual(c.look(), "clear")

    def test_the_next_launch_starts_its_own_clock(self):
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(5.1)
        self.assertEqual(c.launch_view()["note"], "Some games take a while to start.")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "crashed"})
        c.on_sup({"event": "state", "state": "idle"})
        self.press("confirm")  # Play again
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(1.1)
        self.assertEqual((c.look(), c.launch_view()["note"]), ("launching", ""))

    def test_started_from_elsewhere(self):
        """The bench or a tool launches: the screen names what the
        supervisor says is starting."""
        c = self.connect(carts=["probe.wasc"])
        c.on_sup({"event": "state", "state": "launching", "cart": "probe.wasc"})
        self.assertEqual(c.look(), "clear", "the library goes at once")
        self.advance(1.1)
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Starting Probe..."))
        c.on_sup({"event": "state", "state": "running", "cart": "probe.wasc"})
        c.on_sup({"event": "state", "state": "idle"})
        c.on_sup({"event": "state", "state": "launching", "game": "d4", "cart": "d4"})
        self.advance(1.1)
        self.assertEqual(c.launch_view()["title"], "Starting Delta...")

    def test_a_restarted_launcher_under_a_starting_game(self):
        c = self.c
        c.on_sup({"reply_to": "status", "ok": True, "state": "launching", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.advance(1.1)
        self.assertEqual(c.look(), "launching")
        self.assertEqual(c.launch_view(), {"title": "Starting a game...", "cover": {}, "note": ""})
        self.connect(state="launching")  # the library comes in
        self.assertEqual(c.launch_view()["title"], "Starting Alpha...")

    def test_a_refused_launch_shows_the_page_again(self):
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("timer")
        c.on_sup({"event": "rejected", "game": "a1", "reason": "not_installed"})
        c.on_sup({"reply_to": "launch", "ok": False, "reason": "not_installed"})
        self.assertEqual(c.look(), "content")
        self.assertEqual(c.toasts_said[-1], "Alpha isn't installed.")

    def test_a_game_that_takes_too_long_to_start(self):
        """The supervisor's launch deadline: killed before its first frame,
        back on its page with why."""
        c = self.connect()
        self.press("confirm", "confirm")
        c.send_launch("frame")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "terminated", "game": "a1", "reason": "launch_timeout",
                  "detail": "no frame within 15.0s"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen, c.page), ("content", "game", "a1"))
        self.assertEqual(c.toasts_said, ["Alpha took too long to start. (no frame within 15.0s)"])
        self.assertEqual(c.page_actions()[0], ("Play", "play"))

    def test_no_supervisor_no_launch(self):
        c = self.connect()
        self.sup.up = False
        self.press("confirm", "confirm")
        self.assertIsNone(c.launch_cmd)
        self.assertEqual(c.toasts_said[-1], "The console isn't answering. Try again in a moment.")


class HomeMenu(Base):
    def paused(self):
        c = self.connect(state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        return c

    def choose(self, label):
        """Down the Home menu to label, then A."""
        for _ in range(10):
            v = self.c.menu_view()
            if v["items"][v["focus"]] == label:
                return self.press("confirm")
            self.press("down")
        self.fail(f"{label} isn't on the Home menu")

    def test_the_items(self):
        c = self.paused()
        self.assertEqual(c.menu_view()["items"], ["Resume", "Browse library", "Restart game", "Quit to library",
                                                  "Force quit"])

    def test_quit(self):
        c = self.paused()
        self.choose("Quit to library")
        self.assertEqual(self.sup.last("quit")["cmd"], "quit")

    def test_restart(self):
        """Restart game: clear at once, while we're in front, and the
        supervisor holds launching until the new game is in front."""
        c = self.paused()
        self.choose("Restart game")
        self.assertEqual(self.sup.cmds()[-1], "restart")
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.kinds("restart_press")[-1]["game"], "a1")
        c.on_sup({"reply_to": "restart", "ok": True})
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.assertEqual(self.sup.cmds()[-1], "hold_raise", "the new game waits below ours too")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "quit", "restart": True})
        self.assertEqual(c.look(), "clear")
        self.press("confirm")  # the game owns the pad
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        self.advance(1.1)  # a slow one
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Restarting Alpha..."))
        c.on_sup({"event": "loaded", "game": "a1", "cart": "a1"})
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.sup.cmds().count("restart"), 1)
        self.assertNotIn("launch", self.sup.cmds())
        self.assertEqual(c.toasts_said, [])
        # Home over the new game: the menu, from the top.
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual((c.look(), c.menu_view()["focus"]), ("menu", 0))

    def test_a_refused_restart_brings_the_menu_back(self):
        c = self.paused()
        self.choose("Restart game")
        c.on_sup({"reply_to": "restart", "ok": False, "error": "unknown command 'restart'"})
        self.assertEqual(c.look(), "menu")
        self.assertIsNone(c.starting)
        self.assertEqual(c.toasts_said, ["The game couldn't be restarted."])

    def test_no_supervisor_to_restart(self):
        c = self.paused()
        self.sup.up = False
        self.choose("Restart game")
        self.assertEqual(c.look(), "menu")
        self.assertEqual(c.toasts_said, ["The console isn't answering. Try again in a moment."])

    def test_a_restart_that_couldnt_start_again(self):
        c = self.paused()
        self.choose("Restart game")
        c.on_sup({"event": "state", "state": "launching", "game": "a1"})
        c.on_sup({"event": "terminated", "game": "a1", "reason": "quit", "restart": True})
        c.on_sup({"event": "rejected", "game": "a1", "reason": "restart_failed",
                  "detail": "not installed (state not_installed)"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.look(), "content")
        self.assertEqual(c.toasts_said, ["Alpha couldn't be started again. (not installed (state not_installed))"])

    def test_resume_clears_at_once(self):
        c = self.paused()
        self.press("back")
        self.assertEqual(self.sup.cmds()[-1], "resume")
        self.assertEqual(c.look(), "clear")
        self.assertEqual(self.kinds("resume_press")[-1]["source"], "pad0")

    def test_a_refused_resume_brings_the_menu_back(self):
        c = self.paused()
        self.press("confirm")
        c.on_sup({"reply_to": "resume", "ok": False, "error": "no paused game"})
        self.assertEqual(c.look(), "menu")
        self.assertEqual(c.toasts_said, [])

    def test_home_from_couchmix_input_isnt_sent_again(self):
        c = self.paused()
        n = len(self.sup.sent)
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})
        self.assertEqual(len(self.sup.sent), n)
        self.assertEqual(c.look(), "clear")

    def test_a_refused_second_home_doesnt_hide_the_next_menu(self):
        """Home twice, fast: couchmix-input still saw "paused" for the second
        and sent a resume the supervisor refused. That press reaches us after
        the game is running again; the next pause must still show the menu."""
        c = self.paused()
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_input({"event": "press", "action": "home", "slot": 0, "sent": "resume"})  # refused
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.look(), "menu")
        # And a resume from the menu still clears until the game is back.
        self.press("confirm")
        c.on_sup({"reply_to": "status", "ok": True, "state": "paused", "game": "a1"})
        self.assertEqual(c.look(), "clear")

    def test_the_menu_starts_on_resume_every_time(self):
        c = self.paused()
        self.press("down", "down")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.menu_view()["focus"], 0)

    def test_a_pad_lost_mid_game(self):
        c = self.connect(state="running")
        c.on_sup({"event": "pad_lost", "slot": 1, "why": "silent"})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.menu_view()["notice"], "Player 2's controller disconnected. Reconnect it, then Resume.")
        self.assertEqual(c.toasts_said, [], "on the menu while it's up, not a toast that outlives it")
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.menu_view()["notice"], "")


class Browse(Base):
    """Browse library over a paused game: the paused game first, with
    Resume on its page; another game's Play asks to quit it first."""
    ECHO = game("e5", "Echo", last_played=NOW - 1000)

    def paused(self, gid="e5", carts=(), cart=None):
        c = self.connect(games=GAMES + [self.ECHO], carts=carts, state="running")
        c.on_sup({"event": "state", "state": "paused", "game": gid, "cart": cart or gid})
        self.assertEqual(c.look(), "menu")
        HomeMenu.choose(self, "Browse library")
        return c

    def test_the_paused_game_comes_first(self):
        c = self.paused()
        self.assertEqual((c.look(), c.screen), ("content", "library"))
        self.assertEqual(c.lib_items()[0][0], ("game", "e5"))
        self.assertEqual(c.lib_index(), 0, "focused")
        tile = c.tiles()[0]
        self.assertEqual((tile["name"], tile["status"], tile["tone"]), ("Echo", "Paused", "accent"))
        self.assertEqual([t["status"] for t in c.tiles()].count("Paused"), 1)
        self.assertEqual(c.hints(), [("A", "Select"), ("B", "Home menu"), ("Home", "Resume")])
        self.assertTrue(self.kinds("browse_library"))
        # Not paused any more: back in its usual place.
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        self.assertEqual(c.lib_items()[1][0], ("game", "e5"))

    def test_its_page_resumes(self):
        c = self.paused()
        self.press("confirm")
        self.assertEqual((c.screen, c.page), ("game", "e5"))
        self.assertEqual([a[0] for a in c.page_actions()], ["Resume", "Restart game", "Quit game", "Back"])
        self.assertEqual(c.page_status_view()["status"], "Paused. Resume plays on from where you left it.")
        self.press("confirm")
        self.assertEqual(self.sup.cmds()[-1], "resume")
        self.assertEqual(c.look(), "clear")
        c.on_sup({"event": "state", "state": "running", "game": "e5"})
        self.assertEqual(c.look(), "clear")
        # The next Home is the menu again, not the library.
        c.on_sup({"event": "state", "state": "paused", "game": "e5"})
        self.assertEqual(c.look(), "menu")

    def test_restart_from_its_page(self):
        c = self.paused()
        self.press("confirm", "down", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "restart")
        self.assertEqual(c.look(), "clear")
        self.advance(1.1)
        self.assertEqual((c.look(), c.launch_view()["title"]), ("launching", "Restarting Echo..."))

    def test_quit_from_its_page(self):
        c = self.paused()
        self.press("confirm", "down", "down", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen, c.page), ("content", "game", "e5"))
        self.assertEqual(c.page_actions()[c.page_index()], ("Play", "play"))
        self.assertEqual(c.toasts_said, [])

    def test_home_or_b_from_the_library(self):
        c = self.paused()
        self.press("back")
        self.assertEqual(c.look(), "menu")
        HomeMenu.choose(self, "Browse library")
        c.on_input({"event": "press", "action": "home", "slot": 0, "key": "p0", "sent": "resume"})
        self.assertEqual(c.look(), "clear")
        self.assertNotIn("resume", self.sup.cmds(), "couchmix-input sent it")

    def test_play_on_another_game_asks_to_quit_the_paused_one(self):
        c = self.paused()
        self.press("right", "confirm")  # Alpha, second now
        self.assertEqual(c.page, "a1")
        self.assertEqual(c.page_actions()[0], ("Play", "play"))
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Quit Echo and play Alpha?")
        self.assertEqual(c.dialog_view()["yes"], "Quit and play")
        self.press("back")
        self.assertIsNone(c.confirm)
        self.assertNotIn("quit", self.sup.cmds())
        self.press("confirm", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "quit")
        self.assertEqual(c.look(), "content", "the page, while the paused game quits")
        self.press("down")  # nothing to choose meanwhile
        self.assertEqual(c.page_index(), 0)
        self.assertIsNone(c.launch_cmd, "not until the paused game is gone")
        c.on_sup({"reply_to": "quit", "ok": True})
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})
        self.assertEqual(c.look(), "clear")
        c.send_launch("frame")
        self.assertEqual(self.sup.last("launch"), {"cmd": "launch", "game": "a1"})

    def test_a_switch_to_a_game_that_asks_for_the_network(self):
        net = game("n6", "Netty", domains=["scores.example.com"], network=None)
        c = self.connect(games=GAMES + [net], state="running")
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        HomeMenu.choose(self, "Browse library")
        c.open_game("n6")
        self.press("confirm", "confirm")  # Play, then Quit and play
        c.on_sup({"event": "terminated", "game": "a1", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertIsNone(c.launch_cmd)
        self.assertEqual(c.dialog_view()["kind"], "network")

    def test_home_while_the_switch_question_is_up_resumes_and_drops_it(self):
        # Open Alpha, Play (the switch question), then Home: the game
        # resumes and the question mustn't come back over the library when
        # the game later ends.
        for home in ("input", "key"):
            with self.subTest(home=home):
                c = self.paused()
                c.open_game("a1")
                self.press("confirm")  # Play -> "Quit Echo and play Alpha?"
                self.assertEqual(c.confirm["cmd"], "switch")
                if home == "input":
                    c.on_input({"event": "press", "action": "home", "slot": 0,
                                "key": "p0", "sent": "resume"})
                else:
                    self.press("home")
                self.assertIsNone(c.confirm, home)
                self.assertNotIn("quit", self.sup.cmds())
                c.on_sup({"event": "state", "state": "running", "game": "e5"})
                c.on_sup({"event": "state", "state": "idle"})
                self.assertEqual(c.dialog_view(), {}, "no stale dialog once it ends")
                self.assertIsNone(c.switch)

    def test_home_during_a_committed_switch_doesnt_race_a_resume(self):
        # Once "Quit and play" is confirmed the quit is on its way; a Home
        # press (keyboard/power) must not send a resume against it.
        c = self.paused()
        c.open_game("a1")
        self.press("confirm", "confirm")  # Play, Quit and play
        self.assertEqual(c.switch, ("game", "a1"))
        self.assertEqual(self.sup.cmds()[-1], "quit")
        before = list(self.sup.cmds())
        self.press("home")
        self.assertEqual(self.sup.cmds(), before, "no resume while the switch quit is in flight")
        c.on_sup({"event": "terminated", "game": "e5", "reason": "quit"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})

    def test_the_paused_game_already_gone(self):
        c = self.paused()
        c.open_game("a1")
        self.press("confirm", "confirm")
        c.on_sup({"event": "state", "state": "idle"})  # it ended on its own meanwhile
        c.on_sup({"reply_to": "quit", "ok": False, "error": "no game"})
        self.assertEqual(c.launch_cmd, {"cmd": "launch", "game": "a1"})

    def test_a_paused_dev_cart(self):
        c = self.paused(gid=None, carts=["hang.wasc", "probe.wasc"], cart="probe.wasc")
        self.assertEqual(c.lib_items()[0][0], ("cart", "probe.wasc"))
        self.assertEqual(c.tiles()[0]["status"], "Paused")
        self.press("right", "right", "right", "right", "right", "right")  # to hang.wasc
        self.assertEqual(c.lib_items()[c.lib_index()][0], ("cart", "hang.wasc"))
        self.press("confirm")
        self.assertEqual(c.dialog_view()["title"], "Quit Probe and play Hang?")
        self.press("back")
        self.press("left", "left", "left", "left", "left", "left", "confirm")
        self.assertEqual(self.sup.cmds()[-1], "resume")

    def test_the_rest_of_the_screens(self):
        c = self.paused()
        c.open_game("a1")
        self.press("down", "confirm")  # Uninstall, which asks
        self.assertEqual(c.dialog_view()["title"], "Uninstall Alpha?")
        self.press("back", "back")
        self.assertEqual(c.screen, "library")
        c.open_controllers()
        self.press("confirm")  # Pair a controller
        self.assertEqual(c.toasts_said[-1], "Quit the game first, then pair a controller.")
        self.assertEqual(c.screen, "controllers")
        self.press("back")
        c.open_add()
        self.assertEqual(c.screen, "add")
        self.assertTrue(c.typing())

    def test_the_game_ending_while_browsing(self):
        c = self.paused()
        c.on_sup({"event": "terminated", "game": "e5", "reason": "hang", "detail": "no heartbeat while paused"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual((c.look(), c.screen), ("content", "library"))
        self.assertFalse(c.browsing)
        self.assertNotIn("Paused", [t["status"] for t in c.tiles()])
        self.assertEqual(c.toasts_said[-1], "Echo stopped responding. (no heartbeat while paused)")


class AddGame(Base):
    def open(self):
        c = self.connect()
        c.lib_key = ("add",)
        self.press("confirm")
        self.assertEqual((c.screen, c.kb.text), ("add", "https://"))
        return c

    def test_type_with_the_pad_and_add(self):
        c = self.open()
        url = "https://x.example/new.wasc"
        for a in osk.plan(url):
            self.press(a)
        self.assertEqual(self.sup.last("add")["url"], url)
        self.assertEqual(c.kb_view()["note"], "Adding...")
        c.on_sup({"reply_to": "add", "ok": True, "id": "n5", "duplicate": False})
        self.assertEqual((c.screen, c.page), ("game", "n5"))

    def test_refused_address_stays_on_the_keyboard(self):
        c = self.open()
        c.type_text("ftp://example.com/x.wasc", paste=True)
        self.press("start")
        c.on_sup({"reply_to": "add", "ok": False, "error": "bad_url", "reason": "bad_scheme"})
        self.assertEqual(c.screen, "add")
        self.assertEqual(c.kb_view()["note"], lib.ADD_ERRORS["bad_scheme"])
        self.assertEqual(c.kb_view()["tone"], "bad")

    def test_nothing_typed(self):
        c = self.open()
        self.press("start")
        self.assertEqual(c.add_error, "Type the game's address first.")
        self.assertNotIn("add", self.sup.cmds())

    def test_no_answer(self):
        c = self.open()
        c.type_text("x.example/g.wasc")
        self.press("start")
        self.advance(11)
        self.assertEqual(c.add_error, "The console didn't answer. Try again.")
        self.assertIsNone(c.add_pending)

    def test_b_keeps_the_draft(self):
        c = self.open()
        c.type_text("x.example/long/way.wasc")
        self.press("back")
        self.assertEqual(c.screen, "library")
        self.assertEqual(c.lib_items()[c.lib_index()][0], ("add",))
        self.press("confirm")
        self.assertEqual(c.kb.text, "https://x.example/long/way.wasc")
        self.assertEqual(c.kb_view()["note"], "This is what you typed last time. Clear starts over.")

    def test_typing_focuses_the_field(self):
        c = self.open()
        c.type_text("x.example/a.wasc")
        self.assertEqual(c.kb_view()["row"], -1)
        self.press("confirm")  # A on the field adds
        self.assertEqual(self.sup.last("add")["url"], "https://x.example/a.wasc")

    def test_a_prompt_over_the_keyboard_takes_the_keys(self):
        """A BlueZ prompt over Add a game: typing doesn't go into the field
        behind it, and Enter answers it."""
        c = self.open()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "AA:00"})
        c.type_text("abc")
        c.caret_home_end(False)
        self.assertEqual((c.kb.text, c.kb.cursor), ("https://", 8))
        self.press("confirm")
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 3, "accept": True})
        c.type_text("abc")
        self.assertEqual(c.kb.text, "https://abc")

    def test_added_while_another_downloads(self):
        c = self.open()
        c.type_text("x.example/g.wasc")
        self.press("start")
        c.on_sup({"reply_to": "add", "ok": True, "id": "n5", "started": False, "not_started": "busy",
                  "busy": "c3"})
        self.assertEqual(c.toasts_said[-1], "Added. Gamma is downloading; download this one when it's done.")

    def test_a_duplicate_opens_the_existing_game(self):
        c = self.open()
        c.type_text("x.example/a1.wasc")
        self.press("start")
        c.on_sup({"reply_to": "add", "ok": True, "id": "a1", "duplicate": True})
        self.assertEqual(c.page, "a1")
        self.assertEqual(c.toasts_said[-1], "That game is already in your library.")

    def test_shift_and_caret(self):
        c = self.open()
        self.press("y")
        self.assertEqual(c.kb_view()["note"], "Shift is on: letters are capitals.")
        self.press("lb")
        self.assertEqual(c.kb_view()["cursor"], len("https://") - 1)


class Controllers(Base):
    PADS = [{"address": "AA:00", "name": "DualSense", "connected": True, "battery": 80},
            {"address": "BB:00", "name": "Pro Controller", "connected": False, "battery": None}]

    def open(self):
        c = self.connect()
        c.on_bt_up()
        c.on_bt({"reply_to": "list", "ok": True, "pads": self.PADS})
        c.lib_key = ("controllers",)
        self.press("confirm")
        self.assertEqual(c.screen, "controllers")
        return c

    def test_the_list(self):
        c = self.open()
        self.assertEqual([i[0] for i in c.controller_items()],
                         ["Pair a controller", "Forget DualSense (connected)",
                          "Forget Pro Controller (not connected)", "Back"])
        v = c.controllers_view()
        self.assertEqual([(i["label"], i["detail"]) for i in v["items"]],
                         [("Pair a controller", ""), ("Forget DualSense", "Connected  ·  80%"),
                          ("Forget Pro Controller", "Not connected"), ("Back", "")])
        self.assertEqual(c.players_view(), [{"slot": 1, "name": "Pad", "battery": "", "silent": False}])

    def test_forget(self):
        self.open()
        self.press("down", "confirm")
        self.assertEqual(self.bt.last("forget"), {"cmd": "forget", "address": "AA:00"})

    def test_pairing_with_live_status_and_back(self):
        c = self.open()
        self.press("confirm")
        self.assertEqual((c.screen, self.bt.last("pair_start")["cmd"]), ("pairing", "pair_start"))
        c.on_bt({"event": "found", "verdict": "candidate", "address": "CC:00", "name": "Wireless Controller"})
        self.assertEqual(c.pairing_view()["lines"], ["Found Wireless Controller."])
        c.on_bt({"event": "paired", "address": "CC:00", "name": "Wireless Controller"})
        c.on_bt({"event": "session_done", "result": "paired", "address": "CC:00"})
        self.assertFalse(c.pairing_view()["active"])
        self.press("back")
        self.assertEqual((c.screen, c.controllers_view()["focus"]), ("controllers", 0))
        self.assertNotIn("pair_cancel", self.bt.cmds(), "nothing to cancel once it's done")

    def test_back_while_pairing_cancels(self):
        self.open()
        self.press("confirm", "back")
        self.assertEqual(self.bt.cmds()[-2:], ["pair_cancel", "list"])

    def test_a_prompt_is_yes_or_no(self):
        c = self.connect()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "1C:00",
                 "name": "Wireless Controller"})
        self.assertEqual(c.dialog_view()["title"], "Let Wireless Controller connect?")
        self.press("right")  # only A and B count
        self.assertEqual(c.lib_index(), 0)
        self.press("confirm")
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 3, "accept": True})
        self.assertEqual(c.dialog_view(), {})

    def test_power_button_opens_pairing(self):
        c = self.connect()
        c.power_pressed()
        self.assertEqual(c.screen, "pairing")
        self.assertEqual(self.kinds("pair_open")[-1]["why"], "power_button")

    def test_power_button_during_a_game_opens_home(self):
        c = self.connect(state="running")
        c.power_pressed()
        self.assertEqual(self.sup.cmds()[-1], "home")
        self.assertIn("Quit the game first", c.toasts_said[-1])

    def test_first_boot_with_no_controller_opens_pairing(self):
        c = self.connect()
        c.on_input({"event": "pads", "pads": []})
        c.on_bt_up()
        self.advance(21)
        self.assertEqual((c.screen, self.kinds("pair_open")[-1]["why"]), ("pairing", "no_controller"))

    def test_no_auto_pairing_with_a_pad(self):
        c = self.connect()
        self.advance(21)
        self.assertEqual(c.screen, "library")


class NewPad(Base):
    """A pad couchmix-bt paired by itself: a pop-up until A on it keeps it,
    or nobody presses it in time. Other pads keep driving the screen."""

    ADDRESS = "E4:17:D8:00:00:07"
    KEY = "e4:17:d8:00:00:07"  # couchmix-input's key for it

    def paired(self, **kw):
        c = self.c
        c.on_bt({"event": "auto_paired", "address": self.ADDRESS, "name": "Pro Controller",
                 "keep_by": self.clock() + 30, "seconds": 30, **kw})
        return c

    def pad(self, action, key="p0", slot=0):
        self.c.on_input({"event": "press", "action": action, "slot": slot, "key": key, "repeat": False})

    def setUp(self):
        super().setUp()
        self.connect()
        self.c.on_bt_up()

    def test_a_pop_up_with_the_time_left(self):
        c = self.paired()
        v = c.new_pad_view()
        self.assertEqual((v["title"], v["body"], v["left"], v["fraction"], v["no"]),
                         ("New controller: Pro Controller.", "Press A on it to keep it.", 30, 1.0, "Not mine"))
        self.advance(1.0)
        self.assertEqual(c.new_pad_view()["left"], 29)
        self.advance(10.4)
        self.assertEqual(c.new_pad_view()["left"], 19)
        self.assertAlmostEqual(c.new_pad_view()["fraction"], 19 / 30)
        self.assertEqual(self.bt.last("list"), {"cmd": "list"})

    def test_kept(self):
        c = self.paired()
        c.on_bt({"event": "auto_pair_kept", "address": self.ADDRESS, "name": "Pro Controller", "why": "pressed"})
        self.assertEqual(c.new_pad_view(), {})
        self.assertEqual(c.toasts_said[-1], "Pro Controller is ready.")
        self.assertEqual(c.next_toast(), "Pro Controller is ready.")
        self.assertNotIn(c.toast, c.quiet)

    def test_not_kept_is_a_quiet_toast(self):
        c = self.paired()
        c.on_bt({"event": "auto_pair_dropped", "address": self.ADDRESS, "name": "Pro Controller",
                 "reason": "timeout", "cooldown": 600})
        self.assertEqual(c.new_pad_view(), {})
        self.assertEqual(c.next_toast(), "Pro Controller wasn't kept.")
        self.assertIn(c.toast, c.quiet)
        self.assertIsNone(c.next_toast())
        self.assertEqual(c.quiet, set())

    def test_other_pads_still_drive_the_screen(self):
        c = self.paired()
        self.pad("right")
        self.assertEqual(c.lib_index(), 1)
        self.pad("left")
        self.pad("confirm")
        self.assertEqual(c.screen, "game", "A on another pad still chooses")
        self.assertTrue(c.new_pad_view())
        self.assertIsNone(self.bt.last("auto_pair_drop"))

    def test_the_new_pads_presses_are_the_pop_ups(self):
        c = self.paired()
        for action in ("right", "confirm", "down", "start"):
            self.pad(action, key=self.KEY, slot=1)
        self.assertEqual((c.screen, c.lib_index()), ("library", 0), "its A mustn't open a game too")
        self.assertIsNone(self.bt.last("auto_pair_drop"))
        self.assertTrue(c.new_pad_view())

    def test_b_on_any_pad_dismisses_it_and_drops_the_pad(self):
        c = self.paired()
        self.pad("confirm")  # a game page, under the pop-up
        self.pad("back")
        self.assertEqual(c.screen, "game", "B went to the pop-up, not the page")
        self.assertEqual(self.bt.last("auto_pair_drop"), {"cmd": "auto_pair_drop", "address": self.ADDRESS})
        self.assertEqual(c.new_pad_view(), {})
        self.pad("back")
        self.assertEqual(c.screen, "library")
        self.assertEqual(self.bt.cmds().count("auto_pair_drop"), 1)
        # The keyboard's Escape is B too.
        self.paired(address="E4:17:D8:00:00:08")
        c.press("back", "keyboard")
        self.assertEqual(self.bt.last("auto_pair_drop")["address"], "E4:17:D8:00:00:08")

    def test_b_from_the_new_pad_drops_it_too(self):
        self.paired()
        self.pad("back", key=self.KEY, slot=1)
        self.assertEqual(self.bt.last("auto_pair_drop")["address"], self.ADDRESS)

    def test_out_of_the_way_of_a_prompt_and_a_game(self):
        c = self.paired()
        c.on_bt({"event": "prompt", "id": 3, "request": "authorize_service", "address": "1C:00",
                 "name": "Wireless Controller"})
        self.assertEqual(c.new_pad_view(), {})
        self.pad("back")  # answers the prompt
        self.assertEqual(self.bt.last("answer"), {"cmd": "answer", "id": 3, "accept": False})
        self.assertIsNone(self.bt.last("auto_pair_drop"))
        self.assertTrue(c.new_pad_view())
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.assertEqual(c.new_pad_view(), {})
        c.on_sup({"event": "state", "state": "paused", "game": "a1"})
        self.assertEqual(c.new_pad_view(), {})
        self.pad("back")  # Home menu: resume
        self.assertEqual(self.sup.cmds()[-1], "resume")
        self.assertIsNone(self.bt.last("auto_pair_drop"))
        c.on_sup({"event": "state", "state": "idle"})
        self.assertTrue(c.new_pad_view())

    def test_under_a_confirm_dialog_b_is_the_dialogs(self):
        c = self.paired()
        c.open_game("a1")
        c.game_action("uninstall")
        self.assertEqual(c.new_pad_view(), {})
        self.pad("back")
        self.assertIsNone(c.confirm)
        self.assertIsNone(self.bt.last("auto_pair_drop"))
        self.assertTrue(c.new_pad_view())

    def test_gone_once_its_time_is_up(self):
        c = self.paired()
        self.advance(30.5)
        self.assertEqual(c.new_pad_view(), {})
        self.pad("right")
        self.assertEqual(c.lib_index(), 1)
        self.pad("back")
        self.assertIsNone(self.bt.last("auto_pair_drop"))
        self.assertEqual(self.timers, [], "the countdown stops")

    def test_a_new_window_after_a_game(self):
        """couchmix-bt holds the window during a game and sends auto_paired
        again with a fresh one: the pop-up comes back with the new time."""
        c = self.paired()
        c.on_sup({"event": "state", "state": "running", "game": "a1"})
        self.advance(40)
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.new_pad_view(), {})
        self.paired()
        self.assertEqual(c.new_pad_view()["left"], 30)

    def test_bluetooth_going_away_takes_it_down(self):
        c = self.paired()
        c.on_bt_down()
        self.assertEqual(c.new_pad_view(), {})

    def test_a_deadline_on_another_clock(self):
        c = self.paired(keep_by=5.0)
        self.assertEqual(c.new_pad_view()["left"], 30)

    def test_someone_elses_kept_or_dropped_leaves_it(self):
        c = self.paired()
        c.on_bt({"event": "auto_pair_dropped", "address": "AA:BB:CC:00:00:01", "name": "Other"})
        self.assertTrue(c.new_pad_view())


class Toasts(Base):
    def test_pads_coming_and_going(self):
        c = self.connect()  # the first pads list isn't news
        self.assertEqual(c.toasts_said, [])
        c.on_input({"event": "pads", "pads": [{"key": "p0", "slot": 0, "name": "Pad"},
                                               {"key": "p1", "slot": 1, "name": "DualSense"}]})
        c.on_input({"event": "pads", "pads": [{"key": "p1", "slot": 1, "name": "DualSense"}]})
        self.assertEqual(c.toasts_said, ["DualSense (player 2) connected.", "Pad (player 1) disconnected."])

    def test_downloads_done_or_failed(self):
        c = self.connect()
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        c.on_sup({"event": "download", "id": "b2", "state": "failed", "error": {"kind": "offline"}})
        c.on_sup({"event": "download", "id": "b2", "state": "failed", "error": {"kind": "offline"}})
        self.assertEqual(c.toasts_said, ["Gamma is ready to play.", "Beta didn't download."])

    def test_not_on_its_own_page(self):
        c = self.connect()
        c.lib_key = ("game", "c3")
        self.press("confirm")
        c.on_sup({"event": "download", "id": "c3", "state": "installed"})
        self.assertEqual(c.toasts_said, [])

    def test_couldnt_save(self):
        c = self.connect()
        c.on_sup({"event": "save_failed", "game": "a1", "reason": "write_failed"})
        self.assertEqual(c.toasts_said[-1], "Couldn't save Alpha. Any earlier save is kept.")

    def test_a_later_save_takes_back_couldnt_save(self):
        """As in the stand-in. During a game the toast waits for the window,
        and a save that worked meanwhile makes it wrong."""
        c = self.connect(state="running")
        c.on_sup({"event": "save_failed", "game": "a1", "cart": "a1", "reason": "write_failed"})
        c.on_sup({"event": "save_failed", "cart": "probe.wasc", "reason": "write_failed"})
        c.on_sup({"event": "saved", "game": "a1", "cart": "a1", "id": "a1"})
        self.assertEqual(c.toast_queue, ["Couldn't save Probe. Any earlier save is kept."])
        c.on_sup({"event": "save_set_aside", "game": "a1", "cart": "a1"})
        c.on_sup({"event": "saved", "game": None, "cart": "probe.wasc"})
        self.assertEqual(c.toast_queue, ["Alpha's save data didn't match the game, so it was set aside "
                                         "and the game started fresh."])

    def test_a_crash(self):
        c = self.connect()
        c.on_sup({"event": "terminated", "cart": "probe.wasc", "reason": "trap"})
        self.assertEqual(c.toasts_said[-1], "Probe crashed.")
        c.on_sup({"event": "terminated", "game": "a1", "reason": "quit"})
        self.assertEqual(len(c.toasts_said), 1)

    def test_too_many_threads(self):
        """The supervisor's tasks_max (milestone 011): a sentence, not the code."""
        c = self.connect(state="running")
        c.on_sup({"event": "terminated", "game": "a1", "cart": "a1", "reason": "tasks_max",
                  "detail": "a new thread was refused at TasksMax=64"})
        c.on_sup({"event": "state", "state": "idle"})
        self.assertEqual(c.toasts_said[-1], "Alpha tried to run more threads than this console allows. "
                                            "(a new thread was refused at TasksMax=64)")

    def test_one_at_a_time_in_order(self):
        c = self.connect()
        for text in ("one", "two", "two", "three"):
            c.say(text)
        self.assertEqual(c.next_toast(), "one")
        self.assertEqual(c.next_toast(), "two")
        self.assertEqual(c.next_toast(), "three")
        self.assertIsNone(c.next_toast())

    def test_the_queue_keeps_the_newest(self):
        c = self.connect()
        for i in range(10):
            c.say(f"t{i}")
        self.assertEqual(c.toast_queue, ["t6", "t7", "t8", "t9"])

    def test_the_toasts_kept_are_bounded(self):
        """A pad unplugged twice an hour is a toast each time, for as long
        as the launcher runs: only the latest are kept."""
        c = self.connect()
        for i in range(TOASTS_KEPT + 50):
            c.say(f"t{i}")
        self.assertEqual(len(c.toasts_said), TOASTS_KEPT)
        self.assertEqual(c.toasts_said[-1], f"t{TOASTS_KEPT + 49}")


class Robustness(Base):
    def test_text_thats_safe_to_draw(self):
        self.assertEqual(safe("Evil\x00Game\ud800\tx"), "EvilGame x")
        c = self.connect(games=[game("e1", "Evil\x00Game\ud800\x1b[2J")])
        self.assertEqual(c.tiles()[0]["name"], "EvilGame[2J")

    def test_a_stale_download_doesnt_outlive_the_supervisor(self):
        c = self.connect()
        c.on_sup({"event": "download", "id": "c3", "state": "downloading", "got": 1, "total": 2})
        c.on_sup_down()
        self.assertEqual(c.downloads, {})

    def test_replies_are_matched_to_games_in_order(self):
        c = self.connect()
        c.open_game("a1")
        c.game_action("download")
        c.open_game("d4")
        c.game_action("download")
        c.on_sup({"reply_to": "download", "ok": False, "error": "already_installed"})
        self.assertEqual(self.kinds("command_refused")[-1]["id"], "a1")
        self.assertEqual(c.toasts_said[-1], "It's already installed.")

    def test_a_dev_cart_whose_name_isnt_utf8(self):
        """os.listdir hands the supervisor a name that isn't UTF-8 as lone
        surrogates, and JSON carries them to us: the cover's hash must cope,
        or every refresh raises and the screen never changes again."""
        c = self.connect(carts=["caf\udce9.wasc"])
        tile = next(t for t in c.tiles() if t["kind"] == "cart")
        self.assertEqual(tile["name"], "Caf")
        self.assertEqual(tile["cover"]["initials"], "C")

    def test_odd_values_from_the_sockets(self):
        """Wrong types, NaNs, huge numbers, NULs and missing fields in
        anything the sockets say: no handler or view raises."""
        rnd = random.Random(5)
        odd = [None, 0, -1, 1.5, 10**30, float("nan"), float("inf"), True, "", "x", "\x00", "\ud800",
               "a" * 3000, [], [1], {}, {"a": 1}]
        states = ["idle", "running", "paused", "launching", "installed", "downloading", "failed",
                  "unplayable", "not_installed"]
        fields = ["id", "name", "state", "url", "size", "has_save", "last_played", "added", "version",
                  "players", "notes", "error", "download", "save", "manifest", "unplayable", "partial",
                  "domains", "validation", "stubbed_gl", "has_cart", "reason", "detail"]

        def any_():
            r = rnd.random()
            if r < 0.6:
                return rnd.choice(odd)
            if r < 0.8:
                return rnd.choice(states)
            return {"state": rnd.choice(states), "got": rnd.choice(odd), "total": rnd.choice(odd),
                    "kind": rnd.choice(odd), "reason": rnd.choice(odd)}

        def rec():
            r = {k: any_() for k in rnd.sample(fields, rnd.randint(0, len(fields)))}
            r["id"] = rnd.choice(["a1", "b2", any_()])
            return r

        def sup_msg():
            m = rnd.choice([{"event": rnd.choice(["state", "pad_lost", "terminated", "rejected", "download",
                                                  "library_changed", "saved", "save_failed", "save_set_aside"])},
                            {"reply_to": rnd.choice(["list", "status", "library", "game", "add", "storage",
                                                     "download", "remove", "clear_save", "resume", "launch",
                                                     "quit"]), "ok": rnd.choice([True, False, any_()])}])
            for k in rnd.sample(["state", "game", "cart", "id", "reason", "detail", "error", "carts", "free",
                                 "got", "total", "slot", "duplicate", "started", "busy"], rnd.randint(0, 6)):
                m[k] = any_()
            if rnd.random() < 0.3:
                m["games"] = [rec() for _ in range(3)]
            if rnd.random() < 0.2:
                m["game"] = rec()
            return m

        for _ in range(300):
            self.setUp()
            c = self.c
            c.state_known = True
            for _ in range(30):
                r = rnd.random()
                if r < 0.5:
                    c.on_sup(sup_msg())
                elif r < 0.6:
                    c.on_input({"event": rnd.choice(["pads", "press"]), "action": rnd.choice(
                        ["up", "confirm", "back", "home", None, 5]), "sent": rnd.choice(["resume", any_()]),
                        "slot": any_(), "pads": rnd.choice([any_(), [{"key": rnd.choice(["k", any_()]),
                                                                      "slot": any_(), "name": any_(),
                                                                      "battery": any_()}]])})
                elif r < 0.7:
                    c.on_bt({"event": rnd.choice(["found", "paired", "failed", "session_done", "prompt",
                                                  "auto_paired", "auto_pair_kept", "auto_pair_dropped"]),
                             "reply_to": rnd.choice([None, "list", "pair_start"]), "ok": any_(),
                             "verdict": "candidate", "pads": rnd.choice([any_(), [{"address": any_(),
                                                                                   "name": any_(),
                                                                                   "battery": any_()}]]),
                             "name": any_(), "address": rnd.choice(["E4:17:D8:00:00:07", any_()]),
                             "reason": any_(), "error": any_(), "keep_by": rnd.choice([1010.0, any_()]),
                             "seconds": any_()})
                else:
                    c.press(rnd.choice(["up", "down", "left", "right", "confirm", "back", "x", "start"]), "pad0",
                            rnd.choice([None, "e4:17:d8:00:00:07"]))
                for view in (c.tiles, c.header_view, c.players_view, c.page_status_view, c.page_view,
                             c.kb_view, c.controllers_view, c.pairing_view, c.dialog_view, c.new_pad_view,
                             c.menu_view, c.hints):
                    json.dumps(view())

    def test_presses_are_logged_with_window_focus(self):
        c = self.connect()
        c.window_focused = False
        c.on_input({"event": "press", "action": "right", "slot": 0, "repeat": False})
        self.assertEqual(self.kinds("pad_button")[-1], {"kind": "pad_button", "action": "right", "slot": 0,
                                                        "repeat": False, "focused": False})


class LogFile(unittest.TestCase):
    def test_launcher_jsonl_rotates_by_size(self):
        tmp = tempfile.mkdtemp(prefix="logrot-")
        path = os.path.join(tmp, "launcher.jsonl")
        log = Log(tmp, max_bytes=600)
        for i in range(100):
            log("x", t=i, pad="p" * 20)
        with open(path) as f:
            now = [json.loads(line) for line in f]
        with open(path + ".1") as f:
            before = [json.loads(line) for line in f]
        self.assertLessEqual(os.path.getsize(path), 600)
        self.assertLessEqual(os.path.getsize(path + ".1"), 600)
        self.assertEqual(now[-1]["t"], 99)
        self.assertEqual(before[-1]["t"] + 1, now[0]["t"], "no line lost at the rotation")
        log = Log(tmp, max_bytes=600)  # opened again, it counts what's there
        log("x", t=100, pad="p" * 400)
        self.assertLessEqual(os.path.getsize(path), 600)


if __name__ == "__main__":
    unittest.main()
