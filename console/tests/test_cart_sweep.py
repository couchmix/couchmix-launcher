#!/usr/bin/env python3
"""The cart sweep's own logic (bench/cart_sweep.py): reading grim's shots,
what counts as a changed frame, reading the sound, the saves, the carts'
server, the list, and the verdicts.

Standard library only:  python3 tests/test_cart_sweep.py   (from console/)
"""

import argparse
import array
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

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
    """SDL's disk driver writes the format the game opened its device
    with, which the sweep isn't told: float or 16-bit, found from the
    bytes."""

    def write(self, samples, code="f"):
        f = tempfile.NamedTemporaryFile(delete=False, suffix=".raw")
        array.array(code, samples).tofile(f)
        f.close()
        self.addCleanup(os.remove, f.name)
        return f.name

    def tone(self, amp, seconds=1.0, rate=48000):
        t = [amp * math.sin(2 * math.pi * 440 * i / rate) for i in range(int(rate * seconds))]
        return [s for v in t for s in (v, v)]

    def test_a_float_tone_is_sound(self):
        r = cs.analyze_disk(self.write(self.tone(0.2)), 48000)
        self.assertEqual((r["result"], r["format"]), ("yes", "f32"))
        self.assertAlmostEqual(r["seconds"], 1.0)
        self.assertAlmostEqual(r["peak_dbfs"], -14.0, delta=0.1)

    def test_a_16_bit_tone_is_sound(self):
        r = cs.analyze_disk(self.write([round(v * 32767) for v in self.tone(0.2)], "h"), 48000)
        self.assertEqual((r["result"], r["format"]), ("yes", "s16"))
        self.assertAlmostEqual(r["seconds"], 1.0)
        self.assertAlmostEqual(r["peak_dbfs"], -14.0, delta=0.1)

    def test_quiet_16_bit_samples_arent_read_as_floats(self):
        """Paired up, small 16-bit samples are floats that aren't numbers,
        or denormals: still 16-bit."""
        self.assertEqual(cs.disk_format(array.array("h", [3, -2, 5, 1] * 1000).tobytes()), "s16")
        self.assertEqual(cs.disk_format(array.array("h", [100, 0, 50, 0] * 1000).tobytes()), "s16")

    def test_zeros_are_silent(self):
        r = cs.analyze_disk(self.write([0.0] * 96000), 48000)
        self.assertEqual(r["result"], "silent")

    def test_an_empty_file_is_no_device(self):
        """The jail makes the file before the game runs: a game that opens
        no SDL device leaves it empty."""
        r = cs.analyze_disk(self.write([]), 48000)
        self.assertEqual(r["result"], "none")

    def test_no_file(self):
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
               "sound": {"result": "yes"}, "input": {"result": "yes"}, "save": {"result": "yes"}}
        res.update(over)
        return res

    def test_a_cart_that_plays(self):
        r = self.sweep().finish({"expect": "plays"}, self.played())
        self.assertEqual((r["result"], r["problems"], r["notes"]), ("plays", [], []))

    def test_silence_is_a_note_not_a_failure(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(sound={"result": "silent"}))
        self.assertEqual(r["result"], "plays (check notes)")
        self.assertEqual(r["notes"], ["sound: silent"])

    def test_no_sound_device_and_unchecked_input_are_not_notes(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(sound={"result": "none"},
                                                                 input={"result": "not checked"}))
        self.assertEqual(r["result"], "plays")

    def test_a_still_game_may_show_no_frames(self):
        """One that presents only when its picture changes (OpenTyrian's
        menus) can sit through the fps window without a frame."""
        r = self.sweep().finish({"expect": "plays", "still": True}, self.played(fps={"fps": 0.0, "frames": 0}))
        self.assertEqual(r["result"], "plays")
        r = self.sweep().finish({"expect": "plays"}, self.played(fps={"fps": 0.0, "frames": 0}))
        self.assertEqual(r["problems"], ["no frames"])

    def test_a_crash_fails(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(ended={"reason": "crashed"}))
        self.assertEqual(r["result"], "FAIL")

    def test_a_missing_cart_fails(self):
        res = {"validator": {"result": "missing", "detail": "x.cmx isn't there"}}
        r = self.sweep().finish({"expect": "plays"}, res)
        self.assertEqual(r["result"], "FAIL")
        self.assertIn("no cart", r["problems"][0])

    def test_refused_by_the_validator(self):
        res = {"validator": {"result": "refused", "reason": "static_binary",
                             "detail": "the program bin/static is statically linked"}}
        r = self.sweep().finish({"expect": "refused", "reason": "static_binary"}, res)
        self.assertEqual(r["result"], "refused, as expected")
        self.assertEqual(r["refused"]["by"], "validator")

    def test_refused_at_launch(self):
        """A dev cart's validator runs at launch."""
        res = {"validator": {"size": 1}, "launch": {"ok": False, "reason": "static_binary",
                                                    "detail": "the program bin/static is statically linked"}}
        r = self.sweep().finish({"expect": "refused", "reason": "static_binary"}, res)
        self.assertEqual(r["refused"]["by"], "launch")

    def test_refused_by_the_loader(self):
        res = {"validator": {"result": "ok"}, "launch": {"ok": True},
               "ended": {"reason": "missing_library", "detail": "the console doesn't have libfoo.so.1"}}
        r = self.sweep().finish({"expect": "refused", "reason": "missing_library"}, res)
        self.assertEqual(r["refused"]["by"], "runner")

    def test_refused_for_another_reason_fails(self):
        res = {"validator": {"result": "ok"}, "launch": {"ok": True},
               "ended": {"reason": "crashed", "detail": "signal SIGSEGV"}}
        r = self.sweep().finish({"expect": "refused", "reason": "static_binary"}, res)
        self.assertEqual(r["result"], "FAIL")

    def test_a_cart_expected_refused_that_plays_fails(self):
        r = self.sweep().finish({"expect": "refused", "reason": "static_binary"}, self.played())
        self.assertEqual(r["problems"], ["wasn't refused"])

    def test_one_that_ends_as_it_should(self):
        r = self.sweep().finish({"expect": "ends", "reason": "crashed"},
                                self.played(ended={"reason": "crashed", "detail": "signal SIGSEGV"}))
        self.assertEqual((r["result"], r["problems"]), ("ended (crashed), as expected", []))

    def test_one_that_ends_otherwise_fails(self):
        r = self.sweep().finish({"expect": "ends", "reason": "hang"}, self.played())
        self.assertEqual(r["problems"], ["ended as quit, not hang"])

    def test_another_build_is_a_note(self):
        r = self.sweep().finish({"expect": "plays"}, self.played(validator={"result": "ok", "sha256_differs": "ab"}))
        self.assertEqual(r["result"], "plays (check notes)")


