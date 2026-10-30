#!/usr/bin/env python3
"""The bench's profile checks clean up only their own profiles
(bench/couchmix_bench.py, BenchProfiles): a profile is deleted with its
saves, so a leftover goes by the bench's exact names, never by a prefix
someone's own profile could share.

Standard library only:  python3 tests/test_bench_profiles.py   (from console/)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))

from couchmix_bench import BenchProfiles  # noqa: E402


class FakeSup:
    def __init__(self, names):
        self.profiles = [{"id": f"p{i}", "name": n, "color": 0} for i, n in enumerate(names)]
        self.active = "p0"
        self.deleted = []

    def call(self, cmd, **kw):
        if cmd == "profiles":
            return {"ok": True, "profiles": list(self.profiles), "active": self.active, "max": 8}
        if cmd == "delete_profile":
            self.deleted.append(kw["id"])
            self.profiles = [p for p in self.profiles if p["id"] != kw["id"]]
            return {"ok": True}
        if cmd == "add_profile":
            pid = f"p{len(self.profiles) + 10}"
            self.profiles.append({"id": pid, "name": kw["name"], "color": kw["color"]})
            return {"ok": True, "id": pid}
        if cmd == "status":
            return {"ok": True, "profile": self.active}
        raise AssertionError(cmd)


class Ctx:
    def __init__(self, sup):
        self.sup = sup

    def ensure_idle(self):
        pass


class Leftovers(unittest.TestCase):
    def test_only_the_benchs_own_names_go(self):
        sup = FakeSup(["Player 1", "Bench Warmer", "Bench", "Bench Gone"])
        bp = BenchProfiles(Ctx(sup), "Bench Two")
        self.assertEqual(sup.deleted, ["p3"], "a run cut short left Bench Gone")
        self.assertEqual(bp.before, ["p0", "p1", "p2"])
        bp.close()
        self.assertEqual(sup.deleted, ["p3", bp.other])
        self.assertEqual([p["name"] for p in sup.profiles], ["Player 1", "Bench Warmer", "Bench"])


if __name__ == "__main__":
    unittest.main()
