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


class Facts(unittest.TestCase):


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


def store_record(**kw):
    """A record shaped like the supervisor's library (library/store.py
    new_record, then what a download or a run adds)."""
    rec = {"id": "0123456789abcdef", "url": "https://x.example/blocks.cmx",
           "normalized_url": "https://x.example/blocks.cmx", "state": "not_installed",
           "added": NOW - 60, "name": "blocks", "name_source": "url", "version": None, "players": None,
           "notes": [], "creator": None,
           "description": None, "cover": None, "size": None, "sha256": None, "final_url": None,
           "installed_at": None, "validation": None, "error": None, "unplayable": None,
           "partial": None, "last_played": None, "save": {"state": "none", "last_saved": None},
           "has_save": False, "download": None}
    rec.update(kw)
    return rec


def installed(**kw):
    meta = {"name": "Blocks", "version": "2.0", "players": 2, "notes": []}
    fields = dict(state="installed", size=5_000_000, installed_at=NOW - 30,
                  final_url="https://cdn.x.example/blocks.cmx", validation={"ok": True, "meta": meta},
                  **{k: v for k, v in meta.items() if k != "notes"})
    return store_record(**{**fields, **kw})


def addon(state="installed", **kw):
    """An add-on's full record, attached to Blocks (b1)."""
    return {"id": "w1", "name": "Winter Levels", "state": state, "kind": "addon", "parent": "b1",
            "parent_name": "Blocks", "version": "1.0.0", "size": 48_211_968, "url": "https://x.example/w.cmx.json",
            **kw}


if __name__ == "__main__":
    unittest.main()
