#!/usr/bin/env python3
"""task_count.py's way into the library: the list's carts, served on the
loopback and added by URL as the sweep adds them.

Standard library only:  python3 tests/test_task_count.py   (from spike/)
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))

import task_count  # noqa: E402

SHA = hashlib.sha256(b"the cart").hexdigest()


class FakeLibrary:
    """The supervisor's add, game and remove. Like the real one, the
    library's list has no URLs: add says a URL is known."""

    def __init__(self, rec=None, state="installed"):
        self.games = {"g1": rec} if rec else {}
        self.state = state  # what a new add ends as
        self.calls = []

    def call(self, cmd, timeout=5, **kw):
        self.calls.append(cmd)
        if cmd == "add":
            if "g1" in self.games:
                return {"ok": True, "id": "g1", "duplicate": True}
            self.games["g1"] = {"id": "g1", "state": self.state, "sha256": SHA,
                                "unplayable": {"reason": "missing_library", "detail": "no libfoo.so.1"}
                                if self.state == "unplayable" else None}
            return {"ok": True, "id": "g1", "duplicate": False}
        if cmd == "game":
            return {"ok": True, "game": self.games[kw["id"]]}
        if cmd == "remove":
            del self.games[kw["id"]]
        return {"ok": True}


class GameId(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with open(os.path.join(self.tmp.name, "x.cmx"), "wb") as f:
            f.write(b"the cart")
        self.list = os.path.join(self.tmp.name, "carts.json")
        with open(self.list, "w") as f:
            json.dump({"carts": []}, f)

    def run_with(self, lib):
        run = task_count.Run.__new__(task_count.Run)
        run.args = argparse.Namespace(list=self.list)
        run.sup = lib
        run.server = argparse.Namespace(url=lambda name: f"http://127.0.0.1:8720/{name}.cmx")
        return run

    def test_a_new_build_is_installed_again(self):
        """The library has the URL from an older build: it used to be found
        by a url field the library's list doesn't have, so it was added
        again as a duplicate and the old build played."""
        lib = FakeLibrary({"id": "g1", "state": "installed", "sha256": "old"})
        gid, why = self.run_with(lib).game_id({"name": "x", "file": "x.cmx"})
        self.assertEqual((gid, why), ("g1", None))
        self.assertIn("remove", lib.calls)
        self.assertEqual(lib.games["g1"]["sha256"], SHA)

    def test_the_same_build_is_kept(self):
        lib = FakeLibrary({"id": "g1", "state": "installed", "sha256": SHA})
        gid, _ = self.run_with(lib).game_id({"name": "x", "file": "x.cmx"})
        self.assertEqual(gid, "g1")
        self.assertNotIn("remove", lib.calls)

    def test_one_that_wont_install_says_why(self):
        gid, why = self.run_with(FakeLibrary(state="unplayable")).game_id({"name": "x", "file": "x.cmx"})
        self.assertIsNone(gid)
        self.assertEqual(why, "unplayable: missing_library: no libfoo.so.1")

    def test_a_port_not_built(self):
        lib = FakeLibrary()
        gid, why = self.run_with(lib).game_id({"name": "y", "kind": "port", "file": "thirdparty/y.cmx"})
        self.assertIsNone(gid)
        self.assertIn("bench/ports/build.py", why)
        self.assertEqual(lib.calls, [])


if __name__ == "__main__":
    unittest.main()
