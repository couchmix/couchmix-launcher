#!/usr/bin/env python3
"""couchmix_lsto.c, the helper that sets a pad's link supervision timeout
(milestone 015): built, then asked what it can answer without an adapter.
The write itself needs a Bluetooth adapter, a connected pad and
CAP_NET_RAW: that's checked on the Pi (MILESTONE_015.md). Needs a C
compiler and Linux; in the sim (from spike/):

  docker run --rm -v "$PWD":/spike -w /spike couchmix-sim python3 bt/test_couchmix_lsto.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CC = shutil.which("cc") or shutil.which("gcc")


@unittest.skipUnless(CC and sys.platform.startswith("linux"), "needs a C compiler on Linux")
class Helper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="lsto-")
        cls.bin = os.path.join(cls.tmp, "couchmix-lsto")
        r = subprocess.run([CC, "-O2", "-Wall", "-Wextra", "-Werror", "-o", cls.bin,
                            os.path.join(HERE, "couchmix_lsto.c")], capture_output=True, text=True)
        if r.returncode:
            raise AssertionError(r.stderr)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_it(self, *args):
        r = subprocess.run([self.bin, *args], capture_output=True, text=True)
        return r.returncode, (json.loads(r.stdout) if r.stdout.strip() else None)

    def test_usage(self):
        for args in ((), ("-i", "hci0"), ("a", "b", "c")):
            self.assertEqual(self.run_it(*args), (2, None), args)

    def test_what_it_refuses_before_it_looks(self):
        for args, error in ((("E4:17:D8:C5:97:0",), "bad_address"), (("E4:17:D8:C5:97:0G",), "bad_address"),
                            (("E4:17:D8:C5:97:08x",), "bad_address"), (("E4:17:D8:C5:97:08", "0"), "bad_slots"),
                            (("E4:17:D8:C5:97:08", "65536"), "bad_slots"),
                            (("E4:17:D8:C5:97:08", "80x"), "bad_slots"),
                            (("-i", "wlan0", "E4:17:D8:C5:97:08"), "bad_adapter")):
            code, out = self.run_it(*args)
            self.assertEqual((code, out["ok"], out["error"]), (1, False, error), args)

    def test_its_answer_is_always_json(self):
        """Whatever was typed: here, with no adapter (or no Bluetooth in
        the kernel), it says so, in one line of JSON."""
        code, out = self.run_it("-i", "hci7", "E4:17:D8:C5:97:08", "8000")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn(out["error"], ("no_bluetooth", "no_adapter", "not_connected"))
        self.assertEqual((out["address"], out["adapter"]), ("E4:17:D8:C5:97:08", "hci7"))
        code, out = self.run_it('E4:17:D8:C5:97:0"')
        self.assertEqual((out["error"], out["address"]), ("bad_address", "?"))

    def test_check_needs_an_adapter_too(self):
        """--check writes to a link that isn't there, to see that it may:
        here there's no adapter to ask."""
        code, out = self.run_it("-i", "hci7", "--check")
        self.assertEqual((code, out["ok"]), (1, False))
        self.assertIn(out["error"], ("no_bluetooth", "no_adapter"))
        code, out = self.run_it("--check", "8000")
        self.assertEqual((code, out["error"]), (1, "bad_address"), "--check takes nothing more")


if __name__ == "__main__":
    unittest.main()
