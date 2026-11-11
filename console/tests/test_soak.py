#!/usr/bin/env python3
"""The soak's own logic (bench/soak.py): the trend math and its flags, the
log tails, the plan, the cart cache and server, installing a cart, the
save check, and the summary. On Linux also the real sampler against a
process that leaks and one that doesn't.

Standard library only:  python3 tests/test_soak.py   (from console/)
The sampler tests need /proc: in the sim,
  docker run --rm -v "$PWD":/console couchmix-sim python3 /console/tests/test_soak.py
"""

import hashlib
import json
import math
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bench"))

import soak  # noqa: E402

MIN = 60.0
HOUR = 3600.0


def read(path):
    with open(path, "rb") as f:
        return f.read()


def fetch(url):
    with urllib.request.urlopen(url) as r:
        return r.read()


def series(fn, minutes, every=1.0, seed=0, noise=0.0, strata=None):
    """(t, y[, stratum]) every `every` minutes for `minutes`, y = fn(t in
    minutes) plus uniform noise."""
    rng = random.Random(seed)
    out = []
    for i in range(int(minutes / every) + 1):
        m = i * every
        y = fn(m) + rng.uniform(-noise, noise)
        out.append((m * MIN, y) if strata is None else (m * MIN, y, strata(m, rng)))
    return out


class TheilSen(unittest.TestCase):
    def test_a_line(self):
        pts = series(lambda m: 100 + 2 * m, 60)
        self.assertAlmostEqual(soak.theil_sen(pts) * MIN, 2.0, places=6)

    def test_outliers_dont_move_it(self):
        rng = random.Random(3)
        pts = [(t, y + (rng.choice([-50, 50]) if rng.random() < 0.25 else 0)) for t, y in
               series(lambda m: 10 + 0.5 * m, 120)]
        self.assertAlmostEqual(soak.theil_sen(pts) * MIN, 0.5, delta=0.05)

    def test_too_few_points(self):
        self.assertIsNone(soak.theil_sen([]))
        self.assertIsNone(soak.theil_sen([(0.0, 1.0)]))

    def test_strata_keep_a_level_change_from_looking_like_a_trend(self):
        # No trend: 100 MB with no game, 110 MB while one runs (shared
        # libraries), give or take 1 MB. Games are rare early on and
        # common late.
        rng = random.Random(0)
        pts = []
        for i in range(121):
            s = "game" if rng.random() < i / 120 else "idle"
            pts.append((i * MIN, 100.0 + (10.0 if s == "game" else 0.0) + rng.uniform(-1, 1), s))
        plain = soak.theil_sen([(t, y) for t, y, _ in pts]) * HOUR
        strat = soak.theil_sen(pts) * HOUR
        self.assertGreater(plain, 1.0, "without strata the mix's drift reads as growth")
        self.assertLess(abs(strat), 0.3)

    def test_a_long_series_is_subsampled_and_still_right(self):
        pts = series(lambda m: 5 + 0.1 * m, 8 * 60, every=0.25)
        self.assertGreater(len(pts), 400)
        self.assertAlmostEqual(soak.theil_sen(pts) * MIN, 0.1, places=6)


