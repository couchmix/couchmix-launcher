#!/usr/bin/env python3
"""The bench reads only its own run's records from the services' logs
(bench/couchmix_bench.py, Log).

Standard library only:  python3 tests/test_bench_logs.py   (from console/)
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))

from couchmix_bench import Log, read_jsonl  # noqa: E402


class AfterAReboot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "launcher.jsonl")

    def append(self, *records):
        with open(self.path, "a") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")

    def test_an_earlier_boots_records_dont_count(self):
        # The boot before ran for 16 hours: CLOCK_MONOTONIC was far past
        # anything this boot's bench will see.
        self.append({"t": 59000.0, "kind": "focus_gained"}, {"t": 59211.0, "kind": "launcher_start"})
        # This boot, before the bench.
        self.append({"t": 18.0, "kind": "launcher_start"})
        log = Log(self.path)
        self.append({"t": 300.0, "kind": "focus_gained"})
        self.assertEqual([r["t"] for r in read_jsonl(self.path, 250.0)], [59000.0, 59211.0, 300.0],
                         "since alone takes the earlier boot's for this run's")
        self.assertEqual([r["t"] for r in log.read(250.0)], [300.0])
        self.assertEqual([r["t"] for r in log.read()], [300.0])

    def test_a_log_that_isnt_there_yet(self):
        log = Log(self.path)
        self.assertEqual(log.read(), [])
        self.append({"t": 5.0, "kind": "launcher_start"})
        self.assertEqual([r["t"] for r in log.read()], [5.0])

    def test_a_log_replaced_by_a_shorter_one_is_read_from_the_top(self):
        self.append(*({"t": float(i), "kind": "frames"} for i in range(100)))
        log = Log(self.path)
        os.remove(self.path)
        self.append({"t": 200.0, "kind": "launcher_start"})
        self.assertEqual([r["t"] for r in log.read()], [200.0])

    def test_a_shorter_log_under_the_same_inode_is_read_from_the_top(self):
        # ext4 and overlayfs give the next file the inode just freed, so a
        # replaced log can look like the same file. Truncating keeps the inode.
        self.append(*({"t": float(i), "kind": "frames"} for i in range(100)))
        log = Log(self.path)
        open(self.path, "w").close()
        self.append({"t": 200.0, "kind": "launcher_start"})
        self.assertEqual(os.stat(self.path).st_ino, log.inode)
        self.assertEqual([r["t"] for r in log.read()], [200.0])

    def test_a_rotated_log_is_read_on_in_the_old_file(self):
        self.append({"t": 1.0, "kind": "launcher_start"})
        log = Log(self.path)
        self.append({"t": 2.0, "kind": "focus_gained"})
        os.replace(self.path, self.path + ".1")
        self.append({"t": 3.0, "kind": "focus_lost"})
        self.assertEqual([r["t"] for r in log.read()], [2.0, 3.0])

    def test_recent_has_what_came_before_the_bench(self):
        """How the bench finds the screen asleep, or the pairing screen
        up, from before it started (milestone 016's review): in file
        order, an earlier boot's larger timestamps too."""
        self.append({"t": 59000.0, "kind": "screen_wake"}, {"t": 12.0, "kind": "screen_dim"})
        log = Log(self.path)
        self.assertEqual(log.read(), [])
        self.assertEqual([r["kind"] for r in log.recent()], ["screen_wake", "screen_dim"])
        self.append({"t": 13.0, "kind": "focus_gained"})
        self.assertEqual([r["kind"] for r in log.recent(nbytes=60)], ["focus_gained"],
                         "a line cut in two at the start is left out")


if __name__ == "__main__":
    unittest.main()
