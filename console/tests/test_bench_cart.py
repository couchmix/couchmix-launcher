#!/usr/bin/env python3
"""The bench's made-to-order carts (bench/couchmix_bench.py, bench_cart):
benchcart's program under a manifest with the check's arguments, which
the runner's own checks accept.

  python3 tests/test_bench_cart.py          (from console/)
"""

import json
import os
import sys
import tempfile
import unittest
import zipfile

CONSOLE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(CONSOLE, "bench"))
sys.path.insert(0, CONSOLE)
import couchmix_bench as bench  # noqa: E402
from runner import manifest  # noqa: E402


class BenchCart(unittest.TestCase):
    def test_arguments(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "zz-slow.cmx")
            bench.bench_cart(path, "Slow", "--slow-start", 3, players=2)
            with zipfile.ZipFile(path) as z:
                m = json.loads(z.read("manifest.json"))
                program = z.read("bin/benchcart")
                mode = z.getinfo("bin/benchcart").external_attr >> 16
            self.assertEqual(m["exec"], ["bin/benchcart", "--slow-start", "3"])
            self.assertEqual((m["name"], m["players"]), ("Slow", 2))
            self.assertTrue(mode & 0o111, "the program stays executable")
            man = manifest.Manifest(m)
            info = manifest.elf_info(lambda off, n: program[off:off + n], len(program))
            manifest.check_interp(info)
            self.assertEqual(man.exec[1:], ["--slow-start", "3"])
            self.assertFalse(os.path.exists(path + ".part"))


if __name__ == "__main__":
    unittest.main()