class Trend(unittest.TestCase):
    def flag(self, pts, limit=1.0, least=2.0):
        return soak.trend(pts, pts[0][0], pts[-1][0], limit, least)

    def test_a_planted_leak_of_a_mb_a_minute_is_flagged_in_20_minutes(self):
        tr = self.flag(series(lambda m: 50 + m, 20, noise=0.3))
        self.assertTrue(tr["flag"])
        self.assertAlmostEqual(tr["slope_h"], 60, delta=5)

    def test_flat_noise_is_not(self):
        tr = self.flag(series(lambda m: 50, 20, noise=0.5))
        self.assertFalse(tr["flag"])

    def test_warming_up_in_the_first_third_is_not(self):
        # Grows 30 MB in its first hour (imports, caches), then holds.
        tr = self.flag(series(lambda m: 40 + min(m, 60) / 2, 6 * 60, noise=0.3))
        self.assertFalse(tr["flag"])
        self.assertLess(abs(tr["slope_h"]), 0.5)

    def test_a_slow_leak_over_a_night_is_flagged_and_a_slower_one_isnt(self):
        self.assertTrue(self.flag(series(lambda m: 40 + 1.5 * m / 60, 8 * 60, noise=0.5))["flag"])
        self.assertFalse(self.flag(series(lambda m: 40 + 0.5 * m / 60, 8 * 60, noise=0.5))["flag"])

    def test_a_short_run_needs_the_growth_too(self):
        # 3 MB/h is over the limit, but over 13 minutes it's 0.7 MB: noise.
        tr = self.flag(series(lambda m: 40 + 3 * m / 60, 20))
        self.assertGreater(tr["slope_h"], 1.0)
        self.assertFalse(tr["flag"])

    def test_one_more_open_file_halfway_isnt_a_leak(self):
        tr = self.flag(series(lambda m: 11 if m < 4 * 60 else 12, 8 * 60), limit=1.0, least=2.0)
        self.assertFalse(tr["flag"])

    def test_an_fd_a_game_is_a_leak(self):
        # One more open file every ~3 minutes, as a leak per launch would be.
        tr = self.flag(series(lambda m: 11 + m // 3, 2 * 60), limit=1.0, least=2.0)
        self.assertTrue(tr["flag"])

    def restarted(self, rate_mb_h, minutes=8 * 60, every=30):
        """A service killed every `every` minutes (the soak's launcher):
        each life starts at 100 MB, takes 5 MB more in its first two
        minutes (loading), then grows at rate_mb_h."""
        rng = random.Random(5)
        pts = []
        for m in range(minutes + 1):
            life, age = m // every, m % every
            y = 100 + (5 if age >= 2 else 2.5 * age) + rate_mb_h * age / 60 + rng.uniform(-0.3, 0.3)
            pts.append((m * MIN, y, ("idle", 1000 + life)))
        return soak.after_warmup(pts)

    def test_a_leak_reset_by_restarts_is_still_flagged(self):
        pts = self.restarted(3.0)
        plain = soak.theil_sen([(t, y) for t, y, _ in pts]) * HOUR
        self.assertLess(plain, 1.0, "across lives the restarts hide it")
        tr = self.flag(pts)
        self.assertTrue(tr["flag"], tr)
        self.assertAlmostEqual(tr["slope_h"], 3.0, delta=0.5)

    def test_restarts_that_only_load_again_are_not(self):
        tr = self.flag(self.restarted(0.0))
        self.assertFalse(tr["flag"], tr)
        self.assertLess(abs(tr["slope_h"]), 0.5)

    def lives(self, fn, minutes=8 * 60, every=30, seed=6):
        """fn(age in minutes, rng) for a service the soak kills every
        `every` minutes, sampled each minute, after the warm-up."""
        rng = random.Random(seed)
        pts = [(m * MIN, fn(m % every, rng), ("idle", 1000 + m // every)) for m in range(minutes + 1)]
        return soak.after_warmup(pts)

    def test_first_use_in_every_life_isnt_a_leak(self):
        # Qt opens a file or two the first time a screen is shown (Browse
        # library, a toast), at some point in each life: two steps.
        steps = {}

        def fds(age, rng):
            if age == 0:
                steps["at"] = sorted(rng.uniform(3, 14) for _ in range(2))
            return 23 + sum(1 for a in steps["at"] if age >= a)
        self.assertFalse(self.flag(self.lives(fds))["flag"])

    def test_settling_in_every_life_isnt_a_leak(self):
        # 10 MB more over a life's first minutes, most of it in the first 3.
        tr = self.flag(self.lives(lambda age, rng: 250 - 10 * math.exp(-age / 3) + rng.uniform(-0.3, 0.3)))
        self.assertFalse(tr["flag"], tr)

    def test_an_fd_a_game_is_a_leak_in_every_life_too(self):
        tr = self.flag(self.lives(lambda age, rng: 23 + age // 3), limit=1.0, least=2.0)
        self.assertTrue(tr["flag"], tr)

    def test_warmup_is_left_out_of_new_lives_only(self):
        pts = [(t * MIN, 0.0, ("idle", 1 if t < 10 else 2)) for t in range(20)]
        kept = [p[0] / MIN for p in soak.after_warmup(pts)]
        self.assertEqual(kept, list(range(10)) + list(range(15, 20)))

    def test_too_few_samples(self):
        tr = self.flag(series(lambda m: m, 4))
        self.assertFalse(tr["flag"])
        self.assertEqual(tr["note"], "too few samples")


class Tails(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "events.jsonl")

    def append(self, *recs, raw=None):
        with open(self.path, "a") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
            if raw:
                f.write(raw)

    def test_from_the_end_then_new_records(self):
        self.append({"t": 1, "kind": "old"})
        tail = soak.Tail(self.path)
        self.assertEqual(tail.read(), [])
        self.append({"t": 2, "kind": "new"})
        self.assertEqual([r["kind"] for r in tail.read()], ["new"])
        self.assertEqual(tail.read(), [])

    def test_a_line_being_written_waits(self):
        tail = soak.Tail(self.path)
        self.append({"t": 1, "kind": "a"}, raw='{"t": 2, "ki')
        self.assertEqual([r["kind"] for r in tail.read()], ["a"])
        self.append(raw='nd": "b"}\n')
        self.assertEqual([r["kind"] for r in tail.read()], ["b"])

    def test_a_rotation_reads_the_rest_of_the_old_file_first(self):
        self.append({"t": 1, "kind": "a"})
        tail = soak.Tail(self.path)
        self.append({"t": 2, "kind": "b"})
        os.replace(self.path, self.path + ".1")
        self.append({"t": 3, "kind": "c"})
        self.assertEqual([r["kind"] for r in tail.read()], ["b", "c"])

    def test_a_log_that_isnt_there_yet_is_read_from_its_top(self):
        tail = soak.Tail(self.path)
        self.assertEqual(tail.read(), [])
        self.append({"t": 1, "kind": "a"})
        self.assertEqual([r["kind"] for r in tail.read()], ["a"])

    def test_a_log_replaced_by_a_shorter_one_is_read_from_its_top(self):
        self.append(*({"t": i, "kind": "x"} for i in range(50)))
        tail = soak.Tail(self.path)
        with open(self.path, "w") as f:  # same inode, truncated
            f.write(json.dumps({"t": 99, "kind": "fresh"}) + "\n")
        self.assertEqual([r["kind"] for r in tail.read()], ["fresh"])

    def test_a_plain_text_log_by_lines(self):
        # reboot.log: couchmix-reboot@ appends a line each time it fires.
        path = os.path.join(self.tmp.name, "reboot.log")
        tail = soak.Tail(path, parse=soak.text_line)  # not there yet: all of it is new
        with open(path, "a") as f:
            f.write("2026-10-04T07:00:00+00:00 would reboot: couchmix-launcher.service failed repeatedly\n\n")
        self.assertEqual(tail.read(), ["2026-10-04T07:00:00+00:00 would reboot: "
                                       "couchmix-launcher.service failed repeatedly"])
        self.assertEqual(tail.read(), [])

    def test_recent_finds_by_kind_time_and_fields(self):
        rec = soak.Recent(self.path)
        self.append({"t": 1, "kind": "slot", "key": "a", "connected": True},
                    {"t": 5, "kind": "slot", "key": "b", "connected": False},
                    {"t": 6, "kind": "slot", "key": "b", "connected": True})
        rec.poll()
        self.assertEqual(rec.find("slot", 2, key="b", connected=True)["t"], 6)
        self.assertIsNone(rec.find("slot", 7))

    def test_frames_and_their_stats(self):
        path = os.path.join(self.tmp.name, "1-x.frames")
        with open(path, "w") as f:
            # 20 ms frames, one late by two frames, then a pause of 3 s (Home)
            us = 0
            for i in range(50):
                us += 60000 if i == 25 else 20000
                f.write(f"{i} {us}\n")
            us += 3_000_000
            f.write(f"50 {us}\n")
        ft = soak.FramesTail(path, from_start=True)
        times = ft.read()
        self.assertEqual(len(times), 51)
        st = soak.frame_stats(times)
        self.assertEqual(st["n"], 49)  # the pause isn't a frame time
        self.assertEqual(st["drops"], 2)
        self.assertEqual(st["max_ms"], 60.0)
        self.assertEqual(ft.read(), [])


class Disk(unittest.TestCase):
    def test_results_split_and_the_library_downloads_and_saves(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def put(rel, size):
            path = os.path.join(tmp.name, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(b"x" * size)
        put("results/events.jsonl", 100)
        put("results/reboot.log", 10)
        put("results/runs/000001-abc.log", 1000)
        put("results/runs/000001-abc.frames", 500)
        put("results/runs/000002-abc.log", 7)
        put("results/soak-1/samples.jsonl", 3000)
        put("library/abc/root/bin/game", 4000)
        put("saves/default/abc/game.sav", 64)
        d = soak.disk_sample(*(os.path.join(tmp.name, x) for x in ("results", "library", "downloads", "saves")))
        self.assertEqual(d["files"], {"events.jsonl": 100, "reboot.log": 10})
        self.assertEqual((d["runs"], d["runs_bytes"]), (2, 1507))
        self.assertEqual(d["logs_bytes"], 110 + 1507)
        self.assertEqual(d["reports_bytes"], 3000)
        self.assertEqual((d["library_bytes"], d["downloads_bytes"], d["saves_bytes"]), (4000, 0, 64))
        self.assertGreater(d["free_bytes"], 0)


class Plan(unittest.TestCase):
    NAMES = soak.DEFAULT_CARTS

    def test_the_same_seed_plays_the_same_games(self):
        a = [soak.plan_session(random.Random(7), self.NAMES, (20, 120)) for _ in range(1)]
        b = [soak.plan_session(random.Random(7), self.NAMES, (20, 120)) for _ in range(1)]
        self.assertEqual(a, b)
        r1, r2 = random.Random(7), random.Random(7)
        self.assertEqual([soak.plan_session(r1, self.NAMES, (20, 120)) for _ in range(50)],
                         [soak.plan_session(r2, self.NAMES, (20, 120)) for _ in range(50)])

    def test_the_mix(self):
        rng = random.Random(1)
        plans = [soak.plan_session(rng, self.NAMES, (20, 120)) for _ in range(2000)]
        for p in plans:
            homes = len(p["after_home"])
            self.assertTrue(1 <= homes <= 5)
            self.assertEqual(len(p["segments"]), homes + 1)
            self.assertTrue(all(s >= 3.0 for s in p["segments"]))
            self.assertTrue(20 <= sum(p["segments"]) <= 120 + 3 * 6)
            self.assertLessEqual(p["after_home"].count("browse") + p["after_home"].count("restart"), 2)
        share = lambda pred: sum(1 for p in plans if pred(p)) / len(plans)  # noqa: E731
        self.assertAlmostEqual(share(lambda p: "browse" in p["after_home"]), 0.3, delta=0.04)
        self.assertAlmostEqual(share(lambda p: "restart" in p["after_home"]), 0.15, delta=0.04)
        self.assertAlmostEqual(share(lambda p: p["end"] == "force_quit"), 0.3, delta=0.04)
        self.assertEqual({p["cart"] for p in plans}, set(self.NAMES))

    def test_intervals(self):
        e = soak.intervals(10, ["churn=90"])
        self.assertEqual(e["churn"], 90.0)
        self.assertEqual(e["kill_supervisor"], 540.0)
        self.assertEqual(e["pad_replug"], 60.0)
        with self.assertRaises(SystemExit):
            soak.intervals(1, ["nap=5"])

    def test_kills_stay_clear_of_the_start_limit(self):
        # Five starts in 60 s and systemd gives up on a unit and starts
        # couchmix-reboot@. A kill every 30 s, 24 s with the jitter, is
        # three in any minute at most.
        self.assertEqual(soak.intervals(60)["kill_launcher"], 30.0)
        for bad in (["kill_launcher=10"], ["kill_supervisor=29"]):
            with self.assertRaises(SystemExit):
                soak.intervals(1, bad)
        with self.assertRaises(SystemExit):
            soak.intervals(61)
        every = soak.KILL_MIN_S * 0.8  # the shortest gap the jitter allows
        self.assertLessEqual(int(60 // every) + 1, 3)


class Carts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src.cmx")
        with open(self.src, "wb") as f:
            f.write(b"PK fake cart " * 100)
        self.sha = hashlib.sha256(read(self.src)).hexdigest()
        self.cache = os.path.join(self.tmp.name, "cache")
        self.logged = []

    def write_list(self, sha=None, kind="test", file="src.cmx"):
        """A list beside the cart: its file is relative to the list."""
        path = os.path.join(self.tmp.name, "carts.json")
        cart = {"name": "fake", "kind": kind, "expect": "plays", "file": file}
        if sha:
            cart["sha256"] = sha
        with open(path, "w") as f:
            json.dump({"carts": [cart]}, f)
        return path

    def cache_it(self, list_path, names=("fake",), dev=None):
        soak.ensure_cache(self.cache, list(names), list_path, dev or self.tmp.name, log=self.logged.append)

    def test_the_lists_file_checked(self):
        self.cache_it(self.write_list(self.sha))
        self.assertEqual(read(os.path.join(self.cache, "fake.cmx")), read(self.src))

    def test_a_file_that_isnt_the_lists_build_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "isn't the list's build"):
            self.cache_it(self.write_list("0" * 64))
        self.assertEqual(os.listdir(self.cache), [])

    def test_a_port_not_built_says_how_to_build_it(self):
        with self.assertRaisesRegex(RuntimeError, "bench/ports/build.py"):
            self.cache_it(self.write_list(kind="port", file="thirdparty/fake.cmx"))

    def test_the_same_build_isnt_copied_again_and_a_new_one_is(self):
        lst = self.write_list()
        self.cache_it(lst)
        self.cache_it(lst)
        self.assertEqual(len(self.logged), 1)
        with open(self.src, "wb") as f:
            f.write(b"a new build")
        self.cache_it(lst)
        self.assertEqual(len(self.logged), 2)
        self.assertEqual(read(os.path.join(self.cache, "fake.cmx")), b"a new build")

    def test_one_the_list_doesnt_have_comes_from_the_dev_carts(self):
        dev = os.path.join(self.tmp.name, "dev")
        os.makedirs(dev)
        with open(os.path.join(dev, "zz-ours.cmx"), "wb") as f:
            f.write(b"ours")
        self.cache_it(self.write_list(self.sha), ["zz-ours"], dev)
        self.assertEqual(read(os.path.join(self.cache, "zz-ours.cmx")), b"ours")

    def test_the_default_carts_are_the_lists_and_committed(self):
        """The soak needs no port built: what it plays and churns are
        committed carts the list names."""
        listed = soak.load_list(os.path.join(os.path.dirname(soak.__file__), "carts.json"))
        for name in soak.DEFAULT_CARTS + [soak.CHURN_CART]:
            self.assertIn(name, listed)
            self.assertNotEqual(listed[name]["kind"], "port", name)
            self.assertTrue(os.path.isfile(soak.cart_file(listed[name], os.path.join(
                os.path.dirname(soak.__file__), "carts.json"))), name)
        self.assertNotIn(soak.CHURN_CART, soak.DEFAULT_CARTS)

    def test_the_server_serves_the_cache_and_the_churn_url(self):
        os.makedirs(os.path.join(self.tmp.name, "c"))
        with open(os.path.join(self.tmp.name, "c", "x.cmx"), "wb") as f:
            f.write(b"cart bytes")
        srv = soak.CartServer(os.path.join(self.tmp.name, "c"), 0)
        self.addCleanup(srv.close)
        base = f"http://127.0.0.1:{srv.httpd.server_address[1]}"
        self.assertEqual(fetch(base + "/x.cmx"), b"cart bytes")
        self.assertEqual(fetch(base + "/churn/x.cmx"), b"cart bytes")
        with self.assertRaises(urllib.error.HTTPError):
            fetch(base + "/nope.cmx")


class FakeLibrary:
    """The supervisor's add, game and remove as install uses them. Like the
    real one, the library's list has no URLs: add says a URL is known."""

    def __init__(self, rec, sha):
        self.games = {"g1": rec} if rec else {}
        self.sha, self.calls = sha, []

    def call(self, cmd, timeout=5, **kw):
        self.calls.append(cmd)
        if cmd == "add":
            if "g1" in self.games:
                return {"ok": True, "id": "g1", "duplicate": True}
            self.games["g1"] = {"id": "g1", "state": "installed", "sha256": self.sha}
            return {"ok": True, "id": "g1", "duplicate": False}
        if cmd == "game":
            return {"ok": True, "game": self.games[kw["id"]]}
        if cmd == "remove":
            del self.games[kw["id"]]
        return {"ok": True}


class Install(unittest.TestCase):
    """A game the library has from the soak's URL already is played only
    if it's the cache's build: otherwise a new build would never come in."""

    SHA = hashlib.sha256(b"the cart").hexdigest()

    def install(self, rec):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with open(os.path.join(tmp.name, "x.cmx"), "wb") as f:
            f.write(b"the cart")
        lib = FakeLibrary(rec, self.SHA)
        fake = types.SimpleNamespace(a=types.SimpleNamespace(cache=tmp.name, deadline_scale=1.0), con=lib,
                                     log=lambda m: None)
        fake.wait_game = lambda gid, states, until: lib.games[gid]
        return lib, soak.Soak.install(fake, "x", "http://127.0.0.1:8710/x.cmx")

    def test_another_build_comes_in_again(self):
        lib, gid = self.install({"id": "g1", "state": "installed", "sha256": "old"})
        self.assertIn("remove", lib.calls)
        self.assertEqual((gid, lib.games["g1"]["sha256"]), ("g1", self.SHA))

    def test_the_same_build_stays(self):
        lib, gid = self.install({"id": "g1", "state": "installed", "sha256": self.SHA})
        self.assertNotIn("remove", lib.calls)
        self.assertEqual(gid, "g1")

    def test_one_that_didnt_install_comes_in_again(self):
        """Even this build: a refusal may have been the console's, since
        fixed (a library the runtime lacked)."""
        lib, _ = self.install({"id": "g1", "state": "unplayable", "sha256": self.SHA})
        self.assertIn("remove", lib.calls)
        self.assertEqual(lib.games["g1"]["state"], "installed")

    def test_a_new_game(self):
        lib, gid = self.install(None)
        self.assertEqual((gid, lib.calls.count("add")), ("g1", 1))


class CheckSave(unittest.TestCase):
    """A native game's save is a directory: once it has quit, one that
    saved has files there, within its manifest's space."""

    def check(self, files, saved=True, save_size=1024, failed=False, on_quit=False, late=None):
        """on_quit: files are written after the scan the quit (at t 4)
        takes; late: a record the supervisor writes 0.3 s into the check."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        save = os.path.join(tmp.name, "save")
        os.makedirs(save)
        before = soak.scan_saves(save)

        def write_files():
            for name, data in files.items():
                with open(os.path.join(save, name), "wb") as f:
                    f.write(data)
        if not on_quit:
            write_files()
            before = soak.scan_saves(save)
        log = os.path.join(tmp.name, "events.jsonl")
        open(log, "w").close()
        ev = soak.Recent(log)
        recs = [{"kind": "runner_info", "t": 2, "game": "g1", "save_size": save_size}]
        if saved:
            recs.append({"kind": "saved", "t": 3, "game": "g1", "bytes": 8})
        if failed:
            recs.append({"kind": "save_failed", "t": 3, "game": "g1", "reason": "write_failed"})
        recs.append({"kind": "saved", "t": 3, "game": "another"})
        with open(log, "a") as f:
            f.write("".join(json.dumps(r) + "\n" for r in recs))
        if on_quit:
            write_files()
        if late:
            def later():
                time.sleep(0.3)
                with open(log, "a") as f:
                    f.write(json.dumps(late) + "\n")
            th = threading.Thread(target=later)
            th.start()
            self.addCleanup(th.join)
        fake = types.SimpleNamespace(logs={"events": ev})
        return soak.Soak.check_save(fake, {"t": 1, "gid": "g1", "launch": {"save": save}}, before, 4)

    def test_saves_on_disk(self):
        r = self.check({"probe.sav": b"12345678"})
        self.assertEqual((r.get("ok", True), r["saves"], r["save_bytes"], r["save_files"]), (True, 1, 8, 1))

    def test_saved_but_nothing_there(self):
        r = self.check({})
        self.assertFalse(r["ok"])
        self.assertTrue(r["reason"].startswith("save missing"), r)

    def test_over_its_space(self):
        r = self.check({"a.sav": b"x" * 2000})
        self.assertTrue(r["reason"].startswith("save over its space"), r)

    def test_nothing_saved_isnt_looked_for(self):
        self.assertEqual(self.check({}, saved=False), {"saves": 0})

    def test_a_failed_write(self):
        r = self.check({"probe.sav": b"12345678"}, failed=True)
        self.assertEqual(r["reason"], "save failed: write_failed")

    def test_a_save_on_quit_waits_for_its_saved_event(self):
        """probe saves only as it quits, and the supervisor's saved event
        for that comes after the game has gone, often after the idle state:
        the check waits for it rather than skip the save."""
        r = self.check({"probe.sav": b"12345678"}, saved=False, on_quit=True,
                       late={"kind": "saved", "t": 5, "game": "g1", "bytes": 8})
        self.assertEqual((r.get("ok", True), r["saves"], r["save_files"]), (True, 1, 1))
        self.assertNotIn("watcher", r)

    def test_a_save_on_quit_the_supervisor_didnt_say(self):
        with mock.patch.object(soak, "QUIT_SAVE_WAIT_S", 0.2):
            r = self.check({"probe.sav": b"12345678"}, saved=False, on_quit=True)
        self.assertEqual((r.get("ok", True), r["saves"], r["save_files"]), (True, 0, 1))
        self.assertIn("no saved event", r["watcher"])

    def test_a_save_on_quit_still_checked_on_disk(self):
        with mock.patch.object(soak, "QUIT_SAVE_WAIT_S", 0.2):
            r = self.check({"a.sav": b"x" * 2000}, saved=False, on_quit=True)
        self.assertTrue(r["reason"].startswith("save over its space"), r)

    def test_no_wait_when_nothing_changed_on_quit(self):
        t = time.monotonic()
        with mock.patch.object(soak, "QUIT_SAVE_WAIT_S", 5):
            r = self.check({}, saved=False)
        self.assertLess(time.monotonic() - t, 1)
        self.assertEqual(r, {"saves": 0})


def sample(t, services, game=False, **extra):
    s = {"t": t, "wall": 1e9 + t, "elapsed": t, "state": "running" if game else "idle",
         "services": {n: {"pss_kb": v * 1024, "rss_kb": v * 1024, "anon_kb": v * 512, "uss_kb": v * 800,
                          "fds": 12, "threads": 4, "procs": 1} for n, v in services.items()},
         "game": {"pss_kb": 200 * 1024, "cart": "probe"} if game else None,
         "units": {"couchmix-supervisor.service": {"active": "active", "nrestarts": 0},
                   "couchmix-launcher.service": {"active": "active", "nrestarts": 0}},
         "disk": {"logs_bytes": 10 << 20, "runs_bytes": 5 << 20, "runs": 3, "files": {"events.jsonl": 1 << 20},
                  "library_bytes": 80 << 20, "downloads_bytes": 0, "free_bytes": 5 << 30},
         "thermal": {}, "oom_kill": 0, "saves": {"saved": 1}, "terminated": {},
         "launcher_frames": {"records": 1, "n": 100, "dropped": 0}, "game_frames": [], "logs": {}}
    for k, v in extra.items():
        s[k] = v
    return s


class Summary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def write(self, name, recs):
        with open(os.path.join(self.d, name), "w") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")

    def run_dir(self, minutes=20, launcher_restarts=0, kills=0):
        rng = random.Random(4)
        samples = []
        for i in range(minutes + 1):
            t = i * MIN
            game = rng.random() < 0.6
            # The launcher shares libraries with a game: 4 MB less PSS while one runs.
            s = sample(t, {"supervisor": 30 + rng.uniform(-0.2, 0.2),
                           "launcher": 120 - (4 if game else 0) + rng.uniform(-0.3, 0.3),
                           "planted-leak": 10 + i}, game=game)
            s["units"]["couchmix-launcher.service"]["nrestarts"] = launcher_restarts * i // minutes
            if i == minutes // 2:
                s["terminated"] = {"quit": 3, "hang": 1}
                s["saves"] = {"saved": 2, "save_failed": 1}
            samples.append(s)
        self.write("samples.jsonl", samples)
        acts = []
        for i in range(minutes * 3):
            t = i * 20.0
            acts.append({"t": t, "elapsed": t, "kind": "home", "ok": True, "latency_ms": 20 + (i % 5)})
            acts.append({"t": t + 5, "elapsed": t + 5, "kind": "launch", "ok": True, "latency_ms": 400})
        acts.append({"t": 300.0, "elapsed": 300.0, "kind": "resume", "ok": False, "reason": "never ran again"})
        acts += [{"t": 100.0 * (k + 1), "kind": "kill_launcher", "ok": True, "latency_ms": 1200}
                 for k in range(kills)]
        acts.append({"t": 1.0, "kind": "kill_supervisor", "skipped": "needs the systemd units"})
        self.write("actions.jsonl", acts)
        self.write("failures.jsonl", [{"t": 300.0, "elapsed": 300.0, "kind": "resume",
                                       "reason": "never ran again"}])
        with open(os.path.join(self.d, "run.json"), "w") as f:
            json.dump({"t0": 0.0, "t_end": minutes * MIN, "wall0": 1e9, "seed": 1, "host": "test",
                       "args": {"pad": "uinput", "scale": 10, "sample_every": 60}, "systemd": True,
                       "qt_launcher": True, "kills": {"couchmix-launcher.service": kills},
                       "limits": {"home_ms": 30}}, f)

    def test_the_planted_leak_and_only_it(self):
        self.run_dir()
        res = soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        leaks = [f for f in res["flags"] if "grows" in f]
        self.assertEqual(len(leaks), 1, res["flags"])
        self.assertIn("planted-leak pss_mb", leaks[0])
        self.assertFalse(res["trends"]["launcher.pss_mb"]["flag"])
        self.assertIn("| planted-leak (planted) | pss_mb |", md)

    def test_failures_saves_ends_and_skips_are_reported(self):
        self.run_dir()
        res = soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        flags = " / ".join(res["flags"])
        self.assertIn("1 failed actions (resume 1)", flags)
        self.assertIn("saves: 1 failed", flags)
        self.assertIn("games ended badly: hang 1", flags)
        self.assertIn("| resume | 1 | 1 |", md)
        self.assertIn("kill_supervisor (needs the systemd units)", md)
        self.assertIn("## Home, p95 per 5 min", md)

    def test_restarts_the_soak_didnt_cause(self):
        self.run_dir(launcher_restarts=3, kills=2)
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertIn("couchmix-launcher.service restarted 1 times the soak didn't cause", flags)
        self.run_dir(launcher_restarts=2, kills=2)
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertNotIn("restarted", flags)

    def rewrite_samples(self, fn):
        with open(os.path.join(self.d, "samples.jsonl")) as f:
            samples = [json.loads(line) for line in f]
        for i, s in enumerate(samples):
            fn(i, s)
        self.write("samples.jsonl", samples)

    def test_restarts_counted_across_a_reset_to_zero(self):
        # The soak kills the launcher 4 times; its recovery restarts
        # couchmix.target after a reset-failed, which zeroes NRestarts.
        self.run_dir(kills=4)
        counts = [0] * 5 + [1] * 5 + [2] * 5 + [0] * 3 + [1] * 2 + [2]
        self.rewrite_samples(lambda i, s: s["units"]["couchmix-launcher.service"].update(nrestarts=counts[i]))
        self.assertEqual(soak.restarts_seen(counts), 4)
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertNotIn("restarted", flags)
        # One more, which the soak didn't cause, hidden by the reset in a
        # plain last-minus-first.
        counts[-1] = 3
        self.rewrite_samples(lambda i, s: s["units"]["couchmix-launcher.service"].update(nrestarts=counts[i]))
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertIn("couchmix-launcher.service restarted 1 times the soak didn't cause", flags)

    def test_the_reboot_fallback_and_the_start_limit_are_flagged(self):
        self.run_dir()
        line = "2026-10-04T07:00:00+00:00 would reboot: couchmix-supervisor.service failed repeatedly"

        def fired(i, s):
            if i == 12:
                s["reboot_log"] = [line]
                s["units"]["couchmix-supervisor.service"].update(active="failed", result="start-limit-hit")
        self.rewrite_samples(fired)
        res = soak.summarize(self.d)
        flags = " / ".join(res["flags"])
        self.assertIn("the reboot fallback fired 1 times: " + line, flags)
        self.assertIn("couchmix-supervisor.service hit its start limit", flags)
        self.assertIn(line, read(os.path.join(self.d, "soak.md")).decode())

    def test_files_the_run_never_wrote_dont_count_against_the_bounds(self):
        # An old 300 MB log from before milestone 007's rotation, untouched.
        self.run_dir()

        def old(i, s):
            s["disk"]["files"]["audio-old.jsonl"] = 300 << 20
            s["disk"]["files"]["events.jsonl"] = (1 << 20) + i * 1000
            s["disk"]["logs_bytes"] += 300 << 20
        self.rewrite_samples(old)
        res = soak.summarize(self.d)
        self.assertEqual([f for f in res["flags"] if "bound" in f or "rotation" in f], [], res["flags"])
        self.assertIn("Not written during the run, so left out: 1 files, 300.0 MB",
                      read(os.path.join(self.d, "soak.md")).decode())

        def growing(i, s):  # one that is written past its rotation is flagged
            s["disk"]["files"]["events.jsonl"] = (8 << 20) + i * (1 << 20)
        self.rewrite_samples(growing)
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertIn("events.jsonl reached 28.0 MB, past its 8 MB rotation", flags)

    # The Qt launcher's PSS (MB) by minutes since it started, in the sim
    # (run with no launcher kills, a game running): it settles for about
    # 20 minutes, then holds.
    SETTLING = [(0, 238.4), (1.7, 286.4), (3.3, 292.0), (5, 294.4), (6.7, 294.4), (8.3, 294.9), (10, 296.4),
                (11.7, 297.0), (13.3, 296.2), (15, 297.5), (16.7, 297.2), (18.3, 297.6), (20, 299.3), (45, 299.0)]

    def settling(self, age):
        for (a0, y0), (a1, y1) in zip(self.SETTLING, self.SETTLING[1:]):
            if age <= a1:
                return y0 + (y1 - y0) * (age - a0) / (a1 - a0)
        return self.SETTLING[-1][1]

    def launcher_lives(self, fn, every, hours=8):
        """A run whose launcher the soak kills every `every` minutes
        (jittered as the soak does), fn(age in minutes) its PSS."""
        rng = random.Random(9)
        samples, m, life = [], 0, 0
        while m <= hours * 60:
            n = int(every * rng.uniform(0.8, 1.2))
            for age in range(n):
                if m > hours * 60:
                    break
                s = sample(m * MIN, {"input": 20 + rng.uniform(-0.2, 0.2),
                                     "launcher": fn(age) + rng.uniform(-0.3, 0.3)}, game=True)
                s["services"]["launcher"]["main"] = 5000 + life
                samples.append(s)
                m += 1
            life += 1
        self.write("samples.jsonl", samples)
        self.write("actions.jsonl", [])
        self.write("failures.jsonl", [])
        with open(os.path.join(self.d, "run.json"), "w") as f:
            json.dump({"t0": 0.0, "t_end": hours * HOUR, "args": {}, "kills": {"couchmix-launcher.service": life}}, f)
        return soak.summarize(self.d)

    def test_a_launcher_settling_in_half_hour_lives_isnt_called_a_leak(self):
        res = self.launcher_lives(self.settling, 30)
        tr = res["trends"]["launcher.pss_mb"]
        self.assertFalse(tr["flag"], tr)
        self.assertEqual([f for f in res["flags"] if "grows" in f], [])
        # It isn't called fine either: the numbers are there, and why.
        self.assertTrue(tr["unjudged"], tr)
        self.assertIn("too short to tell settling from a leak", tr["note"])
        self.assertIn("launcher pss_mb grows", " ".join(res["unjudged"]))
        self.assertIn("**Not judged**", read(os.path.join(self.d, "soak.md")).decode())

    def test_lives_long_enough_are_judged(self):
        tr = self.launcher_lives(self.settling, 60)["trends"]["launcher.pss_mb"]
        self.assertFalse(tr["flag"] or tr.get("unjudged"), tr)
        self.assertLess(abs(tr["slope_h"]), 1.0)
        tr = self.launcher_lives(lambda age: self.settling(age) + 3 * age / 60, 60)["trends"]["launcher.pss_mb"]
        self.assertTrue(tr["flag"], tr)
        self.assertAlmostEqual(tr["slope_h"], 3.0, delta=0.7)

    def test_one_long_life_after_the_kills_stop_is_judged(self):
        # --kill-until 0.5: killed every half hour for 4 h, then one life.
        def run_of(fn):
            rng = random.Random(2)
            samples, m, life, age = [], 0, 0, 0
            while m <= 8 * 60:
                if m < 4 * 60 and age >= int(30 * rng.uniform(0.8, 1.2)):
                    life, age = life + 1, 0
                s = sample(m * MIN, {"launcher": fn(age) + rng.uniform(-0.3, 0.3)}, game=True)
                s["services"]["launcher"]["main"] = 5000 + life
                samples.append(s)
                m, age = m + 1, age + 1
            self.write("samples.jsonl", samples)
            with open(os.path.join(self.d, "run.json"), "w") as f:
                json.dump({"t0": 0.0, "t_end": 8 * HOUR, "args": {}}, f)
            return soak.summarize(self.d)["trends"]["launcher.pss_mb"]
        self.write("actions.jsonl", [])
        self.write("failures.jsonl", [])
        tr = run_of(self.settling)
        self.assertFalse(tr["flag"] or tr.get("unjudged"), tr)
        self.assertTrue(run_of(lambda age: self.settling(age) + 2 * age / 60)["flag"])

    def test_under_voltage_from_before_the_run_isnt_flagged(self):
        # get_throttled's bits 16-19 stick from boot: 0x50000 is an
        # under-voltage and a throttle some time before the soak started.
        self.run_dir()
        self.rewrite_samples(lambda i, s: s.update(thermal={"temp_c": 60.0 + i / 10, "throttled": 0x50000}))
        res = soak.summarize(self.d)
        self.assertEqual([f for f in res["flags"] if "throttl" in f], [])
        md = read(os.path.join(self.d, "soak.md")).decode()
        self.assertIn("## Heat", md)
        self.assertIn("60.0 to 62.0 °C", md)
        # One during the run: now (bit 0) and since boot (bit 16) at once.
        self.rewrite_samples(lambda i, s: s.update(thermal={"temp_c": 60.0, "throttled": 0x10001 if i == 9 else
                                                            0x10000 if i > 9 else 0}))
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertIn("the console reported throttling or under-voltage during the run (0x10001)", flags)

    def test_non_pi_thermal_summary_and_linux_cooling_throttling(self):
        self.run_dir()
        # Temperature zones only (no vcgencmd): never claim "throttled bits seen: 0x0".
        self.rewrite_samples(lambda i, s: s.update(thermal={"temp_c": 55.0 + i / 10}))
        res = soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        self.assertNotIn("throttled bits seen", md)
        self.assertIn("55.0 to 57.0 °C", md)
        self.assertEqual([f for f in res["flags"] if "throttl" in f], [])

        # Linux passive cooling / cpufreq sampled with zero throttling.
        self.rewrite_samples(lambda i, s: s.update(thermal={"temp_c": 62.0, "linux_throttled": False}))
        res = soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        self.assertNotIn("throttled bits seen", md)
        self.assertIn("thermal throttling: none seen.", md)
        self.assertEqual([f for f in res["flags"] if "throttl" in f], [])

        # Active Linux thermal throttling flags the run with board-neutral wording.
        self.rewrite_samples(lambda i, s: s.update(thermal={"temp_c": 82.0, "linux_throttled": i in (4, 5)}))
        res = soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        self.assertNotIn("throttled bits seen", md)
        self.assertIn("thermal throttling seen in 2/21 samples.", md)
        self.assertIn("the console reported thermal throttling during the run (2/21 samples)", " / ".join(res["flags"]))

        # Verify thermal_sample sysfs fallback ignores pwm-fan and detects cpufreq/devfreq capping.
        def put(path, data):
            with open(path, "wb") as f:
                f.write(data)

        with tempfile.TemporaryDirectory() as sysfs:
            thermal = os.path.join(sysfs, "thermal")
            cpufreq = os.path.join(sysfs, "cpufreq")
            os.makedirs(os.path.join(thermal, "thermal_zone0"))
            os.makedirs(os.path.join(thermal, "cooling_device0"))
            os.makedirs(os.path.join(thermal, "cooling_device1"))
            os.makedirs(os.path.join(cpufreq, "policy4"))
            put(os.path.join(thermal, "thermal_zone0", "temp"), b"64500\n")
            put(os.path.join(thermal, "cooling_device0", "type"), b"pwm-fan\n")
            put(os.path.join(thermal, "cooling_device0", "cur_state"), b"3\n")
            put(os.path.join(thermal, "cooling_device1", "type"), b"thermal-cpufreq-0\n")
            put(os.path.join(thermal, "cooling_device1", "cur_state"), b"0\n")
            put(os.path.join(cpufreq, "policy4", "scaling_max_freq"), b"2400000\n")
            put(os.path.join(cpufreq, "policy4", "cpuinfo_max_freq"), b"2400000\n")
            sample = soak.thermal_sample({"vcgencmd": False}, thermal, cpufreq)
            self.assertEqual(sample, {"temp_c": 64.5, "linux_throttled": False})

            put(os.path.join(thermal, "cooling_device1", "cur_state"), b"2\n")
            self.assertIs(soak.thermal_sample({"vcgencmd": False}, thermal, cpufreq)["linux_throttled"], True)

            put(os.path.join(thermal, "cooling_device1", "cur_state"), b"0\n")
            put(os.path.join(cpufreq, "policy4", "scaling_max_freq"), b"1800000\n")
            self.assertIs(soak.thermal_sample({"vcgencmd": False}, thermal, cpufreq)["linux_throttled"], True)

    def test_a_save_on_quit_with_no_saved_event_is_counted(self):
        self.run_dir()
        with open(os.path.join(self.d, "actions.jsonl"), "a") as f:
            f.write(json.dumps({"t": 1000.0, "kind": "quit", "ok": True, "saves": 0, "save_files": 1,
                                "watcher": "the supervisor sent no saved event for the save on Quit"}) + "\n")
        soak.summarize(self.d)
        md = read(os.path.join(self.d, "soak.md")).decode()
        self.assertIn("1 written on Quit without a saved event from the supervisor.", md)

    def test_home_over_its_limit(self):
        self.run_dir()
        with open(os.path.join(self.d, "actions.jsonl"), "a") as f:
            for k in range(10):
                f.write(json.dumps({"t": 1000.0 + k, "kind": "home", "ok": True, "latency_ms": 80}) + "\n")
        flags = " / ".join(soak.summarize(self.d)["flags"])
        self.assertIn("Home p95 80", flags)

    def test_a_run_cut_short_still_summarizes(self):
        self.run_dir()
        os.remove(os.path.join(self.d, "run.json"))
        with open(os.path.join(self.d, "samples.jsonl"), "a") as f:
            f.write('{"t": 99999, "serv')  # the last line, half written
        res = soak.summarize(self.d)
        self.assertEqual(res["samples"], 21)


class Slowed(unittest.TestCase):
    def test_one_slow_add_in_a_handful_isnt_a_slowdown(self):
        # Three adds an hour: the p95 of three is the slowest of them.
        self.assertEqual(soak.slowed([250, 255, 260], [252, 258, 2400]), (False, 50))

    def test_a_handful_that_all_got_slower_is(self):
        self.assertEqual(soak.slowed([250, 255, 260, 250], [600, 610, 620, 605]), (True, 50))

    def test_many_compare_their_p95(self):
        self.assertEqual(soak.slowed([10.0] * 30, [10.0] * 25 + [50.0] * 5), (True, 95))
        self.assertEqual(soak.slowed([10.0] * 30, [10.0] * 29 + [500.0]), (False, 95))
        self.assertFalse(soak.slowed([10.0] * 2, [900.0] * 2)[0])


class FakeSupervisor:
    """The supervisor's socket, enough for status, quit and the library."""

    def __init__(self, path, state="running", games=None):
        self.state, self.got = state, []
        self.games = dict(games or {})  # id -> normalized url
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self.client, args=(c,), daemon=True).start()

    def client(self, c):
        with c, c.makefile("rb") as f:
            for line in f:
                msg = json.loads(line)
                self.got.append(msg["cmd"])
                reply = {"reply_to": msg["cmd"], "ok": True}
                if msg["cmd"] == "status":
                    reply["state"] = self.state
                elif msg["cmd"] == "library":
                    reply["games"] = [{"id": gid} for gid in self.games]
                elif msg["cmd"] == "game":
                    reply["game"] = {"id": msg["id"], "name": msg["id"], "normalized_url": self.games[msg["id"]]}
                elif msg["cmd"] == "remove":
                    del self.games[msg["id"]]
                c.sendall((json.dumps(reply) + "\n").encode())

    def close(self):
        self.srv.close()


def raises(exc):
    def fn(*args, **kw):
        raise exc
    return fn


class EndingWell(unittest.TestCase):
    """However the run ends, it leaves the console as it found it: no game
    running, no pad plugged, no leak growing, the port free."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.logged = []

    def test_teardown_does_every_step_when_one_fails(self):
        calls = []
        fake = types.SimpleNamespace(
            stop=None, end=0, dir=self.tmp.name, log=self.logged.append, con=types.SimpleNamespace(sup=object()),
            ensure_idle=lambda: calls.append("idle"), hands=types.SimpleNamespace(unplug=raises(OSError("gone"))),
            sampler=types.SimpleNamespace(finish=lambda: calls.append("sampler")),
            stop_leak=lambda: calls.append("leak"), server=types.SimpleNamespace(close=lambda: calls.append("server")),
            write_run=lambda **kw: calls.append("run.json"))
        soak.Soak.teardown(fake)
        self.assertEqual(calls, ["idle", "sampler", "leak", "server", "run.json"])
        self.assertTrue(any("pad: OSError: gone" in m for m in self.logged), self.logged)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "soak.md")))

    def test_after_a_stall_the_game_is_quit_and_the_summary_written(self):
        path = os.path.join(self.tmp.name, "s.sock")
        sup = FakeSupervisor(path)
        self.addCleanup(sup.close)
        fake = types.SimpleNamespace(a=types.SimpleNamespace(socket=path, plant_leak=0), dir=self.tmp.name,
                                     log=self.logged.append, systemd=False, leak=None,
                                     write_run=raises(OSError("No space left on device")))
        fake.stop_leak = lambda: soak.Soak.stop_leak(fake)
        soak.Soak.last_rites(fake)
        self.assertEqual(sup.got, ["status", "quit"])
        self.assertTrue(any("No space left" in m for m in self.logged), self.logged)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "soak.md")))

    def test_the_watchdog_quits_the_game_and_writes_the_summary_before_it_exits(self):
        path = os.path.join(self.tmp.name, "s.sock")
        sup = FakeSupervisor(path)
        self.addCleanup(sup.close)
        code = f"""
import sys, time, types
sys.path.insert(0, {os.path.dirname(os.path.abspath(soak.__file__))!r})
import soak
d = {self.tmp.name!r}
fake = types.SimpleNamespace(a=types.SimpleNamespace(socket={path!r}, plant_leak=0), dir=d, t0=time.monotonic(),
                             beat_t=time.monotonic() - 100, sampler=None, systemd=False, leak=None,
                             log=lambda m: None, write_run=lambda **kw: None)
fake.write = lambda name, rec: open(d + "/" + name + ".jsonl", "a").write(soak.json.dumps(rec) + "\\n")
fake.stop_leak = lambda: soak.Soak.stop_leak(fake)
fake.last_rites = lambda: soak.Soak.last_rites(fake)
soak.Watchdog(fake, 1.0).start()
time.sleep(30)
"""
        r = subprocess.run([sys.executable, "-c", code], timeout=30)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(sup.got, ["status", "quit"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "soak.md")))
        with open(os.path.join(self.tmp.name, "failures.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["kind"], "stall")

    def test_clean_removes_the_soaks_games_only(self):
        path = os.path.join(self.tmp.name, "s.sock")
        sup = FakeSupervisor(path, state="idle", games={
            "a": "http://127.0.0.1:8710/probe.cmx", "b": f"http://127.0.0.1:8710/churn/{soak.CHURN_CART}.cmx",
            "c": "https://github.com/x/y/releases/download/v1/probe.cmx", "d": "http://127.0.0.1:9000/z.cmx"})
        self.addCleanup(sup.close)
        with mock.patch("builtins.print"):
            soak.main(["clean", "--socket", path])
        self.assertEqual(sorted(sup.games), ["c", "d"])

    def test_recovery_without_a_pad_doesnt_end_the_run(self):
        hands = soak.Hands(random.Random(1))
        hands.plug = raises(OSError("no /dev/uinput"))
        fake = types.SimpleNamespace(game={"cart": "probe"}, state="running", systemd=False, units=[],
                                     counts=soak.Counter(), log=self.logged.append, hands=hands,
                                     con=types.SimpleNamespace(alive=lambda: True, call=lambda *a, **k: {"state": "idle"}),
                                     ensure_idle=lambda: True, sleep=lambda s: None)
        soak.Soak.recover(fake)
        self.assertEqual((fake.game, fake.state), (None, "idle"))

    def test_a_broken_stdout_doesnt_end_the_run(self):
        # systemd-run --pipe in the sim: the reader of our stdout can die.
        path = os.path.join(self.tmp.name, "soak.log")
        with open(path, "a", buffering=1) as logf:
            fake = types.SimpleNamespace(t0=time.monotonic(), logf=logf)
            with mock.patch("builtins.print", raises(BrokenPipeError(32, "Broken pipe"))):
                soak.Soak.log(fake, "still here")
        self.assertIn("still here", read(path).decode())

    def test_no_kills_after_kill_until(self):
        done, written = [], []
        t0 = time.monotonic() - 3 * HOUR  # 3 h into an 8 h run
        fake = types.SimpleNamespace(
            t0=t0, end=t0 + 8 * HOUR, stop=threading.Event(), game=None, state="idle", systemd=True,
            hands=object(), a=types.SimpleNamespace(hours=8, kill_until=0.5, skip=set(), scale=1.0),
            next_due={k: 0.0 for k in soak.EVERY}, turn=soak.Counter(), every=soak.intervals(1),
            time_rng=random.Random(1), log=self.logged.append, write=lambda name, rec: written.append(rec),
            churn=lambda: done.append("churn"), write_run=lambda **kw: None,
            act=lambda kind, fn, **kw: done.append(kind))
        for k in ("do_pad_replug", "do_kill_launcher", "do_kill_supervisor"):
            setattr(fake, k, None)
        fake.turn.update({"pad_replug": 1, "kill_launcher": 1})  # the library's turn for each
        soak.Soak.periodic(fake, "library")
        self.assertEqual(done, ["churn", "pad_replug", "kill_launcher", "kill_supervisor"])
        fake.t0 = time.monotonic() - 5 * HOUR  # past half the run
        fake.next_due = {k: 0.0 for k in soak.EVERY}
        fake.turn = soak.Counter({"pad_replug": 1, "kill_launcher": 1})
        done.clear()
        soak.Soak.periodic(fake, "library")
        self.assertEqual(done, ["churn", "pad_replug"])
        self.assertEqual(sorted(r["kind"] for r in written if "skipped" in r), ["kill_launcher", "kill_supervisor"])

    def test_a_kill_counts_only_when_systemctl_did_it(self):
        fake = types.SimpleNamespace(kills=soak.Counter())
        no = types.SimpleNamespace(returncode=1, stderr="Failed to kill unit couchmix-launcher.service")
        with mock.patch.object(soak, "systemctl", lambda *a, **k: no):
            with self.assertRaises(RuntimeError):
                soak.Soak.kill(fake, "couchmix-launcher.service")
        self.assertEqual(fake.kills, {})
        ran = []
        with mock.patch.object(soak, "systemctl",
                               lambda *a, **k: ran.append(a) or types.SimpleNamespace(returncode=0, stderr="")):
            soak.Soak.kill(fake, "couchmix-launcher.service")
        self.assertEqual(fake.kills, {"couchmix-launcher.service": 1})
        # The main process only: a SIGKILL to the whole unit writes its
        # cgroup.kill, after which the Pi's kernel kills a restart at birth.
        self.assertEqual(ran, [("kill", "--kill-whom=main", "-s", "KILL", "couchmix-launcher.service")])

    def kill_supervisor(self, launcher_back):
        waited = []

        def wait_rec(log, kind, since, until, **match):
            waited.append((log, kind, match))
            return {"t": since + 0.3, "kind": kind, **match} if launcher_back else None
        pids = iter([10, 11])
        con = types.SimpleNamespace(close=lambda: None, connect=lambda timeout: None,
                                    call=lambda cmd, **kw: {"ok": True, "state": "idle"})
        fake = types.SimpleNamespace(game=None, state="idle", con=con, kill=lambda unit: None,
                                     sleep=lambda s: None, wait_rec=wait_rec)
        show = lambda units: {"couchmix-supervisor.service": {"main_pid": next(pids)}}  # noqa: E731
        with mock.patch.object(soak, "unit_show", show):
            return soak.Soak.do_kill_supervisor(fake, time.monotonic() + 5, "library"), waited

    def test_a_supervisor_kill_waits_for_the_launcher(self):
        # A launch from the soak's socket before the launcher had
        # reconnected covered a launcher still showing the library, which
        # couldn't clear or freeze: a freeze_without_clear_frame after every
        # supervisor kill in the library (milestone 010's trials).
        out, waited = self.kill_supervisor(launcher_back=True)
        self.assertEqual(waited, [("events", "cmd", {"cmd": "list"})])
        self.assertTrue(out.get("ok", True), out)
        self.assertGreater(out["launcher_back_ms"], 0)
        out, _ = self.kill_supervisor(launcher_back=False)
        self.assertEqual((out["ok"], out["reason"]), (False, "the launcher didn't reconnect"))

    def test_the_planted_leak_ends_with_the_soak(self):
        script = os.path.join(os.path.dirname(os.path.abspath(soak.__file__)), "soak.py")
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        leak = subprocess.Popen([sys.executable, script, "leak", "--mb-per-min", "60", "--every", "0.05",
                                 "--until-pid", str(parent.pid)])
        self.addCleanup(leak.wait)
        self.addCleanup(leak.kill)
        time.sleep(1.0)
        self.assertIsNone(leak.poll())
        parent.kill()
        parent.wait()
        self.assertEqual(leak.wait(timeout=10), 0)


@unittest.skipUnless(os.path.exists("/proc/self/smaps_rollup"), "needs Linux's /proc")
class RealSampler(unittest.TestCase):
    """The sampler itself, against a process growing 2 MB a second and one
    that holds still, sampled every 0.25 s for 12 s: the summary flags the
    first only. (The 20-minute trial plants 1 MB a minute.)"""

    def test_it_catches_a_planted_leak(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        res = os.path.join(tmp.name, "results")
        out = os.path.join(res, "soak-test")
        os.makedirs(out)
        script = os.path.join(os.path.dirname(os.path.abspath(soak.__file__)), "soak.py")
        procs = [subprocess.Popen([sys.executable, script, "leak", "--mb-per-min", str(rate), "--every", "0.1"])
                 for rate in (120, 0)]
        for p in procs:
            self.addCleanup(p.wait)
            self.addCleanup(p.terminate)
        time.sleep(1.0)  # past the interpreter's start
        t0 = time.monotonic()
        fake = types.SimpleNamespace(
            a=types.SimpleNamespace(sample_every=0.25, results=res, library=os.path.join(tmp.name, "lib"),
                                    downloads=os.path.join(tmp.name, "dl")),
            dir=out, t0=t0, state="idle", systemd=False, units=[], game=None, frames_of={}, cart_names={},
            watch=[("planted-leak", None, f"pid:{procs[0].pid}"), ("flat", None, f"pid:{procs[1].pid}")])
        sampler = soak.Sampler(fake)
        sampler.start()
        time.sleep(12)
        sampler.finish()
        with open(os.path.join(out, "run.json"), "w") as f:
            json.dump({"t0": t0, "t_end": time.monotonic(), "args": {}}, f)
        summary = soak.summarize(out)
        leak, flat = summary["trends"]["planted-leak.pss_mb"], summary["trends"]["flat.pss_mb"]
        self.assertTrue(leak["flag"], leak)
        self.assertGreater(leak["slope_h"], 60 * 60)  # 2 MB/s is 7200 MB/h; well over half of it
        self.assertFalse(flat["flag"], flat)
        # Still beside the leak, not to the MB/h: a PSS moves as processes
        # that share its pages come and go, and other suites' interpreters
        # (in containers of the same image, which share its files' pages)
        # gave the flat one 11 MB/h over these 12 s.
        self.assertLess(abs(flat["slope_h"]), leak["slope_h"] / 100)
        self.assertEqual([f for f in summary["flags"] if "grows" in f and "flat" in f], [])

    def test_proc_stats_of_this_process(self):
        st = soak.proc_stats(os.getpid())
        self.assertGreater(st["pss_kb"], 1000)
        self.assertGreater(st["fds"], 2)
        self.assertGreaterEqual(st["threads"], 1)
        procs = soak.scan_procs()
        self.assertIn(os.getpid(), procs)
        self.assertEqual(soak.match_pids(procs, f"pid:{os.getpid()}"), [os.getpid()])


if __name__ == "__main__":
    unittest.main()
