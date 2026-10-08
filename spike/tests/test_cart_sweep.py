#!/usr/bin/env python3
"""The cart sweep's own logic (bench/cart_sweep.py): reading grim's shots,
what counts as a changed frame, reading the sound, and the verdicts.

Standard library only:  python3 tests/test_cart_sweep.py   (from spike/)
"""

import array
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))

import cart_sweep as cs  # noqa: E402

LIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench", "carts.json")


def ppm(w, h, pixel):
    body = bytes(b for y in range(h) for x in range(w) for b in pixel(x, y))
    return b"P6\n# grim\n%d %d\n255\n" % (w, h) + body


class Shots(unittest.TestCase):
    def test_sampling_reads_every_step_pixel(self):
        shot = cs.sample_ppm(ppm(32, 16, lambda x, y: (x, y, 7)), step=8)
        r, g, b = shot
        # rows 4 and 12, columns 0, 8, 16 and 24
        self.assertEqual(list(r), [0, 8, 16, 24] * 2)
        self.assertEqual(list(g), [4] * 4 + [12] * 4)
        self.assertEqual(set(b), {7})

    def test_changed_ignores_small_differences(self):
        a = cs.sample_ppm(ppm(16, 16, lambda x, y: (100, 100, 100)), step=8)
        b = cs.sample_ppm(ppm(16, 16, lambda x, y: (110, 100, 100) if x < 8 else (200, 100, 100)), step=8)
        self.assertEqual(cs.changed(a, b), {1, 3})

    def test_lit_share(self):
        shot = cs.sample_ppm(ppm(16, 8, lambda x, y: (0, 0, 0) if x < 8 else (90, 90, 90)), step=8)
        self.assertEqual(cs.lit_share(shot), 50.0)


class Sound(unittest.TestCase):
    def write(self, samples):
        f = tempfile.NamedTemporaryFile(delete=False, suffix=".raw")
        array.array("f", samples).tofile(f)
        f.close()
        self.addCleanup(os.remove, f.name)
        return f.name

    def test_a_tone_is_sound(self):
        rate = 48000
        tone = [0.2 * math.sin(2 * math.pi * 440 * i / rate) for i in range(rate)]
        path = self.write([s for v in tone for s in (v, v)])
        r = cs.analyze_disk(path, rate)
        self.assertEqual(r["result"], "yes")
        self.assertAlmostEqual(r["seconds"], 1.0)
        self.assertAlmostEqual(r["peak_dbfs"], -14.0, delta=0.1)

    def test_zeros_are_silent(self):
        r = cs.analyze_disk(self.write([0.0] * 96000), 48000)
        self.assertEqual(r["result"], "silent")

    def test_no_file_means_no_device(self):
        self.assertEqual(cs.analyze_disk("/nonexistent/x.raw", 48000)["result"], "no file")


class FakeSup:
    def __init__(self, state="idle"):
        self.state = state

    def call(self, cmd, **kw):
        return {"ok": True, "state": self.state}


class Verdicts(unittest.TestCase):
    def sweep(self):
        s = cs.Sweep.__new__(cs.Sweep)
        s.sup = FakeSup()
        return s

    def played(self, **over):
        res = {"validator": {"result": "ok"}, "launch": {"ok": True}, "ran": True,
               "fps": {"fps": 50.0}, "home": {"result": "yes"}, "ended": {"reason": "quit"},
               "sound": {"result": "yes"}, "input": {"result": "yes"}, "save": {"result": "none"}}
        res.update(over)
        return res

    def test_a_cart_that_plays(self):
        r = self.sweep().finish({"expect": "plays"}, self.played())
        self.assertEqual((r["result"], r["problems"], r["notes"]), ("plays", [], []))

    def test_silence_is_a_note_not_a_failure(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(sound={"result": "silent"}))
        self.assertEqual(r["result"], "plays (check notes)")
        self.assertEqual(r["notes"], ["sound: silent"])

    def test_a_crash_fails(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(ended={"reason": "crashed"}))
        self.assertEqual(r["result"], "FAIL")

    def test_refused_by_the_validator(self):
        res = {"validator": {"result": "refused", "reason": "abi_unsupported",
                             "detail": "built for wasmcart ABI 3; this console plays ABI 4"}}
        r = self.sweep().finish({"expect": "refused", "reason": "abi_unsupported"}, res)
        self.assertEqual(r["result"], "refused, as expected")
        self.assertEqual(r["refused"]["by"], "validator")

    def test_refused_by_the_runner(self):
        res = {"validator": {"result": "ok"}, "launch": {"ok": True},
               "ended": {"reason": "abi_unsupported", "detail": "built for wasmcart ABI 3; this console plays ABI 4"}}
        r = self.sweep().finish({"expect": "refused", "reason": "abi_unsupported"}, res)
        self.assertEqual(r["refused"]["by"], "runner")

    def test_refused_for_another_reason_fails(self):
        res = {"validator": {"result": "ok"}, "launch": {"ok": True},
               "ended": {"reason": "crashed", "detail": "signal SIGSEGV"}}
        r = self.sweep().finish({"expect": "refused", "reason": "abi_unsupported"}, res)
        self.assertEqual(r["result"], "FAIL")

    def test_a_cart_expected_refused_that_plays_fails(self):
        r = self.sweep().finish({"expect": "refused", "reason": "abi_unsupported"}, self.played())
        self.assertEqual(r["problems"], ["wasn't refused"])


