#!/usr/bin/env python3
"""Tests for the launcher's library screens.

Two parts:
  - launcher/library_ui.py, the pure logic (what each screen says): standard
    library only, runs anywhere.
  - the launcher itself, headless (SDL's dummy video driver), driven with
    synthetic pad and keyboard events against fake_library_supervisor.py:
    needs pygame, so it's skipped without it. In the sim, from spike/:

      docker run --rm -v "$PWD":/spike -w /spike couchmix-sim python3 tests/test_launcher_ui.py

    With COUCHMIX_SCREENS=<dir> it also saves the screens it renders there.
"""

import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "launcher"))
sys.path.insert(0, HERE)

import library_ui as lib  # noqa: E402

NOW = 1_800_000_000.0


class Names(unittest.TestCase):
    def test_name_from_record_then_manifest_then_url(self):
        self.assertEqual(lib.display_name({"name": " Probe "}), "Probe")
        self.assertEqual(lib.display_name({"name": "", "manifest": {"name": "Blocks"}}), "Blocks")
        self.assertEqual(lib.display_name({"url": "https://x.example/a/My%20Game.cmx?x=1"}), "My Game")
        self.assertEqual(lib.display_name({"url": "https://x.example/"}), "Untitled game")
        self.assertEqual(lib.display_name({"name": 7, "url": "https://x.example/g.CMX"}), "g")


class Sorting(unittest.TestCase):
    def test_recently_played_first_then_newest_added(self):
        games = [
            {"id": "a", "name": "Old", "last_played": NOW - 9000, "added": NOW - 99999},
            {"id": "b", "name": "New", "added": NOW - 10},
            {"id": "c", "name": "Recent", "last_played": NOW - 10},
            {"id": "d", "name": "alpha", "added": NOW - 500},
            {"id": "e", "name": "Beta", "added": NOW - 500},
            {"id": "f", "name": "Iso", "last_played": "2027-01-15T05:00:00+00:00"},  # NOW - 3 h
        ]
        self.assertEqual([g["id"] for g in lib.sort_games(games)], ["c", "a", "f", "b", "d", "e"])


class States(unittest.TestCase):
    def test_row_labels(self):
        cases = [
            ({"state": "installed"}, None, ("Installed", "ok")),
            ({"state": "not_installed"}, None, ("Not installed", "dim")),
            ({"state": "unplayable"}, None, ("Can't be played", "bad")),
            ({"state": "failed", "error": {"kind": "not_found"}}, None, ("Download failed", "bad")),
            ({"state": "failed", "error": {"kind": "interrupted"}}, None, ("Download interrupted", "bad")),
            ({"state": "downloading"}, None, ("Downloading", "busy")),
            ({"state": "downloading"}, {"state": "connecting"}, ("Connecting...", "busy")),
            ({"state": "downloading"}, {"state": "downloading", "got": 42, "total": 100},
             ("Downloading 42%", "busy")),
            ({"state": "downloading"}, {"state": "downloading", "got": 5}, ("Downloading", "busy")),
            ({"state": "downloading"}, {"state": "verifying"}, ("Checking...", "busy")),
            # A newer event wins over the record until the record catches up.
            ({"state": "failed"}, {"state": "connecting"}, ("Connecting...", "busy")),
            ({"state": "downloading"}, {"state": "installed"}, ("Installed", "ok")),
            ({"state": "downloading"}, {"state": "cancelled"}, ("Not installed", "dim")),
            ({"state": "downloading"}, {"state": "interrupted"}, ("Download interrupted", "bad")),
            ({}, None, ("Not installed", "dim")),
        ]
        for rec, dl, want in cases:
            self.assertEqual(lib.row_status(rec, dl), want, (rec, dl))

    def test_old_event_doesnt_override_a_settled_record(self):
        self.assertEqual(lib.state_of({"state": "installed"}, {"state": "failed"}), "installed")

    def test_error_from_event_or_record(self):
        dl = {"state": "failed", "error": {"kind": "offline", "retryable": True}}
        self.assertEqual(lib.error_of({"state": "downloading"}, dl)["kind"], "offline")
        self.assertEqual(lib.error_of({"state": "failed", "error": {"kind": "no_space"}})["kind"], "no_space")
        self.assertEqual(lib.error_of({"state": "unplayable", "reason": "bad_elf", "detail": "x86-64"}),
                         {"kind": "bad_elf", "detail": "x86-64"})
        self.assertEqual(lib.error_of({"state": "downloading"}, {"state": "interrupted"})["kind"], "interrupted")
        self.assertIsNone(lib.error_of({"state": "installed"}))

    def test_a_sentence_for_every_error_kind(self):
        kinds = ["offline", "host_not_found", "publisher_unavailable", "not_found", "access_denied",
                 "secure_connection_failed", "too_many_redirects", "not_a_cart", "too_large",
                 "no_space", "interrupted", "invalid_cart"]
        self.assertEqual(sorted(lib.ERRORS), sorted(kinds))
        self.assertEqual(lib.error_sentence("not_a_cart"), "This address is a web page, not a cartridge.")
        self.assertEqual(lib.error_sentence("something_new"), lib.ERROR_DEFAULT)
        for s in lib.ERRORS.values():
            self.assertTrue(s.endswith("."), s)
        for kind in ("format_unsupported", "runtime_unsupported", "bad_exec", "bad_env", "bad_elf",
                     "static_binary", "no_present", "bad_tree", "save_too_large", "missing_library", "jail_failed"):
            self.assertNotEqual(lib.unplayable_sentence(kind), lib.UNPLAYABLE_DEFAULT, kind)
        for gone in ("abi_unsupported", "abi_too_new", "wasm_frame_yield", "no_wasm", "save_invalid",
                     "bad_net_domains"):
            self.assertEqual(lib.unplayable_sentence(gone), lib.UNPLAYABLE_DEFAULT, gone)

    def test_status_lines(self):
        self.assertEqual(lib.status({"state": "installed"})[:2], ("ok", "Ready to play."))
        tone, text, detail, frac = lib.status({"state": "failed", "error": {"kind": "not_found", "detail": "HTTP 404"}})
        self.assertEqual((tone, text, detail, frac), ("bad", lib.ERRORS["not_found"], "HTTP 404", None))
        tone, text, _, frac = lib.status({"state": "downloading"},
                                         {"state": "downloading", "got": 1_500_000, "total": 6_000_000,
                                          "rate": 2_000_000})
        self.assertEqual((tone, frac), ("busy", 0.25))
        self.assertEqual(text, "Downloading 1.5 MB of 6.0 MB  ·  2.0 MB/s")
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "connecting"})[3], -1.0)
        self.assertIn("save data is kept", lib.status({"state": "not_installed", "has_save": True})[1])
        self.assertEqual(lib.status({"state": "unplayable", "error": {"kind": "runtime_unsupported"}})[1],
                         lib.UNPLAYABLE["runtime_unsupported"])