class HomeCell(unittest.TestCase):
    def test_resumed_without_a_frame(self):
        r = {"home": {"result": "yes", "resume_to_frame_ms": None, "resumed_ms": 3.6}}
        self.assertEqual(cs.cell(r, "home"), "yes (resumed in 3.6 ms, no frame)")
        r = {"home": {"result": "yes", "resume_to_frame_ms": 20.0, "resumed_ms": 3.6}}
        self.assertEqual(cs.cell(r, "home"), "yes (20.0 ms)")


class InputCell(unittest.TestCase):
    def test_no_change_says_where_the_pad_got(self):
        r = {"input": {"result": "no visible change", "slot": 0, "pad_open": ["/dev/input/event1"]}}
        self.assertEqual(cs.cell(r, "input"), "no visible change; pad in slot 0, which the game has open")
        r["input"]["pad_open"] = []
        self.assertEqual(cs.cell(r, "input"), "no visible change; pad in slot 0, which the game hasn't opened")

    def test_the_fds_of_a_process(self):
        if not os.path.isdir(f"/proc/{os.getpid()}/fd"):
            self.assertIsNone(cs.pad_nodes_open(os.getpid()))
        else:
            self.assertEqual(cs.pad_nodes_open(os.getpid()), [])


class Saves(unittest.TestCase):
    """A save is a directory now: the sweep scans it at the launch, at
    Home, as Quit is sent and once the game is gone, and says when it
    changed."""

    EMPTY = (0, 0, ())

    def scan(self, *files):
        return (sum(n for _, n in files), len(files), tuple((f"/s/{p}", n, 1) for p, n in files))

    def test_saved_on_quit(self):
        cfg = self.scan(("cfg", 300))
        r = cs.save_verdict(self.EMPTY, self.EMPTY, self.EMPTY, cfg, [41.0], 40.0)
        self.assertEqual((r["result"], r["when"], r["on_quit"]), ("yes", ["on Quit"], True))
        self.assertEqual(cs.cell({"save": r}, "save"), "yes (1 files, 0.3 KiB, on Quit)")
        self.assertNotIn("watcher", r)

    def test_while_playing_then_on_quit(self):
        log, both = self.scan(("log", 10)), self.scan(("log", 10), ("rc", 20))
        r = cs.save_verdict(self.EMPTY, log, log, both, [5.0, 41.0], 40.0)
        self.assertEqual(r["when"], ["while playing", "on Quit"])

    def test_without_home(self):
        a = self.scan(("a", 1))
        r = cs.save_verdict(self.EMPTY, None, a, a, [5.0], 40.0)
        self.assertEqual((r["result"], r["when"]), ("yes", ["while playing"]))

    def test_nothing_written(self):
        r = cs.save_verdict(self.EMPTY, self.EMPTY, self.EMPTY, self.EMPTY, [], 40.0)
        self.assertEqual(r["result"], "nothing written")

    def test_a_quit_save_the_supervisor_missed(self):
        """A game that saves as it exits can be gone before the save has
        settled for the supervisor's watcher: the sweep says so."""
        r = cs.save_verdict(self.EMPTY, self.EMPTY, self.EMPTY, self.scan(("cfg", 3)), [], 40.0)
        self.assertEqual(r["result"], "yes")
        self.assertIn("no saved event", r["watcher"])

    def quit_save(self, event_after, writes=True):
        """A game that writes cfg as it quits (unless not writes), and the
        supervisor's saved event for it event_after seconds later (None:
        never)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        save, log = os.path.join(tmp.name, "save"), os.path.join(tmp.name, "events.jsonl")
        os.makedirs(save)
        open(log, "w").close()
        s = cs.Sweep.__new__(cs.Sweep)
        s.events = cs.Log(log)
        at_quit = cs.scan_saves(save)
        t_quit = time.monotonic()
        if writes:
            with open(os.path.join(save, "cfg"), "wb") as f:
                f.write(b"x" * 3)
        if event_after is not None:
            def later():
                time.sleep(event_after)
                with open(log, "a") as f:
                    f.write(json.dumps({"kind": "saved", "t": time.monotonic(), "cart": "k"}) + "\n")
            th = threading.Thread(target=later)
            th.start()
            self.addCleanup(th.join)
        end = s.save_after_quit(save, at_quit, t_quit, "k")
        return cs.save_verdict(self.EMPTY, None, at_quit, end, [e["t"] for e in s.ev("saved", 0, cart="k")],
                               t_quit)

    def test_a_quit_save_waits_for_the_watchers_event(self):
        """The supervisor's watcher says a save written on Quit a poll or
        two after the game has gone, which can be after terminated: the
        sweep waits for it rather than note the watcher missed it."""
        r = self.quit_save(0.3)
        self.assertEqual((r["result"], r["when"], r["saved_events"]), ("yes", ["on Quit"], 1))
        self.assertNotIn("watcher", r)

    def test_a_quit_save_the_watcher_never_said(self):
        old, cs.QUIT_SAVE_WAIT_S = cs.QUIT_SAVE_WAIT_S, 0.2
        try:
            r = self.quit_save(None)
        finally:
            cs.QUIT_SAVE_WAIT_S = old
        self.assertIn("no saved event", r["watcher"])

    def test_no_wait_when_nothing_was_written_on_quit(self):
        old, cs.QUIT_SAVE_WAIT_S = cs.QUIT_SAVE_WAIT_S, 5
        try:
            t = time.monotonic()
            r = self.quit_save(None, writes=False)
        finally:
            cs.QUIT_SAVE_WAIT_S = old
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual(r["result"], "nothing written")

    def test_the_real_scan(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(cs.scan_saves(os.path.join(d, "none"))[:2], (0, 0))
            os.makedirs(os.path.join(d, ".config", "game"))
            with open(os.path.join(d, ".config", "game", "game.cfg"), "wb") as f:
                f.write(b"x" * 10)
            self.assertEqual(cs.scan_saves(d)[:2], (10, 1))


class Server(unittest.TestCase):
    """--source url's server: whole files, ranges (the library's precheck
    reads a big cart's directory and program a range at a time), and
    If-Range."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "x.cmx")
        with open(self.path, "wb") as f:
            f.write(bytes(range(256)) * 4)
        self.srv = cs.CartServer({"/x.cmx": self.path}, port=0)
        self.addCleanup(self.srv.close)

    def get(self, headers=None, method="GET", name="x"):
        req = urllib.request.Request(self.srv.url(name), headers=headers or {}, method=method)
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()

    def test_whole(self):
        code, h, body = self.get()
        self.assertEqual((code, len(body), h["Accept-Ranges"]), (200, 1024, "bytes"))
        self.assertTrue(h["ETag"].startswith('"'))
        self.assertTrue(h["Last-Modified"])

    def test_a_range(self):
        code, h, body = self.get({"Range": "bytes=10-19"})
        self.assertEqual((code, body, h["Content-Range"]), (206, bytes(range(10, 20)), "bytes 10-19/1024"))

    def test_a_suffix_and_an_open_range(self):
        self.assertEqual(self.get({"Range": "bytes=-4"})[2], bytes(range(252, 256)))
        self.assertEqual(len(self.get({"Range": "bytes=1000-"})[2]), 24)

    def test_if_range(self):
        etag = self.get(method="HEAD")[1]["ETag"]
        self.assertEqual(self.get({"Range": "bytes=0-1", "If-Range": etag})[0], 206)
        self.assertEqual(self.get({"Range": "bytes=0-1", "If-Range": '"other"'})[0], 200)

    def test_past_the_end(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get({"Range": "bytes=2000-"})
        self.assertEqual(e.exception.code, 416)

    def test_not_listed(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get(name="y")
        self.assertEqual(e.exception.code, 404)

    def test_the_url_is_the_carts_name(self):
        self.assertTrue(re.fullmatch(r"http://127\.0\.0\.1:\d+/x\.cmx", self.srv.url("x")))


class FakeLibrary:
    """The supervisor's library commands as add_by_url uses them. Like the
    real one, the library's list has no URLs: add says a URL is known."""

    def __init__(self, rec=None):
        self.games = {"g1": rec} if rec else {}
        self.calls = []

    def call(self, cmd, timeout=5, **kw):
        self.calls.append(cmd)
        if cmd == "library":
            return {"ok": True, "games": [{"id": g, "state": r["state"]} for g, r in self.games.items()]}
        if cmd == "add":
            if "g1" in self.games:
                return {"ok": True, "id": "g1", "duplicate": True, "state": self.games["g1"]["state"]}
            self.games["g1"] = {"id": "g1", "state": "installed", "sha256": self.file_sha}
            return {"ok": True, "id": "g1", "duplicate": False}
        if cmd == "game":
            return {"ok": True, "game": self.games[kw["id"]]}
        if cmd == "remove":
            del self.games[kw["id"]]
            return {"ok": True}
        return {"ok": True}


SHA = hashlib.sha256(b"the cart").hexdigest()


class AddByURL(unittest.TestCase):
    """--source url: a game the library already has from the sweep's URL
    is kept only if it's this build of the file, installed."""

    def sweep(self, rec, fresh=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "x.cmx")
        with open(path, "wb") as f:
            f.write(b"the cart")
        s = cs.Sweep.__new__(cs.Sweep)
        s.sup = FakeLibrary(rec)
        s.sup.file_sha = SHA
        s.args = argparse.Namespace(fresh=fresh, download_timeout=1)
        s.server = argparse.Namespace(url=lambda name: f"http://127.0.0.1:8720/{name}.cmx")
        gid, verdict = s.add_by_url({"name": "x"}, path)
        return s.sup, gid, verdict

    def test_another_build_comes_in_again(self):
        lib, gid, verdict = self.sweep({"id": "g1", "state": "installed", "sha256": "old"})
        self.assertIn("remove", lib.calls)
        self.assertEqual((gid, verdict["result"], lib.games["g1"]["sha256"]), ("g1", "ok", lib.file_sha))

    def test_the_same_build_stays(self):
        lib, gid, verdict = self.sweep({"id": "g1", "state": "installed", "sha256": SHA})
        self.assertNotIn("remove", lib.calls)
        self.assertEqual(verdict["result"], "ok")

    def test_one_that_didnt_install_comes_in_again(self):
        """Even this build: the refusal may have been the console's, since
        fixed (a library the runtime lacked)."""
        lib, gid, verdict = self.sweep({"id": "g1", "state": "unplayable", "sha256": SHA,
                                        "unplayable": {"reason": "missing_library"}})
        self.assertIn("remove", lib.calls)
        self.assertEqual(verdict["result"], "ok")

    def test_fresh(self):
        lib, _, _ = self.sweep({"id": "g1", "state": "installed", "sha256": SHA}, fresh=True)
        self.assertIn("remove", lib.calls)


class TheList(unittest.TestCase):
    def load(self):
        with open(LIST) as f:
            return json.load(f)["carts"]

    def test_every_cart_says_what_to_expect(self):
        carts = self.load()
        names = [c["name"] for c in carts]
        self.assertEqual(len(names), len(set(names)))
        for c in carts:
            self.assertIn(c["expect"], cs.EXPECT, c["name"])
            self.assertIn(c["kind"], ("port", "test", "bench"), c["name"])
            self.assertTrue(c["file"].endswith(".cmx"), c["name"])
            if c["expect"] in ("refused", "ends"):
                self.assertTrue(c.get("reason"), c["name"])
            if c["kind"] == "port":
                # Built, not committed: the list keeps the build's sha256.
                self.assertTrue(c["file"].startswith("../carts/thirdparty/"), c["name"])
                self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", c["sha256"]), c["name"])
            else:
                # Ours are committed.
                self.assertTrue(os.path.isfile(cs.cart_file(c, LIST)), c["name"])

    def test_the_ports_and_the_rest(self):
        carts = self.load()
        self.assertEqual({c["name"] for c in carts if c["kind"] == "port"},
                         {"chromium-bsu", "opentyrian", "neverball"})
        self.assertTrue(any(c["expect"] == "refused" for c in carts))
        self.assertTrue(any(c["kind"] == "bench" for c in carts))

    def test_every_test_cart_is_listed(self):
        """console/carts/out's carts are all in the list."""
        out = os.path.join(os.path.dirname(LIST), "..", "carts", "out")
        listed = {os.path.normpath(cs.cart_file(c, LIST)) for c in self.load() if c["kind"] == "test"}
        for f in os.listdir(out):
            if f.endswith(".cmx"):
                self.assertIn(os.path.normpath(os.path.join(out, f)), listed, f)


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
                # Reaped between the two is gone too (ESRCH, or no file).
                with open(f"/proc/{child}/stat") as f:
                    if f.read().split()[2] == "Z":
                        break
            except (ProcessLookupError, FileNotFoundError):
                break
            time.sleep(0.1)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("the child outlived its killed parent")


if __name__ == "__main__":
    unittest.main()