class Saves(unittest.TestCase):
    """A save is put down to when it came. The sweep's first run called
    every save before Quit "on Home", but those were --save-every's, ten
    seconds in, and Home had nothing new to write."""

    def check(self, times, t_home=40.0, t_quit=42.0):
        s = cs.Sweep.__new__(cs.Sweep)
        s.ev = lambda kind, since: [{"t": t} for t in times]
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"\1" * 8)
            f.flush()
            return s.save_check(8, f.name, 0.0, t_quit, t_home)

    def test_a_periodic_save_is_while_playing(self):
        r = self.check([10.0])
        self.assertEqual((r["result"], r["when"], r["on_quit"]), ("yes", ["while playing"], False))
        self.assertEqual(cs.cell({"save": r}, "save"), "yes (8 B, while playing)")

    def test_home_and_quit(self):
        r = self.check([10.0, 40.3, 42.1])
        self.assertEqual(r["when"], ["while playing", "on Home", "on Quit"])
        self.assertTrue(r["on_quit"])
        self.assertEqual(self.check([41.9])["when"], ["on Home"])

    def test_no_home(self):
        self.assertEqual(self.check([30.0], t_home=None)["when"], ["while playing"])


class TheList(unittest.TestCase):
    def test_every_cart_says_what_to_expect(self):
        with open(LIST) as f:
            carts = json.load(f)["carts"]
        names = [c["name"] for c in carts]
        self.assertEqual(len(names), len(set(names)))
        for c in carts:
            self.assertIn(c["expect"], ("plays", "refused"), c["name"])
            self.assertTrue(c["url"].startswith("https://"), c["name"])
            self.assertEqual(len(c["sha256"]), 64, c["name"])
            if c["expect"] == "refused":
                self.assertTrue(c.get("reason"), c["name"])
        self.assertEqual(sum(c["kind"] == "defold" for c in carts), 15)
        self.assertTrue(any(c["expect"] == "refused" for c in carts))


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(sys.platform.startswith("linux"), "PR_SET_PDEATHSIG is Linux's")
class RecorderDiesWithTheSweep(unittest.TestCase):
    def test_a_killed_sweep_takes_its_child_with_it(self):
        """The recorder is started with die_with_parent: a sweep that's
        killed, which skips its finally, mustn't leave it running."""
        import signal
        import subprocess
        import time
        bench = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench")
        parent = subprocess.Popen([sys.executable, "-c", (
            "import subprocess, sys, time; sys.path.insert(0, %r); import cart_sweep as cs; "
            "p = subprocess.Popen(['sleep', '60'], preexec_fn=cs.die_with_parent); "
            "print(p.pid, flush=True); time.sleep(60)") % bench], stdout=subprocess.PIPE, text=True)
        child = int(parent.stdout.readline())
        parent.send_signal(signal.SIGKILL)
        parent.wait()
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            with open(f"/proc/{child}/stat") as f:
                if f.read().split()[2] == "Z":
                    break
            time.sleep(0.1)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("the child outlived its killed parent")
