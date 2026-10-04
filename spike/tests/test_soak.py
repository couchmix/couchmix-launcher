#!/usr/bin/env python3
"""The soak's own logic (bench/soak.py): the trend math and its flags, the
log tails, the plan, the cart server, and the summary. On Linux also the
real sampler against a process that leaks and one that doesn't.

Standard library only:  python3 tests/test_soak.py   (from spike/)
The sampler tests need /proc: in the sim,
  docker run --rm -v "$PWD":/spike couchmix-sim python3 /spike/tests/test_soak.py
"""

import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.request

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


class Plan(unittest.TestCase):
    NAMES = ["probe", "breakout", "exolon"]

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


class Carts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src.wasc")
        with open(self.src, "wb") as f:
            f.write(b"PK fake cart " * 100)
        self.sha = hashlib.sha256(read(self.src)).hexdigest()

    def write_list(self, sha):
        path = os.path.join(self.tmp.name, "carts.json")
        with open(path, "w") as f:
            json.dump({"carts": [{"name": "fake", "url": "file://" + self.src, "sha256": sha}]}, f)
        return path

    def test_fetched_once_and_checked(self):
        cache = os.path.join(self.tmp.name, "cache")
        soak.ensure_cache(cache, ["fake"], self.write_list(self.sha), self.tmp.name, log=lambda m: None)
        self.assertEqual(read(os.path.join(cache, "fake.wasc")), read(self.src))
        os.remove(self.src)  # it's not fetched again
        soak.ensure_cache(cache, ["fake"], self.write_list(self.sha), self.tmp.name, log=lambda m: None)

    def test_a_download_that_differs_is_refused(self):
        cache = os.path.join(self.tmp.name, "cache")
        with self.assertRaises(RuntimeError):
            soak.ensure_cache(cache, ["fake"], self.write_list("0" * 64), self.tmp.name, log=lambda m: None)
        self.assertEqual(os.listdir(cache), [])

    def test_ours_come_from_the_dev_carts(self):
        cache, dev = os.path.join(self.tmp.name, "cache"), os.path.join(self.tmp.name, "dev")
        os.makedirs(dev)
        with open(os.path.join(dev, "zz-ours.wasc"), "wb") as f:
            f.write(b"ours")
        soak.ensure_cache(cache, ["zz-ours"], self.write_list(self.sha), dev, log=lambda m: None)
        self.assertEqual(read(os.path.join(cache, "zz-ours.wasc")), b"ours")

    def test_the_server_serves_the_cache_and_the_churn_url(self):
        os.makedirs(os.path.join(self.tmp.name, "c"))
        with open(os.path.join(self.tmp.name, "c", "x.wasc"), "wb") as f:
            f.write(b"cart bytes")
        srv = soak.CartServer(os.path.join(self.tmp.name, "c"), 0)
        self.addCleanup(srv.close)
        base = f"http://127.0.0.1:{srv.httpd.server_address[1]}"
        self.assertEqual(fetch(base + "/x.wasc"), b"cart bytes")
        self.assertEqual(fetch(base + "/churn/x.wasc"), b"cart bytes")
        with self.assertRaises(urllib.error.HTTPError):
            fetch(base + "/nope.wasc")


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
        self.assertLess(abs(flat["slope_h"]), 1.0)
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