class Actions(unittest.TestCase):
    def labels(self, rec, dl=None):
        return [a[0] for a in lib.actions(rec, dl)]

    def test_by_state(self):
        self.assertEqual(self.labels({"state": "installed"}),
                         ["Play", "Uninstall", "Remove from library", "Back"])
        self.assertEqual(self.labels({"state": "installed", "has_save": True}),
                         ["Play", "Uninstall", "Remove from library", "Clear save data", "Back"])
        self.assertEqual(self.labels({"state": "downloading"}),
                         ["Cancel download", "Remove from library", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "offline"}}),
                         ["Retry", "Remove from library", "Back"])
        self.assertEqual(self.labels({"state": "failed", "error": {"kind": "interrupted"}}),
                         ["Resume download", "Remove from library", "Back"])
        self.assertEqual(self.labels({"state": "not_installed", "save": {"state": "saved"}}),
                         ["Download", "Remove from library", "Clear save data", "Back"])
        self.assertEqual(self.labels({"state": "unplayable"}), ["Remove from library", "Back"])
        self.assertEqual(self.labels({"state": "unplayable", "has_cart": True}),
                         ["Uninstall", "Remove from library", "Back"])

    def test_commands(self):
        cmds = dict(lib.actions({"state": "installed", "has_save": True}))
        self.assertEqual(cmds, {"Play": "play", "Uninstall": "uninstall", "Remove from library": "remove",
                                "Clear save data": "clear_save", "Back": "back"})
        self.assertEqual(dict(lib.actions({"state": "failed"}))["Retry"], "download")
        for cmd in ("uninstall", "remove", "clear_save"):
            self.assertIn(cmd, lib.CONFIRM)


class Facts(unittest.TestCase):
    def test_unknown_until_downloaded(self):
        rec = {"state": "downloading", "url": "https://x.example/g.cmx"}
        for f in (lib.version_text, lib.players_text, lib.network_text, lib.size_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)
        self.assertEqual(lib.size_text(rec, {"total": 2_500_000}), "2.5 MB")

    def test_manifest_defaults(self):
        rec = {"manifest": {}}
        self.assertEqual(lib.version_text(rec), lib.NOT_PROVIDED)
        self.assertEqual(lib.players_text(rec), "1 player")
        self.assertEqual(lib.network_text(rec), "None. It plays offline.")

    def test_players(self):
        for p, want in [(1, "1 player"), (2, "Up to 2 players"), (4, "Up to 4 players"),
                        (0, lib.NOT_PROVIDED), (5, lib.NOT_PROVIDED), (1.5, lib.NOT_PROVIDED),
                        (True, lib.NOT_PROVIDED), ("2", lib.NOT_PROVIDED), (None, "1 player")]:
            self.assertEqual(lib.players_text({"manifest": {"players": p}}), want, p)
        self.assertEqual(lib.players_text({"players": 3, "manifest": {"players": 1}}), "Up to 3 players")

    def test_network(self):
        self.assertEqual(lib.network_text({"net_domains": ["a.example", "b.example"]}), "a.example, b.example")
        self.assertEqual(lib.network_text({"manifest": {"net": {"domains": ["m.example"]}}}), "m.example")
        self.assertEqual(lib.network_text({"manifest": {"net": {"websocket": ["w.example"]}}}), "w.example")

    def test_save_text(self):
        self.assertEqual(lib.save_text({}), "No save data")
        self.assertEqual(lib.save_text({"has_save": True}), "Save data")
        self.assertEqual(lib.save_text({"save": {"state": "saved", "mtime": NOW - 30}}, NOW),
                         "Save data, last written just now")
        self.assertEqual(lib.save_text({"save": {"state": "saved", "mtime": NOW - 300}}, NOW),
                         "Save data, last written 5 minutes ago")
        self.assertEqual(lib.save_text({"has_save": True, "save_mtime": NOW - 7200}, NOW),
                         "Save data, last written 2 hours ago")
        self.assertEqual(lib.save_text({"save": {"state": "cleared"}}), "Cleared")
        self.assertEqual(lib.save_text({"save_cleared": True}), "Cleared")
        self.assertEqual(lib.save_text({"save": {"state": "none"}, "has_save": True}), "No save data")

    def test_notes(self):
        stubs = ["glA", "glB", "glC", "glD", "glE", "glF"]
        n = lib.notes({"validation": {"gl_stubbed": stubs}, "url": "http://lan:8000/g.cmx",
                       "notes": ["From the supervisor."]})
        self.assertEqual(n[0], "From the supervisor.")
        self.assertIn("glA, glB, glC, glD and 2 more", n[1])
        self.assertIn("isn't secure", n[2])
        self.assertEqual(lib.notes({"url": "https://x.example/g.cmx"}), [])
        self.assertEqual(len(lib.notes({"url": "https://x.example/g.cmx", "not_secure": True})), 1)

    def test_formatting(self):
        self.assertEqual([lib.fmt_size(n) for n in (0, 999, 37_412, 1_500_000, 2_500_000_000)],
                         ["0 bytes", "999 bytes", "37 KB", "1.5 MB", "2.5 GB"])
        self.assertIsNone(lib.fmt_size(None))
        self.assertEqual(lib.fmt_ago(NOW - 59, NOW), "just now")
        self.assertEqual(lib.fmt_ago(NOW - 60, NOW), "1 minute ago")
        self.assertEqual(lib.fmt_ago(NOW - 3600, NOW), "1 hour ago")
        self.assertEqual(lib.fmt_ago(NOW - 100_000, NOW), "yesterday")
        self.assertEqual(lib.fmt_ago(NOW - 3 * 86400, NOW), "3 days ago")
        self.assertTrue(lib.fmt_ago(NOW - 30 * 86400, NOW).startswith("on "))
        self.assertEqual(lib.to_epoch("1970-01-01T00:01:00Z"), 60.0)
        self.assertIsNone(lib.to_epoch("yesterday"))

    def test_cover_is_stable_and_differs_by_id(self):
        a = lib.cover("0123456789abcdef", "Blocks Party")
        self.assertEqual(a, lib.cover("0123456789abcdef", "Blocks Party"))
        self.assertEqual(a["initials"], "BP")
        self.assertNotEqual(a["bg"], lib.cover("fedcba9876543210", "Blocks Party")["bg"])
        self.assertEqual(lib.cover("x", "")["initials"], "?")
        self.assertEqual(lib.cover("x", "the 3rd!")["initials"], "T3")


