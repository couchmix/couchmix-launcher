#!/usr/bin/env python3
"""The big_loads check's carts (bench/couchmix_bench.py, bigload_cart),
built small: what's in them, what the validator says, and, where
wasmcart-run is (the sim), that the runner loads both assets on the main
thread and from a WASI thread.

  python3 tests/test_bench_bigload.py          (from spike/; the runner part in the sim)
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bench"))
sys.path.insert(0, os.path.join(HERE, ".."))

import couchmix_bench as bench  # noqa: E402
from library import validate  # noqa: E402

MiB = 1 << 20
SMALL = (("a256.bin", 8 * MiB, False), ("b600.bin", 12 * MiB, True))


class BigLoadCart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bigload-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.real = bench.BIG_ASSETS
        bench.BIG_ASSETS = SMALL
        self.addCleanup(setattr, bench, "BIG_ASSETS", self.real)

    def build(self, threaded):
        path = os.path.join(self.tmp, f"bigload-{threaded}.wasc")
        bench.bigload_cart(path, threaded, 300)
        return path

    def test_the_real_sizes(self):
        self.assertEqual([(n, s >> 20, d) for n, s, d in self.real],
                         [("a256.bin", 256, False), ("b600.bin", 600, True)])

    def test_assets_marks_and_crcs(self):
        path = self.build(False)
        with zipfile.ZipFile(path) as z:
            self.assertIsNone(z.testzip())  # every CRC
            for k, (name, size, deflated) in enumerate(SMALL):
                info = z.getinfo(name)
                self.assertEqual(info.file_size, size)
                self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED if deflated else zipfile.ZIP_STORED)
                data = z.read(name)
                self.assertEqual(struct.unpack("<II", data[:4] + data[-4:]), bench.bigload_marks(k))
                if deflated:
                    self.assertLess(info.compress_size, size * 0.7)

    def test_the_console_takes_the_main_thread_cart_and_refuses_the_threaded_one(self):
        res = validate.validate(self.build(False))
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["wasm"]["mem_shared"])
        res = validate.validate(self.build(True))
        self.assertFalse(res["ok"])

    @unittest.skipUnless(shutil.which("wasmcart-run"), "needs wasmcart-run (the sim)")
    def test_the_runner_loads_both(self):
        env = {**os.environ, "SDL_VIDEODRIVER": "offscreen", "SDL_RENDER_DRIVER": "software",
               "SDL_AUDIODRIVER": "dummy"}
        for threaded, want in ((False, ["bigload a256 ok", "bigload b600 ok"]),
                               (True, ["bigload worker start", "bigload a256 ok", "bigload b600 ok",
                                       "bigload worker done"])):
            log = os.path.join(self.tmp, f"run-{threaded}.log")
            with open(log, "wb") as f:
                p = subprocess.Popen(["wasmcart-run", self.build(threaded)], env=env, stdout=f,
                                     stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and want[-1] not in bench.read_text(log):
                    time.sleep(0.1)
            finally:
                p.terminate()
                p.wait(10)
            text = bench.read_text(log)
            self.assertEqual([w for w in want if w in text], want, text[-2000:])
            self.assertNotIn("BAD", text)


if __name__ == "__main__":
    unittest.main()
