#!/usr/bin/env python3
"""Tests for couchmix_launcher/library_ui.py: what the library and game
pages say, from the supervisor's records. Standard library only.

  python3 -m unittest tests.test_library_ui     (from launcher/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from couchmix_launcher import library_ui as lib  # noqa: E402

NOW = 1_800_000_000.0


class Names(unittest.TestCase):
    def test_display_name(self):
        self.assertEqual(lib.display_name({"id":"dev:app", "name":"Game"}), "Game")
        self.assertEqual(lib.display_name({"repo":"studio/game"}), "studio/game")



class Sorting(unittest.TestCase):
    def test_recently_played_first_then_newest_added(self):
        games = [
            {"id": "a", "name": "Old", "last_played": NOW - 9000, "added": NOW - 99999},
            {"id": "b", "name": "New", "added": NOW - 10},
            {"id": "c", "name": "Recent", "last_played": NOW - 10},
            {"id": "d", "name": "alpha", "added": NOW - 500},
            {"id": "e", "name": "Beta", "added": NOW - 500},
        ]
        self.assertEqual([g["id"] for g in lib.sort_games(games)], ["c", "a", "b", "d", "e"])


class States(unittest.TestCase):
    def test_row_labels(self):
        cases = [
            (None, "Downloading"),
            ({"state": "connecting"}, "Connecting..."),
            ({"state": "downloading", "got": 42, "total": 100}, "Downloading 42%"),
            ({"state": "downloading", "got": 5}, "Downloading"),
            ({"state": "verifying"}, "Checking..."),
            ({"state": "verifying", "checked": 3 << 30, "to_check": 8 << 30}, "Checking 37%"),
            ({"state": "verifying", "checked": 5, "to_check": 0}, "Checking..."),
        ]
        for dl, want in cases:
            self.assertEqual(lib.row_status(dl), want, dl)

    def test_a_newer_event_wins_until_the_record_catches_up(self):
        for rec, dl, want in [({"state": "failed"}, {"state": "connecting"}, "downloading"),
                              ({"state": "downloading"}, {"state": "installed"}, "installed"),
                              ({"state": "downloading"}, {"state": "cancelled"}, "not_installed"),
                              ({"state": "downloading"}, {"state": "interrupted"}, "failed"),
                              ({}, None, "not_installed")]:
            self.assertEqual(lib.state_of(rec, dl), want, (rec, dl))

    def test_old_event_doesnt_override_a_settled_record(self):
        self.assertEqual(lib.state_of({"state": "installed"}, {"state": "failed"}), "installed")

    def test_error_from_event_or_record(self):
        dl = {"state": "failed", "error": {"kind": "offline", "retryable": True}}
        self.assertEqual(lib.error_of({"state": "downloading"}, dl)["kind"], "offline")
        self.assertEqual(lib.error_of({"state": "failed", "error": {"kind": "no_space"}})["kind"], "no_space")
        self.assertEqual(lib.error_of({"state": "downloading"}, {"state": "interrupted"})["kind"], "interrupted")
        self.assertIsNone(lib.error_of({"state": "installed"}))



    def test_status_lines(self):
        self.assertEqual(lib.status({"state": "installed"})[:2], ("ok", "Ready to play."))
        tone, text, detail, frac = lib.status({"state": "failed", "error": {"kind": "not_found", "detail": "HTTP 404"}})
        self.assertEqual((tone, text, detail, frac), ("bad", lib.ERRORS["not_found"], "HTTP 404", None))
        tone, text, detail, frac = lib.status({"state": "downloading"},
                                             {"state": "downloading", "got": 1_500_000, "total": 6_000_000,
                                              "rate": 2_000_000})
        self.assertEqual((tone, frac), ("busy", 0.25))
        self.assertEqual(text, "Downloading 1.5 MB of 6.0 MB")
        self.assertEqual(detail, "2.0 MB/s  ·  About 3 sec left")
        self.assertEqual(lib.transfer_detail({"rate": 0, "total": 100}), "0 bytes/s  ·  Waiting for data")
        self.assertEqual(lib.transfer_detail({"rate": 2_000_000}), "2.0 MB/s")
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "connecting"})[3], -1.0)
        # Checking a big release is minutes on the Pi: how far it's got.
        tone, text, _, frac = lib.status({"state": "downloading"},
                                         {"state": "verifying", "checked": 1 << 30, "to_check": 4 << 30})
        self.assertEqual((tone, text, frac), ("busy", "Checking the release... 25%", 0.25))
        self.assertEqual(lib.status({"state": "downloading"}, {"state": "verifying"})[1:4:2],
                         ("Checking the release...", 1.0), "a worker that doesn't say")
        self.assertIn("save data is kept", lib.status({"state": "not_installed", "has_save": True})[1])
        self.assertEqual(lib.status({"state": "unplayable", "error": {"kind": "runtime_unsupported"}})[1],
                         lib.UNPLAYABLE["runtime_unsupported"])


class NoSpace(unittest.TestCase):
    def test_says_what_it_needs_and_whats_free(self):
        e = {"kind": "no_space", "retryable": True, "need": 17_400_000_000, "free": 4_100_000_000,
             "detail": "needs 16 GiB more and 256 MiB kept free; 3.8 GiB is free"}
        tone, text, detail, _ = lib.status({"state": "failed", "error": e})
        self.assertEqual(text, "Not enough free space: it needs 17.4 GB, and 4.1 GB is free. "
                               "Delete a game to make room.")
        self.assertIsNone(detail, "the sizes are in the sentence, in the units Storage uses")
        self.assertEqual(lib.status({"state": "not_installed", "error": e})[1], text)

    def test_without_sizes_the_plain_sentence(self):
        # A disk that filled up with no size known (no Content-Length).
        e = {"kind": "no_space", "free": 100, "detail": "the disk filled up"}
        self.assertEqual(lib.status({"state": "failed", "error": e})[1:3],
                         (lib.ERRORS["no_space"], "the disk filled up"))
        self.assertEqual(lib.error_sentence("no_space"), lib.ERRORS["no_space"])
        self.assertEqual(lib.error_sentence({"kind": "no_space", "need": True, "free": 1}),
                         lib.ERRORS["no_space"])




class Facts(unittest.TestCase):
    def test_unknown_until_downloaded(self):
        rec = {"state": "downloading", "id": "github:example/game"}
        for f in (lib.version_text, lib.players_text, lib.size_text):
            self.assertEqual(f(rec), lib.NOT_KNOWN, f.__name__)
        self.assertEqual(lib.size_text(rec, {"total": 2_500_000}), "2.5 MB")

    def test_players(self):
        for p, want in [(1, "1 player"), (2, "Up to 2 players"), (4, "Up to 4 players"),
                        (0, lib.NOT_PROVIDED), (5, "Up to 5 players"), (8, "Up to 8 players"), (9, lib.NOT_PROVIDED), (1.5, lib.NOT_PROVIDED),
                        (True, lib.NOT_PROVIDED), ("2", lib.NOT_PROVIDED), (None, lib.NOT_PROVIDED)]:
            self.assertEqual(lib.players_text({"validation": {}, "players": p}), want, p)

    def test_save_fact(self):
        """Game info's: left out when there's no save."""
        self.assertIsNone(lib.save_fact({}))
        self.assertIsNone(lib.save_fact({"save": {"state": "none"}, "has_save": True}))
        self.assertEqual(lib.save_fact({"has_save": True}), "On this console")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 300}}, NOW),
                         "Last written 5 minutes ago")
        self.assertEqual(lib.save_fact({"save": {"state": "saved", "last_saved": NOW - 30}}, NOW),
                         "Last written just now")
        self.assertEqual(lib.save_fact({"save": {"state": "cleared"}}), "Cleared")
        # A summary's keys, outside "save".
        self.assertEqual(lib.save_fact({"has_save": True, "last_saved": NOW - 7200}, NOW),
                         "Last written 2 hours ago")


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
        self.assertEqual(lib.to_epoch(60), 60.0)
        self.assertIsNone(lib.to_epoch("yesterday"))


class ExecutablePicker(unittest.TestCase):
    def test_choose_program_states_status_and_actions(self):
        dl = {"state": "choose_program", "candidates": ["bin/editor", "bin/game"], "updating": False}
        rec = {"id": "github:studio/multi", "source": "github", "state": "not_installed", "installable": True}
        self.assertEqual(lib.state_of(rec, dl), "choose_program")
        self.assertEqual(lib.row_status(dl), "Choose program")
        self.assertEqual(lib.status(rec, dl),
                         ("accent", "Choose a launch program to finish installing.",
                          "Couldn't detect which program starts this game.", None))
        self.assertEqual(lib.actions(rec, dl),
                         [("Choose launch program", "choose_program"), ("Cancel install", "cancel_program")])

        # Pending update on an already-installed game keeps state installed while offering choose/cancel.
        upd = {**dl, "updating": True}
        installed = {**rec, "state": "installed", "internet": False,
                     "program": "bin/old", "candidates": ["bin/old", "bin/other"]}
        self.assertEqual(lib.state_of(installed, upd), "installed")
        self.assertEqual(lib.status(installed, upd),
                         ("accent", "Choose a launch program to finish updating.",
                          "Couldn't detect which program starts this game.", None))
        self.assertEqual(lib.actions(installed, upd),
                         [("Choose launch program", "choose_program"), ("Cancel update", "cancel_program")])

        # Settled installed game with 2+ candidates offers Change launch program; 0/1 candidate does not.
        self.assertIn(("Change launch program", "change_program"), lib.actions(installed))
        single = {**installed, "candidates": []}
        self.assertNotIn(("Change launch program", "change_program"), lib.actions(single))