def store_record(**kw):
    """A record shaped like the supervisor's library (library/store.py
    new_record, then what a download or a run adds)."""
    rec = {"id": "0123456789abcdef", "url": "https://x.example/blocks.cmx",
           "normalized_url": "https://x.example/blocks.cmx", "state": "not_installed",
           "added": NOW - 60, "name": "blocks", "name_source": "url", "version": None, "players": None,
           "domains": [], "notes": [], "gl": None, "stubbed_gl": [], "runtime": None, "creator": None,
           "description": None, "cover": None, "size": None, "sha256": None, "final_url": None,
           "installed_at": None, "validation": None, "error": None, "unplayable": None,
           "partial": None, "last_played": None, "save": {"state": "none", "last_saved": None},
           "has_save": False, "download": None}
    rec.update(kw)
    return rec


def installed(**kw):
    meta = {"name": "Blocks", "version": "2.0", "players": 2, "domains": ["scores.example"],
            "notes": [], "stubbed_gl": []}
    fields = dict(state="installed", size=5_000_000, installed_at=NOW - 30,
                  final_url="https://cdn.x.example/blocks.cmx", validation={"ok": True, "meta": meta},
                  **{k: v for k, v in meta.items() if k != "notes"})
    return store_record(**{**fields, **kw})


class StoreRecords(unittest.TestCase):
    """The supervisor's library writes its records differently from the
    fake: flattened manifest fields that are None until a download, the
    validator's reasons, unplayable kept apart from error."""

    def test_nothing_is_known_before_the_first_download(self):
        rec = store_record(state="failed", error={"kind": "not_found", "retryable": False,
                                                  "detail": "HTTP 404"})
        self.assertFalse(lib.known(rec))
        for f in (lib.version_text, lib.players_text, lib.network_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)

    def test_facts_after_install(self):
        rec = installed()
        self.assertTrue(lib.known(rec))
        self.assertEqual(lib.version_text(rec), "2.0")
        self.assertEqual(lib.players_text(rec), "Up to 2 players")
        self.assertEqual(lib.network_text(rec), "scores.example")
        # The store's None means the manifest's players wasn't 1 to 4.
        self.assertEqual(lib.players_text(installed(players=None)), lib.NOT_PROVIDED)
        self.assertEqual(lib.version_text(installed(version=None)), lib.NOT_PROVIDED)

    def test_save_times(self):
        rec = installed(save={"state": "saved", "last_saved": NOW - 300, "bytes": 8}, has_save=True)
        self.assertEqual(lib.save_text(rec, NOW), "Save data, last written 5 minutes ago")
        summary = {"id": "g", "has_save": True, "last_saved": NOW - 7200}
        self.assertEqual(lib.save_text(summary, NOW), "Save data, last written 2 hours ago")
        self.assertEqual(lib.save_text(installed(save={"state": "cleared", "last_saved": None})), "Cleared")

    def test_unplayable_says_why(self):
        # Refused at validation: the store keeps the reason in unplayable,
        # and the download's error says only invalid_cart.
        old = "the program bin/game is statically linked"
        rec = store_record(state="unplayable", unplayable={"reason": "static_binary", "detail": old,
                                                           "source": "validation"},
                           error={"kind": "invalid_cart", "reason": "static_binary", "detail": old})
        tone, text, detail, _ = lib.status(rec)
        self.assertEqual((tone, text, detail), ("bad", lib.UNPLAYABLE["static_binary"], old))
        self.assertEqual([a[0] for a in lib.actions(rec)], ["Remove from library", "Back"])
        # Refused by the runner: the cart is still there to uninstall.
        rec = installed(state="unplayable", unplayable={"reason": "save_too_large", "detail": "8 MiB",
                                                        "source": "runner"})
        self.assertEqual(lib.status(rec)[1], lib.UNPLAYABLE["save_too_large"])
        self.assertIn("Uninstall", [a[0] for a in lib.actions(rec)])
        for reason in ("bad_tree", "zip_ambiguous", "no_present", "manifest_damaged"):
            rec = store_record(state="unplayable", unplayable={"reason": reason, "detail": "x"})
            self.assertNotEqual(lib.status(rec)[1], lib.UNPLAYABLE_DEFAULT, reason)

    def test_a_cart_that_changed_on_disk(self):
        rec = store_record(state="failed", error={"kind": "invalid_cart", "retryable": False,
                                                  "reason": "cart_changed", "detail": "download it again"})
        self.assertEqual(lib.status(rec)[1], lib.UNPLAYABLE["cart_changed"])
        self.assertEqual(lib.actions(rec)[0], ("Retry", "download"))

    def test_added_while_offline(self):
        # The store files it under not_installed, with the error.
        rec = store_record(error={"kind": "offline", "retryable": True, "detail": "no route"})
        tone, text, detail, _ = lib.status(rec)
        self.assertEqual((tone, text, detail), ("bad", lib.ERRORS["offline"], "no route"))
        self.assertEqual(lib.actions(rec)[0], ("Retry", "download"))
        self.assertEqual(lib.row_status(rec), ("Not installed", "dim"))

    def test_a_cancelled_download_resumes(self):
        rec = store_record(partial={"got": 1_000_000, "total": 5_000_000})
        self.assertEqual(lib.actions(rec)[0], ("Resume download", "download"))
        self.assertEqual(lib.actions(store_record())[0], ("Download", "download"))

    def test_gl_note_once_in_the_launchers_words(self):
        note = "uses 2 GL function(s) this console only stubs (glReadPixels, glFoo); it may not draw correctly"
        rec = installed(stubbed_gl=["glReadPixels", "glFoo"],
                        notes=[note, "players is 7 in the manifest; the console treats it as 1"])
        n = lib.notes(rec)
        self.assertEqual(n[0], "Players is 7 in the manifest; the console treats it as 1.")
        self.assertIn("only stubs here (glReadPixels, glFoo)", n[1])
        self.assertEqual(len(n), 2)

    def test_redirected_to_plain_http(self):
        self.assertEqual(lib.notes(installed()), [])
        n = lib.notes(installed(final_url="http://cdn.x.example/blocks.cmx"))
        self.assertEqual(n, ["It was downloaded over plain http, which isn't secure."])
        n = lib.notes(installed(url="http://x.example/blocks.cmx"))
        self.assertEqual(n, ["Its address is plain http, which isn't secure."])

    def test_add_refusals(self):
        self.assertEqual(lib.add_error({"ok": False, "error": "bad_url", "reason": "bad_scheme",
                                        "detail": "ftp: addresses aren't supported"}),
                         lib.ADD_ERRORS["bad_scheme"])
        self.assertEqual(lib.add_error({"ok": False, "error": "unsupported_scheme"}),
                         lib.ADD_ERRORS["unsupported_scheme"])
        self.assertEqual(lib.add_error({"ok": False, "error": "bad_url", "reason": "new_rule"}), lib.ADD_DEFAULT)

    def test_command_refusals(self):
        names = {"b": "Starfield"}.get
        self.assertEqual(lib.command_error({"error": "busy", "busy": "b"}, names),
                         "Starfield is downloading. Wait for it to finish, or cancel it first.")
        self.assertEqual(lib.command_error({"error": "running", "detail": "quit the game first"}),
                         "Quit the game first.")
        self.assertEqual(lib.command_error({"error": "odd", "detail": "the disk said no"}), "The disk said no.")
        self.assertEqual(lib.command_error({"error": "odd"}), lib.COMMAND_DEFAULT)

    def test_malformed_values_dont_raise(self):
        rec = {"id": "g", "url": "http://[::1/broken.cmx"}
        self.assertEqual(lib.display_name(rec), "Untitled game")
        self.assertEqual(lib.notes(rec), [])
        dl = {"state": "downloading", "got": 7_000, "total": 5_000}
        self.assertEqual(lib.row_status({"state": "downloading"}, dl), ("Downloading 100%", "busy"))
        self.assertEqual(lib.fmt_ago(-1e300, NOW), "a long time ago")


# ── the launcher, headless ──

try:
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    import pygame  # noqa: F401
    import couchmix_launcher as cl
except ImportError:
    cl = None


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
                elif cmd in ("set_pads",):
                    r = {"ok": True}
                else:
                    r = {"ok": False, "error": f"unknown command {cmd!r}"}
                r["reply_to"] = cmd
                conn.sendall((json.dumps(r) + "\n").encode())


class Driver:
    """A headless launcher and a pretend pad to drive it with: presses as
    couchmix-input sends them (its own tests cover the pad side). Needs
    self.tmp (results go there) and self.sock (the supervisor's socket).
    test_launcher_library.py uses it too."""

    PAD = {"key": "test-pad", "slot": 0, "name": "Xbox 360 Controller", "battery": None,
           "has_home": True, "silent": False}

    def launcher(self):
        args = types.SimpleNamespace(socket=self.sock, bt_socket=os.path.join(self.tmp, "none.sock"),
                                     input_socket=os.path.join(self.tmp, "no-input.sock"),
                                     system_socket=os.path.join(self.tmp, "no-system.sock"),
                                     results=self.tmp, windowed=True, size="1920x1080")
        la = cl.Launcher(args)
        la.setup()
        la.handle_input({"event": "pads", "pads": [dict(self.PAD)]})
        self.presses = []
        orig = la.press

        def press(action, source, key=None):
            self.presses.append(action)
            return orig(action, source, key)
        la.press = press
        self.la = la
        return la

    def pump(self, until=None, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.la.tick()
            if until and until():
                return True
            time.sleep(0.01)
        return until is None

    def button(self, action, repeat=False):
        """A press and release from couchmix-input. Home it sends to the
        supervisor itself before the launcher hears of it, so this does too."""
        msg = {"event": "press", "t": time.monotonic(), "action": action, "slot": 0, "key": "test-pad",
               "repeat": repeat, "via": "button"}
        if action == "home":
            msg["sent"] = {"running": "home", "paused": "resume"}.get(self.la.state)
            if msg["sent"]:
                self.la.client.send(cmd=msg["sent"])
        self.la.handle_input(msg)
        if not repeat:
            self.la.handle_input({"event": "release", "t": time.monotonic(), "action": action, "slot": 0,
                                  "key": "test-pad"})
        self.pump(timeout=0.05)

    def tap(self, name, n=1):
        """A button by name; "confirm" is A, as osk.plan() says it."""
        action = {"a": "confirm", "b": "back"}.get(name, name)
        for _ in range(n):
            self.button(action)

    def type_with_pad(self, url):
        """Type url on the on-screen keyboard and submit it, with the
        presses osk.plan() works out."""
        self.assertEqual(self.la.screen, "add")
        for name in cl.osk.plan(url):
            self.tap(name)

    def shot(self, name):
        if self.shots:
            os.makedirs(self.shots, exist_ok=True)
            self.la.draw(self.la.surface)
            pygame.image.save(self.la.surface, os.path.join(self.shots, name + ".png"))

    def logged(self, kind):
        with open(os.path.join(self.tmp, "launcher.jsonl")) as f:
            return [r for r in map(json.loads, f) if r["kind"] == kind]

    def tap_to(self, label):
        """Move along the game page's buttons to label."""
        labels = [a[0] for a in self.la.page_actions()]
        sel = self.la.page_index(self.la.page_actions())
        self.tap("right", (labels.index(label) - sel) % len(labels))
        self.assertEqual(self.la.page_actions()[self.la.page_index(self.la.page_actions())][0], label)


@unittest.skipIf(cl is None, "needs pygame (run it in the sim image)")
class Headless(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="m3ui-")
        self.sock = os.path.join(self.tmp, "sup.sock")
        self.shots = os.environ.get("COUCHMIX_SCREENS")

    def start_fake(self, play_seconds=0.6):
        import fake_library_supervisor as fls
        args = types.SimpleNamespace(socket=self.sock, carts=None, seed="demo", play_seconds=play_seconds)
        self.fake = fls.Fake(args)
        threading.Thread(target=self.fake.serve, daemon=True).start()
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)

    def test_add_a_game_with_the_pad_then_play_and_remove_it(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        items = la.lib_items()
        self.assertEqual(items[0][1]["name"], "Probe")  # played most recently
        self.assertEqual([k for k, _ in items[-2:]], [("add",), ("controllers",)])
        self.shot("library")

        # Up wraps to Controllers, then Add a game.
        self.tap("up", 2)
        self.tap("a")
        self.assertEqual(la.screen, "add")
        self.assertEqual(la.kb.text, "https://")
        self.tap("down", 4)  # the shortcut row
        self.tap("a")
        self.assertEqual(la.kb.text, "https://github.com/")
        # The real keyboard and the pad together: type, then fix it up.
        la.handle_pygame(pygame.event.Event(pygame.TEXTINPUT, text="me/demo/releases/download/v1/demo.cmxx"))
        self.assertIsNone(la.kb.focused(), "typing moves focus to the field")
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

        # Progress, then installed.
        self.assertTrue(self.pump(lambda: (la.downloads.get(gid) or {}).get("state") == "downloading"))
        self.shot("game-downloading")
        self.assertTrue(self.pump(lambda: la.page_rec.get("state") == "installed", timeout=15))
        seen = [r["state"] for r in self.logged("download_seen") if r["id"] == gid]
        self.assertEqual(seen[0], "connecting")
        self.assertEqual(seen[-1], "installed")
        self.assertEqual(la.page_actions()[0], ("Play", "play"))
        self.shot("game-installed")

        # Play: the fake runs it briefly and it comes back with a save.
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.state == "running"))
        self.assertTrue(self.pump(lambda: la.state == "idle" and lib.has_save(la.page_rec), timeout=5))
        self.assertEqual(la.screen, "game", "back on the game page after playing")
        self.assertTrue(lib.save_text(la.page_rec).startswith("Save data, last written just now"))
        self.assertEqual(self.logged("play_press")[-1]["id"], gid)
        self.assertEqual(self.logged("save_seen")[-1]["id"], gid)

        # Clear save data asks first; B keeps it.
        labels = [a[0] for a in la.page_actions()]
        self.tap("right", labels.index("Clear save data"))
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
        acts = la.page_actions()
        labels = [a[0] for a in acts]
        self.assertNotIn("Clear save data", labels)
        sel = la.page_index(acts)
        self.tap("right", (labels.index("Remove from library") - sel) % len(labels))
        self.tap("a")
        self.assertEqual(la.confirm["cmd"], "remove")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "library" and gid not in [g["id"] for g in la.games]))
        self.assertTrue(self.logged("remove_press"))

    def test_failed_download_explains_and_retries(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_add()
        la.type_text("x.example/fail-offline/g.cmx", paste=True)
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
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_add()
        la.type_text("ftp://example.com/x.cmx", paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.add_error))
        self.assertEqual(la.screen, "add")
        self.assertEqual(la.add_error, lib.ADD_ERRORS["bad_scheme"])
        self.shot("add-refused")
        la.kb = cl.osk.Keyboard()
        self.tap("start")  # nothing typed yet
        self.assertEqual(la.add_error, "Type the game's address first.")
        self.tap("b")
        self.assertEqual(la.screen, "library")
        self.assertEqual(la.lib_key, ("add",), "focus comes back to Add a game")

    def test_duplicate_opens_the_existing_game(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        probe = next(g for g in la.games if g["name"] == "Probe")
        la.open_add()
        la.type_text(probe["url"], paste=True)
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        self.assertEqual(la.page, probe["id"])
        self.assertIn("already in your library", la.toast[0])

    def test_pad_home_is_left_to_couchmix_input(self):
        """couchmix-input pauses the game itself; the launcher sending home
        too would get an error back and show it."""
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        sent = []
        orig = la.client.send
        la.client.send = lambda **m: sent.append(m["cmd"]) or orig(**m)
        la.state = "running"
        la.handle_input({"event": "press", "action": "home", "slot": 0, "key": "test-pad", "sent": "home"})
        self.assertNotIn("home", sent)
        self.assertEqual(self.logged("home_press")[-1]["sent"], "home")
        # F1 on a real keyboard isn't a pad: the launcher sends it.
        la.handle_pygame(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_F1, mod=0, unicode="", scancode=0))
        self.assertEqual(sent, ["home"])

    def test_repeats_and_the_controllers_line(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        self.tap("down")
        for _ in range(3):
            self.button("down", repeat=True)
        self.assertEqual(la.lib_idx, 4)
        la.handle_input({"event": "pads", "pads": [
            dict(self.PAD, battery="80%"), dict(self.PAD, key="p2", slot=1, name="DualSense", silent=True),
            dict(self.PAD, key="p3", slot=None, name="Unnumbered")]})
        self.assertEqual([p["key"] for p in la.numbered()], ["test-pad", "p2"])
        la.draw(la.surface)
        self.shot("library-pads")
        la.handle_input({"event": "disconnected", "socket": True})
        self.assertEqual(la.pads, [])

    def test_every_game_page_renders(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        for g in list(la.games):
            la.open_game(g["id"])
            self.assertTrue(self.pump(lambda: "save" in la.page_rec))  # the full record
            self.shot("game-" + lib.display_name(g).split()[0].lower())
            la.close_game()
        # And the scrolled library, focus at the bottom.
        la.lib_key = ("controllers",)
        self.shot("library-bottom")

    def test_controllers_and_pairing_still_work(self):
        """Against couchmix_bt's fake backend (one paired pad, and discovery
        that finds a new one after 2 s): the pairing screen pairs it, B
        closes it and its session, and a pad is forgotten from Controllers."""
        import subprocess
        bt_sock = os.path.join(self.tmp, "bt.sock")
        bt = subprocess.Popen([sys.executable, os.path.join(HERE, "..", "bt", "couchmix_bt.py"),
                               "--backend", "fake", "--socket", bt_sock, "--results", self.tmp],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.start_fake()
            la = self.launcher()
            la.bt = cl.Client(bt_sock, la.bt_inbox)
            self.assertTrue(self.pump(lambda: la.has_library and la.bt_up and la.bt_pads))
            self.tap("up")  # wraps to Controllers
            self.tap("a")
            self.assertEqual(la.screen, "controllers")
            self.tap("a")  # Pair controllers
            self.assertEqual(la.screen, "pairing")
            self.assertTrue(self.pump(lambda: [r for r in self.logged("pair_pad") if r["state"] == "connecting"],
                                      timeout=15))
            self.shot("pairing")
            self.tap("b")
            self.assertEqual(la.screen, "controllers")
            self.assertTrue(self.logged("pair_cancel_sent") or self.logged("pair_done"))
            first = la.controller_items()[1][1][1]
            self.tap("down")
            self.tap("a")  # Forget the first pad
            self.assertEqual(self.logged("forget_press")[-1]["address"], first)
            self.tap("b")
            self.assertEqual(la.screen, "library")
            self.assertEqual(la.lib_key, ("controllers",), "focus comes back to Controllers")
        finally:
            bt.terminate()
            bt.wait()

    def fake_bt(self, la):
        import fake_bt
        bt = fake_bt.FakeBt(os.path.join(self.tmp, "fbt.sock"))
        self.addCleanup(bt.close)
        la.bt = cl.Client(bt.path, la.bt_inbox)
        self.assertTrue(self.pump(lambda: la.bt_up))
        return bt

    def test_two_pads_pair_in_one_visit(self):
        self.start_fake()
        la = self.launcher()
        bt = self.fake_bt(la)
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_controllers()
        self.tap("a")  # Pair controllers
        self.assertEqual(la.screen, "pairing")
        self.assertTrue(self.pump(lambda: bt.session and la.pair_session and la.pair_session["id"]))
        self.assertEqual({k: v for k, v in bt.sent("pair_start")[0].items() if k != "t"},
                         {"cmd": "pair_start", "multi": True, "rssi_min": -85})
        pads = [dict(self.PAD)]
        for i, (address, name) in enumerate([("E4:17:D8:00:00:01", "Pro Controller"),
                                             ("1C:A0:B8:00:00:02", "Wireless Controller")]):
            bt.advertise(address, name)
            self.assertTrue(self.pump(lambda: bt.paired.get(address) and address in la.pair_pads))
            pads.append({"key": address.lower(), "slot": i + 1, "name": name})
            la.handle_input({"event": "pads", "pads": list(pads)})
        self.assertEqual([r[:3] for r in la.pair_rows()],
                         [("P1", "Xbox 360 Controller", "connected"), ("P2", "Pro Controller", "paired"),
                          ("P3", "Wireless Controller", "paired")])
        self.shot("pairing-two")
        self.assertEqual(len(bt.sessions), 1)
        self.tap("up")
        self.assertEqual(la.screen, "pairing", "only B or Done closes it")
        self.tap("b")
        self.assertEqual(la.screen, "controllers")
        self.assertTrue(self.pump(lambda: bt.session is None))
        self.assertEqual(len(bt.sessions), 1)

    def test_a_restarted_manager_numbers_its_sessions_from_1_again(self):
        """A session cancelled before the manager restarted has the id of
        the new one's first: the new one's pads still show."""
        import fake_bt
        self.start_fake()
        la = self.launcher()
        bt = self.fake_bt(la)
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_controllers()
        self.tap("a")  # Pair controllers: session 1
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"] == 1))
        self.tap("b")
        self.assertTrue(self.pump(lambda: bt.session is None))
        bt.close()
        self.assertTrue(self.pump(lambda: not la.bt_up))
        bt = fake_bt.FakeBt(bt.path)  # numbers from 1 again
        self.addCleanup(bt.close)
        self.assertTrue(self.pump(lambda: la.bt_up, timeout=3))
        self.tap("a")  # Pair controllers again: session 1 again
        self.assertTrue(self.pump(lambda: la.pair_session and la.pair_session["id"] == 1))
        bt.advertise("E4:17:D8:00:00:01", "Pro Controller")
        self.assertTrue(self.pump(lambda: "E4:17:D8:00:00:01" in la.pair_pads))

    def test_opens_by_itself_with_no_pad_and_stays(self):
        self.start_fake()
        la = self.launcher()
        bt = self.fake_bt(la)
        la.handle_input({"event": "pads", "pads": []})
        t0 = time.monotonic()
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))
        self.assertGreater(time.monotonic() - t0, 2.5, "after the grace")
        self.assertEqual(self.logged("pair_open")[-1]["why"], "no_controller")
        self.assertEqual(la.pair_line()[0], cl.NO_PAD_LINE)
        self.assertTrue(self.pump(lambda: bt.session is not None))
        self.shot("pairing-no-controller")
        la.handle_input({"event": "pads", "pads": [dict(self.PAD)]})
        self.pump(timeout=0.5)
        self.assertEqual(la.screen, "pairing")
        self.tap("a")  # Done
        self.assertEqual(la.screen, "library")
        self.assertTrue(self.pump(lambda: bt.session is None))

    def test_a_brief_drop_shows_nothing(self):
        self.start_fake()
        la = self.launcher()
        self.fake_bt(la)
        la.handle_input({"event": "pads", "pads": []})
        self.pump(timeout=1.5)
        la.handle_input({"event": "pads", "pads": [dict(self.PAD)]})
        self.pump(timeout=2.5)
        self.assertEqual(la.screen, "library")

    def test_a_silent_pad_is_still_connected(self):
        """The 8BitDo's reports stalled for seconds at a time on the Pi while
        it sat connected: that's no reason for the pairing screen."""
        self.start_fake()
        la = self.launcher()
        self.fake_bt(la)
        la.handle_input({"event": "pads", "pads": [dict(self.PAD, silent=True)]})
        self.pump(timeout=4)
        self.assertEqual(la.screen, "library")
        la.handle_input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))

    def test_over_a_game_whose_last_pad_dropped(self):
        self.start_fake(play_seconds=60)
        la = self.launcher()
        bt = self.fake_bt(la)
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        la.client.send(cmd="launch", game=la.games[0]["id"])
        self.assertTrue(self.pump(lambda: la.state == "running"))
        la.handle_input({"event": "pads", "pads": []})
        la.client.send(cmd="pad_lost", key="test-pad", why="removed")
        self.assertTrue(self.pump(lambda: la.state == "paused"))
        self.assertTrue(self.pump(lambda: la.screen == "pairing", timeout=6))
        self.assertTrue(self.pump(lambda: bt.session is not None))
        self.shot("pairing-over-paused-game")
        la.handle_input({"event": "pads", "pads": [dict(self.PAD)]})
        self.tap("b")
        self.assertEqual((la.state, la.screen), ("paused", "library"))
        self.assertTrue(self.pump(lambda: bt.session is None))
        self.tap("a")  # Resume, the Home menu's first item
        self.assertTrue(self.pump(lambda: la.state == "running"))
        la.client.send(cmd="force_quit")

    def test_restarted_over_a_game_whose_last_pad_dropped(self):
        """The launcher restarts with the pairing screen up over the game:
        the new one never saw the pad go, but the game's slots name it, so
        the screen comes back (and with it, scanning)."""
        self.start_fake(play_seconds=60)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        la.client.send(cmd="set_pads", pads={"0": "test-pad"})
        la.client.send(cmd="launch", game=la.games[0]["id"])
        self.assertTrue(self.pump(lambda: la.state == "running"))
        la.client.send(cmd="pad_lost", key="test-pad", why="removed")
        self.assertTrue(self.pump(lambda: la.state == "paused"))
        # A new launcher, whose first pads list is empty.
        la2 = cl.Launcher(types.SimpleNamespace(socket=self.sock, bt_socket=os.path.join(self.tmp, "none.sock"),
                                                input_socket=os.path.join(self.tmp, "no-input.sock"),
                                                system_socket=os.path.join(self.tmp, "no-system.sock"),
                                                results=self.tmp, windowed=True, size="1920x1080"))
        la2.setup()
        self.la = la2
        bt = self.fake_bt(la2)
        la2.handle_input({"event": "pads", "pads": []})
        self.assertTrue(self.pump(lambda: la2.state == "paused"))
        self.assertTrue(self.pump(lambda: la2.screen == "pairing", timeout=6))
        self.assertTrue(self.pump(lambda: bt.session is not None))
        la2.client.send(cmd="force_quit")

    def test_the_power_button_opens_the_power_menu(self):
        self.start_fake(play_seconds=60)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        la.power_pressed()
        self.assertEqual((la.power_menu, la.power_sel, la.screen), (True, 2, "library"))
        self.shot("power-menu")
        self.tap("a")  # Cancel
        self.assertFalse(la.power_menu)
        la.power_pressed()
        self.tap("up")
        self.tap("a")  # Shut down: its confirm
        self.assertEqual((la.power_ask, la.power_ask_yes), ("poweroff", False))
        self.shot("power-confirm")
        self.tap("a")  # on Cancel
        self.assertIsNone(la.power_ask)
        self.assertEqual(self.logged("power_cancel")[-1]["why"], "confirm")
        la.power_pressed()
        self.tap("up")
        self.tap("a")
        self.tap("left")
        self.assertTrue(la.power_ask_yes)
        self.shot("power-confirm-yes")
        self.tap("right")
        self.assertFalse(la.power_ask_yes)
        la.handle_input({"event": "pads", "pads": []})  # the pad that chose it went
        self.assertIsNone(la.power_ask)
        la.handle_input({"event": "pads", "pads": [dict(self.PAD)]})
        la.power_pressed()
        self.tap("up")
        self.tap("a")
        self.tap("left")
        self.tap("a")  # Shut down, with no couchmix-system here
        self.assertEqual(self.logged("power_press")[-1]["action"], "poweroff")
        self.assertIsNone(la.power_ask)
        # Over a game: paused first, then the menu.
        la.client.send(cmd="launch", game=la.games[0]["id"])
        self.assertTrue(self.pump(lambda: la.state == "running"))
        la.power_pressed()
        self.assertTrue(self.pump(lambda: la.state == "paused" and la.power_menu))
        self.tap("b")
        self.assertFalse(la.power_menu)
        la.client.send(cmd="force_quit")
        self.assertTrue(self.pump(lambda: la.state == "idle"))
        # On the Pi one press of the button comes both ways, from its evdev
        # node and from labwc as a key: one press (milestone 013).
        n = len(self.logged("power_button"))
        la.power_pressed("button")
        la.power_pressed("key")
        self.assertTrue(la.power_menu)
        self.assertEqual([r["via"] for r in self.logged("power_button")[n:]], ["button"])
        self.assertEqual([(r["via"], r["first"]) for r in self.logged("power_button_echo")], [("key", "button")])
        self.tap("b")
        self.tap("up")  # another press between: the next one is its own
        la.power_pressed("key")
        self.assertTrue(la.power_menu)
        self.assertEqual(len(self.logged("power_button")), n + 2)

    def test_hints_name_the_pads_buttons(self):
        self.start_fake()
        la = self.launcher()
        la.handle_input({"event": "pads", "pads": [dict(self.PAD, layout="playstation")]})
        self.tap("right")
        self.assertEqual(la.hint_text([("A", "select"), ("B", "back")]), "×: select    ○: back")
        la.handle_input({"event": "pads", "pads": [dict(self.PAD, layout="nintendo")]})
        self.assertEqual(la.hint_text([("A", "select"), ("LB/RB", "move")]), "A: select    L/R: move")
        la.draw(la.surface)

    def test_falls_back_without_a_library(self):
        StubLegacy(self.sock)
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library is False and la.carts))
        self.assertEqual([k for k, _ in la.lib_items()],
                         [("cart", "hang.cmx"), ("cart", "probe.cmx"), ("controllers",)])
        self.tap("down")
        self.tap("a")
        self.assertEqual(self.logged("launch_press")[-1]["cart"], "probe.cmx")
        self.assertEqual(len(self.logged("library_unsupported")), 1)
        self.shot("legacy")

    # ── found in review ──

    def test_a_cart_name_pygame_cant_draw_doesnt_crash_it(self):
        """pygame raises on a NUL or a lone surrogate, and a manifest's name
        can carry both: the launcher would die every time it drew the
        library."""
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        bad = {"id": "badbadbadbadbad0", "name": "Evil\x00Game\ud800\x1b[2J", "state": "installed",
               "url": "http://[::1/evil.cmx", "notes": ["a note with a \x00 in it"], "version": "1\x00"}
        la.games.insert(0, bad)
        la.lib_key = ("game", bad["id"])
        la.draw(la.surface)
        la.open_game(bad["id"])
        la.page_rec = dict(bad, save={"state": "saved", "mtime": NOW})
        la.draw(la.surface)
        la.say(bad["name"] + " is ready to play.")
        la.message = "Couldn't save " + bad["name"]
        la.draw(la.surface)
        self.assertEqual(cl.safe("Evil\x00Game\ud800\tx"), "EvilGame x")

    def test_a_stale_download_doesnt_outlive_the_supervisor(self):
        """A "downloading" event outranks the record. If the supervisor
        restarts mid-download, no event ends it: the record has to."""
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        probe = next(g for g in la.games if g["name"] == "Probe")
        la.downloads[probe["id"]] = {"event": "download", "id": probe["id"], "state": "downloading",
                                     "got": 5, "total": 10}
        self.assertEqual(lib.row_status(probe, la.downloads[probe["id"]])[0], "Downloading 50%")
        la.refresh_library()
        self.assertTrue(self.pump(lambda: probe["id"] not in la.downloads))
        # And a lost connection drops them all.
        star = next(g for g in la.games if g["state"] == "downloading")
        self.assertTrue(self.pump(lambda: star["id"] in la.downloads))
        la.handle_msg({"event": "disconnected", "socket": True})
        self.assertEqual(la.downloads, {})

    def test_replies_are_matched_to_games_in_order(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        probe = next(g for g in la.games if g["name"] == "Probe")
        missing = next(g for g in la.games if g["state"] == "failed")
        la.open_game(probe["id"])
        la.game_action("download")  # refused: it's installed
        la.open_game(missing["id"])
        la.game_action("download")  # starts
        self.assertTrue(self.pump(lambda: self.logged("command_refused")))
        self.assertEqual(self.logged("command_refused")[-1]["id"], probe["id"])
        self.assertEqual(la.message, "It's already installed.")
        # The store's "busy" names the game in the way.
        la.pending["download"] = [missing["id"]]
        la.handle_msg({"reply_to": "download", "ok": False, "error": "busy", "busy": probe["id"]})
        self.assertEqual(la.message, "Probe is downloading. Wait for it to finish, or cancel it first.")

    def test_b_on_the_keyboard_keeps_what_was_typed(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_add()
        la.type_text("x.example/long/way/to/type.cmx")
        self.tap("b")
        self.assertEqual(la.screen, "library")
        self.tap("a")  # focus is on Add a game
        self.assertEqual(la.kb.text, "https://x.example/long/way/to/type.cmx")
        self.shot("add-draft")
        self.tap("start")
        self.assertTrue(self.pump(lambda: la.screen == "game"))
        la.close_game()
        la.open_add()
        self.assertEqual(la.kb.text, "https://", "once added, the keyboard starts fresh")

    def test_ctrl_v_reads_the_modifiers_the_key_came_with(self):
        """By the time a frame's events are read, a quick Ctrl+V has let go
        of Ctrl: the event's own mod says it was held."""
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_add()
        orig = cl.clipboard_text
        cl.clipboard_text = lambda: "https://x.example/pasted.cmx\n"
        try:
            la.handle_pygame(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_v, mod=pygame.KMOD_LCTRL,
                                                unicode="v", scancode=0))
        finally:
            cl.clipboard_text = orig
        self.assertEqual(la.kb.text, "https://x.example/pasted.cmx")
        self.assertEqual(self.logged("paste")[-1]["chars"], len("https://x.example/pasted.cmx"))

    def test_a_late_add_reply_doesnt_throw_away_new_typing(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library))
        la.open_add()
        la.type_text("x.example/first.cmx")
        la.submit_add()
        la.add_pending = None  # as if it timed out before the reply came
        la.type_text("-second")
        self.assertTrue(self.pump(lambda: self.logged("add_reply")))
        self.assertEqual(la.screen, "add")
        self.assertEqual(la.kb.text, "https://x.example/first.cmx-second")
        # An answer while still waiting opens the game, as usual.
        la.kb = cl.osk.Keyboard("https://x.example/third.cmx")
        la.submit_add()
        self.assertTrue(self.pump(lambda: la.screen == "game"))

    def test_save_reports(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        probe = next(g for g in la.games if g["name"] == "Probe")
        la.handle_msg({"event": "save_failed", "game": probe["id"], "id": probe["id"], "reason": "write_failed"})
        self.assertEqual(la.message, "Couldn't save Probe. Any earlier save is kept.")
        la.handle_msg({"event": "saved", "game": probe["id"], "id": probe["id"]})
        self.assertIsNone(la.message, "a save that worked takes it back")
        la.handle_msg({"event": "save_set_aside", "game": probe["id"], "id": probe["id"]})
        self.assertIn("Probe's save data didn't match the game", la.message)

    def test_added_while_another_downloads(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        star = next(g for g in la.games if g["state"] == "downloading")
        la.open_add()
        la.add_url = "https://x.example/g.cmx"
        la.add_pending = time.monotonic()
        la.handle_msg({"reply_to": "add", "ok": True, "id": star["id"], "duplicate": False,
                       "started": False, "not_started": "busy", "busy": star["id"]})
        self.assertEqual(la.screen, "game")
        self.assertIn("starfield-racer is downloading", la.toast[0])

    def test_a_blocked_game_can_be_played_anyway(self):
        """After repeated failures the supervisor refuses to start a game
        until its count is reset: Play anyway does that from the pad."""
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        probe = next(g for g in la.games if g["name"] == "Probe")
        la.open_game(probe["id"])
        la.handle_msg({"event": "rejected", "game": probe["id"], "cart": probe["id"],
                       "reason": "repeated_failures", "detail": "failed 3 times in a row; reset to try again"})
        # The launch reply comes after the event, and doesn't overwrite it.
        la.handle_msg({"reply_to": "launch", "ok": False, "reason": "repeated_failures",
                       "detail": "failed 3 times in a row; reset to try again"})
        self.assertIn("Choose Play anyway", la.message)
        self.assertEqual(la.page_actions()[0], ("Play anyway", "play"))
        sent = []
        orig = la.client.send
        la.client.send = lambda **m: sent.append(m["cmd"]) or orig(**m)
        self.tap("a")
        self.assertEqual(sent[:2], ["reset_failures", "launch"])
        self.assertTrue(self.logged("play_press")[-1]["anyway"])
        self.assertEqual(la.page_actions()[0][0], "Play")

    def test_an_unknown_size_download_animates_at_20_fps(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        star = next(g for g in la.games if g["state"] == "downloading")
        la.open_game(star["id"])
        la.downloads[star["id"]] = {"id": star["id"], "state": "connecting"}
        la.dirty = True
        la.tick()
        self.assertFalse(la.dirty)
        self.assertIsNotNone(la.redraw_at, "the next frame is booked, not drawn at once")

    def test_a_supervisor_without_a_library_closes_the_game_page(self):
        self.start_fake()
        la = self.launcher()
        self.assertTrue(self.pump(lambda: la.has_library and la.games))
        la.open_game(la.games[0]["id"])
        la.handle_msg({"reply_to": "library", "ok": False, "error": "unknown command 'library'"})
        self.assertEqual((la.screen, la.has_library), ("library", False))


if __name__ == "__main__":
    unittest.main()
